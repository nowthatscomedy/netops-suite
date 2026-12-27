"""Inspect devices that can only be reached from a jump host's own CLI.

Some sites do not allow a direct SSH session from the operator PC (local
subnet or SSL VPN) to the switches. The operator first signs in to a
firewall or server, and from that CLI types ``ssh admin@10.0.0.5`` to reach
each device on its management network, inspects it, types ``exit`` and is
back at the firewall prompt for the next device.

This module does exactly that:

* ``JumpHostSession`` keeps one SSH shell open on the jump host. A run may
  open several of them for one jump host (``jump_sessions_per_host``); they
  share a ``JumpHostLogins`` so the jump host is signed in to once before
  the others open, and a refused sign-in stops all of them.
* ``JumpHostSession.open_hop`` types the jump host's ssh/telnet command for a
  device, answers the host key question and the login prompts, and stops at
  the device prompt.
* ``JumpedDeviceHandler`` runs the inspection commands on that nested
  session, and ``disconnect`` types the device's exit command until the jump
  host prompt comes back, so the next device can use the same jump host
  session.

Everything typed on the jump host for a device, and what came back, is
written to that device's own session log: there is no separate jump host
log, so parallel sessions never mix their output.

The program never guesses what to type: both commands come from the user,
per device in the inventory, or once for every device in the inspector
screen (that value fills the blank cells).

Inventory columns (a device without ``jump_host`` is connected directly as
before):

``jump_host``          IP of the firewall/server to sign in to first
``jump_port``          SSH port of the jump host (default: that row's port or 22)
``jump_username``      jump host account (default: the jump host's own row)
``jump_password``      jump host password (default: the jump host's own row)
``jump_enable_password``  answer when a preparation command such as
                       ``enable`` asks for a password (default: the jump
                       host's own ``enable_password``; without one, the
                       jump host password is used)
``jump_command``       required: what to type on the jump host to reach the
                       device, with ``{ip}``, ``{port}`` and ``{username}``
                       placeholders, e.g. ``ssh {username}@{ip}``. Several
                       commands are separated by ``;`` or a line break: the
                       ones before the last prepare the jump host (for
                       example ``enable`` or ``config global``), the last
                       one connects.
``jump_exit_command``  required: what to type to leave the device and get
                       back to the jump host, e.g. ``exit``. Several commands
                       are separated the same way. Typing stops at the jump
                       host's prompt: its first one, or the one the
                       preparation commands left it at. In the second case
                       the jump host stays prepared, and the next device with
                       the same preparation commands skips them.
"""
from __future__ import annotations

import codecs
import ipaddress
import logging
import math
import re
import string
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from core.ssh_compat import CompatibleSSHClient
from vendors.base import GenericParamikoHandler

logger = logging.getLogger(__name__)

JUMP_COLUMNS: tuple[str, ...] = (
    "jump_host",
    "jump_port",
    "jump_username",
    "jump_password",
    "jump_enable_password",
    "jump_command",
    "jump_exit_command",
)
# Typed by the user per device, or once in the inspector screen for all.
JUMP_COMMAND_COLUMNS: tuple[str, ...] = ("jump_command", "jump_exit_command")
# Filled in from the jump host's own inventory row; not typed by users.
_JUMP_INHERITED_COLUMNS = ("jump_legacy_ssh", "jump_ssh_host_key_sha256")
JUMP_SECRET_COLUMNS = frozenset({"jump_password", "jump_enable_password"})
JUMP_COMMAND_FIELDS = ("ip", "port", "username")

# Prompt of the jump host: firewalls and servers end it with one of these.
JUMP_PROMPT_PATTERN = r"[>#$%\]]\s*$"
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]")
_LINE_SPLIT_RE = re.compile(r"\r\n|\n|\r")
_HOST_KEY_RE = re.compile(
    r"(?i)(\(yes/no(/\[fingerprint\])?\)\??|continue connecting[^\n]*\?)\s*$"
)
_LOGIN_RE = re.compile(r"(?i)(user ?name|login(?: as)?)\s*:\s*$")
_PASSWORD_RE = re.compile(r"(?i)pass(word|code|phrase)[^\n:]*:\s*$")
_CONFIRM_RE = re.compile(r"(?i)(\[y/n\]|\(y/n\)|\[yes/no\]|\(yes/no\)|confirm)[^\n]*[:?]?\s*$")
_MORE_ARTIFACT_RE = re.compile(r"\s*-+\s*more\s*-+\s*", re.IGNORECASE)
_COMMAND_SPLIT_RE = re.compile(r"[;\r\n]+")
# A preparation command the jump host did not accept.
_STEP_ERROR_RE = re.compile(
    r"(?i)(unknown command|invalid (input|command)|unrecognized command|incomplete command|"
    r"ambiguous command|command not found|syntax error|command fail|permission denied|access denied|"
    r"bad secret|bad password|incorrect password|wrong password|authentication fail)"
)

# The jump host only types what a person would; these defaults fill in for
# vendors whose own handler would otherwise prepare the CLI. A profile's
# handler_overrides still wins over them.
_VENDOR_HOP_DEFAULTS: dict[str, dict[str, Any]] = {
    "juniper": {
        "disable_paging_command": "set cli screen-length 0",
        "skip_enable": True,
        "prompt_pattern": r"[>#%]\s*$",
    },
    "aruba": {"disable_paging_command": "no page"},
    "ruckus": {"disable_paging_command": "skip-page-display"},
    "alcatel-lucent": {"disable_paging_command": "", "skip_enable": True},
    "axgate": {"disable_paging_command": "", "skip_enable": True},
    "nexg": {"disable_paging_command": ""},
}

