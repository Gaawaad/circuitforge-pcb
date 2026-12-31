"""A small HTTP client. Tests replace :func:`send` with a function that answers by itself."""

from __future__ import annotations

import ipaddress
import json
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

LARGEST_ANSWER = 8_000_000


class NetworkError(Exception):
    """The server was not reached."""


class NetworkTimeout(NetworkError):
    pass


@dataclass(frozen=True, slots=True)
class HttpRequest:
    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)  # may hold a key, so never printed
    body: Any = None  # sent as JSON, except for bytes, whose kind the headers name
    timeout: float = 60.0


@dataclass(frozen=True, slots=True)
class HttpResponse:
    status: int
    body: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)  # names in lower case

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError:
            return None


Transport = Callable[[HttpRequest], HttpResponse]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect could take the key to another server."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def send(request: HttpRequest) -> HttpResponse:
    raw_body = isinstance(request.body, bytes)
    data = request.body if raw_body or request.body is None else json.dumps(request.body).encode("utf-8")
    headers = {"Accept": "application/json", "User-Agent": "CircuitForge", **request.headers}
    if data is not None and not raw_body:
        headers["Content-Type"] = "application/json"
    raw = urllib.request.Request(request.url, data=data, headers=headers, method=request.method)
    handlers: list[Any] = [_NoRedirect()]
    if is_this_computer(request.url):
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        try:
            answer = urllib.request.build_opener(*handlers).open(raw, timeout=request.timeout)
        except urllib.error.HTTPError as exc:
            answer = exc
        with answer:
            body = answer.read(LARGEST_ANSWER + 1)
            if len(body) > LARGEST_ANSWER:
                raise NetworkError("the answer is too large")
            return HttpResponse(answer.status or 0, body, {k.lower(): v for k, v in answer.headers.items()})
    except TimeoutError as exc:
        raise NetworkTimeout(str(exc)) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise NetworkTimeout(str(exc.reason)) from exc
        if isinstance(exc.reason, ssl.SSLError):
            raise NetworkError(f"the secure connection failed: {exc.reason.reason or exc.reason}") from exc
        raise NetworkError(str(exc.reason)) from exc
    except (OSError, ValueError) as exc:
        raise NetworkError(str(exc) or type(exc).__name__) from exc


def is_this_computer(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
