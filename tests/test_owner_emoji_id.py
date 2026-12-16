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
        self.assertEqual(len(ids), 50)
        self.assertEqual(len(set(ids)), 50)
        self.assertFalse(any(emoji_id.startswith("633") for emoji_id in ids))
        self.assertIn("5431368737183791045", ids)
        self.assertNotIn("5431368737181045", ids)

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


if __name__ == "__main__":
    unittest.main()
