import json
import threading
from collections.abc import Callable, Generator, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Optional, cast

import pytest
from flask import Flask
from werkzeug.test import EnvironBuilder
from werkzeug.wsgi import ClosingIterator

from ai_overview.config import Config, Profile
from ai_overview.errors import OverviewError
from ai_overview.evidence import build_sources
from ai_overview.limits import Limiter, MemoryCounter, RateLimit
from ai_overview.models import Conversation, Event, SearchOptions, Source
from ai_overview.service import SUGGEST_PROMPT, GenerationService
from ai_overview.state import StateSigner, initial_state
from ai_overview.web import register, render_panel


@dataclass
class ScriptedTransport:
    answers: list[str]
    calls: list[dict[str, Any]] = field(default_factory=list)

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
        self.calls.append(body)
        yield _chunks(self.answers.pop(0))


def make_app(service: GenerationService) -> Flask:
    app = Flask(__name__)
    register(app, service)
    return app


def one_source_state(
    query: str = "q?", *, url: str = "https://a.com", content: str = "Evidence"
) -> Conversation:
    return initial_state(query, build_sources([{"url": url, "content": content}]), "test")


def make_service(
    answers: list[str], **settings: Any
) -> tuple[GenerationService, list[str], ScriptedTransport]:
    config = Config.from_dict(
        {
            "default_profile": "test",
            "profiles": {"test": {"backend": "local", "model": "test"}},
            **settings,
        }
    )
    queries: list[str] = []

    def retrieve(query: str, options: SearchOptions, timeout: float) -> tuple[Source, ...]:
        queries.append(query)
        return build_sources([{"url": "https://new.example", "content": "Fresh evidence"}])

    transport = ScriptedTransport(answers)
    return GenerationService(config, StateSigner("s" * 32), transport, retrieve), queries, transport


def test_followup_search_and_per_turn_citations() -> None:
    service, queries, transport = make_service(
        ["First [1]", '{"query":"new standalone question"}', "Second [1]"]
    )
    state = initial_state(
        "initial?",
        build_sources([{"url": "https://old.example", "content": "Old evidence"}]),
        "test",
    )
    initial = list(service.run(state, None))
    continuation = service.signer.loads(initial[-1].data["token"])
    assert queries == []
    following = list(service.run(continuation, "What about those?"))
    completed = service.signer.loads(following[-1].data["token"])
    assert queries == ["new standalone question"]
    assert completed.turns[0].sources[0].url == "https://old.example"
    assert completed.turns[1].sources[0].url == "https://new.example"
    assert len(transport.calls) == 3


def test_followup_reuses_evidence() -> None:
    service, queries, _ = make_service(["First [1]", '{"query":null}', "Simpler [1]"])
    state = one_source_state("initial?", url="https://example.com")
    events = list(service.run(state, None))
    events = list(service.run(service.signer.loads(events[-1].data["token"]), "Explain simply"))
    assert events[-1].name == "done"
    assert not queries


def followup_state() -> Any:
    from ai_overview.models import Turn

    sources = build_sources([{"url": "https://old.example", "content": "Old evidence"}])
    return replace(
        initial_state("initial?", sources, "test"), turns=(Turn("initial?", "First", sources),)
    )


def failing_plan(service: GenerationService, error: OverviewError) -> None:
    """Make the first provider request, the planning one, fail while streaming."""
    transport = cast(ScriptedTransport, service.transport)
    original = transport.stream

    @contextmanager
    def stream(*args: Any, **kwargs: Any) -> Iterator[Iterable[bytes]]:
        if transport.calls:
            with original(*args, **kwargs) as chunks:
                yield chunks
            return
        transport.calls.append(args[2])
        raise error

    transport.stream = stream  # type: ignore[method-assign]


@pytest.mark.parametrize(
    "code", ["provider_error", "refused", "incomplete", "output_limit", "connection", "timeout"]
)
def test_failed_planning_falls_back_to_a_bounded_search(
    code: str, caplog: pytest.LogCaptureFixture
) -> None:
    service, queries, transport = make_service(["Second [1]"])
    failing_plan(service, OverviewError(code, "secret provider detail"))
    with caplog.at_level("WARNING", logger="ai_overview.service"):
        events = list(service.run(followup_state(), "What about those?"))
    assert events[-1].name == "done"
    assert queries == ["initial? What about those?"]
    assert len(service.signer.loads(events[-1].data["token"]).turns) == 2
    assert len(transport.calls) == 2
    assert code in caplog.text
    assert "secret" not in caplog.text


def test_empty_planning_output_falls_back() -> None:
    service, queries, _ = make_service(["", "Second [1]"])
    events = list(service.run(followup_state(), "Why?"))
    assert events[-1].name == "done"
    assert queries == ["initial? Why?"]


@pytest.mark.parametrize(
    "code", ["provider_auth", "provider_limit", "configuration", "context_limit"]
)
def test_planning_errors_the_answer_would_repeat_fail_the_turn(code: str) -> None:
    service, queries, transport = make_service(["unused"])
    failing_plan(service, OverviewError(code, "message"))
    with pytest.raises(OverviewError) as caught:
        list(service.run(followup_state(), "Why?"))
    assert caught.value.code == code
    assert not queries
    assert len(transport.calls) == 1