_SSH_COMMAND_RE = re.compile(r"(?i)(?<![\w-])ssh(?![\w-])")
_TELNET_COMMAND_RE = re.compile(r"(?i)(?<![\w-])telnet(?![\w-])")
# "root@10.0.0.5's password:", "Password for root@10.0.0.5:"
_ASKED_ACCOUNT_RE = re.compile(r"(?im)^\W*(?:password for )?([\w.\\-]+)@[^\s@']+?(?:'s password)?\s*:\s*$")
# What an ssh client prints when the login (not the connection) failed.
_LOGIN_REFUSED_RE = re.compile(
    r"(?i)(permission denied|access denied|authentication fail|login incorrect|too many authentication|"
    r"connection (to \S+ )?(closed|reset) by|connection reset|password .*(failed|incorrect))"
)
# The ssh client's own last line when a session ends.
_SESSION_CLOSED_RE = re.compile(
    r"(?i)^(shared )?connection (to \S+ )?(closed|reset)\b|^client_loop:|broken pipe$|^\S*timeout, server .* not responding"
)
_UNREACHABLE_RE = re.compile(r"(?i)(refused|timed? ?out|no route|unreachable|could not resolve)")
JUMP_COMMAND_EXAMPLE = "ssh {username}@{ip} -p {port}"


class JumpHostError(RuntimeError):
    """A failure on or through the jump host. The message is shown to users.

    ``retryable`` is False when trying again cannot help, such as a wrong
    password, so the device is not retried three times for nothing.
    """

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


