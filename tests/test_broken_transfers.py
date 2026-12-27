"""A transfer that is stopped or breaks off must not look like a finished one."""

from __future__ import annotations

import errno
import ftplib
import logging
import os
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import paramiko
import pytest
from paramiko.sftp import CMD_CLOSE, CMD_HANDLE, CMD_OPEN, CMD_WRITE, SFTP_FLAG_CREATE, SFTP_FLAG_WRITE, int64
from PySide6.QtWidgets import QMessageBox

from app.models.ftp_models import FtpRemoteEntry
from app.models.result_models import OperationResult
from app.services import ftp_client_service as client_module
from app.services import ftp_server_service as server_module
from app.services.ftp_client_service import ConnectionLost, FtpClientService
from app.services.ftp_server_service import FtpServerService
from app.services.scp_client_service import ScpClientService
from app.services.scp_server_service import ScpServerService
from app.services.tftp_service import TftpService
from app.ui.tabs.diagnostics_tab import DiagnosticsTab
from app.utils import transfer_helpers
from app.utils.file_utils import build_app_paths
from app.utils.transfer_helpers import IncomingFile, LocalFileError, UploadedFile
from tests.test_diagnostics_state import build_fake_state
from tests.test_file_transfers import Recorder, ServerThread, _free_port, _wait_for, folders  # noqa: F401 - fixture

LOGGER = logging.getLogger("broken-transfer-test")
OLD = b"the copy from yesterday"
IMAGE = bytes(range(251)) * 20_000  # about 5 MB


def _names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir())


def _reset(connection: socket.socket) -> None:
    """Break a connection the way a firewall or a restarted device does."""
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    connection.close()


# ------------------------------------------------------------- the file itself


def test_a_file_gets_its_name_only_when_it_is_complete(tmp_path) -> None:
    path = tmp_path / "SW1.cfg"
    path.write_bytes(OLD)
    with IncomingFile(path) as incoming:
        incoming.write(b"new ")
        assert _names(tmp_path) == ["SW1.cfg", "SW1.cfg.part"]
        assert path.read_bytes() == OLD
        incoming.write(b"content")
    assert _names(tmp_path) == ["SW1.cfg"]
    assert path.read_bytes() == b"new content"

    with pytest.raises(RuntimeError, match="cable"), IncomingFile(path) as incoming:
        incoming.write(b"half")
        raise RuntimeError("cable")
    assert _names(tmp_path) == ["SW1.cfg"]
    assert path.read_bytes() == b"new content"


def test_a_part_file_that_is_there_is_never_written_over(tmp_path) -> None:
    (tmp_path / "a.bin.part").write_bytes(b"of another program")
    with IncomingFile(tmp_path / "a.bin") as first, IncomingFile(tmp_path / "a.bin") as second:
        assert (first.part_path.name, second.part_path.name) == ("a.bin.2.part", "a.bin.3.part")
        first.write(b"1")
        second.write(b"2")
    assert _names(tmp_path) == ["a.bin", "a.bin.part"]
    assert (tmp_path / "a.bin.part").read_bytes() == b"of another program"


def test_a_name_of_full_length_can_be_received(tmp_path) -> None:
    path = tmp_path / ("x" * 250 + ".cfg")
    with IncomingFile(path) as incoming:
        incoming.write(b"ok")
        assert len(incoming.part_path.name) <= 255
    assert path.read_bytes() == b"ok"


