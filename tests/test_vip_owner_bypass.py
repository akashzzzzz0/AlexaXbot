"""Regression tests for the VIP Companion owner free-activation bypass."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, User
from bot.handlers.vip import _extend_vip_access, vip_buy_plan
from bot.handlers.ai_chat import _has_private_chat_access


class VipOwnerBypassTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.factory() as session:
            session.add(User(id=7001, telegram_id=7001, first_name="Owner"))
            session.add(User(id=7002, telegram_id=7002, first_name="Customer"))
            await session.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()

    def _callback(self, user_id, days=3):
        message = SimpleNamespace(
            chat=SimpleNamespace(type="private", id=user_id),
            answer=AsyncMock(),
        )
        bot = SimpleNamespace(send_invoice=AsyncMock())
        return SimpleNamespace(
            message=message,
            from_user=SimpleNamespace(id=user_id),
            data=f"vip:buy:{days}",
            bot=bot,
            answer=AsyncMock(),
        )

    async def test_owner_bypass_activates_vip_without_invoice(self):
        callback = self._callback(7001, 7)
        with patch("bot.config.settings.BOT_OWNER_ID", 7001), patch(
            "bot.config.settings.OWNER_ID", 0
        ):
            async with self.factory() as session:
                user = await session.get(User, 7001)
                await vip_buy_plan(callback, db_session=session, db_user=user)
                self.assertTrue(user.is_vip)
                self.assertIsNotNone(user.vip_expiry)
                await session.refresh(user)
                self.assertTrue(user.is_vip)
                expiry = user.vip_expiry
                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=timezone.utc)
                self.assertGreater(expiry, datetime.now(timezone.utc))
        callback.bot.send_invoice.assert_not_awaited()
        callback.message.answer.assert_awaited_once_with(
            "✅ Owner Bypass: VIP activated for 7 days (Free Test Mode)!"
        )

    async def test_owner_alias_is_also_recognized(self):
        callback = self._callback(7001, 3)
        with patch("bot.config.settings.BOT_OWNER_ID", 0), patch(
            "bot.config.settings.OWNER_ID", 7001
        ):
            async with self.factory() as session:
                user = await session.get(User, 7001)
                await vip_buy_plan(callback, db_session=session, db_user=user)
        callback.bot.send_invoice.assert_not_awaited()
        callback.message.answer.assert_awaited_once_with(
            "✅ Owner Bypass: VIP activated for 3 days (Free Test Mode)!"
        )

    async def test_either_configured_owner_id_is_authorized(self):
        callback = self._callback(7001, 30)
        with patch("bot.config.settings.BOT_OWNER_ID", 9999), patch(
            "bot.config.settings.OWNER_ID", 7001
        ):
            async with self.factory() as session:
                user = await session.get(User, 7001)
                await vip_buy_plan(callback, db_session=session, db_user=user)
        callback.bot.send_invoice.assert_not_awaited()
        callback.message.answer.assert_awaited_once_with(
            "✅ Owner Bypass: VIP activated for 30 days (Free Test Mode)!"
        )

    async def test_normal_user_still_receives_stars_invoice(self):
        callback = self._callback(7002, 30)
        with patch("bot.config.settings.BOT_OWNER_ID", 7001), patch(
            "bot.config.settings.OWNER_ID", 0
        ):
            await vip_buy_plan(callback)
        callback.bot.send_invoice.assert_awaited_once()
        invoice = callback.bot.send_invoice.await_args.kwargs
        self.assertEqual(invoice["currency"], "XTR")
        self.assertEqual(invoice["prices"][0].amount, 300)
        callback.message.answer.assert_not_awaited()

    def test_owner_has_private_chat_access_without_database_vip(self):
        user = SimpleNamespace(is_vip=False, vip_expiry=None, free_companion_used=3)
        with patch("bot.config.settings.BOT_OWNER_ID", 7001), patch(
            "bot.config.settings.OWNER_ID", 0
        ):
            self.assertTrue(_has_private_chat_access(7001, user))

    def test_owner_alias_has_private_chat_access(self):
        user = SimpleNamespace(is_vip=False, vip_expiry=None, free_companion_used=3)
        with patch("bot.config.settings.BOT_OWNER_ID", 0), patch(
            "bot.config.settings.OWNER_ID", 7001
        ):
            self.assertTrue(_has_private_chat_access(7001, user))

    def test_active_vip_has_private_chat_access(self):
        user = SimpleNamespace(
            is_vip=True,
            vip_expiry=datetime.now(timezone.utc) + timedelta(days=1),
        )
        with patch("bot.config.settings.BOT_OWNER_ID", 9999), patch(
            "bot.config.settings.OWNER_ID", 0
        ):
            self.assertTrue(_has_private_chat_access(7002, user))

    def test_expired_vip_does_not_have_private_chat_access(self):
        user = SimpleNamespace(
            is_vip=True,
            vip_expiry=datetime.now(timezone.utc) - timedelta(days=1),
        )
        with patch("bot.config.settings.BOT_OWNER_ID", 9999), patch(
            "bot.config.settings.OWNER_ID", 0
        ):
            self.assertFalse(_has_private_chat_access(7002, user))

    def test_vip_expiry_extends_from_existing_active_expiry(self):
        now = datetime(2026, 12, 22, tzinfo=timezone.utc)
        user = SimpleNamespace(
            is_vip=True,
            vip_expiry=now + timedelta(days=2),
        )
        expiry = _extend_vip_access(user, 3, now=now)
        self.assertEqual(expiry, now + timedelta(days=5))
        self.assertTrue(user.is_vip)


if __name__ == "__main__":
    unittest.main()
