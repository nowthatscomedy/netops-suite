from __future__ import annotations

import errno
import itertools
import os
import shutil
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path


class ProgressLimiter:
    """Lets a progress report through ten times a second at most.

    A transfer moves thousands of blocks a second. Showing each of them kept
    the window so busy that the transfer itself became many times slower.
    Report the start and the end without asking.
    """

    def __init__(self, seconds: float = 0.1) -> None:
        self._seconds = seconds
        self._next = 0.0

    def due(self) -> bool:
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + self._seconds
        return True


def send_small_packets_at_once(connection: socket.socket) -> None:
    """Do not hold back a small packet until the one before it is confirmed.

    The other side confirms up to 0.2 seconds late. SSH ends every block of a
    file with a small packet, so an SFTP download waited that long per block.
    """
    with suppress(OSError):
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class LocalFileError(OSError):
    """A file on this PC could not be read or written; the connection is fine."""

    def __str__(self) -> str:
        return self.strerror or super().__str__()

    @classmethod
    def from_error(cls, action: str, path: Path, error: OSError) -> LocalFileError:
        if error.errno == errno.ENOSPC:
            reason = "저장 공간이 부족합니다."
        elif isinstance(error, PermissionError):
            reason = "권한이 없거나 다른 프로그램이 이 파일을 쓰고 있습니다."
        else:
            reason = error.strerror or str(error)
        return cls(error.errno, f"'{path}' 파일을 {action} 못했습니다. {reason}")


class IncomingFile:
    """A file being received, which gets its name only when it is complete.

    Until then it is called "<name>.part". So a file under its own name is
    always whole, and an older one stays until the new one has arrived.
    As a context manager it is dropped when the transfer fails.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            if path.exists():
                # Find out now that it cannot be replaced, not after the transfer.
                path.open("r+b").close()
            self.part_path, self.handle = self._create()
        except OSError as exc:
            raise LocalFileError.from_error("저장하지", path, exc) from exc

    def _create(self):
        """Never write over a file that is there: another transfer may own it."""
        for number in itertools.count(1):
            part_path = _part_name(self.path, number)
            try:
                return part_path, part_path.open("x+b")
            except FileExistsError:
                continue

    @property
    def closed(self) -> bool:
        return self.handle.closed

    def write(self, data: bytes) -> int:
        try:
            return self.handle.write(data)
        except OSError as exc:
            raise LocalFileError.from_error("저장하지", self.path, exc) from exc

    def complete(self) -> None:
        """Everything has arrived: the file gets its name."""
        try:
            self.handle.close()
        except OSError as exc:  # the last bytes did not fit
            self.discard()
            raise LocalFileError.from_error("저장하지", self.path, exc) from exc
        try:
            _put_in_place(self.part_path, self.path)
        except OSError as exc:
            raise LocalFileError(
                exc.errno,
                f"다 받았지만 다른 프로그램이 '{self.path.name}' 파일을 쓰고 있어 바꾸지 못했습니다. "
                f"받은 내용은 '{self.part_path.name}' 파일에 있습니다.",
            ) from exc

    def discard(self) -> None:
        """Remove what has arrived."""
        with suppress(OSError):
            self.handle.close()
        with suppress(OSError):
            self.part_path.unlink()

    def set_aside(self) -> Path | None:
        """Keep what has arrived as "<name>.part", in place of an earlier one."""
        with suppress(OSError):
            self.handle.close()
        with suppress(OSError):
            if self.part_path.stat().st_size == 0:
                self.part_path.unlink()
                return None
            part_path = _part_name(self.path)
            os.replace(self.part_path, part_path)
            self.part_path = part_path
        return self.part_path

    def __enter__(self) -> IncomingFile:
        return self

    def __exit__(self, error_type, *_details) -> None:
        if error_type is None:
            self.complete()
        else:
            self.discard()


class UploadedFile(IncomingFile):
    """A file that a device sends to one of the servers of this program.

    The libraries behind the servers only close a file, whether all of it is
    there or the device broke off. ``arrived`` tells at that moment which of
    the two it is, and ``report`` gets the line for the log.
    """

    def __init__(self, path: Path, arrived: Callable[[], bool], report: Callable[[str], None], label: str = "업로드") -> None:
        super().__init__(path)
        self.name = str(path)
        self.problem: LocalFileError | None = None
        self._arrived = arrived
        self._report = report
        self._label = label

    def __getattr__(self, name: str):
        # A library may also ask for the position or the number of the file.
        if name == "handle":
            raise AttributeError(name)
        return getattr(self.handle, name)

    def close(self) -> None:
        if self.closed:
            return
        if not self._arrived():
            kept = self.set_aside()
            where = f" 덜 받은 내용은 {kept.name} 파일에 있습니다." if kept else ""
            self._report(f"[{self._label} 중단] {self.path}: 다 받기 전에 끊겼습니다.{where}")
            return
        try:
            self.complete()
        except LocalFileError as exc:
            self.problem = exc
            self._report(f"[{self._label} 실패] {exc}")
        else:
            self._report(f"[{self._label} 완료] {self.path}")


def _part_name(path: Path, number: int = 1) -> Path:
    # Windows allows 255 characters in a name.
    return path.with_name(f"{path.name[:240]}{'' if number == 1 else f'.{number}'}.part")


def _put_in_place(part_path: Path, path: Path) -> None:
    for pause in (0.05, 0.1, 0.2, 0.4, 0.8):
        try:
            os.replace(part_path, path)
            return
        except PermissionError:
            # A virus scanner looks into a new file for a moment on Windows.
            time.sleep(pause)
    # A program that has the old file open may still let others write to it.
    shutil.copyfile(part_path, path)
    part_path.unlink()
