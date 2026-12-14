from pathlib import Path

from bot.handlers.ai_chat import _sticker_reaction_emoji


def test_alexa_pack_reactions_are_contextual():
    assert "😂" in _sticker_reaction_emoji("haha that was funny 😂")
    assert "❤️" in _sticker_reaction_emoji("thank you, that was so sweet")
    assert "🎉" in _sticker_reaction_emoji("congratulations!")


def test_alexa_does_not_choose_a_sticker_for_ordinary_messages():
    assert _sticker_reaction_emoji("What time is it?") == set()


def test_alexa_uses_the_owner_supplied_telegram_packs():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert '_EMOJI_PACK_NAME = "fotidiki_by_fStikBot"' in source
    assert '_STICKER_PACK_NAME = "video6104468803_by_vzrobot"' in source
    assert "await bot.get_sticker_set(name=_EMOJI_PACK_NAME)" in source
    assert "await bot.get_sticker_set(name=_STICKER_PACK_NAME)" in source
    assert "random.random() >= 0.16" in source


def test_live_custom_emoji_pack_loader_keeps_only_animated_pack_ids(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from bot.handlers import ai_chat

    animated = SimpleNamespace(emoji="🌸", custom_emoji_id="animated-rose", is_animated=True, is_video=False)
    video = SimpleNamespace(emoji="❤️", custom_emoji_id="video-heart", is_animated=False, is_video=True)
    static = SimpleNamespace(emoji="☕", custom_emoji_id="static-coffee", is_animated=False, is_video=False)

    class FakeBot:
        async def get_sticker_set(self, name):
            if name == ai_chat._EMOJI_PACK_NAME:
                return SimpleNamespace(stickers=[animated, video, static])
            return SimpleNamespace(stickers=[])

    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_LOADED", False)
    # Isolate the retry throttle: a previous pack lookup must not make this
    # loader test accidentally skip its own first request.
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_LAST_ATTEMPT", 0.0)
    monkeypatch.setattr(ai_chat, "_STICKER_PACK_LOADED", False)
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_CUSTOM_IDS", {})
    monkeypatch.setattr(ai_chat, "_CUSTOM_EMOJI_IDS", {})
    asyncio.run(ai_chat._load_reaction_packs(FakeBot()))

    assert ai_chat._EMOJI_PACK_LOADED is True
    assert ai_chat._EMOJI_PACK_CUSTOM_IDS == {
        "🌸": ["animated-rose"],
        "❤️": ["video-heart"],
    }
    assert ai_chat._chat_emoji_id_map() == ai_chat._EMOJI_PACK_CUSTOM_IDS
    assert ai_chat._CUSTOM_EMOJI_IDS == {}


def test_pack_custom_emoji_ids_are_used_for_telegram_entities(monkeypatch):
    from bot.handlers import ai_chat

    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_LOADED", True)
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_CUSTOM_IDS", {"🌸": ["animated-rose"]})
    entities = ai_chat._custom_emoji_entities("Hello 🌸")
    assert len(entities) == 1
    assert entities[0].custom_emoji_id == "animated-rose"
    assert (entities[0].offset, entities[0].length) == (6, 2)



def test_alexa_chat_uses_owner_custom_emoji_when_live_pack_load_fails(monkeypatch):
    from bot.handlers import ai_chat

    monkeypatch.setattr(ai_chat, "_CUSTOM_EMOJI_IDS", {"🌸": ["owner-rose-id"]})
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_LOADED", False)
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_CUSTOM_IDS", {})

    mapping = ai_chat._emoji_id_map()
    assert mapping == {"🌸": ["owner-rose-id"]}
    assert ai_chat._chat_emoji_id_map() == mapping
    assert ai_chat._alexa_ai_chat_emoji_id_map() == mapping

    entities = ai_chat._custom_emoji_entities("Hello 🌸", emoji_map=mapping)
    assert len(entities) == 1
    assert entities[0].type == "custom_emoji"
    assert entities[0].custom_emoji_id == "owner-rose-id"
    # Telegram entity offsets are UTF-16 code units, not Python code points.
    assert (entities[0].offset, entities[0].length) == (6, 2)
    assert ai_chat._strip_unmapped_emoji("Hello 😊 🌸", emoji_map=mapping) == "Hello  🌸"


def test_alexa_chat_entities_prefer_owner_ids_then_append_live_pack_ids(monkeypatch):
    from bot.handlers import ai_chat

    monkeypatch.setattr(ai_chat, "_CUSTOM_EMOJI_IDS", {"🌸": ["owner-rose-id"]})
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_LOADED", True)
    monkeypatch.setattr(ai_chat, "_EMOJI_PACK_CUSTOM_IDS", {"🌸": ["pack-rose-id"]})
    mapping = ai_chat._chat_emoji_id_map()

    assert mapping["🌸"] == ["owner-rose-id", "pack-rose-id"]
    entities = ai_chat._custom_emoji_entities("Hello 🌸", emoji_map=mapping)
    assert len(entities) == 1
    assert entities[0].custom_emoji_id == "owner-rose-id"
    assert (entities[0].offset, entities[0].length) == (6, 2)
    assert ai_chat._custom_emoji_entities("Hello 😊", emoji_map=mapping) == []
