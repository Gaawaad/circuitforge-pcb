"""Turns a recording into text, with a service that the user has switched on anyway."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import replace
from uuid import uuid4

from .http import Transport, send
from .providers import AIError, Connection, Provider, Trouble, connect

#: Services that take recordings, those whose terms rule out training first, and the model for it.
HEARING = {
    "groq": "whisper-large-v3-turbo",
    "mistral": "voxtral-mini-transcribe-3",
    "gemini": "gemini-flash-latest",
}
#: Helps with words that are rare elsewhere. Nothing of the open design goes along.
WORDS = "Schematic, PCB, footprint, net, trace, via, GND, VCC, resistor, 10k, capacitor, 100n, LED, R1, C1, U1."
LONGEST = 120  # seconds of a recording
_ORDER = (
    "Write down word for word what is said in this recording, in the language that is spoken. Answer with these words "
    "only. If nobody speaks, answer with nothing."
)


def transcribe(connection: Connection, wave: bytes, transport: Transport = send) -> str:
    """What is said in a WAV file. Raises AIError."""
    service = connect(replace(connection, model=HEARING[connection.provider]), transport)
    text = _by_question(service, wave) if connection.provider == "gemini" else _by_file(service, wave)
    if not (text := " ".join(text.split())):
        raise AIError(Trouble.ANSWER, "No words were heard. Check the microphone and try again.")
    return text


def first_heard(
    connections: Sequence[Connection], wave: bytes, wanted: Callable[[], bool], transport: Transport
) -> str:
    """Ask one service after the other. ``connections`` are those that the user allowed."""
    error: AIError | None = None
    for connection in connections:
        if not wanted():
            break
        try:
            return transcribe(connection, wave, transport)
        except AIError as exc:
            error = error or exc
            if exc.trouble is Trouble.ANSWER:
                break  # it was understood that nothing was said
    raise error or AIError(Trouble.STOPPED, "Stopped.")


def _by_file(service: Provider, wave: bytes) -> str:
    fields = {"model": service.connection.model, "response_format": "json"}
    if service.info.id == "groq":
        fields |= {"prompt": WORDS, "temperature": "0"}
    else:
        del fields["response_format"]
    mark = uuid4().hex
    parts = [
        f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items()
    ]
    head = f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\nContent-Type: audio/wav\r\n\r\n'
    request = service._http(
        "POST", "/audio/transcriptions", b"".join([*parts, head.encode(), wave, f"\r\n--{mark}--\r\n".encode()])
    )
    request = replace(request, headers={**request.headers, "Content-Type": f"multipart/form-data; boundary={mark}"})
    said = service._json(service._good(service._send(request))).get("text")
    return said if isinstance(said, str) else ""


def _by_question(service: Provider, wave: bytes) -> str:
    sound = {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wave).decode("ascii")}}
    body = {"contents": [{"role": "user", "parts": [sound, {"text": _ORDER}]}], "generationConfig": {"temperature": 0}}
    request = service._http("POST", f"/models/{service.connection.model}:generateContent", body)
    return service._read(service._good(service._send(request))).text
