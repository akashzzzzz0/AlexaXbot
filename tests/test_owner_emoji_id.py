import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bot.handlers.sticker_id import _extract_custom_emoji_ids
from bot.handlers.ai_chat import _custom_emoji_entities, _custom_emoji_id


class CustomEmojiExtractionTests(unittest.TestCase):
    def test_extracts_custom_emoji_id_and_preview(self):
        entity = SimpleNamespace(
            type="custom_emoji", offset=1, length=2,
            custom_emoji_id="5368324170671202286",
        )
        self.assertEqual(
            _extract_custom_emoji_ids("A💎B", [entity]),
            [("💎", "5368324170671202286")],
        )

    def test_extracts_multiple_custom_emojis_and_ignores_regular_entities(self):
        entities = [
            SimpleNamespace(type="bold", offset=0, length=1, custom_emoji_id=None),
            SimpleNamespace(type="custom_emoji", offset=0, length=1, custom_emoji_id="111"),
            SimpleNamespace(type="custom_emoji", offset=1, length=2, custom_emoji_id="222"),
        ]
        self.assertEqual(
            _extract_custom_emoji_ids("X💎", entities),
            [("X", "111"), ("💎", "222")],
        )


    def test_inline_custom_emoji_entities_use_utf16_offsets(self):
        with patch("random.choice", side_effect=lambda values: values[0]):
            entities = _custom_emoji_entities("Hi 🌟🦕!")
        self.assertEqual(len(entities), 2)
        self.assertEqual(
            [(entity.type, entity.offset, entity.length, entity.custom_emoji_id) for entity in entities],
            [
                ("custom_emoji", 3, 2, "5429329916208379953"),
                ("custom_emoji", 5, 2, "5429213136047597208"),
            ],
        )

    def test_inline_custom_emoji_entity_includes_variation_selector(self):
        with patch("random.choice", side_effect=lambda values: values[0]):
            entities = _custom_emoji_entities("☺️")
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0].offset, 0)
        self.assertEqual(entities[0].length, 2)
        self.assertEqual(entities[0].custom_emoji_id, "5431811449527757792")

    def test_custom_emoji_matching_ignores_variation_selectors(self):
        with patch("random.choice", side_effect=lambda values: values[0]):
            self.assertEqual(
                _custom_emoji_id("☺️"),
                "5431811449527757792",
            )


    def test_owner_supplied_animated_ids_are_used_for_chat_entities(self):
        from bot.handlers import ai_chat

        supplied = {
            "🌟": "5429329916208379953",
            "🦕": "5429213136047597208",
            "😎": "5431737571795302117",
        }
        with patch("random.choice", side_effect=lambda values: values[0]):
            for emoji, expected_id in supplied.items():
                entity = _custom_emoji_entities(emoji, emoji_map=ai_chat._CUSTOM_EMOJI_IDS)
                self.assertEqual(len(entity), 1)
                self.assertEqual(entity[0].type, "custom_emoji")
                self.assertEqual(entity[0].custom_emoji_id, expected_id)

    def test_chat_mapping_never_adds_unverified_live_pack_ids(self):
        from bot.handlers import ai_chat

        with patch.object(ai_chat, "_EMOJI_PACK_LOADED", True), patch.object(
            ai_chat, "_CUSTOM_EMOJI_IDS", {"🌟": ["owner-id"]}
        ), patch.object(
            ai_chat, "_EMOJI_PACK_CUSTOM_IDS", {"🌟": ["live-pack-id"], "✨": ["live-star"]}
        ):
            self.assertEqual(ai_chat._chat_emoji_id_map(), {"🌟": ["owner-id"]})

    def test_empty_entities_return_no_matches(self):
        self.assertEqual(_extract_custom_emoji_ids("plain text", []), [])
        self.assertEqual(_extract_custom_emoji_ids("plain text", None), [])

    def test_chat_uses_exactly_the_50_owner_supplied_pack_ids(self):
        from bot.handlers import ai_chat

        ids = [emoji_id for values in ai_chat._CUSTOM_EMOJI_IDS.values() for emoji_id in values]
        expected_ids = {
            "5429329916208379953", "5429508080041751441", "5429213136047597208",
            "5431506068763076885", "5431494631265169545", "5431477051964025198",
            "5431525928691854014", "5431408036134547695", "5431737571795302117",
            "5431708834169123919", "5431667752806934873", "5431350041191151583",
            "5431690206895959579", "5431534123489456787", "5431361998380100160",
            "5431498526800507104", "5431856267511494171", "5431902597323713199",
            "5431368737183791045", "5431864183136217360", "5431642571413681487",
            "5431794853774128339", "5431730863056382465", "5431854227402026738",
            "5431825189128139554", "5431811449527757792", "5431640806182123285",
            "5431724064123152798", "5434027768616614311", "5436147536840648902",
            "5436039896370279685", "5433825067635077339", "5433870383835018558",
            "5435918340205863147", "5435920650898275023", "5435976378098939314",
            "5436015857438321155", "5434144321144127338", "5435907366564424575",
            "5436073989820674364", "5435977761078409152", "5436151505390434632",
            "5436055912303324345", "5436017223237923905", "5433660888215221686",
            "5436077193866276079", "5435945896716037784", "5433646787837590169",
            "5436048907211666885", "5436017532475567354",
        }
        self.assertEqual(len(ids), 50)
        self.assertEqual(len(set(ids)), 50)
        self.assertEqual(set(ids), expected_ids)

    def test_unmapped_keyboard_emoji_is_replaced_only_by_custom_pack_entity(self):
        from bot.handlers import ai_chat

        text, entities = ai_chat._prepare_chat_text_emojis(
            "Nice work 😊", emoji_map=ai_chat._CUSTOM_EMOJI_IDS
        )
        allowed_ids = {
            emoji_id for values in ai_chat._CUSTOM_EMOJI_IDS.values() for emoji_id in values
        }
        self.assertNotIn("😊", text)
        self.assertTrue(entities)
        self.assertTrue(all(entity.type == "custom_emoji" for entity in entities))
        self.assertTrue(all(entity.custom_emoji_id in allowed_ids for entity in entities))


