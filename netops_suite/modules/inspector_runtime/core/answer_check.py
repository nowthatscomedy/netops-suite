"""Decides whether what a device answered may be stored as a result.

A device that hangs up, falls silent or refuses a command still leaves some
text behind. Stored as it is, that text looks like a finished inspection or a
good backup, so everything the engine reads from a handler goes through here.
"""
from __future__ import annotations

import re

from core.jump_host import JumpedDeviceLostError
from core.netmiko_commands import HUNG_UP, StoppedByUser

# Commands after which the device is expected to close the session itself.
_CLOSING_RE = re.compile(
    r"(?i)\b(?:exit|quit|logout|logoff|bye|reload|reboot|restart|reset|shutdown|halt|poweroff|power-off)\b"
)
_REFUSED_RE = re.compile(
    r"(?i)^[%^*\s]*(?:error(?::| executing\b)|syntax error|invalid (?:input|command|entry)|unknown command|unrecognized command|"
    r"incomplete command|ambiguous command|command (?:not found|authorization failed|rejected)|"
    r"permission denied|access denied|authorization failed|not authori[sz]ed|bad passwords?\b)"
)
_PROMPT_LINE_RE = re.compile(r"[^\s#>$][^\r\n#>$]{0,79}[#>$]|[#>$]")
# A real configuration is longer than any refusal.
_REFUSAL_MAX_LINES = 6


class DeviceLostError(ConnectionError):
    """The device was gone before its answer was finished."""

    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        self.output = output


def connection_ended(error: Exception) -> bool:
    if isinstance(error, TimeoutError):
        return False  # silent, but perhaps only for this command
    return isinstance(error, (EOFError, ConnectionError, OSError))


def ask(handler, command: str, **options) -> str:
    """``handler.send_command`` that never returns a cut-off answer.

    Raises ``DeviceLostError`` when the device or the network closed the
    session, or when the device does not react to the command at all.
    """
    try:
        output = handler.send_command(command, **options)
    except (JumpedDeviceLostError, StoppedByUser):
        raise
    except Exception as exc:
        reason = _lost_reason(handler)
        if not reason and not connection_ended(exc):
            raise
        raise DeviceLostError(reason or HUNG_UP) from exc
    if getattr(handler, "interrupted", False) is not True:
        reason = _lost_reason(handler)
        if reason:
            raise DeviceLostError(reason, output if isinstance(output, str) else "")
    return output


def _lost_reason(handler) -> str:
    find = getattr(handler, "lost_reason", None)
    reason = find() if callable(find) else ""
    return reason if isinstance(reason, str) else ""


def closes_session(command: str) -> bool:
    """The user's command ends the session, such as ``exit`` or ``reload``."""
    return bool(_CLOSING_RE.search(command))


def backup_problem(command: str, output: str, handler=None) -> str:
    """Why this text is not a backup; empty when it may be saved."""
    if getattr(handler, "answer_unfinished", False) is True:
        return (
            "장비가 설정을 보내다가 멈춰 끝까지 받지 못했습니다. "
            "반쪽 설정은 저장하지 않았습니다. 장비 상태를 확인한 뒤 다시 백업하세요."
        )
    lines = [line.strip() for line in str(output or "").splitlines() if line.strip()]
    if lines and command.strip() and command.strip() in lines[0]:
        lines = lines[1:]
    if lines and _PROMPT_LINE_RE.fullmatch(lines[-1]):
        lines = lines[:-1]
    if not lines:
        return (
            f"백업 명령 '{command}'의 결과가 비어 있어 저장하지 않았습니다. "
            "세션 로그에서 장비가 무엇을 보냈는지 확인하세요."
        )
    if len(lines) <= _REFUSAL_MAX_LINES:
        refusal = next((line for line in lines if _REFUSED_RE.search(line)), "")
        if refusal:
            return (
                f"장비가 백업 명령 '{command}'을(를) 받아들이지 않아 저장하지 않았습니다: {refusal[:120]} "
                "계정 권한과 enable_password 칸을 확인하세요."
            )
    return ""


__all__ = ["DeviceLostError", "ask", "backup_problem", "closes_session", "connection_ended"]
