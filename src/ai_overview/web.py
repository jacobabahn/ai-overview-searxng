import json
import logging
from collections.abc import Iterator
from dataclasses import asdict
from threading import BoundedSemaphore, Lock
from typing import Any, Optional
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Flask,
    Response,
    after_this_request,
    jsonify,
    render_template,
    request,
    stream_with_context,
)
from markupsafe import Markup

from .catalog import ModelCatalog
from .errors import OverviewError
from .limits import READER_COOKIE, READER_COOKIE_SECONDS
from .models import Conversation, Event
from .service import GenerationService
from .state import MAX_STATE_BYTES

log = logging.getLogger(__name__)


def sse_event(event: Event) -> str:
    return f"event: {event.name}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


def register(
    app: Flask, service: GenerationService, catalog: Optional[ModelCatalog] = None
) -> None:
    catalog = catalog or ModelCatalog(service.config)
    bp = Blueprint(
        "ai_overview",
        __name__,
        url_prefix="/ai-overview",
        static_folder="static",
        template_folder="templates",
    )
    slots = BoundedSemaphore(service.config.max_concurrent)
    # Suggestions are optional extras with their own bound, so they never make an answer busy.
    suggestion_slots = BoundedSemaphore(service.config.max_concurrent)

    @bp.post("/models")
    def models() -> Response:
        try:
            body = _json_request({"token"})
            service.signer.loads(body.get("token"))
            if not service.config.model_picker:
                raise OverviewError("invalid_request", "The model picker is disabled.")
            result = catalog.list()
            response = jsonify(asdict(result))
            response.headers["Cache-Control"] = "no-store"
            return response
        except OverviewError as error:
            return _json_error(error)

    @bp.post("/select")
    def select() -> Response:
        try:
            body = _json_request({"token", "profile", "model", "thinking"})
            state = service.signer.loads(body.get("token"))
            selected = catalog.select(
                state, body.get("profile"), body.get("model"), body.get("thinking")
            )
            response = jsonify(token=service.signer.dumps(selected))
            response.headers["Cache-Control"] = "no-store"
            return response
        except OverviewError as error:
            return _json_error(error)

    @bp.post("/suggest")
    def suggest() -> Response:
        try:
            body = _json_request({"token"})
            state = service.signer.loads(body.get("token"))
            # Suggestions are part of chat mode, so both settings must allow them.
            if not (service.config.chat_mode and service.config.follow_up_suggestions):
                raise OverviewError("invalid_request", "Follow-up suggestions are disabled.")
        except OverviewError as error:
            return _json_error(error)
        if not suggestion_slots.acquire(blocking=False):
            response = jsonify(questions=[])
            response.headers["Cache-Control"] = "no-store"
            return response
        try:
            questions = service.suggest(state)
        except OverviewError:
            questions = ()
        except Exception as error:
            log.warning("Suggestions failed (%s)", type(error).__name__)
            questions = ()
        finally:
            suggestion_slots.release()
        response = jsonify(questions=list(questions))
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.post("/stream")
    def stream() -> Response:
        try:
            body = _json_request({"token", "question", "client", "fresh", "suggest"})
            client = body.get("client")
            fresh = body.get("fresh", False)
            suggest = body.get("suggest", False)
            if (
                (client is not None and (not isinstance(client, str) or not 0 < len(client) <= 64))
                or type(fresh) is not bool
                or type(suggest) is not bool
            ):
                raise OverviewError("invalid_request", "Invalid request.")
            suggest = suggest and service.config.chat_mode and service.config.follow_up_suggestions
            state = service.signer.loads(body.get("token"))
            question = body.get("question")
            if question is not None:
                if not isinstance(question, str) or not question.strip() or len(question) > 2000:
                    raise OverviewError(
                        "invalid_request", "Enter a question under 2,000 characters."
                    )
                question = question.strip()
            # Cached answers cost nothing, so they bypass the concurrency and request limits.
            hit = service.replay(state, question, client, fresh)
        except OverviewError as error:
            return _error_response(error, 403 if error.code == "invalid_state" else 400)
        if hit:
            return _stream_response(sse_event(event) for event in hit)
        reader, known = "", True
        if service.limiter:
            reader, known = service.limiter.reader(
                request.cookies.get(READER_COOKIE), request.remote_addr
            )
        if not slots.acquire(blocking=False):
            return _error_response(
                OverviewError("busy", "AI Summary is busy. Try again shortly."), 429
            )
        lease = Lock()

        def release() -> None:
            # Runs from the generator and on response close; only the first call frees the slot.
            if lease.acquire(blocking=False):
                slots.release()

        def generate() -> Iterator[str]:
            try:
                yield ": connected\n\n"
                for event in service.run(state, question, client, suggest, reader):
                    yield sse_event(event)
                    # Suggestions may follow a finished answer; they don't hold its slot.
                    if event.name == "done":
                        release()
            except OverviewError as error:
                yield sse_event(Event("error", {"code": error.code, "message": error.message}))
            except Exception as error:
                # Record only the exception class, never provider bodies, queries, or keys.
                log.warning("Overview failed (%s)", type(error).__name__)
                yield sse_event(
                    Event(
                        "error", {"code": "internal", "message": "The overview failed. Try again."}
                    )
                )
            finally:
                release()

        response = _stream_response(generate())
        # A response closed before its body is read never starts generate().
        response.call_on_close(release)
        if not known:
            # This turn counts against the address; later ones against the browser.
            _issue_reader(service, response)
        return response

    app.register_blueprint(bp)


