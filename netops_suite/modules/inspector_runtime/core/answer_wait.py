"""Ends a handler's fixed wait as soon as the device has finished answering.

The vendor handlers give everything they type a fixed time (0.5 to 10 seconds)
and then read what has arrived, although most devices answer within a fraction
of a second. ``AnswerWait.pause`` waits that same time, and ends early only
when the answer is certainly complete:

* the device was waiting for input when the line was typed, so nothing of an
  earlier answer can still be on its way;
* it echoed the typed line back;
* the cursor now stands behind the device's own prompt (or a password or
  ``--More--`` question);
* nothing more has arrived for a moment.

When one of these is missing, the full time is waited as it always was. The
other way round, a device that echoed the command but is still printing when
the time is up is waited for, so a long answer is not cut in the middle.
"""
from __future__ import annotations

import re
import time
from typing import Callable

POLL_SECONDS = 0.05
# Silence behind the prompt that ends a wait.
QUIET_SECONDS = 0.2
# ... behind a --More-- question. The device waits for a key there, and a key
# that is pressed a moment early only turns the page.
PAGE_QUIET_SECONDS = 0.05
# The first prompt is not known yet, so more silence has to confirm it.
LOGIN_QUIET_SECONDS = 0.5
# Silence after which a device that was typed to while it was still busy is
# taken to be waiting for input again.
RECOVERY_QUIET_SECONDS = 1.0
# How long a device that is certainly still busy may go on after the handler's
# fixed time: until it is silent this long, and never longer than the limit.
# A large switch needs half a minute for "Building configuration...".
UNFINISHED_SILENCE_SECONDS = 30.0
UNFINISHED_LIMIT_SECONDS = 300.0

# The echo is the first thing a device prints; do not search a whole config.
_ECHO_SEARCH_CHARS = 4096
_CONTROL_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]|\x1b[=>78cM]|[\x00\x07]")
_LINE_BREAK_RE = re.compile(r"[\r\n]")
_BLANK_RE = re.compile(r"[\s\x08]+")
_PROMPT_RE = re.compile(r"[^#>$]{0,80}[#>$]")
_SECRET_RE = re.compile(r"(?:password|passphrase)[^:]{0,40}:$", re.IGNORECASE)
_MORE_RE = re.compile(r"-{2,}\s*\(?\s*more\b.{0,60}$", re.IGNORECASE)
# A page question inside a finished text, with what the device wiped it with
# (spaces between returns, backspaces or cursor codes). Only the question goes:
# indentation and words such as "uplink - more ports" stay.
_MORE_LEFTOVER_RE = re.compile(
    r"(?:\x1b\[[0-9;?]*[A-Za-z])*"
    r"<?-{2,} *\(?more\)? *-{2,}>?"
    r"(?: *\([^()\r\n]{0,30}\)|, next page:[^\r\n\x08\x1b]{0,60})?"
    r"(?: *(?=[\r\x08\x1b]))?"
    r"(?:\x1b\[[0-9;?]*[A-Za-z](?: +(?=\x1b))?|\x08+(?: +(?=\x08))?|\r *\r(?!\n))*",
    re.IGNORECASE,
)


def without_paging(text: str) -> str:
    """Remove ``--More--`` questions, so the pages read as one text."""
    return _MORE_LEFTOVER_RE.sub("", text) if "more" in text.lower() else text


def _rub_out(line: str) -> str:
    """Apply the backspaces a device uses to wipe its ``--More--``."""
    if "\b" not in line:
        return line
    shown: list[str] = []
    for char in line:
        if char != "\b":
            shown.append(char)
        elif shown:
            shown.pop()
    return "".join(shown)


