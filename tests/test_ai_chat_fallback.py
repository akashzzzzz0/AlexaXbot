"""Regression tests for provider-only Alexa chat replies and bounded memory."""
import unittest

from bot.handlers import ai_chat


class AlexaChatFallbackRemovalTests(unittest.TestCase):
    def test_chat_uses_a_twenty_message_memory_window(self):
        self.assertEqual(ai_chat._HISTORY_LIMIT, 20)
        self.assertEqual(ai_chat._AI_CONTEXT_LIMIT, 20)

    def test_no_local_canned_reply_helpers_remain(self):
        for name in (
            "_local_chat_fallback",
            "_provider_outage_fallback",
            "_no_answer_clarification",
            "_deterministic_context_reply",
            "_short_social_reply",
            "_bot_banter_reply",
        ):
            self.assertFalse(hasattr(ai_chat, name), name)


if __name__ == "__main__":
    unittest.main()