def test_a_file_held_for_a_moment_is_replaced_a_little_later(tmp_path, monkeypatch) -> None:
    replace, attempts = os.replace, []

    def busy(source, target):
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError(errno.EACCES, "in use")
        replace(source, target)

    monkeypatch.setattr(transfer_helpers.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(transfer_helpers.os, "replace", busy)
    path = tmp_path / "SW1.cfg"
    path.write_bytes(OLD)
    with IncomingFile(path) as incoming:
        incoming.write(b"new")
    assert path.read_bytes() == b"new"
    assert len(attempts) == 3

    # A program that keeps the file open may still let others write to it.
    monkeypatch.setattr(transfer_helpers.os, "replace", lambda *_names: (_ for _ in ()).throw(PermissionError(13, "in use")))
    with IncomingFile(path) as incoming:
        incoming.write(b"newer")
    assert path.read_bytes() == b"newer"
    assert _names(tmp_path) == ["SW1.cfg"]

    monkeypatch.setattr(transfer_helpers.shutil, "copyfile", lambda *_names: (_ for _ in ()).throw(PermissionError(13, "in use")))
    with pytest.raises(LocalFileError, match="'SW1.cfg.part' 파일에 있습니다"), IncomingFile(path) as incoming:
        incoming.write(b"newest")
    assert path.read_bytes() == b"newer"
    assert (tmp_path / "SW1.cfg.part").read_bytes() == b"newest"


def test_a_file_that_cannot_be_written_is_named_before_the_transfer(tmp_path) -> None:
    (tmp_path / "taken").mkdir()
    with pytest.raises(LocalFileError, match="저장하지 못했습니다"):
        IncomingFile(tmp_path / "taken")
    assert _names(tmp_path) == ["taken"]
    full = LocalFileError.from_error("저장하지", tmp_path / "a.bin", OSError(errno.ENOSPC, "No space left on device"))
    assert "저장 공간이 부족합니다" in str(full)


def test_an_upload_that_breaks_off_is_kept_beside_the_old_file(tmp_path) -> None:
    log: list[str] = []
    path = tmp_path / "SW1.cfg"
    path.write_bytes(OLD)
    for content in (b"half", b"another half"):
        upload = UploadedFile(path, lambda: False, log.append)
        upload.write(content)
        upload.close()
        upload.close()
    assert _names(tmp_path) == ["SW1.cfg", "SW1.cfg.part"]
    assert path.read_bytes() == OLD
    assert (tmp_path / "SW1.cfg.part").read_bytes() == b"another half"  # only the last one is kept
    assert len(log) == 2
    assert "업로드 중단" in log[0] and "SW1.cfg.part" in log[0]

    UploadedFile(tmp_path / "nothing.cfg", lambda: False, log.append).close()
    assert "nothing.cfg.part" not in _names(tmp_path)

    # The device sends it again, this time to the end.
    upload = UploadedFile(path, lambda: True, log.append)
    upload.write(b"whole")
    upload.close()
    assert path.read_bytes() == b"whole"
    assert "업로드 완료" in log[-1]


# ----------------------------------------------------- FTP and SFTP as a client


@pytest.fixture
def connected(tmp_path, folders, monkeypatch) -> Iterator[Callable[..., tuple[FtpClientService, str, ServerThread]]]:  # noqa: F811
    """Starts the program's own server for a protocol and connects to it."""
    shared, local = folders
    (shared / "image.bin").write_bytes(IMAGE)
    (local / "image.bin").write_bytes(OLD)
    monkeypatch.setattr(client_module.ProgressLimiter, "due", lambda _self: True)
    monkeypatch.setattr(server_module.FTPHandler, "use_sendfile", False)
    paths = build_app_paths(tmp_path / "app")
    client = FtpClientService(paths, LOGGER)
    opened: list[tuple[str, ServerThread]] = []

    def connect(protocol: str, *, timeout: int = 5) -> tuple[FtpClientService, str, ServerThread]:
        port = _free_port(socket.SOCK_STREAM)
        server = ServerThread(
            lambda **options: FtpServerService(paths, LOGGER).run_temporary_server(
                protocol, "127.0.0.1", port, str(shared), "admin", "test-only", False, False, **options
            ),
            "[서버 시작]",
        )
        answer = client.connect(protocol, "127.0.0.1", port, "admin", "test-only", timeout_seconds=timeout)
        opened.append((answer.payload["session_id"], server))
        return client, answer.payload["session_id"], server

    yield connect
    for session, server in opened:
        if client.is_connected(session):
            client.disconnect(session)
        server.stop()


def _entry(name: str = "image.bin") -> FtpRemoteEntry:
    return FtpRemoteEntry(name=name, entry_type="file", size_bytes=len(IMAGE), remote_path=f"/{name}")


class ActsAfter(Recorder):
    """Does something once a transfer has moved a megabyte."""

    def __init__(self, action: Callable[[], object]) -> None:
        super().__init__()
        self.action: Callable[[], object] | None = action

    def emit(self, event: dict) -> None:
        super().emit(event)
        if event["kind"] == "transfer" and self.action and event["result"].transferred_bytes > 1_000_000:
            action, self.action = self.action, None
            action()


def _like_windows(monkeypatch) -> None:
    """There the FTP library cannot see beforehand that a TLS connection is gone."""
    import pyftpdlib.handlers.ftps.ssl as tls_module

    monkeypatch.setattr(tls_module, "os", SimpleNamespace(name="nt", write=os.write))


@pytest.mark.parametrize("protocol", ["ftp", "ftps", "ftps as on Windows", "sftp"])
def test_stopping_a_download_keeps_the_old_file_and_the_connection(connected, folders, monkeypatch, protocol) -> None:  # noqa: F811
    if "Windows" in protocol:
        _like_windows(monkeypatch)
    client, session, _server = connected(protocol.split()[0])
    stop = threading.Event()
    report = ActsAfter(stop.set)
    answer = client.download_files(
        session, [_entry(), _entry("later.bin")], str(folders[1]), progress_callback=report, cancel_event=stop
    )

    assert answer.message == "다운로드를 중지했습니다. 끝난 파일은 0개입니다."
    assert report.transfers()[-1]["status"] == "중지"  # the row does not stay at "진행 중"
    assert "[다운로드 중지]" in report.texts() and "완료" not in report.texts()
    assert _names(folders[1]) == ["image.bin"]
    assert (folders[1] / "image.bin").read_bytes() == OLD
    # Before, every command after a stop got the answer to the one before it.
    for _ in range(2):
        assert [entry.name for entry in client.list_directory(session, "/").payload["entries"]] == ["image.bin"]
    client.download_files(session, [_entry()], str(folders[1]))
    assert (folders[1] / "image.bin").read_bytes() == IMAGE


@pytest.mark.parametrize("protocol", ["ftp", "sftp"])
def test_a_download_that_breaks_off_keeps_the_old_file(connected, folders, protocol) -> None:  # noqa: F811
    client, session, _server = connected(protocol)
    connection = client._sessions[session]
    # The network goes away under the connection.
    pipe = connection.transport.sock if protocol == "sftp" else None

    def cut() -> None:
        if pipe is not None:
            pipe.shutdown(socket.SHUT_RDWR)
        else:
            raise ConnectionResetError(errno.ECONNRESET, "Connection reset by peer")

    report = ActsAfter(cut)
    with pytest.raises(ConnectionLost, match="연결이 끊겼습니다.*다시 연결하세요"):
        client.download_files(session, [_entry()], str(folders[1]), progress_callback=report)

    last = report.transfers()[-1]
    assert last["status"] == "오류"
    assert "연결이 끊겼습니다" in last["result"].error
    assert _names(folders[1]) == ["image.bin"]
    assert (folders[1] / "image.bin").read_bytes() == OLD
    assert not client.is_connected(session)


@pytest.mark.parametrize("protocol", ["ftp", "sftp"])
def test_a_server_that_falls_silent_does_not_keep_the_download_waiting(connected, folders, monkeypatch, protocol) -> None:  # noqa: F811
    from pyftpdlib.handlers import DTPHandler

    client, session, _server = connected(protocol, timeout=1)
    silent = threading.Event()
    send, read = DTPHandler.send, server_module._RootedSFTPHandle.read
    monkeypatch.setattr(DTPHandler, "send", lambda self, data: time.sleep(0.05) or 0 if silent.is_set() else send(self, data))

    def held(self, offset, length):
        while silent.is_set():
            time.sleep(0.05)
        return read(self, offset, length)

    monkeypatch.setattr(server_module._RootedSFTPHandle, "read", held)
    started = time.monotonic()
    try:
        # Over SFTP there was no limit: a pulled cable meant waiting for good.
        with pytest.raises(ConnectionLost, match="1초 동안 응답하지 않아"):
            client.download_files(session, [_entry()], str(folders[1]), progress_callback=ActsAfter(silent.set))
        assert time.monotonic() - started < 4
    finally:
        silent.clear()
    assert (folders[1] / "image.bin").read_bytes() == OLD
    assert _names(folders[1]) == ["image.bin"]
    assert not client.is_connected(session)


def test_a_server_that_does_not_answer_a_stop_is_left_soon(connected, folders, monkeypatch) -> None:  # noqa: F811
    client, session, _server = connected("ftp", timeout=30)
    connection = client._sessions[session].client
    answer_to, limits = connection.voidresp, []
    stop = threading.Event()

    def silent_after_the_stop() -> str:
        if not stop.is_set():
            return answer_to()
        limits.append(connection.sock.gettimeout())
        raise TimeoutError("timed out")

    monkeypatch.setattr(connection, "voidresp", silent_after_the_stop)
    answer = client.download_files(
        session, [_entry()], str(folders[1]), progress_callback=ActsAfter(stop.set), cancel_event=stop
    )
    assert answer.payload[0].status == "중지"  # no error message for something the user asked for
    assert limits == [5]
    assert not client.is_connected(session)


@pytest.mark.parametrize("protocol", ["ftp", "sftp"])
def test_a_refused_download_leaves_no_empty_file(connected, folders, protocol) -> None:  # noqa: F811
    client, session, _server = connected(protocol)
    (folders[1] / "gone.cfg").write_bytes(OLD)
    report = Recorder()
    with pytest.raises(RuntimeError, match="서버") as failure:
        client.download_files(session, [_entry("gone.cfg")], str(folders[1]), progress_callback=report)
    assert not isinstance(failure.value, ConnectionLost)
    assert report.transfers()[-1]["status"] == "오류"
    assert (folders[1] / "gone.cfg").read_bytes() == OLD
    assert client.is_connected(session)
    assert client.list_directory(session, "/").payload["cwd"] == "/"


@pytest.mark.parametrize("protocol", ["ftp", "sftp"])
def test_a_full_disk_is_not_taken_for_a_lost_connection(connected, folders, monkeypatch, protocol) -> None:  # noqa: F811
    client, session, _server = connected(protocol)
    write, written = IncomingFile.write, []

    def full(self, data):
        written.append(len(data))
        if sum(written) > 1_000_000:
            raise LocalFileError.from_error("저장하지", self.path, OSError(errno.ENOSPC, "No space left on device"))
        return write(self, data)

    monkeypatch.setattr(IncomingFile, "write", full)
    with pytest.raises(RuntimeError, match="저장 공간이 부족합니다"):
        client.download_files(session, [_entry()], str(folders[1]))
    assert _names(folders[1]) == ["image.bin"]
    assert client.is_connected(session)
    assert client.list_directory(session, "/").payload["cwd"] == "/"


@pytest.mark.parametrize("protocol", ["ftp", "sftp"])
def test_stopping_an_upload_leaves_no_half_file_on_the_server(connected, folders, protocol) -> None:  # noqa: F811
    client, session, _server = connected(protocol)
    (folders[1] / "new.bin").write_bytes(IMAGE)
    stop = threading.Event()
    report = ActsAfter(stop.set)
    answer = client.upload_files(
        session, [str(folders[1] / "new.bin")], "/", progress_callback=report, cancel_event=stop
    )
    assert answer.message.startswith("업로드를 중지했습니다")
    assert report.transfers()[-1]["status"] == "중지"
    assert "[업로드 완료]" not in report.texts()
    assert [entry.name for entry in client.list_directory(session, "/").payload["entries"]] == ["image.bin"]


def test_a_lost_connection_is_shown_once_on_the_page(qapp, tmp_path, monkeypatch) -> None:
    state = build_fake_state(tmp_path)
    open_sessions = {"s1"}
    calls: list[str] = []

    def download(*_args, **_options):
        calls.append("download")
        open_sessions.clear()
        raise ConnectionLost("서버와 연결이 끊겼습니다. 네트워크를 확인하고 다시 연결하세요.")

    def refresh(*_args, **_options):
        calls.append("list")
        return OperationResult(True, "목록", payload={"cwd": "/", "entries": [_entry()]})

    state.ftp_client_service = SimpleNamespace(
        is_connected=lambda session: session in open_sessions,
        list_directory=refresh,
        download_files=download,
        runtime_support_status=lambda _protocol: OperationResult(True, "ready"),
    )
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text, *_rest: warnings.append(text))
    tab = DiagnosticsTab(state)
    monkeypatch.setattr(tab, "_confirm_transfer_preflight", lambda **_details: True)
    tab.ftp_client_host_edit.setText("192.0.2.10")
    tab.ftp_client_local_folder_edit.setText(str(tmp_path))
    tab._finish_ftp_connect(
        OperationResult(True, "연결", payload={"session_id": "s1", "cwd": "/", "entries": [_entry()]})
    )
    tab.ftp_remote_table.selectRow(0)
    tab._download_ftp_files()

    assert calls == ["download"]  # no second attempt that fails as well
    assert len(warnings) == 1 and "다시 연결하세요" in warnings[0]
    assert "연결이 끊겼습니다" in tab.ftp_client_status_label.text()
    assert tab.ftp_client_connect_button.isEnabled()
    assert not tab.ftp_client_download_button.isEnabled()
    assert tab.ftp_client_host_edit.text() == "192.0.2.10"


