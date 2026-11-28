from types import SimpleNamespace

from bot.handlers.settings import (\n    _store_welcome_payload,\n    _welcome_message_preview,\n    _welcome_payload_from_message,\n)


def test_extracts_replied_text_message_as_html_welcome():
    source = SimpleNamespace(
        html_caption=None,
        html_text="<b>Hello {name}</b>",
        caption=None,
        text="Hello {name}",
        photo=None,
        video=None,
    )

    assert _welcome_payload_from_message(source) == ("<b>Hello {name}</b>", None, None)


def test_extracts_photo_file_id_and_html_caption():
    photo = [SimpleNamespace(file_id="small-photo"), SimpleNamespace(file_id="large-photo")]
    source = SimpleNamespace(
        html_caption="<b>Welcome {name}</b>",
        html_text=None,
        caption="Welcome {name}",
        text=None,
        photo=photo,
        video=None,
    )

    assert _welcome_payload_from_message(source) == (
        "<b>Welcome {name}</b>",
        "photo",
        "large-photo",
    )


def test_extracts_video_file_id_and_caption():
    source = SimpleNamespace(
        html_caption="Welcome {name}",
        html_text=None,
        caption="Welcome {name}",
        text=None,
        photo=None,
        video=SimpleNamespace(file_id="video-file-id"),
    )

    assert _welcome_payload_from_message(source) == (
        "Welcome {name}",
        "video",
        "video-file-id",
    )


def test_storing_text_only_welcome_clears_previous_media():
    settings = SimpleNamespace(
        message="old",
        media_type="photo",
        media_file_id="old-photo",
        enabled=False,
    )

    _store_welcome_payload(settings, "New text only")

    assert settings.message == "New text only"
    assert settings.media_type is None
    assert settings.media_file_id is None
    assert settings.enabled is True


def test_storing_media_welcome_enables_it():
    settings = SimpleNamespace(
        message=None,
        media_type=None,
        media_file_id=None,
        enabled=False,
    )

    _store_welcome_payload(settings, "Welcome", "video", "file-123")

    assert settings.message == "Welcome"
    assert settings.media_type == "video"
    assert settings.media_file_id == "file-123"
    assert settings.enabled is True


def test_welcome_preview_handles_unclosed_custom_emoji_tag_safely():
    preview = _welcome_message_preview(
        'Hello <tg-emoji emoji-id="5368324170671202286">🙂'
    )

    assert preview == "Hello 🙂"


def test_welcome_preview_truncates_plain_text_not_html_tags():
    preview = _welcome_message_preview(
        '<b>' + ("A" * 298) + '<tg-emoji emoji-id="5368324170671202286">🙂</tg-emoji></b>',
        limit=300,
    )

    assert preview == ("A" * 298) + "🙂"
    assert "<tg-emoji" not in preview
