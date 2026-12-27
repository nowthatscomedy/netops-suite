"""Real transfers on this PC with the program's own servers."""

from __future__ import annotations

import logging
import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from app.models.ftp_models import FtpRemoteEntry
from app.services import tftp_service as tftp_module
from app.services.ftp_client_service import FtpClientService
from app.services.ftp_server_service import FtpServerService
from app.services.tftp_service import TftpService
from app.utils.file_utils import build_app_paths
from app.utils.transfer_helpers import ProgressLimiter

LOGGER = logging.getLogger("file-transfer-test")


class Recorder:
    """Keeps what a service reports; stands in for the signal of a worker."""

    def __init__(self) -> None:
        self.events: list[dict] = []

    def emit(self, event: dict) -> None:
        # The services change one result object as they go on.
        self.events.append({**event, "status": getattr(event.get("result"), "status", None)})

    def transfers(self) -> list[dict]:
        return [event for event in self.events if event["kind"] == "transfer"]

    def texts(self) -> str:
        return "\n".join(event["message"] for event in self.events if "message" in event)


def _free_port(kind: socket.SocketKind) -> int:
    with socket.socket(socket.AF_INET, kind) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for(condition: Callable[[], bool], seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


class ServerThread:
    def __init__(self, run: Callable[..., object], started_text: str) -> None:
        self.log = Recorder()
        self.stop_event = threading.Event()
        self.error: BaseException | None = None

        def target() -> None:
            try:
                run(cancel_event=self.stop_event, progress_callback=self.log)
            except BaseException as exc:  # noqa: BLE001 - handed to the test
                self.error = exc

        self.thread = threading.Thread(target=target, daemon=True)
        self.thread.start()
        _wait_for(lambda: started_text in self.log.texts() or self.error is not None)

    def stop(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=10)


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    shared, local = tmp_path / "shared", tmp_path / "local"
    shared.mkdir()
    local.mkdir()
    return shared, local


# ------------------------------------------------------------------ TFTP


@pytest.fixture
def tftp(tmp_path: Path, folders) -> Iterator[Callable[..., tuple[TftpService, int, ServerThread]]]:
    servers: list[ServerThread] = []
    service = TftpService(build_app_paths(tmp_path / "app"), LOGGER)

    def start(*, read_only: bool = False) -> tuple[TftpService, int, ServerThread]:
        port = _free_port(socket.SOCK_DGRAM)
        server = ServerThread(
            lambda **options: service.run_temporary_server(
                "127.0.0.1", port, str(folders[0]), read_only, **options
            ),
            "[TFTP 서버 시작]",
        )
        servers.append(server)
        return service, port, server

    yield start
    for server in servers:
        server.stop()


def test_the_installed_tftp_library_is_usable() -> None:
    # The library never offered TftpPacketDAT by the name that was imported
    # here, so TFTP was reported as missing in every release up to 1.7.2.
    assert tftp_module.TftpClient is not None
    assert tftp_module.TftpServer is not None


def test_tftp_carries_whole_files_both_ways(tftp, folders) -> None:
    shared, local = folders
    service, port, server = tftp()
    image = bytes(range(256)) * 300  # an exact number of blocks
    config = "hostname SW-1\n장비 설명\n".encode()
    (shared / "image.bin").write_bytes(image)
    (local / "sw1.cfg").write_bytes(config)

    down = service.download_file("127.0.0.1", port, "image.bin", str(local), progress_callback=Recorder())
    up = service.upload_file("127.0.0.1", port, str(local / "sw1.cfg"), "backup/sw1.cfg")

    assert (local / "image.bin").read_bytes() == image
    assert not (local / "image.bin.part").exists()
    assert (down.payload[0].status, down.payload[0].size_bytes) == ("완료", len(image))
    assert up.payload[0].status == "완료"
    received = shared / "backup" / "sw1.cfg"
    _wait_for(received.exists)  # the name appears once the file is complete
    assert received.read_bytes() == config
    # A few lines for each transfer, not two for each block of 512 bytes.
    _wait_for(lambda: server.log.texts().count("[TFTP 세션 종료]") == 2)
    log = server.log.texts()
    assert "[TFTP 보내기]" in log and "[TFTP 업로드 수신]" in log and "[TFTP 업로드 완료]" in log
    assert len(server.log.events) < 12


def test_a_received_file_makes_no_log_line_for_each_block(tftp, folders) -> None:
    _shared, local = folders
    service, port, _server = tftp()
    (local / "image.bin").write_bytes(bytes(512 * 200))
    lines: list[str] = []
    counter = logging.Handler()
    counter.emit = lambda record: lines.append(record.getMessage())
    library = tftp_module.TftpStates.log.logger
    library.addHandler(counter)
    try:
        up = service.upload_file("127.0.0.1", port, str(local / "image.bin"), "image.bin")
    finally:
        library.removeHandler(counter)

    assert up.payload[0].status == "완료"
    assert 0 < len(lines) < 30, lines[:5]


def test_tftp_server_refuses_uploads_when_read_only_and_keeps_running(tftp, folders) -> None:
    shared, local = folders
    service, port, server = tftp(read_only=True)
    (shared / "a.cfg").write_text("ok", encoding="utf-8")
    (local / "b.cfg").write_text("new", encoding="utf-8")
    report = Recorder()

    with pytest.raises(RuntimeError, match="읽기 전용"):
        service.upload_file("127.0.0.1", port, str(local / "b.cfg"), "b.cfg", progress_callback=report)

    assert report.transfers()[-1]["status"] == "오류"
    assert not (shared / "b.cfg").exists()
    assert "[TFTP 거부]" in server.log.texts()
    service.download_file("127.0.0.1", port, "a.cfg", str(local))
    assert (local / "a.cfg").read_text(encoding="utf-8") == "ok"
    assert server.error is None


def test_failed_tftp_download_says_why_and_keeps_the_old_file(tftp, folders) -> None:
    _shared, local = folders
    service, port, _server = tftp()
    (local / "none.cfg").write_text("the copy from yesterday", encoding="utf-8")
    report = Recorder()

    with pytest.raises(RuntimeError, match="'none.cfg' 파일이 없습니다"):
        service.download_file("127.0.0.1", port, "none.cfg", str(local), progress_callback=report)
    with pytest.raises(RuntimeError, match="응답이 없습니다"):
        service.download_file(
            "127.0.0.1", _free_port(socket.SOCK_DGRAM), "none.cfg", str(local), timeout_seconds=1, retries=1
        )

    assert report.transfers()[-1]["status"] == "오류"
    assert [path.name for path in local.iterdir()] == ["none.cfg"]
    assert (local / "none.cfg").read_text(encoding="utf-8") == "the copy from yesterday"


def test_unknown_tftp_host_is_named(tmp_path, folders, monkeypatch) -> None:
    def unknown(*_args):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(socket, "gethostbyname", unknown)
    service = TftpService(build_app_paths(tmp_path / "app"), LOGGER)
    with pytest.raises(RuntimeError, match="'sw1.example' 주소를 찾을 수 없습니다"):
        service.download_file("sw1.example", 69, "a.cfg", str(folders[1]))


def test_tftp_server_goes_on_after_a_device_breaks_off(tftp, folders, monkeypatch) -> None:
    listen = tftp_module.TftpServer.listen
    broken = []

    def breaks_off_once(self, *args, **kwargs):
        if not broken:
            broken.append(self)
            self.is_running.set()
            raise ConnectionResetError(10054, "forcibly closed by the remote host")
        return listen(self, *args, **kwargs)

    monkeypatch.setattr(tftp_module.TftpServer, "listen", breaks_off_once)
    shared, local = folders
    (shared / "a.cfg").write_text("ok", encoding="utf-8")
    service, port, server = tftp()

    service.download_file("127.0.0.1", port, "a.cfg", str(local))
    assert broken and server.error is None
    assert "서버는 계속 실행합니다" in server.log.texts()


def test_tftp_server_names_a_port_that_is_taken(tmp_path, folders) -> None:
    service = TftpService(build_app_paths(tmp_path / "app"), LOGGER)
    report = Recorder()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
        taken.bind(("127.0.0.1", 0))
        with pytest.raises(RuntimeError, match="다른 프로그램이 쓰고 있습니다"):
            service.run_temporary_server(
                "127.0.0.1",
                taken.getsockname()[1],
                str(folders[0]),
                True,
                cancel_event=threading.Event(),
                progress_callback=report,
            )
    assert "서버 시작" not in report.texts()


def test_tftp_progress_goes_on_after_block_65535(tmp_path, monkeypatch) -> None:
    blocks = 65_535 + 1_000

    class LargeFile:
        def __init__(self, *_args, **_options) -> None:
            pass

        def download(self, _name, output, *, packethook, **_options) -> None:
            packet = tftp_module.TftpPacketDAT()
            packet.data = b"x" * 512
            for number in range(1, blocks + 1):
                packet.blocknumber = number % 65_536
                packethook(packet)
                if number % 1_000 == 0:
                    packethook(packet)  # sent again, not counted twice
            seen.append(result_of_transfer())
            output.write(b"done")

    seen: list[int] = []
    report = Recorder()

    def result_of_transfer() -> int:
        return report.transfers()[-1]["result"].transferred_bytes

    monkeypatch.setattr(tftp_module, "TftpClient", LargeFile)
    service = TftpService(build_app_paths(tmp_path / "app"), LOGGER)
    service.download_file("127.0.0.1", 69, "image.bin", str(tmp_path), progress_callback=report)

    assert seen == [blocks * 512]
    assert len(report.transfers()) < 200


# ------------------------------------------------------------------ SFTP


@pytest.fixture
def sftp(tmp_path: Path, folders) -> Iterator[tuple[FtpClientService, str]]:
    paths = build_app_paths(tmp_path / "app")
    port = _free_port(socket.SOCK_STREAM)
    server = ServerThread(
        lambda **options: FtpServerService(paths, LOGGER).run_temporary_server(
            "sftp", "127.0.0.1", port, str(folders[0]), "admin", "test-only", False, False, **options
        ),
        "[서버 시작]",
    )
    client = FtpClientService(paths, LOGGER)
    session = client.connect("sftp", "127.0.0.1", port, "admin", "test-only").payload["session_id"]
    yield client, session
    client.disconnect(session)
    server.stop()


def _remote(path: Path) -> FtpRemoteEntry:
    return FtpRemoteEntry(
        name=path.name, entry_type="file", size_bytes=path.stat().st_size, remote_path=f"/{path.name}"
    )


def test_sftp_carries_whole_files_with_few_progress_reports(sftp, folders) -> None:
    client, session = sftp
    shared, local = folders
    data = bytes(range(251)) * 25_000  # about 6 MB, not a multiple of any block size
    (shared / "image.bin").write_bytes(data)
    (shared / "empty.txt").write_bytes(b"")
    report = Recorder()

    client.download_files(
        session, [_remote(shared / "image.bin"), _remote(shared / "empty.txt")], str(local), progress_callback=report
    )
    assert (local / "image.bin").read_bytes() == data
    assert (local / "empty.txt").read_bytes() == b""
    assert len(report.transfers()) < 40  # it was one for each of the 96 blocks
    assert report.transfers()[-1]["status"] == "완료"

    client.upload_files(session, [str(local / "image.bin")], "/copy")
    assert (shared / "copy" / "image.bin").read_bytes() == data


def test_sftp_download_asks_for_many_pieces_before_waiting(sftp, folders, monkeypatch) -> None:
    client, session = sftp
    shared, local = folders
    (shared / "image.bin").write_bytes(b"x" * (FtpClientService._SFTP_PIECE_SIZE * 100))
    channel = client._sessions[session].client
    under_way: list[int] = []
    read_response = type(channel)._read_response

    def counting(self, waitfor=None):
        under_way.append(len(self._expecting))
        return read_response(self, waitfor)

    monkeypatch.setattr(type(channel), "_read_response", counting)
    client.download_files(session, [_remote(shared / "image.bin")], str(local))

    assert max(under_way) == FtpClientService._SFTP_PIECES_AT_ONCE
    assert (local / "image.bin").stat().st_size == (shared / "image.bin").stat().st_size


@pytest.mark.parametrize("told_size", [True, False], ids=["size known", "size unknown"])
def test_sftp_download_is_whole_when_the_server_sends_short_pieces(sftp, folders, monkeypatch, told_size) -> None:
    import app.services.ftp_server_service as server_module

    client, session = sftp
    shared, local = folders
    data = bytes(range(249)) * 12_000
    (shared / "image.bin").write_bytes(data)
    handle = server_module._RootedSFTPHandle
    read = handle.read
    monkeypatch.setattr(handle, "read", lambda self, offset, length: read(self, offset, min(length, 5_000)))
    if not told_size:
        monkeypatch.setattr(handle, "stat", lambda _self: server_module.paramiko.SFTP_OP_UNSUPPORTED)

    client.download_files(session, [_remote(shared / "image.bin")], str(local))
    assert (local / "image.bin").read_bytes() == data


def test_stopped_sftp_download_leaves_nothing_behind_and_the_connection_usable(sftp, folders) -> None:
    client, session = sftp
    shared, local = folders
    (shared / "image.bin").write_bytes(b"x" * 8_000_000)
    stop = threading.Event()

    class StopsAtFirstReport(Recorder):
        def emit(self, event: dict) -> None:
            super().emit(event)
            if event["kind"] == "transfer":
                stop.set()

    result = client.download_files(
        session, [_remote(shared / "image.bin")], str(local), progress_callback=StopsAtFirstReport(), cancel_event=stop
    )
    assert result.payload[0].status == "중지"
    assert not (local / "image.bin").exists()

    client.download_files(session, [_remote(shared / "image.bin")], str(local))
    assert (local / "image.bin").stat().st_size == 8_000_000


def test_progress_limiter_lets_the_first_report_through_and_then_rests(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    report = ProgressLimiter(0.1)
    assert report.due()
    assert not report.due()
    now[0] += 0.05
    assert not report.due()
    now[0] += 0.06
    assert report.due()