# ------------------------------------------------- the servers of this program


def _vanish(device: ftplib.FTP, data: socket.socket) -> None:
    device.file.close()  # it keeps the connection open otherwise
    _reset(data)
    _reset(device.sock)


def _login(server_port: int) -> ftplib.FTP:
    device = ftplib.FTP()
    device.connect("127.0.0.1", server_port, timeout=5)
    device.login("admin", "test-only")
    device.voidcmd("TYPE I")
    return device


def _port_of(client: FtpClientService, session: str) -> int:
    connection = client._sessions[session]
    return (connection.transport.sock if connection.transport else connection.client.sock).getpeername()[1]


def test_ftp_server_keeps_the_old_backup_when_a_device_breaks_off(connected, folders) -> None:  # noqa: F811
    shared = folders[0]
    client, session, server = connected("ftp")
    (shared / "SW1.cfg").write_bytes(OLD)
    port = _port_of(client, session)

    device = _login(port)
    data = device.transfercmd("STOR SW1.cfg")
    data.sendall(IMAGE[:300_000])
    _wait_for(lambda: (shared / "SW1.cfg.part").exists() and (shared / "SW1.cfg.part").stat().st_size > 0)
    _vanish(device, data)
    _wait_for(lambda: "[업로드 중단]" in server.log.texts())
    assert "SW1.cfg.part 파일에 있습니다" in server.log.texts()
    assert "[업로드 완료]" not in server.log.texts()
    assert (shared / "SW1.cfg").read_bytes() == OLD
    assert IMAGE.startswith((shared / "SW1.cfg.part").read_bytes())

    # Going on from the end of the old file would mix the two.
    device = _login(port)
    for command, offset in (("APPE SW1.cfg", None), ("STOR SW1.cfg", len(OLD))):
        with pytest.raises(ftplib.error_perm, match="Send the whole file again"):
            device.transfercmd(command, offset)
    assert (shared / "SW1.cfg").read_bytes() == OLD

    device.storbinary("STOR SW1.cfg", (folders[0] / "image.bin").open("rb"))
    assert device.size("SW1.cfg") == len(IMAGE)  # the name is there when the server says so
    assert (shared / "SW1.cfg").read_bytes() == IMAGE
    # From now on adding to the file is fine again.
    with (folders[1] / "image.bin").open("rb") as more:
        device.storbinary("APPE SW1.cfg", more)
    assert (shared / "SW1.cfg").read_bytes() == IMAGE + OLD
    device.quit()


