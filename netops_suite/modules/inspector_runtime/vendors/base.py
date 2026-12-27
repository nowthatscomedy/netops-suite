"""
Network Device Inspection Tool - Base Module

기본 장비 핸들러 클래스와 핸들러 선택 함수를 제공합니다.
모든 벤더별 핸들러는 이 기본 클래스를 상속받아 구현됩니다.
"""

import codecs
import os
import logging
import importlib
import pkgutil
import time
import re
from core.answer_wait import POLL_SECONDS, AnswerWait, without_paging
from core.netmiko_commands import HUNG_UP, hung_up
from core.ssh_compat import CompatibleSSHClient

logger = logging.getLogger(__name__)

# A device that still shows --More-- has not finished, however long it takes.
PAGING_LIMIT_SECONDS = 120.0
# A login or enable password is checked by a server that can take its time.
PASSWORD_ANSWER_SECONDS = 15.0
# How long a device that prints nothing at all may take before it counts as lost.
SILENT_LIMIT_SECONDS = 10.0
# Silence that tells a prompt from a banner line that ends in # as well.
BANNER_QUIET_SECONDS = 0.5
# Silence after which a prompt counts although a log message stands behind it.
NOISE_QUIET_SECONDS = 2.0

_TELNET_LOGIN_PATTERNS = [
    re.compile(rb"(?i)(user ?name|login)\s*:\s*$"),
    re.compile(rb"(?i)password\s*:\s*$"),
    re.compile(rb"[#>$]\s*$"),
]
_LOGIN_QUESTION_RE = re.compile(r"(?i)(?:user ?name|login|password)\s*:$")
_QUESTION_LINE_RE = re.compile(r"(?i)[^\w\r\n]*(?:[\w.-]+ )?(?:user ?name|login|password)\s*:")
_PROMPT_START_RE = re.compile(r"[^\s#>$%][^#>$]{0,79}([#>$])")


class EnableRefusedError(ConnectionError):
    """The device did not accept the enable password; asking again cannot help."""

    def __init__(self, device: dict) -> None:
        used = "" if device.get("enable_password") else " enable_password 칸이 비어 있어 로그인 비밀번호를 넣었습니다."
        super().__init__(f"장비가 enable 비밀번호를 받지 않았습니다.{used}")


def enable_over_netmiko(conn, device: dict) -> None:
    """``conn.enable()``, whose error text is about Netmiko's own arguments."""
    from netmiko.exceptions import ReadException  # loaded with the connection

    seen: list[str] = []
    read = getattr(conn, "read_channel", None)

    def read_and_keep() -> str:
        data = read()
        if data:
            seen.append(str(data))
        return data

    if callable(read):
        conn.read_channel = read_and_keep
    try:
        conn.enable()
    except (ValueError, ReadException) as exc:
        if hung_up(conn):
            raise ConnectionError(HUNG_UP) from exc
        if isinstance(exc, ValueError) or _asks_to_log_in("".join(seen[-50:])):
            raise EnableRefusedError(device) from exc
        raise
    finally:
        if callable(read):
            conn.read_channel = read


def _prompt_sign(text: str, base: str | None = None) -> str:
    """The sign (# or >) of the last prompt in a text.

    A log message can follow the prompt at once, so the last line is not
    always the prompt. ``base`` is the prompt without its sign, when known.
    """
    for line in reversed(text.splitlines()):
        line = line.strip()
        if base:
            shown = re.match(r"\s*(?:\([^()]*\))?\s*([#>$])", line[len(base):]) if line.startswith(base) else None
        else:
            shown = _PROMPT_START_RE.match(line)
        if shown:
            return shown.group(1)
    return ""


def _asks_to_log_in(text: str) -> bool:
    """The device asks for an account or a password, perhaps with a message behind it."""
    return any(_QUESTION_LINE_RE.fullmatch(line.strip()) for line in text.splitlines()) or bool(
        _LOGIN_QUESTION_RE.search(_last_line(text))
    )


def _last_line(text: str) -> str:
    """The line the cursor stands on, or the last one that is not empty."""
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else ""


