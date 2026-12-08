"""Clan event announcements for TradingCow.

Times in the text use Discord timestamps ({start:F}, {start:R}, {start:t}), so every member sees
the event in their own time zone. Scheduling itself is in Amsterdam time.
If an event's text changes after it was posted, the bot edits the posted message (no new ping).

Each event in EVENTS is posted once, with @everyone and its image, in the events channel.
It goes out at its post time (Amsterdam), or as soon as the bot is up after that time,
but never after the event has started. Add the next day of the calendar to EVENTS.
"""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import discord
from discord.ext import tasks

log = logging.getLogger("tradingcow.events")

TZ = ZoneInfo("Europe/Amsterdam")
ASSETS = Path(__file__).with_name("assets")
# Default: the clan's events channel (it held the Skill of the Week board). Override with an env var.
EVENTS_CHANNEL_ID = int(os.getenv("TC_EVENTS_CHANNEL_ID", "1560197183670853682"))


@dataclass(frozen=True)
class ClanEvent:
    key: str        # unique, so each event posts once
    post_at: str    # "YYYY-MM-DD HH:MM", Amsterdam time
    starts_at: str  # "YYYY-MM-DD HH:MM", Amsterdam time; nothing posts after this
    text: str
    image: str | None = None  # file name in assets/


DAY2_TEXT = """\U0001F384 **DAY 2 – ELF'S 20-MINUTE GRIND!** \U0001F384

\U0001F4C5 {start:F} ({start:R})

\U0001F4CD Meeting Point: Clan Hall – World 317

\U0001F385 **The Challenge:**
A random skill will be chosen, and you'll have 20 minutes to gain as much XP as possible!

The elves have been working hard in Santa's workshop, but now it's time to see who can grind the hardest! \U0001F381

\U0001F3C6 **PRIZES:**
\U0001F947 1st Place – 3M
\U0001F948 2nd Place – 2M
\U0001F949 3rd Place – 1M

\U0001F384 "No time for Christmas cookies, elves! Every XP counts, and Santa doesn't reward slackers!" \U0001F385
@everyone"""

DAY2_SOON_TEXT = """\u23F0 **Elf's 20-Minute Grind starts in 30 minutes!** \U0001F384

\U0001F4CD Clan Hall \u2013 World 317 at {start:t}. A random skill, 20 minutes, most XP wins 3M, 2M or 1M. \U0001F3C6
@everyone"""

EVENTS: list[ClanEvent] = [
    ClanEvent(
        key="xmas2026:day2",
        post_at=os.getenv("TC_EVENT_DAY2_POST_AT", "2026-12-08 14:00"),  # posts as soon as the bot is up
        starts_at="2026-12-08 23:30",
        text=DAY2_TEXT,
        image="12-days-of-christmas.jpg",
    ),
    ClanEvent(
        key="xmas2026:day2:soon",
        post_at="2026-12-08 23:00",
        starts_at="2026-12-08 23:30",
        text=DAY2_SOON_TEXT,
    ),
]


def _ts(local: str) -> float:
    return datetime.strptime(local, "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()


class _Stamp:
    """Formats as a Discord timestamp: f"{s:F}" gives <t:UNIX:F>, shown in each reader's own time zone."""

    def __init__(self, unix: int) -> None:
        self.unix = unix

    def __format__(self, style: str) -> str:
        return f"<t:{self.unix}:{style or 'f'}>"


def render(ev: ClanEvent) -> str:
    return ev.text.format(start=_Stamp(int(_ts(ev.starts_at))))


def _rev(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def due(events: list[ClanEvent], now: float) -> list[ClanEvent]:
    """Events whose post time has passed and that have not started yet."""
    return [e for e in events if _ts(e.post_at) <= now < _ts(e.starts_at)]


class EventsMixin:
    """Mixed into TradingCow. Needs self.store, self.get_channel and self.fetch_channel."""

    @tasks.loop(minutes=1)
    async def events_loop(self) -> None:
        now = datetime.now(TZ).timestamp()
        for ev in due(EVENTS, now):
            text = render(ev)
            try:
                if not await self.store.get(f"event:{ev.key}"):
                    msg = await self.post_event(ev, text)
                    await self.store.set(f"event:{ev.key}", str(int(now)))
                    await self.store.set(f"event:{ev.key}:msg", str(msg.id))
                    await self.store.set(f"event:{ev.key}:rev", _rev(text))
                    log.info("Posted clan event %s", ev.key)
                elif await self.store.get(f"event:{ev.key}:rev") != _rev(text):
                    await self.update_event(ev, text)
                    await self.store.set(f"event:{ev.key}:rev", _rev(text))
                    log.info("Updated clan event %s", ev.key)
            except Exception:
                log.exception("Could not post or update clan event %s", ev.key)  # retried next minute

    @events_loop.before_loop
    async def _events_wait(self) -> None:
        await self.wait_until_ready()

    async def events_channel(self):
        return self.get_channel(EVENTS_CHANNEL_ID) or await self.fetch_channel(EVENTS_CHANNEL_ID)

    async def post_event(self, ev: ClanEvent, text: str) -> discord.Message:
        ch = await self.events_channel()
        kwargs = {}
        if ev.image:
            kwargs["file"] = discord.File(ASSETS / ev.image)
        return await ch.send(text, allowed_mentions=discord.AllowedMentions(everyone=True), **kwargs)

    async def update_event(self, ev: ClanEvent, text: str) -> None:
        """Edit the posted message in place. Messages posted before ids were stored are found by their first line."""
        ch = await self.events_channel()
        raw = await self.store.get(f"event:{ev.key}:msg")
        msg = None
        if raw:
            try:
                msg = await ch.fetch_message(int(raw))
            except discord.NotFound:
                msg = None
        if msg is None:
            first = text.split("\n", 1)[0]
            async for m in ch.history(limit=100):
                if m.author.id == self.user.id and m.content.split("\n", 1)[0] == first:
                    msg = m
                    break
        if msg is None:
            log.warning("Clan event %s: posted message not found, nothing edited", ev.key)
            return
        await msg.edit(content=text)
        await self.store.set(f"event:{ev.key}:msg", str(msg.id))


def setup_events(bot) -> None:
    bot.events_loop.start()