def test_planning_that_spends_the_deadline_fails_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr("ai_overview.service.time.monotonic", lambda: clock[0])
    service, queries, transport = make_service(["unused"])
    failing_plan(service, OverviewError("provider_error", "message"))
    original = transport.stream

    @contextmanager
    def slow(*args: Any, **kwargs: Any) -> Iterator[Iterable[bytes]]:
        clock[0] += 1000
        with original(*args, **kwargs) as chunks:
            yield chunks

    monkeypatch.setattr(transport, "stream", slow)
    with pytest.raises(OverviewError) as caught:
        list(service.run(followup_state(), "Why?"))
    assert caught.value.code == "timeout"
    assert not queries
    assert len(transport.calls) == 1


@pytest.mark.parametrize("lang", ["all", "auto", ""])
def test_no_search_language_is_named_when_none_is_specific(lang: str) -> None:
    service, _, transport = make_service(["First [1]"])
    state = followup_state()
    state = replace(state, turns=(), search=replace(state.search, lang=lang))
    list(service.run(state, None))
    system = transport.calls[0]["messages"][0]["content"]
    assert "Search language:" not in system
    assert system.endswith("Answer the latest question directly.")


@pytest.mark.parametrize("lang", ["de", "en-US"])
def test_a_specific_search_language_is_named(lang: str) -> None:
    service, _, transport = make_service(["First [1]"])
    state = followup_state()
    state = replace(state, turns=(), search=replace(state.search, lang=lang))
    list(service.run(state, None))
    assert transport.calls[0]["messages"][0]["content"].endswith(f"\nSearch language: {lang}")


def test_default_model_stays_pinned_after_config_change() -> None:
    service, _, transport = make_service(["First [1]", '{"query":null}', "Simpler [1]"])
    state = one_source_state("initial?", url="https://example.com")
    events = list(service.run(state, None))
    continuation = service.signer.loads(events[-1].data["token"])
    assert continuation.model == "test"
    service.config = replace(
        service.config,
        profiles={"test": replace(service.config.profiles["test"], model="new-default")},
    )
    list(service.run(continuation, "Explain simply"))
    assert all(call["model"] == "test" for call in transport.calls)


def test_empty_evidence_does_not_call_provider() -> None:
    service, _, transport = make_service([])
    events = list(service.run(initial_state("q?", (), "test"), None))
    assert events[-1].data["code"] == "insufficient_evidence"
    assert not transport.calls


def test_context_limit_does_not_silently_truncate() -> None:
    service, _, _ = make_service([])
    state = initial_state(
        "a" * 60000, build_sources([{"url": "https://a.com", "content": "evidence"}]), "test"
    )
    with pytest.raises(OverviewError) as caught:
        list(service.run(state, None))
    assert caught.value.code == "context_limit"


def test_web_auth_origin_validation_and_stream() -> None:
    service, _, transport = make_service(["Hello [1]"])
    app = make_app(service)
    client = app.test_client()
    token = service.signer.dumps(one_source_state(content="evidence"))
    assert client.post("/ai-overview/stream", json={"token": "bad"}).status_code == 403
    assert (
        client.post(
            "/ai-overview/stream", json={"token": token}, headers={"Origin": "https://evil.example"}
        ).status_code
        == 400
    )
    assert (
        client.post("/ai-overview/stream", json={"token": token, "profile": "other"}).status_code
        == 400
    )
    response = client.post("/ai-overview/stream", json={"token": token})
    assert b"event: done" in response.data
    assert response.headers["X-Accel-Buffering"] == "no"
    assert len(transport.calls) == 1


def test_shell_escapes_content_and_uses_external_assets() -> None:
    service, _, _ = make_service([])
    app = make_app(service)
    with app.test_request_context():
        shell = str(
            render_panel(service, initial_state('</script><img onerror="alert(1)">?', (), "test"))
        )
    assert "<img onerror=" not in shell
    assert 'type="module" src=' in shell
    assert "/ai-overview/static/overview.css" in shell


def test_chat_mode_is_opt_in() -> None:
    def shell(**settings: Any) -> str:
        service, _, _ = make_service([], **settings)
        app = make_app(service)
        with app.test_request_context():
            return str(render_panel(service, initial_state("q?", (), "test")))

    off = shell()
    assert "chat-mode.css" not in off
    assert "data-chat-mode" not in off
    assert "data-suggest-endpoint" not in off
    on = shell(chat_mode=True)
    assert "/ai-overview/static/chat-mode.css" in on
    assert 'data-chat-mode="true"' in on
    assert 'data-suggest-endpoint="/ai-overview/suggest"' in on
    assert "data-suggest-endpoint" not in shell(chat_mode=True, follow_up_suggestions=False)
    with pytest.raises(ValueError, match="chat_mode must be a boolean"):
        make_service([], chat_mode="yes")


