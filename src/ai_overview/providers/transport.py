import json
import logging
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from typing import Any, Optional, Protocol

from .. import __version__
from ..config import Profile
from ..errors import OverviewError

USER_AGENT = f"searxng-ai-overview/{__version__}"

log = logging.getLogger(__name__)


def check_status(status: int, body: Iterable[bytes] = ()) -> None:
    if 200 <= status < 300:
        return
    # Users see a generic message; operators need the provider's reason.
    log.warning("Provider returned HTTP %s: %s", status, error_detail(body))
    if status in {401, 403}:
        raise OverviewError(
            "provider_auth", "The provider rejected access. Check its configuration."
        )
    if status == 429:
        raise OverviewError(
            "provider_limit", "The provider is busy or its usage limit was reached."
        )
    raise OverviewError("provider_error", "The provider could not complete this request.")


def error_detail(body: Iterable[bytes], limit: int = 4096) -> str:
    data = bytearray()
    try:
        for chunk in body:
            data.extend(chunk)
            if len(data) >= limit:
                break
    except Exception:
        pass
    text = bytes(data[:limit]).decode(errors="replace")
    try:
        error = json.loads(text).get("error")
        message = error.get("message") if isinstance(error, dict) else error
        if isinstance(message, str):
            return message[:300]
    except (ValueError, AttributeError, RecursionError):
        pass
    return " ".join(text.split())[:300] or "(no body)"


def remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise OverviewError("timeout", "Generation took too long. Try again.")
    return seconds


def bounded(chunks: Iterable[bytes], deadline: float) -> Iterator[bytes]:
    iterator = iter(chunks)
    while True:
        remaining(deadline)
        try:
            chunk = next(iterator)
        except StopIteration:
            remaining(deadline)
            return
        remaining(deadline)
        if isinstance(chunk, Exception):
            raise OverviewError("connection", "The provider connection was interrupted.")
        if chunk:
            yield chunk


class _BaseTransport:
    def stream(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        profile: Profile,
        *,
        deadline: Optional[float] = None,
    ) -> AbstractContextManager[Iterable[bytes]]:
        return self._request("POST", url, headers, body, profile, deadline)

    def get_json(self, url: str, profile: Profile) -> dict[str, Any]:
        # The Go catalog is public. Never send credentials to discovery requests.
        with self._request(
            "GET",
            url,
            {"User-Agent": USER_AGENT},
            None,
            replace(profile, timeout_seconds=10, read_timeout_seconds=10),
        ) as chunks:
            return read_catalog(chunks)

    def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Optional[dict[str, Any]],
        profile: Profile,
        deadline: Optional[float] = None,
    ) -> AbstractContextManager[Iterable[bytes]]:
        raise NotImplementedError


class HTTPXTransport(_BaseTransport):
    @contextmanager
    def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Optional[dict[str, Any]],
        profile: Profile,
        deadline: Optional[float] = None,
    ) -> Iterator[Iterable[bytes]]:
        import httpx

        if deadline is None:
            deadline = time.monotonic() + profile.timeout_seconds
        allowance = remaining(deadline)
        timeout = httpx.Timeout(
            min(profile.read_timeout_seconds, allowance), connect=min(10, allowance)
        )
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as client:
                with client.stream(
                    method, url, headers=headers, **({"json": body} if body is not None else {})
                ) as response:
                    check_status(response.status_code, response.iter_bytes())
                    yield bounded(response.iter_bytes(), deadline)
        except httpx.TimeoutException:
            raise OverviewError(
                "timeout", "The provider did not respond in time. Try again."
            ) from None
        except httpx.HTTPError:
            raise OverviewError("connection", "Could not connect to the provider.") from None


class SearXNGTransport(_BaseTransport):
    @contextmanager
    def _request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Optional[dict[str, Any]],
        profile: Profile,
        deadline: Optional[float] = None,
    ) -> Iterator[Iterable[bytes]]:
        from searx import network  # ty: ignore[unresolved-import]

        response = None
        previous_network = network.get_context_network()
        if deadline is None:
            deadline = time.monotonic() + profile.timeout_seconds
        allowance = remaining(deadline)
        try:
            network.set_context_network_name(profile.network)
            response, chunks = network.stream(
                method,
                url,
                headers=headers,
                **({"json": body} if body is not None else {}),
                timeout=min(profile.read_timeout_seconds, allowance),
                allow_redirects=False,
                # SearXNG's stream helper defaults to raw compressed image bytes.
                # Ask for identity so JSON/SSE arrive as readable application data.
                accept_encoding="identity",
            )
            check_status(response.status_code, chunks)
            yield bounded(chunks, deadline)
        except OverviewError:
            raise
        except Exception:
            # Network libraries can put request URLs or credentials in exceptions.
            raise OverviewError(
                "connection", "The provider connection failed or timed out."
            ) from None
        finally:
            try:
                if response is not None:
                    response.close()
            finally:
                network.THREADLOCAL.network = previous_network


class Transport(Protocol):
    def stream(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        profile: Profile,
        *,
        deadline: Optional[float] = None,
    ) -> AbstractContextManager[Iterable[bytes]]: ...


def read_catalog(chunks: Iterable[bytes]) -> dict[str, Any]:
    data = bytearray()
    for chunk in chunks:
        data.extend(chunk)
        if len(data) > 1_000_000:
            raise OverviewError("catalog", "The provider model list exceeded its size limit.")
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        raise OverviewError("catalog", "The provider returned an invalid model list.") from None
    if not isinstance(value, dict):
        raise OverviewError("catalog", "The provider returned an invalid model list.")
    return value
