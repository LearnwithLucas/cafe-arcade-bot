"""XP race for clan events (Elf's 20-Minute Grind): who gains the most XP in one skill in a set time.

Everyone in the clan's Wise Old Man group is tracked automatically. Nobody has to sign up.
XP comes from Wise Old Man, which reads the official hiscores. Those only change when a player hops
worlds or logs out. So a race goes:
1. An admin runs /grind start. The bot makes a Wise Old Man competition for the race (startsAt = GO) and
   tells everyone to hop worlds now, so XP from before the race is on the hiscores.
2. At GO the clock starts. While players skill, the bot asks Wise Old Man to update every member: the
   start snapshots. That is safe because nobody hops during the race, so the hiscores still show their start XP.
3. When time is up the bot tells everyone to stop and hop again, then updates every member once more
   (and a second time for those it read early with no gain). The results are the competition's gains.
4. The admin who ran /grind start gets a DM with anyone who hopped late. Nobody is left out of the results.

/grind finish ends early (or posts the results again), /grind cancel stops it.
The race is saved in the database, so a restart or deploy in the middle picks it up again.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

from .sotw import API as WOM_API, GROUP_ID, USER_AGENT

log = logging.getLogger("tradingcow.grind")

KEY = "grind:race"
READS_KEY = "grind:reads"  # the bot's own Wise Old Man reads, kept apart so the clock and the reads never overwrite each other
GRIND_CHANNEL_ID = int(os.getenv("GRIND_CHANNEL_ID", "1560197183670853682"))  # all public race posts go here
COLOR = 0x2E8B57
START_HOP = int(os.getenv("GRIND_START_HOP_SECONDS", "120"))  # time to hop before GO
END_HOP = int(os.getenv("GRIND_END_HOP_SECONDS", "180"))      # read again anyone read before this, with no gain yet
LATE_AFTER = int(os.getenv("GRIND_LATE_SECONDS", "60"))        # final updates start here; unchanged after this = late
WOM_WINDOW = int(os.getenv("GRIND_WOM_WINDOW_SECONDS", "1800"))  # competition stays open this long after time's up
WOM_KEY = os.getenv("WOM_API_KEY", "")
WOM_GROUP_CODE = os.getenv("WOM_GROUP_CODE", "")  # optional: links the race competition to the clan group
# Wise Old Man allows 20 requests a minute without an API key, 100 with one.
PACE = float(os.getenv("GRIND_WOM_PACE", "0.7" if WOM_KEY else "3.2"))
# The admin picks the skill when running /grind start; no default, so nothing gives it away beforehand.
SKILLS = sorted(["Mining", "Woodcutting", "Fishing", "Thieving", "Agility", "Hunter", "Cooking", "Firemaking",
                 "Smithing", "Crafting", "Fletching", "Runecraft", "Herblore", "Farming", "Construction", "Prayer",
                 "Magic", "Ranged", "Attack", "Strength", "Defence", "Hitpoints", "Slayer"])
MEDALS = ["\U0001F947", "\U0001F948", "\U0001F949"]


def is_mod(interaction: discord.Interaction) -> bool:
    """Same admins as /tc_channel: the clan admin users or roles, or anyone who can manage channels."""
    from .bot import can_configure  # late import, bot.py imports this module
    return can_configure(interaction)


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def unix(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()) if s else 0


def metric(skill: str) -> str:
    return skill.lower()


# -------------------------------------------------------------------- Wise Old Man

def wom_session() -> aiohttp.ClientSession:
    headers = {"User-Agent": USER_AGENT}
    if WOM_KEY:
        headers["x-api-key"] = WOM_KEY
    return aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=40))


async def wom(s: aiohttp.ClientSession, method: str, path: str, body: dict | None = None, tries: int = 3):
    """One Wise Old Man call. Waits and tries again when rate limited. Raises RuntimeError on failure."""
    for attempt in range(tries):
        async with s.request(method, f"{WOM_API}{path}", json=body) as r:
            try:
                data = await r.json(content_type=None)
            except Exception:
                data = None
            if r.status == 429 and attempt < tries - 1:
                await asyncio.sleep(min(90, int(r.headers.get("Retry-After") or 30) + 1))
                continue
            if r.status >= 400:
                msg = data.get("message") if isinstance(data, dict) else data
                raise RuntimeError(f"Wise Old Man {r.status}: {msg}")
            return data
    raise RuntimeError("Wise Old Man kept rate limiting")


async def group_activity(group_id: int = GROUP_ID) -> dict[str, str]:
    """Every member's display name with when Wise Old Man last saw their XP change (ISO time, "" if never)."""
    async with wom_session() as s:
        data = await wom(s, "GET", f"/groups/{group_id}")
    return {m["player"]["displayName"]: m["player"].get("lastChangedAt") or "" for m in data.get("memberships", [])}


