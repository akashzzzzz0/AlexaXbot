import unittest

from aiogram.enums import ChatType

from bot.handlers.ai_chat import (
    _local_chat_fallback,
    _provider_outage_fallback,
    _should_use_local_reply_fallback,
)


class AlexaLocalChatFallbackTests(unittest.TestCase):
    def test_common_alexa_calls_get_local_replies(self):
        self.assertTrue(_local_chat_fallback("Hello Alexa baby", []))
        self.assertTrue(_local_chat_fallback("Oyy Alexa baby", []))
        self.assertIn("bolo", _local_chat_fallback("Bool lyy", []).casefold())

    def test_unknown_message_does_not_get_generic_filler(self):
        self.assertEqual(_local_chat_fallback("Abe kya?", []), "")
        self.assertEqual(_local_chat_fallback("bas aise hi", []), "")

    def test_respects_kuch_nahi_without_asking_again(self):
        answer = _local_chat_fallback("Kuch nahi", [("user", "Kya hua?"), ("model", "Kya hua?")])
        self.assertIn("rehne dete hain", answer.casefold())
        self.assertNotIn("kya hua", answer.casefold())

    def test_respects_user_repeating_nothing_happened(self):
        answer = _local_chat_fallback(
            "Kuch nahi hua bola na",
            [("user", "Kuch nahi"), ("model", "Achha, theek hai. Phir rehne dete hain.")],
        )
        self.assertIn("ab nahi poochungi", answer.casefold())

    def test_kya_bataun_does_not_repeat_prompt(self):
        answer = _local_chat_fallback(
            "Kya btaun",
            [("user", "Kuch nahi"), ("model", "Phir kya hua?")],
        )
        self.assertNotIn("bolo na", answer.casefold())
        self.assertNotIn("aage batao", answer.casefold())
        self.assertTrue("topic" in answer.casefold() or "mann" in answer.casefold())

    def test_respects_explicit_request_to_drop_topic(self):
        answer = _local_chat_fallback("Chhoro, mat pooch", [])
        self.assertIn("nahi poochungi", answer.casefold())


class AlexaOutageFallbackRoutingTests(unittest.TestCase):
    def test_private_chat_keeps_local_fallback(self):
        self.assertTrue(_should_use_local_reply_fallback(ChatType.PRIVATE, False))

    def test_direct_group_call_gets_local_fallback(self):
        self.assertTrue(_should_use_local_reply_fallback(ChatType.GROUP, True))
        self.assertTrue(_should_use_local_reply_fallback(ChatType.SUPERGROUP, True))

    def test_unsolicited_group_message_stays_quiet(self):
        self.assertFalse(_should_use_local_reply_fallback(ChatType.GROUP, False))
        self.assertFalse(_should_use_local_reply_fallback(ChatType.SUPERGROUP, False))

    def test_provider_outage_has_short_fallback_for_private_chat(self):
        reply = _provider_outage_fallback(ChatType.PRIVATE, False, "Abe kya?", [])
        self.assertIn("thori der baad", reply.casefold())

    def test_direct_group_call_gets_outage_fallback(self):
        reply = _provider_outage_fallback(ChatType.SUPERGROUP, True, "Alexa help", [])
        self.assertTrue(reply)

    def test_unsolicited_group_message_does_not_get_outage_fallback(self):
        self.assertEqual(
            _provider_outage_fallback(ChatType.SUPERGROUP, False, "Hello", []),
            "",
        )


if __name__ == "__main__":
    unittest.main()