class ContextMatchedPackEmojiTests(unittest.TestCase):
    def test_greeting_selects_a_mapped_premium_emoji(self):
        from bot.handlers import ai_chat

        pack_ids = {
            "🙂": ["pack-hi"], "🌸": ["pack-flower"], "✨": ["pack-sparkle"],
            "🌼": ["pack-daisy"], "🌟": ["pack-star"],
        }
        emoji = ai_chat._pack_emoji_for_context(
            "Namaste Alexa, kaise ho?", emoji_map=pack_ids
        )
        self.assertIn(emoji, set(pack_ids))
        self.assertTrue(_custom_emoji_entities(emoji, emoji_map=pack_ids))

    def test_thanks_selects_a_mapped_premium_emoji(self):
        from bot.handlers import ai_chat

        pack_ids = {
            "🫶": ["pack-hands"], "❤️": ["pack-heart"],
            "🥹": ["pack-tears"], "😘": ["pack-kiss"],
        }
        emoji = ai_chat._pack_emoji_for_context(
            "Shukriya, thank you!", emoji_map=pack_ids
        )
        self.assertIn(emoji, set(pack_ids))
        self.assertTrue(_custom_emoji_entities(emoji, emoji_map=pack_ids))

    def test_unrelated_text_does_not_force_a_random_premium_emoji(self):
        from bot.handlers.ai_chat import _pack_emoji_for_context

        self.assertIsNone(_pack_emoji_for_context("The database migration completed."))



class TelegramEmojiSendBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_truncation_happens_before_custom_emoji_entity_offsets(self):
        from bot.handlers import ai_chat

        message = SimpleNamespace(
            bot=SimpleNamespace(),
            text="hello",
            caption=None,
            chat=SimpleNamespace(id=-100123, type="supergroup"),
            message_id=10,
            reply=__import__("unittest").mock.AsyncMock(),
        )
        item = SimpleNamespace(kind="text", value=("x" * 4000) + "🌟")
        with patch.object(ai_chat, "_load_reaction_packs", __import__("unittest").mock.AsyncMock()):
            await ai_chat._send_items(message, [item])

        sent_text = message.reply.await_args.args[0]
        sent_entities = message.reply.await_args.kwargs.get("entities")
        self.assertEqual(len(sent_text.encode("utf-16-le")) // 2, 4000)
        self.assertEqual(len(sent_entities or []), 1)
        self.assertEqual(sent_entities[0].offset, 3998)
        self.assertEqual(sent_entities[0].length, 2)


if __name__ == "__main__":
    unittest.main()