class JumpedDeviceLostError(JumpHostError):
    """The device's session ended while its commands were still running.

    The shell is back on the jump host, so nothing more may be typed for this
    device: it would run on the jump host.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, retryable=False)


def cell_text(value: object) -> str:
    """Inventory cell as text: blank for NaN/None, ``22`` for ``22.0``."""
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        if value.is_integer():
            return str(int(value))
    text = str(value).strip()
    return "" if text.casefold() in {"nan", "nat", "none"} else text


def has_jump_host(device: dict[str, Any]) -> bool:
    return bool(cell_text(device.get("jump_host")))


@dataclass(frozen=True, slots=True)
class JumpHostSpec:
    host: str
    port: int = 22
    username: str = ""
    password: str = field(default="", repr=False)
    legacy_ssh: str = ""
    ssh_host_key_sha256: str = ""

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.host, self.port, self.username)

    @property
    def label(self) -> str:
        return self.host if self.port == 22 else f"{self.host}:{self.port}"

    def connect_device(self) -> dict[str, Any]:
        """Device dict for the SSH client that signs in to the jump host."""
        device: dict[str, Any] = {
            "ip": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "connection_type": "ssh",
            "vendor": "jump",
            "os": "host",
        }
        if self.legacy_ssh:
            device["legacy_ssh"] = self.legacy_ssh
        if self.ssh_host_key_sha256:
            device["ssh_host_key_sha256"] = self.ssh_host_key_sha256
        return device


def jump_spec_from_device(device: dict[str, Any]) -> JumpHostSpec | None:
    host = cell_text(device.get("jump_host"))
    if not host:
        return None
    port_text = cell_text(device.get("jump_port")) or "22"
    try:
        port = int(float(port_text))
    except ValueError:
        port = 22
    return JumpHostSpec(
        host=host,
        port=port,
        username=cell_text(device.get("jump_username")),
        password=cell_text(device.get("jump_password")),
        legacy_ssh=cell_text(device.get("jump_legacy_ssh")),
        ssh_host_key_sha256=cell_text(device.get("jump_ssh_host_key_sha256")),
    )


def split_jump_commands(text: str) -> list[str]:
    """Commands in a jump_command / jump_exit_command value, in order.

    They are separated by ``;`` or a line break (Alt+Enter in an Excel cell).
    """
    return [part.strip() for part in _COMMAND_SPLIT_RE.split(text or "") if part.strip()]


def _pattern_fields(pattern: str) -> list[str]:
    try:
        return [name for _text, name, _spec, _conv in string.Formatter().parse(pattern) if name is not None]
    except ValueError as exc:
        raise JumpHostError(
            f"jump_command 형식이 잘못되었습니다 ({pattern}): 중괄호 짝을 확인하세요.",
            retryable=False,
        ) from exc


def check_hop_command_pattern(pattern: str, ip: str = "") -> str:
    """Return a problem with a jump_command value, or ''.

    One of its commands must name the device: with ``{ip}``, or with the
    device's own address written out (a per-device cell may hold
    ``ssh admin@10.0.0.5``).
    """
    commands = split_jump_commands(pattern)
    if not commands:
        return ""
    for command in commands:
        try:
            unknown = [name for name in _pattern_fields(command) if name not in JUMP_COMMAND_FIELDS]
        except JumpHostError as exc:
            return str(exc)
        if unknown:
            return (
                f"jump_command에 쓸 수 없는 자리표시자가 있습니다: {{{unknown[0]}}}. "
                "{ip}, {port}, {username}만 쓸 수 있습니다."
            )
    if not any("{ip}" in command or (ip and ip in command) for command in commands):
        return "jump_command에 장비 주소를 넣으세요: {ip} 또는 그 장비의 IP."
    return ""


def check_hop_command_target(pattern: str, device: dict[str, Any]) -> str:
    """Return a mismatch between a jump_command and its device row, or ''.

    A command that leaves the port out goes to the client's default port, so
    a row with another port would never be reached. The account is not
    checked here: leaving it out is right on some jump hosts, so that is
    explained when the login fails (see ``_account_advice``).
    """
    commands = split_jump_commands(pattern)
    if not commands:
        return ""
    ip = cell_text(device.get("ip"))
    if not cell_text(device.get("username")) and any("{username}" in command for command in commands):
        return (
            f"경유 접속 명령에 {{username}}이 있는데 장비 {ip}의 계정이 비어 있습니다. "
            "장비 행의 username 칸이나 점검 화면의 '공통 계정'에 계정을 넣으세요."
        )
    command = commands[-1]
    if _SSH_COMMAND_RE.search(command):
        default = "22"
        allowed = {"22"}
    elif _TELNET_COMMAND_RE.search(command):
        default = "23"
        allowed = {"22", "23"}  # rows usually keep 22 when only the jump host uses telnet
    else:
        return ""
    port = cell_text(device.get("port"))
    if not port or port in allowed or "{port}" in command:
        return ""
    rest = command.replace(ip, " ") if ip else command
    if re.search(rf"(?<!\d){re.escape(port)}(?!\d)", rest):
        return ""
    return (
        f"장비 {ip}의 접속 포트는 {port}인데 경유 접속 명령 '{command}'에 포트가 없어 "
        f"{default}번 포트로 접속하게 됩니다. 명령에 {{port}}를 넣으세요 (예: {JUMP_COMMAND_EXAMPLE}). "
        f"실제로 {default}번으로 접속하는 장비면 장비 행의 port를 {default}로 고치세요."
    )


def _account_advice(device: dict[str, Any], buffer: str) -> str:
    """Why a login behind the jump host may have used another account, or ''.

    ``ssh {ip}`` without an account signs in as whoever is logged in on the
    jump host (``root`` after a privilege command).
    """
    username = cell_text(device.get("username"))
    commands = split_jump_commands(cell_text(device.get("jump_command")))
    if not commands or not _SSH_COMMAND_RE.search(commands[-1]):
        return ""
    command = commands[-1]
    if "{username}" in command or (
        username and re.search(rf"(?<![\w.-]){re.escape(username)}(?![\w.-])", command)
    ):
        return ""
    asked = _ASKED_ACCOUNT_RE.search(buffer)
    account = asked.group(1) if asked else ""
    if account and account == username:
        return ""
    if account:
        used = f"경유 접속 명령에 계정이 없어 '{account}' 계정으로 로그인을 시도했습니다"
    else:
        used = "경유 접속 명령에 계정이 없어 경유 장비에 로그인된 계정(예: root)으로 로그인을 시도했을 수 있습니다"
    row = f"장비 행의 계정({username})" if username else "장비 행에 username을 넣고 그 계정"
    return f"{used}. {row}으로 접속하려면 명령에 {{username}}을 넣으세요 (예: {JUMP_COMMAND_EXAMPLE})."


def render_hop_commands(pattern: str, device: dict[str, Any]) -> list[str]:
    """The commands to type on the jump host for ``device``; the last connects."""
    ip = cell_text(device.get("ip"))
    commands = split_jump_commands(pattern)
    if not commands:
        raise JumpHostError(
            f"경유 접속 명령이 비어 있습니다 (장비 {ip}). jump_command 칸이나 점검 화면의 "
            "'경유 접속 명령'을 입력하세요.",
            retryable=False,
        )
    problem = check_hop_command_pattern(pattern, ip)
    if problem:
        raise JumpHostError(problem, retryable=False)
    values = {
        "ip": ip,
        "port": cell_text(device.get("port")),
        "username": cell_text(device.get("username")),
    }
    return [command.format(**values) for command in commands]


def resolve_jump_columns(rows: list[dict[str, Any]]) -> list[str]:
    """Fill jump host account cells from the jump host's own row; list problems.

    ``rows`` are changed in place. A jump host may be a row of the same
    inventory (it is then inspected directly, before the devices behind it),
    or only named in ``jump_host`` with its account in the jump_* cells.
    """
    if not any(has_jump_host(row) for row in rows):
        return []
    by_ip = {cell_text(row.get("ip")): row for row in rows if cell_text(row.get("ip"))}
    problems: list[str] = []
    for row in rows:
        host = cell_text(row.get("jump_host"))
        if not host:
            continue
        ip = cell_text(row.get("ip"))
        try:
            ipaddress.ip_address(host)
        except ValueError:
            problems.append(f"jump_host가 IP 형식이 아닙니다: {host} (장비 {ip})")
            continue
        if host == ip:
            problems.append(f"jump_host에 장비 자기 자신의 IP를 넣었습니다: {ip}")
            continue
        jump_row = by_ip.get(host)
        if jump_row is not None:
            if has_jump_host(jump_row):
                problems.append(
                    f"경유 장비 {host}도 다른 장비를 경유하도록 되어 있습니다. "
                    f"경유는 한 단계만 지원합니다 (장비 {ip})."
                )
                continue
            if cell_text(jump_row.get("connection_type")).lower() not in ("", "ssh"):
                problems.append(
                    f"경유 장비 {host}는 SSH로 접속해야 합니다. 장비 목록의 connection_type을 ssh로 바꾸세요."
                )
                continue
            inherited = {
                "jump_port": cell_text(jump_row.get("port")),
                "jump_username": cell_text(jump_row.get("username")),
                "jump_password": cell_text(jump_row.get("password")),
                "jump_enable_password": cell_text(jump_row.get("enable_password")),
                "jump_legacy_ssh": cell_text(jump_row.get("legacy_ssh")),
                "jump_ssh_host_key_sha256": cell_text(jump_row.get("ssh_host_key_sha256")),
            }
            for column, value in inherited.items():
                if not cell_text(row.get(column)) and value:
                    row[column] = value
        port_text = cell_text(row.get("jump_port")) or "22"
        try:
            port = int(float(port_text))
        except ValueError:
            port = 0
        if not 1 <= port <= 65535:
            problems.append(f"jump_port는 1~65535 숫자입니다: {port_text} (장비 {ip})")
            continue
        row["jump_port"] = str(port)
        if not cell_text(row.get("jump_username")):
            problems.append(
                f"경유 장비 {host}의 계정을 찾을 수 없습니다 (장비 {ip}). "
                "jump_username·jump_password 칸이나 점검 화면의 '경유 설정 일괄 적용'에 경유 계정을 넣거나, "
                "경유 장비를 장비 목록에 한 행으로 넣으세요."
            )
            continue
        command = cell_text(row.get("jump_command"))
        if not split_jump_commands(command):
            problems.append(
                f"경유 장비 {host}에서 장비 {ip}로 들어갈 명령이 없습니다. "
                f"jump_command 칸이나 점검 화면의 '경유 접속 명령'을 입력하세요 (예: {JUMP_COMMAND_EXAMPLE})."
            )
            continue
        problem = check_hop_command_pattern(command, ip)
        if problem:
            problems.append(f"{problem} (장비 {ip})")
            continue
        problem = check_hop_command_target(command, row)
        if problem:
            problems.append(problem)
            continue
        if not split_jump_commands(cell_text(row.get("jump_exit_command"))):
            problems.append(
                f"장비 {ip}에서 경유 장비 {host}로 나올 명령이 없습니다. "
                "jump_exit_command 칸이나 점검 화면의 '경유 종료 명령'을 입력하세요 (예: exit)."
            )
            continue
        legacy = cell_text(row.get("legacy_ssh")).lower()
        if legacy in {"true", "1", "yes"}:
            problems.append(
                f"경유 접속 장비에는 legacy_ssh를 쓸 수 없습니다 (장비 {ip}). "
                "경유 장비에서 접속하므로 SSH 방식은 경유 장비가 정합니다."
            )
    return problems


def _tail(buffer: str) -> str:
    """The text after the last line break: a prompt waits there for input."""
    return _LINE_SPLIT_RE.split(buffer)[-1] if buffer else ""


def _clean(text: str) -> str:
    return _ANSI_RE.sub("", text).replace("\x08", "").replace("\x00", "")


class JumpHostLogins:
    """Sign-in state shared by every jump host session of one run.

    Until a jump host has accepted a sign-in once, its sessions sign in one
    at a time, so a wrong password is tried once and not once per session.
    A failure that would repeat for every device (wrong password, jump host
    unreachable after the retries) is kept here and stops the other
    sessions of that jump host before they try.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._first_login: dict[tuple[str, int, str], threading.Lock] = {}
        self._signed_in: set[tuple[str, int, str]] = set()
        self._failures: dict[tuple[str, int, str], str] = {}

    def failure(self, key: tuple[str, int, str]) -> str:
        with self._lock:
            return self._failures.get(key, "")

    def fail(self, key: tuple[str, int, str], message: str) -> None:
        with self._lock:
            self._failures.setdefault(key, message)

    def signed_in(self, key: tuple[str, int, str]) -> None:
        with self._lock:
            self._signed_in.add(key)

    @contextmanager
    def first_login(self, key: tuple[str, int, str]) -> Iterator[None]:
        """Hold the other sessions back until the jump host took a sign-in."""
        with self._lock:
            if key in self._signed_in:
                lock = None
            else:
                lock = self._first_login.setdefault(key, threading.Lock())
        if lock is None:
            yield
            return
        lock.acquire()
        try:
            with self._lock:
                already = key in self._signed_in
            if already:
                # Someone signed in while this session waited: no need to
                # keep the others waiting behind this one.
                lock.release()
                lock = None
            yield
        finally:
            if lock is not None:
                lock.release()


