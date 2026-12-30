"""Connections to AI services, all behind one interface.

To add a service, write a class with ``models`` and ``_once`` and add it to
:data:`PROVIDERS`. Services that follow the OpenAI format only need an entry.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from typing import Any
from urllib.parse import quote, urlsplit

from .http import HttpRequest, HttpResponse, NetworkError, NetworkTimeout, Transport, is_this_computer, send


class Trouble(Enum):
    KEY = auto()
    RATE = auto()
    CREDIT = auto()
    TOO_LARGE = auto()
    MODEL = auto()
    REFUSED = auto()
    SERVER = auto()
    NETWORK = auto()
    TIMEOUT = auto()
    ANSWER = auto()
    SETTINGS = auto()


class AIError(Exception):
    """Something the user should read, in plain words."""

    def __init__(self, trouble: Trouble, text: str, retry_after: float | None = None) -> None:
        super().__init__(text)
        self.trouble, self.retry_after = trouble, retry_after


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    id: str
    name: str
    url: str
    key_page: str = ""  # where a key is made
    needs_key: bool = True
    url_editable: bool = False
    #: How much design data to send at most, in characters. Free plans can allow little per minute.
    data_limit: int = 40_000
    note: str = ""


@dataclass(frozen=True, slots=True)
class Connection:
    """What the user has set for a provider."""

    provider: str
    model: str = ""
    url: str = ""  # empty: the provider's own
    timeout: float = 90.0
    key: str = field(default="", repr=False)

    @property
    def address(self) -> str:
        return (self.url or PROVIDERS[self.provider].info.url).rstrip("/")

    @property
    def local(self) -> bool:
        """Whether the data stays on this computer."""
        return is_this_computer(self.address)


@dataclass(frozen=True, slots=True)
class Message:
    role: str  # "system", "user" or "assistant"
    text: str


@dataclass(frozen=True, slots=True)
class Usage:
    sent: int | None = None  # tokens
    received: int | None = None
    #: What the service says is left, in its own words.
    left: str = ""

    def plus(self, other: Usage) -> Usage:
        def add(a: int | None, b: int | None) -> int | None:
            return None if a is None and b is None else (a or 0) + (b or 0)

        return Usage(add(self.sent, other.sent), add(self.received, other.received), other.left or self.left)


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    usage: Usage = Usage()


LONGEST_REPLY = 4096  # tokens
#: (address, model) -> which of the provider's formats it accepted
_formats: dict[tuple[str, str], int] = {}


class Provider(ABC):
    info: ProviderInfo
    #: Ways to ask for JSON, the strictest first. A service that refuses one is asked the next way.
    formats: tuple[str, ...] = ("schema", "json", "plain")

    def __init__(self, connection: Connection, transport: Transport = send) -> None:
        self.connection, self.transport = connection, transport

    # -- for the application ----------------------------------------------

    @abstractmethod
    def models(self) -> list[str]:
        """Names of the models this user can choose from."""

    def complete(self, messages: list[Message], schema: Mapping[str, Any]) -> Reply:
        if not self.connection.model:
            raise AIError(Trouble.SETTINGS, f"Choose a model for {self.info.name} in the AI settings.")
        last = len(self.formats) - 1
        known = (self.connection.address, self.connection.model)
        for number in range(_formats.get(known, 0), last + 1):
            response = self._send(self._request(messages, schema, self.formats[number]))
            if response.status == 400 and number < last and self._about_format(response):
                continue
            if response.status == 200:
                _formats[known] = number  # saves the refused attempts next time
            return self._read(self._good(response))
        raise AssertionError("unreachable")

    # -- for each service -------------------------------------------------

    @abstractmethod
    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest: ...

    @abstractmethod
    def _read(self, response: HttpResponse) -> Reply: ...

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.connection.key}"} if self.connection.key else {}

    # -- shared -----------------------------------------------------------

    def _http(self, method: str, path: str, body: Any = None) -> HttpRequest:
        address = self.connection.address
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise AIError(
                Trouble.SETTINGS, f"“{address}” is not a web address. It should start with https:// or http://."
            )
        if self.info.needs_key and not self.connection.key and address == self.info.url:
            raise AIError(Trouble.KEY, f"{self.info.name} needs an API key. Enter it in the AI settings.")
        if self.connection.key and parts.scheme == "http" and not self.connection.local:
            raise AIError(
                Trouble.SETTINGS,
                "The key was not sent, because this address is not encrypted. Use an https:// address, or remove the key.",
            )
        return HttpRequest(method, f"{address}{path}", self._headers(), body, self.connection.timeout)

    def _send(self, request: HttpRequest) -> HttpResponse:
        name = self.info.name
        try:
            return self.transport(request)
        except NetworkTimeout:
            text = f"{name} did not answer within {self.connection.timeout:g} seconds. Try again, choose a faster model, or allow more time in the AI settings."
            raise AIError(Trouble.TIMEOUT, text) from None
        except NetworkError as exc:
            hint = self._offline_hint()
            raise AIError(Trouble.NETWORK, self._clean(f"{name} could not be reached. {hint} ({exc})")) from None

    def _offline_hint(self) -> str:
        return "Check your internet connection."

    def _about_format(self, response: HttpResponse) -> bool:
        """Whether a 400 answer may be about the requested format rather than the key or the size."""
        text = self._said(response).lower()
        return "api key" not in text and "api_key" not in text and "context" not in text

    def _good(self, response: HttpResponse) -> HttpResponse:
        status = response.status
        if 200 <= status < 300:
            return response
        name, said = self.info.name, self._said(response)
        detail = f" It said: {said}" if said else ""
        low = said.lower()
        if status in (401, 403) or (status == 400 and ("api key" in low or "api_key" in low)):
            raise AIError(Trouble.KEY, f"{name} did not accept the API key. Check it in the AI settings.{detail}")
        if status == 429:
            wait = self._wait(response)
            when = f"Try again in {_duration(wait)}." if wait else "Wait a little and try again."
            text = (
                f"You have reached the limit of your {name} plan for now. {when} Sending less design data also helps."
            )
            raise AIError(Trouble.RATE, text + detail, wait)
        if status == 402:
            raise AIError(Trouble.CREDIT, f"Your {name} account has no credit left for this model.{detail}")
        if status == 413 or (status == 400 and ("context" in low or "too large" in low or "too long" in low)):
            text = f"The request is too large for this model or for your {name} plan. Select a smaller part of the design, or lower the limit in the AI settings."
            raise AIError(Trouble.TOO_LARGE, text + detail)
        if status == 404:
            model = f" “{self.connection.model}”" if self.connection.model else ""
            raise AIError(Trouble.MODEL, f"{name} does not offer the model{model}. Choose another one.{detail}")
        if 300 <= status < 400:
            raise AIError(
                Trouble.SETTINGS, f"{name} answered from another address. Check the address in the AI settings."
            )
        if status >= 500:
            raise AIError(
                Trouble.SERVER, f"{name} has a problem at the moment (code {status}). Try again later.{detail}"
            )
        raise AIError(Trouble.REFUSED, f"{name} refused the request (code {status}).{detail}")

    def _said(self, response: HttpResponse) -> str:
        body = response.json()
        if isinstance(body, list) and body:
            body = body[0]
        found: Any = ""
        if isinstance(body, dict):
            found = body.get("error") or body.get("detail") or body.get("message") or ""
            if isinstance(found, dict):
                found = found.get("message") or ""
        return self._clean(found if isinstance(found, str) else "")

    def _clean(self, text: str) -> str:
        """Short, on one line, and never with the key in it."""
        if self.connection.key:
            text = text.replace(self.connection.key, "•••")
        # Services tend to quote a part of a wrong key.
        text = re.sub(r"\b(gsk_|nvapi-|AIza|sk-)[\w*.-]+", "•••", text)
        text = " ".join(text.split())
        return text if len(text) <= 300 else text[:299] + "…"

    def _wait(self, response: HttpResponse) -> float | None:
        return _number(response.headers.get("retry-after", ""))

    def _json(self, response: HttpResponse) -> dict[str, Any]:
        body = response.json()
        if not isinstance(body, dict):
            raise AIError(Trouble.ANSWER, f"The answer of {self.info.name} could not be read.")
        return body

    def _text(self, text: Any, cut_off: bool) -> str:
        """The answer without the thoughts that some models put in front of it."""
        text = text if isinstance(text, str) else ""
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        if cut_off:
            raise AIError(
                Trouble.ANSWER, "The answer was too long and was cut off. Ask about a smaller part of the design."
            )
        if not text:
            raise AIError(Trouble.ANSWER, f"{self.info.name} sent an empty answer. Try again or choose another model.")
        return text


class OpenAIFormat(Provider):
    """Services that follow OpenAI's chat completions."""

    limit_field = "max_tokens"

    def models(self) -> list[str]:
        body = self._json(self._good(self._send(self._http("GET", "/models"))))
        found = [m for m in _dicts(body.get("data")) if m.get("active", True)]
        return sorted({m["id"] for m in found if isinstance(m.get("id"), str) and self._talks(m["id"])})

    def _talks(self, model: str) -> bool:
        """Leave out models that are plainly made for something other than conversation."""
        return not re.search(r"whisper|tts|orpheus|guard|embed|rerank|retriev|reward|parakeet|canary", model, re.I)

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        body: dict[str, Any] = {
            "model": self.connection.model,
            "messages": [{"role": m.role, "content": m.text} for m in messages],
            self.limit_field: LONGEST_REPLY,
            "temperature": 0.2,
            "stream": False,
        }
        if style == "schema":
            spec = {"name": "design_answer", "strict": True, "schema": schema}
            body["response_format"] = {"type": "json_schema", "json_schema": spec}
        elif style == "json":
            body["response_format"] = {"type": "json_object"}
        return self._http("POST", "/chat/completions", body)

    def _read(self, response: HttpResponse) -> Reply:
        body = self._json(response)
        choice = next(iter(_dicts(body.get("choices"))), {})
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        usage = body.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        text = self._text(content, choice.get("finish_reason") == "length")
        return Reply(
            text,
            Usage(_count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens")), self._left(response)),
        )

    def _left(self, response: HttpResponse) -> str:
        requests = response.headers.get("x-ratelimit-remaining-requests")
        tokens = response.headers.get("x-ratelimit-remaining-tokens")
        parts = [f"{requests} requests today"] if requests else []
        parts += [f"{tokens} tokens this minute"] if tokens else []
        return " and ".join(parts)


class Groq(OpenAIFormat):
    limit_field = "max_completion_tokens"
    info = ProviderInfo(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/keys",
        data_limit=10_000,
        note="The free plan allows few tokens per minute, so little design data is sent at a time.",
    )


class Nvidia(OpenAIFormat):
    info = ProviderInfo(
        "nvidia",
        "NVIDIA",
        "https://integrate.api.nvidia.com/v1",
        "https://build.nvidia.com",
        url_editable=True,
        note="NVIDIA describes the hosted models as a trial for evaluation, with limits that vary by model. "
        "For your own NIM server, enter its address, ending in /v1.",
    )


class Gemini(Provider):
    info = ProviderInfo(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta",
        "https://aistudio.google.com/apikey",
        note="On the unpaid tier, Google's terms allow it to use what you send to improve its products, and people may "
        "read it. Different terms apply to paid use and in the EEA, Switzerland and the UK. "
        "Do not send confidential designs on the unpaid tier.",
    )

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": self.connection.key}

    def models(self) -> list[str]:
        found: list[str] = []
        page = ""
        for _ in range(5):
            path = "/models?pageSize=200" + (f"&pageToken={quote(page)}" if page else "")
            body = self._json(self._good(self._send(self._http("GET", path))))
            for model in _dicts(body.get("models")):
                name, methods = model.get("name"), model.get("supportedGenerationMethods")
                if isinstance(name, str) and isinstance(methods, list) and "generateContent" in methods:
                    found.append(name.removeprefix("models/"))
            page = body.get("nextPageToken") or ""
            if not isinstance(page, str) or not page:
                break
        return sorted({m for m in found if not re.search(r"image|tts|audio|embed|live|robotics|veo|lyria", m)})

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        settings: dict[str, Any] = {"maxOutputTokens": 4 * LONGEST_REPLY, "temperature": 0.2}  # includes its thoughts
        if style == "schema":
            settings["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
        elif style == "json":
            settings["responseMimeType"] = "application/json"
        roles = {"user": "user", "assistant": "model"}
        body: dict[str, Any] = {
            "contents": [{"role": roles[m.role], "parts": [{"text": m.text}]} for m in messages if m.role in roles],
            "generationConfig": settings,
        }
        if system := "\n\n".join(m.text for m in messages if m.role == "system"):
            body["systemInstruction"] = {"parts": [{"text": system}]}
        return self._http("POST", f"/models/{quote(self.connection.model, safe='')}:generateContent", body)

    def _read(self, response: HttpResponse) -> Reply:
        body = self._json(response)
        choice = next(iter(_dicts(body.get("candidates"))), {})
        reason = choice.get("finishReason")
        feedback = body.get("promptFeedback")
        blocked = feedback.get("blockReason") if isinstance(feedback, dict) else None
        if blocked or reason in ("SAFETY", "RECITATION", "PROHIBITED_CONTENT", "BLOCKLIST"):
            raise AIError(Trouble.REFUSED, "Google Gemini declined to answer this request. Try to word it differently.")
        content = choice.get("content")
        parts = _dicts(content.get("parts")) if isinstance(content, dict) else []
        text = "".join(p["text"] for p in parts if isinstance(p.get("text"), str) and not p.get("thought"))
        usage = body.get("usageMetadata")
        usage = usage if isinstance(usage, dict) else {}
        thoughts = _count(usage.get("thoughtsTokenCount")) or 0
        received = _count(usage.get("candidatesTokenCount"))
        total = received + thoughts if received is not None else None
        return Reply(self._text(text, reason == "MAX_TOKENS"), Usage(_count(usage.get("promptTokenCount")), total))

    def _wait(self, response: HttpResponse) -> float | None:
        body = response.json()
        body = body[0] if isinstance(body, list) and body else body
        error = body.get("error") if isinstance(body, dict) else None
        for detail in _dicts(error.get("details")) if isinstance(error, dict) else []:
            if isinstance(delay := detail.get("retryDelay"), str):
                return _number(delay.removesuffix("s"))
        return super()._wait(response)


class Ollama(Provider):
    info = ProviderInfo(
        "ollama",
        "Ollama (on this computer)",
        "http://localhost:11434",
        "https://ollama.com/download",
        needs_key=False,
        url_editable=True,
        data_limit=20_000,
        note="Models run on your own computer, and nothing is sent elsewhere. Install Ollama and get a model first, "
        "for example with “ollama pull” in a terminal. Small models make more mistakes.",
    )
    window = 16_384  # tokens the model may see; Ollama cuts longer requests without a word

    def _offline_hint(self) -> str:
        return "Is Ollama installed and running?"

    def models(self) -> list[str]:
        body = self._json(self._good(self._send(self._http("GET", "/api/tags"))))
        names = [m.get("name") for m in _dicts(body.get("models"))]
        found = sorted(n for n in names if isinstance(n, str) and "embed" not in n)
        if not found:
            raise AIError(Trouble.MODEL, "Ollama is running but has no model yet. Get one with “ollama pull” first.")
        return found

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        body: dict[str, Any] = {
            "model": self.connection.model,
            "messages": [{"role": m.role, "content": m.text} for m in messages],
            "stream": False,
            "options": {"num_ctx": self.window, "num_predict": LONGEST_REPLY, "temperature": 0.2},
        }
        if style != "plain":
            body["format"] = schema if style == "schema" else "json"
        return self._http("POST", "/api/chat", body)

    def _read(self, response: HttpResponse) -> Reply:
        body = self._json(response)
        message = body.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        text = self._text(content, body.get("done_reason") == "length")
        return Reply(text, Usage(_count(body.get("prompt_eval_count")), _count(body.get("eval_count"))))


PROVIDERS: dict[str, type[Provider]] = {p.info.id: p for p in (Groq, Gemini, Nvidia, Ollama)}


def connect(connection: Connection, transport: Transport = send) -> Provider:
    return PROVIDERS[connection.provider](replace(connection, key=connection.key.strip()), transport)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if 0 < value < 1e6 else None


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} seconds"
    return f"{round(seconds / 60)} minutes" if seconds < 5400 else f"{round(seconds / 3600)} hours"
