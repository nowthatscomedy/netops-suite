from __future__ import annotations

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import main as main_module


class _FakeApplication:
    def __init__(self, _argv):
        self.aboutToQuit = SimpleNamespace(connect=lambda _callback: None)

    def setApplicationName(self, _value):
        pass

    def setOrganizationName(self, _value):
        pass

    def setApplicationVersion(self, _value):
        pass

    def setWindowIcon(self, _value):
        pass

    def exec(self):
        return 0


class _FakeLoadingWindow:
    def __init__(self, _version):
        pass

    def setWindowIcon(self, _value):
        pass

    def show(self):
        pass

    def set_step(self, *_args):
        pass

    def fail(self, *_args):
        pass


class _FakeIcon:
    def isNull(self):
        return True


def _stub_startup_ui(monkeypatch):
    monkeypatch.setattr(main_module, "_set_windows_app_id", lambda: None)
    monkeypatch.setattr(main_module, "QApplication", _FakeApplication)
    monkeypatch.setattr(main_module, "StartupLoadingWindow", _FakeLoadingWindow)
    monkeypatch.setattr(main_module, "apply_app_theme", lambda _app: None)
    monkeypatch.setattr(main_module, "load_app_icon", _FakeIcon)
    monkeypatch.setattr(main_module.QMessageBox, "critical", lambda *_args: None)


def test_main_version_flag_exits_without_starting_ui(monkeypatch, capsys):
    monkeypatch.setattr(main_module.sys, "argv", ["NetOpsSuite.exe", "--version"])
    monkeypatch.setattr(main_module, "QApplication", lambda _argv: (_ for _ in ()).throw(AssertionError("UI started")))

    assert main_module.main() == 0
    assert main_module.__version__ in capsys.readouterr().out


def test_main_release_smoke_flag_dispatches_before_normal_ui(monkeypatch):
    monkeypatch.setattr(main_module.sys, "argv", ["NetOpsSuite.exe", "--release-smoke-test"])
    monkeypatch.setattr(main_module, "_run_release_smoke_test", lambda: 23)
    monkeypatch.setattr(
        main_module,
        "QApplication",
        lambda _argv: (_ for _ in ()).throw(AssertionError("normal UI started")),
    )

    assert main_module.main() == 23


def test_main_cleans_up_partial_state_when_window_creation_fails(monkeypatch):
    _stub_startup_ui(monkeypatch)
    monkeypatch.setattr(main_module.sys, "argv", ["NetOpsSuite.exe"])
    state = SimpleNamespace(shutdown_calls=0)

    def shutdown():
        state.shutdown_calls += 1

    state.shutdown = shutdown
    monkeypatch.setattr(main_module, "AppState", lambda **_kwargs: state)
    monkeypatch.setattr(
        main_module,
        "MainWindow",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("window failed")),
    )

    assert main_module.main() == 1
    assert state.shutdown_calls == 1


def test_main_handles_state_constructor_failure_without_unbound_cleanup(monkeypatch):
    _stub_startup_ui(monkeypatch)
    monkeypatch.setattr(main_module.sys, "argv", ["NetOpsSuite.exe"])
    monkeypatch.setattr(
        main_module,
        "AppState",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("state failed")),
    )

    assert main_module.main() == 1


def _run_python(code: str) -> str:
    """Run code in a fresh interpreter, where nothing has been imported yet."""
    completed = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(main_module.__file__).parent,
        capture_output=True, text=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def test_loading_window_needs_none_of_the_slow_imports():
    # They take seconds on a PC with a virus scanner; the window comes before them.
    assert _run_python(
        "import main, sys; "
        "slow = {'app.app_state', 'app.main_window', 'paramiko', 'yaml', 'openpyxl', 'pandas', 'netmiko'}; "
        "print(sorted(slow & set(sys.modules)))"
    ) == "[]"


def test_libraries_of_the_first_inspection_are_not_loaded_at_startup():
    assert _run_python(
        "import main, sys; main._load_application(); "
        "print(sorted({'pandas', 'netmiko', 'openpyxl'} & set(sys.modules)))"
    ) == "[]"


def test_a_missing_later_library_does_not_disturb_the_running_app(monkeypatch, caplog):
    started = []

    class RunNow:
        def __init__(self, target, **options):
            self.target, self.options = target, options

        def start(self):
            started.append(self.options["daemon"])
            self.target()

    monkeypatch.setattr(main_module.threading, "Thread", RunNow)
    monkeypatch.setattr(main_module, "_LATER_LIBRARIES", ("json", "no_such_library_for_this_test"))
    with caplog.at_level("WARNING", logger="netops_suite"):
        main_module._load_later_libraries()
    assert started == [True]
    assert "no_such_library_for_this_test" in caplog.text


def test_loading_steps_are_reported_while_the_app_is_imported(monkeypatch):
    reports = []
    monkeypatch.setattr(main_module, "AppState", None)
    monkeypatch.setattr(main_module, "MainWindow", None)
    main_module._load_application(reports.append)
    assert len(reports) == len(main_module._APPLICATION_PARTS)
    assert main_module.AppState is not None and main_module.MainWindow is not None