class JumpHostSession:
    """One SSH shell on the jump host, reused for the devices of one group.

    The session has no log file of its own: ``use_log`` points it at the
    session log of the device being worked on, so the jump host's side of
    each device ends up in that device's log.
    """

    def __init__(
        self,
        spec: JumpHostSpec,
        timeout: float = 10,
        session_log_file: str | None = None,
        *,
        client_factory: Callable[[dict[str, Any], str | None], Any] | None = None,
        status: Callable[[str], None] | None = None,
        max_connect_failures: int = 3,
        logins: JumpHostLogins | None = None,
    ) -> None:
        self.spec = spec
        self.timeout = float(timeout or 10)
        self.session_log_file = session_log_file
        self.logins = logins
        self._client_factory = client_factory or (
            lambda device, log_file: CompatibleSSHClient(device, log_file)
        )
        self._status = status
        self.client: Any = None
        self.channel: Any = None
        self.prompt = ""
        self.prompt_re = re.compile(JUMP_PROMPT_PATTERN)
        self.hop_prompt = ""
        # Jump host prompt just before the connect command; differs from
        # ``prompt`` when preparation commands changed the jump host's mode.
        self.hop_base_prompt = ""
        # Preparation commands of the current device, and the jump host state
        # a finished device left behind: (those commands, the prompt they
        # led to) while the shell still sits at that prompt.
        self._hop_steps: tuple[str, ...] = ()
        self._prepared: tuple[tuple[str, ...], str] | None = None
        self._fatal_error = ""
        self._connect_failures = 0
        self._max_connect_failures = max(1, int(max_connect_failures))
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        self.poll_interval = 0.1

    # -- plumbing ---------------------------------------------------------
    @property
    def fatal_error(self) -> str:
        """Why no device behind this jump host can be reached; "" if none."""
        if self._fatal_error:
            return self._fatal_error
        return self.logins.failure(self.spec.key) if self.logins is not None else ""

    @fatal_error.setter
    def fatal_error(self, message: str) -> None:
        self._fatal_error = message
        if message and self.logins is not None:
            self.logins.fail(self.spec.key, message)

    def use_log(self, session_log_file: str | None) -> None:
        """Write what happens on the jump host to this device's session log."""
        self.session_log_file = session_log_file

    def _log(self, title: str, text: str = "") -> None:
        if not self.session_log_file:
            return
        try:
            with open(self.session_log_file, "a", encoding="utf-8") as stream:
                stream.write(f"\n[경유 장비 {self.spec.label}] {title}\n")
                if text:
                    stream.write(text.rstrip("\n") + "\n")
        except OSError:
            logger.debug("경유 장비 세션 로그 기록 실패: %s", self.session_log_file)

    def _say(self, message: str) -> None:
        if self._status:
            self._status(message)

    @property
    def connected(self) -> bool:
        if self.channel is None:
            return False
        if getattr(self.channel, "closed", False):
            return False
        exit_ready = getattr(self.channel, "exit_status_ready", None)
        if callable(exit_ready):
            try:
                if exit_ready():
                    return False
            except Exception:
                return False
        return True

    def read(self) -> str:
        """Everything the jump host has sent so far, without waiting."""
        if self.channel is None:
            return ""
        chunks: list[str] = []
        try:
            while self.channel.recv_ready():
                data = self.channel.recv(65535)
                if not data:
                    break
                chunks.append(self._decoder.decode(data))
        except OSError:
            pass
        return _clean("".join(chunks))

    def send(self, text: str) -> None:
        if self.channel is None:
            raise JumpHostError(f"경유 장비 {self.spec.label} 세션이 끊어졌습니다.")
        self.channel.send(text)

    def _sleep(self) -> None:
        time.sleep(self.poll_interval)

    def _wait_for_prompt(self, seconds: float) -> str:
        buffer = ""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            buffer += self.read()
            if self.prompt_re.search(_tail(buffer)):
                # Wait a moment more: the banner may still be arriving.
                self._sleep()
                more = self.read()
                if not more:
                    return buffer
                buffer += more
                continue
            if not self.connected:
                break
            self._sleep()
        return buffer

    # -- jump host session --------------------------------------------------
    def connect(self) -> None:
        if self.logins is None:
            self._connect()
            return
        with self.logins.first_login(self.spec.key):
            self._connect()
        self.logins.signed_in(self.spec.key)

    def _connect(self) -> None:
        if self.fatal_error:
            raise JumpHostError(self.fatal_error, retryable=False)
        self.close()
        self._say(f"경유 장비 {self.spec.label} SSH 접속 시작")
        self._log("SSH 접속 시작")
        try:
            client = self._client_factory(self.spec.connect_device(), self.session_log_file)
            client.connect(
                hostname=self.spec.host,
                username=self.spec.username,
                password=self.spec.password,
                port=self.spec.port,
                timeout=self.timeout,
                allow_agent=False,
                look_for_keys=False,
            )
            self.client = client
            self.channel = client.invoke_shell(width=200, height=1000)
            if hasattr(self.channel, "settimeout"):
                self.channel.settimeout(self.timeout)
            output = self._wait_for_prompt(max(self.timeout, 3.0))
            if not self.prompt_re.search(_tail(output)):
                self.send("\n")
                output += self._wait_for_prompt(max(self.timeout / 2, 2.0))
            self._log("접속 직후 출력", output)
            tail = _tail(output).strip()
            if not self.prompt_re.search(tail):
                raise JumpHostError(
                    f"경유 장비 {self.spec.label}에 로그인했지만 프롬프트(#, >, $)를 찾지 못했습니다."
                )
            self.prompt = tail
        except Exception as exc:
            self.close()
            self._connect_failures += 1
            message = self._connect_error_message(exc)
            auth_failed = "인증 실패" in message
            if auth_failed or self._connect_failures >= self._max_connect_failures:
                # Every device behind this jump host would fail the same way.
                self.fatal_error = message
            self._log("접속 실패", message)
            raise JumpHostError(message, retryable=not auth_failed) from exc
        self._connect_failures = 0
        self._say(f"경유 장비 {self.spec.label} 접속 완료 (프롬프트: {self.prompt})")
        self._log("접속 완료", f"프롬프트: {self.prompt}")

    def _connect_error_message(self, exc: Exception) -> str:
        if isinstance(exc, JumpHostError):
            return str(exc)
        try:
            from paramiko.ssh_exception import AuthenticationException
        except ImportError:  # pragma: no cover - paramiko is a dependency
            AuthenticationException = ()  # type: ignore[assignment]
        if isinstance(exc, AuthenticationException) or "authentication" in str(exc).lower():
            return (
                f"경유 장비 {self.spec.label} SSH 인증 실패: jump_username·jump_password "
                "또는 경유 장비 행의 계정을 확인하세요."
            )
        return f"경유 장비 {self.spec.label} 접속 실패: {exc}"

    def ensure_connected(self) -> None:
        if self.fatal_error:
            raise JumpHostError(self.fatal_error, retryable=False)
        if not self.connected or not self.prompt:
            self.connect()

    def close(self) -> None:
        channel, client = self.channel, self.client
        self.channel = None
        self.client = None
        self.hop_prompt = ""
        self._prepared = None
        for resource in (channel, client):
            if resource is None:
                continue
            try:
                resource.close()
            except Exception:
                pass

    def _at_jump_prompt(self, buffer: str) -> bool:
        return bool(self.prompt) and _tail(buffer).strip() == self.prompt

    def _return_to_jump_prompt(self, seconds: float = 5.0) -> bool:
        """Abort whatever runs on the jump host (Ctrl+C) and wait for its prompt."""
        if not self.connected:
            return False
        try:
            self.send("\x03")
        except Exception:
            self.close()
            return False
        buffer = ""
        deadline = time.monotonic() + seconds
        nudged = False
        while time.monotonic() < deadline:
            buffer += self.read()
            if self._at_jump_prompt(buffer):
                return True
            if not nudged and time.monotonic() > deadline - seconds / 2:
                self.send("\n")
                nudged = True
            self._sleep()
        self._log("경유 장비 프롬프트로 돌아오지 못해 세션을 다시 엽니다", buffer)
        self.close()
        return False

    # -- one device through the jump host ----------------------------------
    def open_hop(
        self,
        device: dict[str, Any],
        prompt_re: re.Pattern[str] | None = None,
        hop_timeout: float | None = None,
    ) -> str:
        """Type the device's jump commands on the jump host and log in.

        The commands before the last one prepare the jump host; the last one
        connects to the device. When the previous device left the jump host
        prepared by the same commands, they are not typed again. Returns the
        transcript. On success ``hop_prompt`` holds the device prompt and the
        shell sits at it.
        """
        device_prompt_re = prompt_re or re.compile(JUMP_PROMPT_PATTERN)
        ip = cell_text(device.get("ip"))
        *steps, command = render_hop_commands(cell_text(device.get("jump_command")), device)
        username = cell_text(device.get("username"))
        password = cell_text(device.get("password"))
        enable_password = cell_text(device.get("jump_enable_password"))
        seconds = float(hop_timeout or max(self.timeout * 3, 30.0))
        prepared, self._prepared = self._prepared, None
        if prepared is not None and prepared[0] != tuple(steps):
            # Another device's preparation left the jump host in its mode,
            # and nobody wrote down how to undo it: sign in afresh.
            self._log(f"{ip} 준비 명령이 이전 장비와 달라 경유 장비 세션을 다시 엽니다")
            self.close()
            prepared = None
        if prepared is not None and not self.connected:
            prepared = None
        self.ensure_connected()
        self.read()  # drop anything left from the previous device
        self._hop_steps = tuple(steps)
        if prepared is not None:
            self.hop_base_prompt = prepared[1]
            self._say(f"[{ip}] 경유 장비 {self.spec.label}가 이미 준비되어 준비 명령을 건너뜁니다")
            self._log(f"{ip} 준비 명령 생략", f"이전 장비에서 준비한 상태 그대로 (프롬프트: {prepared[1]})")
        else:
            self.hop_base_prompt = self.prompt
            for step in steps:
                self.hop_base_prompt = self._run_jump_step(ip, step, seconds, enable_password)
        base_prompt = self.hop_base_prompt
        self._say(f"[{ip}] 경유 장비 {self.spec.label}에서 접속: {command}")
        self._log(f"{ip} 접속 명령", command)
        self.send(command + "\n")

        buffer = ""
        mark = 0  # prompts before this offset were already answered
        login_reply = 0  # where the reply to the device password starts
        answered_host_key = sent_username = sent_password = False
        deadline = time.monotonic() + seconds
        while True:
            chunk = self.read()
            buffer += chunk
            pending = buffer[mark:]
            tail = _tail(pending)
            stripped = tail.strip()
            if _HOST_KEY_RE.search(tail) and not answered_host_key:
                self.send("yes\n")
                answered_host_key = True
                mark = len(buffer)
                continue
            elif _PASSWORD_RE.search(tail):
                if sent_password:
                    self._fail_hop(
                        ip, buffer, "경유 접속 로그인 실패(장비가 비밀번호를 다시 묻습니다)",
                        retryable=False, advice=_account_advice(device, buffer),
                    )
                self.send(password + "\n")
                sent_password = True
                mark = login_reply = len(buffer)
                continue
            elif _LOGIN_RE.search(tail):
                if sent_username:
                    self._fail_hop(
                        ip, buffer, "경유 접속 로그인 실패(장비가 계정을 다시 묻습니다)",
                        retryable=False,
                    )
                self.send(username + "\n")
                sent_username = True
                mark = len(buffer)
                continue
            elif stripped and not stripped.endswith(command) and device_prompt_re.search(tail):
                logged_in = sent_password or sent_username
                if stripped in (base_prompt, self.prompt) and not logged_in:
                    # The command ended and the jump host prompt is back.
                    advice = "" if _UNREACHABLE_RE.search(buffer) else _account_advice(device, buffer)
                    self._fail_hop(ip, buffer, "", back_at=stripped, advice=advice)
                if (
                    stripped in (base_prompt, self.prompt)
                    and _LOGIN_REFUSED_RE.search(buffer[login_reply:])
                ):
                    # The login was refused and the jump host prompt is back:
                    # never take the jump host for the device.
                    self._fail_hop(
                        ip, buffer, "경유 접속 로그인 실패(장비가 로그인을 거부했습니다)",
                        retryable=False, back_at=stripped, advice=_account_advice(device, buffer),
                    )
                if not chunk:
                    self.hop_prompt = stripped
                    self._log(f"{ip} 접속 완료", buffer)
                    self._say(f"[{ip}] 경유 접속 완료 (프롬프트: {stripped})")
                    return buffer
            if not self.connected:
                self.close()
                raise JumpHostError(
                    f"경유 장비 {self.spec.label} 세션이 끊어졌습니다 (장비 {ip} 접속 중)."
                )
            if time.monotonic() > deadline:
                self._fail_hop(ip, buffer, f"{int(seconds)}초 동안 장비 프롬프트가 나오지 않았습니다.")
            self._sleep()

    def _run_jump_step(self, ip: str, command: str, seconds: float, enable_password: str = "") -> str:
        """Run one preparation command on the jump host; return the prompt after it.

        A password question (``enable``, ``sudo -i``) is answered once, with
        the jump host's enable password when there is one and otherwise with
        its login password. Any other question, an error reply or no prompt
        stops the device: the program never answers what the user did not
        write down.
        """
        if enable_password:
            answer, column = enable_password, "jump_enable_password(경유 권한 상승 비밀번호)"
        else:
            answer, column = self.spec.password, "jump_password 또는 jump_enable_password"
        self.read()
        self._say(f"[{ip}] 경유 장비 {self.spec.label}에서 준비 명령: {command}")
        self._log(f"{ip} 준비 명령", command)
        self.send(command + "\n")
        buffer = ""
        mark = 0
        sent_password = False
        deadline = time.monotonic() + seconds
        while True:
            chunk = self.read()
            buffer += chunk
            tail = _tail(buffer[mark:])
            stripped = tail.strip()
            if _PASSWORD_RE.search(tail):
                if sent_password:
                    self._fail_step(
                        ip, command, buffer,
                        f"경유 장비가 비밀번호를 다시 묻습니다. {column}를 확인하세요.",
                    )
                self.send(answer + "\n")
                sent_password = True
                mark = len(buffer)
                continue
            if _HOST_KEY_RE.search(tail) or _CONFIRM_RE.search(tail) or _LOGIN_RE.search(tail):
                self._fail_step(
                    ip, command, buffer,
                    f"경유 장비가 질문을 했습니다({stripped}). 질문 없이 끝나는 명령을 쓰세요.",
                )
            if (
                stripped
                and not stripped.endswith(command)
                and self.prompt_re.search(tail)
                and not chunk
            ):
                reply = "\n".join(_LINE_SPLIT_RE.split(buffer)[1:-1])
                if _STEP_ERROR_RE.search(reply):
                    reason = "경유 장비가 명령을 받아들이지 않았습니다."
                    if sent_password:
                        reason = f"경유 장비가 비밀번호를 받아들이지 않았습니다. {column}를 확인하세요."
                    self._fail_step(ip, command, buffer, reason)
                self._log(f"{ip} 준비 명령 완료", buffer)
                return stripped
            if not self.connected:
                self.close()
                raise JumpHostError(
                    f"경유 장비 {self.spec.label} 세션이 끊어졌습니다 (준비 명령 '{command}' 실행 중)."
                )
            if time.monotonic() > deadline:
                self._fail_step(
                    ip, command, buffer, f"{int(seconds)}초 동안 경유 장비 프롬프트가 나오지 않았습니다."
                )
            self._sleep()

    def _fail_step(self, ip: str, command: str, buffer: str, reason: str) -> None:
        self._log(f"{ip} 준비 명령 실패", buffer)
        detail = self._error_detail(buffer)
        # Earlier steps may have changed the jump host's mode: start over.
        self.close()
        message = f"경유 장비 {self.spec.label}에서 준비 명령 '{command}' 실패 (장비 {ip}): {reason}"
        if detail:
            message += f" (경유 장비 응답: {detail})"
        raise JumpHostError(message, retryable=False)

    def _fail_hop(
        self,
        ip: str,
        buffer: str,
        reason: str,
        *,
        retryable: bool = True,
        back_at: str = "",
        advice: str = "",
    ) -> None:
        """Report a failed hop; ``back_at`` is the jump host prompt it ended at."""
        self._log(f"{ip} 경유 접속 실패", buffer)
        detail = self._error_detail(buffer)
        prepared_mode = bool(self.hop_base_prompt) and self.hop_base_prompt != self.prompt
        if back_at:
            if prepared_mode and back_at == self.hop_base_prompt:
                # Still where the preparation commands led: keep it ready.
                self._prepared = (self._hop_steps, self.hop_base_prompt)
            elif back_at != self.prompt:
                self.close()
        elif prepared_mode:
            # Preparation commands left the jump host in another mode.
            self.close()
        else:
            self._return_to_jump_prompt()
        message = f"경유 장비 {self.spec.label}에서 {ip} 접속 실패"
        if reason:
            message += f": {reason}"
        if detail:
            message += f" (경유 장비 응답: {detail})"
        if advice:
            message += f" {advice}"
        raise JumpHostError(message, retryable=retryable)

    def _error_detail(self, buffer: str) -> str:
        lines = [line.strip() for line in _LINE_SPLIT_RE.split(buffer)]
        prompts = {self.prompt, self.hop_base_prompt}
        useful = [
            line
            for line in lines[1:]  # the first line is the echoed command
            if line and line not in prompts and not _PASSWORD_RE.search(line) and not _LOGIN_RE.search(line)
        ]
        return " ".join(useful[-3:])[:300]

    def at_jump_host(self, output: str, device_prompt: str) -> bool:
        """Whether ``output`` ends back at the jump host instead of the device.

        A device whose prompt is the same as the jump host's (two switches
        that both say ``Switch#``) is told apart by the ssh client's
        "Connection ... closed" line just above the prompt.
        """
        lines = [line.strip() for line in _LINE_SPLIT_RE.split(output)]
        if not lines or not lines[-1] or lines[-1] not in {self.prompt, self.hop_base_prompt}:
            return False
        if lines[-1] != device_prompt.strip():
            return True
        above = next((line for line in reversed(lines[:-1]) if line), "")
        return bool(_SESSION_CLOSED_RE.search(above))

    def leave_lost_device(self, prompt: str, transcript: str) -> None:
        """Note that the device's session ended by itself at ``prompt``."""
        ready = prompt == self.hop_base_prompt
        self._log("점검 중 장비 세션이 끊어져 경유 장비로 돌아옴", transcript)
        if ready and self._hop_steps:
            self._prepared = (self._hop_steps, prompt)
        self.hop_prompt = ""
        self.hop_base_prompt = ""
        self._hop_steps = ()
        if not ready:
            # Somewhere the preparation commands did not lead: start over.
            self.close()

    def close_hop(
        self,
        exit_command: str,
        device_prompt: str = "",
        device_prompt_re: re.Pattern[str] | None = None,
        *,
        repeats: int = 2,
    ) -> bool:
        """Leave the device with the user's exit commands; stop at the jump host.

        The commands are typed in order, and typing stops as soon as a jump
        host prompt is back (its first one, or the one the preparation
        commands led to), so a command can never log out of the jump host
        itself. Back at the prepared prompt, the jump host stays prepared for
        the next device. While a device prompt is still showing after the
        last command (``exit`` from enable mode lands in user mode), the first
        command is typed up to ``repeats`` more times. When no jump host
        prompt comes back, the session is closed and reopened for the next
        device.
        """
        self.hop_prompt = ""
        base_prompt = self.hop_base_prompt or self.prompt
        steps = self._hop_steps
        self.hop_base_prompt = ""
        self._hop_steps = ()
        if not self.connected:
            self.close()
            return False
        commands = split_jump_commands(exit_command)
        if not commands:
            self._log("종료 명령이 없어 경유 장비 세션을 다시 엽니다")
            self.close()
            return False
        prompt_re = device_prompt_re or re.compile(JUMP_PROMPT_PATTERN)
        wait = max(self.timeout / 2, 3.0)
        transcript = ""
        pending = list(commands)
        repeats_left = max(0, repeats)
        where = "device"
        while True:
            if not pending:
                if where != "device" or repeats_left <= 0:
                    break
                pending.append(commands[0])
                repeats_left -= 1
            command = pending.pop(0)
            self.read()
            self.send(command + "\n")
            buffer, where = self._wait_after_exit(command, wait, base_prompt, prompt_re)
            transcript += buffer
            if where == "closed":
                self._log("장비 종료 중 경유 장비 세션이 끊어졌습니다", transcript)
                self.close()
                return False
            if where == "jump":
                if steps and base_prompt == self.prompt:
                    # The preparation did not change the prompt: this is
                    # also the prepared state, so it is not typed again.
                    self._prepared = (steps, base_prompt)
                self._log("장비 종료, 경유 장비로 복귀", transcript)
                return True
            if where == "base":
                # Back where the preparation commands led (enable mode, a
                # context): the next device with the same ones starts here.
                self._prepared = (steps, base_prompt)
                self._log("장비 종료, 준비 명령을 마친 경유 장비 프롬프트로 복귀", transcript)
                return True
        self._log("경유 장비 프롬프트로 돌아오지 못해 세션을 다시 엽니다", transcript)
        self.close()
        return False

    def _wait_after_exit(
        self,
        command: str,
        wait: float,
        base_prompt: str,
        prompt_re: re.Pattern[str],
    ) -> tuple[str, str]:
        """Where one exit command landed: jump, base, device, unknown or closed."""
        buffer = ""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            chunk = self.read()
            buffer += chunk
            if not self.connected:
                return buffer, "closed"
            tail = _tail(buffer)
            stripped = tail.strip()
            if stripped == self.prompt:
                return buffer, "jump"
            if _CONFIRM_RE.search(tail):
                # Inspection changes nothing: never save, but do log out.
                self.send("n\n" if "save" in tail.lower() else "y\n")
                buffer += "\n"
                deadline = time.monotonic() + wait
                continue
            if stripped and stripped != command and not chunk:
                if stripped == base_prompt:
                    return buffer, "base"
                if prompt_re.search(tail):
                    return buffer, "device"
            self._sleep()
        return buffer, "unknown"


