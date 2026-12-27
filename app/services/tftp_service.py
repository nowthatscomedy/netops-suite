from __future__ import annotations

import errno
import logging
import re
import select
import socket
import threading
import time
from pathlib import Path, PurePosixPath

try:
    from tftpy import TftpClient, TftpServer, TftpStates
    from tftpy.TftpContexts import TftpContext
    from tftpy.TftpPacketTypes import TftpPacketDAT
    from tftpy.TftpShared import TftpException, TftpTimeout
except ImportError:  # pragma: no cover - optional dependency guard
    TftpClient = None  # type: ignore[assignment]
    TftpPacketDAT = object  # type: ignore[assignment]
    TftpServer = None  # type: ignore[assignment]
    TftpStates = None  # type: ignore[assignment]
    TftpContext = None  # type: ignore[assignment]
    TftpException = TftpTimeout = RuntimeError  # type: ignore[assignment,misc]

from app.models.result_models import OperationResult
from app.models.tftp_models import TftpServerRuntime, TftpTransferResult
from app.utils.file_utils import AppPaths, execution_environment_label, is_packaged_runtime
from app.utils.transfer_helpers import IncomingFile, LocalFileError, ProgressLimiter, UploadedFile
from app.utils.validators import (
    parse_positive_int,
    require_text,
    validate_existing_directory,
    validate_ftp_host,
    validate_optional_ipv4,
)


class TftpTransferCancelled(RuntimeError):
    pass


class _ServerLogHandler(logging.Handler):
    """Tells in plain words what the TFTP library writes down about a server.

    The library notes two lines for every 512 bytes, which would drown the log
    on the page, so only the start and the end of a transfer are passed on.
    """

    _TEXTS = (
        (re.compile(r"Opening file (.+) for reading"), "[TFTP 보내기] {0}"),
        (re.compile(r"Transferred (\d+)[\d.]* bytes in ([\d.]+) seconds"), "[TFTP 전송] {0}바이트, {1}초"),
        (re.compile(r"Session (.+) complete"), "[TFTP 세션 종료] {0}"),
        (re.compile(r"File not found: (.+)"), "[TFTP 오류] 요청한 파일이 없습니다: {0}"),
        (re.compile(r"requested file is not within the server root"), "[TFTP 거부] 공유 폴더 밖의 파일을 요청했습니다."),
    )

    def __init__(self, callback, port_opened) -> None:
        super().__init__(level=logging.INFO)
        self._callback = callback
        self._port_opened = port_opened

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("Starting receive loop"):
            self._port_opened()
            return
        for pattern, text in self._TEXTS:
            found = pattern.match(message)
            if found:
                self._callback(text.format(*found.groups()))
                return


class _NoLinePerBlock(logging.LoggerAdapter):
    """Drops the two lines the library writes for every block it receives.

    Nobody reads them, and making them took half the time of an upload.
    """

    def info(self, msg, *args, **kwargs) -> None:
        if not str(msg).startswith(("Handling DAT packet", "Sending ack to block")):
            self.logger.info(msg, *args, **kwargs)


if TftpStates is not None:
    TftpStates.log = _NoLinePerBlock(TftpStates.log, {})


def _cycle_that_hears_stop(cycle):
    """Wait for the next packet in short steps, so that Stop is heard meanwhile.

    The library waits the whole time limit in one call and looks at nothing else.
    """

    def waiting(context) -> None:
        cancel_event = getattr(context.packethook, "cancel_event", None)
        if cancel_event is not None:
            deadline = time.monotonic() + context.timeout
            while not select.select([context.sock], [], [], max(0.0, min(0.2, deadline - time.monotonic())))[0]:
                if cancel_event.is_set():
                    raise TftpTransferCancelled()
                if time.monotonic() >= deadline:
                    raise TftpTimeout("Timed-out waiting for traffic")
        cycle(context)

    return waiting


if TftpContext is not None:
    TftpContext.cycle = _cycle_that_hears_stop(TftpContext.cycle)


