"""The look of the chat, the window it is in, and speaking instead of typing."""

from __future__ import annotations

import json
import sys
import threading

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton
from test_ai import KEY, change, reply, said
from test_assistant import NO, YES, K, bench  # noqa: F401
from test_task_ui import say, turn
from test_ui import app, ui  # noqa: F401

from circuitforge.ai import hearing, http
from circuitforge.ai.providers import AIError, Connection
from circuitforge.ui import chat, fixing, voice
from circuitforge.ui.chat_character import Mood
from circuitforge.ui.earlier_chats import Chat, ChatStore

LEFT = Qt.MouseButton.LeftButton


def parts(bench, kind):  # noqa: F811
    return [p for p in bench.panel.view.parts if isinstance(p.block, kind)]


def press(part, words):
    [button] = [t for t in part.findChildren(chat.Tool) if t.text() == words]
    QTest.mouseClick(button, LEFT)


def cut_off(bench):  # noqa: F811
    """Texts that are lower than what they hold."""
    texts = [w for p in bench.panel.view.parts for w in p.findChildren(chat.Words) if w.isVisible()]
    return [w.toPlainText() for w in texts if w.height() < w.document().size().height() - 1]


def still_cut_off(bench, most: int = 5000):  # noqa: F811
    """The same when the layout is done, which takes a slow computer longer."""
    while (found := cut_off(bench)) and most > 0:
        QTest.qWait(50)
        most -= 50
    return found


# -- what a conversation looks like ---------------------------------------------


def test_an_answer_says_who_wrote_it_and_what_was_used(bench):  # noqa: F811
    bench.use("ollama")
    bench.will_say("It is **fine**.")
    bench.ask("Is it <b>fine</b>?")
    [question], [answer] = parts(bench, chat.Said), parts(bench, chat.Answer)
    assert question.text.toPlainText() == "Is it <b>fine</b>?"
    author = answer.block.author
    assert author.local and author.model == "model-1" and author.seconds >= 0
    assert "Private" in bench.text and "Online" not in bench.text
    assert answer.used.isHidden()
    QTest.mouseClick(answer.opener, LEFT)
    assert not answer.used.isHidden() and "13 parts" in answer.used.toPlainText()
    press(answer, "Copy")
    assert QGuiApplication.clipboard().text() == "It is fine."


def test_thumbs_reach_the_model_with_the_next_question(bench):  # noqa: F811
    bench.use("groq")
    bench.will_say("First.")
    bench.ask("One?")
    press(parts(bench, chat.Answer)[0], "Helpful")
    press(parts(bench, chat.Answer)[0], "Not helpful")
    assert parts(bench, chat.Answer)[0].block.liked is False
    bench.will_say("Second.")
    bench.ask("Two?")
    sent = [m["content"] for m in bench.requests[-1].body["messages"]]
    assert any("First." in t and "marked this answer as not helpful" in t for t in sent)
    assert not any("as helpful" in t for t in sent)
    press(parts(bench, chat.Answer)[0], "Not helpful")  # taken back
    assert bench.panel.history[0].answer == "First."


def test_asking_again_leaves_out_the_answer_before(bench):  # noqa: F811
    bench.use("groq")
    bench.will_say("First.")
    bench.ask("One?")
    bench.will_say("Better.")
    press(parts(bench, chat.Answer)[0], "Ask again")
    bench.wait()
    assert "First." not in json.dumps(bench.requests[-1].body) and len(parts(bench, chat.Said)) == 1
    assert [e.answer for e in bench.panel.history] == ["Better."]
    first, second = parts(bench, chat.Answer)
    assert not first.block.again and second.block.again


def test_steps_are_cards_that_open_and_stay_open(bench, monkeypatch):  # noqa: F811
    bench.use("groq")
    going, go = threading.Event(), threading.Event()

    def slow():
        going.set()
        go.wait(20)
        return said("groq", json.dumps(turn("finish", "Done.")))

    say(bench, turn("calculate", "Size it.", target="led"), turn("calculate", "Bad.", target="nonsense"), slow)
    bench.panel.input.setPlainText("Find a resistor")
    bench.panel.work_typed()
    while not going.is_set() or not parts(bench, chat.Steps) or len(parts(bench, chat.Steps)[0].cards) < 2:
        QTest.qWait(5)
    good, bad = parts(bench, chat.Steps)[0].cards
    assert good.result.isHidden() and not bad.result.isHidden()  # what went wrong is shown at once
    press(good, "Show the result")
    go.set()
    bench.wait()
    assert parts(bench, chat.Steps)[0].cards[0] is good and not good.result.isHidden()


