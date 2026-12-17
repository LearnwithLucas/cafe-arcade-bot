"""OSRS quiz for TradingCow: /osrsquiz starts a round of multiple-choice questions with answer buttons.

Some questions show a picture of a boss or a place. Each question has four answer buttons and a countdown. Everyone can answer once; a right answer scores
10 points plus 1 per second left. After each question the right answer, who got it and the scores show.
Button clicks need no channel permissions, and when the bot can't post in the channel it posts everything
as follow-ups to the /osrsquiz command (Discord allows those for 15 minutes).
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from dataclasses import dataclass, field

import discord
from discord import app_commands

from .quiz_pictures import PICTURE_QUESTIONS
from .quiz_questions import QUESTIONS

log = logging.getLogger("tradingcow.quiz")

# Test channel only for now. A new variable name, so an old QUIZ_CHANNEL_ID on the host can't point it
# back at the main quiz channel (1465420490758688769) by accident.
QUIZ_CHANNEL_ID = int(os.getenv("OSRS_QUIZ_CHANNEL_ID", "1571254714836983848"))
DEFAULT_COUNT = 15
PICTURE_SHARE = 1 / 3  # about one question in three comes with a picture
WINNERS = 3
SECONDS = 25
PAUSE = 5  # seconds between the answer reveal and the next question
COLOR = 0xC8A24A
LETTERS = "ABCD"


@dataclass
class Game:
    channel_id: int
    host_id: int
    questions: list[tuple[str, str, list[str], str | None]]  # question, answer, wrong answers, image url
    stopped: bool = False
    scores: dict[int, int] = field(default_factory=dict)
    right: dict[int, int] = field(default_factory=dict)
    answers: dict[int, tuple[int, float]] = field(default_factory=dict)  # user -> (option, when)
    open: bool = False
    asked_at: float = 0.0


GAMES: dict[int, Game] = {}
TASKS: set[asyncio.Task] = set()  # keep a reference so running games are never garbage collected


class Poster:
    """Posts in the channel; if the bot isn't allowed to (Missing Access, no Send Messages or Embed Links),
    it falls back to follow-ups on the /osrsquiz interaction, which need no channel permissions."""

    def __init__(self, interaction: discord.Interaction) -> None:
        self.interaction = interaction
        self.channel = interaction.channel
        self.use_followup = self.channel is None

    async def send(self, **kwargs):
        if not self.use_followup:
            try:
                return await self.channel.send(**kwargs)
            except discord.Forbidden:
                log.warning("Quiz: no permission to post in channel %s, using interaction follow-ups",
                            getattr(self.channel, "id", "?"))
                self.use_followup = True
        return await self.interaction.followup.send(wait=True, **kwargs)


KEYCAPS = ["\U0001F1E6", "\U0001F1E7", "\U0001F1E8", "\U0001F1E9"]  # regional indicator A to D


def progress_bar(n: int, total: int, width: int = 10) -> str:
    filled = round(width * n / total)
    return "\U0001F7E9" * filled + "\u2B1B" * (width - filled)


MEDALS = ["\U0001F947", "\U0001F948", "\U0001F949"]


def scoreboard(game: Game, limit: int = 5) -> str:
    ranked = sorted(game.scores.items(), key=lambda kv: -kv[1])[:limit]
    out = []
    for i, (uid, pts) in enumerate(ranked):
        mark = MEDALS[i] if i < 3 else f"`{i + 1}.`"
        out.append(f"{mark} <@{uid}>: **{pts}** ({game.right.get(uid, 0)} right)")
    return "\n".join(out) or "Nobody scored yet."


def question_embed(n: int, total: int, question: str, options: list[str], correct: int | None = None,
                   ends: int | None = None, last: bool = False, winners: str = "", board: str = "",
                   image: str | None = None) -> discord.Embed:
    """While open: options with a countdown. Revealed: right answer ticked, the rest struck out, who got it, scores."""
    lines = []
    for i, o in enumerate(options):
        if correct is None:
            lines.append(f"{KEYCAPS[i]}  {o}")
        elif i == correct:
            lines.append(f"\u2705  **{o}**")
        else:
            lines.append(f"\u274C  ~~{o}~~")
    e = discord.Embed(title=f"\u2753 Question {n} of {total}", color=COLOR if correct is None else 0x2ECC71,
                      description=f"### {question}\n\n" + "\n".join(lines))
    if correct is None:
        e.add_field(name="\u23F3 Time left", value=f"<t:{ends}:R>", inline=True)
        e.add_field(name="How to answer", value="Press a button below. One answer each!", inline=True)
    else:
        e.add_field(name="Got it right", value=winners or "Nobody this time!", inline=False)
        e.add_field(name="Scores", value=board, inline=False)
        e.add_field(name="Next", value="That was the last one!" if last else f"Next question in {PAUSE} seconds", inline=False)
    if image:
        e.set_image(url=image)
    e.set_footer(text=f"{progress_bar(n, total)}  {n}/{total}")
    return e


def podium(game: Game) -> list[tuple[int, list[int], int]]:
    """Top WINNERS places as (place, users, points). Players on the same score share a place."""
    groups: dict[int, list[int]] = {}
    for uid, pts in game.scores.items():
        if pts > 0:
            groups.setdefault(pts, []).append(uid)
    out, place = [], 1
    for pts in sorted(groups, reverse=True):
        if place > WINNERS:
            break
        out.append((place, groups[pts], pts))
        place += len(groups[pts])
    return out


class QuestionView(discord.ui.View):
    """Four answer buttons and a Stop button. Clicks need no channel permissions, so this works everywhere."""

    def __init__(self, game: Game, options: list[str], correct: int | None = None) -> None:
        super().__init__(timeout=SECONDS + PAUSE + 10)
        self.game = game
        for i, o in enumerate(options):
            style = discord.ButtonStyle.primary
            if correct is not None:
                style = discord.ButtonStyle.success if i == correct else discord.ButtonStyle.secondary
            btn = discord.ui.Button(label=f"{LETTERS[i]}. {o}"[:80], style=style, row=i // 2,
                                    disabled=correct is not None)
            btn.callback = self._answer(i, options)
            self.add_item(btn)
        if correct is None:
            stop = discord.ui.Button(label="Stop quiz", style=discord.ButtonStyle.danger, emoji="\u23F9\uFE0F", row=2)
            stop.callback = self._stop
            self.add_item(stop)

    def _answer(self, i: int, options: list[str]):
        async def callback(interaction: discord.Interaction) -> None:
            g = self.game
            if not g.open:
                await interaction.response.send_message("Too late, time is up for this one.", ephemeral=True)
                return
            if interaction.user.id in g.answers:
                prev = g.answers[interaction.user.id][0]
                await interaction.response.send_message(f"You already answered **{LETTERS[prev]}**.", ephemeral=True)
                return
            g.answers[interaction.user.id] = (i, time.monotonic())
            await interaction.response.send_message(f"Locked in: **{LETTERS[i]}. {options[i]}**", ephemeral=True)
        return callback

    async def _stop(self, interaction: discord.Interaction) -> None:
        from .bot import can_configure  # late import, bot.py imports this module
        if interaction.user.id != self.game.host_id and not can_configure(interaction):
            await interaction.response.send_message("Only the person who started the quiz can stop it.", ephemeral=True)
            return
        self.game.stopped = True
        await interaction.response.send_message("\u23F9\uFE0F Stopping the quiz after this question.", ephemeral=True)


async def run_game(poster: Poster, game: Game, delay: int = 0) -> None:
    total = len(game.questions)
    n = 0
    try:
        await asyncio.sleep(delay)
        for n, (question, answer, wrong, image) in enumerate(game.questions, start=1):
            if game.stopped:
                n -= 1
                break
            options = [answer, *wrong]
            random.shuffle(options)
            correct = options.index(answer)
            ends = int(time.time()) + SECONDS
            game.answers, game.asked_at, game.open = {}, time.monotonic(), True
            msg = await poster.send(embed=question_embed(n, total, question, options, ends=ends, image=image),
                                    view=QuestionView(game, options))
            await asyncio.sleep(SECONDS)
            game.open = False
            winners = []
            for uid, (idx, at) in sorted(game.answers.items(), key=lambda kv: kv[1][1]):
                game.scores.setdefault(uid, 0)
                if idx == correct:
                    pts = 10 + max(0, SECONDS - int(at - game.asked_at))  # faster = more points
                    game.scores[uid] += pts
                    game.right[uid] = game.right.get(uid, 0) + 1
                    winners.append(f"<@{uid}> +{pts}")
            last = n == total or game.stopped
            await msg.edit(embed=question_embed(n, total, question, options, correct=correct, last=last,
                                                winners=", ".join(winners)[:1024], board=scoreboard(game),
                                                image=image),
                           view=QuestionView(game, options, correct))
            if not last:
                await asyncio.sleep(PAUSE)
        places = podium(game)
        title = "\u23F9\uFE0F Quiz stopped" if game.stopped else "\U0001F3C1 Quiz finished!"
        end = discord.Embed(title=title, color=COLOR, description=(
            (f"Stopped after {n} of {total} questions.\n\n" if game.stopped else f"All {total} questions done!\n\n")
            + "**Final scores**\n" + scoreboard(game, 15)))
        if places:
            end.add_field(name="\U0001F451 Winners", inline=False, value="\n".join(
                f"{MEDALS[place - 1]} " + " and ".join(f"<@{u}>" for u in users) + f" with **{pts}** points"
                for place, users, pts in places))
        end.set_footer(text="Right answer: 10 points + 1 per second left. Play again with /osrsquiz")
        await poster.send(embed=end)
        if places and not game.stopped:
            lines = [f"{MEDALS[place - 1]} " + " and ".join(f"<@{u}>" for u in users) + f" ({pts} points)"
                     for place, users, pts in places]
            await poster.send(
                content="\U0001F389\U0001F451 Big shoutout to our OSRS quiz winners!\n" + "\n".join(lines)
                        + "\nGG everyone \U0001F44F",
                allowed_mentions=discord.AllowedMentions(users=True))
    except Exception:
        log.exception("OSRS quiz crashed")
    finally:
        GAMES.pop(game.channel_id, None)


async def pick_from(store, key: str, pool: list[tuple], count: int, ident) -> list[tuple]:
    """No repeats: questions already asked are skipped until the whole pool has been used once."""
    used = set(filter(None, (await store.get(key) or "").split("\n")))
    fresh = [q for q in pool if ident(q) not in used]
    random.shuffle(fresh)
    picked = fresh[:count]
    if len(picked) < count:  # pool used up: start a new cycle
        used = set()
        rest = [q for q in pool if q not in picked]
        random.shuffle(rest)
        picked += rest[:count - len(picked)]
    used.update(ident(q) for q in picked)
    await store.set(key, "\n".join(sorted(used)))
    return picked


async def pick_questions(store, count: int) -> list[tuple[str, str, list[str], str | None]]:
    """Text questions with about a third picture questions (which boss, where is this) mixed in."""
    n_pics = min(len(PICTURE_QUESTIONS), round(count * PICTURE_SHARE))
    pics = await pick_from(store, "quiz:used_pics", PICTURE_QUESTIONS, n_pics, lambda q: q[3])
    text = await pick_from(store, "quiz:used", QUESTIONS, count - len(pics), lambda q: q[0])
    picked = [(q, a, w, None) for q, a, w in text] + [tuple(q) for q in pics]
    random.shuffle(picked)
    return picked


@app_commands.command(name="osrsquiz", description="Start an OSRS quiz: multiple choice, 25 seconds per question")
@app_commands.describe(questions=f"How many questions (default {DEFAULT_COUNT}, max 25)",
                       stop="Stop the quiz that is running")
async def osrsquiz_cmd(interaction: discord.Interaction, questions: app_commands.Range[int, 1, 25] = DEFAULT_COUNT,
                       stop: bool = False) -> None:
    if interaction.channel_id != QUIZ_CHANNEL_ID:
        await interaction.response.send_message(f"The quiz runs in <#{QUIZ_CHANNEL_ID}>.", ephemeral=True)
        return
    running = GAMES.get(interaction.channel_id)
    if stop:
        if not running:
            await interaction.response.send_message("No quiz is running.", ephemeral=True)
            return
        from .bot import can_configure  # late import, bot.py imports this module
        if interaction.user.id != running.host_id and not can_configure(interaction):
            await interaction.response.send_message("Only the person who started the quiz can stop it.", ephemeral=True)
            return
        running.stopped = True
        await interaction.response.send_message("Stopping the quiz after this question.")
        return
    if running:
        await interaction.response.send_message("A quiz is already running here. Jump in!", ephemeral=True)
        return
    game = Game(interaction.channel_id, interaction.user.id, await pick_questions(interaction.client.store, questions))
    GAMES[interaction.channel_id] = game
    intro = discord.Embed(
        title="\u2694\uFE0F OSRS Quiz",
        description=f"{interaction.user.mention} started a quiz with **{len(game.questions)} questions**!",
        color=COLOR)
    intro.add_field(name="\U0001F4DD How to play", value="Press the button with your answer", inline=True)
    intro.add_field(name="\u23F3 Time", value=f"{SECONDS} seconds per question", inline=True)
    intro.add_field(name="\U0001F3C6 Points", value="10 per right answer + 1 per second left", inline=True)
    intro.add_field(name="\U0001F451 Winners", value=f"Top {WINNERS} with the most points", inline=True)
    intro.add_field(name="\U0001F5BC\uFE0F Pictures", value="Some questions show a boss or a place", inline=True)
    intro.set_footer(text=f"First question in 5 seconds... \u00b7 "
                          f"{len(QUESTIONS) + len(PICTURE_QUESTIONS)} questions in the pool, no repeats")
    await interaction.response.send_message(embed=intro)
    task = asyncio.create_task(run_game(Poster(interaction), game, delay=5))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


def setup_quiz(bot) -> None:
    bot.tree.add_command(osrsquiz_cmd)
