"""Regression tests for Groq's HTTP 413 token-budget retry."""
import unittest
from unittest.mock import patch

import httpx

from bot.services import ai_chat_provider


class _Response:
    def __init__(self, status_code, data):
        self.status_code = status_code
        self._data = data
        self.text = str(data)
        self.request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    def json(self):
        return self._data


class _Client:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def post(self, _url, *, json, headers):
        self.calls.append({"json": json, "headers": headers})
        if len(self.calls) == 1:
            return _Response(413, {"error": {"message": "request exceeds TPM"}})
        return _Response(200, {"choices": [{"message": {"content": "Recovered reply"}}]})


class GroqTokenBudgetRetryTests(unittest.IsolatedAsyncioTestCase):
    def test_compaction_keeps_system_and_newest_turn(self):
        messages = [
            {"role": "system", "content": "Alexa persona must stay unchanged."},
            *[{"role": "user", "content": f"old turn {index} " + ("x" * 2_000)} for index in range(12)],
            {"role": "user", "content": "latest actual question"},
        ]

        compacted = ai_chat_provider._groq_compact_chat_messages(messages)

        self.assertEqual(compacted[0], messages[0])
        self.assertEqual(compacted[-1], messages[-1])
        self.assertLessEqual(
            sum(len(item["content"].encode("utf-8")) for item in compacted),
            ai_chat_provider._GROQ_RETRY_INPUT_BUDGET_BYTES,
        )
        self.assertLess(len(compacted), len(messages))

    async def test_groq_retries_413_once_with_compacted_context(self):
        client = _Client()
        messages = [
            {"role": "user", "content": f"older conversation {index} " + ("x" * 2_000)}
            for index in range(12)
        ]
        messages.append({"role": "user", "content": "latest actual question"})

        with patch.object(ai_chat_provider.httpx, "AsyncClient", return_value=client):
            answer = await ai_chat_provider._groq_chat(
                messages, system="Keep Alexa's existing persona.", api_key="test-key"
            )

        self.assertEqual(answer, "Recovered reply")
        self.assertEqual(len(client.calls), 2)
        first = client.calls[0]["json"]["messages"]
        second = client.calls[1]["json"]["messages"]
        self.assertEqual(second[0], first[0])
        self.assertEqual(second[-1]["content"], "latest actual question")
        self.assertLess(len(second), len(first))


if __name__ == "__main__":
    unittest.main()