def _stream_response(body: Iterator[str]) -> Response:
    return Response(
        stream_with_context(body),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "X-Content-Type-Options": "nosniff",
        },
    )


def render_panel(service: GenerationService, state: Conversation) -> Markup:
    profile = service.config.profiles[state.profile]
    limiter = service.limiter
    if limiter and limiter.per_reader:
        _, known = limiter.reader(request.cookies.get(READER_COOKIE), request.remote_addr)
        if not known:
            # Issued with the results page, so even the first overview counts per browser.
            @after_this_request
            def issue(response: Response) -> Response:
                _issue_reader(service, response)
                return response

    return Markup(
        render_template(
            "overview.html",
            token=service.signer.dumps(state),
            model_picker=service.config.model_picker,
            chat_mode=service.config.chat_mode,
            follow_up_suggestions=service.config.chat_mode and service.config.follow_up_suggestions,
            profile=state.profile,
            model=state.model or profile.model,
        )
    )


def _issue_reader(service: GenerationService, response: Response) -> None:
    """Give the browser a signed reader identity.

    Its path is SearXNG's root: the results page must see it too, or every search
    would hand out a new one.
    """
    limiter = service.limiter
    if not (limiter and limiter.per_reader):
        return
    response.set_cookie(
        READER_COOKIE,
        limiter.new_reader_cookie(),
        max_age=READER_COOKIE_SECONDS,
        path=request.script_root or "/",
        secure=request.is_secure,
        httponly=True,
        samesite="Lax",
    )


def _json_request(allowed: set[str]) -> dict[str, Any]:
    _same_origin()
    request.max_content_length = MAX_STATE_BYTES + 10000
    body = request.get_json(silent=True) if request.is_json else None
    if not isinstance(body, dict) or set(body) - allowed:
        raise OverviewError("invalid_request", "Invalid request.")
    return body


def _json_error(error: OverviewError) -> Response:
    response = jsonify(code=error.code, message=error.message)
    response.status_code = 403 if error.code == "invalid_state" else 400
    response.headers["Cache-Control"] = "no-store"
    return response


def _error_response(error: OverviewError, status: int) -> Response:
    return Response(
        sse_event(Event("error", {"code": error.code, "message": error.message})),
        status=status,
        mimetype="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )


def _same_origin() -> None:
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        raise OverviewError("invalid_request", "Use the overview from your search page.")
    origin = request.headers.get("Origin")
    expected = urlsplit(request.host_url)
    actual = urlsplit(origin) if origin else None
    if actual and (actual.scheme, actual.netloc) != (expected.scheme, expected.netloc):
        raise OverviewError("invalid_request", "Use the overview from your search page.")
