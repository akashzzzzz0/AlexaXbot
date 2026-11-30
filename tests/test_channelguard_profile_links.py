"""Regression tests for ChannelGuard's exposed profile-link detection."""
import importlib.util
import sys
import types
import unittest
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

    async def test_connected_channel_without_description_link_is_not_a_violation(self):
        bot = FakeBot({
            100: SimpleNamespace(
                bio="",
                personal_chat=SimpleNamespace(id=-100, username="updates_channel"),
            ),
            -100: SimpleNamespace(description="Group updates and announcements."),
        })

        evidence, available = await _channelguard_profile_links(bot, 100)

        self.assertTrue(available)
        self.assertEqual(evidence, [])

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
        self.assertEqual([item[0] for item in evidence], ["connected_channel_description"])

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

    async def test_warning_notice_matches_admin_card_layout_and_actions(self):
        text, markup = _channelguard_notice(-100123, 107, "Test Member", "warned", 1, 77)
        self.assertIn("Warning Issued", text)
        self.assertIn("[107]", text)
        self.assertIn("URL found in bio/profile", text)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, ["❌ Cancel Warning", "✅ Whitelist", "🗑 Close"])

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


if __name__ == "__main__":
    unittest.main()
