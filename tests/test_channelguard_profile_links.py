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
    def __init__(self, chats):
        self.chats = chats
        self.calls = 0

    async def get_chat(self, chat_id):
        self.calls += 1
        return self.chats[chat_id]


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
