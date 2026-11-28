"""/randomburn: TradingCow roasts a random clan member (or someone you pick) with an OSRS burn.

Who can be picked:
- With the Presence and Server Members intents switched on (Discord Developer Portal, and TC_PRESENCE_INTENT=1
  on Render), a random member who is online right now.
- Without them, Discord doesn't tell the bot who is online, so it picks from people who used TradingCow recently.
Anyone can opt out with /noburn. There's a short cooldown so the channel doesn't turn into a roast spam.
"""
from __future__ import annotations

import json
import os
import random
import time

import discord
from discord import app_commands

PRESENCE = os.getenv("TC_PRESENCE_INTENT", "0") == "1"
COOLDOWN = 30  # seconds between burns per server
POOL_SIZE = 300

BURNS = [
    # Grinding
    "You're really out here giving yourself carpal tunnel for a medieval click simulator.",
    "Congrats on 99 Agility. Too bad you still get out of breath walking to the kitchen.",
    "You've spent 3,000 hours clicking rocks and still haven't touched grass.",
    "Imagine flexing a cape that literally proves you have no social life.",
    "Your chair has a permanent imprint of your body, and your RuneLite log proves why.",
    "You're doing three-tick manipulation in a 2007 browser game. Take a shower.",
    "Level 99 Cooking in Gielinor, still burning microwave ramen in real life.",
    "You track your XP per hour harder than your actual paycheck.",
    "Keep grinding Runecrafting. Maybe one day it'll fill the void in your soul.",
    # Graphics and tech
    "You spent $2,000 on a gaming PC just to play a game made of 14 polygons.",
    "Are you playing OSRS or looking at a PowerPoint presentation from 2004?",
    "Turn on the 117 HD plugin all you want, it still looks like a toaster rendered it.",
    "Imagine needing a third-party client just to make a point-and-click game playable.",
    "You're sweating over a game where the characters don't even have fingers.",
    # PvM
    "You look like the kind of player who dies to a Dark Wizard outside Varrock.",
    "I've seen bots at Zulrah with smoother mechanics than you.",
    "You probably bring a combat bracelet to Chambers of Xeric.",
    "Your prayer switches are so slow Jad finished his attack animation and went to lunch.",
    "You're the reason people check kill counts before letting someone join a raid.",
    "Even the Lumbridge goblins wouldn't waste bronze arrows on you.",
    "You got planked at Vorkath because you forgot to turn off run. Again.",
    "Your DPS is so low the boss healed out of pity.",
    "Watching you PvM is like watching someone play with their elbows.",
    # PvP and Wilderness
    "You're shaking so hard in the Wilderness you accidentally brewed down to level 1 stats.",
    "Sit, rat. Enjoy the free teleport back to Lumbridge.",
    "You risked 40k in black d'hide and still panicked like you had a Twisted bow.",
    "Keep typing \"gf\". We both know you're crying behind your monitor.",
    "You couldn't catch a freeze on a splashing bot.",
    "Your switches are so predictable even a level 3 skiller could tank you.",
    "Thanks for the spade, hope that clue scroll wasn't important.",
    "You're the type of PKer who only attacks naked players at the Chaos Altar.",
    # Account types and flexing
    "\"Ironman btw.\" Nobody asked, and nobody cares that you walk everywhere.",
    "Hardcore Ironman? More like \"afraid to do any content harder than Wintertodt\".",
    "You're a credit card warrior: full Bandos with an obsidian cape and 40 Slayer.",
    "Nice Twisted bow, shame you still don't know how to gear properly.",
    "You play Group Ironman just so you can finally pretend you have friends.",
    "Ultimate Ironman is just a fancy way of saying you enjoy digital hoarding.",
    "You're maxed and still standing at the Grand Exchange begging for attention.",
    # Quests, RNG and daily life
    "You hold spacebar through every quest and then complain that you don't know what to do.",
    "Your RNG is so bad you'd go dry on a guaranteed drop.",
    "Even Hans in Lumbridge is embarrassed to tell you how many days you've wasted.",
    "You've got 200m Fishing XP and still can't catch a break in real life.",
    "You're letting a 20-year-old Java game ruin your sleep schedule.",
    "Do your birdhouse runs. It's the closest you'll ever get to nature.",
    "You treat Sea Shanty 2 like it's Beethoven's 9th Symphony.",
    "Calling yourself a gamer when all you do is click green boxes on rooftops is wild.",
    "You probably still fall for \"trimming armour\" scams at the GE.",
    "Your real-life Agility level is definitely 1.",
    "Stop AFKing sand crabs and go AFK in a shower.",
    "You've got quest cape energy, and not in a good way.",
    "If procrastination were a skill, you'd have 200m XP in it.",
    "You're optimising tick cycles while your actual life is falling apart.",
    "I bet you put your OSRS total level on your dating profile.",
    "You only log in to bank-stand and flex pixel wealth at strangers.",
    "Honestly, closing the client would be the biggest achievement on your account.",
]
FLAMES = ["\U0001F525", "\U0001F480", "\U0001F62D", "\U0001FAE1", "\U0001F9EF"]