@pytest.mark.parametrize(
    "planning_time,retrieval_time,answer_time,expected_calls,succeeds",
    [(10, 0, 0, 1, False), (8, 3, 0, 1, False), (4, 2, 5, 2, False), (4, 2, 3, 2, True)],
)
def test_followup_shares_deadline_and_never_commits_late_completion(
    monkeypatch: pytest.MonkeyPatch,
    planning_time: int,
    retrieval_time: int,
    answer_time: int,
    expected_calls: int,
    succeeds: bool,
) -> None:
    from ai_overview.models import Turn

    clock = [100.0]
    monkeypatch.setattr("ai_overview.service.time.monotonic", lambda: clock[0])
    service, _, transport = make_service(['{"query":"fresh"}', "Answer [1]"])
    service.config = replace(
        service.config,
        profiles={"test": replace(service.config.profiles["test"], timeout_seconds=10)},
    )
    sources = build_sources([{"url": "https://old.example", "content": "Evidence"}])
    state = replace(initial_state("q?", sources, "test"), turns=(Turn("q?", "First", sources),))
    deadlines: list[Optional[float]] = []
    closed: list[bool] = []
    original_stream = transport.stream

    @contextmanager
    def timed_stream(
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        profile: Profile,
        *,
        deadline: Optional[float] = None,
    ) -> Iterator[Iterable[bytes]]:
        deadlines.append(deadline)
        elapsed = planning_time if len(deadlines) == 1 else answer_time
        try:
            with original_stream(url, headers, body, profile, deadline=deadline) as chunks:

                def delayed() -> Iterator[bytes]:
                    for index, chunk in enumerate(chunks):
                        # Completion can arrive late even after text arrived on time.
                        if index == 1:
                            clock[0] += elapsed
                        yield chunk

                yield delayed()
        finally:
            closed.append(True)

    monkeypatch.setattr(transport, "stream", timed_stream)
    allowances: list[float] = []

    def retrieve(query: str, options: SearchOptions, timeout: float) -> tuple[Source, ...]:
        allowances.append(timeout)
        clock[0] += retrieval_time
        return sources

    service.retrieve = retrieve
    events: list[Event] = []
    if succeeds:
        events.extend(service.run(state, "Why?"))
        assert events[-1].name == "done"
        assert len(service.signer.loads(events[-1].data["token"]).turns) == 2
    else:
        with pytest.raises(OverviewError) as caught:
            events.extend(service.run(state, "Why?"))
        assert caught.value.code == "timeout"
        assert not any(event.name == "done" for event in events)
    assert len(state.turns) == 1
    assert deadlines == [110.0] * expected_calls
    assert len(transport.calls) == len(closed) == expected_calls
    assert allowances == ([] if planning_time >= 10 else [10 - planning_time])


def test_expired_turn_does_not_start_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("ai_overview.service.time.monotonic", lambda: clock[0])
    service, _, transport = make_service(["unused"])
    sources = build_sources([{"url": "https://a.example", "content": "Evidence"}])
    stream = service.run(initial_state("q?", sources, "test"), None)
    assert next(stream).name == "sources"
    assert next(stream).name == "status"
    clock[0] += 90
    with pytest.raises(OverviewError) as caught:
        next(stream)
    assert caught.value.code == "timeout"
    assert not transport.calls


def test_stream_slots_return_when_body_is_never_read() -> None:
    service, _, transport = make_service(["Hello [1]"] * 2)
    app = make_app(service)
    token = service.signer.dumps(one_source_state(content="evidence"))
    statuses: list[str] = []

    def start_response(
        status: str, headers: list[tuple[str, str]], exc_info: Any = None
    ) -> Callable[[bytes], object]:
        statuses.append(status)
        return lambda data: None

    # The test client always reads the first chunk, so drive WSGI like a server that drops early.
    for _ in range(service.config.max_concurrent + 2):
        environ = EnvironBuilder(
            path="/ai-overview/stream", method="POST", json={"token": token}
        ).get_environ()
        body = app.wsgi_app(environ, start_response)
        assert isinstance(body, ClosingIterator)
        body.close()
    assert statuses == ["200 OK"] * (service.config.max_concurrent + 2)
    assert not transport.calls
    client = app.test_client()
    for _ in range(2):
        response = client.post("/ai-overview/stream", json={"token": token})
        assert b"event: done" in response.data
        response.close()
    assert len(transport.calls) == 2


def cache_state(url: str = "https://a.example") -> Any:
    return initial_state(
        "q?",
        build_sources(
            [{"url": url, "content": "Evidence"}, {"url": "https://b.example", "content": "More"}]
        ),
        "test",
    )


def first_answer(
    service: GenerationService, state: Any, client: Optional[str], fresh: bool = False
) -> list[Event]:
    """Serve a first answer the way the stream endpoint does."""
    return service.replay(state, None, client, fresh) or list(service.run(state, None, client))


def test_first_answer_is_replayed_for_the_same_browser() -> None:
    service, _, transport = make_service(["Cached [1]"])
    first = first_answer(service, cache_state(), "browser")
    # A reload creates a new conversation ID, which must not affect the key.
    replay = first_answer(service, cache_state(), "browser")
    assert len(transport.calls) == 1
    assert [e.name for e in replay] == ["sources", "text_delta", "done"]
    assert replay[1].data == {"text": "Cached [1]"}
    assert replay[0].data == first[0].data
    continued = service.signer.loads(replay[-1].data["token"])
    assert continued.model == "test"
    assert continued.turns[0].answer == "Cached [1]"