async def group_members(group_id: int = GROUP_ID) -> list[str]:
    """Display names, most recently active first (so likely racers are updated first)."""
    act = await group_activity(group_id)
    return sorted(act, key=lambda n: act[n], reverse=True)


async def group_xp(skill: str, group_id: int = GROUP_ID) -> dict[str, int]:
    """What Wise Old Man has stored for every member in one skill. One call, updates nobody."""
    async with wom_session() as s:
        data = await wom(s, "GET", f"/groups/{group_id}/hiscores?metric={metric(skill)}&limit=500")
    out = {}
    for row in data or []:
        xp = (row.get("data") or {}).get("experience")
        if isinstance(xp, int) and xp >= 0:
            out[row["player"]["displayName"]] = xp
    return out


async def update_xp(s: aiohttp.ClientSession, name: str, skill: str) -> int | None:
    """Ask Wise Old Man to update one player (it reads the hiscores and saves a snapshot). Returns their XP."""
    data = await wom(s, "POST", f"/players/{name}", tries=2)
    snap = (data or {}).get("latestSnapshot") or {}
    xp = (((snap.get("data") or {}).get("skills") or {}).get(metric(skill)) or {}).get("experience")
    return xp if isinstance(xp, int) and xp >= 0 else None


async def create_competition(skill: str, starts: int, ends: int, names: list[str]) -> dict:
    body = {"title": f"{skill} XP race", "metric": metric(skill), "startsAt": iso(starts), "endsAt": iso(ends)}
    if WOM_GROUP_CODE:
        body.update(groupId=GROUP_ID, groupVerificationCode=WOM_GROUP_CODE)
    else:
        body["participants"] = names
    async with wom_session() as s:
        data = await wom(s, "POST", "/competitions", body, tries=1)
    comp = data.get("competition", data)
    return {"id": comp["id"], "code": data.get("verificationCode") or comp.get("verificationCode", "")}


async def competition_gains(comp_id: int) -> list[dict]:
    """Players who gained XP in the competition, most first."""
    async with wom_session() as s:
        data = await wom(s, "GET", f"/competitions/{comp_id}")
    rows = []
    for p in data.get("participations", []):
        gained = (p.get("progress") or {}).get("gained") or 0
        if gained > 0:
            rows.append({"rsn": p["player"]["displayName"], "gained": gained,
                         "start": p["progress"].get("start"), "end": p["progress"].get("end")})
    return sorted(rows, key=lambda r: (-r["gained"], r["rsn"].lower()))


async def delete_competition(comp_id: int, code: str) -> None:
    async with wom_session() as s:
        await wom(s, "DELETE", f"/competitions/{comp_id}", {"verificationCode": code}, tries=1)


def comp_url(race: dict) -> str:
    return f"https://wiseoldman.net/competitions/{race['comp_id']}" if race.get("comp_id") else ""


def own_results(reads: dict) -> list[dict]:
    """Fallback when the competition can't be read: the bot's own start and end reads."""
    rows = []
    for name, (sxp, _) in reads.get("start", {}).items():
        end = reads.get("end", {}).get(name)
        if end and end[0] > sxp:
            rows.append({"rsn": name, "gained": end[0] - sxp, "start": sxp, "end": end[0]})
    return sorted(rows, key=lambda r: (-r["gained"], r["rsn"].lower()))


