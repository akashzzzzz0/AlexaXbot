import sys
import zipfile
from pathlib import Path

PACKAGE = Path("bot/services/alexa_ai_chat_package.zip")


def test_supplied_package_contains_all_expected_modules():
    assert PACKAGE.is_file()
    with zipfile.ZipFile(PACKAGE) as archive:
        names = set(archive.namelist())
    expected = {
        "alexa_ai/__init__.py", "alexa_ai/brain.py", "alexa_ai/config.py",
        "alexa_ai/emotion.py", "alexa_ai/memory.py", "alexa_ai/persona.py",
        "alexa_ai/providers.py", "alexa_ai/stickers.py",
    }
    assert expected <= names


def test_supplied_package_memory_keeps_latest_twenty_messages(tmp_path):
    package_path = str(PACKAGE.resolve())
    if package_path not in sys.path:
        sys.path.insert(0, package_path)
    from alexa_ai.memory import Memory

    memory = Memory(str(tmp_path / "memory.sqlite3"), limit=20)
    try:
        for index in range(12):
            memory.add(123, "user", f"user-{index}")
            memory.add(123, "assistant", f"assistant-{index}")
        history = memory.history(123)
        assert len(history) == 20
        assert history[0]["role"] == "user"
        assert history[-1]["content"] == "assistant-11"
        assert history[0]["content"] == "user-2"
    finally:
        memory.db.close()


def test_telegram_adapter_uses_supplied_package_not_legacy_provider_bridge():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "get_brain" in source
    assert "alexa_brain_adapter" not in source
    assert "ai_chat_provider" not in source
