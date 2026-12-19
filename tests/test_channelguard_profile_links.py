"""Regression tests for ChannelGuard's exposed profile-link detection."""
import importlib.util
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch
from pathlib import Path
from types import SimpleNamespace

from aiogram.types import ChatFullInfo

# Bypass unrelated eager package initializers; this focused test only needs the
# i18n module itself, not the Redis throttling middleware package.
_middlewares_package = types.ModuleType("bot.middlewares")
_middlewares_package.__path__ = [str(Path(__file__).resolve().parents[1] / "bot" / "middlewares")]
sys.modules.setdefault("bot.middlewares", _middlewares_package)

# Load the handler directly so unrelated eager imports in bot.handlers.__init__
# (for example Pillow-backed rankings) are not test prerequisites.
_welcome_spec = importlib.util.spec_from_file_location(
    "channelguard_welcome_test_module",
    Path(__file__).resolve().parents[1] / "bot" / "handlers" / "welcome.py",
)
_welcome = importlib.util.module_from_spec(_welcome_spec)
_welcome_spec.loader.exec_module(_welcome)
_channelguard_profile_links = _welcome._channelguard_profile_links
_channelguard_notice = _welcome._channelguard_notice


class FakeBot:
    def __init__(self, chats, personal_messages=None, fail_profile=False):
        self.chats = chats
        self.personal_messages = personal_messages or {}
        self.fail_profile = fail_profile
        self.calls = 0
        self.personal_calls = 0

    async def get_chat(self, chat_id):
        self.calls += 1
        if self.fail_profile:
            raise RuntimeError("private profile is not accessible")
        return self.chats[chat_id]

    async def get_user_personal_chat_messages(self, user_id, limit):
        self.personal_calls += 1
        self.asserted_limit = limit
        return self.personal_messages.get(user_id, [])


class LegacyBotWithoutNativeMethod(FakeBot):
    get_user_personal_chat_messages = None

    async def __call__(self, method):
        self.called_method = method
        return self.personal_messages.get(method.user_id, [])


