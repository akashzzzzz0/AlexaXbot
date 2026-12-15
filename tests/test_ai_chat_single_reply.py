import asyncio
from pathlib import Path
from types import SimpleNamespace

from bot.handlers import ai_chat


def test_generated_parts_are_combined_into_one_reply_with_inline_premium_emoji(monkeypatch):
    sent = []

    async def no_pack_load(_bot):
        return None

    async def capture_reply(text, **kwargs):
        sent.append((text, kwargs))

    monkeypatch.setattr(ai_chat, "_load_reaction_packs", no_pack_load)
    monkeypatch.setattr(ai_chat, "_chat_emoji_id_map", lambda: {"😄": ["premium-id"]})
    message = SimpleNamespace(
        bot=SimpleNamespace(),
        text="Theek ho gaya mood",
        caption=None,
        reply=capture_reply,
    )
    items = [
        SimpleNamespace(kind="text", value="Haha, mood theek ho gaya."),
        SimpleNamespace(kind="text", value="Ab kya plan hai?"),
        SimpleNamespace(kind="emoji", value="😄"),
        SimpleNamespace(kind="sticker", value="sticker-file-id"),
    ]

    asyncio.run(ai_chat._send_items(message, items))

    assert len(sent) == 1
    text, kwargs = sent[0]
    assert text == "Haha, mood theek ho gaya. Ab kya plan hai? 😄"
    assert len(kwargs["entities"]) == 1
    assert kwargs["entities"][0].custom_emoji_id == "premium-id"


def test_sticker_only_output_does_not_create_a_second_message(monkeypatch):
    sent = []

    async def no_pack_load(_bot):
        return None

    async def capture_reply(text, **kwargs):
        sent.append((text, kwargs))

    monkeypatch.setattr(ai_chat, "_load_reaction_packs", no_pack_load)
    message = SimpleNamespace(
        bot=SimpleNamespace(),
        text="hello",
        caption=None,
        reply=capture_reply,
    )

    asyncio.run(
        ai_chat._send_items(
            message,
            [SimpleNamespace(kind="sticker", value="sticker-file-id")],
        )
    )

    assert sent == []


def test_chat_handler_does_not_send_extra_stickers_or_emoji_bubbles():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    handler = source.split("@router.message(", 1)[1]
    assert "await _maybe_send_pack_sticker(message, items)" not in handler
    assert "await _maybe_send_pack_emoji(message, items)" not in handler
    assert "await _send_items(message, items, placeholder=placeholder)" in handler


def test_owner_provided_pack_contains_all_ninety_custom_emoji_ids():
    ids = [
        custom_id
        for emoji_ids in ai_chat._CUSTOM_EMOJI_IDS.values()
        for custom_id in emoji_ids
    ]
    assert len(ids) == 90
    assert len(set(ids)) == 90


def test_roman_urdu_refusal_gets_one_matching_inline_animated_emoji():
    text, entities = ai_chat._prepare_chat_text_emojis(
        "Mai ye nahi kar skti",
        emoji_map={"🙅‍♀": ["boundary-emoji-id"]},
    )
    assert text.endswith("🙅‍♀")
    assert len(entities) == 1
    assert entities[0].type == "custom_emoji"
    assert entities[0].custom_emoji_id == "boundary-emoji-id"