@pytest.mark.parametrize(
    "change",
    [
        lambda s: replace(s, sources=tuple(reversed(s.sources))),
        lambda s: replace(s, sources=(replace(s.sources[0], snippet="Edited"), *s.sources[1:])),
        lambda s: replace(s, model="other"),
        lambda s: replace(s, query="Q?"),
        lambda s: replace(s, search=replace(s.search, lang="de")),
    ],
)
def test_changed_inputs_miss_the_cache(change: Any) -> None:
    service, _, transport = make_service(["One", "Two"])
    first_answer(service, cache_state(), "browser")
    first_answer(service, change(cache_state()), "browser")
    assert len(transport.calls) == 2


def test_cache_is_scoped_to_one_browser_and_needs_an_id() -> None:
    service, _, transport = make_service(["One", "Two", "Three", "Four"])
    for client in ("alice", "bob", None, None):
        first_answer(service, cache_state(), client)
    assert len(transport.calls) == 4


def test_prompt_and_model_settings_are_part_of_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, transport = make_service(["One", "Two", "Three", "Four"])
    first_answer(service, cache_state(), "browser")
    monkeypatch.setattr("ai_overview.service.ANSWER_PROMPT", "Different prompt")
    first_answer(service, cache_state(), "browser")
    for change in ({"max_output_tokens": 500}, {"endpoint": "http://other.example/v1/chat"}):
        profile = replace(service.config.profiles["test"], **change)
        service.config = replace(service.config, profiles={"test": profile})
        first_answer(service, cache_state(), "browser")
    assert len(transport.calls) == 4


def test_fresh_answer_replaces_the_entry() -> None:
    service, _, transport = make_service(["Old", "New"])
    first_answer(service, cache_state(), "browser")
    first_answer(service, cache_state(), "browser", fresh=True)
    replay = first_answer(service, cache_state(), "browser")
    assert replay[1].data == {"text": "New"}
    assert len(transport.calls) == 2


def test_failed_signing_leaves_the_previous_answer_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, transport = make_service(["Good", "x" * 4000])
    monkeypatch.setattr("ai_overview.state.MAX_STATE_BYTES", 2000)
    first_answer(service, cache_state(), "browser")
    with pytest.raises(OverviewError) as caught:
        first_answer(service, cache_state(), "browser", fresh=True)
    assert caught.value.code == "context_limit"
    replay = first_answer(service, cache_state(), "browser")
    assert replay[1].data == {"text": "Good"}
    assert len(transport.calls) == 2


def test_follow_ups_are_never_cached() -> None:
    service, _, _ = make_service(["First", '{"query": null}', "Follow-up"])
    events = first_answer(service, cache_state(), "browser")
    continuation = service.signer.loads(events[-1].data["token"])
    list(service.run(continuation, "Why?", "browser"))
    assert service.replay(continuation, "Why?", "browser") is None


def test_questions_without_an_answer_are_not_replayed() -> None:
    service, _, _ = make_service(["First"])
    first_answer(service, cache_state(), "browser")
    assert service.replay(cache_state(), "Why?", "browser") is None


def test_stopped_and_failed_answers_are_not_cached() -> None:
    service, _, transport = make_service(["Partial", "", "Complete"])
    # Closing the generator is what a client disconnect or Stop does.
    stream = cast(Generator[Event, None, None], service.run(cache_state(), None, "browser"))
    while next(stream).name != "text_delta":
        pass
    stream.close()
    with pytest.raises(OverviewError):
        list(service.run(cache_state(), None, "browser"))
    assert service.replay(cache_state(), None, "browser") is None
    first_answer(service, cache_state(), "browser")
    assert len(transport.calls) == 3


def test_zero_entries_disables_the_cache() -> None:
    service, _, transport = make_service(["One", "Two"], answer_cache_entries=0)
    first_answer(service, cache_state(), "browser")
    first_answer(service, cache_state(), "browser")
    assert len(transport.calls) == 2


def test_web_serves_cache_hits_when_busy_and_fresh_bypasses() -> None:
    service, _, transport = make_service(["Cached [1]", "Fresh [1]"], max_concurrent=1)
    app = make_app(service)
    client = app.test_client()

    def post(**body: Any) -> Any:
        token = service.signer.dumps(cache_state())
        return client.post("/ai-overview/stream", json={"token": token, **body})

    assert b"event: done" in post(client="browser").data
    # Hold the only admission slot open with an unfinished generation.
    held = service.signer.dumps(cache_state("https://other.example"))
    transport.answers.insert(0, "Held")
    busy = client.post("/ai-overview/stream", json={"token": held}, buffered=False)
    chunks = iter(busy.response)
    while "text_delta" not in str(next(chunks)):
        pass
    assert post(client="other").status_code == 429
    hit = post(client="browser")
    assert hit.status_code == 200
    assert b"Cached [1]" in hit.data
    busy.close()
    assert b"Fresh [1]" in post(client="browser", fresh=True).data
    assert b"Fresh [1]" in post(client="browser").data
    assert len(transport.calls) == 3


