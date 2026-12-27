from __future__ import annotations

import ftplib
import hashlib
import logging
import posixpath
import socket
import stat as stat_module
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    import paramiko
except ImportError:  # pragma: no cover - optional dependency guard
    paramiko = None  # type: ignore[assignment]

from app.models.ftp_models import FtpRemoteEntry, FtpTransferResult
from app.models.result_models import OperationResult
from app.utils.file_utils import AppPaths, execution_environment_label, is_packaged_runtime
from app.utils.transfer_helpers import (
    IncomingFile, LocalFileError, ProgressLimiter, send_small_packets_at_once,
)
from app.utils.validators import (
    default_ftp_port,
    normalize_remote_path,
    parse_positive_int,
    validate_ftp_host,
    validate_ftp_protocol,
    validate_ftp_username,
    validate_remote_name,
)


class TransferCancelled(RuntimeError):
    pass


class ConnectionLost(RuntimeError):
    """The server does not answer any more, and its session is gone."""


@dataclass(slots=True)
class _FtpClientSession:
    protocol: str
    client: Any
    transport: Any = None
    current_path: str = "/"
    timeout_seconds: int = 15
    lock: threading.RLock = field(default_factory=threading.RLock)


class FtpClientService:
    _CHUNK_SIZE = 64 * 1024
    # SFTP asks for each piece of a file on its own. Waiting for every answer
    # before the next question is slow unless the server is next door, so this
    # many questions are under way at once, as in OpenSSH.
    _SFTP_PIECE_SIZE = 32 * 1024
    _SFTP_PIECES_AT_ONCE = 64

    def __init__(self, paths: AppPaths, logger: logging.Logger) -> None:
        self.paths = paths
        self.logger = logger
        self._sessions: dict[str, _FtpClientSession] = {}
        self._session_guard = threading.RLock()

    def runtime_support_status(self, protocol: str) -> OperationResult:
        normalized_protocol = validate_ftp_protocol(protocol)
        environment = execution_environment_label()
        dependency_name = "paramiko" if normalized_protocol == "sftp" and paramiko is None else ""

        if dependency_name:
            return OperationResult(
                False,
                (
                    f"{environment}: {normalized_protocol.upper()} 클라이언트를 사용하려면 requirements.txt 설치가 필요합니다."
                    if not is_packaged_runtime()
                    else f"{environment}: {normalized_protocol.upper()} 클라이언트 구성요소가 누락되었거나 손상되었을 수 있습니다."
                ),
                details=self._dependency_resolution_message(
                    feature_name=f"{normalized_protocol.upper()} 클라이언트",
                    dependency_name=dependency_name,
                ),
            )

        return OperationResult(
            True,
            f"{environment}: {normalized_protocol.upper()} 클라이언트 사용 준비가 완료되었습니다.",
            details="필수 런타임 의존성이 확인되었습니다.",
        )

    def connect(
        self,
        protocol: str,
        host: str,
        port: int | str | None,
        username: str,
        password: str,
        passive_mode: bool = True,
        timeout_seconds: int | str = 15,
        remote_path: str = "/",
        progress_callback=None,
    ) -> OperationResult:
        normalized_protocol = validate_ftp_protocol(protocol)
        validated_host = validate_ftp_host(host)
        validated_username = validate_ftp_username(username, normalized_protocol)
        validated_port = self._resolve_port(normalized_protocol, port, server_mode=False)
        validated_timeout = parse_positive_int(timeout_seconds, "FTP 타임아웃", minimum=1, maximum=300)
        target_path = normalize_remote_path(remote_path)

        if normalized_protocol == "ftp":
            client = ftplib.FTP(timeout=validated_timeout)
            client.connect(validated_host, validated_port, timeout=validated_timeout)
            client.login(validated_username, password)
            client.set_pasv(passive_mode)
            cwd, entries = self._ftp_list_directory(client, target_path)
            session = _FtpClientSession(protocol="ftp", client=client)
            fingerprint = ""
        elif normalized_protocol == "ftps":
            client = ftplib.FTP_TLS(timeout=validated_timeout)
            client.connect(validated_host, validated_port, timeout=validated_timeout)
            client.login(validated_username, password)
            client.prot_p()
            client.set_pasv(passive_mode)
            cwd, entries = self._ftp_list_directory(client, target_path)
            session = _FtpClientSession(protocol="ftps", client=client)
            fingerprint = ""
        else:
            self._ensure_paramiko_support()
            # Transport((host, port)) connects without a limit of its own: a wrong
            # address would wait as long as Windows does, whatever the field says.
            where = f"{validated_host}:{validated_port}"
            started = time.monotonic()
            try:
                link = socket.create_connection((validated_host, validated_port), timeout=validated_timeout)
            except socket.gaierror as exc:
                raise RuntimeError(f"'{validated_host}' 주소를 찾을 수 없습니다. 호스트 이름이나 IP를 확인하세요.") from exc
            except ConnectionRefusedError as exc:
                raise RuntimeError(f"{where}에서 연결을 거부했습니다. 장비의 SSH 포트가 맞는지, SSH가 켜져 있는지 확인하세요.") from exc
            except TimeoutError as exc:
                # Windows may give up before the field's time, so say how long it was.
                raise RuntimeError(
                    f"{where}에서 {time.monotonic() - started:.0f}초 동안 응답이 없습니다. "
                    "주소와 포트, 중간 방화벽을 확인하세요. 장비가 느리면 연결 옵션의 타임아웃을 늘리세요."
                ) from exc
            except OSError as exc:
                raise RuntimeError(f"{where}에 연결하지 못했습니다. 주소와 네트워크 연결을 확인하세요: {exc}") from exc
            transport = paramiko.Transport(link)
            send_small_packets_at_once(transport.sock)
            transport.banner_timeout = validated_timeout
            transport.connect(username=validated_username, password=password)
            try:
                client = paramiko.SFTPClient.from_transport(transport)
            except paramiko.SSHException as exc:
                transport.close()
                raise RuntimeError(
                    "로그인은 됐지만 장비가 SFTP를 열어 주지 않았습니다. SFTP를 지원하지 않는 장비일 수 있습니다. "
                    "전송 방식을 SCP로 바꿔 받아 보세요. SCP는 명령줄 scp -O와 같은 방식이라 SFTP가 없어도 됩니다."
                ) from exc
            # Without a limit a pulled cable leaves a transfer waiting for good.
            client.get_channel().settimeout(validated_timeout)
            cwd, entries = self._sftp_list_directory(client, target_path)
            session = _FtpClientSession(protocol="sftp", client=client, transport=transport)
            fingerprint = self._fingerprint_host_key(transport)
        session.current_path = cwd
        session.timeout_seconds = validated_timeout

        session_id = uuid.uuid4().hex
        with self._session_guard:
            self._sessions[session_id] = session

        self.logger.info(
            "FTP client connected: %s://%s:%s as %s",
            normalized_protocol,
            validated_host,
            validated_port,
            validated_username,
        )
        self._emit_log(
            progress_callback,
            f"[연결] {normalized_protocol.upper()} {validated_host}:{validated_port} / 사용자 {validated_username}",
        )
        message = f"{normalized_protocol.upper()} 연결을 완료했습니다."
        if normalized_protocol == "sftp" and fingerprint:
            message += f" 서버 키 지문 {fingerprint}"
        return OperationResult(
            True,
            message,
            payload={
                "session_id": session_id,
                "cwd": cwd,
                "entries": entries,
                "protocol": normalized_protocol,
                "host_key_fingerprint": fingerprint,
            },
        )

    def disconnect(self, session_id: str) -> OperationResult:
        session = self._pop_session(session_id)
        with session.lock:
            self._close_session(session)
        self.logger.info("FTP client disconnected: %s", session_id)
        return OperationResult(True, "FTP 연결을 종료했습니다.")

    def list_directory(
        self,
        session_id: str,
        remote_path: str = "",
        progress_callback=None,
    ) -> OperationResult:
        with self._use(session_id) as session:
            requested = normalize_remote_path(remote_path or session.current_path)
            if session.protocol in {"ftp", "ftps"}:
                cwd, entries = self._ftp_list_directory(session.client, requested)
            else:
                cwd, entries = self._sftp_list_directory(session.client, requested)
            session.current_path = cwd
        self._emit_log(progress_callback, f"[목록] {cwd} / {len(entries)}개")
        return OperationResult(
            True,
            f"{cwd} 목록을 불러왔습니다.",
            payload={"cwd": cwd, "entries": entries},
        )

    def upload_files(
        self,
        session_id: str,
        local_paths: list[str],
        remote_dir: str,
        progress_callback=None,
        cancel_event=None,
    ) -> OperationResult:
        source_paths = [Path(path) for path in local_paths if str(path).strip()]
        if not source_paths:
            raise ValueError("업로드할 파일을 선택해 주세요.")

        results: list[FtpTransferResult] = []
        with self._use(session_id) as session:
            target_dir = normalize_remote_path(remote_dir or session.current_path)
            for local_path in source_paths:
                if cancel_event and cancel_event.is_set():
                    break
                if not local_path.exists() or not local_path.is_file():
                    raise ValueError(f"업로드 대상 파일이 없습니다: {local_path}")
                result = FtpTransferResult(
                    action="업로드",
                    source_path=str(local_path),
                    target_path=self._join_remote(target_dir, local_path.name),
                    size_bytes=local_path.stat().st_size,
                    status="진행 중",
                )
                results.append(result)
                send = self._sftp_upload if session.protocol == "sftp" else self._ftp_upload
                with self._recorded(session, result, progress_callback, cancel_event) as moved:
                    send(session, local_path, result.target_path, moved)
            session.current_path = target_dir

        return self._transfer_summary("업로드", results, cancel_event)

    def download_files(
        self,
        session_id: str,
        entries: list[FtpRemoteEntry],
        local_dir: str,
        progress_callback=None,
        cancel_event=None,
    ) -> OperationResult:
        local_root = Path(local_dir).expanduser()
        local_root.mkdir(parents=True, exist_ok=True)
        if not entries:
            raise ValueError("다운로드할 항목을 선택해 주세요.")

        results: list[FtpTransferResult] = []
        with self._use(session_id) as session:
            for entry in entries:
                if cancel_event and cancel_event.is_set():
                    break
                if entry.is_dir:
                    raise ValueError("v1에서는 폴더 다운로드를 지원하지 않습니다.")
                local_path = local_root / entry.name
                result = FtpTransferResult(
                    action="다운로드",
                    source_path=entry.remote_path,
                    target_path=str(local_path),
                    size_bytes=entry.size_bytes,
                    status="진행 중",
                )
                results.append(result)
                receive = self._sftp_download if session.protocol == "sftp" else self._ftp_download
                with self._recorded(session, result, progress_callback, cancel_event) as moved:
                    receive(session, entry, local_path, moved)

        return self._transfer_summary("다운로드", results, cancel_event)

    @staticmethod
    def _transfer_summary(action: str, results: list[FtpTransferResult], cancel_event) -> OperationResult:
        completed = sum(1 for item in results if item.status == "완료")
        message = f"{completed}개 파일 {action}를 마쳤습니다."
        if cancel_event is not None and cancel_event.is_set():
            message = f"{action}를 중지했습니다. 끝난 파일은 {completed}개입니다."
        return OperationResult(True, message, payload=results)

    def make_directory(
        self,
        session_id: str,
        current_dir: str,
        folder_name: str,
        progress_callback=None,
    ) -> OperationResult:
        validated_name = validate_remote_name(folder_name, "원격 폴더 이름")
        with self._use(session_id) as session:
            remote_path = self._join_remote(current_dir or session.current_path, validated_name)
            if session.protocol in {"ftp", "ftps"}:
                session.client.mkd(remote_path)
            else:
                session.client.mkdir(remote_path)
        self._emit_log(progress_callback, f"[폴더 생성] {remote_path}")
        return OperationResult(True, f"{validated_name} 폴더를 만들었습니다.", payload={"remote_path": remote_path})

    def rename_path(
        self,
        session_id: str,
        source_path: str,
        new_name: str,
        progress_callback=None,
    ) -> OperationResult:
        source = normalize_remote_path(source_path)
        target_name = validate_remote_name(new_name, "새 이름")
        target_path = self._join_remote(posixpath.dirname(source) or "/", target_name)
        with self._use(session_id) as session:
            session.client.rename(source, target_path)
        self._emit_log(progress_callback, f"[이름 변경] {source} -> {target_path}")
        return OperationResult(True, "이름을 변경했습니다.", payload={"remote_path": target_path})

    def delete_entries(
        self,
        session_id: str,
        entries: list[FtpRemoteEntry],
        progress_callback=None,
    ) -> OperationResult:
        if not entries:
            raise ValueError("삭제할 항목을 선택해 주세요.")

        with self._use(session_id) as session:
            for entry in entries:
                if entry.is_dir:
                    if session.protocol in {"ftp", "ftps"}:
                        session.client.rmd(entry.remote_path)
                    else:
                        session.client.rmdir(entry.remote_path)
                else:
                    if session.protocol in {"ftp", "ftps"}:
                        session.client.delete(entry.remote_path)
                    else:
                        session.client.remove(entry.remote_path)
                self._emit_log(progress_callback, f"[삭제] {entry.remote_path}")
        return OperationResult(True, f"{len(entries)}개 항목을 삭제했습니다.")

    def _resolve_port(self, protocol: str, raw_port: int | str | None, server_mode: bool) -> int:
        if raw_port in (None, ""):
            return default_ftp_port(protocol, server_mode=server_mode)
        return parse_positive_int(raw_port, "포트", minimum=1, maximum=65535)

    def is_connected(self, session_id: str) -> bool:
        with self._session_guard:
            return session_id in self._sessions

    @contextmanager
    def _use(self, session_id: str) -> Iterator[_FtpClientSession]:
        """Work with a session alone. One whose connection broke is given up."""
        session = self._get_session(session_id)
        with session.lock:
            try:
                yield session
            except ValueError:
                raise
            except Exception as exc:
                message = self._failure_text(session, exc)
                if not self._connection_is_lost(session, exc):
                    raise RuntimeError(message) from exc
                self._give_up(session)
                self.logger.warning("FTP client connection lost: %s", exc or exc.__class__.__name__)
                raise ConnectionLost(message) from exc

    @contextmanager
    def _recorded(self, session: _FtpClientSession, result: FtpTransferResult, progress_callback, cancel_event):
        """Follow one transfer and bring its row to an end: done, stopped or failed.

        Hands out a function to call with the size of each block that was moved.
        """
        action = result.action
        self._emit_log(progress_callback, f"[{action} 시작] {result.source_path} -> {result.target_path}")
        started = time.perf_counter()
        report = ProgressLimiter()

        def is_stopped() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        def moved(size: int) -> None:
            if is_stopped():
                raise TransferCancelled()
            result.transferred_bytes += size
            result.duration_seconds = time.perf_counter() - started
            if report.due():
                self._emit_transfer(progress_callback, result)

        try:
            yield moved
            result.status = "완료"
            self._emit_log(progress_callback, f"[{action} 완료] {result.target_path} ({result.transferred_bytes:,} bytes)")
        except Exception as exc:
            stopped = is_stopped()
            result.status = "중지" if stopped else "오류"
            result.error = "사용자가 전송을 중지했습니다." if stopped else self._failure_text(session, exc)
            self._emit_log(progress_callback, f"[{action} {'중지' if stopped else '실패'}] {result.source_path}: {result.error}")
            if not isinstance(exc, TransferCancelled):
                raise
        finally:
            result.duration_seconds = time.perf_counter() - started
            self._emit_transfer(progress_callback, result)

    @staticmethod
    def _connection_is_lost(session: _FtpClientSession, exc: Exception) -> bool:
        if isinstance(exc, (TransferCancelled, LocalFileError)):
            return False
        if isinstance(exc, (EOFError, TimeoutError, ConnectionError)):
            return True
        if session.protocol == "sftp":
            # What the server refuses is reported as an OSError as well.
            return isinstance(exc, paramiko.SSHException) or not session.transport.is_active()
        # After a reply that does not fit, questions and answers are out of step.
        out_of_step = isinstance(exc, (ftplib.error_reply, ftplib.error_proto))
        return isinstance(exc, OSError) or out_of_step or str(exc).startswith("421")

    def _failure_text(self, session: _FtpClientSession, exc: Exception) -> str:
        """Say what went wrong and what to do about it."""
        if self._connection_is_lost(session, exc):
            if isinstance(exc, TimeoutError):
                other_mode = "" if session.protocol == "sftp" else " 그래도 안 되면 패시브 모드를 바꿔 보세요."
                return (
                    f"서버가 {session.timeout_seconds}초 동안 응답하지 않아 연결을 끊었습니다. "
                    f"네트워크와 방화벽을 확인하고 다시 연결하세요. 장비가 느리면 타임아웃(초)을 늘리세요.{other_mode}"
                )
            return "서버와 연결이 끊겼습니다. 네트워크를 확인하고 다시 연결하세요."
        if isinstance(exc, FileNotFoundError):
            return "서버에 그 파일이나 폴더가 없습니다. 목록을 새로 고친 뒤 다시 시도하세요."
        if isinstance(exc, PermissionError):
            return "서버가 이 계정에 권한을 주지 않았습니다. 다른 폴더를 쓰거나 계정 권한을 확인하세요."
        if isinstance(exc, (ftplib.Error, OSError)) and not isinstance(exc, LocalFileError):
            return f"서버가 거부했습니다. 이름과 계정 권한을 확인하세요. (서버 응답: {exc})"
        return str(exc) or exc.__class__.__name__

    def _get_session(self, session_id: str) -> _FtpClientSession:
        with self._session_guard:
            session = self._sessions.get(session_id)
        if session is None:
            raise ValueError("유효한 FTP 세션이 없습니다. 다시 연결해 주세요.")
        return session

    def _pop_session(self, session_id: str) -> _FtpClientSession:
        with self._session_guard:
            session = self._sessions.pop(session_id, None)
        if session is None:
            raise ValueError("유효한 FTP 세션이 없습니다.")
        return session

    def _give_up(self, session: _FtpClientSession) -> None:
        """Forget a broken connection, without a goodbye that nobody would answer."""
        with self._session_guard:
            for session_id in [key for key, value in self._sessions.items() if value is session]:
                del self._sessions[session_id]
        with suppress(Exception):
            (session.transport or session.client).close()

    def _close_session(self, session: _FtpClientSession) -> None:
        if session.protocol == "sftp":
            try:
                session.client.close()
            finally:
                if session.transport is not None:
                    session.transport.close()
            return
        try:
            session.client.quit()
        except Exception:
            try:
                session.client.close()
            except Exception:
                pass

    def _ftp_list_directory(self, client: ftplib.FTP, remote_path: str) -> tuple[str, list[FtpRemoteEntry]]:
        client.cwd(remote_path)
        cwd = normalize_remote_path(client.pwd())
        entries: list[FtpRemoteEntry] = []
        try:
            for name, facts in client.mlsd():
                if name in {".", ".."}:
                    continue
                entry_type = "dir" if str(facts.get("type", "")).lower() == "dir" else "file"
                size = int(facts.get("size", 0) or 0)
                modified = self._format_mlsx_timestamp(str(facts.get("modify", "") or ""))
                permissions = str(facts.get("perm", "") or "")
                entries.append(
                    FtpRemoteEntry(
                        name=name,
                        entry_type=entry_type,
                        size_bytes=size,
                        modified_at=modified,
                        permissions=permissions,
                        remote_path=self._join_remote(cwd, name),
                    )
                )
        except Exception:
            lines: list[str] = []
            client.retrlines("LIST", lines.append)
            entries = self._parse_ftp_list_lines(lines, cwd)
        return cwd, sorted(entries, key=lambda item: (item.entry_type != "dir", item.name.lower()))

    def _sftp_list_directory(
        self,
        client: paramiko.SFTPClient,
        remote_path: str,
    ) -> tuple[str, list[FtpRemoteEntry]]:
        cwd = normalize_remote_path(client.normalize(remote_path))
        entries: list[FtpRemoteEntry] = []
        for attr in client.listdir_attr(cwd):
            if attr.filename in {".", ".."}:
                continue
            permissions = stat_module.filemode(attr.st_mode)
            entry_type = "dir" if stat_module.S_ISDIR(attr.st_mode) else "file"
            modified = datetime.fromtimestamp(attr.st_mtime).strftime("%Y-%m-%d %H:%M:%S") if attr.st_mtime else ""
            entries.append(
                FtpRemoteEntry(
                    name=attr.filename,
                    entry_type=entry_type,
                    size_bytes=int(attr.st_size or 0),
                    modified_at=modified,
                    permissions=permissions,
                    remote_path=self._join_remote(cwd, attr.filename),
                )
            )
        return cwd, sorted(entries, key=lambda item: (item.entry_type != "dir", item.name.lower()))

    def _ftp_upload(self, session: _FtpClientSession, local_path: Path, remote_path: str, moved) -> None:
        client = session.client
        with self._open_to_send(local_path) as handle:
            try:
                client.storbinary(
                    f"STOR {remote_path}", handle, blocksize=self._CHUNK_SIZE, callback=lambda block: moved(len(block))
                )
            except TransferCancelled:
                if self._read_late_reply(session):
                    with suppress(ftplib.Error):  # what has arrived there is not the whole file
                        client.delete(remote_path)
                raise

    def _ftp_download(self, session: _FtpClientSession, entry: FtpRemoteEntry, local_path: Path, moved) -> None:
        with IncomingFile(local_path) as target:

            def store(block: bytes) -> None:
                target.write(block)
                moved(len(block))

            try:
                session.client.retrbinary(f"RETR {entry.remote_path}", store, blocksize=self._CHUNK_SIZE)
            except (TransferCancelled, LocalFileError):
                self._read_late_reply(session)
                raise

    def _read_late_reply(self, session: _FtpClientSession) -> bool:
        """Read what the server says about a transfer that this side broke off.

        The data connection is closed by now, and the server answers that the
        transfer was aborted. If that is left unread, every later command gets
        the answer to the one before it. Without an answer the connection is
        given up, but the user who stopped the transfer does not wait long.
        """
        client = session.client
        try:
            client.sock.settimeout(min(session.timeout_seconds, 5))
            with suppress(ftplib.Error):
                client.voidresp()
            client.sock.settimeout(session.timeout_seconds)
        except (OSError, EOFError):
            self._give_up(session)
            return False
        return True

    def _sftp_upload(self, session: _FtpClientSession, local_path: Path, remote_path: str, moved) -> None:
        with self._open_to_send(local_path) as source, self._remote_file(session, remote_path, "wb") as target:
            target.set_pipelined(True)  # errors are raised by a later write or by closing
            try:
                while chunk := source.read(self._CHUNK_SIZE):
                    target.write(chunk)
                    moved(len(chunk))
            except TransferCancelled:
                target.close()
                with suppress(OSError):  # what has arrived there is not the whole file
                    session.client.remove(remote_path)
                raise

    def _sftp_download(self, session: _FtpClientSession, entry: FtpRemoteEntry, local_path: Path, moved) -> None:
        with self._remote_file(session, entry.remote_path, "rb") as source, IncomingFile(local_path) as target:
            for chunk in self._sftp_blocks(source, entry.size_bytes):
                target.write(chunk)
                moved(len(chunk))

    @contextmanager
    def _remote_file(self, session: _FtpClientSession, remote_path: str, mode: str):
        with session.client.open(remote_path, mode) as remote:
            try:
                yield remote
            except (EOFError, TimeoutError, paramiko.SSHException):
                # Closing the file would wait for an answer once more.
                self._give_up(session)
                raise

    @staticmethod
    def _open_to_send(local_path: Path):
        try:
            return local_path.open("rb")
        except OSError as exc:
            raise LocalFileError.from_error("읽지", local_path, exc) from exc

    def _sftp_blocks(self, source, listed_size: int) -> Iterator[bytes]:
        """The content of a remote file, asking for many pieces at once."""
        try:
            size = int(source.stat().st_size or 0)
        except OSError:  # not every server tells the size of an open file
            size = listed_size
        position = 0
        while position < size:
            end = min(size, position + self._SFTP_PIECE_SIZE * self._SFTP_PIECES_AT_ONCE)
            pieces = [
                (start, min(self._SFTP_PIECE_SIZE, end - start))
                for start in range(position, end, self._SFTP_PIECE_SIZE)
            ]
            if not self._ask_for_pieces(source, pieces):
                break
            for _start, length in pieces:
                yield source.read(length)
            position = end
            if source._prefetch_data:
                # This server answers with less than it is asked for, so pieces
                # asked for ahead do not join up. Go on with one at a time.
                break
        while chunk := source.read(self._CHUNK_SIZE):
            yield chunk

    @staticmethod
    def _ask_for_pieces(source, pieces: list[tuple[int, int]]) -> bool:
        """Send all requests before reading an answer.

        SFTPFile.readv() asks from a second thread. If the first answer is back
        before the second question, it takes the file for complete and stops
        reading ahead, which happens on a fast network.
        """
        if not hasattr(source, "_prefetch_thread") or not hasattr(source, "_prefetch_data"):
            return False
        source._prefetching = True
        source._prefetch_done = False
        source._prefetch_thread(pieces, None)
        return True

    def _emit_transfer(self, progress_callback, result: FtpTransferResult) -> None:
        if progress_callback is not None:
            progress_callback.emit({"kind": "transfer", "result": result})

    def _emit_log(self, progress_callback, message: str) -> None:
        if progress_callback is not None:
            progress_callback.emit({"kind": "log", "message": message})

    def _join_remote(self, current_dir: str, name: str) -> str:
        base = normalize_remote_path(current_dir)
        joined = posixpath.join(base.rstrip("/") or "/", name)
        return normalize_remote_path(joined)

    def _format_mlsx_timestamp(self, value: str) -> str:
        if not value:
            return ""
        try:
            return datetime.strptime(value[:14], "%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return value

    def _fingerprint_host_key(self, transport: paramiko.Transport) -> str:
        key = transport.get_remote_server_key()
        if key is None:
            return ""
        digest = hashlib.sha256(key.asbytes()).hexdigest().upper()
        return "SHA256:" + digest

    def _ensure_paramiko_support(self) -> None:
        if paramiko is None:
            raise RuntimeError("SFTP 기능을 사용하려면 paramiko 설치가 필요합니다.")

    def _parse_ftp_list_lines(self, lines: list[str], cwd: str) -> list[FtpRemoteEntry]:
        return self.__parse_ftp_list_lines_impl(lines, cwd)

    def _ensure_paramiko_support(self) -> None:
        if paramiko is None:
            support = self.runtime_support_status("sftp")
            raise RuntimeError("\n\n".join(part for part in (support.message, support.details) if part))

    def _dependency_resolution_message(self, feature_name: str, dependency_name: str) -> str:
        if is_packaged_runtime():
            return (
                f"{feature_name} 배포 구성요소({dependency_name})를 불러오지 못했습니다.\n"
                "설치본이 손상되었거나 배포에 누락이 있을 수 있습니다.\n"
                "프로그램을 다시 설치하거나 최신 설치본으로 업데이트해 주세요."
            )
        return (
            f"{feature_name} 개발 의존성({dependency_name})이 현재 환경에 없습니다.\n"
            "프로젝트 루트에서 `pip install -r requirements.txt`를 실행한 뒤 다시 시도해 주세요."
        )

    def __parse_ftp_list_lines_impl(self, lines: list[str], cwd: str) -> list[FtpRemoteEntry]:
        entries: list[FtpRemoteEntry] = []
        for line in lines:
            parsed = self._parse_ftp_list_line(line, cwd)
            if parsed is not None:
                entries.append(parsed)
        return entries

    def _parse_ftp_list_line(self, line: str, cwd: str) -> FtpRemoteEntry | None:
        text = line.strip()
        if not text:
            return None
        unix_parts = text.split(maxsplit=8)
        if len(unix_parts) >= 9 and unix_parts[0][0] in {"d", "-", "l"}:
            permissions = unix_parts[0]
            entry_type = "dir" if permissions.startswith("d") else "file"
            try:
                size = int(unix_parts[4])
            except ValueError:
                size = 0
            modified = " ".join(unix_parts[5:8])
            name = unix_parts[8]
            return FtpRemoteEntry(
                name=name,
                entry_type=entry_type,
                size_bytes=size,
                modified_at=modified,
                permissions=permissions,
                remote_path=self._join_remote(cwd, name),
            )
        if len(text) > 17 and text[2] == "-" and text[5] == "-":
            parts = text.split(maxsplit=3)
            if len(parts) == 4:
                date_text, time_text, marker, name = parts
                entry_type = "dir" if marker.upper() == "<DIR>" else "file"
                try:
                    size = 0 if entry_type == "dir" else int(marker.replace(",", ""))
                except ValueError:
                    size = 0
                return FtpRemoteEntry(
                    name=name,
                    entry_type=entry_type,
                    size_bytes=size,
                    modified_at=f"{date_text} {time_text}",
                    permissions="",
                    remote_path=self._join_remote(cwd, name),
                )
        return None
