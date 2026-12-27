from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

if not hasattr(os, "startfile"):
    os.startfile = lambda path: None  # Windows only; tests put their own in its place

import pytest  # noqa: E402 - project root must be available before test imports
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QMessageBox  # noqa: E402

# What these return stands for "closed without an answer".
WAITING_WINDOWS = {
    QMessageBox: dict.fromkeys(("question", "warning", "information", "critical"), QMessageBox.StandardButton.NoButton),
    QInputDialog: {"getText": ("", False), "getItem": ("", False), "getInt": (0, False), "getMultiLineText": ("", False)},
    QFileDialog: {
        "getOpenFileName": ("", ""), "getSaveFileName": ("", ""), "getOpenFileNames": ([], ""), "getExistingDirectory": "",
    },
}


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    return app


@pytest.fixture(scope="session", autouse=True)
def cleanup_qt_app_at_session_end():
    yield
    app = QApplication.instance()
    if app is not None:
        app.closeAllWindows()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


@pytest.fixture(autouse=True)
def keep_the_thread_name():
    """The inspection names its thread after the device; a test that calls it directly renames the main thread."""
    thread = threading.current_thread()
    name = thread.name
    yield
    thread.name = name


@pytest.fixture(autouse=True)
def leave_the_users_files_alone(monkeypatch, tmp_path_factory):
    """The config builder keeps its last file and its log beside the program. Who works with the program from this
    folder would find a test file there after every run."""
    from netops_suite.modules.config_builder.switch_configurator import desktop_impl

    folder = tmp_path_factory.mktemp("config-builder")
    monkeypatch.setattr(desktop_impl, "APP_STATE_PATH", folder / ".desktop_state.json")
    monkeypatch.setattr(desktop_impl, "ACTIVITY_LOG_PATH", folder / "activity.log")


@pytest.fixture(autouse=True)
def fail_on_waiting_windows(monkeypatch):
    """A window that waits for an answer nobody can give fails the test instead of holding it for ever."""
    opened: list[str] = []

    def closed_at_once(name: str, answer):
        def window(*args, **_kwargs):
            opened.append(f"{name}: " + " / ".join(str(arg) for arg in args if isinstance(arg, str))[:200])
            return answer

        return window

    for owner, answers in WAITING_WINDOWS.items():
        for name, answer in answers.items():
            monkeypatch.setattr(owner, name, closed_at_once(f"{owner.__name__}.{name}", answer))
    for owner in (QDialog, QMessageBox):
        monkeypatch.setattr(
            owner, "exec", lambda self: opened.append(f"{type(self).__name__}: {self.windowTitle()}") or QDialog.DialogCode.Rejected
        )
    yield
    if opened:
        pytest.fail("A window waited for an answer. Patch it in the test: " + "; ".join(opened), pytrace=False)


@pytest.fixture(autouse=True)
def flush_qt_deferred_deletes(fail_on_waiting_windows):
    """Close the windows of a test and give the application its plain looks back, so the order of tests does not matter."""
    yield
    app = QApplication.instance()
    if app is not None:
        for widget in app.topLevelWidgets():
            widget.close()
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        if app.styleSheet():
            app.setStyleSheet("")
            app.setPalette(app.style().standardPalette())
