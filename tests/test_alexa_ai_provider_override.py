import asyncio
import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx

PACKAGE = Path("bot/services/alexa_ai_chat_package.zip")
package_path = str(PACKAGE.resolve())
if package_path not in sys.path:
    sys.path.insert(0, package_path)
import alexa_ai

PROVIDER_PATH = Path("bot/services/alexa_ai_provider_override.py")


def _provider_module():
    spec = importlib.util.spec_from_file_location("alexa_ai.providers_override_test", PROVIDER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_runtime_key_normalization_accepts_comma_lists_and_split_lists():
    from bot.services.alexa_ai_runtime import _parts, _unique

    assert _parts("first, second") == ["first", "second"]
    assert _parts(["first", "second"]) == ["first", "second"]
    assert _unique(["first", "second"], "second, third") == [
        "first", "second", "third"
    ]


def test_runtime_model_environment_overrides_settings_defaults(monkeypatch):
    from bot.services.alexa_ai_runtime import _configured_model

    monkeypatch.setenv("GROQ_MODEL", "host-groq-model")
    monkeypatch.setenv("GEMINI_MODEL", "host-gemini-model")
    assert _configured_model("GROQ_MODEL", "settings-groq-default", "fallback") == "host-groq-model"
    assert _configured_model("GEMINI_MODEL", "settings-gemini-default", "fallback") == "host-gemini-model"


def test_cloudflare_native_response_is_extracted():
    module = _provider_module()
    endpoint = module.Endpoint("cloudflare", 0, "https://cf.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["cloudflare"], timeout=1)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"success": True, "result": {"response": "Hello from Cloudflare"}}

    class FakeClient:
        async def post(self, *args, **kwargs):
            return FakeResponse()

    original_client = pool.client
    pool.client = FakeClient()
    try:
        answer = asyncio.run(pool._call(endpoint, [{"role": "user", "content": "hello"}], 100, 0.2))
        assert answer == "Hello from Cloudflare"
    finally:
        asyncio.run(original_client.aclose())


def test_openai_compatible_response_is_still_supported():
    module = _provider_module()
    endpoint = module.Endpoint("groq", 0, "https://groq.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["groq"], timeout=1)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "Hello from Groq"}}]}

    class FakeClient:
        async def post(self, *args, **kwargs):
            return FakeResponse()

    original_client = pool.client
    pool.client = FakeClient()
    try:
        assert asyncio.run(pool._call(endpoint, [], 100, 0.2)) == "Hello from Groq"
    finally:
        asyncio.run(original_client.aclose())


def test_daily_token_quota_uses_long_cooldown_not_short_stagger():
    module = _provider_module()
    endpoint = module.Endpoint("groq", 0, "https://groq.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["groq"], timeout=1)
    request = httpx.Request("POST", "https://groq.invalid/v1/chat/completions")
    response = httpx.Response(
        429,
        request=request,
        json={"error": {"message": "Rate limit reached on tokens per day (TPD)"}},
    )

    async def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("429", request=request, response=response)

    pool._call = fail
    try:
        asyncio.run(pool._try(endpoint, [], 100, 0.2))
        assert endpoint.cooldown_until == 0.0
        assert endpoint.hard is False
    finally:
        asyncio.run(pool.client.aclose())


def test_failed_key_remains_eligible_on_the_next_message():
    module = _provider_module()
    bad = module.Endpoint("cloudflare", 0, "https://cf.invalid/v1", "model", "bad", 0, {})
    good = module.Endpoint("cloudflare", 1, "https://cf.invalid/v1", "model", "good", 0, {})
    pool = module.ProviderPool([bad, good], ["cloudflare"], timeout=1)
    bad.hard = True
    bad.cooldown_until = module.time.time() + 3600
    try:
        assert pool._candidates() == [bad, good]
    finally:
        asyncio.run(pool.client.aclose())


def test_sqlite_middleware_bounds_concurrent_update_handlers(monkeypatch):
    from bot.config import settings
    from bot.middlewares.database import DatabaseMiddleware

    monkeypatch.setattr(settings, "DATABASE_URL", "sqlite+aiosqlite:///:memory:")
    active = 0
    maximum = 0

    async def fake_process(self, handler, event, data):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0.01)
        active -= 1
        return "ok"

    monkeypatch.setattr(DatabaseMiddleware, "_process", fake_process)

    async def run():
        middleware = DatabaseMiddleware()
        await asyncio.gather(*[
            middleware(None, object(), {}) for _ in range(12)
        ])

    asyncio.run(run())
    assert maximum <= 3
    assert maximum == 3


def test_compound_reset_header_is_respected():
    module = _provider_module()
    endpoint = module.Endpoint("groq", 0, "https://groq.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["groq"], timeout=1)
    response = httpx.Response(
        429,
        headers={"x-ratelimit-reset-tokens": "2h3m"},
        request=httpx.Request("POST", "https://groq.invalid/v1/chat/completions"),
    )
    try:
        assert pool._cooldown_seconds(response) == 7380
    finally:
        asyncio.run(pool.client.aclose())


def test_openai_empty_billing_quota_is_not_retried():
    module = _provider_module()
    endpoint = module.Endpoint("openai", 0, "https://openai.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["openai"], timeout=1)
    request = httpx.Request("POST", "https://openai.invalid/v1/chat/completions")
    response = httpx.Response(
        429,
        request=request,
        json={"error": {"message": "You have no credits remaining"}},
    )

    async def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("429", request=request, response=response)

    pool._call = fail
    try:
        asyncio.run(pool._try(endpoint, [], 100, 0.2))
        assert endpoint.hard is False
        assert endpoint.cooldown_until == 0.0
        assert pool._candidates() == [endpoint]
    finally:
        asyncio.run(pool.client.aclose())


def test_provider_keys_rotate_round_robin_without_changing_provider_priority():
    module = _provider_module()
    endpoints = [
        module.Endpoint("groq", i, "https://groq.invalid/v1", "model", f"groq-{i+1}", 0, {})
        for i in range(8)
    ] + [
        module.Endpoint("cloudflare", i, "https://cf.invalid/v1", "model", f"cf-{i+1}", 0, {})
        for i in range(5)
    ] + [
        module.Endpoint("gemini", i, "https://gemini.invalid/v1", "model", f"gemini-{i+1}", 0, {})
        for i in range(7)
    ]
    pool = module.ProviderPool(endpoints, ["groq", "cloudflare", "gemini"], timeout=1)
    try:
        first_keys = [pool._candidates()[0].key for _ in range(8)]
        assert first_keys == [f"groq-{i}" for i in range(1, 9)]
        ordered = pool._candidates()
        assert ordered[0].provider == "groq"
        assert ordered[8].provider == "cloudflare"
        assert ordered[13].provider == "gemini"
    finally:
        asyncio.run(pool.client.aclose())


def test_round_robin_skips_cooled_keys_and_keeps_other_keys_available():
    module = _provider_module()
    endpoints = [
        module.Endpoint("groq", i, "https://groq.invalid/v1", "model", f"key-{i+1}", 0, {})
        for i in range(3)
    ]
    pool = module.ProviderPool(endpoints, ["groq"], timeout=1)
    endpoints[1].hard = True
    try:
        first_keys = [pool._candidates()[0].key for _ in range(4)]
        assert first_keys == ["key-1", "key-2", "key-3", "key-1"]
        endpoints[1].hard = False
        endpoints[1].cooldown_until = module.time.time() + 3600
        assert len(pool._candidates()) == 3
    finally:
        asyncio.run(pool.client.aclose())



def test_retry_after_http_date_without_timezone_uses_utc_safely(monkeypatch):
    module = _provider_module()
    endpoint = module.Endpoint("groq", 0, "https://groq.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["groq"], timeout=1)
    # Pin the clock so this HTTP-date assertion is independent of CI run time.
    fixed_now = datetime(2026, 12, 15, 14, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(module.time, "time", lambda: fixed_now)
    response = httpx.Response(
        429,
        headers={"retry-after": "Tue, 15 Dec 2026 15:30:00"},
        request=httpx.Request("POST", "https://groq.invalid/v1/chat/completions"),
    )
    try:
        assert pool._cooldown_seconds(response) == 5400
    finally:
        asyncio.run(pool.client.aclose())


def test_cloudflare_daily_neuron_quota_uses_long_cooldown():
    module = _provider_module()
    endpoint = module.Endpoint("cloudflare", 0, "https://cf.invalid/v1", "model", "token", 0, {})
    pool = module.ProviderPool([endpoint], ["cloudflare"], timeout=1)
    request = httpx.Request("POST", "https://cf.invalid/v1/chat/completions")
    response = httpx.Response(
        429,
        request=request,
        json={"errors": [{"message": "you have used up your daily free allocation of 10,000 neurons"}]},
    )

    async def fail(*args, **kwargs):
        raise httpx.HTTPStatusError("429", request=request, response=response)

    pool._call = fail
    try:
        asyncio.run(pool._try(endpoint, [], 100, 0.2))
        assert endpoint.cooldown_until == 0.0
        assert endpoint.hard is False
    finally:
        asyncio.run(pool.client.aclose())