def hop_handler_config(device: dict[str, Any], handler_overrides: dict[str, Any] | None) -> dict[str, Any]:
    vendor = cell_text(device.get("vendor")).lower()
    config = dict(_VENDOR_HOP_DEFAULTS.get(vendor, {}))
    for key, value in (handler_overrides or {}).items():
        if key in GenericParamikoHandler._DEFAULTS:
            config[key] = value
    return config


class JumpedDeviceHandler(GenericParamikoHandler):
    """Run a device's commands on a nested session opened from the jump host."""

    def __init__(
        self,
        device: dict[str, Any],
        session: JumpHostSession,
        timeout: float = 10,
        session_log_file: str | None = None,
        handler_config: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            device,
            timeout,
            session_log_file,
            handler_config=hop_handler_config(device, handler_config),
        )
        self.session = session
        self._hopped = False
        # Off for the user's own commands: cutting the session could abort
        # a copy or a save that is running on the device.
        self.drop_on_stop = True

    def connect(self) -> bool:
        # The jump host's side of this device (sign-in, preparation and
        # connect commands, and later the exit) goes to this device's log.
        self.session.use_log(self.session_log_file)
        self.session.open_hop(self.device, self.prompt_re)
        self.channel = self.session.channel
        self.prompt = self.session.hop_prompt
        self._hopped = True
        self._answers.note(self.prompt)
        return True

    def _receive(self) -> str:
        return self.session.read()

    def _read_channel(self) -> str:
        output = super()._read_channel()
        self._stop_if_lost(output)
        return output

    def lost_reason(self) -> str:
        return ""  # send_command raises when the device is gone

    @property
    def answer_unfinished(self) -> bool:
        return False  # ... and when it falls silent

    def _stop_if_lost(self, output: str, command: str = "") -> None:
        """Raise when the shell is back on the jump host; never type on."""
        if not self._hopped or not self.session.at_jump_host(output, self.prompt or self.session.hop_prompt):
            return
        self._hopped = False
        self.channel = None
        lines = [line.strip() for line in _LINE_SPLIT_RE.split(output) if line.strip()]
        self.session.leave_lost_device(lines[-1], output)
        reply = next((line for line in reversed(lines) if _SESSION_CLOSED_RE.search(line)), "")
        message = (
            f"점검 중 장비 세션이 끊어졌습니다 (장비 {cell_text(self.device.get('ip'))}"
            + (f", 명령 '{command}'" if command else "")
            + ")"
        )
        if reply:
            message += f": {reply}"
        raise JumpedDeviceLostError(message)

    def send_command(self, command: str, timeout: float | None = None) -> str:
        if not self._hopped or self.channel is None:
            raise JumpedDeviceLostError("경유 접속 세션이 열려 있지 않습니다.")
        wait = max(float(timeout or 0), float(self.timeout), 30.0)
        more_pattern = str(self._get_cfg("more_pattern") or "")
        more_response = str(self._get_cfg("more_response"))
        read_delay = float(self._get_cfg("read_delay"))
        self.log_output(f"명령어 실행: {command}", "")
        self.session.read()
        self.channel.send(command + "\n")
        output = ""
        start = last_data = time.monotonic()
        while True:
            chunk = self.session.read()
            now = time.monotonic()
            if chunk:
                output += chunk
                last_data = now
                stopped = self.drop_on_stop and self._answers.cancelled()
                if more_pattern and more_pattern in _tail(output) and not stopped:
                    self.channel.send(more_response)
                    continue
            if self.drop_on_stop and self._answers.cancelled():
                # Stopped: close the whole connection, so nothing more is
                # typed into a device or a jump host in the middle of an answer.
                self._answers.interrupted = True
                self._hopped = False
                self.channel = None
                self.session.close()
                self.log_output("중지: 응답을 다 받기 전에 경유 장비 접속을 닫음", output)
                return output
            tail = _tail(output).strip()
            if tail and tail != command.strip():
                if now - last_data >= 0.3:
                    # Quiet, so this is a prompt and not a line on its way.
                    self._stop_if_lost(output, command)
                if self.prompt and tail == self.prompt:
                    self._stop_if_lost(output, command)
                    break
                # The prompt can change (enable, a new hostname); accept any
                # prompt once the device has gone quiet.
                if self.prompt_re.search(tail) and now - last_data >= 2.0:
                    self.prompt = tail
                    break
            if not self.session.connected:
                raise JumpedDeviceLostError(f"명령 실행 중 경유 세션이 끊어졌습니다: {command}")
            # A long backup keeps streaming; give up only when the device
            # goes silent without showing its prompt again.
            if now - last_data > wait or now - start > wait * 20:
                self.log_output("응답 시간 초과 출력", output)
                raise TimeoutError(f"명령 응답 시간 초과 ({int(wait)}초): {command}")
            time.sleep(read_delay)
        lines = _LINE_SPLIT_RE.split(output)
        if lines and command.strip() and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and self.prompt and lines[-1].strip() == self.prompt:
            lines = lines[:-1]
        if more_pattern:
            lines = [line.replace(more_pattern, "") for line in lines]
        lines = [_MORE_ARTIFACT_RE.sub("", line) if "more" in line.lower() and "--" in line else line for line in lines]
        cleaned = "\n".join(lines).strip()
        self.log_output("정리된 명령어 결과", cleaned)
        return cleaned

    def disconnect(self) -> None:
        if self._hopped:
            exit_command = cell_text(self.device.get("jump_exit_command"))
            returned = self.session.close_hop(exit_command, self.prompt, self.prompt_re)
            if not returned:
                self.session._say(
                    f"[{cell_text(self.device.get('ip'))}] 종료 명령 '{exit_command}'으로 경유 장비 "
                    "프롬프트에 돌아오지 못해 경유 장비에 다시 접속합니다. jump_exit_command를 확인하세요."
                )
            self.log_output(
                "장비 접속 종료",
                f"경유 장비 {self.session.spec.label}로 복귀" if returned else "경유 장비 세션을 다시 엽니다",
            )
        self._hopped = False
        self.channel = None
