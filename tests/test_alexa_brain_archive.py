import base64
import io
import zipfile
from pathlib import Path


def test_replacement_alexa_brain_archive_is_complete_and_compilable():
    root = Path(__file__).resolve().parents[1]
    part_names = [
        "alexa_ai_chat_package.part1.b64",
        "alexa_ai_chat_package.part1b.b64",
        "alexa_ai_chat_package.part2.b64",
        "alexa_ai_chat_package.part3.b64",
        "alexa_ai_chat_package.part4.b64",
    ]
    encoded = "".join((root / name).read_text(encoding="ascii").strip() for name in part_names)
    archive_bytes = base64.b64decode(encoded, validate=True)

    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        expected = {
            "alexa_ai/__init__.py",
            "alexa_ai/brain.py",
            "alexa_ai/config.py",
            "alexa_ai/emotion.py",
            "alexa_ai/memory.py",
            "alexa_ai/persona.py",
            "alexa_ai/providers.py",
            "alexa_ai/stickers.py",
        }
        assert expected.issubset(names)

        sources = {name: archive.read(name).decode("utf-8") for name in expected}
        for name, source in sources.items():
            compile(source, name, "exec")

    assert "history_override" in sources["alexa_ai/brain.py"]
    assert 'os.getenv("ROMANCE", "off")' in sources["alexa_ai/brain.py"]
    assert "Mumbai" in sources["alexa_ai/persona.py"]
    assert "DEFAULT_ORDER = \"cloudflare,gemini,groq,openai" in sources["alexa_ai/config.py"]
