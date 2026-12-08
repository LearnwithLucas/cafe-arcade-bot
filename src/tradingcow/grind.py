"""XP race for clan events (Elf's 20-Minute Grind): who gains the most XP in one skill in a set time.

How a race runs:
1. A mod runs /grind setup (skill, minutes, prizes). The bot posts a panel with a Join button.
2. Players press Join and type their RuneScape name. The bot checks the name on the official hiscores.
3. When everyone is in the clan hall, the mod runs /grind start. The bot reads everyone's XP (the start
   point) and posts "GO" with a countdown. Players who join after the start get their start point when they join.
4. When time is up the bot tells everyone to stop and hop worlds (or log out), waits a few minutes for the
   hiscores to catch up, reads everyone's XP again and posts the results with the prizes.
   /grind finish ends it early, /grind board shows the standings so far.

The official hiscores only change when a player hops worlds or logs out, so the hop at the end matters.
Players who are unranked in the skill can't be tracked. The race is saved in the database, so a restart
or deploy in the middle doesn't lose it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time

import discord
from discord import app_commands
from discord.ext import tasks

from .sotw_tracker import Tracker

log = logging.getLogger("tradingcow.grind")

KEY = "grind:race"
COLOR = 0x2E8B57
HOP_WAIT = int(os.getenv("GRIND_HOP_WAIT_SECONDS", "180"))  # time to hop before the final read
PACE = 1.0  # seconds between hiscores lookups
SKILLS = ["Mining", "Woodcutting", "Fishing", "Thieving", "Agility", "Hunter", "Cooking", "Firemaking",
          "Smithing", "Crafting", "Fletching", "Runecraft", "Herblore", "Farming", "Construction", "Prayer",
          "Magic", "Ranged", "Attack", "Strength", "Defence", "Hitpoints", "Slayer"]
ADMIN_IDS = {int(x) for x in re.split(r"[,\s]+", os.getenv("TRADINGCOW_ADMIN_IDS", "")) if x.strip().isdigit()}
MEDALS = ["\U0001F947", "\U0001F948", "\U0001F949"]


def is_mod(interaction: discord.Interaction) -> bool:
    """Same rule as /tc_channel: TRADINGCOW_ADMIN_IDS when set, otherwise anyone who can manage channels."""
    if ADMIN_IDS:
        return interaction.user.id in ADMIN_IDS
    perms = getattr(interaction.user, "guild_permissions", None)
    return bool(perms and (perms.manage_channels or perms.administrator))


def fmt(n: int) -> str:
    return f"{n:,}"


def results(race: dict) -> list[dict]:
    """Players sorted by XP gained. Players without both readings are left out."""
    rows = []
    for p in race["players"].values():
        if p.get("start") is None:
            continue
        end = p.get("end") if p.get("end") is not None else p.get("now", p["start"])
        rows.append({"rsn": p["rsn"], "uid": p["uid"], "gained": max(0, end - p["start"])})
    return sorted(rows, key=lambda r: (-r["gained"], r["rsn"].lower()))


class GrindMixin:
    """Mixed into TradingCow. Needs self.store."""

    # ---------------------------------------------------------------- state

    async def grind_get(self) -> dict | None:
        raw = await self.store.get(KEY)
        return json.loads(raw) if raw else None

    async def grind_save(self, race: dict | None) -> None:
        await self.store.set(KEY, json.dumps(race) if race else "")

    def grind_hiscores(self) -> Tracker:
        if not hasattr(self, "_grind_hs"):
            self._grind_hs = Tracker(self.store)
        return self._grind_hs

    async def grind_xp(self, rsn: str, skill: str) -> int | None:
        """XP from the official hiscores, with one retry. None: unranked in that skill or unknown name."""
        for attempt in range(2):
            try:
                return await self.grind_hiscores().player_xp(rsn, skill)
            except RuntimeError as e:
                if attempt:
                    raise
                log.info("Hiscores lookup for %s failed (%s), retrying", rsn, e)
                await asyncio.sleep(5)
        return None

    async def grind_read_all(self, race: dict, field: str, only_missing: bool = False) -> list[str]:
        """Read every player's XP into `field`. Returns the names that could not be read."""
        failed = []
        for key, p in race["players"].items():
            if only_missing and p.get(field) is not None:
                continue
            try:
                xp = await self.grind_xp(p["rsn"], race["skill"])
            except RuntimeError:
                xp = None
            if xp is None:
                failed.append(p["rsn"])
            else:
                p[field] = xp
            await asyncio.sleep(PACE)
        return failed

    async def grind_merge(self, race: dict, field: str, state: dict | None = None) -> dict | None:
        """Save readings in `field` into the latest saved race, so joins made during slow lookups are kept."""
        fresh = await self.grind_get()
        if not fresh:
            return None  # cancelled meanwhile
        for uid, p in race["players"].items():
            if uid in fresh["players"] and p.get(field) is not None:
                fresh["players"][uid][field] = p[field]
        fresh.update(state or {})
        await self.grind_save(fresh)
        return fresh

    # ---------------------------------------------------------------- messages

    def grind_panel(self, race: dict) -> discord.Embed:
        names = sorted((p["rsn"] for p in race["players"].values()), key=str.lower)
        state = {"signup": "Sign-ups open. Press **Join** and type your RuneScape name.",
                 "running": f"**Running!** Ends <t:{race.get('ends_at', 0)}:R>. Late? Press Join, your XP counts from then.",
                 "hopping": "Time's up! Hop worlds now so the hiscores update.",
                 "finishing": "Reading the final XP...",
                 "done": "Finished. Results are below."}[race["state"]]
        e = discord.Embed(title=f"⛏️ {race['skill']} XP race: {race['minutes']} minutes", color=COLOR,
                          description=f"{state}\n\nPrizes: {race['prizes']}")
        e.add_field(name=f"Players ({len(names)})", value=", ".join(names)[:1024] or "Nobody yet", inline=False)
        e.set_footer(text="XP comes from the official hiscores. Hop worlds or log out at the end so yours counts.")
        return e

    def grind_board(self, race: dict, final: bool) -> discord.Embed:
        rows = results(race)
        prizes = [x.strip() for x in race["prizes"].split(",") if x.strip()]
        title = f"\U0001F3C6 {race['skill']} XP race: final results" if final else f"{race['skill']} XP race: standings so far"
        lines = []
        for i, r in enumerate(rows[:25]):
            medal = MEDALS[i] if i < 3 else f"`{i + 1:>2}.`"
            prize = f" – **{prizes[i]}**" if final and i < len(prizes) and r["gained"] > 0 else ""
            lines.append(f"{medal} {r['rsn']} (<@{r['uid']}>): **{fmt(r['gained'])} XP**{prize}")
        if not lines:
            lines.append("No XP readings yet.")
        if not final:
            lines.append("\nOnly XP up to each player's last world hop or logout shows here.")
        return discord.Embed(title=title, color=COLOR, description="\n".join(lines)[:4096])

    async def grind_channel(self, race: dict):
        cid = race["channel_id"]
        return self.get_channel(cid) or await self.fetch_channel(cid)

    async def grind_refresh_panel(self, race: dict) -> None:
        try:
            ch = await self.grind_channel(race)
            msg = await ch.fetch_message(race["panel_id"])
            await msg.edit(embed=self.grind_panel(race), view=None if race["state"] == "done" else GrindView())
        except Exception:
            log.warning("Could not refresh the grind panel", exc_info=True)

    # ---------------------------------------------------------------- the clock

    @tasks.loop(seconds=20)
    async def grind_loop(self) -> None:
        race = await self.grind_get()
        if not race or race["state"] not in ("running", "hopping"):
            return
        now = time.time()
        try:
            if race["state"] == "running" and now >= race["ends_at"]:
                race["state"] = "hopping"
                race["final_at"] = int(now) + HOP_WAIT
                await self.grind_save(race)
                ch = await self.grind_channel(race)
                await ch.send(f"⏰ **Time's up! Stop {race['skill'].lower()} and hop worlds now** (or log out) "
                              f"so the hiscores count your XP. Results <t:{race['final_at']}:R>.",
                              allowed_mentions=discord.AllowedMentions.none())
                await self.grind_refresh_panel(race)
            elif race["state"] == "hopping" and now >= race["final_at"]:
                await self.grind_finish(race)
        except Exception:
            log.exception("Grind loop failed")

    @grind_loop.before_loop
    async def _grind_wait(self) -> None:
        await self.wait_until_ready()

    async def grind_finish(self, race: dict) -> None:
        race["state"] = "finishing"
        await self.grind_save(race)
        failed = await self.grind_read_all(race, "end")
        race = await self.grind_merge(race, "end", {"state": "done"})
        if not race:
            return
        ch = await self.grind_channel(race)
        e = self.grind_board(race, final=True)
        if failed:
            e.set_footer(text="Could not read: " + ", ".join(failed)[:200] + ". A mod can run /grind finish again in a minute.")
        await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
        await self.grind_refresh_panel(race)