def test_only_what_is_new_is_drawn_anew(bench):  # noqa: F811
    bench.panel._note("One")
    first = bench.panel.view.parts[0]
    bench.panel._note("Two")
    assert bench.panel.view.parts[0] is first
    bench.w.set_theme("light")
    assert bench.panel.view.parts[0] is not first
    bench.w.set_theme("dark")


def test_long_words_wrap_and_nothing_is_cut_off(bench):  # noqa: F811
    bench.w.show_assistant()
    bench.panel._add(f"<p>{'x' * 400}</p>")
    bench.panel._say("y" * 400)
    QTest.qWait(50)
    view = bench.panel.view
    for part in view.parts:
        for words in part.findChildren(chat.Words):
            assert words.document().idealWidth() <= words.width() + 1
            assert words.height() >= words.document().size().height() - 1
        assert part.geometry().right() < view.viewport().width()


def test_a_whole_task_is_shown_without_cutting_anything(bench, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.w.resize(1500, 960)
    bench.w.show_assistant()
    bench.use("groq")
    say(
        bench,
        turn("calculate", "Size it.", target="led", done=0),
        turn("change", "Use this.", changes=[change("set_value", "R3", value="560")]),
        turn("finish", "The LED now gets about **12 mA** from 9 V, which is within its limits. R3 is 560 Ω.", done=2),
    )
    bench.panel.input.setPlainText("Pick a resistor for the LED at 9 V and change it")
    bench.panel.work_typed()
    bench.wait()
    QTest.qWait(80)
    assert not still_cut_off(bench)
    bench.w.chat.pin(True)
    QTest.qWait(80)
    assert not still_cut_off(bench)


def test_an_example_goes_into_the_message(bench):  # noqa: F811
    [example] = [b for b in bench.panel.view.findChildren(QPushButton) if b.text().startswith("Remember")]
    example.click()
    assert bench.panel.input.toPlainText() == example.text() and not bench.requests


# -- earlier conversations --------------------------------------------------------


def choose(monkeypatch, act):
    from circuitforge.ui import assistant

    monkeypatch.setattr(assistant.ChatsDialog, "exec", act)


def test_an_earlier_chat_is_opened_again(bench, monkeypatch):  # noqa: F811
    bench.use("groq")
    bench.remember = True
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: NO)
    bench.will_say("See **C3**.", changes=[change("set_value", "R3", value="1k")])
    bench.ask("First question?")
    bench.panel.clear_button.click()
    bench.will_say("Two.")
    bench.ask("Second question?")
    asked = len(bench.consents)

    def pick(dialog):
        assert dialog.list.count() == 1 and "First question?" in dialog.list.item(0).text()  # not the open one
        dialog._open()

    choose(monkeypatch, pick)
    bench.panel.open_earlier()
    assert "First question?" in bench.text and "See C3." in bench.text and "Second" not in bench.text
    assert not any(address.startswith("cf:changes") for _, address in bench.panel.view.links())
    bench.will_say("Three.")
    bench.ask("Go on?")
    assert len(bench.consents) == asked + 1  # what is sent holds the earlier chat, so the user sees it
    assert "First question?" in json.dumps(bench.requests[-1].body)
    QTest.qWait(20)
    chats = bench.w.chats.load()
    assert len(chats) == 2 and [e.question for e in chats[0].history] == ["First question?", "Go on?"]


def test_chats_survive_the_window_and_say_which_project_they_were_about(bench):  # noqa: F811
    bench.use("groq")
    say(bench, turn("calculate", "Size it.", target="led"), turn("finish", "470 Ω."))
    bench.panel.input.setPlainText("Find a resistor")
    bench.panel.work_typed()
    bench.wait()
    before = list(bench.panel._blocks)
    name = bench.w.state.display_name
    bench.w.open_example()  # another design, which ends the conversation
    [stored] = ChatStore(bench.w.chats.folder).load()
    assert stored.project == name and stored.blocks == before
    stored.project = "Another board"
    bench.panel.go_on_with(stored)
    assert "This chat was about “Another board”" in bench.text


def test_chats_are_searched_deleted_and_not_kept_when_unwanted(bench, monkeypatch):  # noqa: F811
    for text in ("Remember: use 0805 resistors", "Remember: use wide traces"):
        bench.ask(text)
        bench.panel.clear()

    def look(dialog):
        dialog.find.setText("wide")
        assert [dialog.list.item(i).isHidden() for i in range(2)] in ([True, False], [False, True])
        dialog.find.clear()
        dialog.list.selectAll()
        dialog.delete.click()
        assert not dialog.empty.isHidden() and not dialog.open_button.isEnabled()
        dialog.keep.setChecked(False)

    choose(monkeypatch, look)
    bench.panel.open_earlier()
    bench.ask("Remember: use vias")
    bench.panel.clear()
    assert not bench.w.chats.load()


