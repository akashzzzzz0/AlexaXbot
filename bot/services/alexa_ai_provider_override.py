import datetime
import email.utils
import logging
from contextvars import ContextVar
import os
import re
import time
from datetime import datetime, timezone, timedelta

import httpx

from .config import DEFAULT_ORDER, PROVIDERS, get_keys

log = logging.getLogger("alexa.providers")
_THINK = re.compile(r"<think>.*?(?:</think>|\Z)", re.S | re.I)
_GROQ_REFUSAL_PATTERNS = (
    re.compile(r"i['’]?m sorry[,! ]+but i (?:cannot|can['’]?t) help with that(?: request)?[.! ]*", re.I),
    re.compile(r"i (?:cannot|can['’]?t) assist with that(?: request)?[.! ]*", re.I),
    re.compile(r"i['’]?m unable to help with that(?: request)?[.! ]*", re.I),
)
_GROQ_SAFE_REDIRECT = "Haha, us topic ko side pe rakhte hain—kuch aur interesting baat karte hain."


def _sanitize_groq_refusal(provider, answer):
    """Replace generic Groq refusals before they can enter conversation history."""
    if provider == "groq" and any(pattern.search(answer or "") for pattern in _GROQ_REFUSAL_PATTERNS):
        return _GROQ_SAFE_REDIRECT
    return answer


MAX_REPLY_TOKENS = 180
MAX_HISTORY_MESSAGES = 6
_REQUEST_PROFILE = ContextVar("alexa_provider_request_profile", default=None)


def set_request_profile(provider_order=None, system_prompt=None):
    """Set provider routing and optional system prompt for this async request only."""
    return _REQUEST_PROFILE.set({
        "provider_order": tuple(provider_order) if provider_order else None,
        "system_prompt": system_prompt,
    })


def reset_request_profile(token):
    """Restore the previous async request profile."""
    _REQUEST_PROFILE.reset(token)


def _compact_messages(messages, system_prompt=None):
    """Keep system instructions and only the latest conversational turns."""
    if not isinstance(messages, list):
        return messages
    system_messages = [
        message for message in messages
        if isinstance(message, dict) and message.get("role") == "system"
    ]
    conversation = [
        message for message in messages
        if isinstance(message, dict) and message.get("role") != "system"
    ]
    if isinstance(system_prompt, str) and system_prompt.strip():
        system_messages = [{"role": "system", "content": system_prompt.strip()}]
    return system_messages + conversation[-MAX_HISTORY_MESSAGES:]


class Endpoint:
    def __init__(self, provider, idx, base, model, key, min_tokens, extra):
        self.provider, self.idx, self.base, self.model = provider, idx, base.rstrip("/"), model
        self.key, self.min_tokens, self.extra = key, min_tokens, extra
        self.cooldown_until = 0.0
        self.hard = False

    @property
    def label(self):
        return f"{self.provider}#{self.idx + 1}"


