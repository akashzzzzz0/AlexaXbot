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
        violations = ["link", "locked_link", "locked_photo", "locked_video", "locked_text", "locked_game"]
        result = MODULE.filter_approved_violations(
            violations, {"chat_links": True, "media": True}
        )
        self.assertEqual(result, ["locked_text", "locked_game"])

    def test_disabled_toggles_do_not_bypass_any_violation(self):
        violations = ["link", "locked_photo"]
        result = MODULE.filter_approved_violations(
            violations, {"chat_links": False, "media": False}
        )
        self.assertEqual(result, violations)

    def test_keyboard_has_exact_four_toggles_in_two_rows(self):
        row = MODULE.ApprovedPermissions(group_id=-100, user_id=123, approved=True)
        keyboard = MODULE._approval_keyboard(row)
        self.assertEqual([len(line) for line in keyboard.inline_keyboard], [2, 2])
        self.assertEqual(
            [button.text for line in keyboard.inline_keyboard for button in line],
            [
                "🔗 Bio Link: ❌", "📢 Channel: ❌",
                "🌐 Chat Links: ❌", "🖼️ Media: ❌",
            ],
        )

    def test_redis_cache_returns_only_enabled_approved_permissions(self):
        class FakeRedis:
            async def get(self, key):
                self.key = key
                return json.dumps({
                    "approved": True, "bio_link": True, "channel": False,
                    "chat_links": True, "media": False,
                })

        async def run():
            return await MODULE.get_approved_permissions(-100123, 456, redis_client=FakeRedis())

        result = __import__("asyncio").run(run())
        self.assertEqual(result, {
            "bio_link": True, "channel": False, "chat_links": True, "media": False,
        })

    def test_unapproved_cache_entry_returns_all_disabled(self):
        class FakeRedis:
            async def get(self, key):
                return json.dumps({
                    "approved": False, "bio_link": True, "channel": True,
                    "chat_links": True, "media": True,
                })

        async def run():
            return await MODULE.get_approved_permissions(-100123, 456, redis_client=FakeRedis())

        result = __import__("asyncio").run(run())
        self.assertEqual(result, {
            "bio_link": False, "channel": False, "chat_links": False, "media": False,
        })

# These tests intentionally live in a new file; existing test files remain untouched.
