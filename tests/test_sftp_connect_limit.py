"""SFTP connect obeys the time limit and says why it failed."""

from __future__ import annotations

import logging
import socket
from types import SimpleNamespace

import pytest

from app.services.ftp_client_service import FtpClientService


@pytest.mark.parametrize(
    ("error", "said"),
    [(TimeoutError(), "동안 응답이 없습니다"), (ConnectionRefusedError(), "연결을 거부"),
     (socket.gaierror(), "주소를 찾을 수 없습니다"), (OSError("unreachable"), "연결하지 못했습니다")],
)
def test_sftp_connect_obeys_the_time_limit_and_says_why(monkeypatch, error, said) -> None:
    limits = []

    def fails(address, timeout):
        limits.append(timeout)
        raise error

    monkeypatch.setattr(socket, "create_connection", fails)
    service = FtpClientService(SimpleNamespace(), logging.getLogger("sftp"))
    with pytest.raises(RuntimeError, match=said):
        service.connect("sftp", "192.0.2.1", 22, "admin", "pw", timeout_seconds=7)
    assert limits == [7]