@pytest.mark.parametrize("body", [{"client": "x" * 65}, {"client": 1}, {"fresh": "yes"}])
def test_web_rejects_invalid_cache_fields(body: dict[str, Any]) -> None:
    service, _, transport = make_service([])
    app = make_app(service)
    token = service.signer.dumps(cache_state())
    response = app.test_client().post("/ai-overview/stream", json={"token": token, **body})
    assert response.status_code == 400
    assert not transport.calls


def test_suggestions_come_from_the_latest_turn_and_are_bounded() -> None:
    service, _, transport = make_service(
        [
            "First [1]",
            '```json\n{"questions": ["initial?", "Why  is it\\nblue?", "why is it blue?",'
            ' 7, "", "Third?", "Fourth?", "Fifth?"]}\n```',
            "not json",
        ]
    )
    state = one_source_state("initial?")
    assert service.suggest(state) == ()
    assert transport.calls == []
    done = list(service.run(state, None))[-1]
    continuation = service.signer.loads(done.data["token"])
    # Asked questions, duplicates, non-strings, and extras are dropped; whitespace collapses.
    assert service.suggest(continuation) == ("Why is it blue?", "Third?", "Fourth?")
    # The request repeats the answer's conversation word for word, so providers can
    # reuse its cached prefix, and asks for suggestions only at the end.
    answered, suggested = transport.calls[0]["messages"], transport.calls[-1]["messages"]
    assert suggested[: len(answered)] == answered
    assert suggested[len(answered)] == {"role": "assistant", "content": "First [1]"}
    assert suggested[-1] == {"role": "user", "content": SUGGEST_PROMPT}
    assert service.suggest(continuation) == ()


def test_suggestions_stop_at_the_turn_limit() -> None:
    service, _, transport = make_service(["First [1]"], max_turns=1)
    state = one_source_state()
    done = list(service.run(state, None))[-1]
    assert service.suggest(service.signer.loads(done.data["token"])) == ()
    assert len(transport.calls) == 1


def _chunks(*texts: str) -> Iterator[bytes]:
    for text in texts:
        delta = {"choices": [{"delta": {"content": text}, "finish_reason": None}]}
        yield f"data: {json.dumps(delta)}\n\n".encode()
    yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'


@dataclass
class AheadTransport:
    """Streams answers in two parts; `between` runs after the first, `suggesting` gates
    the suggestions call."""

    between: Callable[[], None] = lambda: None
    suggesting: threading.Event = field(default_factory=threading.Event)
    calls: list[dict[str, Any]] = field(default_factory=list)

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
        self.calls.append(body)
        if "suggest follow-up questions" in body["messages"][-1]["content"]:
            self.suggesting.wait(5)
            yield _chunks('{"questions": ["Why?", "q?", "How?"]}')
        else:

            def answer() -> Iterator[bytes]:
                chunks = _chunks("First ", "[1]")
                yield next(chunks)
                self.between()
                yield from chunks

            yield answer()


def ahead_service(
    transport: AheadTransport, parallel: bool = True
) -> tuple[GenerationService, Any]:
    config = Config.from_dict(
        {
            "default_profile": "test",
            "max_concurrent": 1,
            "profiles": {
                "test": {"backend": "local", "model": "test", "parallel_suggestions": parallel}
            },
        }
    )
    service = GenerationService(config, StateSigner("s" * 32), transport, lambda *_: ())
    state = one_source_state()
    return service, state


def test_suggestions_ready_during_the_answer_arrive_before_done() -> None:
    transport = AheadTransport()
    service, state = ahead_service(transport)
    transport.suggesting.set()
    # One worker: an empty task queued behind the suggestions finishes after them.
    transport.between = lambda: service.ahead.submit(lambda: None).result()
    events = list(service.run(state, None, suggest=True))
    names = [event.name for event in events]
    assert names.count("suggestions") == 1 and names[-1] == "done"
    assert "suggesting" not in events[-1].data
    # The question already asked is not suggested again.
    assert events[names.index("suggestions")].data == {"questions": ["Why?", "How?"]}
    answer, ahead = sorted(transport.calls, key=lambda body: "suggest" in str(body))
    # Same conversation as the answer, with the request added to its last message.
    assert ahead["messages"][:-1] == answer["messages"][:-1]
    assert ahead["messages"][-1]["content"].startswith(answer["messages"][-1]["content"])


def test_suggestions_still_being_written_follow_the_finished_answer() -> None:
    transport = AheadTransport()
    service, state = ahead_service(transport)
    names = []
    for event in service.run(state, None, suggest=True):
        names.append(event.name)
        if event.name == "done":
            # The answer finishes without waiting; the client keeps listening.
            assert event.data["suggesting"] is True
            transport.suggesting.set()
    assert names[-2:] == ["done", "suggestions"]


def test_an_unanswered_search_gets_suggestions_only_from_a_parallel_profile() -> None:
    for parallel in (True, False):
        transport = AheadTransport()
        service, state = ahead_service(transport, parallel)
        transport.suggesting.set()
        # Written from the search and its snippets, while its answer is.
        assert service.suggest(state) == (("Why?", "How?") if parallel else ())
        assert len(transport.calls) == int(parallel)