class TftpService:
    def __init__(self, paths: AppPaths, logger: logging.Logger) -> None:
        self.paths = paths
        self.logger = logger

    def runtime_support_status(self) -> OperationResult:
        environment = execution_environment_label()
        if TftpClient is None or TftpServer is None:
            return OperationResult(
                False,
                (
                    f"{environment}: TFTP 기능을 사용하려면 requirements.txt 설치가 필요합니다."
                    if not is_packaged_runtime()
                    else f"{environment}: TFTP 구성요소가 누락되었거나 손상되었을 수 있습니다."
                ),
                details=self._dependency_resolution_message("TFTP", "tftpy"),
            )
        return OperationResult(
            True,
            f"{environment}: TFTP 사용 준비가 완료되었습니다.",
            details="필수 런타임 의존성이 확인되었습니다.",
        )

    def download_file(
        self,
        host: str,
        port: int | str | None,
        remote_path: str,
        local_folder: str,
        timeout_seconds: int | str = 5,
        retries: int | str = 3,
        progress_callback=None,
        cancel_event=None,
    ) -> OperationResult:
        self._ensure_runtime_support()
        validated_host = validate_ftp_host(host)
        validated_port = parse_positive_int(port or 69, "TFTP 포트", minimum=1, maximum=65535)
        validated_timeout = parse_positive_int(timeout_seconds, "TFTP 타임아웃", minimum=1, maximum=120)
        validated_retries = parse_positive_int(retries, "재시도", minimum=0, maximum=20)
        normalized_remote = self._normalize_remote_path(remote_path)
        target_dir = Path(local_folder).expanduser()
        if not str(target_dir).strip():
            raise ValueError("로컬 폴더를 입력해 주세요.")
        target_dir.mkdir(parents=True, exist_ok=True)

        local_name = PurePosixPath(normalized_remote).name or "download.bin"
        local_path = target_dir / local_name
        result = TftpTransferResult(
            action="다운로드",
            source_path=normalized_remote,
            target_path=str(local_path),
            status="진행 중",
        )
        last_block: int | None = None
        transferred = 0
        started = time.perf_counter()
        report = ProgressLimiter()

        def packethook(packet) -> None:
            nonlocal transferred, last_block
            if cancel_event is not None and cancel_event.is_set():
                raise TftpTransferCancelled()
            block_number = getattr(packet, "blocknumber", None)
            data = getattr(packet, "data", b"")
            # A block sent again has the number of the one before. The numbers
            # start over after 65535, so they do not tell blocks apart for good.
            if isinstance(packet, TftpPacketDAT) and block_number != last_block:
                last_block = block_number
                transferred += len(data or b"")
                result.transferred_bytes = transferred
                result.duration_seconds = time.perf_counter() - started
                if report.due():
                    self._emit_transfer(progress_callback, result)

        self._emit_log(progress_callback, f"[TFTP 다운로드 시작] {validated_host}:{validated_port} / {normalized_remote}")
        client = TftpClient(validated_host, validated_port, flock=False)
        # The file is opened here because the library deletes one it opened
        # itself without closing it first, which fails on Windows.
        packethook.cancel_event = cancel_event
        try:
            with IncomingFile(local_path) as incoming:
                client.download(
                    normalized_remote,
                    incoming,
                    packethook=packethook,
                    timeout=validated_timeout,
                    retries=validated_retries,
                )
        except TftpTransferCancelled:
            result.status = "중지"
            result.error = "사용자 중지"
            result.duration_seconds = time.perf_counter() - started
            self._emit_transfer(progress_callback, result)
            return OperationResult(True, "TFTP 다운로드를 중지했습니다.", payload=[result])
        except (TftpException, OSError) as exc:
            raise self._failed_transfer(
                exc, result, started, progress_callback, validated_host, validated_port, normalized_remote
            ) from exc

        result.size_bytes = local_path.stat().st_size
        result.transferred_bytes = result.size_bytes
        result.duration_seconds = time.perf_counter() - started
        result.status = "완료"
        self._emit_transfer(progress_callback, result)
        self._emit_log(progress_callback, f"[TFTP 다운로드 완료] {local_path}")
        return OperationResult(True, "TFTP 다운로드를 마쳤습니다.", payload=[result])

    def upload_file(
        self,
        host: str,
        port: int | str | None,
        local_path: str,
        remote_path: str,
        timeout_seconds: int | str = 5,
        retries: int | str = 3,
        progress_callback=None,
        cancel_event=None,
    ) -> OperationResult:
        self._ensure_runtime_support()
        validated_host = validate_ftp_host(host)
        validated_port = parse_positive_int(port or 69, "TFTP 포트", minimum=1, maximum=65535)
        validated_timeout = parse_positive_int(timeout_seconds, "TFTP 타임아웃", minimum=1, maximum=120)
        validated_retries = parse_positive_int(retries, "재시도", minimum=0, maximum=20)
        source_path = Path(require_text(local_path, "업로드 파일")).expanduser()
        if not source_path.exists() or not source_path.is_file():
            raise ValueError(f"업로드 파일이 없습니다: {source_path}")
        normalized_remote = self._normalize_remote_path(remote_path or source_path.name)
        result = TftpTransferResult(
            action="업로드",
            source_path=str(source_path),
            target_path=normalized_remote,
            size_bytes=source_path.stat().st_size,
            status="진행 중",
        )
        last_block: int | None = None
        transferred = 0
        started = time.perf_counter()
        report = ProgressLimiter()

        def packethook(packet) -> None:
            nonlocal transferred, last_block
            if cancel_event is not None and cancel_event.is_set():
                raise TftpTransferCancelled()
            block_number = getattr(packet, "blocknumber", None)
            data = getattr(packet, "data", b"")
            # A block sent again has the number of the one before. The numbers
            # start over after 65535, so they do not tell blocks apart for good.
            if isinstance(packet, TftpPacketDAT) and block_number != last_block:
                last_block = block_number
                transferred += len(data or b"")
                result.transferred_bytes = transferred
                result.duration_seconds = time.perf_counter() - started
                if report.due():
                    self._emit_transfer(progress_callback, result)

        self._emit_log(progress_callback, f"[TFTP 업로드 시작] {source_path} -> {validated_host}:{validated_port}/{normalized_remote}")
        # Locking the file moves the reading position to its end on Windows, and
        # an empty file would be sent without any error.
        packethook.cancel_event = cancel_event
        client = TftpClient(validated_host, validated_port, flock=False)
        try:
            client.upload(
                normalized_remote,
                str(source_path),
                packethook=packethook,
                timeout=validated_timeout,
                retries=validated_retries,
            )
        except TftpTransferCancelled:
            result.status = "중지"
            result.error = "사용자 중지"
            result.duration_seconds = time.perf_counter() - started
            self._emit_transfer(progress_callback, result)
            return OperationResult(True, "TFTP 업로드를 중지했습니다.", payload=[result])
        except (TftpException, OSError) as exc:
            raise self._failed_transfer(
                exc, result, started, progress_callback, validated_host, validated_port, normalized_remote
            ) from exc

        result.transferred_bytes = result.size_bytes
        result.duration_seconds = time.perf_counter() - started
        result.status = "완료"
        self._emit_transfer(progress_callback, result)
        self._emit_log(progress_callback, f"[TFTP 업로드 완료] {normalized_remote}")
        return OperationResult(True, "TFTP 업로드를 마쳤습니다.", payload=[result])

    def _failed_transfer(
        self, exc: Exception, result: TftpTransferResult, started: float, progress_callback, host: str, port: int, remote_path: str
    ) -> RuntimeError:
        """Mark the row as failed and give back an error that says what to check."""
        code = re.search(r"errorcode = (\d+)", str(exc))
        reason = {
            "1": f"{host}에 '{remote_path}' 파일이 없습니다. 파일 이름과 대소문자를 확인하세요.",
            "2": f"{host}에서 이 파일을 허용하지 않습니다. 서버가 읽기 전용인지, 폴더에 쓰기 권한이 있는지 확인하세요.",
            "3": f"{host}의 저장 공간이 부족합니다.",
            "6": f"{host}에 같은 이름의 파일이 이미 있습니다. 다른 이름으로 보내거나 서버의 파일을 지우세요.",
        }.get(code.group(1) if code else "")
        if reason is None and "File not found" in str(exc):
            reason = f"{host}에 '{remote_path}' 파일이 없습니다. 파일 이름과 대소문자를 확인하세요."
        if reason is None and isinstance(exc, LocalFileError):
            reason = str(exc)
        if reason is None and isinstance(exc, socket.gaierror):
            reason = f"'{host}' 주소를 찾을 수 없습니다. 호스트 이름이나 IP를 확인하세요."
        if reason is None and isinstance(exc, (TftpTimeout, ConnectionError)):
            reason = (
                f"{host}:{port}에서 응답이 없습니다. TFTP 서버가 켜져 있는지, "
                "중간 방화벽과 양쪽 PC의 방화벽이 TFTP(UDP)를 막지 않는지 확인하세요."
            )
        if reason is None:
            reason = f"{host}:{port}와 전송 중 오류가 났습니다: {exc}"
        result.status = "오류"
        result.error = reason
        result.duration_seconds = time.perf_counter() - started
        self._emit_transfer(progress_callback, result)
        self._emit_log(progress_callback, f"[TFTP {result.action} 실패] {reason}")
        return RuntimeError(reason)

    def run_temporary_server(
        self,
        bind_host: str,
        port: int | str | None,
        root_folder: str,
        read_only: bool,
        cancel_event=None,
        progress_callback=None,
    ) -> OperationResult:
        self._ensure_runtime_support()
        actual_bind_host = validate_optional_ipv4(bind_host, "바인드 IP") or "0.0.0.0"
        validated_port = parse_positive_int(port or 69, "TFTP 서버 포트", minimum=1, maximum=65535)
        validated_root = validate_existing_directory(root_folder, "공유 루트 폴더")
        runtime = TftpServerRuntime(
            bind_host=self._display_host(actual_bind_host),
            port=validated_port,
            root_folder=validated_root,
            read_only=bool(read_only),
            session_count=0,
        )

        def new_server():
            return TftpServer(
                tftproot=validated_root,
                upload_open=self._build_upload_handler(validated_root, bool(read_only), progress_callback),
                flock=False,
            )

        server = new_server()
        server_logger = logging.getLogger("tftpy")
        started = threading.Event()

        def announce_start() -> None:
            if started.is_set():
                return
            started.set()
            self._emit_server_log(
                progress_callback,
                f"[TFTP 서버 시작] {runtime.bind_host}:{runtime.port} / 루트 {runtime.root_folder}",
            )
            self._emit_server_runtime(progress_callback, runtime)

        relay_handler = _ServerLogHandler(
            lambda message: self._emit_server_log(progress_callback, message), announce_start
        )
        previous_level = server_logger.level
        server_logger.addHandler(relay_handler)
        server_logger.setLevel(logging.INFO)

        stop_event = threading.Event()

        def monitor_stop() -> None:
            if cancel_event is None:
                return
            while not cancel_event.is_set():
                time.sleep(0.2)
            stop_event.set()
            try:
                server.stop(now=True)
            except Exception:
                pass

        monitor_thread = threading.Thread(target=monitor_stop, daemon=True)
        monitor_thread.start()
        failures = 0
        try:
            while not stop_event.is_set():
                listening_since = time.monotonic()
                try:
                    server.listen(listenip=actual_bind_host, listenport=validated_port, timeout=1, retries=3)
                    break
                except Exception as exc:
                    if stop_event.is_set():
                        break
                    if not server.is_running.is_set():
                        raise RuntimeError(self._friendly_bind_error(exc, validated_port)) from exc
                    # A device that breaks off in the middle ends the library's
                    # loop on Windows. Keep serving the others.
                    failures = failures + 1 if time.monotonic() - listening_since < 5 else 1
                    if failures > 5:
                        raise
                    self._emit_server_log(
                        progress_callback, f"[TFTP 오류] 상대 장비가 전송을 끊었습니다. 서버는 계속 실행합니다. ({exc})"
                    )
                    if server.sock is not None:
                        server.sock.close()
                    server = new_server()
        finally:
            stop_event.set()
            try:
                server.stop(now=True)
            except Exception:
                pass
            monitor_thread.join(timeout=1.0)
            server_logger.removeHandler(relay_handler)
            server_logger.setLevel(previous_level)
            if started.is_set():
                self._emit_server_log(progress_callback, "[TFTP 서버 중지] 임시 TFTP 서버를 종료했습니다.")

        return OperationResult(True, "TFTP 임시 서버를 중지했습니다.")

    def _build_upload_handler(self, root_folder: str, read_only: bool, progress_callback):
        root_path = Path(root_folder).resolve()

        def upload_open(path: str, context):
            # An exception here would end the whole server; None refuses the file.
            local_path = (root_path / path).resolve()  # path is already the full one
            if read_only:
                self._emit_server_log(progress_callback, f"[TFTP 거부] 읽기 전용 서버라 받지 않았습니다: {local_path.name}")
                return None
            if not local_path.is_relative_to(root_path):
                self._emit_server_log(progress_callback, "[TFTP 거부] 공유 폴더 밖에는 저장할 수 없습니다.")
                return None
            try:
                local_path.parent.mkdir(parents=True, exist_ok=True)
                target = UploadedFile(
                    local_path,
                    lambda: context.state is None,  # nothing left to wait for
                    lambda message: self._emit_server_log(progress_callback, message),
                    "TFTP 업로드",
                )
            except OSError as exc:
                self._emit_server_log(progress_callback, f"[TFTP 오류] {exc}")
                return None
            self._emit_server_log(progress_callback, f"[TFTP 업로드 수신] {local_path}")
            return target

        return upload_open

    @staticmethod
    def _friendly_bind_error(exc: Exception, port: int) -> str:
        number = getattr(exc, "errno", None)
        if number in {errno.EADDRINUSE, 10048}:
            return f"UDP 포트 {port}를 다른 프로그램이 쓰고 있습니다. 다른 TFTP 서버를 끄거나 포트를 바꾸세요."
        if number in {errno.EACCES, 10013}:
            return f"UDP 포트 {port}를 열 권한이 없습니다. 다른 포트를 쓰거나 관리자 권한으로 실행하세요."
        if number in {errno.EADDRNOTAVAIL, 10049}:
            return "바인드 IP가 이 PC의 주소가 아닙니다. 비워 두거나 이 PC의 IP를 입력하세요."
        return f"TFTP 서버를 시작하지 못했습니다: {exc}"

    def _normalize_remote_path(self, value: str) -> str:
        text = require_text(value, "원격 경로").replace("\\", "/").strip()
        normalized = str(PurePosixPath(text)).strip("/")
        if not normalized:
            raise ValueError("원격 경로를 입력해 주세요.")
        return normalized

    def _display_host(self, value: str) -> str:
        return "0.0.0.0" if value == "0.0.0.0" else value

    def _dependency_resolution_message(self, feature_name: str, dependency_name: str) -> str:
        if is_packaged_runtime():
            return (
                f"{feature_name} 구성요소가 설치본에 포함되지 않았을 수 있습니다.\n"
                "설치본을 다시 설치하거나 최신 버전을 내려받아 확인해 주세요."
            )
        return f"{feature_name} 기능을 사용하려면 `python -m pip install {dependency_name}` 또는 `pip install -r requirements.txt`를 실행해 주세요."

    def _ensure_runtime_support(self) -> None:
        if TftpClient is None or TftpServer is None:
            raise RuntimeError("TFTP 기능을 사용하려면 tftpy 설치가 필요합니다.")

    def _emit_log(self, progress_callback, message: str) -> None:
        self.logger.info(message)
        if progress_callback is not None:
            progress_callback.emit({"kind": "log", "message": message})

    def _emit_transfer(self, progress_callback, result: TftpTransferResult) -> None:
        if progress_callback is not None:
            progress_callback.emit({"kind": "transfer", "result": result})

    def _emit_server_log(self, progress_callback, message: str) -> None:
        self.logger.info(message)
        if progress_callback is not None:
            progress_callback.emit({"kind": "server_log", "message": message})

    def _emit_server_runtime(self, progress_callback, runtime: TftpServerRuntime) -> None:
        if progress_callback is not None:
            progress_callback.emit({"kind": "server_runtime", "runtime": runtime})
