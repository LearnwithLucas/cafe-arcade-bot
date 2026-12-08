"""XP race for clan events (Elf's 20-Minute Grind): who gains the most XP in one skill in a set time.

Everyone in the clan's Wise Old Man group is tracked automatically. Nobody has to sign up.

The official hiscores only change when a player hops worlds or logs out. So a race goes:
1. A mod runs /grind start. The bot tells everyone to hop worlds now (so XP from before the race
   is on the hiscores) and counts down to GO.
2. At GO the clock starts. While players skill, the bot reads every member's XP: the start point.
   That is safe because nobody hops during the race, so the hiscores still show their start XP.
3. When time is up the bot tells everyone to stop and hop again, waits a few minutes, reads
   everyone again and posts everyone who gained XP, with the prizes.

/grind finish ends early (or reads the results again), /grind cancel stops it.
The race is saved in the database, so a restart or deploy in the middle picks it up again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from datetime import datetime

from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

from .sotw import API as WOM_API, GROUP_ID, USER_AGENT
from .sotw_tracker import Tracker

log = logging.getLogger("tradingcow.grind")

KEY = "grind:race"
GRIND_CHANNEL_ID = int(os.getenv("GRIND_CHANNEL_ID", "1560197183670853682"))  # all public race posts go here
COLOR = 0x2E8B57
START_HOP = int(os.getenv("GRIND_START_HOP_SECONDS", "120"))  # time to hop before GO
END_HOP = int(os.getenv("GRIND_END_HOP_SECONDS", "180"))      # how long the bot watches for hops after time's up
LATE_AFTER = int(os.getenv("GRIND_LATE_SECONDS", "60"))        # hops seen only after this are reported to the admin
WORKERS = 2      # parallel hiscores lookups
PACE = 1.0       # seconds each worker waits between lookups (about 90 seconds for 170 players)
# The admin picks the skill when running /grind start; no default, so nothing gives it away beforehand.
SKILLS = sorted(["Mining", "Woodcutting", "Fishing", "Thieving", "Agility", "Hunter", "Cooking", "Firemaking",
                 "Smithing", "Crafting", "Fletching", "Runecraft", "Herblore", "Farming", "Construction", "Prayer",
                 "Magic", "Ranged", "Attack", "Strength", "Defence", "Hitpoints", "Slayer"])
MEDALS = ["\U0001F947", "\U0001F948", "\U0001F949"]


def is_mod(interaction: discord.Interaction) -> bool:
    """Same admins as /tc_channel: the clan admin users or roles, or anyone who can manage channels."""
    from .bot import can_configure  # late import, bot.py imports this module
    return can_configure(interaction)


def results(race: dict) -> list[dict]:
    """Players who gained XP, most first."""
    rows = []
    for name, p in race["players"].items():
        if p.get("start") is None or p.get("end") is None:
            continue
        gained = p["end"] - p["start"]
        if gained > 0:
            rows.append({"rsn": name, "gained": gained})
    return sorted(rows, key=lambda r: (-r["gained"], r["rsn"].lower()))


async def group_members(group_id: int = GROUP_ID) -> list[str]:
    """Display names of everyone in the clan's Wise Old Man group."""
    return list(await group_activity(group_id))


