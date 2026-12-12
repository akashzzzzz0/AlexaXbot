"""Regression coverage for natural Alexa small-talk responses."""
import asyncio
import unittest
from collections import deque
from unittest.mock import AsyncMock, patch

from bot.handlers import ai_chat


class AlexaNaturalSmallTalkTests(unittest.TestCase):
    def test_how_are_you_prompt_avoids_meta_character_introductions(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Main theek hoon, tum sunao?",
            ) as completion:
                answer = await ai_chat._ask_ai(
                    "Kese ho Alexa?",
                    deque(),
                    conversation_id="test:natural-small-talk",
                )
            self.assertEqual(answer, "Main theek hoon, tum sunao?")
            system = completion.await_args.kwargs["system"]
            self.assertIn("For casual social questions", system)
            self.assertIn("Do not describe yourself as a cheerful character", system)
            self.assertIn("Do not invent a real-world activity", system)
            self.assertIn("answer truthfully", system)

        asyncio.run(scenario())

    def test_roman_urdu_how_are_you_is_treated_as_a_question(self):
        for message in ("Kese ho?", "Kaisi ho Alexa?", "Kya haal hai?"):
            with self.subTest(message=message):
                self.assertEqual(ai_chat._classify_social_intent(message), "question")



class AlexaConversationQualityContractTests(unittest.TestCase):
    def test_prompt_covers_context_corrections_multi_part_and_uncertainty(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Haan, pehle wali baat ke mutabiq.",
            ) as completion:
                await ai_chat._ask_ai(
                    "Aur doosra option?",
                    deque([("user", "Mujhe free hosting chahiye."), ("model", "Do options hain.")]),
                    conversation_id="test:quality-contract",
                )
            system = completion.await_args.kwargs["system"]
            for rule in (
                "newest explicit message has priority",
                "latest user correction overrides older details",
                "For multi-part requests, address every part",
                "lead with the answer",
                "never invent live/current information",
                "ask one precise clarification",
                "Match the sender's language",
                "previous assistant messages as conversation history, not proof",
            ):
                with self.subTest(rule=rule):
                    self.assertIn(rule, system)
        asyncio.run(scenario())

    def test_provider_receives_nineteen_prior_messages_plus_current_message(self):
        async def scenario():
            history = deque(
                [("user" if i % 2 == 0 else "assistant", f"old-{i}") for i in range(25)],
                maxlen=20,
            )
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Samajh gayi.",
            ) as completion:
                await ai_chat._ask_ai(
                    "Current question",
                    history,
                    conversation_id="test:twenty-message-window",
                )
            messages = completion.await_args.args[0]
            self.assertEqual(len(messages), 20)
            self.assertEqual(messages[-1], {"role": "user", "content": "Current question"})
            self.assertEqual(messages[:-1], [
                {"role": role, "content": body}
                for role, body in list(history)[-19:]
            ])
        asyncio.run(scenario())

    def test_persona_and_identity_truthfulness_are_both_present(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Main Alexa hoon.",
            ) as completion:
                await ai_chat._ask_ai("Tum kaun ho?", deque())
            system = completion.await_args.kwargs["system"]
            self.assertIn("consistent feminine conversational character", system)
            self.assertIn("answer truthfully and briefly", system)
            self.assertIn("never claim to be a real human", system)
            self.assertIn("without simulating romance", system)
        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