class GrindMixin:
    """Mixed into TradingCow. Needs self.store."""

    async def grind_get(self) -> dict | None:
        raw = await self.store.get(KEY)
        return json.loads(raw) if raw else None

    async def grind_save(self, race: dict | None) -> None:
        await self.store.set(KEY, json.dumps(race) if race else "")

    async def grind_reads(self) -> dict:
        raw = await self.store.get(READS_KEY)
        return json.loads(raw) if raw else {}

    async def grind_save_reads(self, reads: dict) -> None:
        await self.store.set(READS_KEY, json.dumps(reads))

    async def grind_update_pass(self, race: dict, names: list[str], field: str) -> list[str]:
        """Update each player on Wise Old Man, one at a time (rate limit), saving [xp, time] under reads[field].
        Returns the names that failed. Already read names are skipped, so a restart carries on."""
        reads = await self.grind_reads()
        got = reads.setdefault(field, {})
        failed = []
        async with wom_session() as s:
            for i, name in enumerate(n for n in names if n not in got):
                try:
                    xp = await update_xp(s, name, race["skill"])
                    if xp is not None:
                        got[name] = [xp, int(time.time())]
                except RuntimeError as e:
                    failed.append(name)
                    log.info("Grind: update %s failed: %s", name, e)
                if i % 10 == 9:
                    await self.grind_save_reads(reads)
                await asyncio.sleep(PACE)
        await self.grind_save_reads(reads)
        return failed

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

    def grind_results_embed(self, race: dict, rows: list[dict], note: str = "") -> discord.Embed:
        prizes = [x.strip() for x in race["prizes"].split(",") if x.strip()]
        lines = []
        for i, r in enumerate(rows[:30]):
            medal = MEDALS[i] if i < 3 else f"`{i + 1:>2}.`"
            prize = f" – **{prizes[i]}**" if i < len(prizes) else ""
            lines.append(f"{medal} {r['rsn']}: **{r['gained']:,} XP**{prize}")
        if not lines:
            lines.append("Nobody's XP went up on the hiscores. Did everyone hop worlds?")
        e = discord.Embed(title=f"\U0001F3C6 {race['skill']} XP race: results", color=COLOR,
                          description="\n".join(lines)[:4096], url=comp_url(race) or None)
        e.set_footer(text=(f"{len(rows)} players gained {race['skill']} XP. " + note).strip()[:2048])
        return e

    # ---------------------------------------------------------------- the clock

    def grind_job_running(self) -> bool:
        job = getattr(self, "_grind_job", None)
        return bool(job and not job.done())

    def grind_run(self, coro) -> None:
        old = getattr(self, "_grind_job", None)
        if old and not old.done():
            old.cancel()
        self._grind_job = asyncio.create_task(coro)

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
                self.grind_run(self.grind_read_start())
            elif race["state"] == "running" and now < race["ends_at"]:
                if not race.get("start_done") and not self.grind_job_running():
                    self.grind_run(self.grind_read_start())  # e.g. after a restart
                await self.grind_warn(race, now)
            elif race["state"] == "running" and now >= race["ends_at"]:
                race["state"] = "hop_end"
                await self.grind_save(race)
                await self.grind_say(race, f"⏰ **Time's up! Stop {race['skill'].lower()} and hop worlds now** "
                                           f"(or log out). Hop within {LATE_AFTER} seconds so your XP counts. "
                                           "Results follow in a few minutes.")
            elif race["state"] == "hop_end" and now >= race["ends_at"] + LATE_AFTER:
                race["state"] = "reading"
                await self.grind_save(race)
                self.grind_run(self.grind_finish())
            elif race["state"] == "reading" and not self.grind_job_running():
                self.grind_run(self.grind_finish())  # e.g. after a restart
        except Exception:
            log.exception("Grind loop failed")

    async def grind_warn(self, race: dict, now: float) -> None:
        """Time warnings while the race runs: halfway, 3 minutes left, 1 minute left."""
        left = race["ends_at"] - now
        marks = [("half", race["minutes"] * 30, "⏳ **Halfway!** {m} minutes left. Keep going, and don't hop yet."),
                 ("3", 180, "⏳ **3 minutes left!** Don't hop yet."),
                 ("1", 60, "⚠️ **1 minute left!** Get ready to hop worlds when time's up.")]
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

    async def grind_read_start(self) -> None:
        """Start snapshots, taken during the race. Safe: nobody hops, so the hiscores still show their start XP."""
        race = await self.grind_get()
        if not race:
            return
        failed = await self.grind_update_pass(race, race["players"], "start")
        fresh = await self.grind_get()
        if fresh and fresh["state"] == "running":
            fresh["start_done"] = True
            fresh["start_failed"] = failed
            await self.grind_save(fresh)
        log.info("Grind start snapshots done, %d failed", len(failed))

    async def grind_finish(self, repost: bool = False) -> None:
        """Final updates, the public results from the competition, then a private late-hop DM for the starter."""
        race = await self.grind_get()
        if not race:
            return
        if not repost:
            # Pass 1: everyone, likely racers first.
            await self.grind_update_pass(race, race["players"], "first")
            reads = await self.grind_reads()
            # Pass 2: anyone read before END_HOP with no gain yet gets another chance to have hopped.
            wait = race["ends_at"] + END_HOP - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            again = [n for n, (xp, at) in reads.get("first", {}).items()
                     if at < race["ends_at"] + END_HOP and xp <= reads.get("start", {}).get(n, [xp])[0]]
            await self.grind_update_pass(race, again, "second")
        reads = await self.grind_reads()
        reads["end"] = {**reads.get("first", {}), **reads.get("second", {})}
        await self.grind_save_reads(reads)
        note = ""
        rows = None
        if race.get("comp_id"):
            try:
                rows = await competition_gains(race["comp_id"])
                note = "From Wise Old Man."
            except Exception as e:
                log.warning("Grind: competition read failed: %s", e)
        if rows is None:
            rows = own_results(reads)
            note = "Wise Old Man's competition didn't answer, so these are the bot's own reads."
        if not await self.grind_get():
            return  # cancelled meanwhile
        race["state"] = "done"
        await self.grind_save(race)
        kw = with_banner(self.grind_results_embed(race, rows, note))
        await self.grind_say(race, embed=kw.pop("embed"), **kw)
        if not repost:
            await self.grind_report_late(race, rows, reads)

    async def grind_report_late(self, race: dict, rows: list[dict], reads: dict) -> None:
        """DM the admin who started the race: who hopped late, and who gained more after the first read."""
        if not race.get("starter_id"):
            return
        deadline = race["ends_at"] + LATE_AFTER
        late, extra = [], []
        for r in rows:
            start = reads.get("start", {}).get(r["rsn"], [r.get("start")])[0]
            first = reads.get("first", {}).get(r["rsn"])
            if start is None or not first:
                continue
            if first[0] <= start and first[1] >= deadline:
                late.append(f"• **{r['rsn']}**: {r['gained']:,} XP (still unchanged "
                            f"{first[1] - race['ends_at']} s after time's up)")
            elif start < first[0] < start + r["gained"]:
                extra.append(f"• **{r['rsn']}**: {first[0] - start:,} XP at the first read, {r['gained']:,} XP in the end")
        lines = ["Only you see this. The public results are unchanged.", ""]
        lines += ["**Hopped late**"] + (late or ["Nobody."]) + [""]
        lines += ["**Gained more after the first read**"] + (extra or ["Nobody."])
        lines += ["", f"\"Late\" means Wise Old Man still read their XP unchanged more than {LATE_AFTER} seconds "
                  "after time's up, and it only changed later."]
        if race.get("comp_id"):
            lines.append(f"Competition: {comp_url(race)}")
        e = discord.Embed(title=f"⏱️ Late hop check: {race['skill']} race", color=0xE67E22,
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
            "channel_id": interaction.channel_id, "starter_id": interaction.user.id, "players": names}
    comp_note = ""
    try:
        comp = await create_competition(skill, go_at, go_at + minutes * 60 + WOM_WINDOW, names)
        race.update(comp_id=comp["id"], comp_code=comp["code"])
    except Exception as e:
        log.exception("Grind: making the competition failed")
        comp_note = (f"\nWise Old Man wouldn't make the competition ({e}). The race still runs on the bot's own "
                     "Wise Old Man updates.")
    bot.grind_run(asyncio.sleep(0))  # stop anything left from an earlier race
    await bot.grind_save_reads({})
    await bot.grind_save(race)
    link = f"\nFollow it live: <{comp_url(race)}>" if race.get("comp_id") else ""
    posted = await bot.grind_say(race,
        f"⛏️ **{skill} XP race: {minutes} minutes!** Prizes: {prizes}\n\n"
        f"\U0001F504 **Hop worlds now** (or log out and back in), then wait. Don't train {skill.lower()} yet.\n"
        f"GO <t:{go_at}:R>.\n\n"
        f"All {len(names)} clan members on Wise Old Man are tracked automatically. "
        f"Only XP that shows on the official hiscores counts, and they update when you hop or log out.{link}")
    slow = "" if WOM_KEY else (" Without a WOM_API_KEY the bot can update 20 players a minute, so the final "
                               f"updates take about {len(names) * PACE / 60:.0f} minutes.")
    await interaction.followup.send(
        (f"Race started. Everything is posted in <#{GRIND_CHANNEL_ID}>." if posted else
         f"Race started, but I can't post in <#{GRIND_CHANNEL_ID}>. Give TradingCow Send Messages and Embed Links "
         "there. The clock and XP updates keep running.") + slow + comp_note, ephemeral=True)


