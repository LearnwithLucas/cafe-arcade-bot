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
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

import discord
from discord import app_commands

from . import quiz_event, quiz_questions
from .quiz_pictures import PICTURE_QUESTIONS, category_of
from .quiz_questions import QUESTIONS

log = logging.getLogger("tradingcow.quiz")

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
    stage: int = 0  # event round number (1 to 4); 0 for a normal quiz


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
    stages: list[tuple[str, str]] = field(default_factory=list)  # event rounds: (name, blurb); empty = no rounds
    prizes: list[str] = field(default_factory=list)  # 1st, 2nd, 3rd
    store: object = None  # the bot's store, to remember a running quiz across restarts
    open_card: object = None  # the question card that has answer buttons right now
    task: asyncio.Task | None = None
    img_url: str | None = None  # Discord's own link to the open card's attached picture, for the countdown edits
    private: bool = False  # test run: every message is only visible to the host

    @property
    def key(self) -> int:
        """Where the game is kept: per channel, or per host for a private test run."""
        return -self.host_id if self.private else self.channel_id

    @property
    def total(self) -> int:
        return len(self.rounds)

    @property
    def current(self) -> Round:
        return self.rounds[self.index]

    def stage_end(self, i: int) -> bool:
        """True after the last question of an event round (not the last round)."""
        return bool(self.stages) and i + 1 < self.total and self.rounds[i + 1].stage != self.rounds[i].stage

    def stage_size(self, stage: int) -> int:
        return sum(1 for x in self.rounds if x.stage == stage)

    def set_state(self, state: str) -> None:
        self.state = state
        self.changed.set()


GAMES: dict[int, Game] = {}
TASKS: set[asyncio.Task] = set()  # keep a reference so running games are never garbage collected


class Poster:
    """Posts in the channel; if the bot isn't allowed to (Missing Access, no Send Messages or Embed Links),
    it falls back to follow-ups on the /osrsquiz interaction, which need no channel permissions."""

    def __init__(self, interaction: discord.Interaction, game=None) -> None:
        self.interaction = interaction
        self.channel = interaction.channel
        self.use_followup = self.channel is None
        self.game = game

    async def send(self, **kwargs):
        if self.game is not None and self.game.private:  # test run: only the host sees it
            ix = self.game.panel_ix or self.interaction
            return await ix.followup.send(wait=True, ephemeral=True, **kwargs)
        if not self.use_followup:
            try:
                return await self.channel.send(**kwargs)
            except discord.Forbidden:
                log.warning("Quiz: no permission to post in channel %s, using interaction follow-ups",
                            getattr(self.channel, "id", "?"))
                self.use_followup = True
        # Follow-ups need a live interaction token, and a token only lasts 15 minutes. The host's latest panel
        # press is always fresh, so post through that one first (this is what crashed the live quiz).
        tokens = [self.game.panel_ix] if self.game is not None and self.game.panel_ix else []
        tokens.append(self.interaction)
        last_err = None
        for ix in tokens:
            try:
                return await ix.followup.send(wait=True, **kwargs)
            except discord.HTTPException as err:
                last_err = err
        raise last_err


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

QUIZ_ASSETS = Path(__file__).parent / "assets" / "quiz"


def local_image(url: str | None) -> Path | None:
    """The bundled copy of a wiki picture (assets/quiz), so Discord gets it as an attachment at once
    instead of fetching it from the wiki, which was slow during the live quiz."""
    if not url:
        return None
    stem = unquote(url.rsplit("/", 1)[-1]).replace("'", "").replace(" ", "_").rsplit(".", 1)[0]
    for ext in (".png", ".jpg"):
        path = QUIZ_ASSETS / (stem + ext)
        if path.exists():
            return path
    return None


def picture(r: Round) -> dict:
    """Extra send() arguments that attach the question's picture, if it is bundled."""
    path = local_image(r.image)
    return {"file": discord.File(path, filename="q" + path.suffix)} if path else {}


