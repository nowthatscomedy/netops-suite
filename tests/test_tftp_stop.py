"""Stop is heard while a TFTP server is silent."""

from __future__ import annotations

import logging
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from app.services.tftp_service import TftpService


@pytest.mark.parametrize("way", ["download", "upload"])
def test_tftp_stop_is_heard_while_the_server_is_silent(tmp_path, way) -> None:
    source = tmp_path / "f.bin"
    source.write_bytes(b"old")
    stop = threading.Event()
    service = TftpService(SimpleNamespace(), logging.getLogger("silent"))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent:
        silent.bind(("127.0.0.1", 0))
        port = silent.getsockname()[1]
        threading.Timer(0.3, stop.set).start()
        started = time.monotonic()
        if way == "download":
            result = service.download_file("127.0.0.1", port, "f.bin", str(tmp_path), 10, 1, cancel_event=stop)
        else:
            result = service.upload_file("127.0.0.1", port, str(source), "f.bin", 10, 1, cancel_event=stop)

    assert time.monotonic() - started < 3
    assert result.payload[0].status == "중지"
    assert source.read_bytes() == b"old"
    assert list(tmp_path.glob("*.part")) == []
