import asyncio

from pathlib import Path
import sys

PACKAGE = Path("bot/services/alexa_ai_chat_package.zip")


def _load_package():
    package_path = str(PACKAGE.resolve())
    if package_path not in sys.path:
        sys.path.insert(0, package_path)


def test_mock_conversation_flow_keeps_replies_short_and_contextual():
    """Exercise the package chat request path with a deterministic mock provider."""
    _load_package()
    from alexa_ai.providers import Endpoint, ProviderPool

    pool = ProviderPool(
        [Endpoint("groq", 0, "https://mock.invalid/v1", "mock-model", "mock-key", 0, {})],
        ["groq"],
        timeout=1,
    )
    turns = [
        ("Hello baby", "Hellooo 😂 kya haal hai?"),
        ("Kya kar rahi ho?", "Kuch khaas nahi, tum batao?"),
        ("Tum samajh nahi rahi", "Achha, sorry—ab seedha jawab deti hoon."),
    ]
    history = []

    async def fake_try(endpoint, messages, max_tokens, temperature):
        latest = messages[-1]["content"]
        expected = dict(turns)[latest]
        # The provider receives the preceding conversation, not just the latest text.
        assert len(messages) == len(history) + 1
        return expected

    pool._try = fake_try
    try:
        for user_text, expected_reply in turns:
            history.append({"role": "user", "content": user_text})
            reply = asyncio.run(pool.chat(history))
            assert reply == expected_reply
            assert len(reply.split()) < 12
            history.append({"role": "assistant", "content": reply})
        assert len(history) == 6
        assert history[-1]["content"] == turns[-1][1]
    finally:
        asyncio.run(pool.client.aclose())
