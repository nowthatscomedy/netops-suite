"""DNS lookups without PowerShell, whose start alone takes about two seconds.

Without a server the question goes to Windows, so the hosts file, VPN rules and
search suffixes count as usual. With a server it is asked directly.
"""

from __future__ import annotations

import ctypes
import ipaddress
import secrets
import socket
import struct

RECORD_TYPES = {"A": 1, "CNAME": 5, "PTR": 12, "MX": 15, "AAAA": 28}
_NS = 2
_HOST_TYPES = {_NS, RECORD_TYPES["CNAME"], RECORD_TYPES["PTR"]}
# Windows puts what it knows itself, such as the hosts file, in section 0.
_KNOWN_HERE, _ANSWER = 0, 1
DNS_PORT = 53
_WAITING_SECONDS = (1.5, 2.5, 3.0)
_NO_SUCH_NAME = 3
_REFUSALS = {
    1: "질문을 이해하지 못했습니다(FORMERR)",
    2: "답을 얻지 못했습니다(SERVFAIL)",
    4: "이 종류의 조회를 지원하지 않습니다(NOTIMP)",
    5: "조회를 거부했습니다(REFUSED)",
}


class LookupFailed(RuntimeError):
    """A clear answer that says no; asking again another way would not help."""


class NotHandled(Exception):
    """A question that is better left to PowerShell."""


def query(name: str, record_type: str, server: str = "") -> list[dict[str, object]]:
    """Records with the same keys as Resolve-DnsName; empty if there are none."""
    number = RECORD_TYPES.get(record_type)
    if number is None:
        raise NotHandled(f"record type {record_type}")
    address = _ip_address(name)
    if address is not None:
        if record_type != "PTR":
            raise NotHandled("an address instead of a name")
        asked, name = name, address.reverse_pointer
    else:
        asked = name
    if server:
        if _ip_address(server) is None:
            raise NotHandled("a server given by name")
        if "." not in name.strip("."):
            raise NotHandled("a short name needs the search suffixes of Windows")
        code, records = _ask_server(server, name, number)
    else:
        code, records = _ask_windows(name, number)
    if code == _NO_SUCH_NAME:
        missing = "에 등록된 이름이" if record_type == "PTR" else " 이름이"
        raise LookupFailed(f"'{asked}'{missing} 없습니다(NXDOMAIN). 철자를 확인하세요.")
    if code:
        where = f"DNS 서버 {server}" if server else "기본 DNS 서버"
        reason = _REFUSALS.get(code, f"오류 코드 {code}를 보냈습니다")
        raise LookupFailed(f"{where}에서 {reason}. 다른 DNS 서버로 다시 확인해 보세요.")
    if not any(record["Section"] in (_KNOWN_HERE, _ANSWER) for record in records):
        return []
    return records


def _ip_address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


# ------------------------------------------------------------ asking a server


def _ask_server(server: str, name: str, number: int) -> tuple[int, list[dict[str, object]]]:
    identifier = secrets.randbits(16)
    try:
        labels = name.rstrip(".").encode("idna").split(b".")
    except UnicodeError as exc:
        raise LookupFailed(f"'{name}'은 올바른 도메인 이름이 아닙니다.") from exc
    question = b"".join(bytes([len(label)]) + label for label in labels) + b"\0" + struct.pack("!2H", number, 1)
    request = struct.pack("!6H", identifier, 0x0100, 1, 0, 0, 0) + question

    reply = _exchange(server, request, identifier)
    if reply[2] & 0x02:  # cut off, the whole answer only comes over TCP
        reply = _exchange_over_tcp(server, request)
    code = reply[3] & 0x0F
    return code, [] if code else _records(reply)


def _exchange(server: str, request: bytes, identifier: int) -> bytes:
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as connection:
        for seconds in _WAITING_SECONDS:
            connection.settimeout(seconds)
            try:
                connection.connect((server, DNS_PORT))
                connection.send(request)
                while True:
                    reply = connection.recv(65535)
                    if len(reply) >= 12 and reply[2] & 0x80 and reply[:2] == struct.pack("!H", identifier):
                        return reply
            except TimeoutError:
                continue
            except ConnectionError:
                break
            except OSError as exc:
                raise LookupFailed(f"DNS 서버 {server}에 연결하지 못했습니다. 네트워크 연결을 확인하세요. ({exc})") from exc
    raise LookupFailed(
        f"DNS 서버 {server}에서 응답이 없습니다. 서버 주소와 방화벽이 DNS(UDP 53)를 막지 않는지 확인하세요."
    )


def _exchange_over_tcp(server: str, request: bytes) -> bytes:
    with socket.create_connection((server, DNS_PORT), timeout=_WAITING_SECONDS[-1]) as connection:
        connection.sendall(struct.pack("!H", len(request)) + request)
        with connection.makefile("rb") as stream:
            (length,) = struct.unpack("!H", stream.read(2))
            return stream.read(length)


