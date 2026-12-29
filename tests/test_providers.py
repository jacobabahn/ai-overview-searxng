import json
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Optional

import pytest

from ai_overview.config import Config, Profile
from ai_overview.errors import OverviewError
from ai_overview.models import Message
from ai_overview.providers.adapter import Provider
from ai_overview.providers.parsing import sse
from ai_overview.providers.protocols import PROTOCOLS
from ai_overview.providers.transport import HTTPXTransport, check_status


@dataclass
class RecordingTransport:
    payload: bytes
    calls: list[tuple[str, dict[str, str], dict[str, Any]]] = field(default_factory=list)
    closed: bool = False

    @contextmanager
    def stream(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        profile: Profile,
        *,
        deadline: Optional[float] = None,
    ) -> Iterator[Iterable[bytes]]:
        self.calls.append((url, headers, body))
        try:
            yield (self.payload[i : i + 1] for i in range(len(self.payload)))
        finally:
            self.closed = True


def frame(value: dict[str, Any]) -> bytes:
    return ("data: " + json.dumps(value, ensure_ascii=False) + "\r\n\r\n").encode()


def profile(backend: str = "local", protocol: Optional[str] = None) -> Profile:
    raw: dict[str, Any] = {
        "backend": backend,
        "model": "test-model",
        "api_key_env": "TEST_PROVIDER_KEY",
    }
    if protocol:
        raw["protocol"] = protocol
    return Config.from_dict({"default_profile": "test", "profiles": {"test": raw}}).profiles["test"]


def payload(protocol: str, finish: bool = True) -> bytes:
    if protocol == "anthropic":
        result = frame(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "café [1]"}}
        )
        return result + (
            frame({"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
            + frame({"type": "message_stop"})
            if finish
            else b""
        )
    if protocol == "chat":
        result = frame({"choices": [{"delta": {"content": "café [1]"}, "finish_reason": None}]})
        return result + (
            frame({"choices": [{"delta": {}, "finish_reason": "stop"}]}) if finish else b""
        )
    if protocol == "responses":
        result = frame({"type": "response.output_text.delta", "delta": "café [1]"})
        return result + (
            frame({"type": "response.completed", "response": {"status": "completed"}})
            if finish
            else b""
        )
    if protocol == "gemini":
        result = frame(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "hidden", "thought": True}, {"text": "café [1]"}]
                        }
                    }
                ]
            }
        )
        return result + (frame({"candidates": [{"finishReason": "STOP"}]}) if finish else b"")
    result = (
        json.dumps({"message": {"content": "café [1]"}, "done": False}, ensure_ascii=False).encode()
        + b"\n"
    )
    return result + (b'{"done":true,"done_reason":"stop"}\n' if finish else b"")