async def remember_user(store, user_id: int) -> None:
    """Called on every interaction with TradingCow: the fallback pool of people who can be burned."""
    try:
        pool = json.loads(await store.get("burn:pool") or "{}")
    except ValueError:
        pool = {}
    pool[str(user_id)] = int(time.time())
    if len(pool) > POOL_SIZE:
        pool = dict(sorted(pool.items(), key=lambda kv: -kv[1])[:POOL_SIZE])
    await store.set("burn:pool", json.dumps(pool))


async def opted_out(store) -> set[int]:
    return {int(x) for x in (await store.get("burn:optout") or "").split(",") if x}


async def pick_target(interaction: discord.Interaction) -> discord.abc.User | None:
    store = interaction.client.store
    out = await opted_out(store) | {interaction.client.user.id}
    guild = interaction.guild
    if PRESENCE and guild:
        online = [m for m in guild.members if not m.bot and m.id not in out and m.status != discord.Status.offline]
        if online:
            return random.choice(online)
    try:
        pool = json.loads(await store.get("burn:pool") or "{}")
    except ValueError:
        pool = {}
    week = time.time() - 7 * 86400
    ids = [int(u) for u, t in pool.items() if t > week and int(u) not in out]
    if not ids:
        return None
    uid = random.choice(ids)
    if guild:
        member = guild.get_member(uid)
        if member:
            return member
        try:
            return await guild.fetch_member(uid)
        except discord.HTTPException:
            return None
    return await interaction.client.fetch_user(uid)


@app_commands.command(name="randomburn", description="TradingCow roasts a random clan member (or someone you pick)")
@app_commands.describe(target="Pick someone to burn (leave empty for a random victim)")
async def randomburn_cmd(interaction: discord.Interaction, target: discord.Member | None = None) -> None:
    store = interaction.client.store
    key = f"burn:last:{interaction.guild_id}"
    last = float(await store.get(key) or 0)
    if time.time() - last < COOLDOWN:
        await interaction.response.send_message(
            f"The cow is still catching its breath \U0001F404 Try again in {int(COOLDOWN - (time.time() - last))}s.",
            ephemeral=True)
        return
    if target and (target.bot or target.id in await opted_out(store)):
        await interaction.response.send_message("That one is off-limits. Pick someone else.", ephemeral=True)
        return
    victim = target or await pick_target(interaction)
    if not victim:
        await interaction.response.send_message("Nobody to burn right now. Try picking someone with target.", ephemeral=True)
        return
    await store.set(key, str(time.time()))
    burn = random.choice(BURNS)
    e = discord.Embed(description=f"### {random.choice(FLAMES)} {burn}", color=0xE67E22)
    e.set_footer(text=f"Burn requested by {interaction.user.display_name} · /noburn to opt out")
    await interaction.response.send_message(content=victim.mention, embed=e,
                                            allowed_mentions=discord.AllowedMentions(users=True))


@app_commands.command(name="noburn", description="Opt out of (or back into) /randomburn")
async def noburn_cmd(interaction: discord.Interaction) -> None:
    store = interaction.client.store
    out = await opted_out(store)
    if interaction.user.id in out:
        out.discard(interaction.user.id)
        msg = "You're back in the burn pool. Brave. \U0001F525"
    else:
        out.add(interaction.user.id)
        msg = "Done, TradingCow won't burn you anymore. Run /noburn again to opt back in."
    await store.set("burn:optout", ",".join(str(u) for u in sorted(out)))
    await interaction.response.send_message(msg, ephemeral=True)


def setup_burns(bot) -> None:
    bot.tree.add_command(randomburn_cmd)
    bot.tree.add_command(noburn_cmd)