def test_spoiled_chat_files_are_passed_over(tmp_path):
    store = ChatStore(tmp_path / "chats")
    chat_ = Chat("Demo", blocks=[chat.Said("Hello")])
    store.save(chat_)
    for name, text in (("a", "nonsense"), ("b", "[]"), ("c", '{"version": 1}'), ("d", '{"version": 99}')):
        (store.folder / f"{name}.json").write_text(text)
    assert [c.title for c in store.load()] == ["Hello"]


# -- where it is ------------------------------------------------------------------


def test_the_window_opens_moves_pins_and_is_remembered(bench):  # noqa: F811
    w = bench.w
    home = w.chat
    w.resize(1480, 900)
    QTest.qWait(30)
    assert not home.open and home.opener.isVisible()
    QTest.mouseClick(home.opener, LEFT)
    assert home.open and not home.opener.isVisible() and home.card.isAncestorOf(bench.panel)
    before = home.card.geometry()
    grip = QPoint(before.width() // 2, 20)
    QTest.mousePress(home.card, LEFT, pos=grip)
    QTest.mouseMove(home.card, grip + QPoint(-90, -40))
    QTest.mouseRelease(home.card, LEFT, pos=grip)
    assert home.card.x() < before.x()
    w.resize(1300, 860)
    QTest.qWait(30)
    assert w.rect().contains(home.card.geometry())
    QTest.keyClick(bench.panel.input, K.Key_Escape)
    assert not home.open and home.opener.isVisible()

    w.show_assistant()
    QTest.mouseClick(bench.panel.pin_button, LEFT)
    assert home.pinned and w.docks["assistant"].isVisible() and home.card.isHidden()
    assert w.settings.value("chat/pinned", False, type=bool)
    bench.panel._note("Still there")
    QTest.mouseClick(bench.panel.pin_button, LEFT)
    assert home.card.isVisible() and w.docks["assistant"].isHidden() and "Still there" in bench.text


def test_the_character_can_be_switched_off(bench):  # noqa: F811
    action = bench.w.actions_["ai_character"]
    action.setChecked(False)
    assert not bench.w.chat.opener.isVisible() and not bench.w.settings.value("chat/character", True, type=bool)
    action.setChecked(True)
    assert bench.w.chat.opener.isVisible()


def test_resetting_the_layout_leaves_no_empty_panel(bench):  # noqa: F811
    bench.w.show_assistant()
    bench.w.reset_layout()
    assert bench.w.chat.card.isVisible() and bench.w.docks["assistant"].isHidden()


# -- speaking ---------------------------------------------------------------------


class Microphone:
    def __init__(self, monkeypatch, panel):
        self.running, self.seconds, self.trouble = False, 0.0, ""
        for name in ("start", "stop", "cancel"):
            monkeypatch.setattr(panel.recorder, name, getattr(self, name))
        monkeypatch.setattr(type(panel.recorder), "running", property(lambda _r: self.running))
        monkeypatch.setattr(type(panel.recorder), "seconds", property(lambda _r: self.seconds))

    def start(self):
        if self.trouble:
            raise voice.VoiceError(self.trouble)
        self.running = True

    def stop(self):
        self.running = False
        return b"RIFFsound"

    def cancel(self):
        self.running = False


def heard(bench):  # noqa: F811
    while bench.panel._hearing:
        QTest.qWait(5)


def test_speech_goes_into_the_message_and_is_not_sent(bench, monkeypatch):  # noqa: F811
    panel, mic = bench.panel, Microphone(monkeypatch, bench.panel)
    asked = []
    monkeypatch.setattr(panel, "_may_hear", lambda hearers: asked.append([c.provider for c in hearers]) or True)
    QTest.mouseClick(panel.voice_button, LEFT)
    assert "Voice input needs Groq" in bench.text and not mic.running
    bench.use("groq", "zai")
    panel.input.setPlainText("Please")
    panel.input.moveCursor(panel.input.textCursor().MoveOperation.End)
    QTest.mouseClick(panel.voice_button, LEFT)
    assert mic.running and asked == [["groq"]] and panel.character.mood is Mood.LISTENING
    assert not bench.requests  # nothing leaves before the user is done
    bench.answers.append(reply(200, {"text": " widen the VCC trace. "}))
    QTest.mouseClick(panel.voice_button, LEFT)
    heard(bench)
    assert panel.input.toPlainText() == "Please widen the VCC trace."
    [request] = bench.requests
    assert request.url.endswith("/audio/transcriptions") and b"RIFFsound" in request.body
    assert not panel.history and panel.character.mood is Mood.IDLE

    mic.trouble = "No microphone was found."
    QTest.mouseClick(panel.voice_button, LEFT)
    assert "No microphone" in bench.text


def test_speech_stays_here_when_the_settings_say_so(bench, monkeypatch):  # noqa: F811
    mic = Microphone(monkeypatch, bench.panel)
    bench.use("groq", "ollama", local_only=True)
    QTest.mouseClick(bench.panel.voice_button, LEFT)
    assert not mic.running and "do not allow" in bench.text


def test_the_user_is_asked_before_a_recording_goes_out(bench, monkeypatch):  # noqa: F811
    mic, shown = Microphone(monkeypatch, bench.panel), []
    from circuitforge.ui import assistant

    monkeypatch.setattr(assistant.VoiceDialog, "exec", lambda d: shown.append(d.text.text()) or NO)
    bench.use("groq", "gemini")
    QTest.mouseClick(bench.panel.voice_button, LEFT)
    assert "Groq" in shown[0] and "Google Gemini allow learning" in shown[0] and not mic.running

    def agree(dialog):
        dialog.always.setChecked(True)
        return YES

    monkeypatch.setattr(assistant.VoiceDialog, "exec", agree)
    QTest.mouseClick(bench.panel.voice_button, LEFT)
    assert mic.running
    bench.panel._stop_hearing()
    monkeypatch.setattr(assistant.VoiceDialog, "exec", lambda _d: pytest.fail("asked again"))
    QTest.mouseClick(bench.panel.voice_button, LEFT)
    assert mic.running


def test_each_service_gets_the_recording_in_its_own_form():
    seen = []

    def answer(request):
        seen.append(request)
        spoken = {"text": "Hello"}
        if "generateContent" in request.url:
            spoken = {"candidates": [{"content": {"parts": [{"text": "Hello"}]}}]}
        return http.HttpResponse(200, json.dumps(spoken).encode())

    for name, model in hearing.HEARING.items():
        assert hearing.transcribe(Connection(name, "other", key=KEY), b"RIFF1", answer) == "Hello"
        assert model in seen[-1].url + str(seen[-1].body)
    groq, mistral, gemini = seen
    for request in (groq, mistral):
        mark = request.headers["Content-Type"].split("boundary=")[1]
        assert request.body.endswith(f"\r\n--{mark}--\r\n".encode()) and b'filename="speech.wav"' in request.body
    assert "inlineData" in gemini.body["contents"][0]["parts"][0]
    silent = http.HttpResponse(200, b'{"text": " "}')
    with pytest.raises(AIError, match="No words"):
        hearing.transcribe(Connection("groq", key=KEY), b"RIFF1", lambda _r: silent)


def test_the_next_service_listens_when_one_fails():
    def answer(request):
        good = "mistral" in request.url
        return http.HttpResponse(200 if good else 500, b'{"text": "Hi"}')

    links = [Connection("groq", key=KEY), Connection("mistral", key=KEY)]
    assert hearing.first_heard(links, b"RIFF1", lambda: True, answer) == "Hi"
    with pytest.raises(AIError):
        hearing.first_heard(links[:1], b"RIFF1", lambda: True, answer)


# -- reading aloud -----------------------------------------------------------------


def test_answers_are_read_aloud_when_wanted(bench, monkeypatch, tmp_path):  # noqa: F811
    file = tmp_path / "spoken.txt"
    copy = f"import sys; open({str(file)!r}, 'wb').write(sys.stdin.buffer.read())"
    monkeypatch.setattr(voice, "_speaking_program", lambda: [sys.executable, "-c", copy])
    bench.use("groq")
    bench.will_say("Quiet.")
    bench.ask("One?")
    assert not bench.panel.speaker.speaking
    QTest.mouseClick(bench.panel.aloud, LEFT)
    bench.will_say("Gut, 10 µF.", changes=[change("set_value", "R3", value="1k")])
    bench.ask("Two?")
    while bench.panel.speaker.speaking:
        QTest.qWait(5)
    assert file.read_text("utf-8").startswith("Gut, 10 µF.")
    monkeypatch.setattr(voice, "_speaking_program", lambda: [])
    press(parts(bench, chat.Answer)[0], "Read aloud")
    assert "espeak-ng" in bench.text


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own recorder")
def test_windows_records_or_says_why_not():
    recorder = voice.Recorder()
    try:
        recorder.start()
    except voice.VoiceError as exc:
        assert "Windows says" in str(exc)
        return
    QTest.qWait(300)
    assert recorder.stop().startswith(b"RIFF") and not recorder.running


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own voice")
def test_windows_has_a_program_that_reads_aloud():
    assert voice._speaking_program()


def test_the_chat_icons_share_no_name_with_the_other_icons():
    from circuitforge.ui.chat_icons import CHAT_ICONS
    from circuitforge.ui.theme import ICONS

    assert not set(CHAT_ICONS) & set(ICONS), "The chat would show the other picture"
