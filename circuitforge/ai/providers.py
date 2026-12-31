"""Connections to AI services, all behind one interface.

To add a service, write a class with ``models`` and ``_once`` and add it to
:data:`PROVIDERS`. Services that follow the OpenAI format only need an entry.
"""

from __future__ import annotations

import base64
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum, auto
from typing import Any
from urllib.parse import quote, urlsplit

from .http import HttpRequest, HttpResponse, NetworkError, NetworkTimeout, Transport, is_this_computer, send
from .limits import Gauge, end_of_day, seconds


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
    STOPPED = auto()  # by the user
    BLIND = auto()  # the model cannot see pictures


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
    #: Whether the service's terms allow it to learn from what is sent, on a free and on a paid plan.
    trains: bool = False
    trains_paid: bool = False
    #: Models that "Automatic" looks for, the best first: for difficult questions, and for short and fast answers.
    strong: tuple[str, ...] = ()
    quick: tuple[str, ...] = ()
    seeing: tuple[str, ...] = ()  # and for pictures
    most_pictures: int = 6  # in one request
    account_label: str = ""  # set when the address contains {account}
    day_zone: str = "UTC"  # where a new day begins for daily limits
    #: What a new day allows, where the service publishes one number that it does not report with its answers.
    daily_units: tuple[int, str] | None = None


@dataclass(frozen=True, slots=True)
class Connection:
    """What the user has set for a provider."""

    provider: str
    model: str = ""
    url: str = ""  # empty: the provider's own
    account: str = ""
    timeout: float = 90.0
    key: str = field(default="", repr=False)

    @property
    def address(self) -> str:
        address = (self.url or PROVIDERS[self.provider].info.url).rstrip("/")
        return address.replace("{account}", quote(self.account.strip(), safe=""))

    @property
    def local(self) -> bool:
        """Whether the data stays on this computer."""
        return is_this_computer(self.address)


@dataclass(frozen=True, slots=True)
class Picture:
    name: str
    data: bytes = field(repr=False)
    mime: str = "image/png"

    @property
    def base64(self) -> str:
        return base64.b64encode(self.data).decode("ascii")


