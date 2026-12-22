"""Regression tests for the three-message private companion trial and VIP sales panel."""
import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, User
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

    async def test_first_three_messages_are_free_and_fourth_is_gated(self):
        async with self.factory() as session:
            user = await session.get(User, 9001)
            self.assertEqual(await _consume_free_companion_message(session, user), 1)
            self.assertEqual(await _consume_free_companion_message(session, user), 2)
            self.assertEqual(await _consume_free_companion_message(session, user), 3)
            self.assertEqual(await _consume_free_companion_message(session, user), 3)
            await session.commit()
        async with self.factory() as session:
            user = await session.get(User, 9001)
            self.assertEqual(user.free_companion_used, 3)

    async def test_missing_trial_state_fails_closed(self):
        self.assertEqual(await _consume_free_companion_message(None, None), 3)

    def test_teaser_copy_is_exact(self):
        self.assertEqual(
            _PRIVATE_COMPANION_GATE,
            "✨ You’ve used your 3 free private chat messages!\\n\\n"
            "Upgrade to Alexa VIP Mode to unlock unlimited private conversations, instant priority AI replies, and exclusive VIP access. 👇",
        )

    def test_vip_sales_panel_and_three_stars_plans_are_present(self):
        self.assertIn("💎 𝐀𝐋𝐄𝐗𝐀 𝐏𝐑𝐈𝐕𝐀𝐓𝐄 𝐕𝐈𝐏 𝐌𝐎𝐃𝐄 ✨", VIP_SALES_TEXT)
        self.assertIn("Choose your VIP plan below to unlock now 👇", VIP_SALES_TEXT)
        labels = [button.text for row in vip_plans_keyboard().inline_keyboard for button in row]
        self.assertEqual(labels, [
            "⚡ 3 Days — 30 Stars",
            "🔥 7 Days — 60 Stars",
            "👑 30 Days — 150 Stars",
        ])

if __name__ == "__main__":
    unittest.main()
