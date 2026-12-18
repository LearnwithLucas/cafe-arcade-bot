"""OSRS quiz for TradingCow: /osrsquiz starts a round of multiple-choice questions with answer buttons.

Flow per question: the card counts down for 20 seconds while people answer with the A to D buttons. Players
can switch answers; only the last one counts and every switch costs points. When time is up the card shows
the right answer and who got it right, fastest first, on the same card. Totals stay
hidden from players until the podium; the host sees them in the host panel.
In host mode (the default) the host moves on with a private host panel, which is reposted at the bottom
after every question so it never scrolls away. With host off the quiz moves on by itself.

Scoring for a right answer: 10 points, up to 20 more for speed, +5/+3/+1 for the fastest three, +5 on a
streak of 3 or more, minus 2 per switch. At the end the top 3 are revealed one by one, third place first.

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
TICKS = (20, 15, *range(10, 0, -1))  # seconds left at which the card updates: 20, 15, then every second from 10

# Quiz admins: only they can start, stop or host a quiz. The owner is always an admin and is the only one
# who can add or remove admins (/quizadmin). Added admins are kept in the bot's store.
QUIZ_OWNER_ID = 1141661962929975326
ADMINS_KEY = "quiz:admins"


async def quiz_admins(store) -> set[int]:
    raw = await store.get(ADMINS_KEY) or ""
    return {QUIZ_OWNER_ID} | {int(x) for x in raw.split(",") if x.strip().isdigit()}


async def is_quiz_admin(interaction: discord.Interaction) -> bool:
    return interaction.user.id in await quiz_admins(interaction.client.store)
PAUSE = 5  # host off: seconds between the reveal and the next question
LOBBY_TIMEOUT = 3600  # host mode: the quiz waits up to an hour for the host to press Start
HOST_TIMEOUT = 300  # host on: reveal or move on by itself if the host does nothing for 5 minutes
STREAK_AT, STREAK_BONUS = 3, 5
BASE, SPEED = 10, 20  # right answer: BASE plus up to SPEED for answering fast
FASTEST = (5, 3, 1)  # extra points for the first, second and third right answer of a round
SWITCH_COST = 2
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
    state: str = "lobby"  # lobby, starting, open, locked, revealed, done
    scores: dict[int, int] = field(default_factory=dict)
    right: dict[int, int] = field(default_factory=dict)
    streak: dict[int, int] = field(default_factory=dict)
    answers: dict[int, tuple[int, float]] = field(default_factory=dict)  # user -> (last option, when)
    switches: dict[int, int] = field(default_factory=dict)  # user -> times switched this round
    asked_at: float = 0.0
    lock_evt: asyncio.Event = field(default_factory=asyncio.Event)
    next_evt: asyncio.Event = field(default_factory=asyncio.Event)
    start_evt: asyncio.Event = field(default_factory=asyncio.Event)
    changed: asyncio.Event = field(default_factory=asyncio.Event)  # set whenever state or index changes
    panel_ix: discord.Interaction | None = None  # latest host interaction; its token posts the panel (15 min)
    panel_msg: object = None  # the panel message on screen now, deleted when a new one is posted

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

def _card(game: Game, r: Round, color: int) -> discord.Embed:
    n = game.index + 1
    e = discord.Embed(title=f"\u2753 Question {n} of {game.total}", color=color)
    if r.category != r.question:  # "Where is this?" already says it all
        e.set_author(name=r.category)
    if r.image:
        e.set_image(url=r.image)
    e.set_footer(text=f"{progress_bar(n, game.total)}  {n}/{game.total}")
    return e


def _options(r: Round) -> str:
    return "\n".join(f"{KEYCAPS[i]}  {o}" for i, o in enumerate(r.options))


def open_card(game: Game, left: int) -> discord.Embed:
    r = game.current
    e = _card(game, r, COLOR)
    e.description = f"### {r.question}\n\n{_options(r)}"
    clock = "\u23F0" if left <= 5 else "\u23F3"
    e.add_field(name=f"{clock} Time left", value=f"**{left} second{'s' if left != 1 else ''}**", inline=True)
    e.add_field(name="\U0001F64B Answered", value=f"**{len(game.answers)}**", inline=True)
    return e


def answer_card(game: Game, rows: list[str], wrong: int) -> discord.Embed:
    """After time is up the same card shows the right answer and who got it, fastest first. Running totals
    stay hidden until the podium, to keep it exciting."""
    r = game.current
    e = _card(game, r, GREEN)
    e.description = (f"### {r.question}\n\n\u2705 The right answer is **{LETTERS[r.correct]}. {r.options[r.correct]}**\n\n"
                     + ("**Got it right, fastest first**\n" + "\n".join(rows) if rows else "Nobody got this one!"))
    if wrong:
        e.description += f"\n\n\u274C {wrong} got it wrong"
    e.description = e.description[:4096]
    if not game.host_mode and game.index + 1 < game.total:
        e.set_footer(text=f"{e.footer.text}  \u00b7  Next question in {PAUSE} seconds")
    return e


class AnswerView(discord.ui.View):
    """Four letter buttons. Players can switch: the last answer counts, every switch costs SWITCH_COST."""

    def __init__(self, game: Game, round_index: int):
        super().__init__(timeout=None)
        self.game, self.round_index = game, round_index
        for i in range(4):
            btn = discord.ui.Button(label=LETTERS[i], style=discord.ButtonStyle.primary)
            btn.callback = self._answer(i)
            self.add_item(btn)

    def _answer(self, i: int):
        async def callback(interaction: discord.Interaction) -> None:
            g = self.game
            uid = interaction.user.id
            if g.state != "open" or g.index != self.round_index:
                await interaction.response.send_message("Too late, time is up for this one.", ephemeral=True)
                return
            prev = g.answers.get(uid)
            if prev and prev[0] == i:
                await interaction.response.send_message(f"You already picked **{LETTERS[i]}**.", ephemeral=True)
                return
            g.answers[uid] = (i, time.monotonic())
            if prev:
                g.switches[uid] = g.switches.get(uid, 0) + 1
                k = g.switches[uid]
                await interaction.response.send_message(
                    f"Switched to **{LETTERS[i]}. {g.current.options[i]}**. Only your last answer counts. "
                    f"Switching costs {SWITCH_COST} points each time (so far: -{k * SWITCH_COST}).", ephemeral=True)
            else:
                await interaction.response.send_message(
                    f"Locked in: **{LETTERS[i]}. {g.current.options[i]}**. You can still switch, "
                    f"but each switch costs {SWITCH_COST} points.", ephemeral=True)
        return callback


# ------------------------------------------------------------------ host panel

def panel_embed(game: Game) -> discord.Embed:
    e = discord.Embed(title="\U0001F3A4 Host panel (only you can see this)", color=0x5865F2)
    if game.state == "done":
        e.description = "The quiz is over. Thanks for hosting!"
        return e
    r = game.current
    last = game.index + 1 >= game.total
    if game.state == "lobby":
        e.description = ("The rules are posted. Nothing has started yet.\n\n"
                         "Press **Start quiz** when everyone is in the channel.")
        r0 = game.rounds[0]
        e.add_field(name="First question", value=f"{r0.question}\n||{LETTERS[r0.correct]}. {r0.options[r0.correct]}||",
                    inline=False)
        return e
    status = {"starting": "\u23F3 Starting soon", "open": "\U0001F7E2 Answers open, time is running",
              "revealed": "\u2705 Answer shown. Press **Show winners** when you're ready" if last
              else "\u2705 Answer shown. Press **Next question** when you're ready"}.get(game.state, "")
    e.description = (f"**Question {game.index + 1} of {game.total}**  \u00b7  {r.category}\n{r.question}\n"
                     f"Answer: ||**{LETTERS[r.correct]}. {r.options[r.correct]}**||\n\n{status}")
    if game.scores:
        e.add_field(name="\U0001F4CA Standings (hidden from players)", value=scoreboard(game, 10)[:1024], inline=False)
    if not last:
        nr = game.rounds[game.index + 1]
        e.add_field(name="Coming up next", value=f"{nr.question}\n||{LETTERS[nr.correct]}. {nr.options[nr.correct]}||",
                    inline=False)
    return e


class HostPanel(discord.ui.View):
    def __init__(self, game: Game) -> None:
        super().__init__(timeout=None)
        self.game = game
        last = game.index + 1 >= game.total
        if game.state == "lobby":
            nxt = discord.ui.Button(label="Start quiz", emoji="\u25B6\uFE0F", style=discord.ButtonStyle.success)
            nxt.callback = self._start
        else:
            nxt = discord.ui.Button(label="Show winners" if last else "Next question",
                                    emoji="\U0001F3C6" if last else "\u27A1\uFE0F", style=discord.ButtonStyle.success,
                                    disabled=game.state != "revealed")
            nxt.callback = self._next
        stop = discord.ui.Button(label="Stop quiz", emoji="\u23F9\uFE0F", style=discord.ButtonStyle.danger,
                                 disabled=game.state == "done")
        stop.callback = self._stop
        self.add_item(nxt)
        self.add_item(stop)

    async def _guard(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.game.host_id and not await is_quiz_admin(interaction):
            await interaction.response.send_message("Only the quiz host can use this.", ephemeral=True)
            return False
        await interaction.response.defer()  # no new message; the game reposts the panel itself
        self.game.panel_ix = interaction  # fresh token for the next reposts
        return True

    async def _start(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            self.game.start_evt.set()

    async def _next(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            self.game.next_evt.set()

    async def _stop(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction):
            g = self.game
            g.stopped = True
            g.lock_evt.set(), g.next_evt.set(), g.start_evt.set()


async def repost_panel(game: Game) -> None:
    """Post a fresh host panel at the bottom of the channel and delete the old one."""
    if not game.host_mode or not game.panel_ix:
        return
    try:
        new = await game.panel_ix.followup.send(embed=panel_embed(game), view=HostPanel(game), ephemeral=True,
                                                wait=True)
    except discord.HTTPException:
        log.info("Quiz: could not repost the host panel (token expired?), use /osrsquiz panel:True")
        return
    old, game.panel_msg = game.panel_msg, new
    if old:
        try:
            await old.delete()
        except discord.HTTPException:
            pass


# ------------------------------------------------------------------ the game

async def wait_any(events: list[asyncio.Event], timeout: float) -> None:
    waiters = [asyncio.create_task(e.wait()) for e in events]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()


async def countdown_start(poster: Poster) -> None:
    """A fresh 3, 2, 1 message at the bottom, so nobody misses the start."""
    e = discord.Embed(title="\u2694\uFE0F The OSRS quiz starts in 3...", color=COLOR)
    msg = await poster.send(embed=e)
    for k in (2, 1):
        await asyncio.sleep(1)
        e.title = f"\u2694\uFE0F The OSRS quiz starts in {k}..."
        try:
            await msg.edit(embed=e)
        except discord.HTTPException:
            pass
    await asyncio.sleep(1)
    e.title = "\u2694\uFE0F GO!"
    try:
        await msg.edit(embed=e)
    except discord.HTTPException:
        pass


def score_round(game: Game) -> tuple[list[str], int]:
    """Score the last answers, fastest first. Returns the results lines and how many got it wrong."""
    r = game.current
    rows, wrong, place = [], 0, 0
    for uid, (idx, at) in sorted(game.answers.items(), key=lambda kv: kv[1][1]):
        game.scores.setdefault(uid, 0)
        cost = game.switches.get(uid, 0) * SWITCH_COST
        if idx != r.correct:
            wrong += 1
            game.streak[uid] = 0
            game.scores[uid] = max(0, game.scores[uid] - cost)
            continue
        took = max(0.0, at - game.asked_at)
        speed = round(SPEED * max(0.0, SECONDS - took) / SECONDS)
        fast = FASTEST[place] if place < len(FASTEST) else 0
        game.streak[uid] = game.streak.get(uid, 0) + 1
        streak = STREAK_BONUS if game.streak[uid] >= STREAK_AT else 0
        pts = max(0, BASE + speed + fast + streak - cost)
        game.scores[uid] += pts
        game.right[uid] = game.right.get(uid, 0) + 1
        mark = MEDALS[place] if place < 3 else f"`{place + 1}.`"
        extra = (f"  \U0001F525+{streak}" if streak else "") + (f"  \U0001F501-{cost}" if cost else "")
        rows.append(f"{mark} <@{uid}>  **+{pts}**  ({took:.1f}s){extra}")
        place += 1
    for uid in list(game.streak):  # no answer also breaks a streak
        if uid not in game.answers:
            game.streak[uid] = 0
    return rows, wrong


async def play_round(poster: Poster, game: Game) -> None:
    game.answers, game.switches = {}, {}
    game.lock_evt.clear(), game.next_evt.clear()
    game.asked_at = time.monotonic()
    ends = game.asked_at + SECONDS
    game.set_state("open")
    msg = await poster.send(embed=open_card(game, SECONDS), view=AnswerView(game, game.index))
    await repost_panel(game)

    pending: asyncio.Task | None = None

    async def tick_edit(left: int) -> None:
        try:
            await msg.edit(embed=open_card(game, left))
        except discord.HTTPException:
            pass

    for tick in TICKS:  # live countdown and answer count
        await wait_any([game.lock_evt], max(0.0, ends - tick - time.monotonic()))
        if game.lock_evt.is_set():
            break
        # Edits run in the background so a slow or rate-limited edit never delays the timer.
        # If the previous edit is still busy this tick is skipped.
        if pending is None or pending.done():
            pending = asyncio.create_task(tick_edit(tick))
    else:
        await wait_any([game.lock_evt], max(0.0, ends - time.monotonic()))

    game.set_state("locked")
    if pending and not pending.done():
        pending.cancel()
    rows, wrong = score_round(game)
    # Chat moves fast during an event, so the answer card is posted fresh at the bottom and the question
    # card above is removed. If posting fails, the old card is edited in place instead.
    try:
        await poster.send(embed=answer_card(game, rows, wrong), allowed_mentions=discord.AllowedMentions.none())
        try:
            await msg.delete()
        except discord.HTTPException:
            await msg.edit(embed=answer_card(game, rows, wrong), view=None)
    except discord.HTTPException:
        await msg.edit(embed=answer_card(game, rows, wrong), view=None)
    game.set_state("revealed")
    await repost_panel(game)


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
    final.set_footer(text="Play again with /osrsquiz")
    await poster.send(embed=final)
    lines = [f"{MEDALS[place - 1]} {mentions(users)} ({pts} points)" for place, users, pts in places]
    await poster.send(content="\U0001F389\U0001F451 Big shoutout to our OSRS quiz winners!\n" + "\n".join(lines)
                              + "\nGG everyone \U0001F44F",
                      allowed_mentions=discord.AllowedMentions(users=True))


async def run_game(poster: Poster, game: Game, intro_msg=None) -> None:
    try:
        if game.host_mode:  # lobby: rules are up, the host starts it from the panel
            game.set_state("lobby")
            await repost_panel(game)
            await wait_any([game.start_evt], LOBBY_TIMEOUT)
            if game.stopped or not game.start_evt.is_set():
                await poster.send(embed=discord.Embed(title="\u23F9\uFE0F Quiz cancelled", color=COLOR,
                                                      description="The host closed the quiz before it started."))
                return
        game.set_state("starting")
        if intro_msg and intro_msg.embeds:
            e = intro_msg.embeds[0]
            e.set_footer(text="Started! Scroll down to play.")
            try:
                await intro_msg.edit(embed=e)
            except discord.HTTPException:
                pass
        await countdown_start(poster)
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
        if game.panel_msg:
            try:
                await game.panel_msg.edit(embed=panel_embed(game), view=None)
            except discord.HTTPException:
                pass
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

async def send_panel(interaction: discord.Interaction, game: Game) -> None:
    """/osrsquiz panel:True: a new panel now, and this command's token for the reposts after it."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    game.panel_ix = interaction
    old, game.panel_msg = game.panel_msg, await interaction.followup.send(
        embed=panel_embed(game), view=HostPanel(game), ephemeral=True, wait=True)
    if old:
        try:
            await old.delete()
        except discord.HTTPException:
            pass