class ChannelGuardProfileTests(unittest.IsolatedAsyncioTestCase):
    def test_aiogram_chat_full_info_supports_connected_personal_channel(self):
        # Without this Bot API field in aiogram's model, getChat silently loses
        # the user's connected channel before ChannelGuard can inspect it.
        self.assertIn("personal_chat", ChatFullInfo.model_fields)

    async def test_connected_personal_channel_is_a_violation_without_description_link(self):
        bot = FakeBot({
            100: SimpleNamespace(
                bio="",
                personal_chat=SimpleNamespace(id=-100, username="updates_channel"),
            ),
            -100: SimpleNamespace(description="Group updates and announcements."),
        })

        evidence, available = await _channelguard_profile_links(bot, 100)

        self.assertTrue(available)
        self.assertIn("connected_personal_chat", [item[0] for item in evidence])

    async def test_bio_link_is_detected(self):
        bot = FakeBot({
            101: SimpleNamespace(
                bio="More info: https://example.com",
                personal_chat=None,
            ),
        })

        evidence, available = await _channelguard_profile_links(bot, 101)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["bio"])

    async def test_connected_channel_description_link_is_detected(self):
        bot = FakeBot({
            102: SimpleNamespace(
                bio="",
                personal_chat=SimpleNamespace(id=-102, username="updates_channel"),
            ),
            -102: SimpleNamespace(description="Visit https://example.com for details."),
        })

        evidence, available = await _channelguard_profile_links(bot, 102)

        self.assertTrue(available)
        self.assertIn("connected_personal_chat", [item[0] for item in evidence])
        self.assertIn("connected_channel_description", [item[0] for item in evidence])

    async def test_obfuscated_bio_urls_are_normalized_and_detected(self):
        for bio in (
            "hxxps://example[.]com/promo",
            "visit example dot com",
            "https://exa mple.com",
        ):
            with self.subTest(bio=bio):
                bot = FakeBot({
                    105: SimpleNamespace(bio=bio, personal_chat=None),
                })
                evidence, available = await _channelguard_profile_links(bot, 105, force_refresh=True)
                self.assertTrue(available)
                self.assertEqual([item[0] for item in evidence], ["bio"])

    async def test_official_alexa_link_is_not_flagged_in_profile(self):
        bot = FakeBot({
            106: SimpleNamespace(
                bio="Official bot: https://t.me/AlexaSuper_Bot",
                personal_chat=None,
            ),
        })
        evidence, available = await _channelguard_profile_links(bot, 106, force_refresh=True)
        self.assertTrue(available)
        self.assertEqual(evidence, [])



    async def test_connected_channel_description_is_found_from_personal_post_chat_id(self):
        post = SimpleNamespace(
            text="A regular update",
            caption=None,
            entities=[],
            caption_entities=[],
            reply_markup=None,
            chat=SimpleNamespace(id=-112),
        )
        bot = FakeBot(
            {
                112: SimpleNamespace(bio="", personal_chat=None),
                -112: SimpleNamespace(description="Visit https://example.com from my channel."),
            },
            personal_messages={112: [post]},
        )

        evidence, available = await _channelguard_profile_links(bot, 112, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["connected_channel_description"])

    async def test_aiogram_compatibility_method_uses_bot_api_personal_messages(self):
        post = SimpleNamespace(
            text="https://example.com",
            caption=None,
            entities=[],
            caption_entities=[],
            reply_markup=None,
        )
        bot = LegacyBotWithoutNativeMethod(
            {113: SimpleNamespace(bio="", personal_chat=None)},
            personal_messages={113: [post]},
        )

        evidence, available = await _channelguard_profile_links(bot, 113, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["connected_channel_message"])
        self.assertEqual(bot.called_method.__api_method__, "getUserPersonalChatMessages")
        self.assertEqual(bot.called_method.user_id, 113)
        self.assertEqual(bot.called_method.limit, 20)


    async def test_connected_channel_post_link_is_detected(self):
        post = SimpleNamespace(
            text="Read more at https://example.com/promo",
            caption=None,
            entities=[],
            caption_entities=[],
            reply_markup=None,
        )
        bot = FakeBot(
            {108: SimpleNamespace(bio=None, personal_chat=None)},
            personal_messages={108: [post]},
        )

        evidence, available = await _channelguard_profile_links(bot, 108, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["connected_channel_message"])
        self.assertEqual(bot.asserted_limit, 20)

    async def test_connected_channel_is_checked_even_if_private_profile_lookup_fails(self):
        post = SimpleNamespace(
            text="",
            caption="Updates: https://example.com",
            entities=[],
            caption_entities=[],
            reply_markup=None,
        )
        bot = FakeBot({}, personal_messages={109: [post]}, fail_profile=True)

        evidence, available = await _channelguard_profile_links(bot, 109, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["connected_channel_message"])

    async def test_hidden_link_in_connected_channel_post_is_detected(self):
        hidden_link = SimpleNamespace(type="text_link", url="https://example.com/hidden")
        post = SimpleNamespace(
            text="Click here",
            caption=None,
            entities=[hidden_link],
            caption_entities=[],
            reply_markup=None,
        )
        bot = FakeBot(
            {110: SimpleNamespace(bio="", personal_chat=None)},
            personal_messages={110: [post]},
        )

        evidence, available = await _channelguard_profile_links(bot, 110, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual([item[0] for item in evidence], ["connected_channel_message"])

    async def test_connected_channel_post_without_links_is_not_flagged(self):
        post = SimpleNamespace(
            text="Normal channel update",
            caption=None,
            entities=[],
            caption_entities=[],
            reply_markup=None,
        )
        bot = FakeBot(
            {111: SimpleNamespace(bio="", personal_chat=None)},
            personal_messages={111: [post]},
        )

        evidence, available = await _channelguard_profile_links(bot, 111, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual(evidence, [])

    async def test_flagged_member_message_is_deleted_and_warned(self):
        bot = FakeBot({})
        bot.sent_messages = []

        async def send_message(chat_id, text, **kwargs):
            bot.sent_messages.append((chat_id, text, kwargs))

        bot.send_message = send_message

        class FakeMessage:
            chat = SimpleNamespace(id=-100123)
            message_id = 55
            deleted = False

            async def delete(self):
                self.deleted = True

        message = FakeMessage()
        user = SimpleNamespace(id=107, full_name="Test Member", first_name="Test")

        with patch.object(
            _welcome, "_channelguard_profile_links",
            new=AsyncMock(return_value=([("bio", "https://example.com")], True)),
        ), patch.object(
            _welcome, "_channelguard_warn_and_mute",
            new=AsyncMock(return_value=("warned", 1, 77)),
        ), patch.object(
            _welcome, "_channelguard_notice",
            return_value=("Warning issued", None),
        ):
            flagged = await _welcome._channelguard_enforce_message(
                bot, object(), message, -100123, user, "Test Member"
            )

        self.assertTrue(flagged)
        self.assertTrue(message.deleted)
        self.assertEqual(len(bot.sent_messages), 1)
        self.assertEqual(bot.sent_messages[0][0], -100123)

    async def test_join_scan_evidence_still_deletes_first_message_if_profile_lookup_temporarily_fails(self):
        bot = FakeBot({})
        bot.sent_messages = []
        bot.send_message = AsyncMock()

        class FakeMessage:
            chat = SimpleNamespace(id=-100117)
            message_id = 58
            deleted = False

            async def delete(self):
                self.deleted = True

        message = FakeMessage()
        user = SimpleNamespace(id=117, full_name="First Message Member", first_name="First")
        _welcome._channelguard_mark_join_flag(
            bot, -100117, 117, [("bio", "https://example.com")]
        )

        with patch.object(
            _welcome, "_channelguard_profile_links",
            new=AsyncMock(return_value=([], False)),
        ), patch.object(
            _welcome, "_channelguard_warn_and_mute",
            new=AsyncMock(return_value=("warned", 1, 79)),
        ), patch.object(
            _welcome, "_channelguard_notice",
            return_value=("Warning issued", None),
        ):
            flagged = await _welcome._channelguard_enforce_message(
                bot, object(), message, -100117, user, "First Message Member"
            )

        self.assertTrue(flagged)
        self.assertTrue(message.deleted)

    async def test_first_two_warnings_use_the_selected_mute_duration(self):
        for configured, expected in ((3600, 3600), (86400, 86400), (-1, None), (0, 86400)):
            with self.subTest(configured=configured):
                member = SimpleNamespace(is_whitelisted=False, warn_count=0)
                config = SimpleNamespace(action="warn_ban", mute_duration=configured)
                session = SimpleNamespace(
                    get=AsyncMock(return_value=SimpleNamespace()),
                    scalar=AsyncMock(side_effect=[member, config]),
                    add=lambda _item: None,
                    flush=AsyncMock(),
                    commit=AsyncMock(),
                )
                bot = SimpleNamespace(id=999, _redis_client=None)
                user = SimpleNamespace(id=118, first_name="Test", last_name=None, username=None)
                mute = AsyncMock(return_value=True)

                with patch(
                    "bot.services.channelguard.next_channelguard_warning_count",
                    new=AsyncMock(return_value=1),
                ), patch.object(_welcome, "mute_user", new=mute), patch.object(
                    _welcome, "log_action", new=AsyncMock()
                ):
                    state, count, _warning_id = await _welcome._channelguard_warn_and_mute(
                        bot, session, -100118, user, "Test"
                    )

                self.assertEqual((state, count), ("warned", 1))
                self.assertEqual(mute.await_args.args[5], expected)

    async def test_join_scan_only_prefetches_and_defers_warning_until_first_message(self):
        bot = FakeBot({
            116: SimpleNamespace(bio="https://example.com", personal_chat=None),
        })
        user = SimpleNamespace(id=116)

        with patch.object(
            _welcome, "_channelguard_warn_and_mute", new=AsyncMock()
        ) as warning:
            flagged = await _welcome._channelguard_scan_join_profile(bot, -100116, user)

        self.assertTrue(flagged)
        self.assertEqual(bot.calls, 1)
        self.assertTrue(_welcome._channelguard_is_join_flagged(bot, -100116, 116))
        warning.assert_not_awaited()

    async def test_first_two_warning_notices_use_20_second_cleanup(self):
        bot = FakeBot({})
        bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=991))

        with patch.object(
            _welcome, "_delete_after_20_seconds", new=AsyncMock()
        ) as cleanup, patch.object(_welcome.asyncio, "create_task") as create_task:
            await _welcome._channelguard_send_notice(
                bot, -100991, "Warning", None, warning_count=2
            )

        cleanup.assert_called_once_with(bot, -100991, 991)
        create_task.assert_called_once()
        create_task.call_args.args[0].close()

    async def test_third_strike_final_action_notice_is_not_auto_deleted(self):
        bot = FakeBot({})
        bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=992))

        with patch.object(
            _welcome, "_delete_after_20_seconds", new=AsyncMock()
        ) as cleanup, patch.object(_welcome.asyncio, "create_task") as create_task:
            await _welcome._channelguard_send_notice(
                bot, -100992, "Permanent mute", None, warning_count=3
            )

        cleanup.assert_not_awaited()
        create_task.assert_not_called()

    async def test_temporary_notice_cleanup_waits_exactly_20_seconds(self):
        bot = SimpleNamespace(delete_message=AsyncMock())
        with patch.object(_welcome.asyncio, "sleep", new=AsyncMock()) as sleep:
            await _welcome._delete_after_20_seconds(bot, -100992, 992)

        sleep.assert_awaited_once_with(20)
        bot.delete_message.assert_awaited_once_with(chat_id=-100992, message_id=992)

    async def test_flagged_message_is_deleted_even_when_warning_is_rate_limited(self):
        bot = FakeBot({})
        bot.sent_messages = []

        async def send_message(chat_id, text, **kwargs):
            bot.sent_messages.append((chat_id, text, kwargs))

        bot.send_message = send_message

        class FakeMessage:
            chat = SimpleNamespace(id=-100124)
            message_id = 56
            deleted = False

            async def delete(self):
                self.deleted = True

        message = FakeMessage()
        user = SimpleNamespace(id=108, full_name="Repeat Member", first_name="Repeat")

        with patch.object(
            _welcome, "_channelguard_profile_links",
            new=AsyncMock(return_value=([("connected_channel_message", "https://example.com")], True)),
        ), patch.object(
            _welcome, "_channelguard_warn_and_mute",
            new=AsyncMock(return_value=("duplicate", 1, None)),
        ), patch.object(
            _welcome, "_channelguard_notice",
            return_value=(None, None),
        ):
            flagged = await _welcome._channelguard_enforce_message(
                bot, object(), message, -100124, user, "Repeat Member"
            )

        self.assertTrue(flagged)
        self.assertTrue(message.deleted)
        self.assertEqual(bot.sent_messages, [])

    async def test_flagged_message_warning_still_records_when_delete_fails(self):
        bot = FakeBot({})
        bot.sent_messages = []

        async def send_message(chat_id, text, **kwargs):
            bot.sent_messages.append((chat_id, text, kwargs))

        bot.send_message = send_message

        class FakeMessage:
            chat = SimpleNamespace(id=-100125)
            message_id = 57

            async def delete(self):
                raise RuntimeError("missing delete permission")

        user = SimpleNamespace(id=109, full_name="Member", first_name="Member")
        warning = AsyncMock(return_value=("warned", 1, 78))

        with patch.object(
            _welcome, "_channelguard_profile_links",
            new=AsyncMock(return_value=([("bio", "https://example.com")], True)),
        ), patch.object(
            _welcome, "_channelguard_warn_and_mute", new=warning,
        ), patch.object(
            _welcome, "_channelguard_notice", return_value=("Warning issued", None),
        ):
            flagged = await _welcome._channelguard_enforce_message(
                bot, object(), FakeMessage(), -100125, user, "Member"
            )

        self.assertTrue(flagged)
        warning.assert_awaited_once()
        self.assertEqual(len(bot.sent_messages), 1)

    async def test_warning_notice_is_a_one_line_verify_prompt(self):
        text, markup = _channelguard_notice(-100123, 107, "Test Member", "warned", 1, 77)
        self.assertIn("🚫", text)
        self.assertIn("(1/3)", text)
        self.assertIn("Bio links and connected channels are not allowed.", text)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, ["🔄 Verify", "❌ Close"])

    async def test_second_warning_displays_two_of_three(self):
        text, markup = _channelguard_notice(-100123, 107, "Test Member", "warned", 2, 78)
        self.assertIn("(2/3)", text)
        self.assertEqual(
            [button.text for row in markup.inline_keyboard for button in row],
            ["🔄 Verify", "❌ Close"],
        )

    async def test_third_warning_has_verify_and_admin_controls(self):
        text, markup = _channelguard_notice(-100123, 107, "Test Member", "banned", 3, 79)
        self.assertIn("(3/3)", text)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, ["🔄 Verify", "✅ Approve & Reset", "❌ Close"])

    async def test_nfkc_fancy_and_spaced_telegram_links_are_detected(self):
        for user_id, bio in (
            (114, "Updates: 𝘁 . 𝗺𝗲 / samplechannel"),
            (115, "More: h t t p s : / / example . com"),
        ):
            with self.subTest(bio=bio):
                bot = FakeBot({user_id: SimpleNamespace(bio=bio, personal_chat=None)})
                evidence, available = await _channelguard_profile_links(bot, user_id, force_refresh=True)
                self.assertTrue(available)
                self.assertEqual([item[0] for item in evidence], ["bio"])

    async def test_warning_and_final_action_keyboards_have_the_requested_controls(self):
        warning = _welcome._bio_warning_card_keyboard(-100123, 107)
        final = _welcome._bio_final_action_keyboard(-100123, 107)
        warning_labels = [button.text for row in warning.inline_keyboard for button in row]
        final_labels = [button.text for row in final.inline_keyboard for button in row]
        self.assertEqual(warning_labels, ["🔄 Verify", "❌ Close"])
        self.assertEqual(final_labels, ["🔄 Verify", "✅ Approve & Reset", "❌ Close"])

    def test_bio_analyser_menu_exposes_toggle_final_action_and_warning_mute_duration(self):
        from bot.keyboards.moderation import bio_link_protection_kb
        markup = bio_link_protection_kb(True, "warn_ban", 86400)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, [
            "🔄 Analyser: ON",
            "⚡ After 3 Warnings: Ban",
            "⏱️ Warning Mute: 1 Day",
            "🔙 Back",
        ])
        self.assertEqual(callbacks, [
            "mod:bio_toggle",
            "mod:bio_action_toggle",
            "mod:bio_mute_duration",
            "mod:menu",
        ])

    def test_warning_mute_duration_menu_offers_hour_day_and_permanent(self):
        from bot.keyboards.moderation import bio_link_mute_duration_kb
        markup = bio_link_mute_duration_kb(86400)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, ["1 Hour", "✅ 1 Day", "Permanent Mute", "◀️ Back"])
        self.assertEqual(callbacks, [
            "mod:bio_mute_duration_set:3600",
            "mod:bio_mute_duration_set:86400",
            "mod:bio_mute_duration_set:-1",
            "mod:bio_link_protection",
        ])

    def test_join_flag_allows_first_message_enforcement_if_role_lookup_fails(self):
        self.assertTrue(_welcome._channelguard_should_enforce_message(
            sender_role_verified=False, sender_is_admin=False, join_flagged=True
        ))
        self.assertFalse(_welcome._channelguard_should_enforce_message(
            sender_role_verified=True, sender_is_admin=True, join_flagged=True
        ))
        self.assertTrue(_welcome._channelguard_should_enforce_message(
            sender_role_verified=True, sender_is_admin=False, join_flagged=False
        ))

    def test_warning_mute_duration_defaults_to_one_day_and_supports_permanent(self):
        self.assertEqual(_welcome._channelguard_configured_mute_seconds(None), 86400)
        self.assertEqual(_welcome._channelguard_configured_mute_seconds(SimpleNamespace(mute_duration=3600)), 3600)
        self.assertEqual(_welcome._channelguard_configured_mute_seconds(SimpleNamespace(mute_duration=86400)), 86400)
        self.assertIsNone(_welcome._channelguard_configured_mute_seconds(SimpleNamespace(mute_duration=-1)))
        # Zero was written by the previous final-action toggle, not by a duration selector.
        self.assertEqual(_welcome._channelguard_configured_mute_seconds(SimpleNamespace(mute_duration=0)), 86400)

    async def test_successful_profile_reads_are_cached_for_repeated_messages(self):
        bot = FakeBot({
            103: SimpleNamespace(bio="https://example.com", personal_chat=None),
        })

        first = await _channelguard_profile_links(bot, 103)
        second = await _channelguard_profile_links(bot, 103)

        self.assertEqual(first, second)
        self.assertEqual(bot.calls, 1)

    async def test_force_refresh_bypasses_profile_cache_after_bio_cleanup(self):
        profile = SimpleNamespace(bio="https://example.com", personal_chat=None)
        bot = FakeBot({104: profile})
        first, available = await _channelguard_profile_links(bot, 104)
        self.assertTrue(available)
        self.assertTrue(first)

        profile.bio = ""
        refreshed, available = await _channelguard_profile_links(bot, 104, force_refresh=True)

        self.assertTrue(available)
        self.assertEqual(refreshed, [])
        self.assertEqual(bot.calls, 2)


