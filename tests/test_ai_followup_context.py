"""Regression tests for context-aware follow-ups across acknowledgements."""
import unittest

from bot.handlers import ai_chat


class AlexaFollowUpContextTests(unittest.TestCase):
    def test_follow_up_retains_relevant_topic_across_short_acknowledgements(self):
        history = [
            ("user", "Mujhe free hosting chahiye jo Python bot chala sake."),
            ("model", "Do options hain: Provider A aur Provider B."),
            ("user", "Hmm"),
            ("model", "Dono ke free plans ki limits alag hain."),
            ("user", "Achha"),
            ("model", "Agar chaho to compare kar sakti hoon."),
        ]

        self.assertEqual(ai_chat._classify_social_intent("Aur doosra?", history), "follow_up")
        context = ai_chat._conversation_context_instruction("Aur doosra?", history)

        self.assertIn("Recent conversation trace (oldest to newest", context)
        self.assertIn("Mujhe free hosting chahiye", context)
        self.assertIn("Provider A aur Provider B", context)
        self.assertIn("acknowledgements intervened", context)

    def test_new_correction_is_kept_in_chronological_trace(self):
        history = [
            ("user", "Mujhe Android ke liye app chahiye."),
            ("model", "iPhone ke liye?"),
            ("user", "Nahi, Android kaha tha."),
            ("model", "Samajh gayi, Android."),
        ]

        context = ai_chat._conversation_context_instruction("Uska free option?", history)

        self.assertIn("Nahi, Android kaha tha.", context)
        self.assertIn("newer explicit correction always overrides", context)

    def test_indirect_roman_urdu_requests_are_classified_as_questions(self):
        for message in (
            "Mujhe bata sakti ho ke ye kaise chalega?",
            "Isko check kar sakti ho",
            "Ye baat samjha sakti ho?",
            "Mujhe ek option bata do",
        ):
            with self.subTest(message=message):
                self.assertEqual(ai_chat._classify_social_intent(message), "question")

    def test_short_history_does_not_add_redundant_trace(self):
        history = [("user", "Hi"), ("model", "Hello!")]

        context = ai_chat._conversation_context_instruction("Kya haal?", history)

        self.assertNotIn("Recent conversation trace", context)


if __name__ == "__main__":
    unittest.main()
