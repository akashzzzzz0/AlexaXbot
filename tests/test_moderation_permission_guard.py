"""Regression tests for Telegram moderation permission guards."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.services.moderation_service import ban_user, mute_user


class ModerationPermissionGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_ban_is_skipped_and_admins_are_notified_without_ban_right(self):
        bot = SimpleNamespace(
            id=999,
            get_chat_member=AsyncMock(return_value=SimpleNamespace(
                status="administrator",
                can_restrict_members=False,
            )),
            ban_chat_member=AsyncMock(),
            send_message=AsyncMock(),
        )

        result = await ban_user(bot, object(), -100123, 107, 999, "test")

        self.assertFalse(result)
        bot.ban_chat_member.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        notice = bot.send_message.await_args.args[1]
        self.assertIn("Admin notice", notice)
        self.assertIn("Ban Users / Restrict Members", notice)
        self.assertIn("No action was applied", notice)

    async def test_mute_is_skipped_and_admins_are_notified_without_restrict_right(self):
        bot = SimpleNamespace(
            id=999,
            get_chat_member=AsyncMock(return_value=SimpleNamespace(
                status="administrator",
                can_restrict_members=False,
            )),
            restrict_chat_member=AsyncMock(),
            send_message=AsyncMock(),
        )

        result = await mute_user(bot, object(), -100123, 107, 999, 3600, "test")

        self.assertFalse(result)
        bot.restrict_chat_member.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        notice = bot.send_message.await_args.args[1]
        self.assertIn("Admin notice", notice)
        self.assertIn("Ban Users / Restrict Members", notice)
        self.assertIn("No action was applied", notice)

    async def test_non_admin_bot_is_not_allowed_to_attempt_ban_or_mute(self):
        bot = SimpleNamespace(
            id=999,
            get_chat_member=AsyncMock(return_value=SimpleNamespace(
                status="member",
                can_restrict_members=False,
            )),
            ban_chat_member=AsyncMock(),
            restrict_chat_member=AsyncMock(),
            send_message=AsyncMock(),
        )

        self.assertFalse(await ban_user(bot, object(), -100123, 107, 999, "test"))
        self.assertFalse(await mute_user(bot, object(), -100123, 107, 999, 3600, "test"))

        bot.ban_chat_member.assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()
        self.assertEqual(bot.send_message.await_count, 2)

    async def test_creator_and_admin_with_restrict_right_are_authorized(self):
        from bot.services.moderation_service import _has_moderation_permission

        for member in (
            SimpleNamespace(status="creator", can_restrict_members=False),
            SimpleNamespace(status="administrator", can_restrict_members=True),
        ):
            with self.subTest(status=member.status):
                bot = SimpleNamespace(
                    id=999,
                    get_chat_member=AsyncMock(return_value=member),
                    send_message=AsyncMock(),
                )
                self.assertTrue(await _has_moderation_permission(bot, -100123, "ban"))
                bot.send_message.assert_not_awaited()

    async def test_permission_lookup_failure_fails_closed_and_notifies_admins(self):
        bot = SimpleNamespace(
            id=999,
            get_chat_member=AsyncMock(side_effect=RuntimeError("Telegram unavailable")),
            ban_chat_member=AsyncMock(),
            send_message=AsyncMock(),
        )

        result = await ban_user(bot, object(), -100123, 107, 999, "test")

        self.assertFalse(result)
        bot.ban_chat_member.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        self.assertIn("Admin notice", bot.send_message.await_args.args[1])


if __name__ == "__main__":
    unittest.main()