@dataclass(frozen=True, slots=True)
class Message:
    role: str  # "system", "user" or "assistant"
    text: str
    pictures: tuple[Picture, ...] = ()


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
        self.gauges: tuple[Gauge, ...] = ()  # what the last answer said about limits
        self.longest = LONGEST_REPLY  # tokens of an answer
        self.day_over = False  # the last refusal was about a daily limit

    # -- for the application ----------------------------------------------

    @abstractmethod
    def models(self) -> list[str]:
        """Names of the models this user can choose from."""

    def complete(self, messages: list[Message], schema: Mapping[str, Any]) -> Reply:
        if not self.connection.model:
            raise AIError(Trouble.SETTINGS, f"Choose a model for {self.info.name} in the AI settings.")
        self._check(messages)
        last = len(self.formats) - 1
        known = (self.connection.address, self.connection.model)
        for number in range(_formats.get(known, 0), last + 1):
            response = self._send(self._request(messages, schema, self.formats[number]))
            if response.status in (400, 422) and any(m.pictures for m in messages) and self._about_pictures(response):
                raise self._blind()
            if response.status == 400 and number < last and self._about_format(response):
                continue
            if response.status == 200:
                _formats[known] = number  # saves the refused attempts next time
            return self._read(self._good(response))
        raise AssertionError("unreachable")

    def _check(self, messages: list[Message]) -> None:  # noqa: B027 - most services need no such check
        """Raises when it is known before asking that the model cannot take the request."""

    def _blind(self) -> AIError:
        text = f"The model “{self.connection.model}” of {self.info.name} cannot see pictures. Choose another one for pictures in the AI settings."
        return AIError(Trouble.BLIND, text)

    def _about_pictures(self, response: HttpResponse) -> bool:
        """Whether a refusal says that the model takes text only."""
        said = self._said(response).lower()
        about = re.search(r"image|vision|multimodal|multi-modal|content must be a string|content.*valid string", said)
        return bool(about) and not re.search(r"too (?:large|big|many)|at most|exceed|size|maximum", said)

    def look_up_limits(self) -> tuple[Gauge, ...]:
        """Ask about limits that answers do not mention. Sends no design data."""
        return ()

    #: Whether :meth:`look_up_limits` has anything to ask.
    reports_limits = False

    # -- for each service -------------------------------------------------

    @abstractmethod
    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest: ...

    @abstractmethod
    def _read(self, response: HttpResponse) -> Reply: ...

    def _limits(self, response: HttpResponse) -> tuple[Gauge, ...]:
        """What an answer, good or bad, says about limits."""
        return ()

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
        if self.info.account_label and not self.connection.url and not self.connection.account.strip():
            raise AIError(
                Trouble.SETTINGS, f"{self.info.name} needs your {self.info.account_label}. Enter it in the AI settings."
            )
        if self.info.needs_key and not self.connection.key and not self.connection.url:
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
            response = self.transport(request)
            self.gauges = self._limits(response) or self.gauges
            self.day_over = response.status == 429 and self._about_the_day(response)
            return response
        except NetworkTimeout:
            text = f"{name} did not answer within {self.connection.timeout:g} seconds. Try again, choose a faster model, or allow more time in the AI settings."
            raise AIError(Trouble.TIMEOUT, text) from None
        except NetworkError as exc:
            hint = self._offline_hint()
            raise AIError(Trouble.NETWORK, self._clean(f"{name} could not be reached. {hint} ({exc})")) from None

    def _offline_hint(self) -> str:
        return "Check your internet connection."

    def _about_the_day(self, response: HttpResponse) -> bool:
        return bool(re.search(r"\b(?:per[- ]day|daily)\b", self._said(response), re.I))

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
            when = f"Try again in {duration(wait)}." if wait else "Wait a little and try again."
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
            if not found and (several := _dicts(body.get("errors"))):
                found = several[0]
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
        if (told := _number(response.headers.get("retry-after", ""))) is not None:
            return told
        return end_of_day(self.info.day_zone) - time.time() if self._about_the_day(response) else None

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
    #: Header after "x-ratelimit-limit-" and "x-ratelimit-remaining-" -> what it counts and for how long.
    limit_headers: Mapping[str, tuple[str, str]] = {}

    def _limits(self, response: HttpResponse) -> tuple[Gauge, ...]:
        found = []
        for name, (what, window) in self.limit_headers.items():
            left = _number(response.headers.get(f"x-ratelimit-remaining-{name}", ""), 0)
            most = _number(response.headers.get(f"x-ratelimit-limit-{name}", ""))
            if left is not None:
                wait = seconds(response.headers.get(f"x-ratelimit-reset-{name}", ""))
                if wait is None and window == "minute":
                    wait = 60.0
                found.append(Gauge(what, window, most, left, time.time() + wait if wait is not None else None))
        return tuple(found)

    def models(self) -> list[str]:
        body = self._json(self._good(self._send(self._http("GET", "/models"))))
        found = [m for m in _dicts(body.get("data")) if m.get("active", True)]
        return sorted({m["id"] for m in found if isinstance(m.get("id"), str) and self._talks(m["id"])})

    def _talks(self, model: str) -> bool:
        """Leave out models that are plainly made for something other than conversation."""
        return not re.search(
            r"whisper|tts|orpheus|guard|embed|rerank|retriev|reward|parakeet|canary|ocr|moderation|voxtral|transcri",
            model,
            re.I,
        )

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        body: dict[str, Any] = {
            "model": self.connection.model,
            "messages": [{"role": m.role, "content": self._content(m)} for m in messages],
            self.limit_field: self.longest,
            "temperature": 0.2,
            "stream": False,
        }
        if style == "schema":
            spec = {"name": "design_answer", "strict": True, "schema": schema}
            body["response_format"] = {"type": "json_schema", "json_schema": spec}
        elif style == "json":
            body["response_format"] = {"type": "json_object"}
        return self._http("POST", "/chat/completions", body)

    def _content(self, message: Message) -> Any:
        if not message.pictures:
            return message.text
        shown = [
            {"type": "image_url", "image_url": {"url": f"data:{p.mime};base64,{p.base64}"}} for p in message.pictures
        ]
        return [{"type": "text", "text": message.text}, *shown]

    def _read(self, response: HttpResponse) -> Reply:
        body = self._json(response)
        if not body.get("choices") and isinstance(error := body.get("error"), dict):
            # Some services report a failure of the model behind them in a good answer.
            code = error.get("code")
            code = int(str(code)) if str(code).isdecimal() and 400 <= int(str(code)) < 600 else 502
            self._good(replace(response, status=code))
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
        names = {"day": "today", "minute": "this minute"}
        return " and ".join(f"{g.left:,.0f} {g.what} {names[g.window]}" for g in self._limits(response))


