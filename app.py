from __future__ import annotations

import asyncio
import contextlib
import signal
from pathlib import Path

from src.config.settings import Settings
from src.logging.setup import setup_logging

from src.db.connection import Database
from src.db.migrations import run_migrations

from src.db.repo.users_repo import UsersRepository
from src.db.repo.economy_repo import EconomyRepository
from src.db.repo.leaderboard_repo import LeaderboardRepository
from src.db.repo.leaderboard_posts_repo import LeaderboardPostsRepository
from src.db.repo.games_repo import GamesRepository
from src.db.repo.shop_repo import ShopRepository

from src.services.shop_service import ShopService
from src.services.shop_items import ShopItems, DutchShopItems
from src.services.cooldowns import Cooldowns
from src.services.economy_service import EconomyService
from src.services.game_registry import GameRegistry
from src.services.leaderboard_service import LeaderboardService
from src.services.leaderboard_publisher import LeaderboardPublisher, LeaderboardConfig
from src.services.rewards_service import RewardsService
from src.services.wordlist import WordList
from src.config.channels import (
    DUTCH_BIJVOEGLIJK_CHANNEL_ID,
    DUTCH_DE_OF_HET_CHANNEL_ID,
    DUTCH_NIET_GEEN_CHANNEL_ID,
    DUTCH_UNSCRAMBLE_CHANNEL_ID,
    DUTCH_WORDLE_CHANNEL_ID,
    DUTCH_WORD_CHAIN_CHANNEL_ID,
    GEO_FLAGS_CHANNEL_ID,
    GEO_LANGUAGE_CHANNEL_ID,
    GEO_LEARNING_CHANNEL_ID,
    LEADERBOARD_CHANNEL_ID,
    UNSCRAMBLE_CHANNEL_ID,
    WORDLE_CHANNEL_ID,
    WORD_CHAIN_CHANNEL_ID,
)

from src.games.english.word_chain import WordChainGame
from src.games.english.wordle import WordleGame
from src.games.english.unscramble import UnscrambleGame

from src.services.geo_learning_bank import GeoLearningBank
from src.games.geoguessr.learning import GeoLearningGame

from src.services.geo_quiz_bank import GeoQuizBank
from src.games.geoguessr.flags_game import GeoFlagsGame
from src.games.geoguessr.language_game import GeoLanguageGame

from src.games.dutch.wordle_nl import DutchWordleGame
from src.games.dutch.unscramble_nl import DutchUnscrambleGame
from src.games.dutch.word_chain_nl import DutchWordChainGame
from src.games.dutch.niet_geen import NietGeenGame
from src.games.dutch.grammar_choice_quiz import (
    BIJVOEGLIJK_E_QUESTIONS,
    DE_OF_HET_QUESTIONS,
    GrammarChoiceQuizGame,
)
from src.games.unfair_quiz import UnfairQuizGame

from src.jobs.daily_challenge import DailyChallengeJob
from src.platforms.discord.bot import build_discord_bot
from src.platforms.telegram.bot import build_telegram_bot
from src.tracker.bot import run_tracker
from src.tradingcow.bot import run_tradingcow

# ---- Assets ----
# Big lists: every word that counts as a valid guess.
WORDS_TXT_PATH = Path("src/assets/words_en.txt")
WORDS_NL_COMPLEET_PATH = Path("src/assets/words_nl_compleet.txt")
# Curated lists: common words the games pick puzzles from.
ANSWERS_EN_PATH = Path("src/assets/answers_en.txt")
ANSWERS_NL_PATH = Path("src/assets/answers_nl.txt")
# Slurs: never a valid guess, never an answer.
BLOCKLIST_EN_PATH = Path("src/assets/blocklist_en.txt")
BLOCKLIST_NL_PATH = Path("src/assets/blocklist_nl.txt")

