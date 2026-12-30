"""Application start-up."""

from __future__ import annotations

import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QSettings, QStandardPaths, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME, __version__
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
    _install_error_handler(window, log_file)
    window.show()
    recovered = window.offer_recovery()
    files = [a for a in argv[1:] if not a.startswith("-")]
    if "--smoke-test" in argv:
        # Used by the build to prove that a packaged copy starts and can draw a board.
        window.open_example()
        for _ in range(10):
            app.processEvents()
        if len(argv) > argv.index("--smoke-test") + 1:
            window.grab().save(argv[argv.index("--smoke-test") + 1])
        drawn = not window.pcb.canvas.grab().isNull() and bool(window.state.board.traces) and not window.state.issues
        window.show_workspace("schematic")
        for _ in range(10):
            app.processEvents()
        window.show_3d()
        for _ in range(10):
            app.processEvents()
        view = window._view3d.view if window._view3d else None
        seen = view and not view.problem and not view.grabFramebuffer().isNull()
        print("3D view", "works" if seen else "is not available here")
        sheet = window.state.sheet
        ok = drawn and not window.sheet.canvas.grab().isNull() and sheet.design.wires and not sheet.erc.issues
        print("smoke test", "passed" if ok else "FAILED")
        window.state.mark_saved()
        window.close()
        return 0 if ok else 1
    if files:
        window.open_path(Path(files[0]))
    elif not recovered:
        window.show_start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
