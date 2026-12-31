"""The assistant without its window: services, answers, context and proposals. Nothing here uses the network."""

from __future__ import annotations

import http.server
import json
import logging
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from circuitforge.ai import http as web
from circuitforge.ai import keys, prompts, providers
from circuitforge.ai.answers import ACTIONS, SCHEMA, BadAnswer, Change, parse, problems
from circuitforge.ai.context import Design, Scope, build_context
from circuitforge.ai.http import HttpRequest, HttpResponse, NetworkError, NetworkTimeout, is_this_computer
from circuitforge.ai.prompts import Exchange, Task, ask, messages
from circuitforge.ai.proposals import moved_parts, plan, shortcomings
from circuitforge.ai.providers import PROVIDERS, AIError, Connection, Message, Trouble, connect
from circuitforge.core import project
from circuitforge.core.model import INFO_ID, Board, Component, Trace
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import Schematic

KEY = "secret-key-123456"
GOOD = {"reply": "Fine.", "findings": [], "changes": []}
EXAMPLE = Path(__file__).parents[1] / "examples" / "555-led-blinker.cforge"


@pytest.fixture(autouse=True)
def _forget_formats():
    providers._formats.clear()


@pytest.fixture(scope="module")
def example():
    return project.load(EXAMPLE)


@pytest.fixture
def design(example):
    return Design(example.board, example.schematic)


