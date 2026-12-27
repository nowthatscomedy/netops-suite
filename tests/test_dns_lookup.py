"""DNS lookups that do not start PowerShell, against a small DNS server on this PC."""

from __future__ import annotations

import logging
import os
import socket
import struct
import threading
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from app.services import native_dns
from app.services.dns_service import DnsService
from app.services.powershell_service import PowerShellService

A, NS, CNAME, SOA, PTR, MX, AAAA = 1, 2, 5, 6, 12, 15, 28


def _name(text: str) -> bytes:
    return b"".join(bytes([len(label)]) + label.encode() for label in text.split(".")) + b"\0"


def _record(kind: int, data: bytes, *, name: bytes = b"\xc0\x0c", ttl: int = 300) -> bytes:
    return name + struct.pack("!2HIH", kind, 1, ttl, len(data)) + data


class SmallDnsServer:
    """Answers from a table of (name, type) -> (code, answer, authority, additional)."""

    def __init__(self) -> None:
        self.answers: dict[tuple[str, int], tuple[int, list[bytes], list[bytes], list[bytes]]] = {}
        self.asked: list[tuple[str, int, str]] = []
        self.silent = 0
        self.cut_off = False
        self.udp, self.tcp = self._same_port()
        self.port = self.udp.getsockname()[1]
        for work in (self._udp, self._tcp):
            threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _same_port() -> tuple[socket.socket, socket.socket]:
        """DNS uses one port number both ways; one that is free for UDP can be taken for TCP."""
        while True:
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            try:
                return udp, socket.create_server(udp.getsockname())
            except OSError:
                udp.close()

    def close(self) -> None:
        self.udp.close()
        self.tcp.close()

    def _reply(self, request: bytes, over: str) -> bytes:
        labels, offset = [], 12
        while request[offset]:
            labels.append(request[offset + 1:offset + 1 + request[offset]].decode())
            offset += 1 + request[offset]
        name, (kind, _class) = ".".join(labels), struct.unpack_from("!2H", request, offset + 1)
        self.asked.append((name, kind, over))
        code, answer, authority, additional = self.answers.get((name, kind), (3, [], [], []))
        flags = 0x8180 | code
        if over == "udp" and self.cut_off:
            flags, answer, authority, additional = flags | 0x0200, [], [], []
        head = request[:2] + struct.pack("!5H", flags, 1, len(answer), len(authority), len(additional))
        return head + request[12:offset + 5] + b"".join(answer + authority + additional)

    def _udp(self) -> None:
        while True:
            try:
                request, sender = self.udp.recvfrom(4096)
            except OSError:
                return
            if self.silent:
                self.silent -= 1
                continue
            self.udp.sendto(b"\0\0" + self._reply(request, "udp")[2:], sender)  # an answer to someone else
            self.udp.sendto(self._reply(request, "udp"), sender)

    def _tcp(self) -> None:
        while True:
            try:
                connection, _sender = self.tcp.accept()
            except OSError:
                return
            with connection:
                (length,) = struct.unpack("!H", connection.recv(2))
                reply = self._reply(connection.recv(length), "tcp")
                connection.sendall(struct.pack("!H", len(reply)) + reply)


@pytest.fixture
def server(monkeypatch) -> Iterator[SmallDnsServer]:
    small = SmallDnsServer()
    monkeypatch.setattr(native_dns, "DNS_PORT", small.port)
    monkeypatch.setattr(native_dns, "_WAITING_SECONDS", (0.3, 0.3, 0.3))
    yield small
    small.close()


class PowerShell:
    """Stands in for the slow way and remembers whether it was needed."""

    quote = staticmethod(PowerShellService.quote)

    def __init__(self, data: object = None, error: Exception | None = None) -> None:
        self.data, self.error = data, error
        self.scripts: list[str] = []

    def run_json(self, script: str, timeout: int = 20) -> object:
        self.scripts.append(script)
        if self.error:
            raise self.error
        return self.data

    def run(self, script: str, timeout: int = 20) -> SimpleNamespace:
        self.scripts.append(script)
        return SimpleNamespace(success=False, stdout="", stderr="")


