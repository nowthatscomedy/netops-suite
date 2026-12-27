"""Show commands over Netmiko without the pauses it adds around each one.

Before every command Netmiko types an empty line and waits half a second to
learn the prompt, and ``send_command_timing`` always waits for two seconds of
silence. The prompt does not change between show commands, so it is learned
once per connection and every answer ends as soon as it comes back.
"""
from __future__ import annotations

from contextlib import contextmanager
import logging
import re

logger = logging.getLogger(__name__)

# A large switch needs a while to put its whole configuration together.
BACKUP_READ_TIMEOUT = 120


class StoppedByUser(Exception):
    """The run was stopped while a device was still answering."""


class PromptedCommands:
    """Runs commands on one Netmiko connection that has finished logging in.

    With ``cancelled``, stopping the run ends the wait for an unfinished answer
    at once, and nothing more is typed on that connection: a line break or
    ``exit`` could answer a question or a password prompt. Between commands the
    session is closed as usual.
    """

    def __init__(self, conn, cancelled=None) -> None:
        self.conn = conn
        self._prompt = ""
        self._cancelled = None
        self._waiting = False  # an answer is being read
        self._cut = False  # an answer was given up unfinished
        read = getattr(conn, "read_channel", None)
        write = getattr(conn, "write_channel", None)
        if cancelled is None or not callable(read):
            return
        self._cancelled = cancelled

        # Netmiko waits for the end of an answer by reading again and again.
        # Failing that read ends the wait, and the close that follows, at once.
        def read_unless_stopped() -> str:
            if self._cut or (self._waiting and cancelled()):
                self._cut = True
                raise StoppedByUser("작업이 취소되었습니다.")
            return read()

        def write_unless_cut(data: str) -> None:
            if not self._cut:
                write(data)

        conn.read_channel = read_unless_stopped
        if callable(write):
            conn.write_channel = write_unless_cut

    @contextmanager
    def _answer(self):
        """Type nothing once stopped; otherwise the answer may be cut short."""
        if self._cancelled is not None and self._cancelled():
            raise StoppedByUser("작업이 취소되었습니다.")
        before, self._waiting = self._waiting, True
        try:
            yield
        finally:
            self._waiting = before

    def _learn_prompt(self) -> str:
        if not self._prompt:
            find_prompt = getattr(self.conn, "find_prompt", None)
            try:
                with self._answer():
                    self._prompt = str(find_prompt()).strip() if callable(find_prompt) else ""
            except ValueError:
                self._prompt = ""  # Netmiko then falls back to the host name
        return self._prompt

    def run(self, command: str, read_timeout: float = 30, **options) -> str:
        """``send_command`` with the same end-of-answer check, asked once."""
        prompt = self._learn_prompt()
        if prompt:
            options.setdefault("expect_string", re.escape(prompt))
        try:
            with self._answer():
                return self.conn.send_command(command, read_timeout=read_timeout, **options)
        except Exception:
            # The command may have changed the prompt: learn it again.
            self._prompt = ""
            raise

    def apply(self, command: str) -> str:
        """Type a session setting such as ``terminal length 0``."""
        if self._learn_prompt():
            try:
                return self.run(command, read_timeout=5)
            except StoppedByUser:
                raise
            except Exception as exc:
                logger.debug("%s 응답에서 프롬프트를 찾지 못해 시간 기준으로 다시 실행: %s", command, exc)
        with self._answer():
            return self.conn.send_command_timing(command)


__all__ = ["BACKUP_READ_TIMEOUT", "PromptedCommands", "StoppedByUser"]
