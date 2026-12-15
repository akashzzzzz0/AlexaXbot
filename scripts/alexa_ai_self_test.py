"""Run Alexa's real conversation brain outside the production bot process.

This is an AI-engine behaviour smoke test, not a Telegram end-to-end test:
it calls the same get_brain().reply_rich() path used by the chat handler.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from bot.services.alexa_ai_runtime import get_brain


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
    configured = any(os.getenv(key) for key in (
        "GROQ_API_KEY", "GROQ_API_KEYS", "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_API_TOKENS", "GEMINI_API_KEY", "GEMINI_API_KEYS",
        "OPENAI_API_KEY", "OPENROUTER_API_KEY",
    ))
    if not configured:
        print("BLOCKED: no AI provider secrets configured for this workflow.")
        return 2

    brain = get_brain()
    transcript = []
    failures = []
    # Stable synthetic IDs keep the test conversation together without touching
    # any production chat/user IDs or production database rows.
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
    if failures:
        print("FAILURES:")
        for failure in failures:
            print(f"- {failure}")
        return 1
    print(f"PASS: {len(CASES)} AI conversation smoke cases returned non-empty replies.")
    print("Note: semantic quality still needs human review; this does not simulate Telegram updates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