def _service(powershell: PowerShell | None = None) -> DnsService:
    service = DnsService(powershell or PowerShell(error=AssertionError("PowerShell was started")), logging.getLogger("dns"))
    service.use_native_query = True
    return service


def test_lookup_is_direct_on_windows_only() -> None:
    assert DnsService(PowerShell(), logging.getLogger("dns")).use_native_query is (os.name == "nt")


def test_address_behind_an_alias(server) -> None:
    server.answers["www.example.com", A] = (
        0,
        [
            _record(CNAME, _name("web.example.com"), ttl=60),
            _record(A, bytes([192, 0, 2, 10]), name=_name("web.example.com")),
        ],
        [_record(NS, _name("ns1.example.com"), name=_name("example.com"))],
        [],
    )
    result = _service().lookup(" www.example.com ", "a", "127.0.0.1")

    assert result.success
    assert [(row["Type"], row["TTL"], row.get("IPAddress") or row.get("NameHost")) for row in result.payload] == [
        (CNAME, 60, "web.example.com"),
        (A, 300, "192.0.2.10"),
        (NS, 300, "ns1.example.com"),
    ]
    assert result.details.startswith("조회 대상: www.example.com\n레코드 타입: A\n사용 DNS 서버: 127.0.0.1\n")
    assert "[2] A\n이름: web.example.com\n값 : 192.0.2.10\nTTL: 300\n구간: Answer" in result.details
    assert "[3] NS" in result.details


def test_mail_server_name_may_point_back_into_the_message(server) -> None:
    server.answers["example.com", MX] = (0, [_record(MX, struct.pack("!H", 10) + b"\x04mail\xc0\x0c")], [], [])
    (row,) = _service().lookup("example.com", "MX", "127.0.0.1").payload
    assert (row["NameExchange"], row["Preference"]) == ("mail.example.com", 10)


def test_address_is_turned_around_for_ptr(server) -> None:
    server.answers["53.100.51.198.in-addr.arpa", PTR] = (0, [_record(PTR, _name("dns.example.net"))], [], [])
    (row,) = _service().lookup("198.51.100.53", "PTR", "127.0.0.1").payload
    assert row["NameHost"] == "dns.example.net"


def test_ipv6_and_international_names(server) -> None:
    server.answers["xn--9n2bp8q.example", AAAA] = (0, [_record(AAAA, bytes.fromhex("20010db8" + "0" * 23 + "1"))], [], [])
    korean_name = b"xn--9n2bp8q.example".decode("idna")
    (row,) = _service().lookup(korean_name, "AAAA", "127.0.0.1").payload
    assert row["IPAddress"] == "2001:db8::1"


def test_long_answer_is_fetched_over_tcp(server) -> None:
    server.cut_off = True
    server.answers["many.example.com", A] = (0, [_record(A, bytes([192, 0, 2, n])) for n in range(200)], [], [])
    result = _service().lookup("many.example.com", "A", "127.0.0.1")
    assert len(result.payload) == 200
    assert server.asked[-1] == ("many.example.com", A, "tcp")


def test_asks_again_when_a_packet_gets_lost(server) -> None:
    server.silent = 2
    server.answers["example.com", A] = (0, [_record(A, bytes([192, 0, 2, 1]))], [], [])
    assert _service().lookup("example.com", "A", "127.0.0.1").payload[0]["IPAddress"] == "192.0.2.1"


def test_no_record_of_that_kind_is_said_plainly(server) -> None:
    server.answers["example.com", CNAME] = (0, [], [_record(SOA, _name("ns1.example.com") * 2 + b"\0" * 20)], [])
    result = _service().lookup("example.com", "CNAME", "127.0.0.1")
    assert (result.success, result.message, result.payload) == (True, "조회 결과가 없습니다.", [])
    assert result.details == "example.com에 CNAME 레코드가 없습니다."


