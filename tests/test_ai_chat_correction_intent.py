"""Regression tests for recognizing explicit corrections in casual chat."""
import unittest

from bot.handlers import ai_chat


class AlexaCorrectionIntentTests(unittest.TestCase):
    def test_common_roman_urdu_and_english_corrections_are_detected(self):
        for message in (
            "Nahi, Android kaha tha.",
            "Maine iPhone nahi, Android kaha tha.",
            "Mera matlab tha ke free option chahiye.",
            "I said Android, not iPhone.",
            "I meant the second option.",
        ):
            with self.subTest(message=message):
                self.assertEqual(ai_chat._classify_social_intent(message), "correction")

    def test_correction_context_prioritizes_the_newest_detail(self):
        history = [
            ("user", "Mujhe iPhone ke liye app chahiye."),
            ("model", "Theek hai, iPhone."),
        ]
        context = ai_chat._conversation_context_instruction(
            "Nahi, Android kaha tha.", history
        )
        self.assertIn("Prefer the newest corrected detail", context)


if __name__ == "__main__":
    unittest.main()