def test_ftps_server_lets_go_of_a_device_that_is_gone(connected, folders, monkeypatch) -> None:  # noqa: F811
    _like_windows(monkeypatch)
    shared = folders[0]
    client, session, server = connected("ftps")
    (shared / "SW1.cfg").write_bytes(OLD)
    device = ftplib.FTP_TLS()
    device.connect("127.0.0.1", _port_of(client, session), timeout=5)
    device.login("admin", "test-only")
    device.prot_p()
    device.voidcmd("TYPE I")
    data = device.transfercmd("STOR SW1.cfg")
    data.sendall(IMAGE[:300_000])
    _wait_for(lambda: (shared / "SW1.cfg.part").exists() and (shared / "SW1.cfg.part").stat().st_size > 0)
    _vanish(device, data)
    # The server went on trying to end the encryption and never closed the file.
    _wait_for(lambda: "[업로드 중단]" in server.log.texts() and "[연결 종료]" in server.log.texts(), 5)
    assert (shared / "SW1.cfg").read_bytes() == OLD
    assert client.list_directory(session, "/").payload["cwd"] == "/"

    # A device that says goodbye as it should has sent the whole file.
    device = ftplib.FTP_TLS()
    device.connect("127.0.0.1", _port_of(client, session), timeout=5)
    device.login("admin", "test-only")
    device.prot_p()
    device.storbinary("STOR SW1.cfg", (shared / "image.bin").open("rb"))
    device.quit()
    assert (shared / "SW1.cfg").read_bytes() == IMAGE


