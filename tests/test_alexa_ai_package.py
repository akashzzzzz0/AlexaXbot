import asyncio
import sys
import zipfile
from pathlib import Path

PACKAGE = Path("bot/services/alexa_ai_chat_package.zip")


def _load_package():
    package_path = str(PACKAGE.resolve())
    if package_path not in sys.path:
        sys.path.insert(0, package_path)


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
    _load_package()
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


def test_cloudflare_tokens_are_paired_with_distinct_account_ids(monkeypatch):
    _load_package()
    from alexa_ai.providers import ProviderPool

    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_IDS", "account-one,account-two,account-three,account-four,account-five")
    monkeypatch.setenv("CLOUDFLARE_API_TOKENS", "token-one,token-two,token-three,token-four,token-five")
    monkeypatch.setenv("CLOUDFLARE_API_KEYS", "")
    monkeypatch.setenv("CLOUDFLARE_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    monkeypatch.setenv("PROVIDER_ORDER", "cloudflare")
    pool = ProviderPool.from_env()
    try:
        endpoints = pool.by_provider["cloudflare"]
        assert len(endpoints) == 5
        assert [item.key for item in endpoints] == ["token-one", "token-two", "token-three", "token-four", "token-five"]
        assert all(f"account-{name}" in endpoint.base for name, endpoint in zip(("one", "two", "three", "four", "five"), endpoints))
    finally:
        asyncio.run(pool.client.aclose())


def test_provider_pool_falls_back_to_next_provider():
    _load_package()
    from alexa_ai.providers import Endpoint, ProviderPool

    pool = ProviderPool(
        [
            Endpoint("groq", 0, "https://groq.invalid/v1", "model", "key", 0, {}),
            Endpoint("openai", 0, "https://openai.invalid/v1", "model", "key", 0, {}),
        ],
        ["groq", "openai"],
        timeout=1,
    )

    async def fake_try(endpoint, messages, max_tokens, temperature):
        return None if endpoint.provider == "groq" else "fallback-answer"

    pool._try = fake_try
    try:
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "fallback-answer"
    finally:
        asyncio.run(pool.client.aclose())


def test_chat_runtime_contains_natural_concise_persona_and_preserves_provider_priority():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "Never say or imply" in source
    assert "physical body" in source
    assert "1-2 short sentences" in source
    assert '"HISTORY_LIMIT": "20"' in source
    assert '"MAX_TOKENS": "220"' in source
    assert '"PROVIDER_ORDER": "gemini,groq,cloudflare,' in source


def test_telegram_adapter_uses_supplied_package_not_legacy_provider_bridge():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    owner_source = Path("bot/handlers/owner_ai_control.py").read_text(encoding="utf-8")
    assert "get_brain" in source
    assert "alexa_brain_adapter" not in source
    assert "ai_chat_provider" not in source
    assert "get_brain().pool.chat" in owner_source

def test_telegram_chat_shows_placeholder_then_edits_it_with_reply():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert 'placeholder = await message.answer("…")' in source
    assert "placeholder.edit_text(item.value[:4000])" in source
    assert "await placeholder.delete()" in source

def test_provider_override_rotates_one_key_per_provider_and_keeps_fallback_order():
    import importlib.util

    _load_package()
    override_path = Path("bot/services/alexa_ai_provider_override.py")
    spec = importlib.util.spec_from_file_location("alexa_ai.providers", override_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    Endpoint, ProviderPool = module.Endpoint, module.ProviderPool
    endpoints = [
        Endpoint("gemini", i, "https://gemini.invalid/v1", "model", f"g{i}", 0, {})
        for i in range(7)
    ] + [
        Endpoint("groq", i, "https://groq.invalid/v1", "model", f"r{i}", 0, {})
        for i in range(3)
    ] + [
        Endpoint("cloudflare", i, f"https://cf{i}.invalid/v1", "model", f"c{i}", 0, {})
        for i in range(5)
    ]
    pool = ProviderPool(endpoints, ["gemini", "groq", "cloudflare"], timeout=1)
    try:
        first = pool._candidates()
        second = pool._candidates()
        assert [(item.provider, item.key) for item in first] == [
            ("gemini", "g0"), ("groq", "r0"), ("cloudflare", "c0")
        ]
        assert [(item.provider, item.key) for item in second] == [
            ("gemini", "g1"), ("groq", "r1"), ("cloudflare", "c1")
        ]
    finally:
        asyncio.run(pool.client.aclose())


def test_provider_override_falls_through_without_exhausting_all_gemini_keys():
    import importlib.util

    _load_package()
    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    Endpoint, ProviderPool = module.Endpoint, module.ProviderPool
    endpoints = [
        Endpoint("gemini", i, "https://gemini.invalid/v1", "model", f"g{i}", 0, {})
        for i in range(7)
    ] + [
        Endpoint("groq", 0, "https://groq.invalid/v1", "model", "r0", 0, {}),
        Endpoint("cloudflare", 0, "https://cf.invalid/v1", "model", "c0", 0, {}),
    ]
    pool = ProviderPool(endpoints, ["gemini", "groq", "cloudflare"], timeout=1)
    attempted = []

    async def fake_try(endpoint, messages, max_tokens, temperature):
        attempted.append((endpoint.provider, endpoint.key))
        return "working reply" if endpoint.provider == "cloudflare" else None

    pool._try = fake_try
    try:
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "working reply"
        assert attempted == [
            *(("gemini", f"g{i}") for i in range(7)),
            ("groq", "r0"),
            ("cloudflare", "c0"),
        ]
    finally:
        asyncio.run(pool.client.aclose())


def test_all_configured_provider_keys_are_loaded_and_rotated(monkeypatch):
    import importlib.util

    _load_package()
    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    gemini = [f"gemini-{i}" for i in range(1, 8)]
    groq = [f"groq-{i}" for i in range(1, 4)]
    cloudflare = [f"cf-token-{i}" for i in range(1, 6)]
    accounts = [f"cf-account-{i}" for i in range(1, 6)]
    monkeypatch.setenv("GEMINI_API_KEYS", ",".join(gemini[:6]))
    monkeypatch.setenv("GEMINI_API_KEY", gemini[6])
    monkeypatch.setenv("GROQ_API_KEYS", ",".join(groq))
    monkeypatch.setenv("CLOUDFLARE_API_TOKENS", ",".join(cloudflare))
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_IDS", ",".join(accounts))
    monkeypatch.setenv("PROVIDER_ORDER", "gemini,groq,cloudflare")

    pool = module.ProviderPool.from_env()
    try:
        assert [e.key for e in pool.by_provider["gemini"]] == gemini
        assert [e.key for e in pool.by_provider["groq"]] == groq
        assert [e.key for e in pool.by_provider["cloudflare"]] == cloudflare
        assert len(pool._candidates()) == 3
        next_round = pool._candidates()
        assert [e.key for e in next_round] == [gemini[1], groq[1], cloudflare[1]]
    finally:
        asyncio.run(pool.client.aclose())