def test_suggestions_ahead_need_the_profile_setting_and_the_request() -> None:
    for parallel, suggest in ((False, True), (True, False)):
        transport = AheadTransport()
        service, state = ahead_service(transport, parallel)
        transport.suggesting.set()
        list(service.run(state, None, suggest=suggest))
        assert len(transport.calls) == 1
    with pytest.raises(ValueError, match="parallel_suggestions must be a boolean"):
        Config.from_dict(
            {
                "default_profile": "t",
                "profiles": {"t": {"backend": "local", "model": "m", "parallel_suggestions": 1}},
            }
        )


def test_suggest_endpoint_validates_state_and_can_be_disabled() -> None:
    for chat, suggestions in ((True, True), (True, False), (False, True)):
        enabled = chat and suggestions
        service, _, _ = make_service(
            ["First [1]", '{"questions": ["Next?"]}'],
            chat_mode=chat,
            follow_up_suggestions=suggestions,
        )
        app = make_app(service)
        client = app.test_client()
        state = one_source_state()
        token = list(service.run(state, None))[-1].data["token"]
        assert client.post("/ai-overview/suggest", json={"token": "bad"}).status_code == 403
        response = client.post("/ai-overview/suggest", json={"token": token})
        if enabled:
            assert response.get_json() == {"questions": ["Next?"]}
            assert response.headers["Cache-Control"] == "no-store"
        else:
            assert response.status_code == 400
    with pytest.raises(ValueError, match="follow_up_suggestions must be a boolean"):
        make_service([], follow_up_suggestions="yes")


def limited_service(
    answers: list[str], **limits: int
) -> tuple[GenerationService, ScriptedTransport, Flask]:
    service, _, transport = make_service(answers)
    service.limiter = Limiter(RateLimit(**limits), "s" * 32)
    app = make_app(service)

    # A results page with the panel, as SearXNG renders it.
    @app.get("/search")
    def search() -> str:
        return str(render_panel(service, cache_state()))

    return service, transport, app


def overview(browser: Any, service: GenerationService, **body: Any) -> list[Any]:
    token = service.signer.dumps(cache_state())
    response = browser.post("/ai-overview/stream", json={"token": token, **body})
    assert response.status_code == 200
    return [line for line in response.data.decode().split("\n\n") if line.startswith("event:")]


def limited(events: list[Any]) -> bool:
    return any(e.startswith("event: error") and '"rate_limited"' in e for e in events)


def test_no_limits_change_nothing() -> None:
    service, _, transport = make_service(["One", "Two", "Three"])
    assert service.limiter is None
    app = make_app(service)

    @app.get("/search")
    def search() -> str:
        return str(render_panel(service, cache_state()))

    client = app.test_client()
    assert "Set-Cookie" not in client.get("/search").headers
    for _ in range(3):
        response = client.post(
            "/ai-overview/stream", json={"token": service.signer.dumps(cache_state())}
        )
        assert b"event: done" in response.data
        assert "Set-Cookie" not in response.headers


def test_a_reader_gets_a_notice_after_its_limit_and_cache_hits_are_free() -> None:
    service, transport, app = limited_service(["Cached", "Second", "Third"], per_reader=2)
    browser = app.test_client()
    page = browser.get("/search")
    cookie = page.headers["Set-Cookie"]
    assert "ai_overview_reader=" in cookie
    assert all(a in cookie for a in ("HttpOnly", "SameSite=Lax", "Path=/;"))
    # The first answer counts; replaying it from the cache does not.
    assert "event: done" in overview(browser, service, client="tab")[-1]
    for _ in range(3):
        assert "event: done" in overview(browser, service, client="tab")[-1]
    assert "event: done" in overview(browser, service, fresh=True, client="tab")[-1]
    events = overview(browser, service)
    assert limited(events)
    assert "Try again in about an hour." in events[-1]
    assert len(transport.calls) == 2
    # The browser kept its identity, so a reload does not reset the count.
    assert "Set-Cookie" not in browser.get("/search").headers
    assert limited(overview(browser, service))
    # Another browser behind the same address has its own allowance.
    other = app.test_client()
    other.get("/search")
    assert "event: done" in overview(other, service)[-1]


def test_the_browser_id_cannot_be_chosen_by_the_browser() -> None:
    service, transport, app = limited_service(["One", "Two", "Three"], per_reader=1)
    # Without a signed cookie every request counts against the address.
    for value in (None, "chosen-by-the-browser", "chosen-by-the-browser-2"):
        client = app.test_client()
        if value:
            client.set_cookie("ai_overview_reader", value)
        events = overview(client, service, client=f"tab-{value}")
        assert limited(events) == (value is not None)
    assert len(transport.calls) == 1


def test_a_browser_without_the_cookie_is_given_one_with_its_first_answer() -> None:
    service, _, app = limited_service(["One", "Two", "Three"], per_reader=1)
    client = app.test_client()
    token = service.signer.dumps(cache_state())
    first = client.post("/ai-overview/stream", json={"token": token})
    assert b"event: done" in first.data
    assert "ai_overview_reader=" in first.headers["Set-Cookie"]
    # That answer counted against the address; the next counts against the browser.
    assert "event: done" in overview(client, service)[-1]
    assert limited(overview(client, service))
    assert limited(overview(app.test_client(), service))