def test_ftp_server_ignores_an_upload_whose_data_never_comes(connected, folders) -> None:  # noqa: F811
    # What happens when a firewall between them blocks the data connection.
    shared = folders[0]
    client, session, server = connected("ftp")
    (shared / "SW1.cfg").write_bytes(OLD)
    device = _login(_port_of(client, session))
    device.sendcmd("PASV")
    device.putcmd("STOR SW1.cfg")
    assert device.getresp().startswith("150")
    device.close()
    _wait_for(lambda: "[업로드 중단]" in server.log.texts())
    assert _names(shared) == ["SW1.cfg", "image.bin"]
    assert (shared / "SW1.cfg").read_bytes() == OLD


def test_ftp_server_tells_the_device_when_the_file_could_not_be_kept(connected, folders, monkeypatch) -> None:  # noqa: F811
    client, session, server = connected("ftp")
    device = _login(_port_of(client, session))
    monkeypatch.setattr(
        transfer_helpers, "_put_in_place", lambda *_paths: (_ for _ in ()).throw(PermissionError(13, "in use"))
    )
    with pytest.raises(ftplib.error_temp, match="451"):
        device.storbinary("STOR SW1.cfg", (folders[0] / "image.bin").open("rb"))
    assert "[업로드 실패]" in server.log.texts()
    assert device.pwd() == "/"
    device.quit()


