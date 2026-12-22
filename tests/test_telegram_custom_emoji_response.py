from types import SimpleNamespace

from bot.handlers.ai_chat import _log_custom_emoji_response


def test_telegram_custom_emoji_response_is_verified_when_ids_match(caplog):
    requested = [SimpleNamespace(custom_emoji_id="5431534123489456787")]
    returned = SimpleNamespace(
        entities=[
            SimpleNamespace(type="custom_emoji", custom_emoji_id="5431534123489456787")
        ]
    )

    with caplog.at_level("INFO"):
        _log_custom_emoji_response(returned, requested, "text")

    assert "Telegram response verified Alexa custom emoji" in caplog.text
    assert "5431534123489456787" in caplog.text


def test_telegram_custom_emoji_response_warns_when_telegram_omits_entity(caplog):
    requested = [SimpleNamespace(custom_emoji_id="5431534123489456787")]
    returned = SimpleNamespace(entities=[])

    with caplog.at_level("WARNING"):
        _log_custom_emoji_response(returned, requested, "emoji")

    assert "Telegram response custom emoji mismatch" in caplog.text
    assert "expected_ids=5431534123489456787" in caplog.text
    assert "returned_ids=" in caplog.text
