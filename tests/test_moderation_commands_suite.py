"""Unit tests for the isolated moderation command helpers."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest

MODULE_PATH = Path(__file__).resolve().parents[1] / "bot" / "handlers" / "moderation_commands.py"
MODULE = sys.modules.get("bot.handlers.moderation_commands")
if MODULE is None:
    SPEC = importlib.util.spec_from_file_location("bot.handlers.moderation_commands", MODULE_PATH)
    MODULE = importlib.util.module_from_spec(SPEC)
    sys.modules[SPEC.name] = MODULE
    SPEC.loader.exec_module(MODULE)


class ModerationDurationTests(unittest.TestCase):
    def test_supported_duration_units_and_compound_values(self):
        expected = {
            "30s": 30, "10m": 600, "2h": 7200, "7d": 604800,
            "1w": 604800, "1h30m": 5400, "1w 2d": 777600,
        }
        for value, seconds in expected.items():
            with self.subTest(value=value):
                self.assertEqual(MODULE.parse_duration(value), seconds)

    def test_invalid_or_out_of_range_durations_are_rejected(self):
        for value in ("", "0s", "2x", "1hgarbage", "367d", "-2h"):
            with self.subTest(value=value):
                self.assertIsNone(MODULE.parse_duration(value))

    def test_duration_format_is_readable(self):
        self.assertEqual(MODULE.format_duration(612061), "1 week 2 hours 1 minute 1 second")


class ModerationArgumentTests(unittest.TestCase):
    def test_silent_flag_is_removed_without_losing_other_arguments(self):
        class FakeMessage:
            text = "/mute -s 1h repeated spam"
        args, silent = MODULE._parse_command_args(FakeMessage())
        self.assertEqual(args, ["1h", "repeated", "spam"])
        self.assertTrue(silent)

    def test_non_silent_arguments_are_preserved(self):
        class FakeMessage:
            text = "/ban @member repeated spam"
        args, silent = MODULE._parse_command_args(FakeMessage())
        self.assertEqual(args, ["@member", "repeated", "spam"])
        self.assertFalse(silent)


class ApprovedPermissionTests(unittest.TestCase):
    def test_link_and_media_bypasses_only_remove_their_own_violations(self):
        violations = ["duplicate_spam", "flood", "locked_photo", "locked_video", "locked_text", "locked_game"]
        result = MODULE.filter_approved_violations(
            violations, {"spam": True, "flood": True, "media": True}
        )
        self.assertEqual(result, ["locked_text", "locked_game"])

    def test_disabled_toggles_do_not_bypass_any_violation(self):
        violations = ["duplicate_spam", "flood", "locked_photo"]
        result = MODULE.filter_approved_violations(
            violations, {"spam": False, "flood": False, "media": False}
        )
        self.assertEqual(result, violations)

    def test_each_approval_toggle_only_bypasses_its_own_violation(self):
        violations = ["duplicate_spam", "flood", "locked_photo", "link"]
        self.assertEqual(
            MODULE.filter_approved_violations(violations, {"spam": True}),
            ["flood", "locked_photo", "link"],
        )
        self.assertEqual(
            MODULE.filter_approved_violations(violations, {"flood": True}),
            ["duplicate_spam", "locked_photo", "link"],
        )
        self.assertEqual(
            MODULE.filter_approved_violations(violations, {"media": True}),
            ["duplicate_spam", "flood", "link"],
        )
        # Bio + Channel is enforced in ChannelGuard's profile scan, not a
        # blanket exemption from ordinary message links.
        self.assertEqual(
            MODULE.filter_approved_violations(violations, {"bio_channel": True}),
            violations,
        )

    def test_keyboard_has_exact_four_toggles_in_two_rows(self):
        row = MODULE.ApprovedPermissions(group_id=-100, user_id=123, approved=True)
        keyboard = MODULE._approval_keyboard(row)
        self.assertEqual([len(line) for line in keyboard.inline_keyboard], [2, 2])
        self.assertEqual(
            [button.text for line in keyboard.inline_keyboard for button in line],
            [
                "🚫 Spam: ❌", "🔗 Bio + Channel: ❌",
                "🖼️ Media: ❌", "🌊 Flood: ❌",
            ],
        )

    def test_redis_cache_returns_only_enabled_approved_permissions(self):
        class FakeRedis:
            async def get(self, key):
                self.key = key
                return json.dumps({
                    "approved": True, "spam": True, "bio_channel": False,
                    "media": False, "flood": True,
                })

        async def run():
            return await MODULE.get_approved_permissions(-100123, 456, redis_client=FakeRedis())

        result = __import__("asyncio").run(run())
        self.assertEqual(result, {
            "spam": True, "bio_channel": False, "media": False, "flood": True,
        })

    def test_unapproved_cache_entry_returns_all_disabled(self):
        class FakeRedis:
            async def get(self, key):
                return json.dumps({
                    "approved": False, "spam": True, "bio_channel": True,
                    "media": True, "flood": True,
                })

        async def run():
            return await MODULE.get_approved_permissions(-100123, 456, redis_client=FakeRedis())

        result = __import__("asyncio").run(run())
        self.assertEqual(result, {
            "spam": False, "bio_channel": False, "media": False, "flood": False,
        })

# These tests intentionally live in a new file; existing test files remain untouched.


from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


class _AsyncContext:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    def __init__(self, row=None):
        self.scalar = AsyncMock(return_value=row)
        self.add = Mock()
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()
        self.delete = AsyncMock()
        self.begin_nested = Mock(return_value=_AsyncContext())


class _FakeRedis:
    def __init__(self):
        self.values = {}
        self.set = AsyncMock(side_effect=self._set)
        self.get = AsyncMock(side_effect=self._get)
        self.delete = AsyncMock(side_effect=self._delete)

    async def _set(self, key, value):
        self.values[key] = value

    async def _get(self, key):
        return self.values.get(key)

    async def _delete(self, key):
        self.values.pop(key, None)


def _fake_message(text="/ban", chat_id=-100123):
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=chat_id, type="supergroup"),
        from_user=SimpleNamespace(id=77),
        reply=AsyncMock(),
        answer=AsyncMock(),
        delete=AsyncMock(),
        entities=[],
        reply_to_message=None,
    )


class ModerationCommandHandlerTests(unittest.IsolatedAsyncioTestCase):

    async def test_ban_creates_group_member_row_when_missing(self):
        from bot.services import moderation_service

        member = SimpleNamespace(is_banned=False, ban_reason=None)
        session = _FakeSession()
        bot = SimpleNamespace(
            id=999,
            get_chat_member=AsyncMock(return_value=SimpleNamespace(
                status="administrator", can_restrict_members=True
            )),
            ban_chat_member=AsyncMock(),
            send_message=AsyncMock(),
        )
        with patch.object(
            moderation_service, "_get_or_create_group_member", AsyncMock(return_value=member)
        ) as ensure_member:
            result = await moderation_service.ban_user(
                bot, session, -100123, 456, 77, "repeat spam"
            )

        self.assertTrue(result)
        ensure_member.assert_awaited_once_with(session, -100123, 456)
        self.assertTrue(member.is_banned)
        self.assertEqual(member.ban_reason, "repeat spam")

    async def test_ban_command_posts_reason_card_and_removes_trigger(self):
        target = SimpleNamespace(id=456, first_name="Target", last_name=None, username=None)
        message = _fake_message("/ban @target repeated spam")
        session = _FakeSession()
        bot = SimpleNamespace()
        with (
            patch.object(MODULE, "_prepare_command", AsyncMock(return_value=(target, ["repeated", "spam"], False, None))),
            patch.object(MODULE, "_delete_command", AsyncMock()) as delete_command,
            patch.object(MODULE, "ban_user", AsyncMock(return_value=True)) as ban,
        ):
            await MODULE.command_ban(message, bot, session)
        ban.assert_awaited_once_with(bot, session, -100123, 456, 77, "repeated spam")
        delete_command.assert_awaited_once_with(message)
        card = message.answer.await_args.args[0]
        self.assertIn("has been banned from the group.", card)
        self.assertIn("(Reason: repeated spam)", card)
        self.assertEqual(message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text, "🔓 Unban")

    async def test_silent_ban_posts_no_confirmation_card(self):
        target = SimpleNamespace(id=456, first_name="Target", last_name=None, username=None)
        message = _fake_message("/ban -s")
        session = _FakeSession()
        with (
            patch.object(MODULE, "_prepare_command", AsyncMock(return_value=(target, [], True, None))),
            patch.object(MODULE, "_delete_command", AsyncMock()),
            patch.object(MODULE, "ban_user", AsyncMock(return_value=True)),
        ):
            await MODULE.command_ban(message, SimpleNamespace(), session)
        message.answer.assert_not_awaited()

    async def test_mute_command_parses_duration_and_reason(self):
        target = SimpleNamespace(id=456, first_name="Target", last_name=None, username=None)
        message = _fake_message("/mute @target 2h repeated spam")
        session = _FakeSession()
        bot = SimpleNamespace()
        with (
            patch.object(MODULE, "_prepare_command", AsyncMock(return_value=(target, ["2h", "repeated", "spam"], False, None))),
            patch.object(MODULE, "_delete_command", AsyncMock()),
            patch.object(MODULE, "mute_user", AsyncMock(return_value=True)) as mute,
        ):
            await MODULE.command_mute(message, bot, session)
        mute.assert_awaited_once_with(bot, session, -100123, 456, 77, 7200, "repeated spam")
        self.assertIn("has been muted for 2 hours.", message.answer.await_args.args[0])
        self.assertEqual(message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].text, "🔊 Unmute")

    async def test_approve_creates_four_disabled_permissions_and_unmutes_restricted_member(self):
        target = SimpleNamespace(id=456, first_name="Target", last_name=None, username=None)
        message = _fake_message("/approve @target")
        session = _FakeSession()
        redis = _FakeRedis()
        bot = SimpleNamespace(_redis_client=redis)
        with (
            patch.object(MODULE, "_prepare_command", AsyncMock(return_value=(
                target, [], False, SimpleNamespace(status="restricted")
            ))),
            patch.object(MODULE, "_delete_command", AsyncMock()),
            patch.object(MODULE, "unmute_user", AsyncMock(return_value=True)) as unmute,
        ):
            await MODULE.command_approve(message, bot, session)
        row = session.add.call_args.args[0]
        self.assertTrue(row.approved)
        self.assertEqual(MODULE._permission_values(row), {
            "spam": False, "bio_channel": False, "media": False, "flood": False,
        })
        unmute.assert_awaited_once_with(bot, session, -100123, 456, 77)
        payload = json.loads(redis.values["approved_perms:-100123:456"])
        self.assertTrue(payload["approved"])
        self.assertFalse(any(payload[field] for field in MODULE.PERMISSION_FIELDS))
        self.assertEqual([len(line) for line in message.answer.await_args.kwargs["reply_markup"].inline_keyboard], [2, 2])

    async def test_admin_toggle_updates_database_and_redis(self):
        row = MODULE.ApprovedPermissions(group_id=-100123, user_id=456, approved=True)
        callback = SimpleNamespace(
            data="approved_perm:456:spam",
            from_user=SimpleNamespace(id=77),
            message=SimpleNamespace(
                chat=SimpleNamespace(id=-100123, type="supergroup"),
                edit_text=AsyncMock(),
            ),
            bot=SimpleNamespace(
                _redis_client=_FakeRedis(),
                get_chat=AsyncMock(return_value=SimpleNamespace(id=456, first_name="Target", last_name=None)),
            ),
            answer=AsyncMock(),
        )
        session = _FakeSession(row)
        with patch.object(MODULE, "_callback_admin_check", AsyncMock(return_value=True)):
            await MODULE.toggle_approved_permission(callback, session)
        self.assertTrue(row.spam)
        payload = json.loads(callback.bot._redis_client.values["approved_perms:-100123:456"])
        self.assertTrue(payload["spam"])
        callback.message.edit_text.assert_awaited_once()
