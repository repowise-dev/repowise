"""One JSON request against a code host's REST API, retried the way a CI poster needs.

The GitLab, Azure DevOps and Bitbucket posters behind ``repowise ci-summary``
share this. A busy or briefly failing host (429, a 5xx, a dropped connection)
is retried with backoff; see :meth:`ForgeApi._send`. Redirects are never
followed, so the token goes only to the API root the caller named. Errors raise
:attr:`ForgeApi.error` with a message that says what to check and never quotes
the request headers.
"""

from __future__ import annotations

import ssl
import time
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, ClassVar, Self, TypeVar
from urllib.parse import urlsplit

import httpx

from repowise.core.redaction import redact_secrets

#: Answers worth one more try: a busy or briefly failing host.
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
#: Methods safe to send twice. A POST that timed out or met a 5xx may have
#: landed, and sending it again would post a second comment.
_IDEMPOTENT = frozenset({"GET", "HEAD", "PUT", "PATCH", "DELETE"})
#: Seconds before each retry; a ``Retry-After`` wins, clamped to the cap.
_BACKOFF = (1.0, 4.0)
_RETRY_AFTER_CAP = 30.0
#: Failures that clear up on their own: a timeout, a dropped or broken answer.
#: A proxy or URL scheme error would only repeat.
_TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


class ForgeApiError(Exception):
    """A request failed; ``status`` is the HTTP status, ``None`` when unreachable."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(redact_secrets(message))
        self.status = status


class ForgeApi:
    """Requests against one API root. A host subclass names itself and its hints.

    *transport* stands in for the network in tests.
    """

    #: The host's name in messages.
    label = "The code host"
    error: type[ForgeApiError] = ForgeApiError
    #: Messages for statuses worth explaining; ``{path}`` is filled in.
    status_hints: ClassVar[Mapping[int, str]] = {}
    #: What to check when an answer is not JSON.
    not_json_hint = "check the API URL"

    def __init__(
        self,
        api_url: str,
        headers: Mapping[str, str],
        *,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        secrets: Iterable[str] = (),
    ) -> None:
        self.api_url = api_url.rstrip("/")
        #: The token in every form it is sent in, blanked from any message.
        # Shorter than any real token: blanking it would garble the message.
        self._secrets = tuple(s for s in secrets if len(s) >= 8)
        self._http = httpx.Client(
            headers=dict(headers), timeout=timeout, transport=transport, follow_redirects=False
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        """The decoded JSON of ``<api_url>/<path>``; raises :attr:`error`."""
        return self.decode(self.send(method, self.url(path), path, params, json), path)

    def url(self, path: str) -> str:
        return f"{self.api_url}/{path.lstrip('/')}"

    def on_this_host(self, url: str) -> str:
        """*url* (a next-page link from an answer) when it is on the API's own origin."""
        a, b = urlsplit(url), urlsplit(self.api_url)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc):
            raise self.error(self._redact(f"{self.label} sent a next page on another host: {url}"))
        return url

    def send(
        self,
        method: str,
        url: str,
        path: str,
        params: Mapping[str, Any] | None,
        json: Any,
    ) -> httpx.Response:
        """One request, retried after a busy answer or a dropped connection.

        429 and a connection that never opened are retried for every method:
        the host did nothing. A 5xx, a timeout or a broken answer is retried
        only for idempotent methods: a POST may have landed.
        """
        idempotent = method.upper() in _IDEMPOTENT
        for wait in (*_BACKOFF, None):
            try:
                response = self._http.request(method, url, params=params, json=json)
            except httpx.InvalidURL as exc:
                raise self.error(f"{self.label}'s API URL {self.api_url} is not valid.") from exc
            except httpx.HTTPError as exc:
                if wait is None or not _worth_retrying(idempotent, exc=exc):
                    raise self.error(
                        self._redact(f"Could not reach {self.label} at {self.api_url}: {exc}")
                    ) from exc
                time.sleep(wait)
                continue
            if wait is None or not _worth_retrying(idempotent, status=response.status_code):
                break
            time.sleep(_retry_wait(response, wait))
        if response.is_success:
            return response
        raise self._failure(response, method, path)

    def decode(self, response: httpx.Response, path: str) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise self.error(
                f"{self.label}'s answer to {path} was not JSON: {self.not_json_hint}."
            ) from exc

    def _failure(self, response: httpx.Response, method: str, path: str) -> ForgeApiError:
        status = response.status_code
        if status in self.status_hints:
            return self.error(self.status_hints[status].format(path=path), status)
        reason = self._redact(_reason(response))
        return self.error(f"{self.label} answered {status} to {method} {path}: {reason}", status)

    def _redact(self, text: str) -> str:
        """*text* without the token: a host or proxy can echo a request into its answer."""
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text


