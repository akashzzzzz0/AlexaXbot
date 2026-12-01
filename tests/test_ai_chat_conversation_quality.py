import unittest

from bot.handlers.ai_chat import (
    _choose_context_reply,
    _deterministic_context_reply,
    _reply_repeats_recent_answer,
)


class AlexaConversationQualityTests(unittest.TestCase):
    def test_what_are_you_doing_gets_a_direct_chat_aware_answer(self):
        history = [
            ("user", "Alexa kese ha"),
            ("model", "Main theek hoon. Tum sunao, kaise ho?"),
            ("user", "Are badia hu Kya kar rhi ho"),
            ("model", "Main theek hoon. Tum sunao, kaise ho?"),
        ]
        answer = _deterministic_context_reply("Kya kar rhi ho Tum", history)
        self.assertIn("tumse baat kar rahi hoon", answer.casefold())
        self.assertNotIn("sun rahi hoon", answer.casefold())

    def test_what_did_you_see_resolves_the_previous_message(self):
        history = [
            ("user", "Kya kar rhi ho Tum"),
            ("model", "Bas tumhari baat sun rahi thi aur tumhara message dekh rahi thi"),
        ]
        answer = _deterministic_context_reply("Acha Kya dekha message me", history)
        self.assertIn("tumhara", answer.casefold())
        self.assertIn("sawaal", answer.casefold())

    def test_repeated_follow_up_uses_a_different_contextual_line(self):
        history = [
            ("user", "Kya kar rhi ho Tum"),
            ("model", "Bas tumhari baat sun rahi thi aur tumhara message dekh rahi thi"),
            ("user", "Acha Kya dekha message me"),
            ("model", "Tumne poocha tha main kya kar rahi hoon—wahi tumhara sawaal dekha tha. 😄"),
        ]
        answer = _deterministic_context_reply("Dekha Kya message me", history)
        self.assertNotEqual(answer, history[-1][1])

    def test_frustration_about_repetition_gets_a_specific_repair(self):
        answer = _deterministic_context_reply(
            "Are bakchodi na kar",
            [("user", "Kya kar rahi ho?"), ("model", "Main sun rahi hoon.")],
        )
        self.assertIn("meri galti", answer.casefold())
        self.assertIn("repeat nahi", answer.casefold())

    def test_duplicate_reply_detection_ignores_short_acknowledgements(self):
        history = [("model", "Bas yahin chat mein hoon, tumse baat kar rahi hoon.")]
        self.assertTrue(_reply_repeats_recent_answer(
            "Bas yahin chat mein hoon, tumse baat kar rahi hoon.", history
        ))
        self.assertFalse(_reply_repeats_recent_answer("Haan, bilkul.", history))

    def test_context_reply_selector_avoids_recent_exact_reply(self):
        history = [("model", "Pehla jawab yahan hai.")]
        answer = _choose_context_reply(
            ("Pehla jawab yahan hai.", "Doosra, naya jawab yahan hai."),
            history,
        )
        self.assertEqual(answer, "Doosra, naya jawab yahan hai.")


if __name__ == "__main__":
    unittest.main()