class ChannelGuardModerationControlTests(unittest.TestCase):
    def test_failed_final_action_never_claims_success(self):
        for state in ("mute_failed", "ban_failed"):
            with self.subTest(state=state):
                notice, markup = _welcome._channelguard_notice(
                    -100123, 107, "Test Member", state, 3, 77
                )
                self.assertIn("could not be applied", notice)
                self.assertIn("administrator permissions", notice)
                labels = [button.text for row in markup.inline_keyboard for button in row]
                self.assertEqual(labels, ["🔄 Verify", "✅ Approve & Reset", "❌ Close"])


    def test_admin_action_keyboard_exposes_unwhitelist_toggle(self):
        normal = _welcome._bio_admin_action_keyboard(-100123, 107)
        normal_labels = [button.text for row in normal.inline_keyboard for button in row]
        self.assertIn("✅ Whitelist", normal_labels)
        self.assertNotIn("↩️ Unwhitelist", normal_labels)

        approved = _welcome._bio_admin_action_keyboard(
            -100123, 107, include_whitelist=False, include_unwhitelist=True
        )
        approved_labels = [button.text for row in approved.inline_keyboard for button in row]
        self.assertIn("↩️ Unwhitelist", approved_labels)
        self.assertIn("🔓 Unmute", approved_labels)

    def test_bio_ban_action_has_a_clear_enforcement_notice(self):
        notice, markup = _welcome._channelguard_notice(
            -100123, 107, "Test Member", "banned", 3, 77
        )
        self.assertIn("Banned for having a prohibited bio link or connected channel.", notice)
        self.assertIn("Approve & Reset", " ".join(
            button.text for row in markup.inline_keyboard for button in row
        ))


if __name__ == "__main__":
    unittest.main()


class _FakeRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = str(value)
        return True

    async def incr(self, key):
        self.values[key] = str(int(self.values.get(key, "0")) + 1)
        return int(self.values[key])

    async def delete(self, key):
        self.values.pop(key, None)


class _FakeWarningSession:
    async def scalar(self, _query):
        return 2


class ChannelGuardRedisCounterTests(unittest.IsolatedAsyncioTestCase):
    async def test_redis_counter_seeds_from_existing_sql_warning_history(self):
        from bot.services.channelguard import (
            channelguard_warning_key,
            next_channelguard_warning_count,
        )

        redis = _FakeRedis()
        session = _FakeWarningSession()
        self.assertEqual(
            await next_channelguard_warning_count(redis, session, -100123, 107),
            3,
        )
        self.assertEqual(
            await next_channelguard_warning_count(redis, session, -100123, 107),
            4,
        )
        self.assertEqual(redis.values[channelguard_warning_key(-100123, 107)], "4")

    async def test_warning_key_uses_chat_and_user_ids(self):
        from bot.services.channelguard import channelguard_warning_key
        self.assertEqual(channelguard_warning_key(-100123, 107), "bio_warns:-100123:107")
