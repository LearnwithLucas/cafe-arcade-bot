"""Clan event announcements for TradingCow.

Each event in EVENTS is posted once, with @everyone and its image, in the events channel.
It goes out at its post time (Amsterdam), or as soon as the bot is up after that time,
but never after the event has started. Add the next day of the calendar to EVENTS.
"""
from __future__ import annotations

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

\U0001F4C5 Tuesday, 8 December 2026 23:30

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

\U0001F4CD Clan Hall \u2013 World 317 at 23:30. A random skill, 20 minutes, most XP wins 3M, 2M or 1M. \U0001F3C6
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


def due(events: list[ClanEvent], now: float) -> list[ClanEvent]:
    """Events whose post time has passed and that have not started yet."""
    return [e for e in events if _ts(e.post_at) <= now < _ts(e.starts_at)]


class EventsMixin:
    """Mixed into TradingCow. Needs self.store, self.get_channel and self.fetch_channel."""

    @tasks.loop(minutes=1)
    async def events_loop(self) -> None:
        now = datetime.now(TZ).timestamp()
        for ev in due(EVENTS, now):
            if await self.store.get(f"event:{ev.key}"):
                continue
            try:
                await self.post_event(ev)
                await self.store.set(f"event:{ev.key}", str(int(now)))
                log.info("Posted clan event %s", ev.key)
            except Exception:
                log.exception("Could not post clan event %s", ev.key)  # retried next minute

    @events_loop.before_loop
    async def _events_wait(self) -> None:
        await self.wait_until_ready()

    async def post_event(self, ev: ClanEvent) -> None:
        ch = self.get_channel(EVENTS_CHANNEL_ID) or await self.fetch_channel(EVENTS_CHANNEL_ID)
        kwargs = {}
        if ev.image:
            kwargs["file"] = discord.File(ASSETS / ev.image)
        await ch.send(ev.text, allowed_mentions=discord.AllowedMentions(everyone=True), **kwargs)


def setup_events(bot) -> None:
    bot.events_loop.start()