@pytest.mark.parametrize(
    "backend", ["local", "ollama", "openai", "openrouter", "gemini", "opencode_go", "anthropic"]
)
def test_fragmented_stream_and_request_mapping(
    backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret")
    p = profile(backend)
    transport = RecordingTransport(payload(p.protocol))
    answer = "".join(
        Provider(p, transport).stream(
            [Message("system", "instructions"), Message("user", "question")], "session-123"
        )
    )
    assert answer == "café [1]"
    assert transport.closed
    url, headers, body = transport.calls[0]
    if backend == "gemini":
        assert "alt=sse" in url
        assert headers["x-goog-api-key"] == "secret"
        assert "Authorization" not in headers
        assert body["contents"][0]["parts"][0]["text"] == "question"
    if backend == "opencode_go":
        assert headers["x-opencode-session"] == "session-123"
        assert headers["User-Agent"].startswith("searxng-ai-overview/")
    if backend == "openai":
        assert body["store"] is False
        assert body["max_output_tokens"] == p.max_output_tokens


@pytest.mark.parametrize("protocol", ["chat", "responses", "gemini", "ollama", "anthropic"])
def test_premature_eof_is_never_success(protocol: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret")
    backend = protocol if protocol in {"gemini", "ollama"} else "local"
    transport = RecordingTransport(payload(protocol, finish=False))
    with pytest.raises(OverviewError, match="disconnected"):
        list(Provider(profile(backend, protocol), transport).stream([Message("user", "q")], "s"))
    assert transport.closed


def test_cancel_closes_transport() -> None:
    transport = RecordingTransport(payload("chat"))
    stream = Provider(profile(), transport).stream([Message("user", "q")], "s")
    assert next(stream) == "café [1]"
    stream.close()
    assert transport.closed


def test_go_anthropic_request_and_completion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret")
    transport = RecordingTransport(payload("anthropic"))
    p = profile("opencode_go", "anthropic")
    answer = "".join(
        Provider(p, transport).stream(
            [Message("system", "instructions"), Message("user", "q")], "session"
        )
    )
    assert answer == "café [1]"
    url, headers, body = transport.calls[0]
    assert url.endswith("/messages")
    assert headers["x-api-key"] == "secret"
    assert headers["x-opencode-session"] == "session"
    assert body["system"] == "instructions"
    assert body["messages"] == [{"role": "user", "content": "q"}]
    broken = RecordingTransport(frame({"type": "message_stop"}))
    with pytest.raises(OverviewError):
        list(Provider(p, broken).stream([Message("user", "q")], "session"))


def test_direct_anthropic_request_and_recorded_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret")
    # A trimmed recording of a streamed Messages reply from a Claude 5 model:
    # thinking (hidden), then text, then the stop reason.
    recorded = (
        b"event: message_start\n"
        b'data: {"type":"message_start","message":{"id":"msg_01","type":"message",'
        b'"role":"assistant","content":[],"model":"test-model","stop_reason":null,'
        b'"usage":{"input_tokens":12,"output_tokens":1}}}\n\n'
        b"event: content_block_start\n"
        b'data: {"type":"content_block_start","index":0,'
        b'"content_block":{"type":"thinking","thinking":"","signature":""}}\n\n'
        b"event: ping\n"
        b'data: {"type":"ping"}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","index":0,'
        b'"delta":{"type":"signature_delta","signature":"sig"}}\n\n'
        b"event: content_block_stop\n"
        b'data: {"type":"content_block_stop","index":0}\n\n'
        b"event: content_block_start\n"
        b'data: {"type":"content_block_start","index":1,'
        b'"content_block":{"type":"text","text":""}}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","index":1,'
        b'"delta":{"type":"text_delta","text":"Paris is the capital"}}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","index":1,'
        b'"delta":{"type":"text_delta","text":" of France [1]."}}\n\n'
        b"event: content_block_stop\n"
        b'data: {"type":"content_block_stop","index":1}\n\n'
        b"event: message_delta\n"
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn",'
        b'"stop_sequence":null},"usage":{"output_tokens":40}}\n\n'
        b"event: message_stop\n"
        b'data: {"type":"message_stop"}\n\n'
    )
    transport = RecordingTransport(recorded)
    p = replace(profile("anthropic"), headers={"Authorization": "Bearer stray"})
    answer = "".join(
        Provider(p, transport).stream(
            [Message("system", "instructions"), Message("user", "q")], "session"
        )
    )
    assert answer == "Paris is the capital of France [1]."
    url, headers, body = transport.calls[0]
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "secret"
    assert headers["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in headers
    assert "x-opencode-session" not in headers
    assert body == {
        "model": "test-model",
        "stream": True,
        "max_tokens": p.max_output_tokens,
        "system": "instructions",
        "messages": [{"role": "user", "content": "q"}],
    }


def test_direct_anthropic_stops_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", "secret")
    p = profile("anthropic")
    text = frame({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "a"}})
    for reason, code in [("max_tokens", "output_limit"), ("refusal", "incomplete")]:
        stopped = text + frame({"type": "message_delta", "delta": {"stop_reason": reason}})
        with pytest.raises(OverviewError) as caught:
            list(Provider(p, RecordingTransport(stopped)).stream([Message("user", "q")], "s"))
        assert caught.value.code == code
    overloaded = text + frame(
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    )
    with pytest.raises(OverviewError):
        list(Provider(p, RecordingTransport(overloaded)).stream([Message("user", "q")], "s"))


def test_multiline_sse_and_oversize() -> None:
    assert list(sse([b": heartbeat\n", b"data: first\ndata: second\n\n"])) == ["first\nsecond"]
    with pytest.raises(OverviewError):
        list(sse([b"data: " + b"a" * 300000]))


@pytest.mark.parametrize(
    "data",
    [
        frame({"choices": [{"delta": {}, "finish_reason": "length"}]}),
        frame({"error": {"message": "sensitive upstream body"}}),
        b"data: not-json\n\n",
        b"data: [DONE]\n\n",
    ],
)
def test_invalid_or_truncated_provider_response(data: bytes) -> None:
    with pytest.raises(OverviewError) as caught:
        list(Provider(profile(), RecordingTransport(data)).stream([Message("user", "q")], "s"))
    assert "sensitive" not in str(caught.value)


def test_http_transport_timeout_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    def fail(*args: Any, **kwargs: Any) -> None:
        raise httpx.ReadTimeout("secret upstream URL")

    monkeypatch.setattr(httpx.Client, "stream", fail)
    with pytest.raises(OverviewError) as caught:
        with HTTPXTransport().stream("http://localhost", {}, {}, profile()):
            pass
    assert caught.value.code == "timeout"
    assert "secret" not in str(caught.value)


@pytest.mark.parametrize("mode", ["enabled", "disabled"])
def test_chat_thinking_control_reaches_provider(mode: str) -> None:
    config = Config.from_dict(
        {
            "default_profile": "test",
            "profiles": {
                "test": {
                    "backend": "local",
                    "model": "deepseek-v4-flash",
                    "options": {"thinking": {"type": mode}},
                }
            },
        }
    )
    transport = RecordingTransport(payload("chat"))
    p = config.profiles["test"]
    assert "".join(Provider(p, transport).stream([Message("user", "q")], "s")) == "café [1]"
    assert transport.calls[0][2]["thinking"] == {"type": mode}


@pytest.mark.parametrize("thinking", [False, None, {}, {"type": "auto"}, {"type": []}])
def test_invalid_chat_thinking_control(thinking: Any) -> None:
    with pytest.raises(ValueError, match="Chat thinking"):
        PROTOCOLS["chat"].validate_options({"thinking": thinking})


def test_http_transport_caps_io_timeout_to_remaining_turn_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    monkeypatch.setattr("ai_overview.providers.transport.time.monotonic", lambda: 100.0)
    observed: list[httpx.Timeout] = []

    def fail(client: httpx.Client, *args: Any, **kwargs: Any) -> None:
        observed.append(client.timeout)
        raise httpx.ReadTimeout("upstream details")

    monkeypatch.setattr(httpx.Client, "stream", fail)
    with pytest.raises(OverviewError) as caught:
        with HTTPXTransport().stream("http://localhost", {}, {}, profile(), deadline=102.5):
            pass
    assert caught.value.code == "timeout"
    assert observed[0].read == observed[0].connect == 2.5
    with pytest.raises(OverviewError):
        with HTTPXTransport().stream("http://localhost", {}, {}, profile(), deadline=100):
            pass
    assert len(observed) == 1


@pytest.mark.parametrize("think", [False, True])
def test_ollama_thinking_control_reaches_overview_and_planner(think: bool) -> None:
    p = Config.from_dict(
        {
            "default_profile": "test",
            "profiles": {
                "test": {
                    "backend": "ollama",
                    "model": "qwen3.5:4b",
                    "options": {"think": think, "num_ctx": 8192},
                }
            },
        }
    ).profiles["test"]
    provider = Provider(p, RecordingTransport(payload("ollama")))
    for limit in (None, 256):
        _, _, body = provider.request([Message("user", "question")], "session", limit)
        assert body["think"] is think
        assert body["options"] == {"num_ctx": 8192, "num_predict": limit or p.max_output_tokens}
    _, _, default_body = Provider(profile("ollama"), provider.transport).request([], "session")
    assert "think" not in default_body


@pytest.mark.parametrize("think", ["false", None, 0, {}, []])
def test_invalid_ollama_thinking_control(think: Any) -> None:
    with pytest.raises(ValueError, match="Ollama think"):
        PROTOCOLS["ollama"].validate_options({"think": think})


def test_config_validates_option_values_with_the_profile_protocol() -> None:
    with pytest.raises(ValueError, match="Ollama think"):
        Config.from_dict(
            {
                "default_profile": "test",
                "profiles": {
                    "test": {"backend": "ollama", "model": "test", "options": {"think": "no"}}
                },
            }
        )


@pytest.mark.parametrize(
    "backend,protocol,key,expected",
    [
        ("local", "chat", "", "Basic configured"),
        ("local", "chat", "secret", "Bearer secret"),
        ("local", "anthropic", "secret", None),
        ("gemini", "gemini", "secret", None),
    ],
)
def test_configured_authorization_header_only_reaches_bearer_protocols(
    backend: str,
    protocol: str,
    key: str,
    expected: Optional[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_PROVIDER_KEY", key)
    p = Config.from_dict(
        {
            "default_profile": "test",
            "profiles": {
                "test": {
                    "backend": backend,
                    "protocol": protocol,
                    "model": "test-model",
                    "api_key_env": "TEST_PROVIDER_KEY",
                    "headers": {"Authorization": "Basic configured"},
                }
            },
        }
    ).profiles["test"]
    _, headers, _ = Provider(p, RecordingTransport(b"")).request([], "session")
    assert headers.get("Authorization") == expected


def test_rejected_request_logs_provider_reason(caplog: pytest.LogCaptureFixture) -> None:
    body = [b'{"error":{"type":"server_error","message":"Model is unavailable."}}']
    with pytest.raises(OverviewError) as caught:
        check_status(400, body)
    assert caught.value.code == "provider_error"
    assert "Model is unavailable." not in caught.value.message
    assert "HTTP 400: Model is unavailable." in caplog.text


@pytest.mark.parametrize("backend", ["anthropic", "gemini", "opencode_go"])
def test_mixed_case_credentials(backend: str) -> None:
    p = replace(
        profile(backend), api_key="real", headers={"authorization": "old", "USER-AGENT": "custom"}
    )
    _, headers, _ = Provider(p, RecordingTransport(b"")).request([], "session")
    assert "old" not in headers.values()
    assert len(headers) == len({k.lower() for k in headers})
    assert ("Bearer real" in headers.values()) == (backend == "opencode_go")


def test_deep_catalog_is_invalid() -> None:
    from ai_overview.providers.transport import read_catalog

    with pytest.raises(OverviewError, match="invalid model list"):
        read_catalog([b"[" * 7000 + b"]" * 7000])


def test_deep_error_detail_is_bounded() -> None:
    from ai_overview.providers.transport import error_detail

    assert error_detail([b"[" * 7000 + b"]" * 7000]) == "[" * 300
