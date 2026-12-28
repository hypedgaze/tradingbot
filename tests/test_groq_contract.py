"""Offline tests for the Groq request contract.

The real-network check lives in tests/test_groq_firebase.py. These tests pin the
request shape so the two defects found during verification cannot return:
a missing User-Agent (rejected by Cloudflare as HTTP 403) and a request with no
schema (rejected by Groq as json_validate_failed).
"""

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from intelligence.groq_client import (
    GROQ_ENDPOINT,
    GroqClient,
    GroqSignalExplanation,
    _error_reason,
)

VALID_REPLY = {
    "choices": [{"message": {"content": json.dumps({
        "headline": "h", "explanation": "e", "supporting_evidence": [],
        "contradictory_evidence": [], "uncertainty": "u",
    })}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


class _Response:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode()

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, body):
    return urllib.error.HTTPError(
        GROQ_ENDPOINT, code, "err", {}, io.BytesIO(json.dumps(body).encode()),
    )


class RequestContractTests(unittest.TestCase):
    def _capture(self, reply=None):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.data.decode())
            captured["url"] = request.full_url
            return _Response(reply or VALID_REPLY)

        return captured, fake_urlopen

    def test_a_user_agent_is_always_sent(self):
        """Cloudflare answers urllib's default signature with HTTP 403 (1010)."""
        captured, fake = self._capture()
        client = GroqClient(api_key="test-key", model="m")
        with patch("urllib.request.urlopen", fake):
            client.explain_signal({"instrument": "NIFTY"})
        headers = {key.lower(): value for key, value in captured["headers"].items()}
        self.assertIn("user-agent", headers)
        self.assertNotIn("python-urllib", headers["user-agent"].lower())
        self.assertEqual(captured["url"], GROQ_ENDPOINT)

    def test_the_response_schema_is_sent_with_the_request(self):
        captured, fake = self._capture()
        client = GroqClient(api_key="test-key", model="m")
        with patch("urllib.request.urlopen", fake):
            client.explain_signal({"instrument": "NIFTY"})
        response_format = captured["body"]["response_format"]
        self.assertEqual(response_format["type"], "json_schema")
        properties = response_format["json_schema"]["schema"]["properties"]
        for field in ("headline", "explanation", "uncertainty"):
            self.assertIn(field, properties)

    def test_a_rejected_json_schema_falls_back_to_an_in_prompt_schema(self):
        calls = []

        def fake_urlopen(request, timeout=None):
            body = json.loads(request.data.decode())
            calls.append(body)
            if body["response_format"]["type"] == "json_schema":
                raise _http_error(400, {"error": {"message": "json_schema unsupported"}})
            return _Response(VALID_REPLY)

        client = GroqClient(api_key="test-key", model="m", max_retries=2)
        with patch("urllib.request.urlopen", fake_urlopen):
            result = client.explain_signal({"instrument": "NIFTY"})
        self.assertIsInstance(result, GroqSignalExplanation)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["response_format"]["type"], "json_object")
        # The fallback restates the schema in the system prompt.
        self.assertIn("JSON Schema", calls[1]["messages"][0]["content"])

    def test_the_api_key_is_never_written_to_the_log(self):
        def fake_urlopen(request, timeout=None):
            raise _http_error(401, {"error": {"message": "Invalid API Key"}})

        client = GroqClient(api_key="gsk_super_secret_value", model="m", max_retries=0)
        with patch("urllib.request.urlopen", fake_urlopen):
            with self.assertLogs("intelligence.groq_client", level="WARNING") as logs:
                self.assertIsNone(client.explain_signal({"instrument": "NIFTY"}))
        combined = "\n".join(logs.output)
        self.assertNotIn("gsk_super_secret_value", combined)
        self.assertIn("Invalid API Key", combined)

    def test_the_provider_reason_is_surfaced_not_swallowed(self):
        error = _http_error(404, {"error": {"message": "The model does not exist"}})
        self.assertIn("does not exist", _error_reason(error))

    def test_an_unconfigured_client_is_a_silent_no_op(self):
        # api_key=None deliberately falls back to GROQ_API_KEY, so the
        # environment is cleared to test the genuinely unconfigured case.
        import os
        with patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
            client = GroqClient(api_key=None, model="m")
        self.assertFalse(client.configured)
        self.assertIsNone(client.explain_signal({"instrument": "NIFTY"}))
        self.assertIsNone(client.summarize_market({"session_date": "2026-12-29"}))


if __name__ == "__main__":
    unittest.main()