class RawSftp:
    """Opens a file the way scp and WinSCP do: without asking for an empty one."""

    def __init__(self, port: int) -> None:
        self.transport = paramiko.Transport(("127.0.0.1", port))
        self.transport.connect(username="admin", password="test-only")
        self.sftp = paramiko.SFTPClient.from_transport(self.transport)

    def open(self, name: str) -> bytes:
        kind, answer = self.sftp._request(
            CMD_OPEN, name.encode(), SFTP_FLAG_WRITE | SFTP_FLAG_CREATE, paramiko.SFTPAttributes()
        )
        assert kind == CMD_HANDLE
        return answer.get_binary()

    def write(self, handle: bytes, offset: int, data: bytes) -> None:
        self.sftp._request(CMD_WRITE, handle, int64(offset), data)

    def close(self, handle: bytes) -> None:
        self.sftp._request(CMD_CLOSE, handle)


def test_sftp_server_keeps_the_old_backup_when_a_device_breaks_off(connected, folders) -> None:  # noqa: F811
    shared = folders[0]
    client, session, server = connected("sftp")
    (shared / "SW1.cfg").write_bytes(OLD)
    port = _port_of(client, session)

    device = RawSftp(port)
    upload = device.sftp.open("/SW1.cfg", "wb")
    upload.write(IMAGE[:300_000])
    assert upload.stat().st_size == 300_000
    device.transport.sock.close()
    _wait_for(lambda: "[SFTP 업로드 중단]" in server.log.texts())
    assert (shared / "SW1.cfg").read_bytes() == OLD
    assert (shared / "SW1.cfg.part").read_bytes() == IMAGE[:300_000]

    device = RawSftp(port)
    handle = device.open("/SW1.cfg")
    with pytest.raises(OSError):
        device.write(handle, len(OLD), b"the rest")
    device.close(handle)
    assert (shared / "SW1.cfg").read_bytes() == OLD
    with device.sftp.open("/SW1.cfg", "wb") as upload:
        upload.write(b"whole")
    assert (shared / "SW1.cfg").read_bytes() == b"whole"
    assert "[SFTP 업로드 완료]" in server.log.texts()
    device.transport.close()


def test_sftp_server_goes_on_with_a_file_instead_of_filling_it_with_zeros(connected, folders) -> None:  # noqa: F811
    shared = folders[0]
    client, session, _server = connected("sftp")
    device = RawSftp(_port_of(client, session))

    (shared / "half.bin").write_bytes(IMAGE[:100_000])
    handle = device.open("/half.bin")
    device.write(handle, 100_000, IMAGE[100_000:120_000])
    device.write(handle, 120_000, IMAGE[120_000:130_000])
    device.close(handle)
    assert (shared / "half.bin").read_bytes() == IMAGE[:130_000]

    # scp sends a shorter file from the start: nothing of the old one stays.
    handle = device.open("/half.bin")
    device.write(handle, 0, b"short")
    device.close(handle)
    assert (shared / "half.bin").read_bytes() == b"short"

    # Opened and closed without a write, or continued behind its end.
    device.close(device.open("/half.bin"))
    handle = device.open("/half.bin")
    with pytest.raises(OSError):
        device.write(handle, 9, b"!")
    assert (shared / "half.bin").read_bytes() == b"short"
    device.transport.close()
    _wait_for(lambda: _names(shared) == ["half.bin", "image.bin"])