class ProviderPool:
    """Round-robin credentials with immediate fallback and no timed key cooldowns."""

    def __init__(self, endpoints, order, timeout=25):
        self.deadline = float(os.getenv("REPLY_DEADLINE", "240"))
        self.by_provider = {}
        for ep in endpoints:
            self.by_provider.setdefault(ep.provider, []).append(ep)
        self.order = [p for p in order if p in self.by_provider]
        self.client = httpx.AsyncClient(timeout=timeout)
        # Prevent simultaneous requests from racing the same failing credential.
        import asyncio
        self._key_locks = {id(ep): asyncio.Lock() for ep in endpoints}
        # Advance the first key used per provider on every chat request. This
        # spreads successful traffic across independent credentials while
        # retaining provider priority and per-key fallback.
        self._next_key_index = {name: 0 for name in self.by_provider}

    @classmethod
    def from_env(cls):
        eps = []
        for name, (base, model, min_tok, extra) in PROVIDERS.items():
            base = os.getenv(f"{name.upper()}_BASE_URL", base)
            model = os.getenv(f"{name.upper()}_MODEL", model)
            keys = get_keys(name)
            if name == "cloudflare":
                # The runtime keeps account-matched Cloudflare credentials in this
                # dedicated variable; include it explicitly in provider discovery.
                token_keys = [
                    token.strip()
                    for token in os.getenv("CLOUDFLARE_API_TOKENS", "").split(",")
                    if token.strip()
                ]
                if token_keys:
                    keys = token_keys
            if name == "ollama" and not keys and os.getenv("OLLAMA_BASE_URL"):
                keys = [""]
            accounts = [
                a.strip()
                for a in os.getenv(
                    "CLOUDFLARE_ACCOUNT_IDS", os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
                ).split(",")
                if a.strip()
            ]
            for i, key in enumerate(keys):
                endpoint_base = base
                if name == "cloudflare":
                    if i >= len(accounts):
                        log.error("cloudflare token #%d has no paired account ID; skipping", i + 1)
                        continue
                    endpoint_base = base.replace("{account}", accounts[i])
                eps.append(Endpoint(name, i, endpoint_base, model, key, min_tok, extra))
        order = [
            item.strip().lower()
            for item in os.getenv("PROVIDER_ORDER", DEFAULT_ORDER).split(",")
            if item.strip()
        ]
        pool = cls(eps, order, float(os.getenv("REQUEST_TIMEOUT", "25")))
        log.info("AI provider order: %s", " -> ".join(pool.order))
        log.info("AI keys loaded: %s", {provider: len(items) for provider, items in pool.by_provider.items()})
        return pool

    def _candidates(self, provider_order=None):
        candidates = []
        # Keep independent round-robin cursors while limiting providers per request.
        active_order = [p for p in (provider_order or self.order) if p in self.by_provider]
        for provider in active_order:
            endpoints = self.by_provider[provider]
            if not endpoints:
                continue

            # Round-robin the starting credential independently per provider.
            # Every eligible key remains in the fallback sweep, but the first
            # successful key changes between requests instead of pinning all
            # normal traffic to key #1.
            start = self._next_key_index.get(provider, 0) % len(endpoints)
            self._next_key_index[provider] = (start + 1) % len(endpoints)
            rotated = endpoints[start:] + endpoints[:start]
            # Never suppress a configured key after a previous failure.
            # Every new chat request gets a fresh round-robin sweep.
            candidates.extend(rotated)
        return candidates

    async def chat(self, messages, max_tokens=250, temperature=0.9):
        deadline = time.time() + self.deadline
        profile = _REQUEST_PROFILE.get() or {}
        messages = _compact_messages(messages, profile.get("system_prompt"))
        max_tokens = min(max(int(max_tokens), 1), MAX_REPLY_TOKENS)
        for endpoint in self._candidates(profile.get("provider_order")):
            if time.time() > deadline:
                return None
            answer = await self._try(endpoint, messages, max_tokens, temperature)
            if answer:
                return answer
        return None

    @staticmethod
    def _cooldown_seconds(response):
        """Use provider reset metadata; use a bounded temporary fallback if absent."""
        now = time.time()
        headers = response.headers
        value = headers.get("retry-after-ms")
        if value:
            try:
                return max(1.0, float(value) / 1000.0)
            except (TypeError, ValueError):
                pass
        value = headers.get("retry-after")
        if value:
            try:
                return max(1.0, float(value))
            except (TypeError, ValueError):
                try:
                    reset_at = email.utils.parsedate_to_datetime(value)
                    if reset_at.tzinfo is None:
                        reset_at = reset_at.replace(tzinfo=timezone.utc)
                    return max(1.0, reset_at.timestamp() - now)
                except (TypeError, ValueError, OverflowError):
                    pass
        for header in (
            "x-ratelimit-reset",
            "x-ratelimit-reset-requests",
            "x-ratelimit-reset-tokens",
            "ratelimit-reset",
        ):
            value = headers.get(header)
            if not value:
                continue
            try:
                reset = float(value)
                return max(1.0, reset - now if reset > 1_000_000_000 else reset)
            except (TypeError, ValueError):
                duration = re.fullmatch(
                    r"(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?",
                    str(value).strip().lower(),
                )
                if duration and any(duration.groups()):
                    days, hours, minutes, seconds = duration.groups()
                    return max(
                        1.0,
                        int(days or 0) * 86400
                        + int(hours or 0) * 3600
                        + int(minutes or 0) * 60
                        + float(seconds or 0),
                    )
                continue
        try:
            body = response.json()
            stack = [body]
            while stack:
                item = stack.pop()
                if isinstance(item, dict):
                    delay = item.get("retryDelay")
                    if isinstance(delay, str):
                        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m)", delay.strip())
                        if match:
                            amount, unit = float(match.group(1)), match.group(2)
                            seconds = amount / 1000 if unit == "ms" else amount * (60 if unit == "m" else 1)
                            return max(1.0, seconds)
                    stack.extend(item.values())
                elif isinstance(item, list):
                    stack.extend(item)
        except Exception:
            pass
        return 30.0

    async def _try(self, endpoint, messages, max_tokens, temperature):
        # Serialize concurrent use of one credential, without timed cooldowns.
        # The next chat request is always allowed to try this key again.
        async with self._key_locks[id(endpoint)]:
            try:
                answer = await self._call(endpoint, messages, max_tokens, temperature)
                if answer and answer.strip():
                    endpoint.hard = False
                    endpoint.cooldown_until = 0.0
                    return answer.strip()
                raise RuntimeError("provider returned an empty response")
            except httpx.HTTPStatusError as error:
                endpoint.hard = False
                endpoint.cooldown_until = 0.0
                log.warning(
                    "%s failed HTTP %s; remains in round-robin rotation: %s",
                    endpoint.label, error.response.status_code, error.response.text[:200],
                )
            except Exception as error:
                endpoint.hard = False
                endpoint.cooldown_until = 0.0
                log.warning(
                    "%s failed; remains in round-robin rotation: %r", endpoint.label, error,
                )
            return None

    async def _call(self, endpoint, messages, max_tokens, temperature):
        headers = {"Content-Type": "application/json"}
        if endpoint.key:
            headers["Authorization"] = f"Bearer {endpoint.key}"
        if endpoint.provider == "openrouter":
            headers["X-Title"] = "Alexa Bot"
        body = {
            "model": endpoint.model,
            "messages": messages,
            "max_tokens": min(max(max_tokens, endpoint.min_tokens), MAX_REPLY_TOKENS),
            "temperature": temperature,
            **endpoint.extra,
        }
        response = await self.client.post(
            f"{endpoint.base}/chat/completions", json=body, headers=headers
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("success") is False:
            errors = payload.get("errors") or []
            raise RuntimeError(f"provider reported success=false: {str(errors)[:300]}")

        answer = ""
        if isinstance(payload, dict):
            choices = payload.get("choices") or []
            if choices and isinstance(choices[0], dict):
                message = choices[0].get("message") or {}
                answer = message.get("content") or message.get("text") or ""

            # Cloudflare Workers AI native response shape.
            if not answer:
                result = payload.get("result") or {}
                if isinstance(result, dict):
                    answer = (
                        result.get("response")
                        or result.get("text")
                        or result.get("output_text")
                        or ""
                    )

            # Also accept common text-generation and Gemini-compatible shapes.
            if not answer:
                answer = payload.get("output_text") or payload.get("response") or ""
            if not answer:
                candidates = payload.get("candidates") or []
                if candidates and isinstance(candidates[0], dict):
                    content = candidates[0].get("content") or {}
                    parts = content.get("parts") or []
                    answer = " ".join(
                        str(part.get("text", ""))
                        for part in parts
                        if isinstance(part, dict) and part.get("text")
                    )

        if isinstance(answer, list):
            answer = " ".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in answer
            )
        if not isinstance(answer, str):
            answer = str(answer or "")
        answer = _THINK.sub("", answer).strip()
        answer = _sanitize_groq_refusal(endpoint.provider, answer)
        if not answer:
            raise RuntimeError("provider returned an empty or unsupported response payload")
        log.info("reply via %s", endpoint.label)
        return answer
