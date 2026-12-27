"""A small switch that really answers over SSH or telnet on 127.0.0.1.

It behaves like the command line of a network device: it echoes what is typed,
asks for the enable password, pages long output and prints its prompt again
when a command is finished. Tests use it to check that a handler reads the
whole answer, however slowly or unusually the device sends it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import socket
import threading
import time

import paramiko


@dataclass
class Reply:
    """What one command prints: ``(seconds to wait first, text)`` pieces."""

    pieces: list[tuple[float, str]]
    prompt: bool = True
    # What follows instead of the prompt: the session is closed, or the device
    # stays connected but never prints anything again.
    hang_up: bool = False
    dead: bool = False
    # The host name in the prompt from now on, such as ``SW1(config)``.
    new_prompt: str = ""


@dataclass
class SwitchBehaviour:
    hostname: str = "SW1"
    password: str = "test-password"
    enable_password: str = "test-enable"
    replies: dict[str, Reply | str] = field(default_factory=dict)
    # Seconds between a typed command and the first byte of its output.
    latency: float = 0.02
    banner: str = ""
    echo: bool = True
    start_enabled: bool = False
    # A second prompt after every answer, this many seconds later (0: none).
    extra_prompt_after: float = 0.0
    # Lines per page; 0 sends everything at once.
    page_lines: int = 0
    # The device asks for the password inside the shell (SSH "none" login).
    shell_password: bool = False
    # Text printed by itself right after a prompt, such as a log message.
    noise_after_prompt: str = ""
    # Telnet asks for the user name first.
    ask_username: bool = False
    # How often a wrong login password may be tried before the session ends.
    login_tries: int = 3
    # Seconds the device needs to check a password.
    password_check_seconds: float = 0.0
    # The device asks for the enable password again instead of giving up.
    enable_asks_again: bool = False
    enable_asks: bool = True  # False: ``enable`` needs no password
    # Commands that only work after ``enable``.
    privileged: tuple[str, ...] = ()


class _Line:
    """One interactive session, independent of how the bytes travel."""

    def __init__(self, behaviour: SwitchBehaviour, write, read) -> None:
        self.behaviour = behaviour
        self.write = write
        self.read = read
        self.enabled = behaviour.start_enabled
        self.typed: list[str] = []
        self.secrets: list[str] = []
        self.name = behaviour.hostname
        self._after_return = False

    @property
    def prompt(self) -> str:
        return self.name + ("#" if self.enabled else ">")

    def _show_prompt(self) -> None:
        self.write(self.prompt)
        if self.behaviour.noise_after_prompt:
            self.write(self.behaviour.noise_after_prompt)
        if self.behaviour.extra_prompt_after:
            time.sleep(self.behaviour.extra_prompt_after)
            self.write("\r\n" + self.prompt)

    def _read_line(self, *, echo: bool) -> str | None:
        line = ""
        while True:
            char = self.read(1)
            if not char:
                return None
            # Return arrives as CR, LF, CR LF or CR NUL: always one Enter.
            after_return, self._after_return = self._after_return, char == "\r"
            if after_return and char in "\n\0":
                continue
            if char in "\r\n":
                if echo:
                    self.write("\r\n")
                return line
            line += char
            if echo:
                self.write(char)

    def _send_body(self, body: str) -> None:
        if not self.behaviour.page_lines:
            self.write(body)
            return
        lines = body.split("\r\n")
        size = self.behaviour.page_lines
        for start in range(0, len(lines), size):
            self.write("\r\n".join(lines[start:start + size]))
            if start + size < len(lines):
                self.write("\r\n--More-- ")
                if not self.read(1):
                    return
                self.write("\r         \r")

    def _read_secret(self) -> str | None:
        secret = self._read_line(echo=False)
        if secret is not None:
            self.secrets.append(secret)
            time.sleep(self.behaviour.password_check_seconds)
        return secret

    def log_in(self) -> bool:
        """Ask for the login password inside the session."""
        behaviour = self.behaviour
        for attempt in range(behaviour.login_tries):
            if attempt:
                self.write("\r\n% Login invalid\r\n\r\n")
            if behaviour.ask_username:
                self.write("Username: ")
                if self._read_line(echo=True) is None:
                    return False
            self.write("Password: ")
            secret = self._read_secret()
            if secret is None:
                return False
            if secret == behaviour.password:
                self.write("\r\n")
                return True
        self.write("\r\n% Bad passwords\r\n")
        return False

    def _enter_enable(self) -> bool:
        """The answer to ``enable``; False when the session ended."""
        behaviour = self.behaviour
        if not behaviour.enable_asks:
            self.enabled = True
            return True
        for _attempt in range(3 if behaviour.enable_asks_again else 1):
            self.write("Password: ")
            secret = self._read_secret()
            if secret is None:
                return False
            self.write("\r\n")
            self.enabled = secret == behaviour.enable_password
            if self.enabled:
                break
        else:
            self.write("% Access denied\r\n")
        return True

    def run(self) -> None:
        behaviour = self.behaviour
        if behaviour.shell_password and not self.log_in():
            return
        self.write(behaviour.banner)
        self.write("\r\n")
        self._show_prompt()
        while True:
            command = self._read_line(echo=behaviour.echo)
            if command is None:
                return
            self.typed.append(command)
            command = command.strip()
            if command == "exit":
                return
            if command == "enable" and not self.enabled:
                if not self._enter_enable():
                    return
            elif command in behaviour.privileged and not self.enabled:
                self.write("% Invalid input detected at '^' marker.\r\n")
            elif command:
                reply = behaviour.replies.get(command, "")
                if isinstance(reply, str):
                    reply = Reply([(behaviour.latency, reply)])
                for wait, text in reply.pieces:
                    time.sleep(wait)
                    self._send_body(text.replace("\n", "\r\n"))
                self.name = reply.new_prompt or self.name
                if reply.hang_up:
                    return
                while reply.dead and self.read(1):
                    pass
                if reply.dead:
                    return
                if not reply.prompt:
                    continue
            self._show_prompt()


class _Server(paramiko.ServerInterface):
    def __init__(self, behaviour: SwitchBehaviour) -> None:
        self.behaviour = behaviour
        self.shell = threading.Event()

    def check_auth_password(self, _username, password):
        good = password == self.behaviour.password
        return paramiko.AUTH_SUCCESSFUL if good else paramiko.AUTH_FAILED

    def check_auth_none(self, _username):
        return paramiko.AUTH_SUCCESSFUL if self.behaviour.shell_password else paramiko.AUTH_FAILED

    def get_allowed_auths(self, _username):
        return "none" if self.behaviour.shell_password else "password"

    def check_channel_request(self, kind, _chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_pty_request(self, *_args):
        return True

    def check_channel_shell_request(self, _channel):
        self.shell.set()
        return True


class FakeSwitch:
    """``with FakeSwitch(behaviour) as switch: ... switch.port``"""

    _host_key = None

    def __init__(self, behaviour: SwitchBehaviour, protocol: str = "ssh") -> None:
        self.behaviour = behaviour
        self.protocol = protocol
        self.sessions: list[_Line] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._closing = False
        self._open: list = []

    def __enter__(self) -> "FakeSwitch":
        if self.protocol == "ssh" and FakeSwitch._host_key is None:
            FakeSwitch._host_key = paramiko.ECDSAKey.generate()
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._closing = True
        self._listener.close()
        for item in self._open:
            try:
                item.close()
            except Exception:
                pass

    @property
    def typed(self) -> list[str]:
        """Every line typed on the switch, over all of its sessions."""
        return [line for session in self.sessions for line in session.typed]

    def device(self, vendor: str, os_name: str, **extra) -> dict:
        return {
            "ip": "127.0.0.1", "port": self.port, "vendor": vendor, "os": os_name,
            "connection_type": self.protocol, "username": "test",
            "password": self.behaviour.password,
            "enable_password": self.behaviour.enable_password, **extra,
        }

    def _accept(self) -> None:
        while not self._closing:
            try:
                connection, _address = self._listener.accept()
            except OSError:
                return
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._open.append(connection)
            target = self._serve_ssh if self.protocol == "ssh" else self._serve_telnet
            threading.Thread(target=target, args=(connection,), daemon=True).start()

    def _serve_ssh(self, connection: socket.socket) -> None:
        try:
            transport = paramiko.Transport(connection)
            self._open.append(transport)
            transport.add_server_key(FakeSwitch._host_key)
            server = _Server(self.behaviour)
            transport.start_server(server=server)
            channel = transport.accept(10)
            if channel is None or not server.shell.wait(10):
                return
            self._run(
                channel.sendall,
                lambda size: channel.recv(size),
            )
            channel.close()
        except Exception:
            pass  # the client went away (a port test connects and leaves)

    def _serve_telnet(self, connection: socket.socket) -> None:
        def read(size: int) -> bytes:
            return connection.recv(size)

        def write(data: bytes) -> None:
            connection.sendall(data)

        try:
            write(b"\r\n")
            self._run(write, read, log_in=True)
            connection.close()
        except OSError:
            pass

    @property
    def secrets(self) -> list[str]:
        """Every password that was typed where one was asked for."""
        return [secret for session in self.sessions for secret in session.secrets]

    def _run(self, write, read, log_in: bool = False) -> None:
        session = _Line(
            self.behaviour,
            lambda text: write(text.encode("utf-8")) if text else None,
            lambda size: read(size).decode("utf-8", errors="ignore"),
        )
        self.sessions.append(session)
        if not log_in or session.log_in():
            session.run()
