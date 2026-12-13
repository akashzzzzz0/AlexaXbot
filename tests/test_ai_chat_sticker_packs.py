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
