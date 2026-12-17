"""OSRS quiz for TradingCow: /osrsquiz starts a round of multiple-choice questions with answer buttons.

Flow per question: the card counts down while people answer with the A to D buttons. When time is up (or the
host locks it early) answers close. In host mode (the default) the host then gets to call it: a private host
panel shows the right answer and has Lock, Reveal, Next and Stop buttons, so nothing moves on until the host
presses. With host off the quiz reveals and moves on by itself.

Scoring: a right answer is 10 points plus 1 per second left, and 3 or more right in a row adds a +5 streak
bonus. At the end the top 3 are revealed one by one, third place first.

Button clicks need no channel permissions, and when the bot can't post in the channel it posts everything
as follow-ups to the /osrsquiz command (Discord allows those for 15 minutes).
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import os
import random
import time
from dataclasses import dataclass, field

import discord
from discord import app_commands

from . import quiz_questions
from .quiz_pictures import PICTURE_QUESTIONS, category_of
from .quiz_questions import QUESTIONS

log = logging.getLogger("tradingcow.quiz")

# Test channel only for now. A new variable name, so an old QUIZ_CHANNEL_ID on the host can't point it
# back at the main quiz channel (1465420490758688769) by accident.
QUIZ_CHANNEL_ID = int(os.getenv("OSRS_QUIZ_CHANNEL_ID", "1571254714836983848"))
DEFAULT_COUNT = 15
PICTURE_SHARE = 1 / 3  # about one question in three comes with a picture
WINNERS = 3
SECONDS = 25
TICKS = (20, 15, 10, 5, 3, 2, 1)  # seconds left at which the countdown card is updated
PAUSE = 5  # host off: seconds between the reveal and the next question
HOST_TIMEOUT = 300  # host on: reveal or move on by itself if the host does nothing for 5 minutes
STREAK_AT, STREAK_BONUS = 3, 5
FULL_BOARD_EVERY = 5
COLOR = 0xC8A24A
GREEN, RED = 0x2ECC71, 0xE74C3C
LETTERS = "ABCD"
KEYCAPS = ["\U0001F1E6", "\U0001F1E7", "\U0001F1E8", "\U0001F1E9"]  # regional indicator A to D
MEDALS = ["\U0001F947", "\U0001F948", "\U0001F949"]
PLACE_NAMES = ["1st place", "2nd place", "3rd place"]


def _text_categories() -> dict[str, str]:
    """Category per text question, taken from the section comments in quiz_questions.py (the file is not
    changed). Each question gets the nearest comment above it."""
    names = {"Quests and lore": "Quests and lore", "Combat, bosses and raids": "Bosses and combat",
             "Skills": "Skills", "Items, world and trivia": "Items and trivia",
             "Lore, regions and quests (set 2)": "Quests and lore", "Advanced PvM and Wilderness": "Bosses and combat",
             "Production and gathering": "Skills", "Minigames, items and easter eggs": "Minigames and trivia",
             "Classic RuneScape and more (set 3)": "Classic RuneScape", "Levels and locations": "Levels and locations"}
    out: dict[str, str] = {}
    try:
        src = inspect.getsource(quiz_questions)
        lines = src.splitlines()
        heads = [(i + 1, ln.strip()[1:].strip()) for i, ln in enumerate(lines) if ln.strip().startswith("# ")]
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Tuple) and node.elts and isinstance(node.elts[0], ast.Constant) \
                    and isinstance(node.elts[0].value, str) and len(node.elts) == 3:
                above = [h for ln, h in heads if ln < node.lineno]
                if above:
                    out[node.elts[0].value] = names.get(above[-1], above[-1])
    except Exception:  # categories are a nice extra, never a reason to break the quiz
        log.warning("Quiz: could not read question categories", exc_info=True)
    return out


CATEGORIES = _text_categories()


@dataclass
class Round:
    question: str
    options: list[str]
    correct: int
    image: str | None
    category: str


@dataclass
class Game:
    channel_id: int
    host_id: int
    rounds: list[Round]
    host_mode: bool = True
    stopped: bool = False
    index: int = 0  # current round, 0-based
    state: str = "starting"  # starting, open, locked, revealed, done
    scores: dict[int, int] = field(default_factory=dict)
    right: dict[int, int] = field(default_factory=dict)
    streak: dict[int, int] = field(default_factory=dict)
    answers: dict[int, tuple[int, float]] = field(default_factory=dict)  # user -> (option, when)
    asked_at: float = 0.0
    lock_evt: asyncio.Event = field(default_factory=asyncio.Event)
    reveal_evt: asyncio.Event = field(default_factory=asyncio.Event)
    next_evt: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)  # set whenever state or index changes
    panel: object = None  # coroutine function that edits the host panel (webhook tokens last 15 minutes)

    @property
    def total(self) -> int:
        return len(self.rounds)

    @property
    def current(self) -> Round:
        return self.rounds[self.index]

    def set_state(self, state: str) -> None:
        self.state = state
        self.changed.set()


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


# ------------------------------------------------------------------ text helpers

def progress_bar(n: int, total: int, width: int = 10) -> str:
    filled = round(width * n / total)
    return "\U0001F7E9" * filled + "\u2B1B" * (width - filled)


def ranked(game: Game) -> list[tuple[int, int]]:
    return sorted(((u, p) for u, p in game.scores.items() if p > 0), key=lambda kv: -kv[1])


def scoreboard(game: Game, limit: int = 5) -> str:
    rows = ranked(game)
    out = []
    for i, (uid, pts) in enumerate(rows[:limit]):
        mark = MEDALS[i] if i < 3 else f"`{i + 1}.`"
        fire = " \U0001F525" if game.streak.get(uid, 0) >= STREAK_AT else ""
        out.append(f"{mark} <@{uid}>: **{pts}** ({game.right.get(uid, 0)} right){fire}")
    if len(rows) > limit:
        out.append(f"*and {len(rows) - limit} more*")
    return "\n".join(out) or "Nobody has scored yet."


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


def mentions(users: list[int]) -> str:
    return " and ".join(f"<@{u}>" for u in users)


# ------------------------------------------------------------------ public cards

def _head(game: Game, r: Round, color: int) -> discord.Embed:
    n = game.index + 1
    e = discord.Embed(title=f"\u2753 Question {n} of {game.total}  \u00b7  {r.category}", color=color)
    if r.image:
        e.set_image(url=r.image)
    e.set_footer(text=f"{progress_bar(n, game.total)}  {n}/{game.total}")
    return e


def open_card(game: Game, left: int) -> discord.Embed:
    r = game.current
    e = _head(game, r, COLOR)
    e.description = f"### {r.question}\n\n" + "\n".join(f"{KEYCAPS[i]}  {o}" for i, o in enumerate(r.options))
    clock = "\u23F0" if left <= 5 else "\u23F3"
    e.add_field(name=f"{clock} Time left", value=f"**{left} second{'s' if left != 1 else ''}**", inline=True)
    e.add_field(name="\U0001F64B Answered", value=f"**{len(game.answers)}**", inline=True)
    return e


def locked_card(game: Game) -> discord.Embed:
    r = game.current
    e = _head(game, r, 0x95A5A6)
    e.description = f"### {r.question}\n\n" + "\n".join(f"{KEYCAPS[i]}  {o}" for i, o in enumerate(r.options))
    e.add_field(name="\U0001F512 Answers are locked", value=f"**{len(game.answers)}** answered", inline=True)
    e.add_field(name="\U0001F3A4 Up next", value="The host reveals the answer..." if game.host_mode
                else "Revealing the answer...", inline=True)
    return e


def reveal_card(game: Game, winners: list[str]) -> discord.Embed:
    r = game.current
    counts = [0, 0, 0, 0]
    for idx, _ in game.answers.values():
        counts[idx] += 1
    lines = []
    for i, o in enumerate(r.options):
        votes = f"  \u00b7  {counts[i]} \U0001F464"
        lines.append(f"\u2705  **{LETTERS[i]}. {o}**{votes}" if i == r.correct else f"\u274C  ~~{LETTERS[i]}. {o}~~{votes}")
    e = _head(game, r, GREEN)
    e.description = f"### {r.question}\n\n" + "\n".join(lines)
    e.add_field(name="\U0001F3AF Got it right", value=(", ".join(winners) or "Nobody this time!")[:1024], inline=False)
    n = game.index + 1
    full = n % FULL_BOARD_EVERY == 0 and n < game.total
    e.add_field(name="\U0001F4CA Full scoreboard" if full else "\U0001F4CA Top 5",
                value=scoreboard(game, 15 if full else 5)[:1024], inline=False)
    return e


class AnswerView(discord.ui.View):
    """Four letter buttons. Clicks need no channel permissions, so this works everywhere."""

    def __init__(self, game: Game, round_index: int, reveal: Round | None = None, counts: list[int] | None = None):
        super().__init__(timeout=None)
        self.game, self.round_index = game, round_index
        for i in range(4):
            if reveal is None:
                btn = discord.ui.Button(label=LETTERS[i], style=discord.ButtonStyle.primary)
                btn.callback = self._answer(i)
            else:
                good = i == reveal.correct
                btn = discord.ui.Button(label=f"{LETTERS[i]}  \u00b7  {counts[i] if counts else 0}", disabled=True,
                                        style=discord.ButtonStyle.success if good else discord.ButtonStyle.secondary)
            self.add_item(btn)

    def _answer(self, i: int):
        async def callback(interaction: discord.Interaction) -> None:
            g = self.game
            if g.state != "open" or g.index != self.round_index:
                await interaction.response.send_message("Too late, answers are locked for this one.", ephemeral=True)
                return
            if interaction.user.id in g.answers:
                prev = g.answers[interaction.user.id][0]
                await interaction.response.send_message(f"You already answered **{LETTERS[prev]}**.", ephemeral=True)
                return
            g.answers[interaction.user.id] = (i, time.monotonic())
            await interaction.response.send_message(
                f"Locked in: **{LETTERS[i]}. {g.current.options[i]}**", ephemeral=True)
        return callback


# ------------------------------------------------------------------ host panel

def panel_embed(game: Game) -> discord.Embed:
    e = discord.Embed(title="\U0001F3A4 Host panel (only you can see this)", color=0x5865F2)
    if game.state == "done":
        e.description = "The quiz is over. Thanks for hosting!"
        return e
    r = game.current
    status = {"starting": "\u23F3 Starting soon", "open": "\U0001F7E2 Answers open",
              "locked": "\U0001F512 Answers locked, press **Reveal** when you're ready",
              "revealed": "\u2705 Revealed, press **Next** when you're ready"}[game.state]
    e.description = (f"**Question {game.index + 1} of {game.total}**  \u00b7  {r.category}\n{r.question}\n\n"
                     f"Right answer: ||**{LETTERS[r.correct]}. {r.options[r.correct]}**|| (click to show)\n\n"
                     f"{status}\n\U0001F64B {len(game.answers)} answered so far")
    if game.index + 1 < game.total:
        nr = game.rounds[game.index + 1]
        e.add_field(name="Coming up next", value=f"{nr.question}\n||{LETTERS[nr.correct]}. {nr.options[nr.correct]}||",
                    inline=False)
    e.set_footer(text="Buttons: Lock closes answers early, Reveal shows the answer, Next moves on.")
    return e


class HostPanel(discord.ui.View):
    def __init__(self, game: Game) -> None:
        super().__init__(timeout=None)
        self.game = game
        s = game.state
        last = game.index + 1 >= game.total
        self.add_item(self._btn("Lock answers", "\U0001F512", discord.ButtonStyle.secondary, s != "open", self._lock))
        self.add_item(self._btn("Reveal", "\U0001F441\uFE0F", discord.ButtonStyle.success,
                                s not in ("open", "locked"), self._reveal))
        self.add_item(self._btn("Show winners" if last else "Next question", "\U0001F3C6" if last else "\u27A1\uFE0F",
                                discord.ButtonStyle.primary, s != "revealed", self._next))
        self.add_item(self._btn("Refresh", "\U0001F504", discord.ButtonStyle.secondary, s == "done", self._refresh))
        self.add_item(self._btn("Stop quiz", "\u23F9\uFE0F", discord.ButtonStyle.danger, s == "done", self._stop))

    @staticmethod
    def _btn(label, emoji, style, disabled, cb):
        b = discord.ui.Button(label=label, emoji=emoji, style=style, disabled=disabled)
        b.callback = cb
        return b

    async def _guard(self, interaction: discord.Interaction) -> bool:
        from .bot import can_configure  # late import, bot.py imports this module
        if interaction.user.id != self.game.host_id and not can_configure(interaction):
            await interaction.response.send_message("Only the quiz host can use this.", ephemeral=True)
            return False
        return True

    async def _after(self, interaction: discord.Interaction, wait_for: str | None = None) -> None:
        """Defer, wait briefly for the game to reach the next state, then redraw this panel."""
        await interaction.response.defer()
        g = self.game
        g.panel = interaction.edit_original_response
        if wait_for:
            end = time.monotonic() + 8
            while g.state not in (wait_for, "done") and time.monotonic() < end:
                g.changed.clear()
                try:
                    await asyncio.wait_for(g.changed.wait(), timeout=end - time.monotonic())
                except asyncio.TimeoutError:
                    break
        await refresh_panel(g)

    async def _lock(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            self.game.lock_evt.set()
            await self._after(interaction, "locked")

    async def _reveal(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            self.game.lock_evt.set()
            self.game.reveal_evt.set()
            await self._after(interaction, "revealed")

    async def _next(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            self.game.next_evt.set()
            await self._after(interaction, "open")

    async def _refresh(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            await self._after(interaction)

    async def _stop(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            g = self.game
            g.stopped = True
            g.lock_evt.set(), g.reveal_evt.set(), g.next_evt.set()
            await self._after(interaction, "done")


async def refresh_panel(game: Game) -> None:
    """Redraw the host panel through the latest panel interaction (tokens last 15 minutes)."""
    if not game.panel:
        return
    try:
        await game.panel(embed=panel_embed(game), view=HostPanel(game))
    except discord.HTTPException:
        pass  # token expired or panel dismissed: the host can press any button or use /osrsquiz panel:True


# ------------------------------------------------------------------ the game

async def wait_any(events: list[asyncio.Event], timeout: float) -> None:
    waiters = [asyncio.create_task(e.wait()) for e in events]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()


async def countdown_start(poster: Poster, game: Game, intro_msg) -> None:
    for k in (3, 2, 1):
        e = intro_msg.embeds[0] if intro_msg and intro_msg.embeds else discord.Embed(color=COLOR)
        e.set_footer(text=f"Starting in {k}...")
        try:
            if intro_msg:
                await intro_msg.edit(embed=e)
        except discord.HTTPException:
            pass
        await asyncio.sleep(1)


async def play_round(poster: Poster, game: Game) -> None:
    r = game.current
    game.answers = {}
    game.lock_evt.clear(), game.reveal_evt.clear(), game.next_evt.clear()
    game.asked_at = time.monotonic()
    ends = game.asked_at + SECONDS
    game.set_state("open")
    msg = await poster.send(embed=open_card(game, SECONDS), view=AnswerView(game, game.index))
    await refresh_panel(game)

    for tick in TICKS:  # live countdown and answer count until time is up or the host locks
        await wait_any([game.lock_evt], max(0.0, ends - tick - time.monotonic()))
        if game.lock_evt.is_set():
            break
        try:
            await msg.edit(embed=open_card(game, tick))
        except discord.HTTPException:
            pass
    else:
        await wait_any([game.lock_evt], max(0.0, ends - time.monotonic()))

    game.set_state("locked")
    await msg.edit(embed=locked_card(game), view=None)
    await refresh_panel(game)
    if game.host_mode:
        await wait_any([game.reveal_evt], HOST_TIMEOUT)
    else:
        await asyncio.sleep(2)

    # score this round
    winners = []
    for uid, (idx, at) in sorted(game.answers.items(), key=lambda kv: kv[1][1]):
        game.scores.setdefault(uid, 0)
        if idx == r.correct:
            game.streak[uid] = game.streak.get(uid, 0) + 1
            pts = 10 + max(0, SECONDS - int(at - game.asked_at))  # faster = more points
            bonus = STREAK_BONUS if game.streak[uid] >= STREAK_AT else 0
            game.scores[uid] += pts + bonus
            game.right[uid] = game.right.get(uid, 0) + 1
            winners.append(f"<@{uid}> +{pts}" + (f" \U0001F525+{bonus}" if bonus else ""))
        else:
            game.streak[uid] = 0
    for uid in list(game.streak):  # no answer also breaks a streak
        if uid not in game.answers:
            game.streak[uid] = 0

    counts = [0, 0, 0, 0]
    for idx, _ in game.answers.values():
        counts[idx] += 1
    game.set_state("revealed")
    await msg.edit(embed=reveal_card(game, winners), view=AnswerView(game, game.index, reveal=r, counts=counts))
    await refresh_panel(game)


async def reveal_winners(poster: Poster, game: Game) -> None:
    places = podium(game)
    if not places:
        await poster.send(embed=discord.Embed(title="\U0001F3C1 Quiz finished!", color=COLOR,
                                              description="Nobody scored this time. GG anyway!"))
        return
    await poster.send(embed=discord.Embed(
        title="\U0001F3C1 Quiz finished!", color=COLOR,
        description=f"All {game.total} questions done. Time for the winners... \U0001F941"))
    await asyncio.sleep(4)
    for place, users, pts in sorted(places, reverse=True):  # third place first
        e = discord.Embed(title=f"{MEDALS[place - 1]} {PLACE_NAMES[place - 1]}", color=COLOR,
                          description=f"## {mentions(users)}\n**{pts} points**")
        await poster.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        await asyncio.sleep(4)
    final = discord.Embed(title="\U0001F4CA Final scores", color=COLOR, description=scoreboard(game, 15)[:4000])
    final.set_footer(text=f"Right answer: 10 points + 1 per second left, +{STREAK_BONUS} for {STREAK_AT}+ in a row. "
                          "Play again with /osrsquiz")
    await poster.send(embed=final)
    lines = [f"{MEDALS[place - 1]} {mentions(users)} ({pts} points)" for place, users, pts in places]
    await poster.send(content="\U0001F389\U0001F451 Big shoutout to our OSRS quiz winners!\n" + "\n".join(lines)
                              + "\nGG everyone \U0001F44F",
                      allowed_mentions=discord.AllowedMentions(users=True))


async def run_game(poster: Poster, game: Game, intro_msg=None) -> None:
    try:
        await countdown_start(poster, game, intro_msg)
        for i in range(game.total):
            if game.stopped:
                break
            game.index = i
            await play_round(poster, game)
            if game.stopped:
                break
            if game.host_mode:
                await wait_any([game.next_evt], HOST_TIMEOUT)
            elif i + 1 < game.total:
                await asyncio.sleep(PAUSE)
        if game.stopped:
            end = discord.Embed(title="\u23F9\uFE0F Quiz stopped", color=COLOR, description=(
                f"Stopped after {game.index + 1} of {game.total} questions.\n\n**Scores**\n" + scoreboard(game, 15)))
            await poster.send(embed=end)
        else:
            await reveal_winners(poster, game)
    except Exception:
        log.exception("OSRS quiz crashed")
    finally:
        game.set_state("done")
        await refresh_panel(game)
        GAMES.pop(game.channel_id, None)


# ------------------------------------------------------------------ picking questions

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


async def pick_questions(store, count: int) -> list[Round]:
    """Text questions with about a third picture questions (boss, place, item) mixed in, options shuffled."""
    n_pics = min(len(PICTURE_QUESTIONS), round(count * PICTURE_SHARE))
    pics = await pick_from(store, "quiz:used_pics", PICTURE_QUESTIONS, n_pics, lambda q: q[3])
    text = await pick_from(store, "quiz:used", QUESTIONS, count - len(pics), lambda q: q[0])
    raw = [(q, a, w, None, CATEGORIES.get(q, "Trivia")) for q, a, w in text]
    raw += [(q, a, w, img, category_of(q)) for q, a, w, img in pics]
    random.shuffle(raw)
    rounds = []
    for q, a, w, img, cat in raw:
        options = [a, *w]
        random.shuffle(options)
        rounds.append(Round(q, options, options.index(a), img, cat))
    return rounds


# ------------------------------------------------------------------ command

async def send_panel(interaction: discord.Interaction, game: Game, followup: bool) -> None:
    if followup:
        msg = await interaction.followup.send(embed=panel_embed(game), view=HostPanel(game), ephemeral=True, wait=True)
        game.panel = msg.edit
    else:
        await interaction.response.send_message(embed=panel_embed(game), view=HostPanel(game), ephemeral=True)
        game.panel = interaction.edit_original_response


@app_commands.command(name="osrsquiz", description="Start an OSRS quiz: multiple choice, the host calls the answers")
@app_commands.describe(questions=f"How many questions (default {DEFAULT_COUNT}, max 25)",
                       host="You reveal each answer and move on with a private host panel (default on)",
                       panel="Get the host panel again for the quiz that is running",
                       stop="Stop the quiz that is running")
async def osrsquiz_cmd(interaction: discord.Interaction, questions: app_commands.Range[int, 1, 25] = DEFAULT_COUNT,
                       host: bool = True, panel: bool = False, stop: bool = False) -> None:
    if interaction.channel_id != QUIZ_CHANNEL_ID:
        await interaction.response.send_message(f"The quiz runs in <#{QUIZ_CHANNEL_ID}>.", ephemeral=True)
        return
    running = GAMES.get(interaction.channel_id)
    if stop or panel:
        if not running:
            await interaction.response.send_message("No quiz is running.", ephemeral=True)
            return
        from .bot import can_configure  # late import, bot.py imports this module
        if interaction.user.id != running.host_id and not can_configure(interaction):
            await interaction.response.send_message("Only the quiz host can do that.", ephemeral=True)
            return
        if panel:
            await send_panel(interaction, running, followup=False)
            return
        running.stopped = True
        running.lock_evt.set(), running.reveal_evt.set(), running.next_evt.set()
        await interaction.response.send_message("Stopping the quiz.", ephemeral=True)
        return
    if running:
        await interaction.response.send_message("A quiz is already running here. Jump in!", ephemeral=True)
        return
    game = Game(interaction.channel_id, interaction.user.id, await pick_questions(interaction.client.store, questions),
                host_mode=host)
    GAMES[interaction.channel_id] = game
    intro = discord.Embed(
        title="\u2694\uFE0F OSRS Quiz",
        description=f"{interaction.user.mention} is hosting a quiz with **{game.total} questions**!",
        color=COLOR)
    intro.add_field(name="\U0001F4DD How to play", value="Press A, B, C or D. One answer each!", inline=True)
    intro.add_field(name="\u23F3 Time", value=f"{SECONDS} seconds per question", inline=True)
    intro.add_field(name="\U0001F3C6 Points", value="10 per right answer + 1 per second left", inline=True)
    intro.add_field(name="\U0001F525 Streaks", value=f"{STREAK_AT} right in a row: +{STREAK_BONUS} per answer", inline=True)
    intro.add_field(name="\U0001F5BC\uFE0F Pictures", value="Name the boss, the place or the item", inline=True)
    intro.add_field(name="\U0001F451 Winners", value=f"Top {WINNERS} with the most points", inline=True)
    intro.set_footer(text="Get ready...")
    await interaction.response.send_message(embed=intro)
    intro_msg = None
    try:
        intro_msg = await interaction.original_response()
    except discord.HTTPException:
        pass
    if host:
        await send_panel(interaction, game, followup=True)
    task = asyncio.create_task(run_game(Poster(interaction), game, intro_msg))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


def setup_quiz(bot) -> None:
    bot.tree.add_command(osrsquiz_cmd)