@app_commands.command(name="osrsquiz", description="Start an OSRS quiz: multiple choice, the host moves it on")
@app_commands.describe(questions=f"How many questions (default {DEFAULT_COUNT}, max 25)",
                       host="You move on to each next question with a private host panel (default on)",
                       panel="Get the host panel again for the quiz that is running",
                       stop="Stop the quiz that is running")
async def osrsquiz_cmd(interaction: discord.Interaction, questions: app_commands.Range[int, 1, 25] = DEFAULT_COUNT,
                       host: bool = True, panel: bool = False, stop: bool = False) -> None:
    if interaction.channel_id != QUIZ_CHANNEL_ID:
        await interaction.response.send_message(f"The quiz runs in <#{QUIZ_CHANNEL_ID}>.", ephemeral=True)
        return
    if not await is_quiz_admin(interaction):
        await interaction.response.send_message("Only quiz admins can start or run the quiz. "
                                                "Just press the answer buttons to play!", ephemeral=True)
        return
    running = GAMES.get(interaction.channel_id)
    if stop or panel:
        if not running:
            await interaction.response.send_message("No quiz is running.", ephemeral=True)
            return
        if interaction.user.id != running.host_id and not await is_quiz_admin(interaction):
            await interaction.response.send_message("Only the quiz host can do that.", ephemeral=True)
            return
        if panel:
            await send_panel(interaction, running)
            return
        running.stopped = True
        running.lock_evt.set(), running.next_evt.set(), running.start_evt.set()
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
    intro.add_field(name="\U0001F4DD How to play", value="Press A, B, C or D. You can switch, only your last answer counts", inline=True)
    intro.add_field(name="\u23F3 Time", value=f"{SECONDS} seconds per question", inline=True)
    intro.add_field(name="\U0001F3C6 Points", value="Right answer: 10 + up to 20 for speed. Fastest three get +5, +3, +1", inline=True)
    intro.add_field(name="\U0001F525 Streaks", value=f"{STREAK_AT} right in a row: +{STREAK_BONUS} per answer", inline=True)
    intro.add_field(name="\U0001F501 Switching", value=f"-{SWITCH_COST} points every time you switch", inline=True)
    intro.add_field(name="\U0001F5BC\uFE0F Pictures", value="Name the boss, the place or the item", inline=True)
    intro.add_field(name="\U0001F451 Winners", value=f"Top {WINNERS} with the most points", inline=True)
    intro.set_footer(text="Waiting for the host to start the quiz..." if host else "Starting in a moment...")
    await interaction.response.send_message(embed=intro)
    intro_msg = None
    try:
        intro_msg = await interaction.original_response()
    except discord.HTTPException:
        pass
    if host:
        game.panel_ix = interaction  # the panel is posted with each question
    task = asyncio.create_task(run_game(Poster(interaction), game, intro_msg))
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