class Groq(OpenAIFormat):
    limit_field = "max_completion_tokens"
    limit_headers = {"requests": ("requests", "day"), "tokens": ("tokens", "minute")}  # noqa: RUF012
    info = ProviderInfo(
        "groq",
        "Groq",
        "https://api.groq.com/openai/v1",
        "https://console.groq.com/keys",
        data_limit=10_000,
        note="Fast. Its agreement does not allow it to train models with what you send. The free plan allows few tokens "
        "per minute, so little design data is sent at a time.",
        strong=("openai/gpt-oss-120b",),
        quick=("openai/gpt-oss-20b",),
        seeing=("qwen/qwen3.8-27b",),
        most_pictures=3,
    )

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        request = super()._request(messages, schema, style)
        if "qwen3" in self.connection.model:  # long thoughts would use up the few tokens a minute
            return replace(request, body=request.body | {"reasoning_effort": "none"})
        return request


class Nvidia(OpenAIFormat):
    info = ProviderInfo(
        "nvidia",
        "NVIDIA",
        "https://integrate.api.nvidia.com/v1",
        "https://build.nvidia.com",
        url_editable=True,
        note="NVIDIA describes the hosted models as a trial for evaluation, and its trial terms are reported to allow "
        "the use of what you send to improve its products. Limits vary by model and are not published. "
        "For your own NIM server, enter its address, ending in /v1.",
        trains=True,
        trains_paid=True,
        strong=("openai/gpt-oss-120b", "meta/llama-3.3-70b-instruct"),
        quick=("openai/gpt-oss-20b", "meta/llama-3.1-8b-instruct"),
        seeing=("mistralai/mistral-medium-3.5-128b", "mistralai/mistral-small-4-119b-2603"),
        most_pictures=5,
    )