# -------------------------------------------------------------------- join button

class JoinModal(discord.ui.Modal, title="Join the XP race"):
    rsn = discord.ui.TextInput(label="Your RuneScape name", max_length=12, min_length=1)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        bot = interaction.client
        race = await bot.grind_get()
        if not race or race["state"] not in ("signup", "running"):
            await interaction.followup.send("There's no race open to join right now.", ephemeral=True)
            return
        name = str(self.rsn.value).strip()
        try:
            xp = await bot.grind_xp(name, race["skill"])
        except RuntimeError:
            await interaction.followup.send("The hiscores aren't answering. Try again in a minute.", ephemeral=True)
            return
        if xp is None:
            await interaction.followup.send(
                f"I can't find **{name}** in the {race['skill']} hiscores. Check the spelling. "
                f"If you're unranked in {race['skill']}, the hiscores don't list you and I can't track you.",
                ephemeral=True)
            return
        race = await bot.grind_get()  # read again: others may have joined meanwhile
        uid = str(interaction.user.id)
        old = race["players"].get(uid)
        p = {"uid": interaction.user.id, "rsn": name, "start": None, "now": xp}
        if race["state"] == "running":
            p["start"] = old["start"] if old and old.get("rsn", "").lower() == name.lower() and old.get("start") is not None else xp
        race["players"][uid] = p
        await bot.grind_save(race)
        await bot.grind_refresh_panel(race)
        extra = " Your XP counts from now." if race["state"] == "running" else " Wait for the mod to say go."
        await interaction.followup.send(f"You're in as **{name}** ({fmt(xp)} {race['skill']} XP).{extra}", ephemeral=True)


