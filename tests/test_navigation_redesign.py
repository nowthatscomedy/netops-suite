from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit

from app.app_state import AppState
from app.main_window import MainWindow
from app.models.network_models import NetworkAdapterInfo
from app.models.result_models import PingResult
from app.ui.common.disclosure import CollapsibleSection
from netops_suite.ui import tokens


@pytest.fixture
def workspace(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_maybe_check_updates_on_startup", lambda *_args: None)
    state = AppState(tmp_path)
    window = MainWindow(state)
    window.show()
    qapp.processEvents()
    yield window
    window.close()


def test_new_user_starts_at_home_and_cards_only_navigate(workspace, monkeypatch):
    window = workspace
    assert window.tab_widget.currentWidget() is window.home_page
    starts = []
    monkeypatch.setattr(window.diagnostics_tab, "_start_worker", lambda *a, **kw: starts.append(a))
    for key, button in window.home_page.task_buttons.items():
        window.navigate_to("home")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert window.tab_widget.currentWidget().property("mainPageKey") == key
    assert starts == []
    assert window._guide_dialog is None
    assert not window.help_dock.isVisible()


def test_menu_home_cards_and_page_titles_use_the_same_names(workspace):
    from PySide6.QtWidgets import QLabel

    window = workspace
    nav_titles = {
        window.nav_list.item(row).data(Qt.ItemDataRole.UserRole): window.nav_list.item(row).text()
        for row in range(window.nav_list.count())
    }
    home_titles = {key: heading for key, heading, _description in window.home_page.TASKS}
    for key, heading in home_titles.items():
        assert nav_titles[key] == heading
    assert nav_titles["inspector"] == "장비 점검·백업"
    assert window.inspector_tab.findChild(QLabel, "pageTitle").text() == nav_titles["inspector"]
    assert window.settings_tab.findChild(QLabel, "pageTitle").text() == "설정"


def test_transfer_server_pages_start_at_the_top(workspace, qapp):
    from PySide6.QtWidgets import QSplitter

    window = workspace
    window.resize(1280, 800)
    window.navigate_to("transfer")
    tab = window.diagnostics_tab
    tab.file_transfer_role_combo.setCurrentIndex(1)
    for mode in range(tab.file_transfer_mode_combo.count()):
        tab.file_transfer_mode_combo.setCurrentIndex(mode)
        qapp.processEvents()
        page = tab.file_transfer_page_stack.currentWidget()
        splitter = page.findChild(QSplitter)
        assert splitter.geometry().top() <= 8, mode


def test_target_hints_sit_directly_under_their_inputs(workspace, qapp):
    window = workspace
    window.resize(1280, 800)
    tab = window.diagnostics_tab
    for key in ("ping", "tcp"):
        window.navigate_to("diagnostics", key)
        qapp.processEvents()
        qapp.processEvents()
        edit = getattr(tab, f"{key}_targets_edit")
        hint = getattr(tab, f"{key}_targets_help_label")
        assert hint.height() == hint.heightForWidth(hint.width())
        assert hint.geometry().top() - edit.geometry().bottom() <= 8


def test_interface_empty_state_names_the_real_refresh_button(workspace):
    tab = workspace.interface_tab
    assert tab.refresh_button.text() in tab.adapter_empty_label.text()


def test_navigation_preserves_transfer_session_widgets_and_inputs(workspace):
    window = workspace
    tab = window.diagnostics_tab
    original = window.transfer_tab.transfer_page
    tab.ping_targets_edit.setPlainText("192.0.2.10")
    for _ in range(3):
        assert window.navigate_to("transfer")
        assert original.isVisibleTo(window)
        assert window.navigate_to("diagnostics", "ping")
    assert window.transfer_tab.transfer_page is original
    assert tab.ping_targets_edit.toPlainText() == "192.0.2.10"
    assert window.navigate_to("unknown") is False


def test_settings_section_change_does_not_navigate_when_focus_falls_back(workspace, qapp):
    window = workspace
    window.navigate_to("settings")
    window.settings_tab.show_section("storage")
    window.settings_tab.path_open_buttons["exports_dir"].setFocus()
    qapp.processEvents()
    window.settings_tab.show_section("maintenance")
    qapp.processEvents()
    assert window.tab_widget.currentWidget() is window.settings_tab
    assert window.settings_tab.reset_all_settings_button.isVisible()


@pytest.mark.parametrize("saved,expected", [
    ({"current_tab": 0}, "interface"),
    ({"current_tab": 1}, "diagnostics"),
    ({"current_tab": 2}, "wireless"),
    ({"current_tab": 3}, "inspector"),
    ({"current_tab": 4}, "config_builder"),
    ({"current_tab": 5}, "home"),
    ({"current_tab": 6}, "settings"),
    ({"current_tab": 7}, "settings"),
    ({"current_tab": "invalid"}, "home"),
    ({"current_page_key": "assistant", "current_tab": 5}, "home"),
    ({"current_page_key": "wireless", "current_tab": 0}, "wireless"),
])
def test_saved_workspace_migration(workspace, saved, expected):
    window = workspace
    window.state.app_config["ui_state"] = {"main_window": saved}
    window._restore_ui_state()
    assert window.tab_widget.currentWidget().property("mainPageKey") == expected


def test_legacy_transfer_restores_to_independent_workspace(workspace):
    window = workspace
    window.state.app_config["ui_state"] = {
        "main_window": {"current_page_key": "diagnostics"},
        "diagnostics_tab": {"current_tool_key": "transfer"},
        "extension": {"keep": True},
    }
    window._restore_ui_state()
    assert window.tab_widget.currentWidget() is window.transfer_tab
    window._save_ui_state()
    saved = window.state.get_ui_state()
    assert saved["main_window"]["current_page_key"] == "transfer"
    assert "current_tab" not in saved["main_window"]
    assert saved["extension"] == {"keep": True}


def test_context_help_docks_or_floats_and_returns_focus(workspace, qapp):
    window = workspace
    window.navigate_to("diagnostics", "ping")
    target = window.diagnostics_tab.ping_targets_edit
    target.setFocus()
    window.resize(1600, 900)
    qapp.processEvents()
    assert window.show_context_help()
    qapp.processEvents()
    assert not window.help_dock.isFloating()
    assert window.quick_help_panel.current_entry.id == "diagnostics.ping"
    window.navigate_to("transfer")
    assert window.quick_help_panel.current_entry.id == window._current_transfer_guide_id()
    window.resize(1024, 680)
    qapp.processEvents()
    qapp.processEvents()
    assert window.help_dock.isFloating()
    window.help_dock.hide()
    window.navigate_to("diagnostics", "ping")
    target.setFocus()
    window.show_context_help()
    window.help_dock.hide()
    qapp.processEvents()
    assert QApplication.focusWidget() is target


def test_changed_hidden_options_remain_visible_in_summary(qapp):
    section = CollapsibleSection("실행 옵션")
    option = QLineEdit("4")
    section.content_layout.addWidget(option)
    section.watch(option)
    option.setText("8")
    assert not section.isExpanded()
    assert "변경된 옵션 1개" in section.toggle_button.text()
    section.setExpanded(True)
    section.setExpanded(False)
    assert option.text() == "8"
    option.setText("4")
    assert section.toggle_button.text() == "실행 옵션"
    section.close()


def test_detached_builder_help_uses_active_editor_and_restores_its_focus(workspace, qapp):
    window = workspace
    window.navigate_to("config_builder")
    tab = window.config_builder_tab
    tab._open_full_editor()
    editor = tab._builder_window
    window.navigate_to("interface")
    target = tab.builder_widget.add_profile_combo
    editor.activateWindow()
    target.setFocus()
    qapp.processEvents()
    assert window.current_guide_id() == "config-builder"
    assert window.show_context_help()
    qapp.processEvents()
    assert window.quick_help_panel.current_entry.id == "config-builder"
    assert window.help_dock.isFloating()
    window.help_dock.hide()
    qapp.processEvents()
    assert QApplication.focusWidget() is target
    editor.close()


def test_every_work_page_has_a_visible_help_button_that_opens_context_help(workspace, qapp):
    from PySide6.QtWidgets import QPushButton

    window = workspace
    window.resize(1280, 800)
    for key in ("interface", "diagnostics", "wireless", "inspector", "config_builder", "transfer", "settings"):
        window.navigate_to(key)
        qapp.processEvents()
        page = window.tab_widget.currentWidget()
        buttons = [
            button
            for button in page.findChildren(QPushButton, "pageHelpButton")
            if button.isVisible()
        ]
        assert len(buttons) == 1, key
        window.help_dock.hide()
        QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert window.help_dock.isVisible(), key
        assert window.quick_help_panel.current_entry is not None


def _adapter(name, **values):
    return NetworkAdapterInfo(name=name, interface_description="", mac_address="", **values)


ETHERNET = _adapter(
    "이더넷", status="Up", ipv4="198.51.100.7", prefix_length=24, gateway="198.51.100.1",
    dns_servers=["198.51.100.53", "192.0.2.53"], dhcp_enabled=True, link_speed="1 Gbps",
)
HOST_ONLY = _adapter("호스트 전용", status="Up", ipv4="192.0.2.129", prefix_length=25)
VPN = _adapter("VPN", status="Disconnected")


def _other_adapters(home) -> list[str]:
    grid = home.adapter_grid
    return [grid.itemAt(index).widget().text() for index in range(grid.count())]


def test_home_draws_the_way_from_this_pc_to_its_dns_server(workspace):
    home, path = workspace.home_page, workspace.home_page.path
    workspace.interface_tab._populate_adapter_table([VPN, HOST_ONLY, ETHERNET])
    # The one that reaches other networks is drawn; the others are listed, connected ones first.
    assert path.adapter() is ETHERNET
    assert path.titles["pc"].text() == "이더넷"
    assert path.values["pc"].text() == "198.51.100.7/24"
    assert path.details["pc"].text() == "자동 (DHCP), 1 Gbps"
    assert path.values["gateway"].text() == "198.51.100.1"
    assert path.values["dns"].text() == "198.51.100.53"
    assert "192.0.2.53" in path.details["dns"].text()
    others = _other_adapters(home)
    assert others.index("호스트 전용") < others.index("VPN")
    assert "192.0.2.129/25" in others

    home.show_adapters([ETHERNET, *[HOST_ONLY] * (home.MAX_OTHERS + 2)])
    assert any("2개" in text for text in _other_adapters(home))
    # Both pages say the same about an adapter that is not in use.
    switched_off = _adapter("무선", status="Disabled")
    workspace.interface_tab._populate_adapter_table([ETHERNET, VPN, switched_off])
    table = workspace.interface_tab.adapter_table
    assert [table.item(row, 2).text() for row in range(3)] == ["연결됨", "연결 안 됨", "사용 안 함"]
    others = _other_adapters(home)
    assert others[others.index("VPN") + 1] == "연결 안 됨"
    assert others[others.index("무선") + 1] == "사용 안 함"
    home.show_adapters([VPN])
    assert path.values["pc"].text() == "연결 안 됨"
    assert path.targets() == {}
    home.show_adapters([])
    assert path.adapter() is None
    assert "찾지 못했습니다" in home.adapter_note.text()


@pytest.mark.parametrize(
    ("gateway", "dns", "kind", "words"),
    [
        (0.4, 7.2, "OK", "정상입니다"),
        (3.0, None, "WARN", "게이트웨이까지는"),
        (None, 9.0, "OK", "DNS 서버까지"),
        (None, None, "ERROR", "모두 응답하지 않습니다"),
    ],
)
def test_home_check_says_how_far_the_connection_reaches(workspace, monkeypatch, gateway, dns, kind, words):
    home = workspace.home_page
    asked = {}

    def answer(raw_targets, count, timeout_ms):
        asked["targets"] = raw_targets
        return [
            PingResult(name=name, target="", success=time is not None, status="", packet_loss=0, avg_rtt=time)
            for name, time in (("gateway", gateway), ("dns", dns))
        ]

    monkeypatch.setattr(workspace.state.ping_service, "run_multi_ping", answer)
    monkeypatch.setattr(
        workspace, "_start_worker", lambda fn, *args, on_result, on_error: on_result(fn(*args))
    )
    home.show_adapters([ETHERNET])
    home.check_button.click()
    assert asked["targets"] == "gateway,198.51.100.1\ndns,198.51.100.53"
    assert words in home.adapter_note.text()
    assert getattr(tokens, kind) in home.adapter_note.styleSheet()
    for key, time in (("gateway", gateway), ("dns", dns)):
        assert home.path.state(key) == (home.path.SILENT if time is None else home.path.ANSWERED)
    assert home.check_button.isEnabled()
    assert ("응답 없음" in home.path.accessibleDescription()) == (gateway is None or dns is None)


def test_home_check_reads_the_address_first_when_it_is_not_known(workspace, monkeypatch):
    home, tab = workspace.home_page, workspace.interface_tab
    read, checked = [], []
    monkeypatch.setattr(tab, "_start_worker", lambda *_args, **_kwargs: read.append(True))
    ping = workspace.state.ping_service.run_multi_ping
    # On Windows the first adapter list is also compared with PowerShell's once.
    monkeypatch.setattr(
        workspace, "_start_worker", lambda fn, *args, **_kwargs: checked.append(args) if fn == ping else None
    )
    home.show_adapter_message(home.START_NOTE)
    assert read == [] and checked == []  # opening the page sends nothing
    home.check_button.click()
    assert read == [True] and checked == []
    assert home.adapter_note.text() == home.LOADING_NOTE
    assert not home.check_button.isEnabled()

    tab._populate_adapter_table([ETHERNET])
    tab._set_loading(False)
    assert len(checked) == 1  # the check goes on by itself
    assert home.path.state("gateway") == home.path.CHECKING
    home.fail_check("시험 오류")
    assert "시험 오류" in home.adapter_note.text()
    assert home.path.state("gateway") == home.path.UNKNOWN
    assert home.check_button.isEnabled()
    home.adapter_refresh_button.click()
    assert read == [True, True]


def test_home_says_when_the_connection_could_not_be_read(workspace):
    home, tab = workspace.home_page, workspace.interface_tab
    home.show_adapters([])
    tab._set_loading(True)
    assert not home.adapter_refresh_button.isEnabled()
    tab._set_loading(False)  # the query ended without a result
    assert home.adapter_refresh_button.isEnabled() and home.check_button.isEnabled()
    assert "읽지 못했습니다" in home.adapter_note.text()

    home.show_adapters([ETHERNET])
    tab._set_loading(True)
    assert home.path.adapter() is ETHERNET  # still there while it is read again
    tab._set_loading(False)
    assert home.check_button.isEnabled()


def test_home_path_buttons_open_the_matching_tool_without_losing_input(workspace):
    home, diagnostics = workspace.home_page, workspace.diagnostics_tab
    home.show_adapters([ETHERNET])
    home.path.buttons["pc"].click()
    assert workspace.tab_widget.currentWidget() is workspace.interface_tab
    home.path.buttons["dns"].click()
    assert diagnostics._current_tool_key() == "dns"
    diagnostics.ping_targets_edit.clear()
    home.path.buttons["gateway"].click()
    assert diagnostics._current_tool_key() == "ping"
    assert diagnostics.ping_targets_edit.toPlainText() == "198.51.100.1"
    diagnostics.ping_targets_edit.setPlainText("내가 적은 목록,192.0.2.1")
    home.path.buttons["gateway"].click()
    assert diagnostics.ping_targets_edit.toPlainText() == "내가 적은 목록,192.0.2.1"
    assert "F1" in home.help_note.text()


def test_home_lists_the_newest_result_files(workspace, tmp_path, monkeypatch):
    import os
    from datetime import datetime

    from app.ui.home import describe_time, recent_result_files

    folder = tmp_path / "made"
    (folder / "backup" / "site" / "too-deep").mkdir(parents=True)
    names = ["old.xlsx", "backup/new.xlsx", "backup/site/middle.zip", "backup/site/too-deep/hidden.xlsx", "~$open.xlsx", "app.log"]
    for age, name in ((5, names[0]), (1, names[1]), (3, names[2]), (0, names[3]), (0, names[4]), (0, names[5])):
        (folder / name).write_text("x")
        os.utime(folder / name, (1_700_000_000 - age, 1_700_000_000 - age))
    files = recent_result_files(folder)
    assert [path.name for path, _time in files] == ["new.xlsx", "middle.zip", "old.xlsx"]
    assert len(recent_result_files(folder, 2)) == 2
    assert recent_result_files(tmp_path / "missing") == []

    home = workspace.home_page
    home.show_recent_files(files)
    assert home.recent_note.isHidden() and home.recent_list.count() == 3
    opened = []
    monkeypatch.setattr("app.main_window.QDesktopServices.openUrl", lambda url: opened.append(url.toLocalFile()))
    home.recent_list.itemAt(0).widget().click()
    assert [os.path.basename(path) for path in opened] == ["new.xlsx"]
    home.show_recent_files([])
    assert not home.recent_note.isHidden()

    now = datetime(2026, 12, 24, 20, 0)
    assert describe_time(datetime(2026, 12, 24, 9, 5).timestamp(), now) == "오늘 09:05"
    assert describe_time(datetime(2026, 12, 23, 9, 5).timestamp(), now) == "어제 09:05"
    assert describe_time(datetime(2026, 12, 1).timestamp(), now) == "12월 1일"
    assert describe_time(datetime(2025, 3, 2).timestamp(), now) == "2025-03-02"


@pytest.mark.parametrize("size", [(1024, 680), (1270, 825), (1600, 900)])
def test_header_help_and_profile_buttons_line_up(workspace, qapp, size):
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QPushButton

    window = workspace
    window.resize(*size)
    pairs = (
        ("inspector", window.inspector_tab, lambda tab: tab.profile_editor_button),
        ("config_builder", window.config_builder_tab, lambda tab: tab.profile_management_button),
    )
    for key, tab, action in pairs:
        window.navigate_to(key)
        qapp.processEvents()
        help_button = tab.findChild(QPushButton, "pageHelpButton")
        profile_button = action(tab)
        help_top = help_button.mapTo(tab, QPoint()).y()
        profile_top = profile_button.mapTo(tab, QPoint()).y()
        assert help_button.height() == profile_button.height(), key
        assert help_top == profile_top, key


def test_sidebar_utilities_share_one_column_and_size(workspace, qapp):
    from PySide6.QtCore import QPoint

    window = workspace
    for size in ((1024, 680), (1280, 800)):
        window.resize(*size)
        qapp.processEvents()
        buttons = (window.guide_button, window.view_button, window.admin_button, window.settings_button)
        lefts = {button.mapTo(window, QPoint()).x() for button in buttons}
        tops = [button.mapTo(window, QPoint()).y() for button in buttons]
        heights = {button.height() for button in buttons}
        widths = {button.width() for button in buttons}
        assert len(lefts) == len(heights) == len(widths) == 1, size
        gaps = {below - above for above, below in zip(tops, tops[1:])}
        assert len(gaps) == 1 and tops == sorted(tops), size
        assert all(not button.icon().isNull() for button in buttons)


def test_results_open_large_in_the_work_area_and_return(workspace, qapp):
    from PySide6.QtWidgets import QTableWidgetItem

    window = workspace
    window.resize(1280, 800)
    window.navigate_to("diagnostics")
    tab = window.diagnostics_tab
    tab.ping_table.insertRow(0)
    tab.ping_table.setItem(0, 0, QTableWidgetItem("gateway"))
    qapp.processEvents()
    small_height = tab.ping_table.height()

    tab.ping_result_focus_button.click()
    window.tcp_result_view_action.trigger()
    qapp.processEvents()
    assert window.is_result_focus_visible()
    assert window.result_focus_view.keys() == ("ping", "tcp")
    window.result_focus_view.select("ping")
    qapp.processEvents()
    assert tab.ping_table.isVisibleTo(window)
    assert tab.ping_table.height() > small_height
    assert window.ping_result_view_action.isChecked()
    assert tab.ping_result_focus_button.text() == "원래 자리로"

    QTest.keyClick(window.result_focus_view.back_button, Qt.Key.Key_Escape)
    qapp.processEvents()
    assert not window.is_result_focus_visible()
    assert window.tab_widget.currentWidget() is tab
    assert tab.ping_table.item(0, 0).text() == "gateway"
    assert tab.ping_table.isVisibleTo(window)
    assert not window.ping_result_view_action.isChecked()
    assert tab.ping_result_focus_button.text() == "크게 보기"

    tab.ping_result_focus_button.click()
    qapp.processEvents()
    window.navigate_to("home")
    qapp.processEvents()
    assert not window.is_result_focus_visible()
    assert not tab.is_result_dock_visible("ping")


def test_home_shows_the_address_at_startup_when_windows_answers_at_once(workspace, monkeypatch):
    window = workspace
    adapter = NetworkAdapterInfo("Wi-Fi", "Wi-Fi device", "", "Up", ipv4="192.0.2.30", prefix_length=24,
                                 gateway="192.0.2.1", dns_servers=["192.0.2.53"])
    reads = []

    def run_now(fn, *, on_result, on_finished, **_options):
        reads.append(fn)
        on_result([adapter])
        on_finished()

    monkeypatch.setattr(window.interface_tab, "_start_worker", run_now)
    service = window.state.network_interface_service

    # PowerShell needs seconds, so it still waits for a click.
    service.use_native_query = False
    window._start_visible_tab_initial_load()
    assert not reads and window.home_page.path.adapter() is None

    service.use_native_query = True
    monkeypatch.setattr(window, "_confirm_adapter_query", lambda _adapters: None)
    window._start_visible_tab_initial_load()
    window._start_visible_tab_initial_load()
    assert reads == [service.list_adapters]
    assert window.home_page.path.adapter() is adapter


@pytest.mark.parametrize("confirmed", [True, False])
def test_fast_adapter_query_is_checked_against_powershell_once_per_version(workspace, monkeypatch, confirmed):
    from app.version import __version__

    window = workspace
    service = window.state.network_interface_service
    service.use_native_query = True
    checks, reads = [], []
    monkeypatch.setattr(service, "confirm_native_query", lambda: checks.append(1) or confirmed)
    monkeypatch.setattr(window, "_start_worker", lambda fn, *, on_result, **_options: on_result(fn()))
    monkeypatch.setattr(window.interface_tab, "refresh_adapters", lambda: reads.append(1))

    window._confirm_adapter_query([])
    window._confirm_adapter_query([])
    assert checks == [1]
    # A different answer is replaced on screen, and remembered for the next start.
    assert reads == ([] if confirmed else [1])
    assert window.state.app_config["adapter_query"] == {"version": __version__, "powershell": not confirmed}

    window._adapter_query_confirmed = False  # the next start of the same version
    window._confirm_adapter_query([])
    assert checks == [1]


def test_window_disappears_before_running_jobs_are_waited_for(workspace, monkeypatch):
    window = workspace
    visible_while_waiting = []
    pool = window.state.thread_pool
    monkeypatch.setattr(
        window.state, "thread_pool",
        type("Pool", (), {"waitForDone": lambda _self, _ms: visible_while_waiting.append(window.isVisible())})(),
    )
    window.close()
    assert visible_while_waiting == [False]
    assert window.state.wireless_service._closing.is_set()
    window.state.thread_pool = pool
