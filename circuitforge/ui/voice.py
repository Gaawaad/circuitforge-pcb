"""The microphone, and reading aloud. Both use what the operating system brings along."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

_RATE = 16_000  # samples a second, which is what speech models work with
LONGEST_TEXT = 4000  # characters read aloud
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_SPEAK = (
    "[Console]::InputEncoding = [Text.Encoding]::UTF8; Add-Type -AssemblyName System.Speech; "
    "(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak([Console]::In.ReadToEnd())"
)


class VoiceError(Exception):
    """Something the user should read, in plain words."""


class Recorder:
    """Records from the default microphone into a WAV file that is deleted right after it was read."""

    _ALIAS = "circuitforge_voice"

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._file: Path | None = None
        self._since = 0.0

    @property
    def running(self) -> bool:
        return self._file is not None

    @property
    def seconds(self) -> float:
        return time.monotonic() - self._since if self.running else 0.0

    def start(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="circuitforge-voice-"))
        file = folder / "speech.wav"
        try:
            if sys.platform == "win32":
                self._start_windows()
            else:
                self._start_elsewhere(file)
        except (VoiceError, OSError) as exc:
            shutil.rmtree(folder, ignore_errors=True)
            if isinstance(exc, VoiceError):
                raise
            raise VoiceError(f"The microphone could not be used: {exc}") from exc
        self._file, self._since = file, time.monotonic()

    def stop(self) -> bytes:
        """Ends the recording and returns it as a WAV file."""
        file, process = self._file, self._process
        if file is None:
            raise VoiceError("Nothing was recorded.")
        try:
            if process:
                process.terminate()  # arecord finishes the file on this signal
                process.wait(5)
            else:
                self._mci(f"stop {self._ALIAS}")
                self._mci(f'save {self._ALIAS} "{file}"')
            data = file.read_bytes()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VoiceError("The recording could not be read. Check the microphone.") from exc
        finally:
            self.cancel()
        if len(data) <= 44:
            raise VoiceError("Nothing was recorded. Check the microphone.")
        return data

    def cancel(self) -> None:
        file, process = self._file, self._process
        self._file = self._process = None
        if process:
            if process.poll() is None:
                process.kill()
                process.wait(5)
        elif file and sys.platform == "win32":
            try:
                self._mci(f"close {self._ALIAS}")
            except VoiceError:
                pass
        if file:
            shutil.rmtree(file.parent, ignore_errors=True)

    # -- each system --------------------------------------------------------

    def _start_windows(self) -> None:
        self._mci(f"open new type waveaudio alias {self._ALIAS}")
        try:
            self._mci(
                f"set {self._ALIAS} time format ms bitspersample 16 channels 1 samplespersec {_RATE} "
                f"bytespersec {2 * _RATE} alignment 2"
            )
            self._mci(f"record {self._ALIAS}")
        except VoiceError:
            ctypes.windll.winmm.mciSendStringW(f"close {self._ALIAS}", None, 0, None)  # type: ignore[attr-defined]
            raise

    def _mci(self, order: str) -> None:
        """Windows' own recorder, which is told what to do in short sentences."""
        winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        if code := winmm.mciSendStringW(order, None, 0, None):
            text = ctypes.create_unicode_buffer(256)
            winmm.mciGetErrorStringW(code, text, 256)
            raise VoiceError(
                f"The microphone could not be used. Windows says: {text.value.strip() or code} In the Windows "
                "settings, look under Privacy & security > Microphone whether desktop apps may use it."
            )

    def _start_elsewhere(self, file: Path) -> None:
        program = shutil.which("arecord")
        if not program:
            raise VoiceError("Voice input needs the program “arecord” (package alsa-utils) on this computer.")
        order = [program, "-q", "-f", "S16_LE", "-r", str(_RATE), "-c", "1", str(file)]
        self._process = subprocess.Popen(
            order, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        time.sleep(0.15)
        if self._process.poll() is not None:
            self._process = None
            raise VoiceError("No microphone was found, or another program is using it.")


def _speaking_program() -> list[str]:
    """What reads its input aloud, or nothing."""
    if sys.platform == "win32":
        shell = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / r"System32\WindowsPowerShell\v1.0\powershell.exe"
        return [str(shell), "-NoProfile", "-NonInteractive", "-Command", _SPEAK] if shell.exists() else []
    if sys.platform == "darwin":
        return ["/usr/bin/say", "-f", "-"]
    found = shutil.which("espeak-ng") or shutil.which("espeak")
    return [found, "--stdin"] if found else []


def _hand_over(process: subprocess.Popen, text: str) -> None:
    try:
        assert process.stdin
        with process.stdin:
            process.stdin.write(text.encode("utf-8"))
    except OSError:
        pass  # stopped meanwhile


class Speaker(QObject):
    """Reads one text at a time, with a voice of the operating system. Nothing is sent anywhere."""

    changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process: subprocess.Popen | None = None
        self._timer = QTimer(self, interval=200)
        self._timer.timeout.connect(self._look)

    @property
    def speaking(self) -> bool:
        return self._process is not None

    def say(self, text: str) -> None:
        self.stop()
        order = _speaking_program()
        if not order:
            raise VoiceError("Reading aloud needs the program “espeak-ng” on this computer.")
        try:
            self._process = subprocess.Popen(
                order,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except OSError as exc:
            self.stop()
            raise VoiceError(f"The answer could not be read aloud: {exc}") from exc
        # Beside the window, because the program may take a moment before it reads.
        threading.Thread(target=_hand_over, args=(self._process, text[:LONGEST_TEXT]), daemon=True).start()
        self._timer.start()
        self.changed.emit()

    def stop(self) -> None:
        process, self._process = self._process, None
        self._timer.stop()
        if process:
            if process.poll() is None:
                process.kill()
            process.wait(5)
            self.changed.emit()

    def _look(self) -> None:
        if self._process and self._process.poll() is not None:
            self.stop()
