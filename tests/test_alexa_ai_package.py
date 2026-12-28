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


def test_supplied_package_memory_keeps_latest_six_messages(tmp_path):
    _load_package()
    from alexa_ai.memory import Memory

    memory = Memory(str(tmp_path / "memory.sqlite3"), limit=6)
    try:
        for index in range(12):
            memory.add(123, "user", f"user-{index}")
            memory.add(123, "assistant", f"assistant-{index}")
        history = memory.history(123)
        assert len(history) == 6
        assert history[0]["role"] == "user"
        assert history[-1]["content"] == "assistant-11"
        assert history[0]["content"] == "user-9"
    finally:
        memory.db.close()


def test_cloudflare_tokens_are_paired_with_distinct_account_ids(monkeypatch):
    _load_package()
    from alexa_ai.providers import ProviderPool

    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_IDS", "account-one,account-two,account-three,account-four,account-five,account-six")
    monkeypatch.setenv("CLOUDFLARE_API_TOKENS", "token-one,token-two,token-three,token-four,token-five,token-six")
    monkeypatch.setenv("CLOUDFLARE_API_KEYS", "")
    monkeypatch.setenv("CLOUDFLARE_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    monkeypatch.setenv("PROVIDER_ORDER", "cloudflare")
    pool = ProviderPool.from_env()
    try:
        endpoints = pool.by_provider["cloudflare"]
        assert len(endpoints) == 6
        assert [item.key for item in endpoints] == ["token-one", "token-two", "token-three", "token-four", "token-five", "token-six"]
        assert all(f"account-{name}" in endpoint.base for name, endpoint in zip(("one", "two", "three", "four", "five", "six"), endpoints))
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
    assert "MOST IMPORTANT: answer exactly what the latest message asks" in source
    assert "samajh gayi" in source
    assert "Never dodge a direct question" in source
    assert "Do not answer these with generic English refusal text" in source
    assert "LANGUAGE AND SCRIPT ARE STRICT" in source
    assert "Latin script is mandatory" in source
    assert "Never repeat a canned English refusal on follow-up messages" in source
    assert "Use the recent conversation history to resolve short follow-ups" in source
    assert "UNDERSTANDING FIRST" in source
    assert "Do not answer from one keyword" in source
    assert "treat it as teasing/challenge, not a " in source
    assert "catalogue of services" in source
    assert "revisit" in source
    assert "your last reply" in source
    assert "Never offer a list of capabilities unless the user explicitly asks what you can do" in source
    assert "CONVERSATION CONTINUITY IS CRITICAL" in source
    assert "UNSPOKEN THOUGHTS AND FOLLOW-UPS" in source
    assert "Never pretend to know what the sender was about to say" in source
    assert "do not repeat" in source
    assert "Once the user has answered a question" in source
    assert "Treat short name-only messages in an ongoing conversation" in source
    assert "Understand nickname statements across word orders" in source
    assert "do not escalate into romantic-partner roleplay" in source
    assert "do not append another" in source
    assert "1-2 short sentences" not in source
    assert '"HISTORY_LIMIT": "6"' in source
    assert '"MAX_TOKENS": "180"' in source
    adapter = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert '_NORMAL_PROVIDER_ORDER = ("gemini", "openai", "cloudflare")' in adapter
    assert '_VIP_PROVIDER_ORDER = ("groq", "cloudflare")' in adapter
    assert all(name not in source for name in (
        "ZAI_API_KEY", "SAMBANOVA_API_KEY", "HF_TOKEN", "HUGGINGFACE_TOKEN",
        "TOGETHER_API_KEY", "TOGETHER_MODEL",
    ))
    config = Path("bot/config.py").read_text(encoding="utf-8")
    assert all(name not in config for name in (
        "ZAI_API_KEY", "SAMBANOVA_API_KEY", "SAMBANOVA_BASE_URL",
        "SAMBANOVA_MODEL", "ZAI_BASE_URL", "ZAI_MODEL",
    ))


def test_telegram_adapter_uses_supplied_package_not_legacy_provider_bridge():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    owner_source = Path("bot/handlers/owner_ai_control.py").read_text(encoding="utf-8")
    assert "get_brain" in source
    assert "alexa_brain_adapter" not in source
    assert "ai_chat_provider" not in source
    assert "get_brain().pool.chat" in owner_source

def test_gemini_eight_keys_are_loaded_and_failover_reaches_last_key(monkeypatch):
    _load_package()
    from alexa_ai.providers import ProviderPool

    keys = [f"gemini-key-{index}" for index in range(1, 9)]
    monkeypatch.setenv("GEMINI_API_KEYS", ",".join(keys[:7]))
    monkeypatch.setenv("GEMINI_API_KEY", keys[7])
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("PROVIDER_ORDER", "gemini")

    pool = ProviderPool.from_env()
    try:
        endpoints = pool.by_provider["gemini"]
        assert len(endpoints) == 8
        assert [endpoint.key for endpoint in endpoints] == keys
        assert all(endpoint.model == "gemini-3.8-flash" for endpoint in endpoints)

        attempted = []

        async def fake_try(endpoint, messages, max_tokens, temperature):
            attempted.append(endpoint.key)
            return "answer-from-key-eight" if endpoint.key == keys[-1] else None

        pool._try = fake_try
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "answer-from-key-eight"
        assert attempted == keys
    finally:
        asyncio.run(pool.client.aclose())



def test_gemini_keys_rotate_between_chat_requests_and_keep_fallback_pool():
    runtime = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    provider = Path("bot/services/alexa_ai_provider_override.py").read_text(encoding="utf-8")
    assert 'os.getenv("GEMINI_API_KEYS", "")' in runtime
    assert 'getattr(settings, f"GEMINI_API_KEY_{i}", "")' in runtime
    assert 'by_provider[provider]' in provider
    assert "Round-robin the starting credential independently per provider" in provider
    assert "self._next_key_index[provider] = (start + 1) % len(endpoints)" in provider
    assert "self.rr[provider]" not in provider


def test_telegram_chat_uses_typing_without_sending_ellipsis_placeholder():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert 'action="typing"' in source
    assert "async def _keep_typing(" in source
    assert "asyncio.sleep(4)" in source
    assert "typing_task.cancel()" in source
    assert 'message.answer("…")' not in source
    assert "brain.reply_rich(" in source
    assert "await _send_items(message, items, placeholder=placeholder)" in source


def test_runtime_collects_all_eight_groq_key_slots():
    runtime = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    config = Path("bot/config.py").read_text(encoding="utf-8")
    assert 'os.getenv("GROQ_API_KEYS", "")' in runtime
    assert 'for index in range(1, 9)' in runtime
    assert "groq_numbered" in runtime
    for index in range(1, 9):
        assert f"GROQ_API_KEY_{index}: str = \"\"" in config




def test_runtime_merges_all_eight_groq_setting_slots_into_provider_env(monkeypatch):
    import os
    from bot.config import settings
    from bot.services.alexa_ai_runtime import _configure_environment

    keys = [f"groq-runtime-key-{index}" for index in range(1, 9)]
    monkeypatch.setenv("GROQ_API_KEYS", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    for index, key in enumerate(keys, start=1):
        monkeypatch.setattr(settings, f"GROQ_API_KEY_{index}", key)

    _configure_environment()
    assert os.environ["GROQ_API_KEYS"].split(",") == keys

def test_runtime_reads_numbered_groq_keys_directly_from_process_environment(monkeypatch):
    import os
    from bot.config import settings
    from bot.services.alexa_ai_runtime import _configure_environment

    keys = [f"groq-env-key-{index}" for index in range(1, 9)]
    monkeypatch.setenv("GROQ_API_KEYS", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    for index in range(1, 9):
        monkeypatch.setenv(f"GROQ_API_KEY_{index}", keys[index - 1])
        monkeypatch.setattr(settings, f"GROQ_API_KEY_{index}", "")

    _configure_environment()
    assert os.environ["GROQ_API_KEYS"].split(",") == keys


def test_groq_eight_keys_are_loaded_and_failover_reaches_last_key(monkeypatch):
    _load_package()
    from alexa_ai.providers import ProviderPool

    keys = [f"groq-key-{index}" for index in range(1, 9)]
    monkeypatch.setenv("GROQ_API_KEYS", ",".join(keys))
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("GROQ_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("PROVIDER_ORDER", "groq")

    pool = ProviderPool.from_env()
    try:
        endpoints = pool.by_provider["groq"]
        assert len(endpoints) == 8
        assert [endpoint.key for endpoint in endpoints] == keys
        assert all(endpoint.model == "openai/gpt-oss-20b" for endpoint in endpoints)

        attempted = []

        async def fake_try(endpoint, messages, max_tokens, temperature):
            attempted.append(endpoint.key)
            return "answer-from-key-eight" if endpoint.key == keys[-1] else None

        pool._try = fake_try
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "answer-from-key-eight"
        assert attempted == keys
    finally:
        asyncio.run(pool.client.aclose())


def test_groq_keys_rotate_between_chat_requests():
    runtime = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    provider = Path("bot/services/alexa_ai_provider_override.py").read_text(encoding="utf-8")
    assert 'os.getenv("GROQ_API_KEYS", "")' in runtime
    assert 'for index in range(1, 9)' in runtime
    assert "groq_numbered" in runtime
    assert 'by_provider[provider]' in provider
    assert "Round-robin the starting credential independently per provider" in provider
    assert "self._next_key_index[provider] = (start + 1) % len(endpoints)" in provider
    assert "self.rr[provider]" not in provider


def test_provider_order_is_groq_then_cloudflare_then_gemini():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    Endpoint, ProviderPool = module.Endpoint, module.ProviderPool
    groq = [Endpoint("groq", i, "https://groq.invalid/v1", "model", f"r{i}", 0, {}) for i in range(8)]
    cloudflare = [Endpoint("cloudflare", i, f"https://cf{i}.invalid/v1", "model", f"c{i}", 0, {}) for i in range(6)]
    gemini = [Endpoint("gemini", i, "https://gemini.invalid/v1", "model", f"g{i}", 0, {}) for i in range(8)]
    pool = ProviderPool(groq + cloudflare + gemini, ["groq", "cloudflare", "gemini"], timeout=1)
    pool.deadline = 90
    attempted = []

    async def fake_try(endpoint, messages, max_tokens, temperature):
        attempted.append((endpoint.provider, endpoint.key))
        return "fallback reply" if endpoint.provider == "gemini" else None

    pool._try = fake_try
    try:
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "fallback reply"
        assert attempted == [
            *[("groq", f"r{i}") for i in range(8)],
            *[("cloudflare", f"c{i}") for i in range(6)],
            ("gemini", "g0"),
        ]
    finally:
        asyncio.run(pool.client.aclose())


def test_each_new_request_rotates_provider_sweep_starting_key():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    Endpoint, ProviderPool = module.Endpoint, module.ProviderPool
    keys = [Endpoint("groq", i, "https://groq.invalid/v1", "model", f"r{i}", 0, {}) for i in range(3)]
    pool = ProviderPool(keys, ["groq"], timeout=1)
    attempts = []

    async def fake_try(endpoint, messages, max_tokens, temperature):
        attempts.append(endpoint.key)
        return "ok" if len(attempts) in (3, 6) else None

    pool._try = fake_try
    try:
        asyncio.run(pool.chat([{"role": "user", "content": "one"}]))
        asyncio.run(pool.chat([{"role": "user", "content": "two"}]))
        assert attempts == ["r0", "r1", "r2", "r1", "r2", "r0"]
    finally:
        asyncio.run(pool.client.aclose())


def test_chat_runtime_explicitly_checks_contextual_time_meaning_and_feminine_grammar():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "CONTEXT AND MEANING" in source
    assert "10 bajne wale hain" in source
    assert "FEMININE GRAMMAR CHECK" in source
    assert "Never use masculine self-reference" in source
    assert "Do not force a follow-up question into every reply" in source
    assert "CASUAL CHAT FLOW" in source
    assert "Do not invent human hobbies" in source
    assert "Avoid malformed constructions such as 'main ko'" in source


def test_custom_emoji_is_always_added_from_the_requested_animated_pack():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "_CUSTOM_EMOJI_IDS = {" in source
    assert "def _chat_emoji_id_map() -> dict[str, list[str]]:" in source
    assert "return {emoji: list(ids) for emoji, ids in _CUSTOM_EMOJI_IDS.items()}" in source
    assert "def _custom_emoji_entities(" in source
    assert "custom_emoji_id=emoji_id" in source
    assert "def _random_pack_emoji(emoji_map=None)" in source
    assert "def _prepare_chat_text_emojis(" in source
    assert 'cleaned = cleaned[:3998].rstrip()' in source
    assert 'entities = _custom_emoji_entities(cleaned, emoji_map=mapping)' in source
    assert "async def _maybe_send_pack_sticker(message: Message, items) -> bool:" in source

def test_alexa_only_sends_owner_mapped_custom_emojis_without_unicode_fallback():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "def apply_custom_emojis(text: str, is_private: bool" in source
    assert "html.escape(raw_text, quote=False)" in source
    assert "CUSTOM_EMOJIS = {" in source
    assert "entities=emoji_entities or None" in source
    assert "parse_mode=\"HTML\"" not in source
    assert "except BadRequest:" in source
    assert "is_private=message.chat.type == ChatType.PRIVATE" in source
    assert "def _chat_emoji_id_map() -> dict[str, list[str]]:" in source
    assert "return {emoji: list(ids) for emoji, ids in _CUSTOM_EMOJI_IDS.items()}" in source


def test_group_chat_uses_thirty_five_percent_participation():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "def _is_group_greeting(text: str) -> bool:" in source
    assert "hi+|hello+|helo+|hey+|hui" in source
    assert "_GROUP_CHAT_REPLY_CHANCE = 0.35" in source
    assert "return random.random() < _GROUP_CHAT_REPLY_CHANCE" in source
    assert "def _should_reply_to_group_message(" in source
    assert "brain.maybe_chime(" not in source
    assert "brain.reply_rich(" in source


def test_full_primary_key_chain_fits_within_reply_deadline(monkeypatch):
    _load_package()
    from alexa_ai.providers import Endpoint, ProviderPool

    endpoints = [
        *[Endpoint("groq", i, "https://groq.invalid/v1", "model", f"g{i}", 0, {}) for i in range(8)],
        *[Endpoint("cloudflare", i, "https://cf.invalid/v1", "model", f"c{i}", 0, {}) for i in range(6)],
        *[Endpoint("gemini", i, "https://gemini.invalid/v1", "model", f"m{i}", 0, {}) for i in range(8)],
    ]
    pool = ProviderPool(endpoints, ["groq", "cloudflare", "gemini"], timeout=10)
    pool.deadline = 240
    clock = [1000.0]
    monkeypatch.setattr("alexa_ai.providers.time.time", lambda: clock[0])
    attempted = []

    async def fake_try(endpoint, messages, max_tokens, temperature):
        attempted.append((endpoint.provider, endpoint.key))
        clock[0] += 9.0  # simulate a slow request just below the 10s request timeout
        return "answer-from-last-key" if endpoint.key == "m7" else None

    pool._try = fake_try
    try:
        answer = asyncio.run(pool.chat([{"role": "user", "content": "hello"}]))
        assert answer == "answer-from-last-key"
        assert len(attempted) == 22
        assert attempted[:8] == [("groq", f"g{i}") for i in range(8)]
        assert attempted[8:14] == [("cloudflare", f"c{i}") for i in range(6)]
        assert attempted[14:] == [("gemini", f"m{i}") for i in range(8)]
    finally:
        asyncio.run(pool.client.aclose())


def test_runtime_gives_full_primary_chain_a_bounded_reply_budget():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    provider = Path("bot/services/alexa_ai_provider_override.py").read_text(encoding="utf-8")
    assert '"REQUEST_TIMEOUT": "10"' in source
    assert '"REPLY_DEADLINE": "240"' in source
    assert 'os.getenv("REPLY_DEADLINE", "240")' in provider



def test_provider_key_is_retried_on_next_message_without_cooldown(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    first = module.Endpoint("groq", 0, "https://groq.invalid/v1", "model", "key-1", 0, {})
    second = module.Endpoint("groq", 1, "https://groq.invalid/v1", "model", "key-2", 0, {})
    pool = module.ProviderPool([first, second], ["groq"], timeout=1)
    attempted = []
    failures_remaining = [1]

    async def fake_call(endpoint, messages, max_tokens, temperature):
        attempted.append(endpoint.key)
        if endpoint is first and failures_remaining[0]:
            failures_remaining[0] -= 1
            return ""
        return "answer"

    pool._call = fake_call
    try:
        assert asyncio.run(pool.chat([{"role": "user", "content": "hello"}])) == "answer"
        assert attempted == ["key-1", "key-2"]
        assert first.cooldown_until == 0.0
        attempted.clear()

        pool._next_key_index["groq"] = 0
        assert asyncio.run(pool.chat([{"role": "user", "content": "again"}])) == "answer"
        assert attempted == ["key-1"]
        assert first.cooldown_until == 0.0
    finally:
        asyncio.run(pool.client.aclose())


def test_local_greetings_use_actual_mumbai_time_without_blind_echo():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from bot.handlers.ai_chat import _local_greeting_reply

    morning = datetime(2026, 12, 14, 9, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    night = datetime(2026, 12, 14, 22, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    assert "subah" in _local_greeting_reply("good night", now=morning).casefold()
    assert _local_greeting_reply("good night", now=night).startswith("Good night")
    assert _local_greeting_reply("good morning", now=night) != "Good morning! Aaj ka din acha guzre 🌸"



def test_failed_provider_keys_remain_in_round_robin_rotation(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "alexa_ai.providers", Path("bot/services/alexa_ai_provider_override.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["alexa_ai.providers"] = module
    spec.loader.exec_module(module)

    keys = [
        module.Endpoint("groq", index, "https://groq.invalid/v1", "model", f"key-{index+1}", 0, {})
        for index in range(3)
    ]
    pool = module.ProviderPool(keys, ["groq"], timeout=1)
    attempted = []

    async def first_call(endpoint, messages, max_tokens, temperature):
        attempted.append(endpoint.key)
        return "" if endpoint is keys[0] else "recovered"

    pool._call = first_call
    try:
        assert asyncio.run(pool.chat([{"role": "user", "content": "first"}])) == "recovered"
        assert attempted == ["key-1", "key-2"]
        assert all(key.cooldown_until == 0.0 and key.hard is False for key in keys)

        attempted.clear()
        assert asyncio.run(pool.chat([{"role": "user", "content": "second"}])) == "recovered"
        assert attempted == ["key-2"]
        assert all(key.cooldown_until == 0.0 and key.hard is False for key in keys)

        pool._next_key_index["groq"] = 0
        attempted.clear()
        async def recovered_first(endpoint, messages, max_tokens, temperature):
            attempted.append(endpoint.key)
            return "recovered"
        pool._call = recovered_first
        assert asyncio.run(pool.chat([{"role": "user", "content": "third"}])) == "recovered"
        assert attempted == ["key-1"]
    finally:
        asyncio.run(pool.client.aclose())


def test_animated_emoji_pack_empty_response_is_retried_and_ids_are_loaded(monkeypatch):
    from types import SimpleNamespace
    import bot.handlers.ai_chat as chat

    clock = [100.0]
    calls = []
    async def get_sticker_set(name):
        calls.append(name)
        if len(calls) == 1:
            return SimpleNamespace(stickers=[])
        return SimpleNamespace(stickers=[
            SimpleNamespace(
                emoji="✨", custom_emoji_id="animated-id-1",
                is_animated=True, is_video=False,
            ),
            SimpleNamespace(
                emoji="🌸", custom_emoji_id="static-id",
                is_animated=False, is_video=False,
            ),
        ])

    bot = SimpleNamespace(get_sticker_set=get_sticker_set)
    monkeypatch.setattr(chat.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(chat, "_EMOJI_PACK_LOADED", False)
    monkeypatch.setattr(chat, "_EMOJI_PACK_LAST_ATTEMPT", 0.0)
    monkeypatch.setattr(chat, "_EMOJI_PACK_CUSTOM_IDS", {})
    monkeypatch.setattr(chat, "_STICKER_PACK_LOADED", True)

    asyncio.run(chat._load_reaction_packs(bot))
    assert chat._EMOJI_PACK_LOADED is False
    assert chat._EMOJI_PACK_CUSTOM_IDS == {}

    # The retry throttle prevents repeated API calls inside the cooldown.
    clock[0] = 120.0
    asyncio.run(chat._load_reaction_packs(bot))
    assert len(calls) == 1

    clock[0] = 161.0
    asyncio.run(chat._load_reaction_packs(bot))
    assert chat._EMOJI_PACK_LOADED is True
    assert chat._EMOJI_PACK_CUSTOM_IDS == {"✨": ["animated-id-1"]}
    assert len(calls) == 2


def test_normal_chat_text_gets_one_mood_matched_custom_emoji_entity(monkeypatch):
    from types import SimpleNamespace
    import bot.handlers.ai_chat as chat

    sent = {}
    async def reply(text, **kwargs):
        sent["text"] = text
        sent.update(kwargs)

    message = SimpleNamespace(
        bot=SimpleNamespace(),
        chat=SimpleNamespace(id=123, type=chat.ChatType.PRIVATE),
        message_id=456,
        text="hello",
        reply=reply,
    )
    monkeypatch.setattr(chat, "_EMOJI_PACK_LOADED", True)
    monkeypatch.setattr(chat, "_STICKER_PACK_LOADED", True)

    item = SimpleNamespace(kind="text", value="Hello there 😍 and 🥰!")
    asyncio.run(chat._send_items(message, [item]))

    assert sent["text"].startswith("Hello there and!")
    assert len(sent["entities"]) == 1
    assert sent["entities"][0].type == "custom_emoji"
    assert sent["entities"][0].custom_emoji_id in {
        "5431534123489456787", "5431864183136217360", "5431730863056382465"
    }
    assert "parse_mode" not in sent

def test_custom_emoji_processor_escapes_html_limits_replacements_and_rotates_per_chat():
    import bot.handlers.ai_chat as chat

    first = chat.apply_custom_emojis("<hello & hi> 🥰 🥰 🥰", True, 7001)
    second = chat.apply_custom_emojis("🥰", True, 7001)
    other_chat = chat.apply_custom_emojis("🥰", True, 7002)
    assert "&lt;hello &amp; hi&gt;" in first
    assert first.count("<tg-emoji ") == 2
    assert 'emoji-id="5431864183136217360"' in first
    assert 'emoji-id="5431730863056382465"' in first
    assert 'emoji-id="5431864183136217360"' in second
    assert 'emoji-id="5431864183136217360"' in other_chat
    assert "<tg-emoji" not in chat.apply_custom_emojis("Group 😂", False, 7001)
    assert "Group 😂" in chat.apply_custom_emojis("Group 😂", False, 7001)


def test_mood_emoji_prefers_alexas_reply_and_uses_user_message_as_fallback():
    import bot.handlers.ai_chat as chat

    mapping = {
        "😆": ["funny-id"],
        "😔": ["sad-id"],
        "🌸": ["greeting-id"],
    }
    assert chat._mood_custom_emoji("That was hilarious 😂", "hello", mapping) == "😆"
    assert chat._mood_custom_emoji("Hello there", "hello", mapping) == "🌸"
    assert chat._mood_custom_emoji("The database migration completed.", "", mapping) is None


def test_mood_emoji_does_not_force_random_emojis_for_neutral_replies():
    import bot.handlers.ai_chat as chat

    assert chat._mood_custom_emoji(
        "The database migration completed.",
        "Please check the latest commit.",
        {"🌸": ["animated-id"]},
    ) is None


def test_chat_emoji_ids_are_available_without_pack_lookup():
    import bot.handlers.ai_chat as chat

    # The owner supplied these Telegram IDs directly; chat must not depend on
    # get_sticker_set succeeding before it can create custom_emoji entities.
    assert chat._chat_emoji_id_map() == chat._CUSTOM_EMOJI_IDS
    assert "5433660888215221686" in chat._chat_emoji_id_map()["😛"]
    assert "5431811449527757792" in chat._chat_emoji_id_map()["☺️"]
    entities = chat._custom_emoji_entities("Hello 🦕", emoji_map=chat._chat_emoji_id_map())
    assert len(entities) == 1
    assert entities[0].custom_emoji_id == "5429213136047597208"



def test_silent_group_chat_never_sends_an_ellipsis_placeholder():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    handler_start = source.index("async def alexa_ai_chat(")
    handler = source[handler_start:]
    group_start = handler.index("if is_group and not direct:")
    direct_start = handler.index("else:\n                clean = _clean_direct_text", group_start)
    group_path = handler[group_start:direct_start]

    # A silent 30% group turn must finish with no visible placeholder or typing task.
    assert (
        "if _message_is_addressed_to_another_member(message, text):\n"
        "            return"
    ) in group_path
    assert (
        "if not _should_reply_to_group_message(message.chat.id, user.id, text):\n"
        "            return"
    ) in group_path
    assert "message.answer(" not in group_path
    assert 'message.answer("…")' not in handler
    assert "placeholder = None" in handler


def test_runtime_merges_sixth_cloudflare_pair_and_eighth_gemini_key(monkeypatch):
    import os
    from bot.config import settings
    from bot.services.alexa_ai_runtime import _configure_environment

    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_IDS", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKENS", "")
    accounts = [f"cf-account-{index}" for index in range(1, 7)]
    tokens = [f"cf-token-{index}" for index in range(1, 7)]
    for suffix, account, token in zip(("", "_2", "_3", "_4", "_5", "_6"), accounts, tokens):
        monkeypatch.setattr(settings, f"CLOUDFLARE_ACCOUNT_ID{suffix}", account)
        monkeypatch.setattr(settings, f"CLOUDFLARE_API_TOKEN{suffix}", token)

    gemini_keys = [f"gemini-runtime-key-{index}" for index in range(1, 9)]
    monkeypatch.setenv("GEMINI_API_KEYS", ",".join(gemini_keys[:6]))
    monkeypatch.setenv("GEMINI_API_KEY", gemini_keys[6])
    monkeypatch.setenv("GEMINI_API_KEY_1", gemini_keys[7])
    monkeypatch.setattr(settings, "GEMINI_API_KEYS", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY_1", "")

    _configure_environment()
    assert os.environ["CLOUDFLARE_ACCOUNT_IDS"].split(",") == accounts
    assert os.environ["CLOUDFLARE_API_TOKENS"].split(",") == tokens
    assert os.environ["GEMINI_API_KEYS"].split(",") == gemini_keys
