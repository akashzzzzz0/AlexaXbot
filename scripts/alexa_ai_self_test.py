"""Run Alexa's real conversation brain outside the production bot process.

This is an AI-engine behaviour smoke test, not a Telegram end-to-end test:
it calls the same get_brain().reply_rich() path used by the chat handler.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CASES = [
    ("greeting", "Hey Alexa, kya haal hai?"),
    ("direct_question", "Tum Mumbai se ho na?"),
    ("language_understanding", "kal ka plan cancel ho gya yaar, ab kya karun?"),
    ("follow_up", "Aur agar woh mana kar de toh?"),
    ("english", "Can you explain why the sky looks blue in simple words?"),
    ("context_follow_up", "Make that explanation even shorter."),
]


def item_text(items) -> str:
    parts = []
    for item in items or []:
        value = getattr(item, "value", "")
        if value:
            parts.append(str(value))
    return " ".join(parts).strip()


async def main() -> int:
    groq_configured = any(os.getenv(key) for key in (
        "GROQ_API_KEY", "GROQ_API_KEYS",
        *(f"GROQ_API_KEY_{i}" for i in range(1, 9)),
    ))
    gemini_configured = any(os.getenv(key) for key in (
        "GEMINI_API_KEY", "GEMINI_API_KEYS",
        *(f"GEMINI_API_KEY_{i}" for i in range(1, 9)),
    ))
    cloudflare_configured = any(
        os.getenv(f"CLOUDFLARE_ACCOUNT_ID{suffix}")
        and os.getenv(f"CLOUDFLARE_API_TOKEN{suffix}")
        for suffix in ("", "_2", "_3", "_4", "_5")
    )
    other_provider_configured = any(os.getenv(key) for key in (
        "OPENAI_API_KEY", "OPENROUTER_API_KEY", "OLLAMA_API_KEY",
    ))
    configured = (
        groq_configured or gemini_configured
        or cloudflare_configured or other_provider_configured
    )
    # Use an ephemeral DB on the GitHub runner; never read/write FadeHost data.
    temp_dir = tempfile.TemporaryDirectory(prefix="alexa-ai-self-test-")
    os.environ["ALEXA_AI_DB_PATH"] = str(Path(temp_dir.name) / "test-memory.sqlite3")

    from bot.services.alexa_ai_runtime import get_brain

    brain = get_brain()
    if not configured:
        print("PASS: Alexa AI runtime and bundled chat package imported successfully.")
        print("SKIP: no provider API secrets are configured in GitHub Actions, so live AI replies were not requested.")
        temp_dir.cleanup()
        return 0
    transcript = []
    failures = []
    # Synthetic IDs isolate the test conversation from every real Telegram chat.
    chat_id = -9000000000001
    user_id = 9000000000001
    for name, prompt in CASES:
        try:
            items = await brain.reply_rich(
                chat_id, user_id, "Alexa Test User", prompt, is_group=False
            )
            answer = item_text(items)
            record = {"case": name, "prompt": prompt, "reply": answer}
            transcript.append(record)
            print(json.dumps(record, ensure_ascii=False))
            if not answer:
                failures.append(f"{name}: empty reply")
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}: {exc}")
            print(json.dumps({"case": name, "error": str(exc)}, ensure_ascii=False))

    output = Path(os.getenv("GITHUB_WORKSPACE", ".")) / "alexa-ai-test-transcript.json"
    output.write_text(json.dumps(transcript, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_dir.cleanup()
    if failures:
        print("FAILURES:")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print(f"PASS: {len(CASES)} AI conversation smoke cases returned non-empty replies.")
    print("Note: non-empty replies are an automated smoke check; semantic quality needs human review.")
    print("This does not simulate Telegram updates or test Telegram delivery.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