async def main() -> None:
    settings = Settings.load()
    setup_logging(settings)

    # --- DB ---
    db = Database(settings.db_path)
    await db.connect()
    await run_migrations(db)

    # --- Load English word list ---
    wordlist = WordList.load_from_txt(
        WORDS_TXT_PATH,
        answers_path=ANSWERS_EN_PATH,
        blocklist_path=BLOCKLIST_EN_PATH,
    )

    # --- Load Dutch word list (OpenTaal; capitalised entries are proper nouns) ---
    wordlist_nl = WordList.load_from_txt(
        WORDS_NL_COMPLEET_PATH,
        answers_path=ANSWERS_NL_PATH,
        blocklist_path=BLOCKLIST_NL_PATH,
        skip_capitalized=True,
    )

    # --- Repositories ---
    users_repo = UsersRepository(db)
    economy_repo = EconomyRepository(db)
    leaderboard_repo = LeaderboardRepository(db)
    leaderboard_posts_repo = LeaderboardPostsRepository(db)
    games_repo = GamesRepository(db)
    shop_repo = ShopRepository(db)

    # --- Games leaderboard publisher ---
    games_leaderboard_keys = [
        "word_chain",
        "wordle",
        "unscramble",
        "geo_flags",
        "geo_language",
        "word_chain_nl",
        "wordle_nl",
        "unscramble_nl",
        "niet_geen",
        "grammar_choice_quiz",
        "unfair_quiz",
    ]
    dutch_game_keys = ["word_chain_nl", "wordle_nl", "unscramble_nl", "niet_geen", "grammar_choice_quiz", "unfair_quiz"]
    games_leaderboard_labels = {
        "word_chain": "Word Chain",
        "wordle": "Wordle",
        "unscramble": "Unscramble",
        "geo_flags": "Geo Flags",
        "geo_language": "Geo Language",
        "word_chain_nl": "Woordketting",
        "wordle_nl": "Woordle",
        "unscramble_nl": "Ontwar het Woord",
        "niet_geen": "Niet vs Geen",
        "grammar_choice_quiz": "Grammatica Quiz",
        "unfair_quiz": "Oneerlijke Quiz",
    }
    dutch_game_labels = {
        "word_chain_nl": "Woordketting",
        "wordle_nl": "Woordle",
        "unscramble_nl": "Ontwar het Woord",
        "niet_geen": "Niet vs Geen",
        "grammar_choice_quiz": "Grammatica Quiz",
        "unfair_quiz": "Oneerlijke Quiz",
    }

    leaderboard_publisher = LeaderboardPublisher(
        config=LeaderboardConfig(
            platform="discord",
            channel_id=LEADERBOARD_CHANNEL_ID,
            english_game_keys=games_leaderboard_keys,
            game_labels=games_leaderboard_labels,
            limit=10,
            debounce_seconds=10.0,
            board_key="games_leaderboard_v1",
            include_all_guilds=True,
        ),
        leaderboard_repo=leaderboard_repo,
        posts_repo=leaderboard_posts_repo,
    )

    # --- Dutch leaderboard publisher (#voortgang) ---
    dutch_leaderboard_publisher = None
    if settings.dutch_guild_id and settings.dutch_channel_progress:
        dutch_leaderboard_publisher = LeaderboardPublisher(
            config=LeaderboardConfig(
                platform="discord",
                channel_id=int(settings.dutch_channel_progress),
                english_game_keys=dutch_game_keys,
                game_labels=dutch_game_labels,
                limit=10,
                debounce_seconds=10.0,
                board_key="dutch_dropdown_v2",
            ),
            leaderboard_repo=leaderboard_repo,
            posts_repo=leaderboard_posts_repo,
        )

    # --- Services ---
    rewards = RewardsService()

    economy_service = EconomyService(
        users_repo=users_repo,
        economy_repo=economy_repo,
        leaderboard_publisher=leaderboard_publisher,
    )

    leaderboard_service = LeaderboardService(
        users_repo=users_repo,
        leaderboard_repo=leaderboard_repo,
    )

    cooldowns = Cooldowns()
    # /daily and /work cooldowns live in SQLite so a deploy does not reset them.
    cooldowns.attach_store(users_repo)

    # --- English shop service ---
    shop_service = ShopService(
        users_repo=users_repo,
        economy=economy_service,
        shop_repo=shop_repo,
    )

    # --- Dutch shop service (separate ShopService instance, same repo) ---
    dutch_shop_service = ShopService(
        users_repo=users_repo,
        economy=economy_service,
        shop_repo=shop_repo,
    )

    # --- Seed English shop catalog ---
    try:
        for it in ShopItems.all().values():
            await shop_repo.upsert_item(
                item_key=it.key,
                name=it.name,
                description=it.description,
                price=int(it.cost_beans),
                max_use_per_day=int(it.max_uses_per_day),
                max_inventory=int(it.max_stack),
            )
    except Exception:
        pass

    # --- Seed Dutch shop catalog ---
    try:
        for it in DutchShopItems.all().values():
            await shop_repo.upsert_item(
                item_key=it.key,
                name=it.name,
                description=it.description,
                price=int(it.cost_beans),
                max_use_per_day=int(it.max_uses_per_day),
                max_inventory=int(it.max_stack),
            )
    except Exception:
        pass

    game_registry = GameRegistry()

    # --- Games: Word Chain ---
    word_chain = WordChainGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist,
        allowed_channel_ids={WORD_CHAIN_CHANNEL_ID},
        leaderboard_publisher=leaderboard_publisher,
    )
    game_registry.register(word_chain)

    # --- Games: Wordle ---
    wordle = WordleGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist,
        allowed_channel_ids={WORDLE_CHANNEL_ID},
        leaderboard_publisher=leaderboard_publisher,
    )
    game_registry.register(wordle)

    # --- Games: Unscramble ---
    unscramble = UnscrambleGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist,
        allowed_channel_ids={UNSCRAMBLE_CHANNEL_ID},
        leaderboard_publisher=leaderboard_publisher,
    )
    game_registry.register(unscramble)

    # --- Games: Dutch Wordle ---
    wordle_nl = DutchWordleGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist_nl,
        allowed_channel_ids={DUTCH_WORDLE_CHANNEL_ID},
        leaderboard_publisher=dutch_leaderboard_publisher,
    )
    game_registry.register(wordle_nl)

    # --- Games: Dutch Unscramble ---
    unscramble_nl = DutchUnscrambleGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist_nl,
        allowed_channel_ids={DUTCH_UNSCRAMBLE_CHANNEL_ID},
        leaderboard_publisher=dutch_leaderboard_publisher,
    )
    game_registry.register(unscramble_nl)

    # --- Games: Dutch Word Chain ---
    word_chain_nl = DutchWordChainGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        cooldowns=cooldowns,
        wordlist=wordlist_nl,
        allowed_channel_ids={DUTCH_WORD_CHAIN_CHANNEL_ID},
        leaderboard_publisher=dutch_leaderboard_publisher,
    )
    game_registry.register(word_chain_nl)

    # --- Games: Niet vs Geen ---
    niet_geen_game = NietGeenGame(
        games_repo=games_repo,
        users_repo=users_repo,
        economy=economy_service,
        rewards=rewards,
        allowed_channel_ids={DUTCH_NIET_GEEN_CHANNEL_ID},
    )

    # --- Games: Unfair Quiz ---
    unfair_quiz = UnfairQuizGame(economy=economy_service)
    bijvoeglijk_e_quiz = GrammarChoiceQuizGame(
        title="Bijvoeglijk naamwoord: -e of geen -e",
        start_text=(
            "**Bijvoeglijk naamwoord Quiz**\n\n"
            "10 vragen over **-e of geen -e**.\n"
            "Regel: de-woorden altijd -e, het-woord met het ook -e, "
            "maar het-woord met een krijgt geen -e.\n"
            "Iedereen in dit kanaal kan meedoen."
        ),
        done_text="Bijvoeglijk naamwoord Quiz",
        help_footer="Gebruik /bijvoeglijk_start om opnieuw te beginnen of druk op Opnieuw spelen.",
        questions=BIJVOEGLIJK_E_QUESTIONS,
        allowed_channel_ids={DUTCH_BIJVOEGLIJK_CHANNEL_ID},
        economy=economy_service,
    )
    de_of_het_quiz = GrammarChoiceQuizGame(
        title="De of Het Quiz",
        start_text=(
            "**De of Het Quiz**\n\n"
            "10 woorden. Kies steeds **de** of **het**.\n"
            "Na elke vraag zie je meteen het juiste lidwoord met korte uitleg."
        ),
        done_text="De of Het Quiz",
        help_footer="Gebruik /deofhet_start om opnieuw te beginnen of druk op Opnieuw spelen.",
        questions=DE_OF_HET_QUESTIONS,
        allowed_channel_ids={DUTCH_DE_OF_HET_CHANNEL_ID},
        economy=economy_service,
    )

    # --- Games: Geo Learning ---
    geo_learning_bank = GeoLearningBank()
    geo_learning = None
    if int(GEO_LEARNING_CHANNEL_ID) > 0:
        geo_learning = GeoLearningGame(
            bank=geo_learning_bank,
            allowed_channel_ids={int(GEO_LEARNING_CHANNEL_ID)},
        )
        game_registry.register(geo_learning)

    # --- GeoGuessr arcade ---
    geo_quiz_bank = GeoQuizBank.load_from_assets()

    geo_flags = None
    if int(GEO_FLAGS_CHANNEL_ID) > 0:
        geo_flags = GeoFlagsGame(
            games_repo=games_repo,
            users_repo=users_repo,
            economy=economy_service,
            rewards=rewards,
            cooldowns=cooldowns,
            bank=geo_quiz_bank,
            allowed_channel_ids={int(GEO_FLAGS_CHANNEL_ID)},
            leaderboard_publisher=leaderboard_publisher,
        )
        game_registry.register(geo_flags)

    geo_language = None
    if int(GEO_LANGUAGE_CHANNEL_ID) > 0:
        geo_language = GeoLanguageGame(
            games_repo=games_repo,
            users_repo=users_repo,
            economy=economy_service,
            rewards=rewards,
            cooldowns=cooldowns,
            bank=geo_quiz_bank,
            allowed_channel_ids={int(GEO_LANGUAGE_CHANNEL_ID)},
            leaderboard_publisher=leaderboard_publisher,
        )
        game_registry.register(geo_language)

    # --- DI container ---
    services = {
        "db": db,
        "users_repo": users_repo,
        "economy": economy_service,
        "rewards": rewards,
        "cooldowns": cooldowns,
        "leaderboard": leaderboard_service,
        "leaderboard_publisher": leaderboard_publisher,
        "dutch_leaderboard_publisher": dutch_leaderboard_publisher,
        "leaderboard_repo": leaderboard_repo,
        "leaderboard_posts_repo": leaderboard_posts_repo,
        "games_repo": games_repo,
        "game_registry": game_registry,
        "wordlist": wordlist,
        "word_chain": word_chain,
        "wordle": wordle,
        "unscramble": unscramble,
        # English shop
        "shop_repo": shop_repo,
        "shop": shop_service,
        # Dutch shop
        "dutch_shop": dutch_shop_service,
        # Dutch games
        "wordle_nl": wordle_nl,
        "unscramble_nl": unscramble_nl,
        "word_chain_nl": word_chain_nl,
        "niet_geen": niet_geen_game,
        "unfair_quiz": unfair_quiz,
        "bijvoeglijk_e_quiz": bijvoeglijk_e_quiz,
        "de_of_het_quiz": de_of_het_quiz,
        # geo
        "geo_learning_bank": geo_learning_bank,
        "geo_learning": geo_learning,
        "geo_quiz_bank": geo_quiz_bank,
        "geo_flags": geo_flags,
        "geo_language": geo_language,
    }

    # --- Daily Challenge ---
    daily_challenge = DailyChallengeJob(
        repo=users_repo,
        en_guild_id=settings.discord_guild_id,
        nl_guild_id=settings.dutch_guild_id,
        economy=economy_service,
    )
    services["daily_challenge"] = daily_challenge

    # --- Discord bot ---
    discord_bot = build_discord_bot(settings=settings, services=services)
    telegram_bot = None
    telegram_task = None
    if settings.telegram_token:
        telegram_bot = build_telegram_bot(services=services, token=settings.telegram_token)
        telegram_task = asyncio.create_task(telegram_bot.run())

    daily_challenge.start(discord_bot)

    # --- TradingCow (separate bot, only runs when TRADINGCOW_DISCORD_TOKEN is set) ---
    tradingcow_task = asyncio.create_task(run_tradingcow(settings.db_path.parent))

    # --- Tracker (Growth with Lucas stats bot, only runs when TRACKER_DISCORD_TOKEN is set) ---
    tracker_task = asyncio.create_task(run_tracker(settings.db_path.parent))

    # Render stops the old process with SIGTERM on every deploy. Turn that into a normal shutdown, so the
    # bots close properly (TradingCow then ends a running quiz with a note instead of leaving dead buttons).
    main_task = asyncio.current_task()
    with contextlib.suppress(NotImplementedError, RuntimeError):
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, main_task.cancel)

    try:
        await discord_bot.start(settings.discord_token)
    finally:
        for extra_task in (tradingcow_task, tracker_task):
            extra_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await extra_task
        if telegram_task:
            telegram_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await telegram_task
        if telegram_bot:
            await telegram_bot.stop()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