class Gemini(Provider):
    info = ProviderInfo(
        "gemini",
        "Google Gemini",
        "https://generativelanguage.googleapis.com/v1beta",
        "https://aistudio.google.com/apikey",
        note="On the unpaid tier, Google's terms allow it to use what you send to improve its products, and people may "
        "read it. Different terms apply to paid use and in the EEA, Switzerland and the UK. "
        "Do not send confidential designs on the unpaid tier. Your limits are shown in Google AI Studio, per model.",
        trains=True,
        strong=("gemini-flash-latest",),
        quick=("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest"),
        seeing=("gemini-flash-latest",),
        day_zone="Pacific",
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
        settings: dict[str, Any] = {"maxOutputTokens": 4 * self.longest, "temperature": 0.2}  # includes its thoughts
        if style == "schema":
            settings["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
        elif style == "json":
            settings["responseMimeType"] = "application/json"
        roles = {"user": "user", "assistant": "model"}
        body: dict[str, Any] = {
            "contents": [{"role": roles[m.role], "parts": self._parts(m)} for m in messages if m.role in roles],
            "generationConfig": settings,
        }
        if system := "\n\n".join(m.text for m in messages if m.role == "system"):
            body["systemInstruction"] = {"parts": [{"text": system}]}
        return self._http("POST", f"/models/{quote(self.connection.model, safe='')}:generateContent", body)

    def _parts(self, message: Message) -> list[dict[str, Any]]:
        shown = [{"inlineData": {"mimeType": p.mime, "data": p.base64}} for p in message.pictures]
        return [*shown, {"text": message.text}]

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
        if self._about_the_day(response):  # the delay it asks for is far too short then
            return end_of_day(self.info.day_zone) - time.time()
        for detail in self._details(response):
            if isinstance(delay := detail.get("retryDelay"), str):
                return _number(delay.removesuffix("s"))
        return super()._wait(response)

    def _details(self, response: HttpResponse) -> list[dict[str, Any]]:
        body = response.json()
        body = body[0] if isinstance(body, list) and body else body
        error = body.get("error") if isinstance(body, dict) else None
        return _dicts(error.get("details")) if isinstance(error, dict) else []

    def _quotas(self, response: HttpResponse) -> list[tuple[str, float | None]]:
        found = [v for d in self._details(response) for v in _dicts(d.get("violations"))]
        return [(str(v.get("quotaId", "")), _number(str(v.get("quotaValue", "")), 0)) for v in found]

    def _about_the_day(self, response: HttpResponse) -> bool:
        return any("PerDay" in name for name, _ in self._quotas(response))

    def _limits(self, response: HttpResponse) -> tuple[Gauge, ...]:
        """Google only names a limit when it is reached."""
        found = []
        for name, most in self._quotas(response) if response.status == 429 else []:
            what = "tokens" if "Token" in name else "requests"
            if "PerDay" in name:
                found.append(Gauge(what, "day", most, 0, end_of_day(self.info.day_zone)))
            elif "PerMinute" in name:
                found.append(Gauge(what, "minute", most, 0, time.time() + (self._wait(response) or 60)))
        return tuple(found)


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
        most_pictures=4,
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

    def _check(self, messages: list[Message]) -> None:
        """Ollama drops pictures without a word when a model cannot see, and the model then makes something up."""
        if not any(m.pictures for m in messages):
            return
        response = self._send(self._http("POST", "/api/show", {"model": self.connection.model}))
        body = response.json() if response.status == 200 else None
        able = body.get("capabilities") if isinstance(body, dict) else None
        if isinstance(able, list) and "vision" not in able:
            text = f"The model “{self.connection.model}” in Ollama cannot see pictures. Get one that can, for example with “ollama pull gemma4:e4b”, and choose it for pictures in the AI settings."
            raise AIError(Trouble.BLIND, text)

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        def said(m: Message) -> dict[str, Any]:
            shown = {"images": [p.base64 for p in m.pictures]} if m.pictures else {}
            return {"role": m.role, "content": m.text, **shown}

        body: dict[str, Any] = {
            "model": self.connection.model,
            "messages": [said(m) for m in messages],
            "stream": False,
            "options": {"num_ctx": self.window, "num_predict": self.longest, "temperature": 0.2},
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


class Zai(OpenAIFormat):
    formats = ("json", "plain")
    info = ProviderInfo(
        "zai",
        "Z.ai (GLM)",
        "https://api.z.ai/api/paas/v4",
        "https://z.ai/manage-apikey/apikey-list",
        note="GLM-4.7-Flash and GLM-4.5-Flash are free. For its API, Z.ai states that it does not train models with what "
        "you send, except to prevent abuse. It does not say whether that differs for free models, and it does not "
        "publish their limits.",
        strong=("glm-4.7-flash", "glm-4.5-flash"),
        quick=("glm-4.7-flash", "glm-4.5-flash"),
        seeing=("glm-4.6v-flash", "glm-5.3-flash"),
    )

    def models(self) -> list[str]:
        try:
            found = super().models()
        except AIError as exc:
            if exc.trouble is not Trouble.MODEL:  # there is no list to ask for
                raise
            found = []
        return sorted({*found, *self.info.strong, *self.info.seeing[:1]})

    def _request(self, messages: list[Message], schema: Mapping[str, Any], style: str) -> HttpRequest:
        request = super()._request(messages, schema, style)
        return replace(request, body=request.body | {"thinking": {"type": "disabled"}})

    def _good(self, response: HttpResponse) -> HttpResponse:
        body = response.json() if response.status == 429 else None
        error = body.get("error") if isinstance(body, dict) else None
        # It uses the code for "too many requests" also for an empty account and for models outside a plan.
        if isinstance(error, dict) and str(error.get("code")) in ("1113", "1309", "1311", "1314", "1315"):
            return super()._good(replace(response, status=402))
        return super()._good(response)


class Cloudflare(OpenAIFormat):
    info = ProviderInfo(
        "cloudflare",
        "Cloudflare Workers AI",
        "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
        "https://dash.cloudflare.com/profile/api-tokens",
        data_limit=20_000,
        note="10,000 free “neurons” a day, which is Cloudflare's own unit of work. Cloudflare states that it does not use "
        "what you send to train models. Make a token with the Workers AI permission.",
        strong=("@cf/openai/gpt-oss-120b",),
        quick=("@cf/openai/gpt-oss-20b",),
        seeing=("@cf/qwen/qwen3.8-27b",),
        account_label="account ID",
        daily_units=(10_000, "neurons"),
    )

    def models(self) -> list[str]:
        request = self._http("GET", "/models/search?per_page=100&task=Text%20Generation")
        request = replace(request, url=request.url.replace("/ai/v1/models/", "/ai/models/"))
        body = self._json(self._good(self._send(request)))
        names = (m.get("name") for m in _dicts(body.get("result")))
        return sorted({n for n in names if isinstance(n, str) and self._talks(n)})


#: Neurons for a million tokens sent and received, from Cloudflare's price list of 2026-12-30.
NEURONS = {
    "@cf/openai/gpt-oss-120b": (31_818, 68_182),
    "@cf/openai/gpt-oss-20b": (18_182, 27_273),
    "@cf/zai-org/glm-4.7-flash": (5_500, 36_400),
    "@cf/meta/llama-3.3-70b-instruct-fp8-fast": (26_668, 204_805),
}


class Mistral(OpenAIFormat):
    limit_headers = {"req-minute": ("requests", "minute"), "tokens-minute": ("tokens", "minute")}  # noqa: RUF012
    info = ProviderInfo(
        "mistral",
        "Mistral",
        "https://api.mistral.ai/v1",
        "https://console.mistral.ai/api-keys",
        note="The free plan needs a phone number. Mistral may train models with what you send on it. You can switch that "
        "off in its admin panel, under Privacy.",
        trains=True,
        trains_paid=True,
        strong=("mistral-medium-latest", "mistral-large-latest"),
        quick=("mistral-small-latest",),
        seeing=("mistral-medium-latest", "mistral-large-latest", "mistral-small-latest"),
    )


class OpenRouter(OpenAIFormat):
    reports_limits = True
    info = ProviderInfo(
        "openrouter",
        "OpenRouter (free models)",
        "https://openrouter.ai/api/v1",
        "https://openrouter.ai/keys",
        note="Passes requests on to changing free models of other companies, some of which may train models with what you "
        "send. Its privacy settings can exclude those. 50 requests a day, or 1,000 after buying 10 credits once.",
        trains=True,
        trains_paid=True,
        strong=("openrouter/free",),
        quick=("openrouter/free",),
        seeing=("openrouter/free",),
    )

    def models(self) -> list[str]:
        return [m for m in super().models() if m.endswith(":free") or m == "openrouter/free"]

    def look_up_limits(self) -> tuple[Gauge, ...]:
        body = self._json(self._good(self._send(self._http("GET", "/key"))))
        data = body.get("data")
        day = data.get("free_model_daily_requests") if isinstance(data, dict) else None
        if not isinstance(day, dict):
            return ()
        most, left = _count(day.get("limit")), _count(day.get("remaining"))
        return (Gauge("requests", "day", most, left, end_of_day("UTC")),) if left is not None else ()


STRONG, QUICK, SEEING = "strong", "quick", "seeing"
PROVIDERS: dict[str, type[Provider]] = {
    p.info.id: p for p in (Ollama, Groq, Gemini, Zai, Cloudflare, Mistral, Nvidia, OpenRouter)
}


def automatic_model(info: ProviderInfo, grade: str, offered: list[str]) -> str:
    """The model to use when the user leaves the choice open, or nothing when none is known to fit."""
    wanted = {QUICK: info.quick, SEEING: info.seeing}.get(grade, info.strong)
    if grade == SEEING and offered:
        return next((m for m in (*wanted, *offered) if m in offered and (m in wanted or can_see(m))), "")
    if not offered:
        return wanted[0] if wanted else ""
    if not wanted:
        return offered[0]
    return next((m for m in wanted if m in offered), "")


#: Families whose models take pictures, as far as their names tell.
_SEES = re.compile(
    r"gemma-?[34]|vision|[-_:/]vl\b|\dvl\b|vl[-:]|glm-\d(?:\.\d)?v|qwen3\.[5-9]|llama-?4|llava|pixtral|moondream|minicpm-v|"
    r"gemini|mistral-(?:small|medium|large)|mistral-small3|ministral-3|granite.*vision",
    re.I,
)
_SMALL_GEMMA = re.compile(r"gemma-?3:(?:270m|1b)|gemma-?3n", re.I)  # these read text only


def can_see(model: str) -> bool:
    """Whether a model is known to take pictures. Others may as well."""
    return bool(_SEES.search(model)) and not _SMALL_GEMMA.search(model)


def seeing_model(info: ProviderInfo, best: str, offered: list[str]) -> str:
    """The model for pictures while the choice is open: the one for difficult questions, when it can see."""
    return best if can_see(best) else automatic_model(info, SEEING, offered)


def connect(connection: Connection, transport: Transport = send) -> Provider:
    return PROVIDERS[connection.provider](replace(connection, key=connection.key.strip()), transport)


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _number(text: str, least: float = 1e-9) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if least <= value < 1e10 else None


def duration(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} seconds"
    return f"{round(seconds / 60)} minutes" if seconds < 5400 else f"{round(seconds / 3600)} hours"
