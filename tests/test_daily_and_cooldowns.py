"""
Tests for persistent cooldowns and daily challenge payouts.
Run from the repo root: python -m unittest discover tests
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.jobs import daily_challenge as dc
from src.services.cooldowns import Cooldowns


class FakeKV:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    async def kv_get(self, scope, key):
        return self.data.get((str(scope), key))

    async def kv_set(self, scope, key, value):
        self.data[(str(scope), key)] = str(value)


class FakeEconomy:
    def __init__(self) -> None:
        self.awards: list[dict] = []

    async def award_beans_discord(self, **kw):
        self.awards.append(kw)
        return 100


class FakeMessage:
    def __init__(self, channel_id: int, user_id: int, content: str, bot: bool = False) -> None:
        self.channel = SimpleNamespace(id=channel_id)
        self.author = SimpleNamespace(id=user_id, bot=bot, display_name=f"u{user_id}")
        self.content = content
        self.reactions: list[str] = []

    async def add_reaction(self, emoji):
        self.reactions.append(emoji)

    async def reply(self, *a, **kw):
        pass


class PersistentCooldownTest(unittest.IsolatedAsyncioTestCase):
    async def test_survives_restart(self) -> None:
        kv = FakeKV()
        c1 = Cooldowns()
        c1.attach_store(kv)
        ok, _ = await c1.try_acquire_persistent("cafe.daily.en", 1, "en:1", 86400, now_epoch=1000)
        self.assertTrue(ok)

        # New process (deploy): fresh Cooldowns, same database.
        c2 = Cooldowns()
        c2.attach_store(kv)
        ok, remaining = await c2.try_acquire_persistent("cafe.daily.en", 1, "en:1", 86400, now_epoch=1000 + 3600)
        self.assertFalse(ok)
        self.assertEqual(remaining, 86400 - 3600)

        ok, _ = await c2.try_acquire_persistent("cafe.daily.en", 1, "en:1", 86400, now_epoch=1000 + 86400)
        self.assertTrue(ok)

    async def test_users_are_separate(self) -> None:
        c = Cooldowns()
        c.attach_store(FakeKV())
        self.assertTrue((await c.try_acquire_persistent("w", 1, "en:1", 60, now_epoch=0))[0])
        self.assertTrue((await c.try_acquire_persistent("w", 2, "en:2", 60, now_epoch=0))[0])
        self.assertFalse((await c.try_acquire_persistent("w", 1, "en:1", 60, now_epoch=10))[0])

    async def test_without_store_falls_back_to_memory(self) -> None:
        c = Cooldowns()
        self.assertTrue((await c.try_acquire_persistent("w", 1, "x", 60, now_epoch=0))[0])
        self.assertFalse((await c.try_acquire_persistent("w", 1, "x", 60, now_epoch=10))[0])


class PickTest(unittest.TestCase):
    def test_pick_is_stable_and_rotates(self) -> None:
        self.assertEqual(dc._pick(dc.EN_CHALLENGES, "2026-12-08"), dc._pick(dc.EN_CHALLENGES, "2026-12-08"))
        self.assertNotEqual(dc._pick(dc.EN_CHALLENGES, "2026-12-08"), dc._pick(dc.EN_CHALLENGES, "2026-12-09"))


class ChallengePayoutTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.kv = FakeKV()
        self.eco = FakeEconomy()
        self.job = dc.DailyChallengeJob(repo=self.kv, en_guild_id=111, nl_guild_id=222, economy=self.eco)
        await self.kv.kv_set(111, dc.KV_EN_CHALLENGE_DATE, "2026-12-08")
        await self.kv.kv_set(222, dc.KV_NL_CHALLENGE_DATE, "2026-12-08")

    async def test_pays_once_per_challenge(self) -> None:
        m = FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 5, "Today I walked to the market")
        self.assertTrue(await self.job.handle_discord_message(m))
        self.assertEqual(len(self.eco.awards), 1)
        self.assertEqual(self.eco.awards[0]["amount"], dc.BEANS_CHALLENGE)
        self.assertEqual(self.eco.awards[0]["guild_id"], "en")
        self.assertEqual(m.reactions, ["✅"])

        await self.job.handle_discord_message(FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 5, "and another long reply here"))
        self.assertEqual(len(self.eco.awards), 1)

        # Next day's challenge pays again.
        await self.kv.kv_set(111, dc.KV_EN_CHALLENGE_DATE, "2026-12-09")
        await self.job.handle_discord_message(FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 5, "a new day, a new answer"))
        self.assertEqual(len(self.eco.awards), 2)

    async def test_dutch_channel_pays_dutch_beans(self) -> None:
        await self.job.handle_discord_message(FakeMessage(dc.NL_CHALLENGE_CHANNEL_ID, 7, "Ik fiets elke dag naar werk"))
        self.assertEqual(self.eco.awards[0]["guild_id"], "nl")

    async def test_short_replies_and_bots_do_not_pay(self) -> None:
        await self.job.handle_discord_message(FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 5, "nice one"))
        await self.job.handle_discord_message(FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 6, "I am a bot message", bot=True))
        self.assertEqual(self.eco.awards, [])

    async def test_other_channels_are_ignored(self) -> None:
        self.assertFalse(await self.job.handle_discord_message(FakeMessage(42, 5, "this is somewhere else")))
        self.assertEqual(self.eco.awards, [])

    async def test_no_challenge_posted_yet(self) -> None:
        job = dc.DailyChallengeJob(repo=FakeKV(), en_guild_id=111, economy=self.eco)
        await job.handle_discord_message(FakeMessage(dc.EN_CHALLENGE_CHANNEL_ID, 5, "Today I walked to the market"))
        self.assertEqual(self.eco.awards, [])


if __name__ == "__main__":
    unittest.main()