class AnswerWait:
    """Follows one interactive session: what was typed and what came back."""

    def __init__(self, receive: Callable[[], str]) -> None:
        # Returns what has arrived since the last call, without waiting.
        self._receive = receive
        self._unread: list[str] = []
        self._text = ""  # the answer to the last typed line, as far as needed
        self._echo: str | None = None  # None: nothing to echo (login, password)
        self._echo_seen = False
        self._ready = False  # the device waits for input
        self._certain = False  # ... and did when the last line was typed
        self._base: str | None = None  # its prompt without the last character
        self._last_data = time.monotonic()
        self._error: Exception | None = None
        self._patience = UNFINISHED_SILENCE_SECONDS
        self._gave_up = False
        self._asked = False  # something was typed whose answer is expected
        # Set by the engine: whether the user stopped the run.
        self.cancelled: Callable[[], bool] = lambda: False
        self.interrupted = False  # a wait ended for that reason

    @property
    def at_more(self) -> bool:
        """The device shows ``--More--`` and waits for a key."""
        return self._ready and self._waits_for() == "more"

    @property
    def complete(self) -> bool:
        """The last answer ended at a prompt or a question."""
        return self._ready

    @property
    def base(self) -> str | None:
        """The device's prompt without its last character, once it is known."""
        return self._base

    @property
    def nothing_came(self) -> bool:
        """Not even the echo of what was typed last has arrived."""
        return self._asked and not self._ready and not self._text

    @property
    def gave_up(self) -> bool:
        """The device fell silent in the middle of its last answer."""
        return self._gave_up and not self._ready

    @property
    def broken(self) -> bool:
        """Reading from the device failed: the session is over."""
        return self._error is not None

    # -- what the handler does ---------------------------------------------
    def sent(self, line: str, *, secret: bool = False) -> None:
        """Note a line that is being typed; its answer starts here."""
        self._certain = self._ready
        self._ready = False
        self._text = ""
        self._echo = None if secret else _BLANK_RE.sub("", line)
        self._echo_seen = False
        self._gave_up = False
        self._asked = True

    def pause(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for the answer; True when it is complete."""
        started = time.monotonic()
        deadline = started + seconds
        self._last_data = started
        while True:
            took = self._take()
            now = time.monotonic()
            if self._error is not None:
                return False
            if self.cancelled():
                self.interrupted = True
                return False
            if not took and now - self._last_data >= self._silence() and self._finished():
                self._look()
                return True
            if now >= deadline and not self._worth_waiting(now, deadline):
                return False
            time.sleep(min(POLL_SECONDS, deadline - now) if now < deadline else POLL_SECONDS)

    def read(self, settle: float = 0.0, gap: float = 0.1) -> str:
        """What arrived since the last read.

        Waits ``settle`` seconds first and then until nothing arrives for
        ``gap`` seconds, unless the answer is already known to be complete.
        """
        if settle and not self._ready and not self.cancelled():
            time.sleep(settle)
        more = self._take() or bool(self._unread)
        while more and not self._ready:
            time.sleep(gap)
            more = self._take()
        self._look()
        if self._error is not None and not (self._unread and isinstance(self._error, EOFError)):
            error, self._error = self._error, None
            raise error
        return self.unread()

    def unread(self) -> str:
        """What was taken from the device but not read yet, without waiting."""
        text = "".join(self._unread)
        self._unread.clear()
        return text

    def note(self, text: str) -> None:
        """Tell it what a login step read directly from the device."""
        self._text = text
        self._echo = None
        self._asked = False
        self._certain = True
        self._look()

    # -- what the device does ----------------------------------------------
    def _take(self) -> bool:
        if self._error is not None:
            return False
        try:
            text = self._receive()
        except Exception as exc:
            # Raised by the read that follows, as before.
            self._error = exc
            return False
        if not text:
            return False
        self._unread.append(text)
        self._last_data = time.monotonic()
        self._text += text
        if len(self._text) > 4 * _ECHO_SEARCH_CHARS and self._echoed():
            self._text = self._text[-_ECHO_SEARCH_CHARS:]
        return True

    def _last_line(self) -> str:
        """The unfinished line the cursor stands on."""
        line = _LINE_BREAK_RE.split(self._text[-_ECHO_SEARCH_CHARS:])[-1]
        return _rub_out(_CONTROL_RE.sub("", line)).strip()

    def _echoed(self) -> bool:
        if self._echo is None or self._echo_seen:
            return True
        head = self._text[:_ECHO_SEARCH_CHARS]
        end = max(head.rfind("\n"), head.rfind("\r"))
        if end >= 0:
            printed = _BLANK_RE.sub("", _CONTROL_RE.sub("", head[: end + 1]))
            self._echo_seen = self._echo in printed
        return self._echo_seen

    def _waits_for(self) -> str:
        line = self._last_line()
        if not line:
            return ""
        if _SECRET_RE.search(line):
            return "secret"
        if _MORE_RE.search(line):
            return "more"
        if not _PROMPT_RE.fullmatch(line):
            return ""
        if self._base and not line.startswith(self._base) and " " in line[:-1].strip():
            return ""  # a progress bar such as "Verifying image #"
        return "prompt"

    def _finished(self) -> bool:
        place = self._waits_for()
        if not place:
            return False
        if self._base is None:
            return True
        if not self._certain or not self._echoed():
            return False
        return place != "prompt" or self._last_line()[:-1].rstrip() == self._base

    def _silence(self) -> float:
        """How long nothing more may arrive before an answer is complete."""
        if self._base is None:
            return LOGIN_QUIET_SECONDS
        return PAGE_QUIET_SECONDS if self._waits_for() == "more" else QUIET_SECONDS

    def _worth_waiting(self, now: float, deadline: float) -> bool:
        """Past the fixed time: is the device certainly still answering?"""
        if now - deadline > UNFINISHED_LIMIT_SECONDS:
            return False
        if self._finished():
            return True  # only the silence behind the prompt is missing
        if self._base is None or not self._certain or not self._echoed() or self._waits_for():
            return False
        if now - max(self._last_data, deadline) > self._patience:
            # It asked something else than a prompt. Do not lose the time
            # again on its next commands.
            self._patience = 1.0
            self._gave_up = True
            return False
        return True

    def _look(self) -> None:
        """Work out from the last line whether the device waits for input."""
        if not self._text:
            return
        place = self._waits_for()
        ready = bool(place)
        if place == "prompt":
            if not self._echoed():
                ready = False
            elif self._echo is not None and not self._certain:
                ready = time.monotonic() - self._last_data >= RECOVERY_QUIET_SECONDS
            if ready:
                self._base = self._last_line()[:-1].rstrip()
        self._ready = ready


__all__ = ["AnswerWait", "without_paging"]
