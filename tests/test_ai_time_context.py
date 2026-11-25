import re
import unittest

from bot.handlers import ai_chat


class AlexaDeterministicContextTests(unittest.TestCase):
    def test_exact_time_question_uses_requested_country_timezone(self):
        for prompt, expected in (
            ("England me kya time hua hoga abhi?", "England mein abhi "),
            ("India me kya time hai?", "India mein abhi "),
            ("Pakistan ka waqt kya hai?", "Pakistan mein abhi "),
        ):
            with self.subTest(prompt=prompt):
                answer = ai_chat._deterministic_context_reply(prompt, [])
                self.assertTrue(answer.startswith(expected))
                self.assertRegex(answer, r"\b\d{1,2}:\d{2} (?:AM|PM) hai\.$")

    def test_generic_time_followup_inherits_latest_user_country(self):
        history = [
            ("user", "England me kya time hai?"),
            ("model", "England mein abhi 4:30 PM hai."),
            ("user", "India me kya time hai?"),
            ("model", "India mein abhi 9:00 PM hai."),
        ]
        answer = ai_chat._deterministic_context_reply("Time btao", history)
        self.assertTrue(answer.startswith("India mein abhi "))
        self.assertRegex(answer, r"\b\d{1,2}:\d{2} (?:AM|PM) hai\.$")

    def test_acknowledgement_after_time_answer_does_not_change_topic(self):
        history = [
            ("user", "India me kya time hai?"),
            ("model", "India mein abhi 9:00 PM hai."),
        ]
        self.assertEqual(
            ai_chat._deterministic_context_reply("Acha", history),
            "Haan, bilkul.",
        )

    def test_acknowledgement_without_time_context_is_left_to_normal_chat(self):
        history = [
            ("user", "Aaj college kaisa tha?"),
            ("model", "Aaj ka din kaafi busy tha."),
        ]
        self.assertIsNone(ai_chat._deterministic_context_reply("Acha", history))


if __name__ == "__main__":
    unittest.main()