def _worth_retrying(idempotent: bool, *, status: int = 0, exc: Exception | None = None) -> bool:
    if exc is not None:
        if _is_tls_failure(exc):
            return False  # a bad certificate or handshake fails the same way every time
        never_sent = isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
        return never_sent or (idempotent and isinstance(exc, _TRANSIENT))
    return status == 429 or (idempotent and status in _RETRY_STATUSES)


def _is_tls_failure(exc: BaseException) -> bool:
    """httpx raises a TLS handshake or certificate failure as ConnectError; the
    ssl error sits in the exception chain."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLError):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _retry_wait(response: httpx.Response, backoff: float) -> float:
    """The host's ``Retry-After`` in seconds, clamped to the cap, else *backoff*.

    Parsed here, not with the LLM providers' ``parse_retry_after``: that one
    drops a value over 600 s, and a long ask should wait the cap, not 1 s.
    """
    header = response.headers.get("Retry-After", "")
    try:
        asked = float(header)
    except ValueError:
        try:  # the HTTP-date form
            asked = (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError):
            return backoff
    return min(asked, _RETRY_AFTER_CAP) if asked > 0 else backoff


def _reason(response: httpx.Response) -> str:
    """The host's own message, else the start of the body."""
    try:
        doc = response.json()
    except ValueError:
        return redact_secrets(response.text)[:200] or response.reason_phrase
    if isinstance(doc, dict):
        reason = (
            doc.get("message")
            or doc.get("error_description")
            or doc.get("error")
            or _first_error(doc.get("errors"))
        )
        if isinstance(reason, dict):  # Bitbucket Cloud: {"error": {"message": ...}}
            reason = reason.get("message") or reason
        if reason:
            return str(reason)
    return redact_secrets(str(doc))[:200]


def _first_error(errors: Any) -> Any:
    """Bitbucket Data Center's ``{"errors": [{"message": ...}]}``."""
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        return errors[0].get("message")
    return None


#: Answers to an edit that mean "not this comment": another account wrote it
#: (403), or it was deleted (404).
NOT_OURS = frozenset({403, 404})

C = TypeVar("C")


def edit_own_or_post(
    candidates: Iterable[C],
    *,
    previous: Callable[[C], str],
    render: Callable[[str | None], str],
    edit: Callable[[C, str], Any],
    post: Callable[[str], Any],
    not_ours: frozenset[int] = NOT_OURS,
) -> tuple[Any, bool]:
    """Edit the first of *candidates* this token may edit, or post a new comment.

    Anyone can post a comment that starts with the marker. Where only a
    comment's author may edit it, the host decides which one is ours: an edit
    refused with a status in *not_ours* moves on to the next candidate, and no
    call has to name the token's own account. Where a privileged token may edit
    other people's comments (GitLab), *candidates* must already be the token's
    own. *render* gets the candidate's body as the previous run, so
    findings resolved since then are counted. Returns the answer and whether
    it was posted. A failure other than "not ours" raises.
    """
    for candidate in candidates:
        try:
            return edit(candidate, render(previous(candidate))), False
        except ForgeApiError as exc:
            if exc.status not in not_ours:
                raise
    return post(render(None)), True
