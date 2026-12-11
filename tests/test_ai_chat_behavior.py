import asyncio
from collections import deque
import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from aiogram.enums import ChatType

from bot.handlers import ai_chat


def _group_message(text: str, chat_id: int = -100123):
    return SimpleNamespace(
        text=text,
        message_id=(abs(hash((chat_id, text))) % 2000000000) + 1,
        from_user=SimpleNamespace(id=12345, is_bot=False),
        chat=SimpleNamespace(id=chat_id, type=ChatType.SUPERGROUP),
        reply_to_message=None,
        entities=[],
        bot=SimpleNamespace(id=99999),
    )


class AlexaGroupChatBehaviorTests(unittest.TestCase):
    def setUp(self):
        ai_chat._bot_username = ""
        ai_chat._smart_reply_last_check.clear()
        ai_chat._smart_reply_user_last_check.clear()
        ai_chat._smart_reply_message_count.clear()
        ai_chat._smart_reply_user_recent_messages.clear()
        ai_chat._smart_reply_spam_last_message.clear()
        ai_chat._smart_reply_spam_burst.clear()
        ai_chat._last_alexa_reply_at.clear()
        ai_chat._active_conversations.clear()
        ai_chat._group_recent_activity.clear()
        ai_chat._group_recent_messages.clear()
        ai_chat._group_last_activity_at.clear()
        ai_chat._group_quiet_before_current.clear()
        ai_chat._alexa_admin_cache.clear()
        ai_chat._group_proactive_states.clear()
        ai_chat._group_proactive_last_attempt_at = 0.0
        ai_chat._group_abuse_history.clear()
        ai_chat._group_admin_alert_last.clear()
        ai_chat._group_proactive_task = None

    def test_selected_unsolicited_reply_reserves_cooldown_before_ai_call(self):
        message = _group_message("Aaj match ka kya scene hai?")
        now = 500.0
        with (
            patch("bot.handlers.ai_chat.time.monotonic", return_value=now),
            patch("bot.handlers.ai_chat.random.random", return_value=0.0),
        ):
            self.assertTrue(
                ai_chat._should_smart_reply(message, message.text, history=())
            )
        self.assertEqual(ai_chat._smart_reply_last_check[message.chat.id], now)
        self.assertEqual(
            ai_chat._smart_reply_user_last_check[(message.chat.id, message.from_user.id)],
            now,
        )

    def test_group_reengagement_context_only_appears_after_a_long_lull(self):
        message = _group_message("Aaj match ka kya scene hai?")
        self.assertEqual(ai_chat._group_reengagement_instruction(message), "")
        ai_chat._group_quiet_before_current[message.chat.id] = True
        context = ai_chat._group_reengagement_instruction(message)
        self.assertIn("group had been quiet", context)
        self.assertIn("one light, specific, easy-to-answer question", context)
        self.assertNotIn("generic icebreaker", context.lower().split("do not use")[0])

    def test_record_group_activity_marks_only_real_quiet_gaps(self):
        message = _group_message("Aaj kya plan hai?")
        chat_id = message.chat.id
        ai_chat._group_last_activity_at[chat_id] = 100.0
        with patch("bot.handlers.ai_chat.time.monotonic", return_value=100.0 + 19 * 60):
            ai_chat._record_group_activity(message)
        self.assertFalse(ai_chat._group_quiet_before_current[chat_id])
        ai_chat._group_last_activity_at[chat_id] = 100.0
        with patch("bot.handlers.ai_chat.time.monotonic", return_value=100.0 + 21 * 60):
            ai_chat._record_group_activity(message)
        self.assertTrue(ai_chat._group_quiet_before_current[chat_id])

    def test_group_context_keeps_shared_and_private_memory_separate(self):
        message = _group_message("Kya scene hai?")
        now = 500.0
        ai_chat._group_recent_messages[message.chat.id].append(
            (now, 101, "Ali", "Aaj match dekhna hai")
        )
        with patch("bot.handlers.ai_chat.time.monotonic", return_value=now):
            context = ai_chat._recent_group_conversation_context(message)
        self.assertIn("Ali: Aaj match dekhna hai", context)
        self.assertIn("Keep each member's private conversation history separate", context)
        self.assertIn("never reveal or transfer private DM details", context)

    def test_daily_ranking_question_variants_are_recognized(self):
        for text in (
            "No 1 kon hai?", "No.1 kaun hai aaj?", "Who is number one?",
            "Aaj leaderboard mein top 1 kaun hai?", "Aaj ka ranking leader batao",
        ):
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_daily_ranking_question(text))
        for text in ("hello", "Kya haal hai?", "No 1 song kaunsa hai?"):
            with self.subTest(text=text):
                self.assertFalse(ai_chat._is_daily_ranking_question(text))

    def test_daily_ranking_context_uses_current_group_today_data(self):
        async def scenario():
            rows = [
                {"user_id": 10, "first_name": "Ayaan", "username": "ayaan", "message_count": 37},
                {"user_id": 20, "first_name": "Sara", "username": None, "message_count": 24},
            ]
            with patch(
                "bot.services.rankings_store.get_rankings",
                new_callable=AsyncMock,
                return_value=(rows, 61),
            ) as get_rankings:
                context = await ai_chat._daily_ranking_context(
                    _group_message("No 1 kon hai?"), "No 1 kon hai?"
                )
            get_rankings.assert_awaited_once_with(-100123, "today")
            self.assertIn("Today, Asia/Karachi", context)
            self.assertIn("1. Ayaan (@ayaan) — 37 messages", context)
            self.assertIn("2. Sara — 24 messages", context)
            self.assertIn("Total group messages today: 61", context)
        asyncio.run(scenario())

    def test_daily_ranking_context_is_not_added_to_unrelated_or_private_chat(self):
        async def scenario():
            with patch(
                "bot.services.rankings_store.get_rankings",
                new_callable=AsyncMock,
            ) as get_rankings:
                unrelated = await ai_chat._daily_ranking_context(
                    _group_message("Kya haal hai?"), "Kya haal hai?"
                )
                private_message = _group_message("No 1 kon hai?")
                private_message.chat.type = ChatType.PRIVATE
                private = await ai_chat._daily_ranking_context(
                    private_message, "No 1 kon hai?"
                )
            self.assertEqual(unrelated, "")
            self.assertEqual(private, "")
            get_rankings.assert_not_awaited()
        asyncio.run(scenario())

    def test_untagged_group_messages_from_any_member_trigger_chat(self):
        for index, text in enumerate((
            "hi", "hello", "good morning", "good afternoon",
            "good evening", "good night", "morning", "afternoon",
            "evening", "gm", "gn",
        )):
            with self.subTest(text=text):
                # Each sample represents a fresh group so the intentional
                # per-group anti-spam cooldown does not suppress later samples.
                with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
                    self.assertTrue(asyncio.run(
                        ai_chat.is_alexa_trigger(_group_message(text, chat_id=-100123-index))
                    ))

    def test_private_captioned_message_can_trigger_alexa(self):
        message = _group_message("ignored")
        message.chat.type = ChatType.PRIVATE
        message.text = None
        message.caption = "Alexa, is tasveer mein kya hai?"
        self.assertEqual(ai_chat._incoming_message_text(message), message.caption)
        self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_reply_context_is_included_only_for_alexa_replies(self):
        message = _group_message("Iska kya matlab?")
        message.reply_to_message = SimpleNamespace(
            from_user=SimpleNamespace(id=message.bot.id),
            text="Kal wali baat yaad hai?",
        )
        self.assertEqual(
            ai_chat._reply_context_text(message),
            "Kal wali baat yaad hai?",
        )
        message.reply_to_message.from_user.id = 222
        self.assertEqual(ai_chat._reply_context_text(message), "")

    def test_meaningful_untagged_group_messages_can_trigger_selectively(self):
        for index, text in enumerate(("kya haal hai?", "aaj group mein kya scene hai")):
            with self.subTest(text=text):
                message = _group_message(text, chat_id=-100900-index)
                with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
                    self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))
        self.assertFalse(ai_chat._looks_like_smart_reply_candidate("nice"))

    def test_alexa_self_reference_is_repaired_to_feminine_roman_urdu(self):
        answer = "Haan, sach mein sunta hu aur samajhta hu."
        self.assertEqual(
            ai_chat._repair_feminine_self_reference(answer),
            "Haan, sach mein sunti hoon aur samajhti hoon.",
        )
        self.assertEqual(
            ai_chat._repair_feminine_self_reference("Main soch raha hoon aur baat karta hoon."),
            "Main sochti hoon aur baat karti hoon.",
        )
        self.assertEqual(
            ai_chat._repair_feminine_self_reference("Main samajh gaya."),
            "Main samajh gayi.",
        )
        self.assertEqual(
            ai_chat._repair_feminine_self_reference("Main aa raha hoon aur ja raha hoon."),
            "Main aa rahi hoon aur ja rahi hoon.",
        )
        self.assertEqual(
            ai_chat._repair_feminine_self_reference("Main kal gaya tha aur main thak gaya."),
            "Main kal gayi thi aur main thak gayi.",
        )
        self.assertEqual(
            ai_chat._repair_feminine_self_reference("Main baitha hoon, main wahan pahuncha tha."),
            "Main baithi hoon, main wahan pahunchi thi.",
        )

    def test_smart_reply_allows_about_seventy_percent_of_untagged_messages(self):
        self.assertEqual(ai_chat._SMART_REPLY_CHANCE, 0.70)
        message = _group_message("kya haal hai?")
        with patch("bot.handlers.ai_chat.random.random", return_value=0.69):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))
        other = _group_message("kya haal hai?", chat_id=-100124)
        with patch("bot.handlers.ai_chat.random.random", return_value=0.71):
            self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(other)))

    def test_ai_context_uses_twenty_recent_turns_for_follow_up_resolution(self):
        history = deque()
        history.append(("user", "Earlier question"))
        history.append(("model", "The earlier answer"))
        for index in range(9):
            history.append(("user", f"Unrelated turn {index}"))
            history.append(("model", f"Unrelated reply {index}"))
        self.assertEqual(ai_chat._AI_CONTEXT_LIMIT, 20)
        context = ai_chat._conversation_context_instruction("Kya bolu?", history)
        self.assertIn("Resolve this short follow-up", context)
        self.assertIn("Previous sender message: Unrelated turn 8", context)
        self.assertIn("Previous Alexa reply: Unrelated reply 8", context)

    def test_unspoken_intention_question_never_gets_an_invented_answer(self):
        history = deque([
            ("user", "Kaha nahi hota, kara hota ha"),
            ("model", "Haan, samajh gayi. Tum jo bolne wale the, wo sach mein bohot badhiya hua."),
        ])
        answer = ai_chat._deterministic_context_reply("Pr Mai Kya bolne Wala tha", history)
        self.assertEqual(
            answer,
            "Mujhe kaise pata 😂 tumne abhi bataya hi nahi ke kya kehna tha.",
        )

    def test_kya_bolu_after_alexa_prompt_does_not_repeat_listening_prompt(self):
        history = deque([
            ("user", "Pr Mai Kya bolne Wala tha"),
            ("model", "Toh bolo na, main sun rahi hoon."),
        ])
        answer = ai_chat._deterministic_context_reply("Kya bolu", history)
        self.assertEqual(
            answer,
            "Jo mann mein aaye keh do—warna koi aur baat kar lete hain.",
        )

    def test_standalone_greetings_bypass_active_group_gate_and_group_cooldown(self):
        message = _group_message("Good morning", chat_id=-1007771)
        ai_chat._smart_reply_last_check[message.chat.id] = 499.0
        with (
            patch.object(ai_chat, "_group_conversation_is_active", return_value=True),
            patch("bot.handlers.ai_chat.time.monotonic", return_value=500.0),
            patch("bot.handlers.ai_chat.random.random", return_value=0.99),
        ):
            self.assertTrue(ai_chat._should_smart_reply(message, message.text, history=()))

    def test_active_group_can_join_general_chat_at_the_existing_eighteen_percent_rate(self):
        message = _group_message("Aaj mausam bohat acha hai", chat_id=-1007772)
        with (
            patch.object(ai_chat, "_group_conversation_is_active", return_value=True),
            patch("bot.handlers.ai_chat.time.monotonic", return_value=600.0),
            patch("bot.handlers.ai_chat.random.random", return_value=0.17),
        ):
            self.assertTrue(ai_chat._should_smart_reply(message, message.text, history=()))

        other = _group_message("Aaj mausam bohat acha hai", chat_id=-1007773)
        with (
            patch.object(ai_chat, "_group_conversation_is_active", return_value=True),
            patch("bot.handlers.ai_chat.time.monotonic", return_value=600.0),
            patch("bot.handlers.ai_chat.random.random", return_value=0.19),
        ):
            self.assertFalse(ai_chat._should_smart_reply(other, other.text, history=()))

    def test_greetings_still_respect_the_per_sender_cooldown(self):
        message = _group_message("Hi", chat_id=-1007774)
        user_key = (message.chat.id, message.from_user.id)
        ai_chat._smart_reply_user_last_check[user_key] = 499.0
        with (
            patch.object(ai_chat, "_group_conversation_is_active", return_value=True),
            patch("bot.handlers.ai_chat.time.monotonic", return_value=500.0),
            patch("bot.handlers.ai_chat.random.random", return_value=0.0),
        ):
            self.assertFalse(ai_chat._should_smart_reply(message, message.text, history=()))

    def test_active_group_conversation_sometimes_joins_varied_topics(self):
        chat_id = -100552
        now = __import__("time").monotonic()
        ai_chat._group_recent_activity[chat_id].extend(((now, 111), (now, 222)))
        message = _group_message("kya haal hai?", chat_id=chat_id)
        with patch("bot.handlers.ai_chat.random.random", return_value=0.17):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))
        for index, topic in enumerate((
            "haha that was actually funny 😂",
            "any good movie recommendations?",
            "what song are you listening to?",
            "weekend trip plans anyone?",
            "cricket match was exciting",
            "what's your favourite food?",
        )):
            candidate = _group_message(topic, chat_id=-100560-index)
            ai_chat._group_recent_activity[candidate.chat.id].extend(((now, 111), (now, 222)))
            with patch("bot.handlers.ai_chat.random.random", return_value=0.17):
                self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(candidate)))
        other = _group_message("kya haal hai?", chat_id=-100553)
        ai_chat._group_recent_activity[other.chat.id].extend(((now, 111), (now, 222)))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.19):
            self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(other)))
        ordinary = _group_message("ok", chat_id=-100554)
        with patch("bot.handlers.ai_chat._group_conversation_is_active", return_value=True):
            self.assertFalse(
                ai_chat._should_smart_reply(ordinary, ordinary.text, history=())
            )

    def test_active_alexa_session_applies_seventy_thirty_selection_to_followups(self):
        message = _group_message("aur aaj kya scene hai?")
        ai_chat._active_conversations.add((message.chat.id, message.from_user.id))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.69):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))
        other = _group_message("aur aaj kya scene hai?", chat_id=-1005543)
        ai_chat._active_conversations.add((other.chat.id, other.from_user.id))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.71):
            self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(other)))

    def test_contextual_short_followups_are_eligible_but_isolated_reactions_are_not(self):
        history = [("user", "Kal kya hua tha?"), ("model", "Kal match hua tha.")]
        self.assertTrue(ai_chat._looks_like_smart_reply_candidate("haan", history))
        self.assertFalse(ai_chat._looks_like_smart_reply_candidate("...", history))

    def test_deterministic_followup_repairs_listening_and_vague_fix_references(self):
        listening_history = [
            ("user", "Ha ho gya tha Raat ko he error fix"),
            ("model", "Main bas sun rahi thi, kuch nahi kya kar rahi."),
        ]
        self.assertIn(
            "galat wording",
            ai_chat._deterministic_context_reply("Axha Kya sun rhi thi?", listening_history),
        )
        fix_history = [
            ("user", "Ha ho gya tha Raat ko he error fix"),
            ("model", "Achha, error raat ko fix ho gaya tha toh theek hai."),
            ("user", "Axha Kya sun rhi thi"),
            ("model", "Abhi theek ho gaya?"),
        ]
        self.assertIn(
            "error",
            ai_chat._deterministic_context_reply("Ha or Kya Thek ho gya", fix_history).casefold(),
        )

    def test_playful_zinda_ho_call_gets_natural_banter(self):
        self.assertEqual(
            ai_chat._deterministic_context_reply("zinda aho", []),
            "Haan yaar, zinda hoon 😂 tum sunao?",
        )

    def test_short_roman_urdu_challenge_gets_contextual_banter(self):
        expected = "Achha? Itna yakeen hai ke main nahi kar paungi? Dekhte hain 😏"
        for message in ("Kr bhi nhi paoge", "Kar bhi nahi paogi", "kr bhi nahin paoge"):
            with self.subTest(message=message):
                self.assertEqual(
                    ai_chat._deterministic_context_reply(message, []),
                    expected,
                )

    def test_sender_checking_back_is_not_asked_the_same_question_again(self):
        history = [
            ("user", "Oy Alexa zinda aho"),
            ("model", "Arey haan, main zinda hoon! Kya haal hai aapke? Kuch naya kaha hai?"),
        ]
        self.assertEqual(
            ai_chat._deterministic_context_reply("Haal Thek ha Tum btao", history),
            "Main bhi theek hoon 😊",
        )

    def test_kya_matlab_explains_the_previous_vague_kuch_naya_phrase(self):
        history = [
            ("user", "Haal Thek ha Tum btao"),
            ("model", "Theek hoon, tum kaise ho? Kuch naya kaha hai?"),
        ]
        self.assertEqual(
            ai_chat._deterministic_context_reply("Maya Kaha Kya mtlb", history),
            "Mera matlab tha, aaj koi nayi baat hui? Bas yunhi pooch rahi thi 😅",
        )

    def test_day_checkin_about_alexa_is_not_reversed_to_the_sender(self):
        answer = ai_chat._deterministic_context_reply(
            "Kese hai TU Alexa kesa jaa Raha aj ka din", []
        )
        self.assertEqual(
            answer,
            "Mera din achha ja raha hai, tumhara kaisa ja raha hai?",
        )

    def test_day_checkin_misunderstanding_is_repaired_from_previous_reply(self):
        history = [
            ("user", "Kese hai TU Alexa kesa jaa Raha aj ka din"),
            ("model", "Main theek hoon, tum jaa rahi ho kya din?"),
        ]
        answer = ai_chat._deterministic_context_reply("Kya mtlb", history)
        self.assertEqual(
            answer,
            "Meri wording galat thi—tumne mera aaj ka din poocha tha. Mera din achha ja raha hai.",
        )

    def test_day_checkin_gender_correction_is_acknowledged_with_correct_context(self):
        history = [
            ("user", "Kese hai TU Alexa kesa jaa Raha aj ka din"),
            ("model", "Main theek hoon, tum jaa rahi ho kya din?"),
        ]
        answer = ai_chat._deterministic_context_reply(
            "Mai Larka hu Tum btao Tum Kya samj rhi ho", history
        )
        self.assertIn("tumne mera haal aur mera aaj ka din poocha tha", answer)

    def test_deterministic_fallback_answers_wellbeing_and_clarification_followups(self):
        self.assertIn(
            "Main theek hoon",
            ai_chat._deterministic_context_reply("Kese ho?", []),
        )
        history = [
            ("user", "Kese ha"),
            ("model", "Haan ji, sun rahi hoon. Zara doosre alfaaz mein samjha do?"),
        ]
        reply = ai_chat._deterministic_context_reply("Kis ilfaz me bplu", history)
        self.assertIn("seedhi baat", reply)
        self.assertNotIn("doosre alfaaz mein samjha do", reply)

    def test_group_smart_reply_cooldowns_prevent_spam(self):
        self.assertEqual(ai_chat._SMART_REPLY_GROUP_COOLDOWN_SECONDS, 50.0)
        self.assertEqual(ai_chat._SMART_REPLY_USER_COOLDOWN_SECONDS, 30.0)
        message = _group_message("hello")
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))
        # The handler records the cooldown after a reply; model that state here.
        ai_chat._smart_reply_last_check[message.chat.id] = __import__("time").monotonic()
        second = _group_message("kya scene hai?")
        second.from_user = SimpleNamespace(id=67890, is_bot=False)
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(second)))

    def test_recent_group_context_includes_other_members_and_excludes_current_update(self):
        first = _group_message("Kal match dekha?", chat_id=-100777)
        first.message_id = 101
        first.from_user.full_name = "Ayaan"
        second = _group_message("Haan, bohat zabardast tha", chat_id=-100777)
        second.message_id = 102
        second.from_user.full_name = "Sara"
        current = _group_message("Ye bot hai", chat_id=-100777)
        current.message_id = 103
        ai_chat._record_group_activity(first)
        ai_chat._record_group_activity(second)
        ai_chat._record_group_activity(current)
        context = ai_chat._recent_group_conversation_context(current)
        self.assertIn("Ayaan: Kal match dekha?", context)
        self.assertIn("Sara: Haan, bohat zabardast tha", context)
        self.assertNotIn("Ye bot hai", context)

    def test_identity_comment_triggers_even_during_member_conversation(self):
        chat_id = -100778
        now = __import__("time").monotonic()
        ai_chat._group_recent_activity[chat_id].append((now, 111))
        ai_chat._group_recent_activity[chat_id].append((now, 222))
        self.assertTrue(asyncio.run(
            ai_chat.is_alexa_trigger(_group_message("ye bot hai", chat_id=chat_id))
        ))
    def test_admin_alexa_can_join_active_group_conversation_selectively(self):
        chat_id = -100556
        now = __import__("time").monotonic()
        ai_chat._group_recent_activity[chat_id].extend(((now, 111), (now, 222)))
        message = _group_message("kya haal hai?", chat_id=chat_id)
        with patch.object(ai_chat, "_alexa_is_group_admin", new_callable=AsyncMock, return_value=True), \
             patch("bot.handlers.ai_chat.random.random", return_value=0.11):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_smart_reply_can_join_active_group_conversation_selectively(self):
        chat_id = -100555
        ai_chat._group_recent_activity[chat_id].clear()
        ai_chat._group_recent_activity[chat_id].append((__import__("time").monotonic(), 111))
        ai_chat._group_recent_activity[chat_id].append((__import__("time").monotonic(), 222))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertTrue(asyncio.run(
                ai_chat.is_alexa_trigger(_group_message("kya haal hai?", chat_id=chat_id))
            ))

    def test_active_alexa_session_can_continue_during_two_member_conversation_selectively(self):
        chat_id = -100554
        now = __import__("time").monotonic()
        ai_chat._group_recent_activity[chat_id].extend(((now, 111), (now, 222)))
        message = _group_message("aur aaj kya scene hai?", chat_id=chat_id)
        ai_chat._active_conversations.add((chat_id, message.from_user.id))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_active_alexa_session_continues_for_same_member_without_retagging(self):
        message = _group_message("aur aaj kya scene hai?")
        ai_chat._active_conversations.add((message.chat.id, message.from_user.id))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_active_alexa_session_can_ignore_thirty_percent_of_untagged_followups(self):
        message = _group_message("aur aaj kya scene hai?")
        ai_chat._active_conversations.add((message.chat.id, message.from_user.id))
        with patch("bot.handlers.ai_chat.random.random", return_value=0.9):
            self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(message)))


    def test_mentioning_another_person_closes_alexa_session_until_called_again(self):
        message = _group_message("Ali tum batao @ali")
        key = (message.chat.id, message.from_user.id)
        ai_chat._active_conversations.add(key)
        self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(message)))
        self.assertNotIn(key, ai_chat._active_conversations)
        next_message = _group_message("haan phir kya hua")
        with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
            self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(next_message)))

    def test_active_alexa_session_does_not_trigger_for_another_member(self):
        message = _group_message("aur sunao")
        ai_chat._active_conversations.add((message.chat.id, 77777))
        self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_standalone_baby_is_classified_as_an_attention_call(self):
        history = [("user", "Mat pucho"), ("model", "Achha, nahi poochti. Jab mann ho bata dena.")]
        self.assertEqual(ai_chat._classify_social_intent("Baby", history), "attention_call")
        guidance = ai_chat._social_context_instruction("Baby", history)
        self.assertIn("calling for your attention", guidance)
        self.assertIn("do not continue the previous topic", guidance)

    def test_standalone_baby_does_not_repeat_the_previous_boundary_reply(self):
        async def scenario():
            message = _group_message("Baby")
            message.chat.type = ChatType.PRIVATE
            message.reply = AsyncMock()
            message.bot.send_chat_action = AsyncMock()
            key = (message.chat.id, message.from_user.id)
            ai_chat._history_loaded.add(key)
            ai_chat._conversations[key].clear()
            ai_chat._conversations[key].extend([
                ("user", "Mat pucho"),
                ("model", "Achha, nahi poochti. Jab mann ho bata dena."),
            ])
            with patch.object(ai_chat, "_ask_ai_with_typing", AsyncMock()) as provider, \
                 patch.object(ai_chat, "_history_db_save"), \
                 patch.object(ai_chat, "_maybe_send_sticker", AsyncMock()):
                await ai_chat._process_alexa_ai_chat(message)
            provider.assert_not_awaited()
            message.reply.assert_awaited_once()
            self.assertIn("Haan bolo?", message.reply.await_args.args[0])
            self.assertNotIn("nahi poochti", message.reply.await_args.args[0].casefold())
            ai_chat._history_loaded.discard(key)
            ai_chat._conversations.pop(key, None)
        asyncio.run(scenario())

    def test_conversation_state_instruction_resolves_followups_and_topic_changes(self):
        history = [("user", "UK ka live time batao"), ("model", "London mein abhi 8:30 PM hai.")]
        followup = ai_chat._conversation_context_instruction("aur Pakistan ka?", history)
        self.assertIn("Previous sender message: UK ka live time batao", followup)
        self.assertIn("Previous Alexa reply: London mein abhi 8:30 PM hai.", followup)
        self.assertIn("immediately preceding", followup)
        self.assertEqual(ai_chat._classify_social_intent("Anyway, ek aur baat"), "topic_change")
        changed = ai_chat._conversation_context_instruction("Anyway, ek aur baat", history)
        self.assertIn("moving to a new topic", changed)

    def test_social_intent_classifies_question_and_contextual_followup(self):
        self.assertEqual(ai_chat._classify_social_intent("Tum kahan ho?"), "question")
        history = [("user", "Good morning"), ("model", "Good morning! Kese ho?")]
        self.assertEqual(ai_chat._classify_social_intent("aur tum?", history), "question")
        self.assertEqual(ai_chat._classify_social_intent("haan", history), "follow_up")

    def test_social_intent_recognizes_correction_and_personal_update(self):
        self.assertEqual(ai_chat._classify_social_intent("Nahi, mera matlab kal tha"), "correction")
        self.assertEqual(ai_chat._classify_social_intent("Aaj mera exam hai"), "personal_update")

    def test_social_intent_recognizes_confident_banter_without_escalation(self):
        examples = ("Tum zyada oversmart mat bano", "Mujhe mat sikhao", "Who do you think you are?")
        for message in examples:
            with self.subTest(message=message):
                self.assertEqual(ai_chat._classify_social_intent(message), "confident_banter")
        guidance = ai_chat._social_context_instruction("Tum zyada oversmart mat bano")
        self.assertIn("calm self-respect", guidance)
        self.assertIn("do not insult", guidance)

    def test_playful_banter_uses_recent_context_for_fresh_non_escalating_comebacks(self):
        history = [
            ("user", "Kar do block aunty 🤣"),
            ("model", "Chal hat, ab zyada oversmart mat ban!"),
        ]
        self.assertTrue(ai_chat._is_playful_banter_exchange("Hm nhi sudhrenge 🌚", history))
        self.assertEqual(ai_chat._classify_social_intent("Hm nhi sudhrenge 🌚", history), "playful_banter")
        self.assertEqual(ai_chat._classify_conversation_emotion("Hm nhi sudhrenge 🌚", history), "playful")
        guidance = ai_chat._social_context_instruction("Hm nhi sudhrenge 🌚", history)
        self.assertIn("fresh, natural comeback", guidance)
        self.assertIn("non-romantic", guidance)
        self.assertFalse(ai_chat._is_playful_banter_exchange("Please block this account", []))

    def test_block_threat_taunts_get_confident_not_aggressive_guidance(self):
        message = "Aukat mein reh kar baat karo warna block kar dungi!"
        self.assertEqual(ai_chat._classify_social_intent(message), "confident_banter")
        guidance = ai_chat._social_context_instruction(message)
        self.assertIn("one fresh, short, witty comeback", guidance)
        self.assertIn("do not insult", guidance)

    def test_social_intent_recognizes_general_feedback_on_previous_reply(self):
        examples = (
            "Tum ghlt jaa rhi ho",
            "Ye to koi baat na hui",
            "Kya bol rahi ho, ye mera sawaal nahi tha",
            "Why are you asking my name?",
            "You are repeating the same thing",
        )
        for message in examples:
            with self.subTest(message=message):
                self.assertEqual(
                    ai_chat._classify_social_intent(message, [("user", "A question"), ("model", "An unrelated answer")]),
                    "response_feedback",
                )

    def test_known_sender_name_is_recovered_from_explicit_roman_urdu_statement(self):
        history = [("user", "Akash name ha Mera")]
        context = ai_chat._known_sender_name_context(history, "Koi na")
        self.assertIn("name is Akash", context)
        self.assertIn("Do not ask them to repeat it", context)

    def test_declining_to_share_details_is_not_repeatedly_questioned(self):
        self.assertEqual(ai_chat._classify_social_intent("Kyu btau name mai"), "disengagement")

    def test_response_feedback_context_repairs_previous_turn_without_topic_switch(self):
        history = [
            ("user", "Kya baat karni hai batao"),
            ("model", "Bas tumhari baat sun rahi hoon. Kya baat hai?"),
        ]
        state = ai_chat._conversation_context_instruction("Tum ghlt jaa rhi ho", history)
        guidance = ai_chat._social_context_instruction("Tum ghlt jaa rhi ho", history)
        self.assertIn("identify what was misunderstood or repeated", state)
        self.assertIn("Do not switch to an unrelated subject", guidance)
        self.assertIn("ask for personal details", guidance)

    def test_emotion_classifier_prefers_supportive_tone_for_distress(self):
        self.assertEqual(ai_chat._classify_conversation_emotion("Main bohat pareshan hoon"), "empathetic")
        self.assertEqual(ai_chat._classify_conversation_emotion("Haha kya joke tha 😂"), "playful")
        self.assertEqual(ai_chat._classify_conversation_emotion("Mubarak ho! 🎉"), "celebratory")

    def test_social_context_instruction_is_guidance_not_hard_override(self):
        context = ai_chat._social_context_instruction("Main bohat pareshan hoon")
        self.assertIn("Detected intent: seeking_support", context)
        self.assertIn("Suggested emotional tone: empathetic", context)
        self.assertIn("not facts", context)


    def test_first_explicit_bot_username_mention_triggers_alexa(self):
        async def scenario():
            ai_chat._bot_username = None
            message = _group_message("@AlexaSuper_Bot hello")
            message.bot.get_me = AsyncMock(
                return_value=SimpleNamespace(username="AlexaSuper_Bot")
            )
            self.assertTrue(await ai_chat.is_alexa_trigger(message))
            message.bot.get_me.assert_awaited_once()

        asyncio.run(scenario())

    def test_smart_reply_ignores_message_tagging_another_member(self):
        self.assertFalse(asyncio.run(
            ai_chat.is_alexa_trigger(_group_message("hello @someone123"))
        ))

    def test_smart_reply_ignores_short_member_mentions(self):
        self.assertFalse(asyncio.run(
            ai_chat.is_alexa_trigger(_group_message("kya haal hai @ali"))
        ))

    def test_smart_reply_ignores_hidden_text_mention_of_member(self):
        message = _group_message("kya haal hai")
        message.entities = [SimpleNamespace(
            type="text_mention",
            user=SimpleNamespace(id=222, is_bot=False),
        )]
        self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_reply_to_another_member_does_not_trigger_alexa(self):
        message = _group_message("haan bilkul")
        message.reply_to_message = SimpleNamespace(
            from_user=SimpleNamespace(id=222, is_bot=False)
        )
        self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_slash_commands_do_not_trigger_casual_chat(self):
        self.assertFalse(asyncio.run(ai_chat.is_alexa_trigger(_group_message("/ban 123"))))

    def test_religious_greetings_are_meaningful_and_allowed_in_private_chat(self):
        for index, text in enumerate((
            "Assalam o alaikum", "Assalamu alaikum", "As-salamu alaykum",
            "Salam", "Salaam", "AOA", "salam, kya haal hai?",
        )):
            with self.subTest(text=text):
                self.assertFalse(ai_chat._is_ignored_low_signal_message(text))
                message = _group_message(text, chat_id=-101000-index)
                message.chat.type = ChatType.PRIVATE
                self.assertTrue(asyncio.run(ai_chat.is_alexa_trigger(message)))

    def test_opening_religious_greeting_is_neutralized_without_dropping_reply(self):
        self.assertEqual(
            ai_chat._neutralize_religious_greeting("Assalam o alaikum! Kya haal hain?"),
            "Hello! Kya haal hain?",
        )
        self.assertEqual(
            ai_chat._neutralize_religious_greeting("We can discuss the word salam neutrally."),
            "We can discuss the word salam neutrally.",
        )

    def test_punctuation_only_messages_are_ignored(self):
        for index, text in enumerate((".", "..", "...", "?!", "—")):
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_ignored_low_signal_message(text))
                self.assertFalse(asyncio.run(
                    ai_chat.is_alexa_trigger(_group_message(text, chat_id=-101100-index))
                ))

    def test_real_text_is_not_treated_as_punctuation_noise(self):
        for text in ("hello", "kya haal hai?", "Alexa"):
            with self.subTest(text=text):
                self.assertFalse(ai_chat._is_ignored_low_signal_message(text))

    def test_provider_opening_religious_greeting_is_neutralized_not_suppressed(self):
        message = _group_message("Alexa hello")
        message.reply = AsyncMock()
        message.bot.send_chat_action = AsyncMock()
        key = (message.chat.id, message.from_user.id)
        ai_chat._history_loaded.add(key)
        with patch.object(ai_chat, "_ask_ai_with_typing", AsyncMock(return_value="Assalam o alaikum! Kya haal hain?")):
            asyncio.run(ai_chat._process_alexa_ai_chat(message))
        message.reply.assert_awaited_once()
        self.assertIn("Hello!", message.reply.await_args.args[0])
        self.assertNotIn("Assalam", message.reply.await_args.args[0])
        ai_chat._history_loaded.discard(key)


    def test_oy_oye_are_group_greeting_triggers(self):
        for index, text in enumerate(("oy", "oyyy", "oye", "oyeee")):
            with self.subTest(text=text):
                with patch("bot.handlers.ai_chat.random.random", return_value=0.1):
                    self.assertTrue(asyncio.run(
                        ai_chat.is_alexa_trigger(_group_message(text, chat_id=-100800-index))
                    ))

    def test_good_morning_gets_a_natural_reply_and_repeats_are_contextual(self):
        first = ai_chat._short_social_reply("Good morning", [])
        self.assertIn(first, (
            "Good morning! Kese ho? ☀️",
            "Morning! Neend poori hui? 😄",
            "Good morning! Aaj kya haal hai? 🌼",
        ))
        repeated = ai_chat._short_social_reply(
            "Good morning",
            [("user", "Good morning"), ("model", "Good morning! Kese ho?")],
        )
        self.assertIn(repeated, (
            "Arrey, dobara good morning? 😂 Kya baat hai?",
            "Haan haan, good morning phir se! 😄",
            "Itni baar good morning? Aaj mood achha lag raha hai 😂",
        ))

    def test_short_followups_use_the_previous_turn(self):
        self.assertEqual(
            ai_chat._short_social_reply(
                "Kya samjhi",
                [("user", "Good morning"), ("model", "Good morning! Kese ho?")],
            ),
            "Yehi ke tum mujhe good morning keh rahe ho 😂",
        )
        self.assertIn(
            ai_chat._short_social_reply("Abe", []),
            ("Abe kya? Bolo, sun rahi hoon. 😂", "Haan ji, kya hua? 😄"),
        )

    def test_short_social_reply_handler_returns_only_short_varied_lines(self):
        examples = {
            "oy": ("Oyyyy 😂", "Kyaaa? 😂", "Haan bolo?"),
            "oye": ("Haan bolo?", "Oyeee 😂", "Ji, sun rahi hoon."),
            "helo": ("Oye hellooo 💗", "Hiii!", "Haan ji, bolo?"),
            "Alexa": ("Haan bolo?", "Ji, sun rahi hoon.", "Kya hua?"),
        }
        for text, choices in examples.items():
            with self.subTest(text=text):
                self.assertIn(ai_chat._short_social_reply(text), choices)

    def test_all_day_greetings_are_recognized_for_replies_and_stickers(self):
        greetings = (
            "oy", "oye", "hi", "hello", "good morning", "good afternoon",
            "good evening", "good night", "morning", "afternoon",
            "evening", "gm", "gn",
        )
        for greeting in greetings:
            with self.subTest(greeting=greeting):
                self.assertIsNotNone(ai_chat._GREETING_RE.match(greeting))
        self.assertEqual(ai_chat._emotion_category("good afternoon"), "greeting")
        self.assertEqual(ai_chat._emotion_category("good evening"), "greeting")


    def test_ai_prompt_prioritizes_non_repetitive_grounded_conversation(self):
        provider = AsyncMock(return_value="Chalo ek quick word game khelte hain.")
        with patch.object(ai_chat, "ai_chat_completion", provider):
            asyncio.run(ai_chat._ask_ai("Kuch interesting kar lo", [], smart_mode=False))
        system = provider.await_args.kwargs["system"]
        self.assertIn("HIGH-PRIORITY CONVERSATION QUALITY", system)
        self.assertIn("do not invent physical activities", system)
        self.assertIn("suggest one concrete, light activity or topic yourself", system)
        self.assertIn("do not defend or paraphrase the same answer", system)

    def test_ai_prompt_restores_natural_multilingual_chat_style(self):
        provider = AsyncMock(return_value="Haan, samajh gayi.")
        with patch.object(ai_chat, "ai_chat_completion", provider):
            asyncio.run(ai_chat._ask_ai("kya haal hai?", [], smart_mode=False))
        system = provider.await_args.kwargs["system"]
        self.assertIn("Roman Urdu", system)
        self.assertIn("Roman Punjabi", system)
        self.assertEqual(provider.await_args.kwargs["max_tokens"], 350)
        self.assertEqual(provider.await_args.kwargs["temperature"], 0.68)
        self.assertIn("ALWAYS reply in Roman letters", system)
        self.assertIn("Avoid chatbot clichés", system)
        self.assertNotIn("Sirf casual Roman Hindi/Hinglish", system)
        self.assertIn("ALEXA'S CHARACTER IDENTITY IS FIXED", system)
        self.assertIn("fictional female character", system)
        self.assertNotIn("AI-powered", system)
        self.assertIn("baby bot", system)
        self.assertIn("NOT a direct identity question", system)
        self.assertIn("do not add a disclosure unless they clearly ask", system)
        self.assertNotIn("not a real human girl", system)
        self.assertNotIn("do not agree that she is a bot", system)
        self.assertIn("consistently feminine", system)
        self.assertIn("THOUGHTFUL CONTEXT UNDERSTANDING", system)
        self.assertIn("EMOTIONAL CONTINUITY", system)
        self.assertIn("PLAYFUL BANTER QUALITY", system)
        self.assertIn("CRITICAL SELF-GENDER RULE", system)
        self.assertIn("NEVER use masculine self-forms", system)
        self.assertIn("de deta hoon", system)
        self.assertIn("Never dodge a direct factual question", system)
        self.assertNotIn("do not confirm or deny", system)
        self.assertIn("RELIGIOUS NEUTRALITY", system)
        self.assertIn("Alexa has no religion", system)
        self.assertIn("never initiate religious greetings", system)
        self.assertNotIn("Never use the word Allah", system)
        self.assertIn("UNDERSTANDING FIRST", system)
        self.assertIn("Be tolerant of typos", system)
        self.assertIn("Track negation", system)

    def test_bot_banter_has_at_least_fifteen_unique_lines(self):
        self.assertGreaterEqual(len(ai_chat._BOT_BANTER_REPLIES), 15)
        self.assertEqual(len(set(ai_chat._BOT_BANTER_REPLIES)), len(ai_chat._BOT_BANTER_REPLIES))

    def test_bot_banter_does_not_repeat_the_previous_reply(self):
        previous = ai_chat._BOT_BANTER_REPLIES[0]
        for _ in range(30):
            reply = ai_chat._bot_banter_reply([("user", "bot"), ("model", previous)])
            self.assertNotEqual(reply, previous)
            previous = reply

    def test_bot_label_statements_get_female_character_banter_not_identity_disclosure(self):
        for text in ("Bot ho tum", "Tum bot ho", "Ye bot hai", "Baby bot ho tum"):
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_bot_tease_statement(text))
                reply = ai_chat._bot_banter_reply([])
                self.assertNotRegex(reply.casefold(), r"\b(?:bot|ai|robot)\b")
        for text in ("Tum bot ho?", "Kya tum AI ho?"):
            with self.subTest(text=text):
                self.assertFalse(ai_chat._is_bot_tease_statement(text))

    def test_identity_questions_are_recognized_in_multiple_languages(self):
        examples = (
            "Are you an AI?", "Tum bot ho?", "Kya tum AI ho?", "Are you a robot?",
            "Ye bot hai", "Yeh AI hai", "Alexa bot hai", "¿Eres un bot?",
            "Es-tu un robot?", "Bist du ein Bot?", "Ты бот?",
            "क्या तुम एआई हो?", "کیا تم بوٹ ہو؟", "你是机器人吗？",
        )
        for text in examples:
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_identity_question(text))

    def test_identity_reply_stays_in_alexa_character_and_varies(self):
        replies = {
            ai_chat._identity_reply([]),
            ai_chat._identity_reply([("model", "Main Alexa hoon yaar.")]),
            ai_chat._identity_reply([("model", "Bola na, Alexa hoon 😂")]),
        }
        for reply in replies:
            self.assertRegex(reply.casefold(), r"alexa")
            self.assertNotRegex(reply.casefold(), r"\b(?:ai|bot|robot|artificial intelligence)\b")
        self.assertNotEqual(
            ai_chat._identity_reply([("model", "Main Alexa hoon yaar.")]),
            "Main Alexa hoon yaar.",
        )

    def test_identity_questions_are_recognized_without_playful_evasion(self):
        for text in ("Are you an AI?", "Tum bot ho?", "Kya tum AI ho?", "Are you a robot?", "Ye bot hai", "Yeh AI hai", "Alexa bot hai"):
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_identity_question(text))
        # A standalone "bot" is a casual nickname/tease, not a factual question.
        self.assertFalse(ai_chat._is_identity_question("bot"))
        self.assertFalse(ai_chat._is_identity_question("Baby bot"))
        self.assertFalse(ai_chat._is_identity_question("Baby bot, kitna sochogi?"))
        self.assertTrue(ai_chat._is_identity_question("Tum bot ho?"))


    def test_smart_group_prompt_does_not_force_hindi_for_other_languages(self):
        provider = AsyncMock(return_value="I'm good, thanks.")
        with patch.object(ai_chat, "ai_chat_completion", provider):
            asyncio.run(ai_chat._ask_ai("How are you?", [], smart_mode=True))
        system = provider.await_args.kwargs["system"]
        self.assertIn("Never output Urdu or Devanagari script", system)
        self.assertIn("GROUP SOCIAL PRESENCE", system)
        self.assertIn("never expose private DM history", system)
        self.assertIn("one specific, easy-to-answer question", system)
        self.assertNotIn("Use natural Indian Roman Hindi/Hinglish", system)


    def test_direct_group_mention_stays_silent_when_ai_returns_no_answer(self):
        message = _group_message("Alexa kya haal hai?")
        message.reply = AsyncMock()
        message.bot.send_chat_action = AsyncMock()
        key = (message.chat.id, message.from_user.id)
        ai_chat._history_loaded.add(key)
        with patch.object(ai_chat, "_ask_ai_with_typing", AsyncMock(return_value="")):
            asyncio.run(ai_chat._process_alexa_ai_chat(message))
        # Empty provider output must not be replaced with a fabricated canned reply.
        message.reply.assert_not_awaited()
        ai_chat._history_loaded.discard(key)

class AlexaChatHistoryWindowTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db = ai_chat._HISTORY_DB
        self.previous_initialized = ai_chat._history_initialized
        ai_chat._HISTORY_DB = Path(self.temp_dir.name) / "history.sqlite3"
        ai_chat._history_initialized = False

    def tearDown(self):
        ai_chat._HISTORY_DB = self.previous_db
        ai_chat._history_initialized = self.previous_initialized
        self.temp_dir.cleanup()

    def test_own_ai_receives_and_persists_forty_recent_messages(self):
        self.assertEqual(ai_chat._HISTORY_LIMIT, 40)
        self.assertEqual(ai_chat._conversations[(987654, 123456)].maxlen, 40)
        for index in range(24):
            ai_chat._history_db_save(987654, 123456, f"user-{index}", f"assistant-{index}")
        history = ai_chat._history_db_load(987654, 123456)
        self.assertEqual(len(history), 40)
        self.assertEqual(history[0], ("user", "user-4"))
        self.assertEqual(history[-1], ("model", "assistant-23"))



    def test_group_abuse_detection_catches_common_roman_urdu_and_english_terms(self):
        for text in ("ye chutiya hai", "madarchod", "what the fuck", "bkl"):
            with self.subTest(text=text):
                self.assertTrue(ai_chat._is_abusive_group_message(text))
        for text in ("kya haal hai", "group ka scene acha hai", "class discussion"):
            with self.subTest(text=text):
                self.assertFalse(ai_chat._is_abusive_group_message(text))

    def test_group_spam_detection_requires_repetition_or_a_rapid_burst(self):
        self.assertFalse(ai_chat._is_group_spam_message("hello", ["hello", "how are you"]))
        self.assertTrue(ai_chat._is_group_spam_message("same", ["same", "same", "same"]))
        self.assertTrue(ai_chat._is_group_spam_message("five", ["one", "two", "three", "four", "five"]))

    def test_proactive_scheduler_isolates_one_group_failure_from_other_groups(self):
        async def scenario():
            ai_chat._group_proactive_states.update({-1001: {}, -1002: {}})
            with (
                patch(
                    "bot.handlers.ai_chat._proactive_group_due",
                    side_effect=[RuntimeError("bad group state"), True],
                ),
                patch(
                    "bot.handlers.ai_chat._send_proactive_group_message",
                    new_callable=AsyncMock,
                ) as send_message,
                patch("bot.handlers.ai_chat.time.monotonic", return_value=5000.0),
            ):
                await ai_chat._scan_proactive_group_states(5000.0, "2026-12-06")
            send_message.assert_awaited_once_with(-1002, ai_chat._group_proactive_states[-1002])
            self.assertEqual(
                ai_chat._group_proactive_states[-1001]["next_send_at"],
                6800.0,
            )
        asyncio.run(scenario())

    def test_proactive_group_daily_cap_resets_on_new_local_day(self):
        state = {
            "day": "2026-11-28",
            "sent_count": 3,
            "daily_target": 3,
            "next_send_at": 0.0,
            "last_sent_at": 0.0,
        }
        self.assertFalse(ai_chat._proactive_group_due(state, 20000.0, "2026-11-28"))
        with patch("bot.handlers.ai_chat.random.randint", return_value=4):
            self.assertTrue(ai_chat._proactive_group_due(state, 20000.0, "2026-11-29"))
        self.assertEqual(state["sent_count"], 0)
        self.assertEqual(state["daily_target"], 4)

    def test_proactive_group_minimum_gap_prevents_back_to_back_initiations(self):
        state = {
            "day": "2026-11-29",
            "sent_count": 1,
            "daily_target": 4,
            "next_send_at": 0.0,
            "last_sent_at": 10000.0,
        }
        self.assertFalse(ai_chat._proactive_group_due(
            state, 10000.0 + ai_chat._GROUP_PROACTIVE_MIN_GAP_SECONDS - 1, "2026-11-29"
        ))
        self.assertTrue(ai_chat._proactive_group_due(
            state, 10000.0 + ai_chat._GROUP_PROACTIVE_MIN_GAP_SECONDS, "2026-11-29"
        ))

    def test_abusive_member_message_mentions_admin_once_and_respects_cooldown(self):
        async def scenario():
            message = _group_message("ye chutiya hai")
            message.bot.get_chat_member = AsyncMock(return_value=SimpleNamespace(status="member"))
            message.bot.get_chat_administrators = AsyncMock(return_value=[
                SimpleNamespace(user=SimpleNamespace(id=888, first_name="GroupAdmin"))
            ])
            message.bot.send_message = AsyncMock()
            with patch("bot.handlers.ai_chat.time.monotonic", return_value=5000.0):
                await ai_chat._maybe_alert_group_admins(message)
            message.bot.send_message.assert_awaited_once()
            alert = message.bot.send_message.await_args.kwargs["text"]
            self.assertIn("tg://user?id=888", alert)
            self.assertIn("tg://user?id=12345", alert)
            self.assertIn("abusive language", alert)
            with patch("bot.handlers.ai_chat.time.monotonic", return_value=5001.0):
                await ai_chat._maybe_alert_group_admins(message)
            message.bot.send_message.assert_awaited_once()
        asyncio.run(scenario())

    def test_admin_abusive_message_is_ignored_without_alert(self):
        async def scenario():
            message = _group_message("madarchod")
            message.bot.get_chat_member = AsyncMock(
                return_value=SimpleNamespace(status="administrator")
            )
            message.bot.get_chat_administrators = AsyncMock()
            message.bot.send_message = AsyncMock()
            await ai_chat._maybe_alert_group_admins(message)
            message.bot.get_chat_administrators.assert_not_awaited()
            message.bot.send_message.assert_not_awaited()
        asyncio.run(scenario())


    def test_admin_abusive_message_does_not_trigger_alexa_chat(self):
        async def scenario():
            message = _group_message("madarchod")
            message.bot.get_chat_member = AsyncMock(
                return_value=SimpleNamespace(status="administrator")
            )
            self.assertFalse(await ai_chat.is_alexa_trigger(message))
        asyncio.run(scenario())


    def test_final_alexa_voice_contract_prioritizes_natural_non_repetitive_chat(self):
        async def scenario():
            history = [
                ("user", "Aaj mood off hai"),
                ("model", "Kya hua?"),
            ]
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Acha, samajh gayi. Koi jaldi nahi.",
            ) as completion:
                answer = await ai_chat._ask_ai(
                    "Bas rehne do", deque(history), conversation_id="test:voice"
                )
            self.assertEqual(answer, "Acha, samajh gayi. Koi jaldi nahi.")
            system = completion.await_args.kwargs["system"]
            self.assertIn("FINAL NATURAL ALEXA VOICE", system)
            self.assertIn("do not reuse the same phrase or conversational move", system)
            self.assertIn("Never invent real-world actions, sensory experiences", system)
            self.assertIn("Keep the interaction friendly and non-romantic", system)
            self.assertIn("Use natural Roman Urdu/Hinglish", system)
        asyncio.run(scenario())

    def test_alexa_voice_contract_does_not_force_a_question_or_emotion_every_turn(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Theek hai, koi pressure nahi.",
            ) as completion:
                await ai_chat._ask_ai("Rehne do", deque(), conversation_id="test:flow")
            system = completion.await_args.kwargs["system"]
            self.assertIn("Do not force every reply to be short, cheerful, emotional, funny, or end with a question", system)
            self.assertIn("Respect 'mat pucho', 'rehne do'", system)
        asyncio.run(scenario())


    def test_persona_blocks_service_desk_language_and_unverified_memories(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Mera matlab tumhari abhi wali baat hai.",
            ) as completion:
                await ai_chat._ask_ai(
                    "Konsi baat sun rhi ho?",
                    deque([("user", "Tum kar kya rahi ho?"), ("model", "Main yahin chat kar rahi hoon.")]),
                )
            system = completion.await_args.kwargs["system"]
            self.assertIn("FINAL PERSONA AND FACT-GROUNDING OVERRIDE", system)
            self.assertIn("A previous Alexa-generated sentence is not proof", system)
            self.assertIn("Never turn a guess", system)
            self.assertNotIn("Main yahan tumhari baat sunne aur madad karne ke liye hoon.", system)
            self.assertEqual(completion.await_args.kwargs["temperature"], 0.68)
        asyncio.run(scenario())

    def test_which_talk_followup_explains_previous_phrase_without_inventing_topic(self):
        history = deque([
            ("user", "Tum kar kya rahi ho Alexa baby"),
            ("model", "Main yahan tumhare saath baat kar rahi hoon."),
        ])
        self.assertEqual(
            ai_chat._deterministic_context_reply("Konsi baat sun rhi ho?", history),
            "Mera matlab tumhari abhi wali baat—jo tum yahin keh rahe ho 😅",
        )

    def test_concurrent_history_hydration_loads_once_per_chat_sender(self):
        async def scenario():
            key = (-100123, 456)
            history = deque(maxlen=40)
            ai_chat._history_loaded.discard(key)
            ai_chat._history_load_locks.pop(key, None)
            with patch(
                "bot.handlers.ai_chat._history_db_load",
                return_value=[("user", "Pehla message"), ("model", "Pehla jawab")],
            ) as load:
                await asyncio.gather(
                    ai_chat._load_conversation_history_once(key, key[0], key[1], history),
                    ai_chat._load_conversation_history_once(key, key[0], key[1], history),
                )
            load.assert_called_once_with(key[0], key[1])
            self.assertEqual(list(history), [("user", "Pehla message"), ("model", "Pehla jawab")])
        asyncio.run(scenario())

if __name__ == "__main__":
    unittest.main()