def test_the_instance_cap_stops_every_reader() -> None:
    service, transport, app = limited_service(["One", "Two"], per_reader=5, instance_per_day=2)
    readers = [app.test_client() for _ in range(3)]
    for reader in readers:
        reader.get("/search")
    assert "event: done" in overview(readers[0], service)[-1]
    assert "event: done" in overview(readers[1], service)[-1]
    events = overview(readers[2], service)
    assert limited(events)
    assert "AI Summary has reached today’s limit on this instance." in events[-1]
    assert limited(overview(readers[0], service))
    assert len(transport.calls) == 2


def test_without_limits_standalone_suggestions_stay_unrestricted() -> None:
    service, _, transport = make_service(['{"questions":["Next?"]}'] * 3)
    state = followup_state()
    for _ in range(3):
        assert service.suggest(state) == ("Next?",)
    assert len(transport.calls) == 3


def test_replayed_suggestions_share_two_attempts_with_cache_hits() -> None:
    service, transport, app = limited_service(
        ["First", "invalid", '{"questions":["Next?"]}', "extra", "extra"], instance_per_day=1
    )
    service.config = replace(service.config, chat_mode=True)
    browser = app.test_client()
    first = first_answer(service, cache_state(), "browser")
    token = first[-1].data["token"]
    replay = first_answer(service, cache_state(), "browser")[-1].data["token"]
    assert token != replay
    for signed, expected in ((token, []), (token, ["Next?"]), (token, []), (replay, [])):
        response = browser.post("/ai-overview/suggest", json={"token": signed})
        assert response.status_code == 200
        assert response.get_json() == {"questions": expected}
    assert len(transport.calls) == 3


def test_a_late_cache_hit_cannot_outlive_the_suggestion_counter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr("ai_overview.cache.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(
        "itsdangerous.timed.TimestampSigner.get_timestamp", lambda self: int(clock[0])
    )
    service, _, transport = make_service(["First", "invalid", "invalid", "extra"])
    service.limiter = Limiter(
        RateLimit(instance_per_day=1), "s" * 32, MemoryCounter(lambda: clock[0])
    )
    first = first_answer(service, cache_state(), "browser")
    state = service.signer.loads(first[-1].data["token"])
    service.suggest(state)
    service.suggest(state)
    clock[0] += service.config.answer_cache_ttl_seconds - 0.1
    replay = first_answer(service, cache_state(), "browser")
    clock[0] += service.signer.ttl
    assert service.suggest(service.signer.loads(replay[-1].data["token"])) == ()
    assert len(transport.calls) == 3


def test_concurrent_tabs_share_attempts_but_regenerate_gets_its_own() -> None:
    questions = '{"questions":["Next?"]}'
    service, transport, _ = limited_service(
        ["Same", questions, questions, "Same", questions], per_reader=2
    )
    state = cache_state()
    first = first_answer(service, state, "browser")
    continuation = service.signer.loads(first[-1].data["token"])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(service.suggest, [continuation] * 12))
    assert results.count(("Next?",)) == 2
    assert results.count(()) == 10
    fresh = first_answer(service, state, "browser", fresh=True)
    assert service.suggest(service.signer.loads(fresh[-1].data["token"])) == ("Next?",)
    assert service.suggest(continuation) == ()
    assert len(transport.calls) == 5


def test_old_continuations_still_get_bounded_suggestions() -> None:
    service, transport, _ = limited_service(['{"questions":["Next?"]}'] * 3, per_reader=1)
    old = asdict(followup_state())
    old.pop("suggestion_id", None)
    token = service.signer.serializer.dumps(old)
    state = service.signer.loads(token)
    assert service.suggest(state) == ("Next?",)
    assert service.suggest(state) == ("Next?",)
    assert service.suggest(state) == ()
    assert len(transport.calls) == 2


def test_parallel_suggestions_on_the_last_admitted_stream_still_run() -> None:
    transport = AheadTransport()
    transport.suggesting.set()
    service, state = ahead_service(transport)
    service.limiter = Limiter(RateLimit(instance_per_day=1), "s" * 32)
    assert service.suggest(state) == ()
    events = list(service.run(state, None, suggest=True))
    assert any(event.name == "suggestions" and event.data["questions"] for event in events)
    assert len(transport.calls) == 2


def test_unanswered_search_cannot_spend_past_the_instance_cap() -> None:
    transport = AheadTransport()
    transport.suggesting.set()
    service, state = ahead_service(transport)
    service.config = replace(service.config, chat_mode=True)
    service.limiter = Limiter(RateLimit(instance_per_day=1), "s" * 32)
    list(service.run(cache_state(), None))
    app = make_app(service)
    response = app.test_client().post(
        "/ai-overview/suggest", json={"token": service.signer.dumps(state)}
    )
    assert response.status_code == 200
    assert len(transport.calls) == 1
    assert response.get_json() == {"questions": []}