@pytest.fixture
def scp_port(tmp_path, folders) -> Iterator[tuple[int, ServerThread]]:  # noqa: F811
    port = _free_port(socket.SOCK_STREAM)
    server = ServerThread(
        lambda **options: ScpServerService(build_app_paths(tmp_path / "app"), LOGGER).run_temporary_server(
            "127.0.0.1", port, str(folders[0]), "admin", "test-only", False, **options
        ),
        "[SCP 서버 시작]",
    )
    yield port, server
    server.stop()


def test_scp_server_keeps_the_old_backup_when_a_device_breaks_off(scp_port, folders, tmp_path) -> None:  # noqa: F811
    shared, local = folders
    port, server = scp_port
    (shared / "SW1.cfg").write_bytes(OLD)
    device = paramiko.Transport(("127.0.0.1", port))
    device.connect(username="admin", password="test-only")
    channel = device.open_session()
    channel.exec_command("scp -t /SW1.cfg")
    assert channel.recv(1) == b"\0"
    channel.sendall(f"C0644 {len(IMAGE)} SW1.cfg\n".encode())
    assert channel.recv(1) == b"\0"
    channel.sendall(IMAGE[:50_000])
    _wait_for(lambda: "SW1.cfg.part" in _names(shared))
    channel.close()
    _wait_for(lambda: "[SCP 업로드 중단]" in server.log.texts())
    device.close()
    assert (shared / "SW1.cfg").read_bytes() == OLD
    assert (shared / "SW1.cfg.part").read_bytes() == IMAGE[:50_000]

    (local / "SW1.cfg").write_bytes(IMAGE)
    client = ScpClientService(build_app_paths(tmp_path / "app"), LOGGER)
    answer = client.upload_files("127.0.0.1", port, "admin", "test-only", [str(local / "SW1.cfg")], "SW1.cfg")
    assert answer.payload["results"][0].status == "완료"
    assert (shared / "SW1.cfg").read_bytes() == IMAGE
    assert "[SCP 업로드 완료]" in server.log.texts()


def test_scp_download_that_is_stopped_keeps_the_old_file(scp_port, folders, tmp_path) -> None:  # noqa: F811
    shared, local = folders
    port, _server = scp_port
    (shared / "image.bin").write_bytes(IMAGE)
    (local / "image.bin").write_bytes(OLD)
    stop = threading.Event()
    client = ScpClientService(build_app_paths(tmp_path / "app"), LOGGER)

    class StopsAtOnce(Recorder):
        def emit(self, event: dict) -> None:
            super().emit(event)
            if event["kind"] == "transfer":
                stop.set()

    answer = client.download_files(
        "127.0.0.1", port, "admin", "test-only", ["/image.bin"], str(local),
        progress_callback=StopsAtOnce(), cancel_event=stop,
    )
    assert answer.payload["results"][0].status == "중지"
    assert _names(local) == ["image.bin"]
    assert (local / "image.bin").read_bytes() == OLD


def test_tftp_server_keeps_the_old_backup_when_a_device_breaks_off(tmp_path, folders) -> None:  # noqa: F811
    shared = folders[0]
    (shared / "SW1.cfg").write_bytes(OLD)
    port = _free_port(socket.SOCK_DGRAM)
    service = TftpService(build_app_paths(tmp_path / "app"), LOGGER)
    server = ServerThread(
        lambda **options: service.run_temporary_server("127.0.0.1", port, str(shared), False, **options),
        "[TFTP 서버 시작]",
    )
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as device:
            device.settimeout(5)
            device.sendto(b"\0\2SW1.cfg\0octet\0", ("127.0.0.1", port))
            _answer, session = device.recvfrom(600)
            device.sendto(b"\0\3\0\1" + b"x" * 512, session)
            assert device.recvfrom(600)[0] == b"\0\4\0\1"
            # ... and the device is gone.
            _wait_for(lambda: "[TFTP 업로드 중단]" in server.log.texts(), 15)
        assert (shared / "SW1.cfg").read_bytes() == OLD
        assert (shared / "SW1.cfg.part").read_bytes() == b"x" * 512
        assert server.error is None
    finally:
        server.stop()
