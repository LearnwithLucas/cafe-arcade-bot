"""OSRS quiz for TradingCow: /osrsquiz starts a round of multiple-choice questions, text only.

Each question shows four options (A to D) and a 25 second countdown. Players shout their answer in the chat.
When time is up the same message shows the right answer, then the next question follows 5 seconds later.

No buttons and no reading the chat, so it works even when the bot can't see or post in the channel:
it then posts everything as follow-ups to the /osrsquiz command (Discord allows those for 15 minutes).
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from dataclasses import dataclass

import discord
from discord import app_commands

from .quiz_questions import QUESTIONS

log = logging.getLogger("tradingcow.quiz")

QUIZ_CHANNEL_ID = int(os.getenv("QUIZ_CHANNEL_ID", "1465420490758688769"))
SECONDS = 25
PAUSE = 5  # seconds between the answer reveal and the next question
COLOR = 0xC8A24A
LETTERS = "ABCD"


@dataclass
class Game:
    channel_id: int
    host_id: int
    questions: list[tuple[str, str, list[str]]]
    stopped: bool = False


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


def question_embed(n: int, total: int, question: str, options: list[str], correct: int | None = None,
                   ends: int | None = None, last: bool = False) -> discord.Embed:
    """While open: options with a countdown. Revealed (correct set): the right answer ticked, the rest struck out."""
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
        e.add_field(name="How to answer", value="Type **A**, **B**, **C** or **D** in the chat", inline=True)
    else:
        e.add_field(name="Answer", value=f"**{LETTERS[correct]}. {options[correct]}**", inline=True)
        e.add_field(name="Next", value="That was the last one!" if last else f"Next question in {PAUSE} seconds", inline=True)
    e.set_footer(text=f"{progress_bar(n, total)}  {n}/{total}")
    return e


class StopView(discord.ui.View):
    """A Stop button under each question. Only the person who started the quiz or a server admin can use it."""

    def __init__(self, game: "Game") -> None:
        super().__init__(timeout=SECONDS + PAUSE + 10)
        self.game = game

    @discord.ui.button(label="Stop quiz", style=discord.ButtonStyle.danger, emoji="\u23F9\uFE0F")
    async def stop_quiz(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        from .bot import can_configure  # late import, bot.py imports this module
        if interaction.user.id != self.game.host_id and not can_configure(interaction):
            await interaction.response.send_message("Only the person who started the quiz can stop it.", ephemeral=True)
            return
        self.game.stopped = True
        await interaction.response.send_message("\u23F9\uFE0F Stopping the quiz after this question.", ephemeral=True)


async def run_game(poster: Poster, game: Game, delay: int = 0) -> None:
    total = len(game.questions)
    try:
        await asyncio.sleep(delay)
        for n, (question, answer, wrong) in enumerate(game.questions, start=1):
            if game.stopped:
                break
            options = [answer, *wrong]
            random.shuffle(options)
            correct = options.index(answer)
            ends = int(time.time()) + SECONDS
            msg = await poster.send(embed=question_embed(n, total, question, options, ends=ends), view=StopView(game))
            await asyncio.sleep(SECONDS)
            last = n == total or game.stopped
            await msg.edit(embed=question_embed(n, total, question, options, correct=correct, last=last), view=None)
            if not last:
                await asyncio.sleep(PAUSE)
        done = n if game.questions else 0
        if game.stopped:
            end = discord.Embed(title="\u23F9\uFE0F Quiz stopped", color=0x95A5A6,
                                description=f"Stopped after {done} of {total} questions. Start a new round with **/osrsquiz**.")
        else:
            end = discord.Embed(title="\U0001F3C1 Quiz finished!", color=COLOR,
                                description=f"That was all {total} questions. Thanks for playing!\n"
                                            "Who got the most right? Start a new round with **/osrsquiz**.")
        await poster.send(embed=end)
    except Exception:
        log.exception("OSRS quiz crashed")
    finally:
        GAMES.pop(game.channel_id, None)


async def pick_questions(store, count: int) -> list[tuple[str, str, list[str]]]:
    """No repeats: questions already asked are skipped until the whole list has been used once."""
    used = set(filter(None, (await store.get("quiz:used") or "").split("\n")))
    fresh = [q for q in QUESTIONS if q[0] not in used]
    random.shuffle(fresh)
    picked = fresh[:count]
    if len(picked) < count:  # list used up: start a new cycle
        used = set()
        rest = [q for q in QUESTIONS if q not in picked]
        random.shuffle(rest)
        picked += rest[:count - len(picked)]
    used.update(q[0] for q in picked)
    await store.set("quiz:used", "\n".join(sorted(used)))
    return picked


@app_commands.command(name="osrsquiz", description="Start an OSRS quiz: multiple choice, 25 seconds per question")
@app_commands.describe(questions="How many questions (default 20, max 25)", stop="Stop the quiz that is running")
async def osrsquiz_cmd(interaction: discord.Interaction, questions: app_commands.Range[int, 1, 25] = 20,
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
    intro.add_field(name="\U0001F4DD How to play", value="Type **A**, **B**, **C** or **D** in the chat", inline=True)
    intro.add_field(name="\u23F3 Time", value=f"{SECONDS} seconds per question", inline=True)
    intro.add_field(name="\u23F9\uFE0F Stop", value="Button under each question", inline=True)
    intro.set_footer(text=f"First question in 5 seconds... \u00b7 {len(QUESTIONS)} questions in the pool, no repeats")
    await interaction.response.send_message(embed=intro)
    task = asyncio.create_task(run_game(Poster(interaction), game, delay=5))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


def setup_quiz(bot) -> None:
    bot.tree.add_command(osrsquiz_cmd)
