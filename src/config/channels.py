from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DiscordInstruction:
    channel_id: int
    marker: str
    title: str
    body: str
    commands: tuple[str, ...]
    notes: tuple[str, ...] = ()


# Discord hubs
EN_HUB_CHANNEL_ID = 1482998106898563092
NL_HUB_CHANNEL_ID = 1482998054121377903

# Discord game channels - English server
WORD_CHAIN_CHANNEL_ID = 1481745881123520573   # #word-chain-and-flags (Word Chain + Geo Flags)
WORDLE_CHANNEL_ID = 1481745735652474920
UNSCRAMBLE_CHANNEL_ID = 0   # channel deleted Jan 2027 (unplayed since Oct); 0 = game off
LEADERBOARD_CHANNEL_ID = EN_HUB_CHANNEL_ID   # old leaderboard channel no longer exists; panel lives in #games-guide
ENGLISH_PRACTICE_GAME_CHANNEL_ID = 0   # channel no longer exists
GEO_LEARNING_CHANNEL_ID = 0
GEO_FLAGS_CHANNEL_ID = WORD_CHAIN_CHANNEL_ID   # #geo-flags merged into the word chain channel, Jan 2027
# Bean commands (/cafe daily, beans, help, shop) run in the games guide since Jan 2027.
EN_BEANS_CHANNEL_ID = EN_HUB_CHANNEL_ID
GEO_LANGUAGE_CHANNEL_ID = 0   # channel no longer exists

# Discord game channels - Dutch server (all deleted in the Jan 2027 NL cleanup; kept for reference)
DUTCH_WORDLE_CHANNEL_ID = 1482763022173995119
DUTCH_UNSCRAMBLE_CHANNEL_ID = 1482763069238153419
DUTCH_WORD_CHAIN_CHANNEL_ID = 1482763114842816765
DUTCH_NIET_GEEN_CHANNEL_ID = 1487175077702275273
DUTCH_BIJVOEGLIJK_CHANNEL_ID = 1489703986129801216
DUTCH_DE_OF_HET_CHANNEL_ID = 1489704987859615895


DISCORD_GAME_INSTRUCTIONS: tuple[DiscordInstruction, ...] = (
    DiscordInstruction(
        channel_id=WORDLE_CHANNEL_ID,
        marker="instructions:discord:wordle:en:v1",
        title="Wordle",
        body="Guess the hidden 5-letter English word. Everyone plays in this channel.",
        commands=(
            "/games wordle_start - start today's puzzle",
            "/games wordle_hint - reveal one letter",
            "/games wordle_restart - restart the channel puzzle",
        ),
        notes=("Type each 5-letter guess as a normal message in this channel.",),
    ),
    DiscordInstruction(
        channel_id=WORD_CHAIN_CHANNEL_ID,
        marker="instructions:discord:word-chain:en:v1",
        title="Word Chain",
        body="Build a chain where each word starts with the previous word's last letter.",
        commands=(
            "/games wordchain_start - start a live chain",
        ),
        notes=("Type each next word as a normal message in this channel.",),
    ),
    DiscordInstruction(
        channel_id=GEO_FLAGS_CHANNEL_ID,
        marker="instructions:discord:geo-flags:en:v1",
        title="GeoGuessr Flags",
        body="Guess the country from the flag challenge. Word Chain is played in this channel too.",
        commands=(
            "/geoguessr flags_start - start a flag round",
            "/geoguessr flags_stop - stop your current round",
            "/geoguessr flags_help - show the rules",
        ),
        notes=("Answer in this channel when a round is active.",),
    ),

)


def build_telegram_instruction_text(bot_username: str | None = None) -> str:
    suffix = f"@{bot_username}" if bot_username else ""
    return (
        "Café Arcade: how to play\n\n"
        "Start a game with a command, then type your answers as normal messages. "
        "One player per game at a time.\n\n"
        "Wordle\n"
        "/wordle - start today's 5-letter puzzle\n"
        "/hint - reveal one letter\n\n"
        "Unscramble\n"
        "/unscramble - start a scrambled word\n"
        "/hint - get a clue\n"
        "/skip - reveal the answer\n\n"
        "Word Chain\n"
        "/wordchain - start a word chain\n"
        "/stopchain - end the chain\n\n"
        "/end - end your active game\n"
        "/help - show all commands\n\n"
        f"Command not working? Add the bot name, like /wordle{suffix}."
    )
