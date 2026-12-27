"""Looking whether iperf3 is up to date must not install anything."""
from __future__ import annotations

import logging
import subprocess

import pytest

from app.services.iperf_service import IperfService
from app.utils.file_utils import build_app_paths

LISTED = "이름   ID              버전  사용 가능  원본\niperf3 ar51an.iPerf3   3.18  3.19       winget\n"
NOTHING = "입력 조건과 일치하는 설치된 패키지를 찾을 수 없습니다.\n"


@pytest.mark.parametrize(
    ("newer", "code", "label"),
    [(LISTED, 0, "winget 업데이트"), (NOTHING, 2316632084, "최신 버전 사용 중"), ("", 1, "최신 버전 사용 중")],
    ids=["newer", "current", "winget-fails"],
)
def test_the_state_is_read_with_commands_that_only_list(tmp_path, monkeypatch, newer, code, label):
    calls: list[list[str]] = []

    def run(command):
        calls.append(command)
        if "--upgrade-available" in command:
            return subprocess.CompletedProcess(command, code, newer, "")
        return subprocess.CompletedProcess(command, 0, LISTED, "")

    service = IperfService(build_app_paths(tmp_path), logging.getLogger("test"))
    monkeypatch.setattr(service, "managed_install_supported", lambda: True)
    monkeypatch.setattr(service, "_run_capture", run)

    assert service.managed_install_state()["action_label"] == label
    assert [command[:2] for command in calls] == [["winget", "list"]] * 2
    assert all(service.WINGET_PACKAGE_ID in command for command in calls)
