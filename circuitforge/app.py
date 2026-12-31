"""Application start-up."""

from __future__ import annotations

import logging
import ssl
import sys
import time
import traceback
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths, Qt
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME, __version__
from .ai.keys import KeyStore
from .core import papers
from .core.gerber_set import compare, read_set
from .core.meshes import can_read_step
from .core.model import Board, FootprintDef, Trace
from .core.package import Choice, board_files, make_files
from .core.repairs import repair_all
from .core.schematic import SymbolDef
from .ui.documents import DOCUMENTS
from .ui.main_window import MainWindow
from .ui.theme import app_icon
from .ui.view3d_window import SOFTWARE_SETTING

log = logging.getLogger("circuitforge")


def data_folder() -> Path:
    folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _install_error_handler(window: MainWindow, log_file: Path) -> None:
    """Report unexpected errors and keep the work, instead of closing silently."""
    showing = False

    def handle(kind, value, trace) -> None:
        nonlocal showing
        text = "".join(traceback.format_exception(kind, value, trace))
        log.error("Unexpected error\n%s", text)
        if showing or issubclass(kind, KeyboardInterrupt):
            return
        showing = True
        try:
            window.autosave()
            window.log_error(f"Unexpected error: {value}")
            box = QMessageBox(
                QMessageBox.Icon.Critical,
                APP_NAME,
                f"Something went wrong: {value}\n\nUnsaved work has been copied for recovery. "
                f"Details are in {log_file}.",
                parent=window,
            )
            box.setDetailedText(text)
            box.exec()
        finally:
            showing = False

    sys.excepthook = handle


def _smoke_test(app: QApplication, window: MainWindow, picture: Path | None) -> bool:
    """Used by the build to prove that a packaged copy starts and that every part of it is there."""

    def settle() -> None:
        for _ in range(20):
            app.processEvents()

    # Qt swallows exceptions raised while painting.
    errors: list[BaseException] = []
    sys.excepthook = lambda _kind, value, _trace: errors.append(value)
    window.open_example()
    settle()
    if picture:
        window.grab().save(str(picture))
    board = window.state.board
    results = {
        "PCB": not window.pcb.canvas.grab().isNull() and bool(board.traces) and not window.state.issues,
        "copper zones": bool(board.fills),
        "STEP reader": can_read_step(),
    }
    now = datetime.now(UTC)
    documents = {name: make(window.state.project, "check", now) for name, make in DOCUMENTS.items()}
    files = make_files(window.state.project, "check", now, Choice(separate=True, documents=documents))
    with TemporaryDirectory() as folder:
        path = Path(folder) / "check.pdf"
        path.write_bytes(next(d for d in documents.values() if d.startswith(b"%PDF")))
        drawings = papers.Drawings()
        width, height, *_ = drawings.draw(papers.read(path)[0], 400)
        drawings.close()
    formats = {bytes(f.data()).decode() for f in QImageReader.supportedImageFormats()}
    results["documents and pictures"] = max(width, height) >= 400 and {"png", "jpg", "webp"} <= formats
    results["export"] = len(files) > 10 and all(files.values())
    with TemporaryDirectory() as folder:
        for name, text in board_files(window.state.project, "check", now).items():
            (Path(folder) / name).write_text(text, encoding="utf-8")
        read = read_set([Path(folder)])
    results["production files read back"] = all(d.same for d in compare(read, board).layers) and len(read.layers) > 7
    results["production files tab"] = not window.show_fab().grab().isNull()
    window.show_3d()
    settle()
    view = window._view3d.view if window._view3d else None
    # Not every build machine has a graphics driver, so this is reported but not required.
    seen = view is not None and view.works()
    log.info("3D view: %s", "works" if seen else "not available here")
    if view and seen and picture:
        view.grabFramebuffer().save(str(picture.with_name(f"{picture.stem}-3d.png")))
    window.show_workspace("schematic")
    settle()
    sheet = window.state.sheet
    results["schematic"] = not window.sheet.canvas.grab().isNull() and bool(sheet.design.wires) and not sheet.erc.issues
    repaired = repair_all(
        Board({k: o for k, o in board.objects.items() if not isinstance(o, Trace)}), window.state.sheet.design
    )
    results["repairs"] = bool(repaired.done) and not repaired.left
    window.run_simulation()
    end = time.monotonic() + 60
    while window.simulation.run_button.text() == "Stop" and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    results["simulation"] = window.simulation.results is not None
    log.info("Simulation: %s", window.simulation.status.text())
    settle()
    if picture:
        window.grab().save(str(picture.with_name(f"{picture.stem}-simulation.png")))
    window.show_calculators()
    settle()
    page = window._calculators.pages["trace-width"] if window._calculators else None
    results["calculators"] = page is not None and not page.grab().isNull() and bool(page.main())
    editors = [window.own_parts.editor(FootprintDef), window.own_parts.editor(SymbolDef)]
    editors[0].open(window.state.board.components[0].footprint)
    editors[1].open(sheet.design.parts[0].symbol)
    settle()
    results["part editors"] = all(e.model.design.items and not e.grab().isNull() for e in editors)
    for editor in editors:
        editor.model.doc.mark_saved()
        editor.close()
    window.show_assistant()
    window.assistant.explain_selected()
    settle()
    results["assistant"] = not window.assistant.grab().isNull() and ssl.create_default_context() is not None
    if sys.platform == "win32":  # elsewhere it depends on the desktop
        store = KeyStore()
        kept = store.lasting and store.set("smoke-test", "not a key") and KeyStore().get("smoke-test") == "not a key"
        results["credential storage"] = kept and store.set("smoke-test", "")
    for error in errors:
        log.error("Unexpected error", exc_info=error)
    results["no unexpected errors"] = not errors
    for name, passed in results.items():
        log.info("%s: %s", name, "passed" if passed else "FAILED")
    print("smoke test", "passed" if all(results.values()) else f"FAILED: {results}")
    return all(results.values())


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if "--version" in argv:
        print(f"{APP_NAME} {__version__}")
        return 0
    if sys.platform == "win32":
        import ctypes

        # Gives the taskbar button this application's icon instead of Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CircuitForge.Editor")
    if "--software-3d" in argv or QSettings(APP_NAME, APP_NAME).value(SOFTWARE_SETTING, False, type=bool):
        # Must be decided before the application exists.
        QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_UseSoftwareOpenGL)
    app = QApplication(argv[:1])
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setWindowIcon(app_icon())
    folder = data_folder()
    log_file = folder / "circuitforge.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(log_file, maxBytes=500_000, backupCount=2, encoding="utf-8")],
    )
    log.info("Starting %s on %s", __version__, sys.platform)
    window = MainWindow(QSettings(), folder / "recovery")
    if "--smoke-test" in argv:
        window.show()
        rest = argv[argv.index("--smoke-test") + 1 :]
        try:
            passed = _smoke_test(app, window, Path(rest[0]) if rest else None)
        except Exception:
            log.exception("The smoke test failed")
            traceback.print_exc()
            passed = False
        window.state.mark_saved()
        window.close()
        return 0 if passed else 1
    _install_error_handler(window, log_file)
    window.show()
    recovered = window.offer_recovery()
    files = [a for a in argv[1:] if not a.startswith("-")]
    if files:
        window.open_path(Path(files[0]))
    elif not recovered:
        window.show_start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