@grind_group.command(name="status", description="Where the race is: countdown, players read, problems (admins)")
async def grind_status(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if not race:
        await interaction.response.send_message("No race. Start one with /grind start.", ephemeral=True)
        return
    reads = await bot.grind_reads()
    step = {"hop_start": f"Hop countdown, GO <t:{race.get('go_at', 0)}:R>",
            "running": f"Running, ends <t:{race.get('ends_at', 0)}:R>",
            "hop_end": "Time's up, players are hopping",
            "reading": "Final Wise Old Man updates",
            "done": "Finished, results posted"}.get(race["state"], race["state"])
    counts = ", ".join(f"{k} {len(v)}" for k, v in reads.items() if k != "end") or "none yet"
    comp = f"\nCompetition: <{comp_url(race)}>" if race.get("comp_id") else "\nNo Wise Old Man competition (bot reads only)."
    await interaction.response.send_message(
        f"**{race['skill']} race, {race['minutes']} min.** {step}.\n"
        f"{len(race['players'])} clan members. Updates done: {counts}.{comp}", ephemeral=True)


@grind_group.command(name="finish", description="End the race now, or post the results again (mods)")
async def grind_finish_cmd(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if not race or race["state"] == "hop_start":
        await interaction.response.send_message("No race to finish.", ephemeral=True)
        return
    if race["state"] == "done":
        await interaction.response.send_message("Posting the results again with Wise Old Man's latest numbers.",
                                                ephemeral=True)
        await bot.grind_finish(repost=True)
        return
    if race["state"] in ("running", "hop_end"):
        race["ends_at"] = min(race.get("ends_at", time.time()), int(time.time()))
    race["state"] = "reading"
    await bot.grind_save(race)
    bot.grind_run(bot.grind_finish())
    await interaction.response.send_message("Updating everyone on Wise Old Man. Results follow when that's done.",
                                            ephemeral=True)


@grind_group.command(name="cancel", description="Cancel the race without results (mods)")
async def grind_cancel(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    bot.grind_run(asyncio.sleep(0))
    await bot.grind_save(None)
    await interaction.response.send_message("Race cancelled.", ephemeral=True)
    if race and race.get("comp_id") and race.get("comp_code"):
        try:
            await delete_competition(race["comp_id"], race["comp_code"])
        except Exception as e:
            log.info("Grind: deleting the competition failed: %s", e)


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
    """A private race from what Wise Old Man has stored. It updates nobody, so it can't use up the
    rate limit a real race needs. Every message is a DM."""
    try:
        activity = await group_activity()
        start = await group_xp(skill)
        recent = sorted(start, key=lambda nm: activity.get(nm, ""), reverse=True)[:RECENT_SHOWN]
        lines = [f"{len(activity)} clan members on Wise Old Man, {len(start)} with {skill} XP stored. "
                 f"Showing the {len(recent)} most recently active (everyone is tracked).", ""]
        for i, nm in enumerate(recent):
            seen = activity.get(nm)
            when = f" · active <t:{unix(seen)}:R>" if seen else ""
            lines.append(f"`{i + 1:>2}.` {nm}: {start[nm]:,}{when}")
        if not fake:
            ends = int(time.time()) + minutes * 60
            lines.append(f"\nTest ends <t:{ends}:t> (<t:{ends}:R>). Only gains that reach Wise Old Man by then show "
                         "(for example from the RuneLite plugin, or an update on wiseoldman.net).")
        await _dm_list(user, f"Current {skill} XP", lines)
        if fake:
            end = dict(start)
            for name in random.sample(list(start), min(20, len(start))):  # pretend these 20 trained
                end[name] += random.randint(2_000, 60_000)
            title = f"\U0001F9EA Test results: made-up gains for 20 random players ({skill})"
        else:
            await asyncio.sleep(max(0, ends - time.time()))
            end = await group_xp(skill)
            title = f"\U0001F9EA Test results ({skill}, {minutes} min)"
        rows = sorted(({"rsn": n, "gained": end[n] - start[n]} for n in start if end.get(n, 0) > start[n]),
                      key=lambda r: (-r["gained"], r["rsn"].lower()))
        e = bot.grind_results_embed({"skill": skill, "prizes": "3M, 2M, 1M"}, rows)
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