@app_commands.command(name="quizadmin", description="Owner only: add, remove or list quiz admins")
@app_commands.describe(action="What to do", user="Who (not needed for list)")
@app_commands.choices(action=[app_commands.Choice(name="add", value="add"),
                              app_commands.Choice(name="remove", value="remove"),
                              app_commands.Choice(name="list", value="list")])
async def quizadmin_cmd(interaction: discord.Interaction, action: str, user: discord.User | None = None) -> None:
    if interaction.user.id != QUIZ_OWNER_ID:
        await interaction.response.send_message("Only the quiz owner can manage quiz admins.", ephemeral=True)
        return
    store = interaction.client.store
    admins = await quiz_admins(store)
    if action != "list":
        if user is None:
            await interaction.response.send_message("Pick a user.", ephemeral=True)
            return
        if action == "add":
            admins.add(user.id)
        elif user.id == QUIZ_OWNER_ID:
            await interaction.response.send_message("The owner is always an admin.", ephemeral=True)
            return
        else:
            admins.discard(user.id)
        await store.set(ADMINS_KEY, ",".join(str(a) for a in sorted(admins - {QUIZ_OWNER_ID})))
    names = "\n".join(f"<@{a}>" + (" (owner)" if a == QUIZ_OWNER_ID else "") for a in sorted(admins))
    done = {"add": f"Added {user.mention if user else ''}. ", "remove": f"Removed {user.mention if user else ''}. ",
            "list": ""}[action]
    await interaction.response.send_message(f"{done}Quiz admins:\n{names}", ephemeral=True,
                                            allowed_mentions=discord.AllowedMentions.none())


def setup_quiz(bot) -> None:
    bot.tree.add_command(osrsquiz_cmd)
    bot.tree.add_command(quizadmin_cmd)