def test_a_follow_up_counts_once_and_suggestions_ride_on_it() -> None:
    service, transport, _ = limited_service(
        ["First [1]", '{"query": null}', "Follow-up [1]", '{"questions": ["Next?"]}'],
        per_reader=2,
    )
    done = list(service.run(cache_state(), None, reader="r"))[-1]
    continuation = service.signer.loads(done.data["token"])
    done = list(service.run(continuation, "Why?", reader="r"))[-1]
    assert done.name == "done"
    assert service.suggest(service.signer.loads(done.data["token"])) == ("Next?",)
    with pytest.raises(OverviewError) as caught:
        # The status is free; refusal still precedes the planning request.
        stream = service.run(service.signer.loads(done.data["token"]), "And?", reader="r")
        assert next(stream).name == "status"
        next(stream)
    assert caught.value.code == "rate_limited"
    assert len(transport.calls) == 4


def test_a_search_without_evidence_does_not_count() -> None:
    service, transport, _ = limited_service(["Answer"], per_reader=1)
    empty = initial_state("q?", (), "test")
    for _ in range(2):
        assert list(service.run(empty, None, reader="r"))[-1].data["code"] == (
            "insufficient_evidence"
        )
    assert list(service.run(cache_state(), None, reader="r"))[-1].name == "done"
    assert len(transport.calls) == 1


def test_custom_go_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "fake")
    service, _, transport = make_service(
        ["answer"],
        profiles={
            "test": {
                "backend": "opencode_go",
                "model": "m",
                "endpoint": "https://example.org/custom",
            }
        },
    )
    events = list(service.run(one_source_state(), None))
    assert events[-1].name == "done"
    assert len(transport.calls) == 1


def test_deep_plan_falls_back() -> None:
    service, queries, _ = make_service(["[" * 7000 + "]" * 7000, "answer"])
    assert list(service.run(followup_state(), "next"))[-1].name == "done"
    assert queries == ["initial? next"]


def test_deep_suggestions_are_empty() -> None:
    service, _, _ = make_service(["[" * 7000 + "]" * 7000])
    assert service.suggest(followup_state()) == ()


def test_busy_suggestions_are_not_cacheable(monkeypatch: pytest.MonkeyPatch) -> None:
    service, _, _ = make_service([], chat_mode=True, max_concurrent=1)
    app = make_app(service)
    token = service.signer.dumps(followup_state())

    def request() -> Any:
        return app.test_client().post("/ai-overview/suggest", json={"token": token})

    nested = []

    def ask(*args: Any) -> tuple[str, ...]:
        nested.append(request())
        return ()

    monkeypatch.setattr(service, "_ask_for_suggestions", ask)
    request()
    assert nested[0].json == {"questions": []}
    assert nested[0].headers.get("Cache-Control") == "no-store"


@pytest.mark.parametrize("limited_requests", [False, True])
def test_suggestion_capacity_is_shared(
    limited_requests: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = AheadTransport()
    service, state = ahead_service(transport)
    if limited_requests:
        service.limiter = Limiter(RateLimit(per_reader=2), "s" * 32)
    started = threading.Event()
    calls = []

    def ask(*args: Any) -> tuple[str, ...]:
        calls.append(1)
        started.set()
        transport.suggesting.wait(3)
        return ("Next?",)

    monkeypatch.setattr(service, "_ask_for_suggestions", ask)
    with ThreadPoolExecutor(1) as pool:
        standalone = pool.submit(service.suggest, followup_state())
        try:
            assert started.wait(2)
            events = list(service.run(state, None, suggest=True))
            assert [e.name for e in events][-1] == "done"
            assert not events[-1].data.get("suggesting")
            assert len(calls) == 1
        finally:
            transport.suggesting.set()
        assert standalone.result() == ("Next?",)
    assert service.suggest(followup_state()) == ("Next?",)


@pytest.mark.parametrize("reason", ["budget", "key", "writing", "preparing"])
def test_local_exit_keeps_reader_allowance(reason: str) -> None:
    service, transport, _ = limited_service(["Answer"], per_reader=1)
    original = service.config.profiles["test"]
    if reason in {"writing", "preparing"}:
        stream = cast(
            Generator[Event, None, None],
            service.run(followup_state(), "why")
            if reason == "preparing"
            else service.run(one_source_state(), None),
        )
        if reason == "writing":
            assert next(stream).name == "sources"
        assert next(stream).name == "status"
        stream.close()
    elif reason == "key":
        service.config.profiles["test"] = replace(original, backend="openai", api_key="")
        with pytest.raises(OverviewError, match="API key"):
            list(service.run(one_source_state(), None))
    else:
        service.config.profiles["test"] = replace(original, max_input_bytes=1)
        with pytest.raises(OverviewError, match="conversation is full"):
            list(service.run(followup_state(), "why"))
    assert not transport.calls
    service.config.profiles["test"] = original
    assert list(service.run(one_source_state(), None))[-1].name == "done"
    assert len(transport.calls) == 1


def test_malformed_origin_is_rejected() -> None:
    service, _, transport = make_service([])
    response = (
        make_app(service)
        .test_client()
        .post(
            "/ai-overview/stream",
            json={"token": service.signer.dumps(one_source_state())},
            headers={"Origin": "https://["},
        )
    )
    assert response.status_code == 400
    assert b"invalid_request" in response.data
    assert not transport.calls