class GrindView(discord.ui.View):
    def __init__(self) -> None:
        super().__init__(timeout=None)

    @discord.ui.button(label="Join", style=discord.ButtonStyle.success, custom_id="grind:join")
    async def join(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        await interaction.response.send_modal(JoinModal())

    @discord.ui.button(label="Standings", style=discord.ButtonStyle.secondary, custom_id="grind:board")
    async def board(self, interaction: discord.Interaction, _b: discord.ui.Button) -> None:
        race = await interaction.client.grind_get()
        if not race:
            await interaction.response.send_message("No race right now.", ephemeral=True)
            return
        await interaction.response.send_message(embed=interaction.client.grind_board(race, final=race["state"] == "done"),
                                                ephemeral=True)


# -------------------------------------------------------------------- commands

grind_group = app_commands.Group(name="grind", description="XP race for clan events")


async def _mod_only(interaction: discord.Interaction) -> bool:
    if is_mod(interaction):
        return True
    await interaction.response.send_message("Only mods can run this.", ephemeral=True)
    return False


@grind_group.command(name="setup", description="Open sign-ups for an XP race (mods)")
@app_commands.describe(skill="Skill to race in", minutes="How long the race runs", prizes="Prizes, comma separated")
@app_commands.choices(skill=[app_commands.Choice(name=s, value=s) for s in SKILLS])
async def grind_setup(interaction: discord.Interaction, skill: str = "Mining",
                      minutes: app_commands.Range[int, 1, 180] = 20, prizes: str = "3M, 2M, 1M") -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    old = await bot.grind_get()
    if old and old["state"] in ("running", "hopping", "finishing"):
        await interaction.response.send_message("A race is still running. Use /grind finish or /grind cancel first.",
                                                ephemeral=True)
        return
    race = {"skill": skill, "minutes": minutes, "prizes": prizes, "state": "signup", "players": {},
            "channel_id": interaction.channel_id, "panel_id": 0}
    await interaction.response.send_message(embed=bot.grind_panel(race), view=GrindView())
    msg = await interaction.original_response()
    race["panel_id"] = msg.id
    await bot.grind_save(race)


@grind_group.command(name="start", description="Read everyone's XP and start the clock (mods)")
async def grind_start(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if not race or race["state"] != "signup":
        await interaction.response.send_message("Run /grind setup first.", ephemeral=True)
        return
    if not race["players"]:
        await interaction.response.send_message("Nobody has joined yet.", ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    failed = await bot.grind_read_all(race, "start")
    # The clock starts after the start readings, so nobody loses time to slow lookups.
    now = int(time.time())
    race = await bot.grind_merge(race, "start", {"state": "running", "started_at": now,
                                                 "ends_at": now + race["minutes"] * 60})
    if not race:
        await interaction.followup.send("The race was cancelled.")
        return
    for p in race["players"].values():  # joined while the start was being read
        if p.get("start") is None and p.get("now") is not None:
            p["start"] = p["now"]
    await bot.grind_save(race)
    await bot.grind_refresh_panel(race)
    note = f"\nCouldn't read: {', '.join(failed)}. They can press Join again to get a start point." if failed else ""
    await interaction.followup.send(
        f"\U0001F7E2 **GO! {race['minutes']} minutes of {race['skill']} starts now.** "
        f"Ends <t:{race['ends_at']}:t> (<t:{race['ends_at']}:R>).{note}",
        allowed_mentions=discord.AllowedMentions.none())


@grind_group.command(name="finish", description="End the race now and post the results (mods)")
async def grind_finish_cmd(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if not race or race["state"] not in ("running", "hopping", "done", "finishing"):
        await interaction.response.send_message("No race to finish.", ephemeral=True)
        return
    await interaction.response.send_message("Reading everyone's XP for the results. This takes about a second per player.",
                                            ephemeral=True)
    await bot.grind_finish(race)


@grind_group.command(name="board", description="Standings so far")
async def grind_board_cmd(interaction: discord.Interaction) -> None:
    bot = interaction.client
    race = await bot.grind_get()
    if not race or race["state"] == "signup":
        await interaction.response.send_message("No race running.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    if race["state"] == "running":
        await bot.grind_read_all(race, "now")
        race = await bot.grind_merge(race, "now") or race
    await interaction.followup.send(embed=bot.grind_board(race, final=race["state"] == "done"), ephemeral=True)


@grind_group.command(name="cancel", description="Cancel the race without results (mods)")
async def grind_cancel(interaction: discord.Interaction) -> None:
    if not await _mod_only(interaction):
        return
    bot = interaction.client
    race = await bot.grind_get()
    if race:
        race["state"] = "done"
        await bot.grind_refresh_panel(race)
    await bot.grind_save(None)
    await interaction.response.send_message("Race cancelled.", ephemeral=True)


def setup_grind(bot) -> None:
    bot.tree.add_command(grind_group)
    bot.add_view(GrindView())
    bot.grind_loop.start()