def telnet_login(tn, username, password, timeout=10) -> str:
    """Answer only the prompts the device actually shows.

    Some devices skip the username or password prompt, or open straight to the
    CLI when no password is set (e.g. AxGate dropping into ``#``). Waiting for
    fixed prompts would stall there and then type the credentials as commands.
    """
    wait = max(3, min(float(timeout or 10), 20))
    transcript = b""
    sent_username = sent_password = nudged = False
    for _ in range(8):
        index, _match, data = tn.expect(_TELNET_LOGIN_PATTERNS, timeout=wait)
        transcript += data or b""
        if index == 2 and not sent_password:
            # A banner drawn with # looks like a prompt until the rest arrives.
            index, _match, data = tn.expect(_TELNET_LOGIN_PATTERNS[:2], timeout=BANNER_QUIET_SECONDS)
            transcript += data or b""
            if index < 0:
                if not _TELNET_LOGIN_PATTERNS[2].search(transcript):
                    continue
                index = 2
        if index == 2:
            return transcript.decode("utf-8", errors="ignore")
        if index == 0 and not sent_username:
            tn.write(str(username or "").encode("utf-8") + b"\n")
            sent_username = True
        elif index == 1 and not sent_password:
            tn.write(str(password or "").encode("utf-8") + b"\n")
            sent_password = True
        elif index in (0, 1):
            raise ConnectionError("텔넷 로그인 실패: 장비가 계정을 다시 묻습니다. 계정과 비밀번호를 확인하세요.")
        elif not nudged:
            # Some devices print nothing until a key is pressed.
            tn.write(b"\n")
            nudged = True
        else:
            break
    raise ConnectionError(
        "텔넷 로그인 프롬프트(Username·Password·#·>)를 찾지 못했습니다."
    )

# 핸들러 등록을 위한 레지스트리
HANDLER_REGISTRY = {}

def register_handler(vendor, os_name, conn_type):
    """핸들러 클래스를 레지스트리에 등록하는 데코레이터"""
    def decorator(cls):
        key = (vendor.lower(), os_name.lower(), conn_type.lower())
        if key in HANDLER_REGISTRY:
            logger.warning("핸들러 키 중복: %s가 이미 등록되어 있습니다. 기존 핸들러를 덮어씁니다.", key)
        HANDLER_REGISTRY[key] = cls
        logger.debug("핸들러 등록: %s -> %s", key, cls.__name__)
        return cls
    return decorator