async def group_activity(group_id: int = GROUP_ID) -> dict[str, str]:
    """Every member's display name with when Wise Old Man last saw their XP change (ISO time, "" if never)."""
    async with aiohttp.ClientSession(headers={"User-Agent": USER_AGENT},
                                     timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.get(f"{WOM_API}/groups/{group_id}") as r:
            data = await r.json(content_type=None)
            if r.status != 200:
                raise RuntimeError(f"Wise Old Man {r.status}")
    return {m["player"]["displayName"]: m["player"].get("lastChangedAt") or "" for m in data.get("memberships", [])}


class GrindMixin:
    """Mixed into TradingCow. Needs self.store."""

    async def grind_get(self) -> dict | None:
        raw = await self.store.get(KEY)
        return json.loads(raw) if raw else None

    async def grind_save(self, race: dict | None) -> None:
        await self.store.set(KEY, json.dumps(race) if race else "")

    def grind_hiscores(self) -> Tracker:
        if not hasattr(self, "_grind_hs"):
            self._grind_hs = Tracker(self.store)
        return self._grind_hs

    async def grind_read_all(self, race: dict, field: str) -> tuple[int, list[str]]:
        """Read every player's XP into `field`, two at a time, with one retry round for failures.
        Returns (how many were read, names the hiscores did not answer for). Unranked players are skipped."""
        names = [n for n, p in race["players"].items() if p.get(field) is None and not p.get("unranked")]
        failed: list[str] = []

        async def read(queue: list[str], out: list[str]) -> None:
            while queue:
                name = queue.pop()
                try:
                    xp = await self.grind_hiscores().player_xp(name, race["skill"])
                    if xp is None:
                        race["players"][name]["unranked"] = True
                    else:
                        race["players"][name][field] = xp
                        race["players"][name]["read_at"] = time.time()
                except RuntimeError:
                    out.append(name)
                await asyncio.sleep(PACE)

        queue = list(names)
        await asyncio.gather(*(read(queue, failed) for _ in range(WORKERS)))
        if failed:
            await asyncio.sleep(20)  # usually throttling: wait and try those once more
            retry, failed = failed, []
            await asyncio.gather(*(read(retry, failed) for _ in range(WORKERS)))
        read_ok = sum(1 for p in race["players"].values() if p.get(field) is not None)
        return read_ok, failed

    async def grind_channel(self, race: dict):
        cid = race["channel_id"]
        return self.get_channel(cid) or await self.fetch_channel(cid)

    async def grind_say(self, race: dict, text: str = "", embed: discord.Embed | None = None, **extra) -> bool:
        """Every public race post goes to the race channel (GRIND_CHANNEL_ID), wherever the command was run.
        Never raises, so a missing permission can't stop the race clock or the XP reads."""
        try:
            ch = self.get_channel(GRIND_CHANNEL_ID) or await self.fetch_channel(GRIND_CHANNEL_ID)
            await ch.send(text or None, embed=embed, allowed_mentions=discord.AllowedMentions.none(), **extra)
            return True
        except Exception:
            log.exception("Grind: posting in channel %s failed", GRIND_CHANNEL_ID)
            return False

    def grind_results_embed(self, race: dict, failed: list[str]) -> discord.Embed:
        rows = results(race)
        prizes = [x.strip() for x in race["prizes"].split(",") if x.strip()]
        lines = []
        for i, r in enumerate(rows[:30]):
            medal = MEDALS[i] if i < 3 else f"`{i + 1:>2}.`"
            prize = f" – **{prizes[i]}**" if i < len(prizes) else ""
            lines.append(f"{medal} {r['rsn']}: **{r['gained']:,} XP**{prize}")
        if not lines:
            lines.append("Nobody's XP went up on the hiscores. Did everyone hop worlds?")
        e = discord.Embed(title=f"\U0001F3C6 {race['skill']} XP race: results", color=COLOR,
                          description="\n".join(lines)[:4096])
        note = f"{len(rows)} players gained {race['skill']} XP."
        if failed:
            note += f" Hiscores didn't answer for: {', '.join(failed)[:150]}. A mod can run /grind finish to read again."
        e.set_footer(text=note)
        return e

    # ---------------------------------------------------------------- the clock

    @tasks.loop(seconds=15)
    async def grind_loop(self) -> None:
        race = await self.grind_get()
        if not race:
            return
        now = time.time()
        try:
            if race["state"] == "hop_start" and now >= race["go_at"]:
                race["state"] = "running"
                race["ends_at"] = int(now) + race["minutes"] * 60
                await self.grind_save(race)
                await self.grind_say(race, f"\U0001F7E2 **GO! {race['minutes']} minutes of {race['skill']} starts now.** "
                                           f"Ends <t:{race['ends_at']}:t> (<t:{race['ends_at']}:R>). "
                                           "Don't hop or log out until the bot says time's up.")
                await self.grind_read_start(race)
            elif race["state"] == "running" and now < race["ends_at"]:
                await self.grind_warn(race, now)
            elif race["state"] == "running" and now >= race["ends_at"]:
                race["state"] = "hop_end"
                race["final_at"] = int(now) + END_HOP
                await self.grind_save(race)
                await self.grind_say(race, f"⏰ **Time's up! Stop {race['skill'].lower()} and hop worlds now** "
                                           f"(or log out) so the hiscores count your XP. Results about <t:{race['final_at']}:R>.")
            elif race["state"] == "hop_end":
                await self.grind_watch_hops(race)  # one round of reads; the loop calls it again
                race = await self.grind_get()
                if race and race["state"] == "hop_end" and time.time() >= race["final_at"]:
                    await self.grind_finish(race)
        except Exception:
            log.exception("Grind loop failed")

    async def grind_warn(self, race: dict, now: float) -> None:
        """Time warnings while the race runs: halfway, 3 minutes left, 1 minute left."""
        left = race["ends_at"] - now
        marks = [("half", race["minutes"] * 30, "\u23F3 **Halfway!** {m} minutes left. Keep going, and don't hop yet."),
                 ("3", 180, "\u23F3 **3 minutes left!** Don't hop yet."),
                 ("1", 60, "\u26A0\uFE0F **1 minute left!** Get ready to hop worlds when time's up.")]
        marks = [m for m in marks if m[1] < race["minutes"] * 60]  # skip warnings longer than the race itself
        due = [m for m in marks if left <= m[1] and m[0] not in race.get("warned", [])]
        if not due:
            return
        race["warned"] = race.get("warned", []) + [m[0] for m in due]
        await self.grind_save(race)
        key, _, text = min(due, key=lambda m: m[1])  # if several are due at once, only the most urgent
        await self.grind_say(race, text.format(m=max(1, round(left / 60))) + f" Ends <t:{race['ends_at']}:R>.")

    @grind_loop.before_loop
    async def _grind_wait(self) -> None:
        await self.wait_until_ready()

    async def grind_read_start(self, race: dict) -> None:
        """Start points, read during the race. Safe: nobody hops, so the hiscores still show their start XP."""
        n, failed = await self.grind_read_all(race, "start")
        fresh = await self.grind_get()
        if not fresh:
            return  # cancelled meanwhile
        for name, p in race["players"].items():
            fresh["players"][name].update({k: v for k, v in p.items() if k in ("start", "unranked")})
        await self.grind_save(fresh)
        log.info("Grind start points: %d read, %d failed", n, len(failed))

    async def grind_watch_hops(self, race: dict) -> None:
        """After time's up: read everyone and note the first XP that shows a change. A player whose XP was still
        unchanged when read more than LATE_AFTER seconds after the end hopped late. This only goes to the admin
        who started the race (DM); the public results are not changed by it."""
        deadline = race["ends_at"] + LATE_AFTER
        todo = {n: p for n, p in race["players"].items()
                if p.get("start") is not None and p.get("first") is None}
        probe = {"skill": race["skill"], "players": {n: {} for n in todo}}
        _, _failed = await self.grind_read_all(probe, "now")
        fresh = await self.grind_get()
        if not fresh:
            return
        for n, got in probe["players"].items():
            xp, p = got.get("now"), fresh["players"][n]
            if xp is None or p.get("first") is not None:
                continue
            read_at = got.get("read_at", time.time())
            if xp != p["start"]:
                p["first"] = xp
                if (p.get("same_at") or 0) > deadline:
                    p["late"] = True  # seen unchanged after the deadline, so the hop came late
            else:
                p["same_at"] = read_at
        await self.grind_save(fresh)

    async def grind_finish(self, race: dict) -> None:
        """Final read of everyone (public results), then a private late-hop report for the admin who started it."""
        race["state"] = "reading"
        await self.grind_save(race)
        if any(p.get("start") is None and not p.get("unranked") for p in race["players"].values()):
            await self.grind_read_all(race, "start")  # e.g. a restart cut the start reading short
        if race.get("ends_at") and time.time() > race["ends_at"]:
            await self.grind_watch_hops(race)  # last look for first changes
            fresh = await self.grind_get()
            if fresh:
                for n, p in fresh["players"].items():
                    race["players"][n].update({k: p[k] for k in ("first", "late", "same_at") if k in p})
        for p in race["players"].values():
            p.pop("end", None)  # always read fresh results
        _, failed = await self.grind_read_all(race, "end")
        if not await self.grind_get():
            return  # cancelled meanwhile
        race["state"] = "done"
        await self.grind_save(race)
        kw = with_banner(self.grind_results_embed(race, failed))
        await self.grind_say(race, embed=kw.pop("embed"), **kw)
        await self.grind_report_late(race)

    async def grind_report_late(self, race: dict) -> None:
        """DM the admin who started the race: who hopped late, and who gained more after their first hop."""
        if not race.get("starter_id"):
            return
        late, extra = [], []
        for name, p in race["players"].items():
            if p.get("start") is None or p.get("end") is None or p["end"] <= p["start"]:
                continue
            total = p["end"] - p["start"]
            if p.get("late") or (p.get("first") is None and (p.get("same_at") or 0) > race["ends_at"] + LATE_AFTER):
                late.append(f"\u2022 **{name}**: {total:,} XP (still unchanged {LATE_AFTER}+ s after time's up)")
            elif p.get("first") is not None and p["end"] > p["first"]:
                extra.append(f"\u2022 **{name}**: {p['first'] - p['start']:,} XP at first hop, {total:,} XP at the end")
        lines = ["Only you see this. The public results are unchanged.", ""]
        lines += ["**Hopped late**"] + (late or ["Nobody."]) + [""]
        lines += ["**Gained more after their first hop**"] + (extra or ["Nobody."])
        lines += ["", "The hiscores have no timestamps, so \"late\" means the bot read them unchanged after the "
                  "cutoff and their XP only changed later."]
        e = discord.Embed(title=f"\u23F1\uFE0F Late hop check: {race['skill']} race", color=0xE67E22,
                          description="\n".join(lines)[:4096])
        try:
            user = self.get_user(race["starter_id"]) or await self.fetch_user(race["starter_id"])
            await user.send(embed=e)
        except discord.HTTPException:
            log.warning("Could not DM the late hop check to %s", race["starter_id"])


# -------------------------------------------------------------------- commands

grind_group = app_commands.Group(name="grind", description="XP race for clan events")


async def _mod_only(interaction: discord.Interaction) -> bool:
    if is_mod(interaction):
        return True
    await interaction.response.send_message("Only clan admins can run this.", ephemeral=True)
    return False


@grind_group.command(name="start", description="Start an XP race for the whole clan (mods)")
@app_commands.describe(skill="Skill to race in (kept secret until you run this)", minutes="How long the race runs", prizes="Prizes, comma separated",
                       hop_seconds="Seconds everyone gets to hop worlds before GO")
@app_commands.choices(skill=[app_commands.Choice(name=s, value=s) for s in SKILLS])
async def grind_start(interaction: discord.Interaction, skill: str,
                      minutes: app_commands.Range[int, 1, 180] = 20, prizes: str = "3M, 2M, 1M",
                      hop_seconds: app_commands.Range[int, 30, 600] = START_HOP) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    old = await bot.grind_get()
    if old and old["state"] != "done":
        await interaction.response.send_message("A race is already going. Use /grind cancel first.", ephemeral=True)
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    try:
        names = await group_members()
    except Exception as e:
        await interaction.followup.send(f"I couldn't get the clan list from Wise Old Man ({e}). Try again in a minute.")
        return
    go_at = int(time.time()) + hop_seconds
    race = {"skill": skill, "minutes": minutes, "prizes": prizes, "state": "hop_start", "go_at": go_at,
            "channel_id": interaction.channel_id, "starter_id": interaction.user.id, "players": {n: {} for n in names}}
    await bot.grind_save(race)
    posted = await bot.grind_say(race,
        f"⛏️ **{skill} XP race: {minutes} minutes!** Prizes: {prizes}\n\n"
        f"\U0001F504 **Hop worlds now** (or log out and back in), then wait. Don't train {skill.lower()} yet.\n"
        f"GO <t:{go_at}:R>.\n\n"
        f"All {len(names)} clan members on Wise Old Man are tracked automatically. "
        f"Only XP that shows on the official hiscores counts, and they update when you hop or log out.")
    await interaction.followup.send(
        f"Race started. Everything is posted in <#{GRIND_CHANNEL_ID}>." if posted else
        f"Race started, but I can't post in <#{GRIND_CHANNEL_ID}>. Give TradingCow Send Messages and Embed Links "
        "there. The clock and XP reads keep running.", ephemeral=True)


@grind_group.command(name="status", description="Where the race is: countdown, players read, problems (admins)")
async def grind_status(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    race = await interaction.client.grind_get()
    if not race:
        await interaction.response.send_message("No race. Start one with /grind start.", ephemeral=True)
        return
    players = race["players"].values()
    started = sum(1 for p in players if p.get("start") is not None)
    unranked = sum(1 for p in players if p.get("unranked"))
    step = {"hop_start": f"Hop countdown, GO <t:{race.get('go_at', 0)}:R>",
            "running": f"Running, ends <t:{race.get('ends_at', 0)}:R>",
            "hop_end": f"Time's up, results <t:{race.get('final_at', 0)}:R>",
            "reading": "Reading the final XP",
            "done": "Finished, results posted"}.get(race["state"], race["state"])
    await interaction.response.send_message(
        f"**{race['skill']} race, {race['minutes']} min.** {step}.\n"
        f"{len(race['players'])} clan members, start XP read for {started}, {unranked} unranked in {race['skill']}.",
        ephemeral=True)


@grind_group.command(name="finish", description="End the race now and post the results (mods)")
async def grind_finish_cmd(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if not race or race["state"] == "hop_start":
        await interaction.response.send_message("No race to finish.", ephemeral=True)
        return
    await interaction.response.send_message("Reading everyone's XP. Results in about two minutes.", ephemeral=True)
    await bot.grind_finish(race)


@grind_group.command(name="cancel", description="Cancel the race without results (mods)")
async def grind_cancel(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    await interaction.client.grind_save(None)
    await interaction.response.send_message("Race cancelled.", ephemeral=True)


# ---------------------------------------------------------------- banner

ASSETS = Path(__file__).with_name("assets")
BANNER_URL = "https://learnwithlucas.com/wp-content/uploads/2026/12/Festive-Elves-Glowing-20-Minute-Countdown.jpg"
BANNER_NAMES = ("grind_banner.png", "grind_banner.jpg", "grind_banner.jpeg", "grind_banner.gif")


def with_banner(embed: discord.Embed) -> dict:
    """Send kwargs that put the race banner under the embed: GRIND_BANNER_URL, or assets/grind_banner.* if present."""
    url = os.getenv("GRIND_BANNER_URL", BANNER_URL).strip()
    if url:
        embed.set_image(url=url)
        return {"embed": embed}
    for name in BANNER_NAMES:
        path = ASSETS / name
        if path.exists():
            embed.set_image(url=f"attachment://{name}")
            return {"embed": embed, "file": discord.File(path, filename=name)}
    return {"embed": embed}


# ---------------------------------------------------------------- private test run

TESTER_IDS = {1141661962929975326} | {int(x) for x in os.getenv("GRIND_TESTER_IDS", "").replace(",", " ").split()
                                      if x.isdigit()}
TEST_COLOR = 0x5865F2
RECENT_SHOWN = 40


def can_test(interaction: discord.Interaction) -> bool:
    return interaction.user.id in TESTER_IDS or is_mod(interaction)


def _chunks(lines: list[str], size: int = 3900) -> list[str]:
    out, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 1 > size:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur:
        out.append(cur)
    return out


def _card(title: str, text: str) -> discord.Embed:
    e = discord.Embed(title=title, description=text, color=TEST_COLOR)
    e.set_footer(text="Test only. Nothing is posted in the server.")
    return e


async def _dm_list(user: discord.abc.User, title: str, lines: list[str]) -> None:
    parts = _chunks(lines)
    for i, part in enumerate(parts):
        await user.send(embed=_card(title if i == 0 else f"{title} ({i + 1}/{len(parts)})", part))


async def run_test(bot, user: discord.abc.User, skill: str, minutes: int, fake: bool = False) -> None:
    """A private race: same clan list and hiscores reads as the real one, but every message is a DM."""
    try:
        activity = await group_activity()
        names = list(activity)
        race = {"skill": skill, "players": {n: {} for n in names}}
        await user.send(embed=_card(f"\U0001F9EA Test race: {skill}",
                                    f"{len(names)} clan members from Wise Old Man.\n"
                                    "Reading everyone's current XP from the hiscores (about 90 seconds)."))
        n, failed = await bot.grind_read_all(race, "start")
        rows = sorted(((p["start"], name) for name, p in race["players"].items() if p.get("start") is not None),
                      reverse=True)
        unranked = sum(1 for p in race["players"].values() if p.get("unranked"))
        # Show the 40 members Wise Old Man saw active most recently; everyone is still tracked.
        recent = sorted((nm for nm in names if race["players"][nm].get("start") is not None),
                        key=lambda nm: activity[nm], reverse=True)[:RECENT_SHOWN]
        lines = [f"**{n}** read \u00b7 **{unranked}** unranked \u00b7 **{len(failed)}** not answered. "
                 f"Showing the {len(recent)} most recently active (everyone is tracked).", ""]
        for i, nm in enumerate(recent):
            seen = activity[nm]
            when = f" \u00b7 active <t:{int(datetime.fromisoformat(seen.replace('Z', '+00:00')).timestamp())}:R>" if seen else ""
            lines.append(f"`{i + 1:>2}.` {nm}: {race['players'][nm]['start']:,}{when}")
        if failed:
            lines.append("\nNot answered: " + ", ".join(failed))
        if not fake:
            ends = int(time.time()) + minutes * 60
            lines.append(f"\nTest ends <t:{ends}:t> (<t:{ends}:R>). Hop worlds before then if you want your own XP to show.")
        await _dm_list(user, f"Current {skill} XP", lines)
        if fake:
            picked = random.sample([n for _, n in rows], min(20, len(rows)))
            for name in picked:  # pretend these 20 trained during the race
                race["players"][name]["end"] = race["players"][name]["start"] + random.randint(2_000, 60_000)
            for name, p in race["players"].items():
                if p.get("start") is not None and "end" not in p:
                    p["end"] = p["start"]
            title = f"\U0001F9EA Test results: made-up gains for 20 random players ({skill})"
        else:
            await asyncio.sleep(max(0, ends - time.time()))
            _, failed = await bot.grind_read_all(race, "end")
            title = f"\U0001F9EA Test results ({skill}, {minutes} min)"
        e = bot.grind_results_embed({**race, "prizes": "3M, 2M, 1M"}, failed)
        e.title = title
        await user.send(**with_banner(e))
    except asyncio.CancelledError:
        raise
    except Exception as ex:
        log.exception("Grind test failed")
        try:
            await user.send(embed=_card("Test race failed", str(ex)[:1000]))
        except discord.HTTPException:
            pass


@grind_group.command(name="test", description="Private test race: XP and results only in your DMs (admins)")
@app_commands.describe(skill="Skill to test", minutes="How long the test runs (ignored when fake is on)",
                       fake="On (default): give 20 random players made-up XP and show results right away")
@app_commands.choices(skill=[app_commands.Choice(name=s, value=s) for s in SKILLS])
async def grind_test(interaction: discord.Interaction, skill: str,
                     minutes: app_commands.Range[int, 1, 60] = 20, fake: bool = True) -> None:
    if not can_test(interaction):
        await interaction.response.send_message("Only clan admins can run this.", ephemeral=True)
        return
    bot = interaction.client
    tests = getattr(bot, "_grind_tests", None)
    if tests is None:
        tests = bot._grind_tests = {}
    old = tests.get(interaction.user.id)
    if old and not old.done():
        old.cancel()  # each admin has one test at a time
    try:
        await interaction.user.send(embed=_card("\U0001F9EA Starting a test race", "Everything for this test comes here."))
    except discord.HTTPException:
        await interaction.response.send_message("I can't DM you. Allow DMs from server members, then try again.",
                                                ephemeral=True)
        return
    tests[interaction.user.id] = asyncio.create_task(run_test(bot, interaction.user, skill, minutes, fake))
    await interaction.response.send_message("Test started. Check your DMs (a new test stops your previous one).",
                                            ephemeral=True)


def setup_grind(bot) -> None:
    bot.tree.add_command(grind_group)
    bot.grind_loop.start()