@pytest.mark.parametrize(
    ("code", "text"), [(3, r"이름이 없습니다\(NXDOMAIN\)"), (5, r"거부했습니다\(REFUSED\)"), (2, "SERVFAIL")]
)
def test_refusals_say_what_happened_without_a_second_try(server, code, text) -> None:
    server.answers["example.com", A] = (code, [], [], [])
    with pytest.raises(RuntimeError, match=text):
        _service().lookup("example.com", "A", "127.0.0.1")


def test_address_without_a_name_is_told_as_typed(server) -> None:
    with pytest.raises(RuntimeError, match="'198.51.100.53'에 등록된 이름이 없습니다"):
        _service().lookup("198.51.100.53", "PTR", "127.0.0.1")


def test_name_from_the_hosts_file_counts_as_an_answer(monkeypatch) -> None:
    row = {"Name": "fw.local", "Type": A, "TTL": 1200, "Section": 0, "IPAddress": "10.0.0.1"}
    monkeypatch.setattr(native_dns, "_ask_windows", lambda _name, _number: (0, [row]))
    result = _service().lookup("fw.local", "A")
    assert result.payload == [row]
    assert "구간: 이 PC에 있는 정보(hosts 파일 등)" in result.details
    assert "사용 DNS 서버: 기본 DNS" in result.details


def test_silent_server_is_named(server) -> None:
    server.silent = 99
    with pytest.raises(RuntimeError, match="DNS 서버 127.0.0.1에서 응답이 없습니다"):
        _service().lookup("example.com", "A", "127.0.0.1")


@pytest.mark.parametrize(
    ("query", "kind", "dns_server"),
    [
        ("example.com", "TXT", "127.0.0.1"),  # a type that is not read here
        ("192.0.2.1", "A", "127.0.0.1"),  # an address where a name belongs
        ("example.com", "A", "dns.example.com"),  # a server given by name
        ("intranet", "A", "127.0.0.1"),  # needs the search suffixes of Windows
    ],
)
def test_other_questions_go_to_powershell_as_before(server, query, kind, dns_server) -> None:
    powershell = PowerShell({"Name": query, "Type": 1, "TTL": 5, "IPAddress": "192.0.2.7", "Section": 1})
    result = _service(powershell).lookup(query, kind, dns_server)
    assert len(powershell.scripts) == 1
    assert "Resolve-DnsName" in powershell.scripts[0]
    assert "192.0.2.7" in result.details


def test_unreadable_answer_goes_to_powershell_too(server, monkeypatch) -> None:
    monkeypatch.setattr(native_dns, "_exchange", lambda *_args: b"\0\0\x81\x80\0\1\0\1\0\0\0\0" + b"\xc0\x0c" * 4)
    powershell = PowerShell({"Name": "example.com", "Type": 1, "IPAddress": "192.0.2.7", "Section": 1})
    assert "192.0.2.7" in _service(powershell).lookup("example.com", "A", "127.0.0.1").details


def test_typed_text_stays_text_in_powershell() -> None:
    powershell = PowerShell(error=RuntimeError("no"))
    service = _service(powershell)
    service.use_native_query = False
    with pytest.raises(RuntimeError, match="DNS 조회에 실패했습니다"):
        service.lookup("example.com; calc", "A", "8.8.8.8 | calc")
    assert powershell.scripts[1] == "nslookup '-type=A' 'example.com; calc' '8.8.8.8 | calc'"


@pytest.mark.skipif(os.name != "nt", reason="asks Windows itself")
def test_windows_answers_without_a_server() -> None:
    try:
        records = native_dns.query("localhost", "A")
    except (native_dns.NotHandled, native_dns.LookupFailed) as exc:
        pytest.skip(f"no answer for localhost here: {exc}")
    assert [row["IPAddress"] for row in records] == ["127.0.0.1"]