class Service:
    """Answers in turn and remembers what was asked."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def reply(status=200, body=None, **headers) -> HttpResponse:
    return HttpResponse(status, json.dumps(body).encode(), {k.replace("_", "-"): v for k, v in headers.items()})


def said(provider: str, text: str) -> HttpResponse:
    if provider == "gemini":
        body = {
            "candidates": [
                {"content": {"parts": [{"text": "hm", "thought": True}, {"text": text}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 2},
        }
    elif provider == "ollama":
        body = {"message": {"content": text}, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 7}
    else:
        body = {
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 7},
        }
    return reply(200, body)


def link(provider: str, service, **more):
    key = KEY if PROVIDERS[provider].info.needs_key else ""
    account = "acc" if PROVIDERS[provider].info.account_label else ""
    return connect(Connection(provider, **{"model": "some/model", "key": key, "account": account, **more}), service)


ASKED = [Message("system", "Rules"), Message("user", "One"), Message("assistant", "Two"), Message("user", "Three")]


# -- services -------------------------------------------------------------------


@pytest.mark.parametrize("name", PROVIDERS)
def test_a_question_reaches_every_service(name):
    service = Service(said(name, "<think>so</think>  hello "))
    answer = link(name, service).complete(ASKED, SCHEMA)
    assert (answer.text, answer.usage.sent, answer.usage.received) == ("hello", 10, 7)
    [request] = service.requests
    body = request.body
    assert request.method == "POST" and request.timeout == 90
    assert KEY not in request.url and KEY not in repr(request) and KEY not in json.dumps(body)
    if name == "gemini":
        assert request.url == PROVIDERS[name].info.url + "/models/some%2Fmodel:generateContent"
        assert request.headers == {"x-goog-api-key": KEY}
        assert body["systemInstruction"] == {"parts": [{"text": "Rules"}]}
        assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
        asked = body["generationConfig"]["responseFormat"]["text"]
        assert asked == {"mimeType": "APPLICATION_JSON", "schema": SCHEMA}
    elif name == "ollama":
        assert request.url == "http://localhost:11434/api/chat" and request.headers == {}
        assert body["format"] == SCHEMA and body["stream"] is False
        assert body["options"]["num_ctx"] * 3 > PROVIDERS[name].info.data_limit
    else:
        assert request.url == PROVIDERS[name].info.url.replace("{account}", "acc") + "/chat/completions"
        assert request.headers == {"Authorization": f"Bearer {KEY}"}
        assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "user"]
        if name == "zai":  # it only knows the simpler form
            assert body["response_format"] == {"type": "json_object"} and body["thinking"] == {"type": "disabled"}
        else:
            assert body["response_format"]["json_schema"]["schema"] == SCHEMA
        assert ("max_completion_tokens" in body) == (name == "groq")


def test_lists_of_models():
    groq = Service(
        reply(
            body={"data": [{"id": "b"}, {"id": "a", "active": True}, {"id": "x", "active": False}, {"id": "whisper-1"}]}
        )
    )
    assert link("groq", groq).models() == ["a", "b"]

    def page(name, **more):
        return {"models": [{"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]}], **more}

    gemini = Service(reply(body=page("two", nextPageToken="p&2")), reply(body=page("one")))
    assert link("gemini", gemini).models() == ["one", "two"]
    assert gemini.requests[1].url.endswith("&pageToken=p%262")
    ollama = Service(
        reply(body={"models": [{"name": "llama"}, {"name": "nomic-embed-text"}]}), reply(body={"models": []})
    )
    assert link("ollama", ollama).models() == ["llama"]
    with pytest.raises(AIError, match="no model yet"):
        link("ollama", ollama).models()


def test_a_format_that_a_model_refuses_is_replaced_and_remembered():
    no = reply(400, {"error": {"message": "This model does not support response format json_schema"}})
    service = Service(no, no, said("groq", "hi"), said("groq", "hi"))
    for _ in range(2):
        link("groq", service).complete(ASKED, SCHEMA)
    kinds = [r.body.get("response_format", {}).get("type") for r in service.requests]
    assert kinds == ["json_schema", "json_object", None, None]


@pytest.mark.parametrize("name", PROVIDERS)
@pytest.mark.parametrize(
    ("answer", "trouble", "words"),
    [
        (reply(401, {"error": {"message": f"Bad key {KEY} given"}}), Trouble.KEY, "did not accept"),
        (reply(400, {"error": {"message": "API key not valid"}}), Trouble.KEY, "did not accept"),
        (reply(402, {"detail": "no credits"}), Trouble.CREDIT, "no credit"),
        (reply(404, {"error": "model not found"}), Trouble.MODEL, "some/model"),
        (reply(413, None), Trouble.TOO_LARGE, "smaller part"),
        (reply(400, {"error": {"message": "exceeds the context window"}}), Trouble.TOO_LARGE, "smaller part"),
        (reply(429, None, retry_after="42"), Trouble.RATE, "42 seconds"),
        (reply(429, None), Trouble.RATE, "Wait a little"),
        (reply(302, None, location="https://elsewhere"), Trouble.SETTINGS, "another address"),
        (reply(422, {"detail": [1]}), Trouble.REFUSED, "422"),
        (HttpResponse(503, b"<html>"), Trouble.SERVER, "503"),
        (HttpResponse(200, b"<html>"), Trouble.ANSWER, "could not be read"),
        (reply(200, {"choices": "x", "candidates": 3, "message": []}), Trouble.ANSWER, "empty answer"),
        (NetworkTimeout("slow"), Trouble.TIMEOUT, "within 90 seconds"),
        (NetworkError(f"no route {KEY}"), Trouble.NETWORK, "could not be reached"),
    ],
)
def test_failures_are_explained(name, answer, trouble, words, caplog):
    with pytest.raises(AIError) as found:
        link(name, Service(answer)).complete(ASKED, SCHEMA)
    assert found.value.trouble is trouble and words in str(found.value)
    if PROVIDERS[name].info.needs_key:
        assert KEY not in str(found.value) + caplog.text


def test_more_service_details():
    late = reply(429, {"error": {"message": "Quota", "details": [{"@type": "x"}, {"retryDelay": "130s"}]}})
    with pytest.raises(AIError, match="2 minutes") as found:
        link("gemini", Service(late)).complete(ASKED, SCHEMA)
    assert found.value.retry_after == 130
    with pytest.raises(AIError) as found:
        link("groq", Service(reply(401, {"error": {"message": "Wrong: gsk_abc***9"}}))).complete(ASKED, SCHEMA)
    assert "gsk_" not in str(found.value)
    cut = reply(200, {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]})
    with pytest.raises(AIError, match="cut off"):
        link("nvidia", Service(cut)).complete(ASKED, SCHEMA)
    with pytest.raises(AIError, match="declined"):
        link("gemini", Service(reply(200, {"promptFeedback": {"blockReason": "OTHER"}}))).complete(ASKED, SCHEMA)
    left = replace(said("groq", "x"), headers={"x-ratelimit-remaining-requests": "9"})
    assert link("groq", Service(left)).complete(ASKED, SCHEMA).usage.left == "9 requests today"


def test_nothing_is_sent_with_unsuitable_settings():
    for name, more, words in (
        ("groq", {"key": ""}, "needs an API key"),
        ("groq", {"model": ""}, "Choose a model"),
        ("nvidia", {"url": "http://nim.example/v1"}, "not encrypted"),
        ("nvidia", {"url": "nim.example"}, "not a web address"),
        ("ollama", {"url": "file:///etc/passwd"}, "not a web address"),
    ):
        service = Service()
        with pytest.raises(AIError, match=words):
            link(name, service, **more).complete(ASKED, SCHEMA)
        assert not service.requests
    own = Service(said("nvidia", "ok"))
    link("nvidia", own, url="http://127.0.0.1:8000/v1/", key="").complete(ASKED, SCHEMA)
    assert own.requests[0].url == "http://127.0.0.1:8000/v1/chat/completions" and own.requests[0].headers == {}


def test_which_addresses_are_this_computer():
    for url in ("http://localhost:11434", "http://127.0.0.1", "http://[::1]:80/x"):
        assert is_this_computer(url)
    for url in ("http://localhost.example.com", "http://192.168.1.4", "https://127.0.0.1.example", "", "localhost"):
        assert not is_this_computer(url)


def test_the_real_client_against_a_server_on_this_computer():
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            seen.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(size))))
            if self.path == "/slow":
                threading.Event().wait(1)
            self.send_response({"/moved": 302, "/busy": 429}.get(self.path, 200))
            self.send_header("Location", "/target")
            self.send_header("Retry-After", "7")
            self.end_headers()
            self.wfile.write(b'{"a": 1}')

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(path, timeout=5.0):
        return web.send(HttpRequest("POST", base + path, {"Authorization": "k"}, {"ü": 1}, timeout))

    try:
        assert post("/ok").json() == {"a": 1} and seen[0] == ("/ok", "k", {"ü": 1})
        assert post("/moved").status == 302 and len(seen) == 2  # the key does not follow a redirect
        assert (post("/busy").status, post("/busy").headers["retry-after"]) == (429, "7")
        with pytest.raises(NetworkTimeout):
            post("/slow", 0.2)
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(NetworkError):
        post("/ok", 2)


# -- keys -----------------------------------------------------------------------


class Ring:
    def __init__(self, broken=False):
        self.kept, self.broken = {}, broken

    def _check(self):
        if self.broken:
            raise RuntimeError(f"broken with {KEY}")

    def get_password(self, service, name):
        self._check()
        return self.kept.get((service, name))

    def set_password(self, service, name, key):
        self._check()
        self.kept[service, name] = key

    def delete_password(self, service, name):
        del self.kept[service, name]


def test_keys_are_kept_by_the_operating_system(monkeypatch):
    ring = Ring()
    monkeypatch.setattr(keys, "_system_ring", lambda: ring)
    store = keys.KeyStore()
    assert store.lasting and store.set("groq", f" {KEY} ") and keys.KeyStore().get("groq") == KEY
    assert store.set("groq", "") and store.get("groq") == "" and not ring.kept
    assert store.set("groq", "")


@pytest.mark.parametrize("ring", [None, Ring(broken=True)])
def test_keys_without_credential_storage_last_until_the_end(monkeypatch, caplog, ring):
    monkeypatch.setattr(keys, "_system_ring", lambda: ring)
    store = keys.KeyStore()
    with caplog.at_level(logging.DEBUG):
        assert not store.set("groq", KEY) and store.get("groq") == KEY
        assert keys.KeyStore().get("groq") == ""
    assert KEY not in caplog.text


# -- answers --------------------------------------------------------------------


def finding(**more):
    base = {
        "issue_type": "T",
        "affected_objects": [],
        "explanation": "E",
        "possible_causes": [],
        "suggested_action": "",
        "confidence": "low",
        "required_information": [],
        "needs_engineer": True,
    }
    return base | more


def change(action="move_part", target="C3", **more):
    base = {"action": action, "target": target, "x": None, "y": None, "rotation": None, "width": None, "value": None}
    return base | {"reason": ""} | more


def test_names_in_an_answer_are_looked_up(design):
    context = build_context(design, Scope.ALL, 40_000)
    names = ["u1", "R1.2", "net gnd", "VCC", "U1", "R99", "", "javascript:x"]
    answer = parse(json.dumps(GOOD | {"findings": [finding(affected_objects=names)]}), context)
    [found] = answer.findings
    assert [t.name for t in found.objects] == ["U1", "R1", "GND", "VCC"]
    assert found.unknown == ("R99", "javascript:x")


def test_wrapped_and_plain_answers(design):
    context = build_context(design, Scope.ALL, 40_000)
    assert parse(f"Here:\n```json\n{json.dumps(GOOD)}\n```", context).reply == "Fine."
    plain = parse("Just words.", context)
    assert plain.reply == "Just words." and not plain.checked


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ({"findings": []}, "answer.reply is missing"),
        (GOOD | {"extra": 1}, "extra is not a known field"),
        (GOOD | {"findings": [finding(confidence="sure")]}, "one of low, medium, high"),
        (GOOD | {"changes": [change("run_program")]}, "one of fix_problem"),
        (GOOD | {"changes": [change(x="left")]}, r"changes\[0\].x should be number or null"),
        (GOOD | {"changes": [change(x=float("nan"))]}, "number or null"),
        (GOOD | {"reply": "  "}, "empty"),
    ],
)
def test_answers_in_the_wrong_form_are_refused(design, answer, words):
    with pytest.raises(BadAnswer, match=words):
        parse(json.dumps(answer), build_context(design, Scope.ALL, 40_000))
    assert not problems(GOOD | {"remember": []}, SCHEMA)


def test_a_wrong_answer_is_sent_back_once(design):
    context = build_context(design, Scope.ALL, 40_000)
    wanted = messages(Task.CHAT, "Hello?", context)
    service = Service(said("groq", '{"reply": 3}'), said("groq", json.dumps(GOOD)))
    result = ask(link("groq", service), wanted, context)
    assert result.answer.reply == "Fine." and (result.usage.sent, result.usage.received) == (20, 14)
    assert "answer.reply should be string" in service.requests[1].body["messages"][-1]["content"]
    with pytest.raises(AIError, match="more capable model"):
        ask(link("groq", Service(*[said("groq", '{"reply": 3}')] * 2)), wanted, context)


def test_only_recent_questions_are_repeated(design):
    context = build_context(design, Scope.ALL, 40_000)
    history = [Exchange(f"q{n}", f"a{n}") for n in range(20)]
    found = messages(Task.LAYOUT, "now", context, history)
    assert [m.text for m in found if m.role == "assistant"] == [f"a{n}" for n in range(14, 20)]
    assert found[-1].text.endswith(context.text) and "ground return" in found[-1].text


# -- context --------------------------------------------------------------------


def test_private_details_are_not_part_of_the_data(example):
    board = Board(dict(example.board.objects))
    board.apply({INFO_ID: replace(board.info, title="Hidden title", author="Hidden author")})
    for scope in Scope:
        text = build_context(Design(board, example.schematic), scope, 400_000).text
        assert "Hidden" not in text and "cforge" not in text


def test_a_selection_brings_its_neighbours_only(example):
    design = Design(example.board, example.schematic, {"D1"})
    found = build_context(design, Scope.AUTO, 40_000)
    whole = build_context(Design(example.board, example.schematic), Scope.ALL, 400_000)
    assert "D1" in found.text and "R3" in found.text and len(found.data["parts"]) < len(whole.data["parts"])
    assert found.data["selected"] == ["D1"] and "13 parts" in found.data["note"]


def test_large_designs_are_shortened_openly(design):
    whole = build_context(design, Scope.ALL, 400_000)
    short = build_context(design, Scope.ALL, 2_500)
    assert not whole.left_out and short.left_out and len(short.text) < len(whole.text)


def test_a_reported_problem_is_the_focus(example):
    board = Board(dict(example.board.objects))
    gone = board.traces[0]
    board.apply({gone.id: None})
    design = Design(board, example.schematic).complete()
    issue = design.drc.issues[0]
    found = build_context(design, Scope.AUTO, 10_000, issue)
    assert found.data["problems"] and issue.text in json.dumps(found.data["problems"], ensure_ascii=False)
    assert found.find("D1") is not None


# -- proposals ------------------------------------------------------------------


def comp(board, ref) -> Component:
    return next(c for c in board.components if c.ref == ref)


def test_a_plan_leaves_the_design_alone_and_reports_the_effect(example):
    before = dict(example.board.objects)
    r1 = comp(example.board, "R1").position
    result = plan(
        [Change("move_part", "c1", x=r1[0] / 1e6, y=r1[1] / 1e6), Change("set_value", "R3", value=" 1k ")],
        example.board,
        example.schematic,
    )
    assert example.board.objects == before
    assert comp(result.after, "C1").position == tuple(round(v, -4) for v in r1)
    assert result.new and not any(s.problem for s in result.steps)
    assert comp(result.after, "R3").value == "1k" and any(o.value == "1k" for o in result.sheet.values())
    assert moved_parts(example.board, result.after) == ["C1", "R3"]


@pytest.mark.parametrize(
    ("wanted", "words"),
    [
        (Change("move_part", "R99", x=1, y=1), "no part R99"),
        (Change("move_part", "R1", x=1), "position is missing"),
        (Change("move_part", "R1", x=1e300, y=1), "far outside"),
        (Change("move_part", "R1", x=500, y=1), "outside the board"),
        (Change("rotate_part", "R1"), "angle is missing"),
        (Change("set_trace_width", "NOPE", width=1), "no net NOPE"),
        (Change("set_trace_width", "GND", width=0), "not usable"),
        (Change("set_trace_width", "GND", width=1e200), "not usable"),
        (Change("set_value", "R1", value="x" * 61), "not usable"),
        (Change("set_value", "R1", value="\n"), "not usable"),
        (Change("run_program", "x"), "not something"),
    ],
)
def test_unusable_proposals_change_nothing(example, wanted, words):
    result = plan([wanted], example.board, example.schematic)
    assert words in result.steps[0].problem and result.empty and not result.new


def test_only_chosen_changes_are_made(example):
    wanted = [Change("rotate_part", "C1", rotation=90), Change("set_trace_width", "VCC", width=0.8)]
    result = plan(wanted, example.board, Schematic(), chosen={1})
    assert len(result.steps) == 2 and moved_parts(example.board, result.after) == []
    assert result.board and {t.width for t in result.board.values()} == {800_000}


# -- structure ------------------------------------------------------------------


def test_wiring_and_new_parts_reach_the_board(example):
    """A decoupling capacitor, from the proposal to placed and routed copper."""
    add = Change("add_part", "U1", "Decoupling", value="100n", symbol="capacitor", connections=("1=VCC", "2 = GND"))
    result = plan([add], example.board, example.schematic, linked=True)
    assert not result.steps[0].problem and "with pin 1 to VCC, 2 to GND" in result.steps[0].text
    [new] = {c.ref for c in result.after.components} - {c.ref for c in example.board.components}
    assert new in {s.ref for s in result.sheet_after.parts}
    assert result.missing == (0, 0) and result.routed and not result.new
    assert moved_parts(example.board, result.after) == [new]
    alone = plan([add], example.board, example.schematic)
    assert alone.sheet and not alone.board


def test_later_steps_see_earlier_ones_and_reuse_their_work(example):
    wanted = [
        Change("disconnect_pin", "R1.1"),
        Change("connect_pin", "R1.1", net="OUT"),
        Change("connect_pin", "R1.1", net="OUT"),
        Change("route_net", "GND"),
        Change("add_zone", "VCC", value="top"),
        Change("mark_unused", "U1.3"),
        Change("remove_part", "C3"),
        Change("flip_part", "R9"),
        Change("fix_problem", "all"),
        Change("fix_problem", "D7"),
        Change("set_footprint", "R2", value="nonsense"),
    ]
    cache = {}
    result = plan(wanted, example.board, example.schematic, cache=cache)
    problems = [s.problem for s in result.steps]
    assert not problems[0] and not problems[1] and "OUT" in {n.name for n in build_netlist(result.sheet_after).nets}
    assert problems[2] and "already routed" in problems[3] and not problems[4]
    assert problems[5] and not problems[6] and "no part R9" in problems[7]
    assert "no repair" in problems[8] or not problems[8]
    assert "no reported problem D7" in problems[9] and "not in the library" in problems[10]
    assert "R9" in shortcomings(result)
    size = len(cache)
    again = plan(wanted, example.board, example.schematic, cache=cache)
    assert again.sheet_after.objects == result.sheet_after.objects and len(cache) == size
    fewer = plan(wanted, example.board, example.schematic, chosen={6}, cache=cache)
    assert "C3" not in {s.ref for s in fewer.sheet_after.parts} and len(fewer.steps) == len(wanted)


def test_every_action_is_described_to_the_model_and_can_be_tried(example):
    for action in ACTIONS:
        assert action in prompts._SYSTEM
        [step] = plan([Change(action, "nothing here")], example.board, example.schematic).steps
        assert step.problem and "is not something the assistant can do" not in step.problem


def test_a_reported_problem_is_repaired_by_its_id(example):
    board = Board({k: o for k, o in example.board.objects.items() if not isinstance(o, Trace)})
    context = build_context(Design(board, example.schematic), Scope.ALL, 40_000)
    answer = parse(
        json.dumps({"reply": "", "changes": [{"action": "fix_problem", "target": "DRC1", "reason": ""}]}), context
    )
    assert answer.changes[0].issue  # fields that a model leaves out are empty
    result = plan(answer.changes, board, example.schematic)
    assert "Route" in result.steps[0].text and result.missing[1] < result.missing[0]


def test_unusable_changes_are_sent_back_once(design):
    context = build_context(design, Scope.ALL, 40_000)
    texts = [json.dumps(GOOD | {"changes": [change(target=t)]}) for t in ("R99", "R1")]
    seen = []

    def review(answer):
        seen.append(answer.changes[0].target)
        return "no part R99" if answer.changes[0].target == "R99" else ""

    service = Service(*(said("groq", t) for t in texts))
    result = prompts.converse(link("groq", service), Task.FIX, "Fix it", context, review=review)
    assert result.answer.changes[0].target == "R1" and seen == ["R99"]
    assert "no part R99" in service.requests[1].body["messages"][-1]["content"]
    service = Service(said("groq", texts[0]), reply(429, None, retry_after="20"))
    result = prompts.converse(link("groq", service), Task.FIX, "Fix it", context, review=review)
    assert result.answer.changes[0].target == "R99"  # better than nothing: the preview says what is wrong


def test_the_limits_of_a_service_are_kept(design):
    context = build_context(design, Scope.ALL, 40_000)
    good, late = said("groq", json.dumps(GOOD)), reply(429, None, retry_after="20")
    waits = []

    def pause(seconds):
        waits.append(seconds)
        return True

    prompts.converse(link("groq", Service(late, good)), Task.CHAT, "?", context, pause=pause)
    assert waits == [21]
    for answers, wanted in (((late, late), True), ((late,), False), ((reply(429, None, retry_after="900"),), True)):
        with pytest.raises(AIError) as error:
            ask = link("groq", Service(*answers))
            prompts.converse(ask, Task.CHAT, "?", context, pause=lambda _s, w=wanted: w)
        assert error.value.trouble is Trouble.RATE
    large = reply(413, {"error": {"message": "too large"}})
    service = Service(large, large, good)
    result = prompts.converse(link("groq", service), Task.CHAT, "?", context, [Exchange("a", "b")])
    assert result.context.left_out and len(result.context.text) < len(context.text)
    # A first question about a small design fits the smallest free plan, 8,000 tokens per minute.
    wanted = messages(Task.FIX, "solve my issues", build_context(design, Scope.ALL, 10_000))
    assert sum(len(m.text) for m in wanted) < 16_000


def test_the_editor_core_needs_no_ai_and_the_ai_part_needs_no_window():
    code = (
        "import sys, pkgutil, importlib, circuitforge.core as c\n"
        "[importlib.import_module(m.name) for m in pkgutil.iter_modules(c.__path__, 'circuitforge.core.')]\n"
        "assert not [m for m in sys.modules if m.startswith(('circuitforge.ai', 'circuitforge.sim'))]\n"
        "import circuitforge.sim as s\n"
        "[importlib.import_module(m.name) for m in pkgutil.iter_modules(s.__path__, 'circuitforge.sim.')]\n"
        "import circuitforge.ai as a\n"
        "[importlib.import_module(m.name) for m in pkgutil.iter_modules(a.__path__, 'circuitforge.ai.')]\n"
        "assert not [m for m in sys.modules if m.startswith(('PySide6', 'circuitforge.ui'))]\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=EXAMPLE.parents[1])
    assert done.returncode == 0, done.stderr
