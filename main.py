from __future__ import annotations

import ctypes
import importlib
import logging
import os
import sys
import tempfile
import threading
from collections.abc import Callable

def _run_legacy_ssh_worker() -> None:
    """Serve one isolated legacy SSH session for the packaged app, then exit.

    The app itself uses Paramiko 5, which no longer speaks SHA-1 key exchange,
    ssh-rsa or ssh-dss. Old devices are reached through this second process,
    which loads the pinned Paramiko 3.5.1 bundled in ``legacy_ssh``.
    """
    import runpy
    from pathlib import Path

    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    worker = (
        bundle / "netops_suite" / "modules" / "inspector_runtime" / "core"
        / "legacy_ssh_worker.py"
    )
    sys.dont_write_bytecode = True
    sys.argv = [str(worker), "--paramiko-path", str(bundle / "legacy_ssh"), *sys.argv[2:]]
    runpy.run_path(str(worker), run_name="__main__")


if sys.argv[1:2] == ["--legacy-ssh-worker"]:
    _run_legacy_ssh_worker()
    sys.exit(0)

# A portable update starts the new executable from a temporary folder to swap
# the program files of the unzipped copy. It must not open the UI or resolve
# the data folder, so it runs before any other import.
if sys.argv[1:2] == ["--apply-portable-update"]:
    from app.portable_update import run_apply_cli

    sys.exit(run_apply_cli(sys.argv[2:]))

# Some modules resolve the data folder at import time. Point the release smoke
# test at a throwaway folder before those imports, or a packaged build would
# create a "data" folder inside the payload the installer ships.
_SMOKE_TEST_DATA_ROOT: tempfile.TemporaryDirectory | None = None
if "--release-smoke-test" in sys.argv[1:]:
    _SMOKE_TEST_DATA_ROOT = tempfile.TemporaryDirectory(
        prefix="netops_suite_release_smoke_"
    )
    os.environ["NETOPS_SUITE_DATA_ROOT"] = _SMOKE_TEST_DATA_ROOT.name
    os.environ.pop("NETOPS_SUITE_USE_PROJECT_DATA", None)

from netops_suite import APP_ID, APP_NAME  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.ui.common.theme import apply_app_theme  # noqa: E402
from app.ui.startup_loading import StartupLoadingWindow  # noqa: E402
from app.utils.app_icon import load_app_icon  # noqa: E402
from app.version import __version__  # noqa: E402

# The parts of the app that take long to import. _load_application() fills them
# in once the loading window is on the screen.
AppState = None
MainWindow = None
_APPLICATION_PARTS = (
    ("app.app_state", "진단과 파일 전송 기능을 불러옵니다."),
    ("app.ui.tabs.inspector_tab", "장비 점검·백업 기능을 불러옵니다."),
    ("app.ui.tabs.config_builder_tab", "설정 명령 만들기 기능을 불러옵니다."),
    ("app.main_window", "메인 화면을 불러옵니다."),
)


def _load_application(report: Callable[[str], None] = lambda _detail: None) -> None:
    global AppState, MainWindow
    if AppState is not None and MainWindow is not None:
        return
    for name, detail in _APPLICATION_PARTS:
        report(detail)
        importlib.import_module(name)
    from app.app_state import AppState as loaded_state
    from app.main_window import MainWindow as loaded_window

    AppState = AppState or loaded_state
    MainWindow = MainWindow or loaded_window


# Needed by the first device list or inspection, not by the start.
_LATER_LIBRARIES = ("pandas", "openpyxl", "netmiko")
_LATER_LIBRARIES_DELAY_MS = 2500


def _load_later_libraries() -> None:
    """Import them behind the running app, so that first use does not stall."""

    def load() -> None:
        for name in _LATER_LIBRARIES:
            try:
                importlib.import_module(name)
            except ImportError as exc:
                logging.getLogger("netops_suite").warning("Library %s is not available: %s", name, exc)

    threading.Thread(target=load, name="load-libraries", daemon=True).start()


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass


def _run_release_smoke_test() -> int:
    """Initialize and tear down the packaged application without showing UI."""
    previous_data_root = os.environ.get("NETOPS_SUITE_DATA_ROOT")
    previous_project_data = os.environ.get("NETOPS_SUITE_USE_PROJECT_DATA")
    state = None
    window = None
    try:
        with _SMOKE_TEST_DATA_ROOT or tempfile.TemporaryDirectory(
            prefix="netops_suite_release_smoke_"
        ) as data_root:
            os.environ["NETOPS_SUITE_DATA_ROOT"] = data_root
            os.environ.pop("NETOPS_SUITE_USE_PROJECT_DATA", None)
            _set_windows_app_id()
            app = QApplication.instance() or QApplication(sys.argv)
            app.setApplicationName(APP_NAME)
            app.setOrganizationName(APP_NAME)
            app.setApplicationVersion(__version__)
            apply_app_theme(app)
            _load_application()
            state = AppState()
            window = MainWindow(state)
            guide_catalog = getattr(window, "guide_catalog", None)
            if guide_catalog is None or not guide_catalog.is_available:
                raise RuntimeError("Bundled user guide catalog is unavailable.")
            welcome_entry = guide_catalog.get("getting-started")
            if welcome_entry is None:
                raise RuntimeError("Bundled getting-started guide is unavailable.")
            welcome_markdown, welcome_error = guide_catalog.read_markdown(welcome_entry)
            if welcome_markdown is None:
                raise RuntimeError(
                    "Bundled getting-started guide could not be read: "
                    f"{welcome_error or 'unknown error'}"
                )
            app.processEvents()
            window.shutdown()
            window = None
            state = None
            app.processEvents()
        return 0
    except Exception as exc:
        logger = getattr(state, "logger", logging.getLogger("netops_suite"))
        logger.critical("Release smoke test failed during startup.", exc_info=True)
        if sys.stderr is not None:
            print(f"Release smoke test failed: {exc}", file=sys.stderr)
        return 1
    finally:
        if window is not None:
            window.shutdown()
        elif state is not None:
            state.shutdown()
        if previous_data_root is None:
            os.environ.pop("NETOPS_SUITE_DATA_ROOT", None)
        else:
            os.environ["NETOPS_SUITE_DATA_ROOT"] = previous_data_root
        if previous_project_data is None:
            os.environ.pop("NETOPS_SUITE_USE_PROJECT_DATA", None)
        else:
            os.environ["NETOPS_SUITE_USE_PROJECT_DATA"] = previous_project_data


def main() -> int:
    if "--release-smoke-test" in sys.argv[1:]:
        return _run_release_smoke_test()
    if "--version" in sys.argv[1:]:
        if sys.stdout is not None:
            print(f"{APP_NAME} {__version__}")
        return 0

    _set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(APP_NAME)
    app.setApplicationVersion(__version__)
    apply_app_theme(app)
    app_icon = load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    loading = StartupLoadingWindow(__version__)
    if not app_icon.isNull():
        loading.setWindowIcon(app_icon)
    loading.show()
    loading.set_step(0, "실행 환경 확인", "Windows 앱 식별자와 Qt 런타임을 준비했습니다.", 4)

    load_progress = {"value": 4}

    def report_load(detail: str) -> None:
        load_progress["value"] += 4
        loading.set_step(1, "프로그램 불러오기", detail, load_progress["value"])

    state_progress = {"value": 20}

    def report_state_startup(message: str, detail: str = "") -> None:
        state_progress["value"] = min(state_progress["value"] + 4, 62)
        service_keywords = ("서비스", "진단", "파일 전송", "업데이트", "PowerShell")
        step = 3 if any(keyword in message for keyword in service_keywords) else 2
        loading.set_step(step, message, detail, state_progress["value"])

    window_progress = {"value": 64}

    def report_window_startup(message: str, detail: str = "") -> None:
        window_progress["value"] = min(window_progress["value"] + 3, 92)
        loading.set_step(4, message, detail, window_progress["value"])

    state = None
    window = None
    try:
        _load_application(report_load)
        loading.set_step(2, "설정 파일 준비", "사용자 설정과 기본 프로파일을 확인합니다.", 20)
        state = AppState(startup_callback=report_state_startup)
        loading.set_step(3, "서비스 초기화 완료", "네트워크 진단과 파일 전송 기능을 사용할 준비가 됐습니다.", 62)

        window = MainWindow(state, startup_callback=report_window_startup)
        if not app_icon.isNull():
            window.setWindowIcon(app_icon)

        loading.set_step(5, "시작 데이터 갱신", "첫 화면에 필요한 네트워크 정보를 불러올 준비를 합니다.", 94)
        window.show()
        app.aboutToQuit.connect(window.shutdown)
        window.activate_startup_loading()
        loading.complete()
        loading.finish_after_minimum()
        QTimer.singleShot(_LATER_LIBRARIES_DELAY_MS, _load_later_libraries)

        if not state.paths.config_dir.exists():
            QMessageBox.warning(
                window,
                "Config Error",
                "Configuration directory could not be initialized. Some features may be unavailable.",
            )
    except Exception as exc:
        logger = getattr(state, "logger", logging.getLogger("netops_suite"))
        logger.critical("Application startup failed.", exc_info=True)
        if window is not None:
            window.shutdown()
        elif state is not None:
            state.shutdown()
        loading.fail("시작 실패", str(exc))
        QMessageBox.critical(
            loading,
            "Startup Error",
            f"NetOps Suite를 시작할 수 없습니다.\n\n{exc}",
        )
        return 1

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
