"""Regression tests for the ten-message daily private chat allowance and VIP sales panel."""
import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, DailyAIUsage, User
from bot.handlers.ai_chat import _consume_free_companion_message, _PRIVATE_COMPANION_GATE
from bot.handlers.ultra_vip import VIP_SALES_TEXT
from bot.handlers.vip import vip_plans_keyboard


class VipCompanionTrialTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.factory() as session:
            session.add(User(id=9001, first_name="Trial Tester", telegram_id=9001))
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_first_ten_messages_are_free_and_eleventh_is_gated(self):
        async with self.factory() as session:
            user = await session.get(User, 9001)
            for expected in range(1, 11):
                self.assertEqual(await _consume_free_companion_message(session, user), expected)
            self.assertIsNone(await _consume_free_companion_message(session, user))
            await session.commit()
        async with self.factory() as session:
            user = await session.get(User, 9001)
            self.assertEqual((await session.get(DailyAIUsage, 9001)).used_count, 10)

    async def test_allowance_resets_after_24_hours(self):
        async with self.factory() as session:
            session.add(DailyAIUsage(
                user_id=9001,
                used_count=10,
                window_started_at=datetime.now(timezone.utc) - timedelta(hours=25),
            ))
            await session.commit()
        async with self.factory() as session:
            user = await session.get(User, 9001)
            self.assertEqual(await _consume_free_companion_message(session, user), 1)
            usage = await session.get(DailyAIUsage, 9001)
            self.assertEqual(usage.used_count, 1)
            reset_at = usage.window_started_at
            if reset_at.tzinfo is None:
                reset_at = reset_at.replace(tzinfo=timezone.utc)
            self.assertGreater(reset_at, datetime.now(timezone.utc) - timedelta(minutes=1))

    async def test_missing_trial_state_fails_closed(self):
        self.assertIsNone(await _consume_free_companion_message(None, None))

    def test_teaser_copy_is_exact(self):
        self.assertEqual(
            _PRIVATE_COMPANION_GATE.splitlines(),
            [
                "💔 Aaj ke aapke 10 free messages khatam ho gaye hain!",
                "",
                "Unlimited private chat aur full conversation memory jari rakhne ke liye VIP unlock karein 👑",
            ],
        )

    def test_vip_sales_panel_and_three_stars_plans_are_present(self):
        self.assertIn("💎 𝐀𝐋𝐄𝐗𝐀 𝐏𝐑𝐈𝐕𝐀𝐓𝐄 𝐕𝐈𝐏 𝐌𝐎𝐃𝐄 ✨", VIP_SALES_TEXT)
        self.assertIn("Choose your VIP plan below to unlock now 👇", VIP_SALES_TEXT)
        labels = [button.text for row in vip_plans_keyboard().inline_keyboard for button in row]
        self.assertEqual(labels, [
            "✨ 3 Days Trial — 50 Stars",
            "🔥 7 Days (Best Value) — 100 Stars",
            "👑 1 Month VIP — 300 Stars",
        ])


if __name__ == "__main__":
    unittest.main()
