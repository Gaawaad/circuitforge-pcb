"""The choice between AI services, with simulated services and a clock that the tests move."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from test_ai import GOOD, KEY, Service, design, example, link, reply, said  # noqa: F401

from circuitforge.ai import limits, providers
from circuitforge.ai.context import Scope, build_context
from circuitforge.ai.http import HttpResponse, NetworkError
from circuitforge.ai.limits import Gauge, Records, end_of_day
from circuitforge.ai.prompts import Task
from circuitforge.ai.providers import PROVIDERS, AIError, Connection, Trouble, automatic_model
from circuitforge.ai.router import DEFAULT_ROUTES, Candidate, Router, Step, line_up, parse_route


@pytest.fixture(autouse=True)
def _forget_formats():
    providers._formats.clear()


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 31, 12, tzinfo=UTC).timestamp()

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    found = Clock()
    monkeypatch.setattr(limits.time, "time", found)
    return found


@pytest.fixture
def records(clock):
    return Records(clock)


def model(provider, name="m", limit=40_000, own=0):
    return Candidate(Connection(provider, name, account="acc", key=KEY), data_limit=limit, own_limit=own)


def good(provider):
    return said(provider, json.dumps(GOOD))


def ask(design, records, service, *candidates, **more):  # noqa: F811
    context = build_context(design, Scope.ALL, max((c.data_limit for c in candidates), default=1))
    return Router(candidates, records, service, **more).ask(Task.CHAT, "?", context)


def asked(service):
    return [r.url.split("/")[2] for r in service.requests]


def test_the_order_and_what_makes_it_move_on(design, records, clock):  # noqa: F811
    groq, zai, mistral = model("groq"), model("zai"), model("mistral")
    service = Service(reply(429, None, retry_after="600"), NetworkError("no"), good("mistral"))
    found = ask(design, records, service, groq, zai, mistral)
    assert found.candidate is mistral and [s.name for s in found.skipped] == ["Groq", "Z.ai (GLM)"]
    # While they rest they are not asked, and later they are again.
    service = Service(good("mistral"))
    assert ask(design, records, service, groq, zai, mistral).candidate is mistral
    clock.now += 30
    assert line_up([groq, zai, mistral], records) == [zai, mistral, groq]
    clock.now += 600
    assert line_up([groq, zai, mistral], records) == [groq, zai, mistral]


def test_a_short_pause_is_only_made_when_nobody_else_can_answer(design, records):  # noqa: F811
    waits = []
    pause = lambda seconds: waits.append(seconds) or True  # noqa: E731
    late = [reply(429, None, retry_after=s) for s in ("40", "20")]
    service = Service(*late, good("zai"))
    found = ask(design, records, service, model("groq"), model("zai"), pause=pause)
    assert waits == [21] and found.candidate.provider == "zai"
    assert asked(service) == ["api.groq.com", "api.z.ai", "api.z.ai"]


def test_a_wrong_key_stops_the_whole_service_until_it_is_changed(design, records):  # noqa: F811
    best, fast, other = model("groq", "a"), model("groq", "b"), model("zai")
    service = Service(reply(401, None), good("zai"))
    ask(design, records, service, best, fast, other)
    assert asked(service) == ["api.groq.com", "api.z.ai"]
    assert best.obstacle(records) == ("its key was not accepted", 0.0) == fast.obstacle(records)
    records.forgive("groq")
    assert not best.obstacle(records)[0]


def test_a_limit_of_one_model_leaves_the_other(design, records):  # noqa: F811
    best, fast = model("groq", "a"), model("groq", "b")
    service = Service(reply(429, None, retry_after="600"), good("groq"))
    assert ask(design, records, service, best, fast).candidate is fast


def test_a_service_with_more_room_is_preferred_to_less_data(design, records):  # noqa: F811
    small, large = model("groq", limit=4_000), model("zai")
    service = Service(reply(413, None), good("zai"))
    assert ask(design, records, service, small, large).candidate is large
    first, second = (len(r.body["messages"][-1]["content"]) for r in service.requests)
    assert first < 4_200 < second
    service = Service(reply(413, None), reply(503, None), reply(413, None), good("groq"))
    assert ask(design, records, service, small, large).candidate is small  # shortened after all


def test_when_nobody_can_answer_the_reasons_are_given(design, records):  # noqa: F811
    service = Service(reply(401, None), reply(429, None, retry_after="700"))
    with pytest.raises(AIError) as found:
        ask(design, records, service, model("groq"), model("zai"))
    assert found.value.trouble is Trouble.KEY
    assert "Groq: its key was not accepted" in str(found.value) and "in 12 minutes" in str(found.value)
    with pytest.raises(AIError, match="internet connection"):
        ask(design, Records(), Service(NetworkError("x"), NetworkError("x")), model("groq"), model("zai"))
    with pytest.raises(AIError, match="switched on"):
        ask(design, records, Service())
    # What is written down may be out of date, so with nobody else a resting service is asked.
    assert ask(design, records, Service(good("zai")), model("zai")).candidate.provider == "zai"


def test_nothing_is_sent_after_stop(design, records):  # noqa: F811
    service = Service(reply(503, None))
    with pytest.raises(AIError) as found:
        ask(design, records, service, model("groq"), model("zai"), wanted=lambda: not service.requests)
    assert found.value.trouble is Trouble.STOPPED and len(service.requests) == 1


def test_the_healthiest_comes_first_when_wanted(design, records, clock):  # noqa: F811
    slow, fast = model("groq"), model("zai")
    records.worked("groq", "m", 60)
    records.missed("groq", "m")
    records.worked("zai", "m", 1)
    assert line_up([slow, fast], records) == [slow, fast]
    assert line_up([slow, fast], records, healthiest=True) == [fast, slow]
    assert 0 < slow.score(records) < fast.score(records) <= 100
    records.failed("zai", "", "it has a problem", 60)
    assert fast.score(records) == 0


# -- limits ---------------------------------------------------------------------


def test_limits_in_answers_are_understood(clock):
    def heard(provider, response):
        found = link(provider, Service(response))
        try:
            found.complete([], {})
        except AIError as exc:
            return found.gauges, exc.retry_after
        return found.gauges, None

    head = {"limit-requests": "100", "remaining-requests": "0", "reset-requests": "2m59.5s"}
    head |= {"limit-tokens": "8000", "remaining-tokens": "7000", "reset-tokens": "750ms"}
    answer = replace(good("groq"), headers={f"x-ratelimit-{k}": v for k, v in head.items()})
    now = clock.now
    assert heard("groq", answer)[0] == (
        Gauge("requests", "day", 100, 0, now + 179.5),
        Gauge("tokens", "minute", 8000, 7000, now + 0.75),
    )
    head = {"x-ratelimit-limit-req-minute": "60", "x-ratelimit-remaining-req-minute": "59"}
    assert heard("mistral", replace(good("mistral"), headers=head))[0][0] == Gauge(
        "requests", "minute", 60, 59, now + 60
    )

    def quota(name):
        rows = [{"violations": [{"quotaId": name, "quotaValue": "20"}]}, {"retryDelay": "34s"}]
        return reply(429, {"error": {"message": "Quota", "details": rows}})

    midnight = datetime(2027, 1, 1, 8, tzinfo=UTC).timestamp()  # in California
    gauges, wait = heard("gemini", quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier"))
    assert gauges == (Gauge("requests", "day", 20, 0, midnight),) and wait == midnight - now
    gauges, wait = heard("gemini", quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"))
    assert gauges[0].window == "minute" and wait == 34
    body = {"errors": [{"code": 3036, "message": "You have used up your daily free allocation of 10,000 neurons"}]}
    assert heard("cloudflare", reply(429, body))[1] == 12 * 3600
    for value in ("", "soon", "-3", "nan", "1e99"):
        heard("groq", replace(answer, headers={"x-ratelimit-remaining-requests": value}))


def test_the_other_services_have_their_own_ways(clock):
    day = {"used": 8, "limit": 50, "remaining": 42}
    service = Service(reply(200, {"data": {"free_model_daily_requests": day}}), reply(200, {"data": []}))
    router = link("openrouter", service)
    assert router.look_up_limits() == (Gauge("requests", "day", 50, 42, end_of_day("UTC", clock.now)),)
    assert router.look_up_limits() == () and service.requests[0].url.endswith("/api/v1/key")
    late = HttpResponse(200, json.dumps({"error": {"code": 429, "message": "busy"}}).encode())
    with pytest.raises(AIError) as found:
        link("openrouter", Service(late)).complete([], {})
    assert found.value.trouble is Trouble.RATE
    with pytest.raises(AIError) as found:
        link("zai", Service(reply(429, {"error": {"code": "1113", "message": "Insufficient balance"}}))).complete(
            [], {}
        )
    assert found.value.trouble is Trouble.CREDIT
    listed = Service(reply(200, {"result": [{"name": "@cf/a/b"}, {"name": "@cf/baai/bge-embed"}]}))
    assert link("cloudflare", listed).models() == ["@cf/a/b"]
    assert "/accounts/acc/ai/models/search?" in listed.requests[0].url
    with pytest.raises(AIError, match="account ID"):
        link("cloudflare", Service(), account="").models()
    assert "glm-4.7-flash" in link("zai", Service(reply(404, None))).models()


def test_limits_start_again_and_are_counted_where_they_are_not_reported(records, clock):
    records.told("groq", "m", (Gauge("tokens", "minute", 8000, 0, clock.now + 5),))
    groq = model("groq")
    assert groq.obstacle(records) == ("no tokens left this minute", pytest.approx(5))
    clock.now += 6
    assert not groq.obstacle(records)[0] and groq.room(records) == 1
    # Learnt from a refusal of Google: the number stays known on the next day.
    gemini = model("gemini")
    records.told("gemini", "m", (Gauge("requests", "day", 20, 0, end_of_day("Pacific", clock.now)),))
    assert gemini.room(records) == 0
    clock.now += 86400
    records.sending("gemini", "m", "Pacific")
    assert gemini.gauges(records)[0].left == 19 and gemini.gauges(records)[0].source == "counted"
    own = model("nvidia", own=4)
    records.sending("nvidia", "m", "UTC")
    assert own.room(records) == 0.75 and model("nvidia").room(records) is None


def test_neurons_are_worked_out_from_tokens(design, records):  # noqa: F811
    cloudflare = model("cloudflare", "@cf/openai/gpt-oss-120b")
    answer = good("cloudflare").json() | {"usage": {"prompt_tokens": 10_000, "completion_tokens": 1_000}}
    ask(design, records, Service(reply(200, answer)), cloudflare)
    [gauge] = cloudflare.gauges(records)
    assert gauge.what == "neurons" and round(10_000 - gauge.left) == 386


def test_records_survive_and_spoiled_ones_do_no_harm(records, clock):
    records.sending("groq", "m", "UTC")
    records.worked("groq", "m", 2)
    records.told("groq", "m", (Gauge("requests", "day", 100, 9, clock.now + 50),))
    records.failed("groq", "m", "it is at its limit", 90)
    text = records.dump()
    again = Records(clock)
    again.load(text)
    assert again.gauges("groq", "m") == records.gauges("groq", "m") and again.trouble("groq", "m") == (
        "it is at its limit",
        90,
    )
    text = again.dump()
    for bad in ("", "x", "3", '[["groq"]]', '[["groq","m",{}]]', '[["groq","m",3]]'):
        again.load(bad)
    assert again.dump() == text


def test_days_in_california():
    def ends(*when):
        return datetime.fromtimestamp(end_of_day("Pacific", datetime(*when, tzinfo=UTC).timestamp()), UTC).hour

    assert (ends(2026, 1, 5), ends(2026, 7, 5), ends(2026, 11, 20)) == (8, 7, 8)
    assert (ends(2026, 3, 7, 12), ends(2026, 3, 9, 12)) == (8, 7)  # summer time began on 8 March


# -- the lists ------------------------------------------------------------------


def test_routes_are_read_and_complete():
    assert parse_route("groq:strong nobody:strong groq groq:quick groq:strong") == [Step("groq"), Step("groq", "quick")]
    for route in DEFAULT_ROUTES.values():
        assert {s.provider for s in route} == set(PROVIDERS) and len(set(route)) == len(route)


def test_automatic_models():
    groq, ollama = PROVIDERS["groq"].info, PROVIDERS["ollama"].info
    assert automatic_model(groq, "strong", []) == "openai/gpt-oss-120b"
    assert automatic_model(groq, "quick", ["x", "openai/gpt-oss-20b"]) == "openai/gpt-oss-20b"
    assert automatic_model(groq, "strong", ["x"]) == ""  # rather ask than guess
    assert automatic_model(ollama, "strong", ["llama"]) == "llama" and automatic_model(ollama, "strong", []) == ""
