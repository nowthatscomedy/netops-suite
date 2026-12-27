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
import time

logger = logging.getLogger(__name__)

# A large switch needs a while to put its whole configuration together.
BACKUP_READ_TIMEOUT = 120
# Silence behind a prompt that ends an answer: behind the prompt known so far,
# and behind another one (a command such as ``configure terminal`` changes it).
SAME_PROMPT_QUIET_SECONDS = 0.2
NEW_PROMPT_QUIET_SECONDS = 2.0
# A command the user typed may print for this many times its longest silence.
LONGEST_ANSWER = 20
HUNG_UP = "장비가 접속을 끊었습니다"

# Without spaces: "Verifying image #" is a progress bar, not a new prompt.
# Only behind "(config)" and the like, the name in front of it may have some.
_ANY_PROMPT_RE = re.compile(r"(?:^|[\r\n])(?:[^\s#>$]{1,80}|[^\r\n#>$]{1,80}\([\w./:-]+\))[#>$][ \t]*$")
_MODE_RE = re.compile(r"(?:\([^()\r\n]*\))?[#>$]$")


def hung_up(conn) -> bool:
    """The device or the network has closed a Netmiko connection."""
    channel = getattr(conn, "remote_conn", None)
    return True in (getattr(channel, name, False) for name in ("closed", "eof_received", "eof"))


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
        if not callable(read):
            return
        self._cancelled = cancelled

        # Netmiko waits for the end of an answer by reading again and again.
        # Failing that read ends the wait, and the close that follows, at once.
        def read_unless_stopped() -> str:
            if self._cut or (self._waiting and cancelled is not None and cancelled()):
                self._cut = True
                raise StoppedByUser("작업이 취소되었습니다.")
            data = read()
            if not data and self._waiting and hung_up(conn):
                raise ConnectionError(HUNG_UP)
            return data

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

    def type(self, command: str, read_timeout: float = 30, **options) -> str:
        """``run`` for a command of the user's own, which may change the prompt.

        ``run`` would wait for the prompt before ``configure terminal`` and
        fail, although the device has already carried the command out.
        """
        conn = self.conn
        if not all(callable(getattr(conn, name, None)) for name in ("read_channel", "write_channel")):
            return self.run(command, read_timeout=read_timeout, **options)
        prompt = self._learn_prompt()
        # The prompt in any mode, followed by something like a log message.
        prompt_line = re.compile(
            r"[\r\n]" + re.escape(_MODE_RE.sub("", prompt)) + r"(?:\([^()\r\n]*\))?[#>$]"
        )
        with self._answer():
            conn.clear_buffer()
            conn.write_channel(conn.normalize_cmd(command))
            output = ""
            started = last_data = time.monotonic()
            while True:
                data = conn.strip_ansi_escape_codes(conn.read_channel())
                now = time.monotonic()
                if data:
                    output += data
                    last_data = now
                    continue
                quiet = now - last_data
                line = re.split(r"[\r\n]", output)[-1].strip()
                if prompt and line == prompt and quiet >= SAME_PROMPT_QUIET_SECONDS:
                    break
                if quiet >= NEW_PROMPT_QUIET_SECONDS:
                    if _ANY_PROMPT_RE.search(output):
                        self._prompt = line
                        break
                    if prompt and prompt_line.search(output):
                        self._prompt = ""
                        break
                if quiet > read_timeout or now - started > read_timeout * LONGEST_ANSWER:
                    raise TimeoutError(
                        f"장비가 {int(quiet)}초 동안 명령이 끝났다는 표시를 하지 않았습니다. "
                        "확인을 묻거나 장비 이름을 바꾸는 명령인지 접속해서 확인하세요"
                    )
                time.sleep(0.05)
        output = conn.normalize_linefeeds(output)
        if options.get("strip_command", True):
            output = conn.strip_command(command, output)
        if options.get("strip_prompt", True):
            output = output.rpartition("\n")[0]
        return output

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


__all__ = ["BACKUP_READ_TIMEOUT", "PromptedCommands", "StoppedByUser", "hung_up"]