class CustomDeviceHandler:
    """커스텀 장비 핸들러 기본 클래스"""
    
    def __init__(self, device, timeout=10, session_log_file=None):
        self.device = device
        self.timeout = timeout
        self.session_log_file = session_log_file
        self.logger = logging.getLogger(__name__)
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
        self._answers = AnswerWait(self._receive)

    # -- typing and waiting -------------------------------------------------
    # Every handler types with _type/_press and waits with _pause. The number
    # given to _pause is the longest wait; it ends as soon as the device has
    # finished its answer (see core/answer_wait.py).
    def _receive(self) -> str:
        """Take what has arrived from the device, without waiting."""
        channel = getattr(self, "channel", None)
        if channel is not None:
            data = bytearray()
            while channel.recv_ready():
                chunk = channel.recv(65535)
                if not chunk:
                    break
                data += chunk
        else:
            tn = getattr(self, "tn", None)
            data = tn.read_very_eager() if tn is not None else b""
        return self._decoder.decode(bytes(data))

    def _transmit(self, text: str) -> None:
        channel = getattr(self, "channel", None)
        if channel is not None:
            channel.send(text)
        else:
            self.tn.write(text.encode("utf-8"))

    def _type(self, line, *, secret: bool = False) -> None:
        """Type one line. ``secret``: the device does not echo it."""
        self._answers.sent(str(line), secret=secret)
        self._transmit(f"{line}\n")

    def _press(self, key: str) -> None:
        """Press one key without Enter, such as the space for ``--More--``."""
        self._answers.sent(key, secret=True)
        self._transmit(key)

    def _pause(self, seconds: float) -> bool:
        """Wait up to ``seconds`` for the answer to what was typed last."""
        return self._answers.pause(seconds)

    def _read_pages(self, output: str) -> str:
        """Page on while the device shows ``--More--``; the whole answer."""
        started = time.monotonic()
        while self._answers.at_more and time.monotonic() - started < PAGING_LIMIT_SECONDS:
            self._press(" ")
            self._pause(1)
            page = self._read_channel() if getattr(self, "channel", None) is not None else self._answers.read()
            if not page or self._answers.cancelled():
                break
            output += page
        return without_paging(output)

    # -- signing in ---------------------------------------------------------
    @property
    def enable_secret(self) -> str:
        """The enable password; an empty cell means the login password."""
        return str(self.device.get("enable_password") or self.device.get("password") or "")

    def _at_prompt(self, output: str) -> bool:
        """The cursor stands behind a prompt, not at the end of a banner line."""
        if _last_line(output).startswith("%"):
            return False  # a message that is still being printed
        return self._answers.complete or output.rstrip(" \t\0").endswith((">", "#", "$"))

    def _confirm_login(self, output: str) -> str:
        """Wait for the prompt after the login password; raise without one."""
        deadline = time.monotonic() + PASSWORD_ANSWER_SECONDS
        quiet_since = time.monotonic()
        while True:
            if _asks_to_log_in(output):
                raise ConnectionError(
                    "로그인 실패: 장비가 계정이나 비밀번호를 다시 묻습니다. "
                    "장비 목록의 username과 password 칸을 확인하세요."
                )
            if self._at_prompt(output) or self._answers.cancelled():
                return output
            if time.monotonic() - quiet_since >= NOISE_QUIET_SECONDS and _prompt_sign(output):
                return output
            if time.monotonic() >= deadline:
                break
            self._pause(1)
            more = self._answers.read()
            if more:
                output += more
                quiet_since = time.monotonic()
        if ">" in output or "#" in output:
            return output  # a prompt with something behind it
        raise ConnectionError(
            "로그인 실패: 비밀번호를 넣은 뒤 장비가 > 나 # 를 보여 주지 않습니다. "
            "장비 목록의 username과 password 칸을 확인하세요."
        )

    def _enter_enable_password(self, seconds: float, read, before: str = "") -> str:
        """Answer the enable password question; the device's answer to it.

        Raises when the device does not let us in: what commands print without
        the privilege would be stored as results. ``before`` is the prompt so
        far, for devices whose privileged prompt differs but has no #.
        """
        self._type(self.enable_secret, secret=True)
        self._pause(seconds)
        output = read()
        base = self._answers.base
        deadline = time.monotonic() + PASSWORD_ANSWER_SECONDS
        quiet_since = time.monotonic()
        let_in: bool | None = None
        while not self._answers.cancelled() and time.monotonic() < deadline:
            last = _last_line(output)
            if _asks_to_log_in(output):
                let_in = False
                break
            if self._at_prompt(output):
                let_in = "#" in last or bool(before and last != before)
                break
            sign = _prompt_sign(output, base)
            if sign and time.monotonic() - quiet_since >= NOISE_QUIET_SECONDS:
                let_in = sign == "#"  # a log message stands behind the prompt
                break
            self._pause(1)
            more = read()
            if more:
                output += more
                quiet_since = time.monotonic()
        self.log_output("enable 비밀번호 입력 후", output)
        if let_in is False:
            raise EnableRefusedError(self.device)
        if let_in is None and not self._answers.cancelled():
            raise ConnectionError("enable 비밀번호를 넣은 뒤 장비가 # 를 보여 주지 않습니다.")
        return output

    # -- is the device still there ------------------------------------------
    def _hung_up(self) -> bool:
        """The device or the network has closed the session."""
        channel = getattr(self, "channel", None)
        return self._answers.broken or True in (
            getattr(channel, "closed", False),
            getattr(channel, "eof_received", False),
            getattr(getattr(self, "tn", None), "eof", False),
        )

    def _nothing_more_comes(self) -> bool:
        """Waiting on is useless: the session is over or the device is silent."""
        return self._hung_up() or self._answers.gave_up

    def lost_reason(self) -> str:
        """Why the last answer is not a whole one; empty when it may be used."""
        answers = self._answers
        if answers.complete:
            return ""
        # The user's own command, such as a save, may take longer to say anything.
        deadline = time.monotonic() + SILENT_LIMIT_SECONDS * (3 if self.typed_by_user else 1)
        while answers.nothing_came and not self._hung_up() and not answers.cancelled():
            if time.monotonic() >= deadline:
                return "장비가 아무 응답도 하지 않습니다"
            self._pause(0.5)
        if self._hung_up():
            return HUNG_UP
        return ""

    @property
    def answer_unfinished(self) -> bool:
        """The device fell silent before its prompt came back."""
        return self._answers.gave_up

    # Commands typed by the user are waiting for an answer: do not cut them off.
    typed_by_user = False

    def watch_cancel(self, cancelled) -> None:
        """``cancelled()`` ends every wait at once when the run is stopped."""
        self._answers.cancelled = cancelled

    @property
    def interrupted(self) -> bool:
        """Stopping the run cut a wait short: the last answer is incomplete."""
        return self._answers.interrupted

    def _wait_closed(self, seconds: float) -> None:
        """Give the device up to ``seconds`` to end the session itself."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if getattr(getattr(self, "channel", None), "closed", False) is True:
                return
            try:
                self._receive()
            except Exception:
                return
            time.sleep(POLL_SECONDS)
    
    def connect(self):
        """장비에 연결"""
        raise NotImplementedError("Subclasses must implement connect method")
    
    def disconnect(self):
        """장비 연결 종료"""
        raise NotImplementedError("Subclasses must implement disconnect method")
    
    def send_command(self, command, timeout=None):
        """명령어 실행"""
        raise NotImplementedError("Subclasses must implement send_command method")
    
    def enable(self):
        """특권 모드 진입"""
        raise NotImplementedError("Subclasses must implement enable method")
    
    def log_output(self, message, output):
        """출력 로깅"""
        if self.session_log_file:
            with open(self.session_log_file, 'a', encoding='utf-8') as log:
                log.write(f"\n{message}\n")
                log.write("-"*50 + "\n")
                log.write(f"{output}\n")
                log.write("-"*50 + "\n")
    
    def get_backup_filename(self, backup_dir):
        """백업 파일명 생성"""
        return os.path.join(
            backup_dir,
            f"{self.device['ip']}_{self.device['vendor']}_{self.device['os']}.txt"
        )

class GenericParamikoHandler(CustomDeviceHandler):
    """Paramiko 기반 공용 SSH 핸들러 (handler_overrides 설정 지원)"""

    # handler_overrides에서 사용 가능한 기본값
    _DEFAULTS = {
        "enable_command": "enable",
        "disable_paging_command": "terminal length 0",
        "prompt_pattern": r"[>#]\s*$",
        "initial_delay": 1.0,
        "command_delay": 2.0,
        "read_delay": 0.2,
        "more_pattern": "--More--",
        "more_response": " ",
        "shell_width": 200,
        "shell_height": 1000,
        "skip_enable": False,
    }

    def __init__(self, device, timeout=10, session_log_file=None, handler_config: dict | None = None):
        super().__init__(device, timeout, session_log_file)
        self.ssh = None
        self.channel = None
        self.prompt = None

        self._configured = dict(handler_config or {})
        # handler_overrides 설정 병합 (기본값 <- 사용자 설정)
        self._cfg = dict(self._DEFAULTS)
        if handler_config:
            for key, value in handler_config.items():
                if key in self._DEFAULTS:
                    self._cfg[key] = value

        self.prompt_re = re.compile(self._cfg["prompt_pattern"])

    def _get_cfg(self, key: str):
        """설정값 조회 헬퍼"""
        return self._cfg.get(key, self._DEFAULTS.get(key))

    def _pause_for(self, key: str) -> None:
        """Wait for one of the profile's delay settings.

        A delay the profile raised above the default is there because the
        device needs it, so it is waited in full.
        """
        seconds = float(self._get_cfg(key))
        if key in self._configured and seconds > float(self._DEFAULTS[key]):
            time.sleep(seconds)
        else:
            self._pause(seconds)

    def connect(self):
        if self.device.get("connection_type", "").lower() != "ssh":
            raise ValueError("GenericParamikoHandler는 SSH 연결만 지원합니다")

        self.logger.debug("GenericParamiko SSH 접속 시작: %s", self.device.get('ip'))
        try:
            self.ssh = CompatibleSSHClient(self.device, self.session_log_file)
            self.ssh.connect(
                hostname=self.device["ip"],
                username=self.device["username"],
                password=self.device["password"],
                port=int(self.device["port"]),
                timeout=self.timeout,
                allow_agent=False,
                look_for_keys=False
            )
            shell_width = int(self._get_cfg("shell_width"))
            shell_height = int(self._get_cfg("shell_height"))
            self.channel = self.ssh.invoke_shell(width=shell_width, height=shell_height)
            self.channel.settimeout(self.timeout)

            self._pause_for("initial_delay")
            output = self._read_channel()
            self.log_output("초기 출력", output)
            self._update_prompt(output)
            if not self.prompt:
                self._type("")
                self._pause(0.5)
                output = self._read_channel()
                self.log_output("프롬프트 재확인", output)
                self._update_prompt(output)
            if not self.prompt:
                raise ConnectionError("프롬프트를 찾을 수 없습니다.")
            return True
        except Exception as e:
            self.logger.error("GenericParamiko SSH 접속 실패: %s", e)
            if self.ssh:
                self.ssh.close()
            raise

    def _read_channel(self):
        return self._answers.read(settle=float(self._get_cfg("read_delay")))

    def _update_prompt(self, output: str) -> None:
        if not output:
            return
        for line in reversed(output.splitlines()):
            if self.prompt_re.search(line):
                self.prompt = line.strip()
                return

    def enable(self):
        if not self.channel:
            raise ConnectionError("SSH 채널이 연결되지 않았습니다.")

        # skip_enable이 true면 enable 과정 전체 건너뛰기
        if self._get_cfg("skip_enable"):
            self.logger.debug("skip_enable 설정으로 enable 과정을 건너뜁니다.")
            disable_paging = str(self._get_cfg("disable_paging_command")).strip()
            if disable_paging:
                self._type(disable_paging)
                self._pause(0.8)
                output = self._read_channel()
                self.log_output(f"{disable_paging} 명령어 후", output)
            return

        self._type("")
        self._pause(0.5)
        output = self._read_channel()
        self._update_prompt(output)
        if self.prompt and "#" in self.prompt:
            disable_paging = str(self._get_cfg("disable_paging_command")).strip()
            if disable_paging:
                self._type(disable_paging)
                self._pause(0.8)
                output = self._read_channel()
                self.log_output(f"{disable_paging} 명령어 후", output)
            return

        enable_cmd = str(self._get_cfg("enable_command")).strip()
        if self.prompt and ">" in self.prompt and enable_cmd:
            self._type(enable_cmd)
            self._pause(0.8)
            output = self._read_channel()
            self.log_output(f"{enable_cmd} 명령어 후", output)
            if ("Password" in output or "password" in output) and self.enable_secret:
                output = self._enter_enable_password(0.8, self._read_channel, self.prompt)
            self._update_prompt(output)

        disable_paging = str(self._get_cfg("disable_paging_command")).strip()
        if disable_paging:
            self._type(disable_paging)
            self._pause(0.8)
            output = self._read_channel()
            self.log_output(f"{disable_paging} 명령어 후", output)

    def send_command(self, command, timeout=None):
        if not self.channel:
            raise ConnectionError("SSH 채널이 연결되지 않았습니다.")
        timeout = timeout or 10
        self.log_output(f"명령어 실행: {command}", "")
        self._read_channel()
        self._type(command)

        more_pattern = str(self._get_cfg("more_pattern"))
        more_response = str(self._get_cfg("more_response"))
        read_delay = float(self._get_cfg("read_delay"))

        full_output = ""
        start = time.time()
        self._pause_for("command_delay")
        while True:
            chunk = self._read_channel()
            if chunk:
                full_output += chunk
                if more_pattern and more_pattern in chunk and time.time() - start < PAGING_LIMIT_SECONDS:
                    self._press(more_response)
                    self._pause(0.3)
                    continue
            if self.prompt and full_output.strip().endswith(self.prompt):
                break
            if self.prompt_re.search(full_output.splitlines()[-1] if full_output else ""):
                break
            if time.time() - start >= timeout or self._nothing_more_comes():
                break
            time.sleep(read_delay)

        lines = without_paging(full_output).splitlines()
        if lines and command.strip() in lines[0]:
            lines = lines[1:]
        if lines and self.prompt and self.prompt in lines[-1]:
            lines = lines[:-1]
        cleaned_output = "\n".join(lines).strip()
        self.log_output("정리된 명령어 결과", cleaned_output)
        return cleaned_output

    def disconnect(self):
        if self.channel:
            self.channel.close()
        if self.ssh:
            self.ssh.close()
        self.channel = None
        self.ssh = None

def _load_handlers():
    """
    vendors 패키지 내의 모든 모듈을 임포트하여 핸들러가 레지스트리에 등록되도록 합니다.
    이 함수는 get_custom_handler가 처음 호출될 때 한 번만 실행됩니다.
    """
    pkg_path = os.path.dirname(__file__)
    pkg_name = os.path.basename(pkg_path)
    for _, name, _ in pkgutil.iter_modules([pkg_path]):
        importlib.import_module(f'.{name}', pkg_name)

_load_handlers() # 이 파일을 임포트하는 시점에 모든 핸들러 로드

def find_handler_class(vendor, os_name, connection_type):
    """장비 종류와 접속 방식에 맞는 핸들러 클래스. 엑셀 칸 앞뒤의 공백과 대소문자는 구분하지 않습니다."""
    vendor, os_name, connection_type = (
        " ".join(str(value or "").casefold().split()) for value in (vendor, os_name, connection_type)
    )
    # 레거시 cisco 핸들러 같이 특정 os가 아닌 경우도 찾아보기
    return HANDLER_REGISTRY.get((vendor, os_name, connection_type)) or HANDLER_REGISTRY.get((vendor, '*', connection_type))


def get_custom_handler(device, timeout=10, session_log_file=None):
    """장비 유형에 맞는 커스텀 핸들러 반환"""
    key = (device.get('vendor'), device.get('os'), device.get('connection_type'))
    handler_class = find_handler_class(*key)
    if handler_class:
        logger.debug("핸들러 찾음: %s -> %s", key, handler_class.__name__)
        return handler_class(device, timeout, session_log_file)
    logger.debug("커스텀 핸들러를 찾을 수 없음: %s", key)
    return None