def _card(game: Game, r: Round, color: int) -> discord.Embed:
    n = game.index + 1
    e = discord.Embed(title=f"\u2753 Question {n} of {game.total}", color=color)
    if r.stage:
        e.set_author(name=f"Round {r.stage}: {game.stages[r.stage - 1][0]}")
    elif r.category != r.question:  # "Where is this?" already says it all
        e.set_author(name=r.category)
    if r.image:
        path = local_image(r.image)
        if game.img_url and game.state == "open":
            e.set_image(url=game.img_url)
        else:
            e.set_image(url=f"attachment://q{path.suffix}" if path else r.image)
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
    if game.state == "break":
        nxt_stage = game.rounds[game.index + 1].stage
        e.description = (f"\u2615 Break after round {nxt_stage - 1}. The top 3 is posted.\n\n"
                         f"Press **Start round {nxt_stage}** when everyone is back.")
        e.add_field(name="\U0001F4CA Standings (hidden from players)", value=scoreboard(game, 10)[:1024], inline=False)
        nr = game.rounds[game.index + 1]
        e.add_field(name="First question of the next round",
                    value=f"{nr.question}\n||{LETTERS[nr.correct]}. {nr.options[nr.correct]}||", inline=False)
        return e
    end_stage = game.stage_end(game.index)
    status = {"starting": "\u23F3 Starting soon", "open": "\U0001F7E2 Answers open, time is running",
              "revealed": "\u2705 Answer shown. Press **Show winners** when you're ready" if last
              else f"\u2705 Answer shown. Press **End round {r.stage}** for the break" if end_stage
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
        if game.state in ("lobby", "break"):
            label = "Start quiz" if game.state == "lobby" else f"Start round {game.rounds[game.index + 1].stage}"
            nxt = discord.ui.Button(label=label, emoji="\u25B6\uFE0F", style=discord.ButtonStyle.success)
            nxt.callback = self._start
        else:
            end_stage = game.stage_end(game.index)
            label = "Show winners" if last else f"End round {game.current.stage}" if end_stage else "Next question"
            nxt = discord.ui.Button(label=label, emoji="\U0001F3C6" if last else "\u2615" if end_stage else "\u27A1\uFE0F",
                                    style=discord.ButtonStyle.success, disabled=game.state != "revealed")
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
    except Exception:
        log.info("Quiz: could not repost the host panel (token expired?), use /brainbattle panel:True", exc_info=True)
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
    e = discord.Embed(title="\u2694\uFE0F Starting in 3...", color=COLOR)
    msg = await poster.send(embed=e)
    for k in (2, 1):
        await asyncio.sleep(1)
        e.title = f"\u2694\uFE0F Starting in {k}..."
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
    msg = await poster.send(embed=open_card(game, SECONDS), view=AnswerView(game, game.index), **picture(game.current))
    game.open_card = msg
    try:
        game.img_url = msg.embeds[0].image.url if msg.embeds and msg.embeds[0].image else None
    except Exception:
        game.img_url = None
    if not game.private:
        await remember(game)
    await repost_panel(game)

    pending: asyncio.Task | None = None

    async def tick_edit(left: int) -> None:
        try:
            await msg.edit(embed=open_card(game, left))  # the attachment stays on the message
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
    game.open_card = None
    game.img_url = None
    if pending and not pending.done():
        pending.cancel()
    rows, wrong = score_round(game)
    # Chat moves fast during an event, so the answer card is posted fresh at the bottom and the question
    # card above is removed. If posting fails, the old card is edited in place instead.
    try:
        await poster.send(embed=answer_card(game, rows, wrong), allowed_mentions=discord.AllowedMentions.none(),
                          **picture(game.current))
        try:
            await msg.delete()
        except discord.HTTPException:
            await msg.edit(embed=answer_card(game, rows, wrong), view=None)
    except discord.HTTPException:
        await msg.edit(embed=answer_card(game, rows, wrong), view=None)
    game.set_state("revealed")
    await repost_panel(game)


async def round_intro(poster: Poster, game: Game, stage: int) -> None:
    name, blurb = game.stages[stage - 1]
    e = discord.Embed(title=f"\U0001F384 Round {stage} of {len(game.stages)}: {name}", color=COLOR,
                      description=f"{blurb}\n\n**{game.stage_size(stage)} questions**")
    await poster.send(embed=e)
    await asyncio.sleep(3)


async def break_card(poster: Poster, game: Game) -> None:
    """Between rounds: only the top 3 names, no points, so the race stays exciting."""
    stage = game.current.stage
    places = podium(game)
    top = "\n".join(f"{MEDALS[place - 1]} {mentions(users)}" for place, users, _ in places) or "Nobody has scored yet!"
    e = discord.Embed(title=f"\u2615 Break time! Round {stage} is done", color=COLOR,
                      description=f"**Top 3 so far**\n{top}\n\nPoints stay secret until the end. "
                                  f"Round {stage + 1} starts when the host is ready.")
    await poster.send(embed=e, allowed_mentions=discord.AllowedMentions.none())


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
        prize = f"\n\U0001F4B0 Wins **{game.prizes[place - 1]}**" if place <= len(game.prizes) else ""
        e = discord.Embed(title=f"{MEDALS[place - 1]} {PLACE_NAMES[place - 1]}", color=COLOR,
                          description=f"## {mentions(users)}\n**{pts} points**{prize}")
        await poster.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        await asyncio.sleep(4)
    final = discord.Embed(title="\U0001F4CA Final scores", color=COLOR, description=scoreboard(game, 15)[:4000])
    final.set_footer(text="Play again with /osrsquiz")
    await poster.send(embed=final)
    lines = [f"{MEDALS[place - 1]} {mentions(users)} ({pts} points)"
             + (f" wins **{game.prizes[place - 1]}**" if place <= len(game.prizes) else "")
             for place, users, pts in places]
    who = "Santa's Christmas Brain Battle" if game.stages else "OSRS quiz"
    await poster.send(content=f"\U0001F389\U0001F451 Big shoutout to our {who} winners!\n" + "\n".join(lines)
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
        if game.stages:
            await round_intro(poster, game, game.rounds[0].stage)
        await countdown_start(poster)
        for i in range(game.total):
            if game.stopped:
                break
            game.index = i
            try:
                await play_round(poster, game)
            except asyncio.CancelledError:
                raise
            except Exception:  # one failed question must never end the whole quiz
                log.exception("Quiz: question %s failed, carrying on", i + 1)
                game.open_card = None
                game.set_state("revealed")
                await repost_panel(game)
            if game.stopped:
                break
            if game.host_mode:
                await wait_any([game.next_evt], HOST_TIMEOUT)
            elif i + 1 < game.total:
                await asyncio.sleep(PAUSE)
            if game.stopped:
                break
            if game.stage_end(i):  # break between event rounds: top 3 only, host starts the next round
                await break_card(poster, game)
                game.start_evt.clear()
                game.set_state("break")
                await repost_panel(game)
                await wait_any([game.start_evt], LOBBY_TIMEOUT if game.host_mode else PAUSE * 4)
                if game.stopped:
                    break
                await round_intro(poster, game, game.rounds[i + 1].stage)
                await countdown_start(poster)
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
        await forget(game.store)
        if game.panel_msg:
            try:
                await game.panel_msg.edit(embed=panel_embed(game), view=None)
            except discord.HTTPException:
                pass
        GAMES.pop(game.key, None)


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


def event_questions(start_round: int = 1) -> list[Round]:
    """The Brain Battle set: questions in the written order per round, answer options shuffled."""
    out = []
    for stage, (_, _, questions) in enumerate(quiz_event.ROUNDS, start=1):
        if stage < start_round:  # restart part-way, e.g. after a crash
            continue
        for q, a, w, img in questions:
            options = [a, *w]
            random.shuffle(options)
            out.append(Round(q, options, options.index(a), img, f"Round {stage}", stage))
    return out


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


RUN_KEY = "quiz:running"
RESTART_NOTE = ("\u23F9\uFE0F **The quiz was stopped because TradingCow restarted.** "
                "A quiz admin can start a new one with /brainbattle or /osrsquiz.")


async def remember(game: Game) -> None:
    """Note the running quiz (channel and open card) so a restart can close it cleanly."""
    if game.store:
        card = getattr(game.open_card, "id", 0) or 0
        try:  # the database can be busy (price collector writing): never let that stop the quiz
            await game.store.set(RUN_KEY, f"{game.channel_id}:{card}")
        except Exception:
            log.warning("Quiz: could not save the running quiz", exc_info=True)


async def forget(store) -> None:
    if store:
        try:
            await store.set(RUN_KEY, "")
        except Exception:
            log.warning("Quiz: could not clear the running quiz", exc_info=True)


def stop_game(game: Game) -> None:
    game.stopped = True
    game.lock_evt.set(), game.next_evt.set(), game.start_evt.set()


async def shutdown_quizzes(bot) -> None:
    """Called when TradingCow shuts down (every deploy or restart): end running quizzes with a clear note."""
    for game in list(GAMES.values()):
        card = game.open_card
        if game.task and not game.task.done():  # end the game loop at once, no more cards
            game.task.cancel()
            await asyncio.wait([game.task], timeout=3)
        game.open_card = card
        if game.private:  # a private test run leaves nothing in the channel
            continue
        channel = bot.get_channel(game.channel_id)
        try:
            if game.open_card:
                await game.open_card.edit(view=None)
            if channel:
                await channel.send(RESTART_NOTE)
        except discord.HTTPException:
            continue
        await forget(game.store)
    GAMES.clear()


async def recover_after_restart(bot) -> None:
    """On start-up: if a quiz was still running when the bot went down without a clean shutdown,
    remove its answer buttons and post the note."""
    raw = await bot.store.get(RUN_KEY) or ""
    if not raw:
        return
    await forget(bot.store)
    try:
        channel_id, card_id = (int(x) for x in raw.split(":"))
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        if card_id:
            try:
                card = await channel.fetch_message(card_id)
                await card.edit(view=None)
            except discord.HTTPException:
                pass
        await channel.send(RESTART_NOTE)
    except Exception:
        log.warning("Quiz: could not close the quiz from before the restart", exc_info=True)


async def carry_over(channel, before_round: int) -> tuple[dict[int, int], dict[int, int]]:
    """Points from the answer cards already in the channel (rounds before before_round), so a Brain Battle
    restarted with start_round keeps everyone's score. Reads back to the last rules card."""
    import re
    pts: dict[int, int] = {}
    right: dict[int, int] = {}
    pat = re.compile(r"<@!?(\d+)>\s+\*\*\+(\d+)\*\*")
    try:
        async for m in channel.history(limit=5000):
            if not m.author.bot or not m.embeds:
                continue
            e = m.embeds[0]
            if e.title == quiz_event.TITLE and "Round 1:" in (e.description or ""):
                break  # the rules card of a fresh start (round 1): this quiz started here
            author = e.author.name if e.author else ""
            if not (e.title or "").startswith("\u2753 Question") or "The right answer is" not in (e.description or ""):
                continue
            mm = re.match(r"Round (\d+):", author or "")
            if not mm or int(mm.group(1)) >= before_round:
                continue
            for uid, p in pat.findall(e.description):
                pts[int(uid)] = pts.get(int(uid), 0) + int(p)
                right[int(uid)] = right.get(int(uid), 0) + 1
    except Exception:
        log.warning("Quiz: could not read earlier answer cards", exc_info=True)
    return pts, right


async def start_quiz(interaction: discord.Interaction, event: bool, questions: int, host: bool, panel: bool,
                     private: bool = False, start_round: int = 1) -> None:
    """Shared by /osrsquiz (random questions) and /brainbattle (the 4-round event): same lobby, cards and panel."""
    # The quiz runs in whichever channel a quiz admin starts it.
    if not await is_quiz_admin(interaction):
        await interaction.response.send_message("Only quiz admins can start or run the quiz. "
                                                "Just press the answer buttons to play!", ephemeral=True)
        return
    running = GAMES.get(-interaction.user.id if private else interaction.channel_id)
    if panel:
        if not running:
            await interaction.response.send_message("No quiz is running.", ephemeral=True)
            return
        await send_panel(interaction, running)
        return
    if running:
        await interaction.response.send_message("A quiz is already running here. Jump in!", ephemeral=True)
        return
    host_line = f"Hosted by {interaction.user.mention}"
    if event:
        game = Game(interaction.channel_id, interaction.user.id, event_questions(start_round), host_mode=host,
                    stages=[(name, blurb) for name, blurb, _ in quiz_event.ROUNDS], prizes=list(quiz_event.PRIZES))
        intro = discord.Embed(title=quiz_event.TITLE, color=COLOR, description=(
            f"**{quiz_event.SUBTITLE}**\n{host_line}: **{len(game.stages)} rounds, {game.total} questions**, "
            "all about OSRS and The Safespot!\n\n"
            + "\n".join(f"\U0001F384 Round {k}: {name} ({game.stage_size(k)})"
                        for k, (name, _) in enumerate(game.stages, start=1) if k >= start_round)
            + "\n\u2615 A short break after every round, with the top 3 so far"))
        winners = "  ".join(f"{MEDALS[k]} {p}" for k, p in enumerate(game.prizes))
    else:
        game = Game(interaction.channel_id, interaction.user.id, await pick_questions(interaction.client.store, questions),
                    host_mode=host)
        intro = discord.Embed(title="\u2694\uFE0F OSRS Quiz", color=COLOR, description=(
            f"**Random OSRS questions**\n{host_line}: **{game.total} questions**, all about OSRS!\n\n"
            "\U0001F5BC\uFE0F About a third come with a picture: name the boss, the place or the item"))
        winners = f"The top {WINNERS} with the most points"
    game.store = interaction.client.store
    game.private = private
    if event and start_round > 1 and not private and interaction.channel is not None:
        game.scores, game.right = await carry_over(interaction.channel, start_round)
    GAMES[game.key] = game
    if private:
        intro.title = "\U0001F9EA TEST RUN (only you can see this)  \u00b7  " + intro.title
    else:
        await remember(game)
    intro.add_field(name="\U0001F3C6 Prizes" if event else "\U0001F3C6 Winners", value=winners, inline=False)
    intro.add_field(name="\U0001F4DD How to play", value="Press A, B, C or D. You can switch, only your last answer counts",
                    inline=True)
    intro.add_field(name="\u23F3 Time", value=f"{SECONDS} seconds per question", inline=True)
    intro.add_field(name="\U0001F3AF Points", value="Right answer: 10 + up to 20 for speed. Fastest three get +5, +3, +1",
                    inline=True)
    intro.add_field(name="\U0001F525 Streaks", value=f"{STREAK_AT} right in a row: +{STREAK_BONUS} per answer", inline=True)
    intro.add_field(name="\U0001F501 Switching", value=f"-{SWITCH_COST} points every time you switch", inline=True)
    intro.add_field(name="\U0001F451 Totals", value="Kept secret until the podium at the end", inline=True)
    intro.set_footer(text="Waiting for the host to start the quiz..." if host else "Starting in a moment...")
    await interaction.response.send_message(embed=intro, ephemeral=private)
    intro_msg = None
    try:
        intro_msg = await interaction.original_response()
    except discord.HTTPException:
        pass
    if host:
        game.panel_ix = interaction  # the panel is posted with each question
    task = asyncio.create_task(run_game(Poster(interaction, game), game, intro_msg))
    game.task = task
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)


@app_commands.command(name="osrsquiz", description="Start a quiz with random OSRS questions (quiz admins)")
@app_commands.describe(questions=f"How many questions (default {DEFAULT_COUNT}, max 25)",
                       host="You move on to each next question with a private host panel (default on)",
                       panel="Get the host panel again for the quiz that is running")
async def osrsquiz_cmd(interaction: discord.Interaction, questions: app_commands.Range[int, 1, 25] = DEFAULT_COUNT,
                       host: bool = True, panel: bool = False) -> None:
    await start_quiz(interaction, False, questions, host, panel)


@app_commands.command(name="brainbattle", description="Start Santa's Christmas Brain Battle: 4 rounds (quiz admins)")
@app_commands.describe(host="You move on with a private host panel (default on)",
                       panel="Get the host panel again for the quiz that is running",
                       start_round="Start at this round instead of round 1 (to pick up after a crash)")
async def brainbattle_cmd(interaction: discord.Interaction, host: bool = True, panel: bool = False,
                          start_round: app_commands.Range[int, 1, 4] = 1) -> None:
    await start_quiz(interaction, True, 0, host, panel, start_round=start_round)


@app_commands.command(name="brainbattletest", description="Private test run of the Brain Battle: only you see it")
async def brainbattletest_cmd(interaction: discord.Interaction) -> None:
    await start_quiz(interaction, True, 0, True, False, private=True)


@app_commands.command(name="quizstop", description="Stop the quiz that is running (quiz admins)")
async def quizstop_cmd(interaction: discord.Interaction) -> None:
    if not await is_quiz_admin(interaction):
        await interaction.response.send_message("Only quiz admins can stop the quiz.", ephemeral=True)
        return
    running = (GAMES.get(-interaction.user.id) or GAMES.get(interaction.channel_id)
               or next(iter(GAMES.values()), None))
    if not running:
        await interaction.response.send_message("No quiz is running.", ephemeral=True)
        return
    stop_game(running)
    await interaction.response.send_message("Stopping the quiz.", ephemeral=True)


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
    bot.tree.add_command(brainbattle_cmd)
    bot.tree.add_command(brainbattletest_cmd)
    bot.tree.add_command(quizstop_cmd)
    bot.tree.add_command(quizadmin_cmd)