def _records(message: bytes) -> list[dict[str, object]]:
    questions, *counts = struct.unpack("!4H", message[4:12])
    offset = 12
    for _ in range(questions):
        _name, offset = _read_name(message, offset)
        offset += 4
    records: list[dict[str, object]] = []
    for section, count in enumerate(counts, start=_ANSWER):
        for _ in range(count):
            name, offset = _read_name(message, offset)
            number, _class, ttl, length = struct.unpack_from("!2HIH", message, offset)
            offset += 10
            record: dict[str, object] = {"Name": name, "Type": number, "TTL": ttl, "Section": section}
            if number == RECORD_TYPES["A"]:
                record["IPAddress"] = str(ipaddress.IPv4Address(message[offset:offset + 4]))
            elif number == RECORD_TYPES["AAAA"]:
                record["IPAddress"] = str(ipaddress.IPv6Address(message[offset:offset + 16]))
            elif number in _HOST_TYPES:
                record["NameHost"] = _read_name(message, offset)[0]
            elif number == RECORD_TYPES["MX"]:
                record["Preference"] = struct.unpack_from("!H", message, offset)[0]
                record["NameExchange"] = _read_name(message, offset + 2)[0]
            else:
                record = {}
            offset += length
            if record:
                records.append(record)
    return records


def _read_name(message: bytes, offset: int) -> tuple[str, int]:
    """The name at a place in the message, and where the text after it starts."""
    labels: list[str] = []
    end = 0
    for _ in range(256):  # a broken message could point at itself for ever
        length = message[offset]
        if length & 0xC0:
            end = end or offset + 2
            offset = struct.unpack_from("!H", message, offset)[0] & 0x3FFF
        elif length:
            labels.append(message[offset + 1:offset + 1 + length].decode("ascii", "backslashreplace"))
            offset += 1 + length
        else:
            return ".".join(labels) or ".", end or offset + 1
    raise ValueError("a name in the DNS answer does not end")


# ------------------------------------------------------------ asking Windows


class _RecordHead(ctypes.Structure):
    """DNS_RECORDW up to its data, whose length depends on the type."""

    _fields_ = [
        ("next", ctypes.c_void_p),
        ("name", ctypes.c_wchar_p),
        ("type", ctypes.c_uint16),
        ("data_length", ctypes.c_uint16),
        ("flags", ctypes.c_uint32),
        ("ttl", ctypes.c_uint32),
        ("reserved", ctypes.c_uint32),
    ]


_FREE_RECORD_LIST = 1
_STATUS_CODES = {9001: 1, 9002: 2, 9003: _NO_SUCH_NAME, 9004: 4, 9005: 5}
_NO_RECORDS = 9501
_TIMED_OUT = 1460


def _ask_windows(name: str, number: int) -> tuple[int, list[dict[str, object]]]:
    if not hasattr(ctypes, "WinDLL"):
        raise NotHandled("not Windows")
    library = ctypes.WinDLL("dnsapi")
    library.DnsQuery_W.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p,
    ]
    library.DnsQuery_W.restype = ctypes.c_long
    library.DnsFree.argtypes = [ctypes.c_void_p, ctypes.c_int]
    library.DnsFree.restype = None

    first = ctypes.c_void_p()
    status = library.DnsQuery_W(name, number, 0, None, ctypes.byref(first), None)
    try:
        if status in _STATUS_CODES:
            return _STATUS_CODES[status], []
        if status == _NO_RECORDS:
            return 0, []
        if status == _TIMED_OUT:
            raise LookupFailed("기본 DNS 서버에서 응답이 없습니다. 네트워크 연결과 DNS 서버 설정을 확인하세요.")
        if status:
            raise NotHandled(f"DnsQuery_W returned {status}")
        return 0, _windows_records(first.value)
    finally:
        if first.value:
            library.DnsFree(first, _FREE_RECORD_LIST)


def _windows_records(address: int | None) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    while address:
        head = _RecordHead.from_address(address)
        data = address + ctypes.sizeof(_RecordHead)
        record: dict[str, object] = {
            "Name": head.name, "Type": head.type, "TTL": head.ttl, "Section": head.flags & 0x3,
        }
        if head.type == RECORD_TYPES["A"]:
            record["IPAddress"] = str(ipaddress.IPv4Address(ctypes.string_at(data, 4)))
        elif head.type == RECORD_TYPES["AAAA"]:
            record["IPAddress"] = str(ipaddress.IPv6Address(ctypes.string_at(data, 16)))
        elif head.type in _HOST_TYPES:
            record["NameHost"] = ctypes.c_wchar_p.from_address(data).value
        elif head.type == RECORD_TYPES["MX"]:
            record["NameExchange"] = ctypes.c_wchar_p.from_address(data).value
            record["Preference"] = ctypes.c_uint16.from_address(data + ctypes.sizeof(ctypes.c_void_p)).value
        else:
            record = {}
        if record:
            records.append(record)
        address = head.next
    return records
