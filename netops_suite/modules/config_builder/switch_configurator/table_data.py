from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import DeviceRecord, Profile


@dataclass(slots=True)
class DeviceTable:
    path: Path | None
    headers: list[str]
    rows: list[dict[str, str]]


def load_device_table_from_path(path: str | Path) -> DeviceTable:
    path_obj = Path(path)
    suffix = path_obj.suffix.lower()
    if suffix == ".csv":
        headers, rows = _load_device_table_from_csv(path_obj)
    elif suffix == ".xlsx":
        headers, rows = _load_device_table_from_xlsx(path_obj)
    else:
        raise ValueError("지원하지 않는 장비 데이터 파일 형식입니다.")

    return DeviceTable(path=path_obj, headers=headers, rows=rows)


def save_device_table_to_path(
    path: str | Path,
    headers: list[str],
    rows: list[dict[str, Any]],
) -> None:
    path_obj = Path(path)
    normalized_headers = [str(header).strip() for header in headers if str(header).strip()]
    normalized_rows = [_normalize_table_row(row, normalized_headers) for row in rows]

    if path_obj.suffix.lower() == ".csv":
        _save_device_table_to_csv(path_obj, normalized_headers, normalized_rows)
        return
    if path_obj.suffix.lower() == ".xlsx":
        _save_device_table_to_xlsx(path_obj, normalized_headers, normalized_rows)
        return
    raise ValueError("지원하지 않는 장비 데이터 파일 형식입니다.")


def headers_for_profiles(
    existing_headers: list[str],
    profiles: dict[str, Profile],
) -> list[str]:
    headers = [str(header).strip() for header in existing_headers if str(header).strip()]
    seen = set(headers)
    if "profile_id" not in seen:
        headers.append("profile_id")
        seen.add("profile_id")
    for profile in profiles.values():
        for variable_name in profile.variables:
            if variable_name not in seen:
                headers.append(variable_name)
                seen.add(variable_name)
    return headers


def ensure_headers_for_profile(
    headers: list[str],
    profile: Profile | None,
) -> list[str]:
    normalized_headers = [str(header).strip() for header in headers if str(header).strip()]
    seen = set(normalized_headers)
    if "profile_id" not in seen:
        normalized_headers.append("profile_id")
        seen.add("profile_id")
    if profile:
        for variable_name in profile.variables:
            if variable_name not in seen:
                normalized_headers.append(variable_name)
                seen.add(variable_name)
    return normalized_headers


def make_blank_table_row(
    headers: list[str],
    profile: Profile | None = None,
) -> dict[str, str]:
    row = {header: "" for header in headers}
    if profile:
        row["profile_id"] = profile.id
        for variable_name in profile.variables:
            row.setdefault(variable_name, "")
    return row


def make_sample_table_row(
    headers: list[str],
    profile: Profile,
    index: int = 0,
) -> dict[str, str]:
    """Blank row filled with example values that pass the profile's types."""
    row = make_blank_table_row(headers, profile)
    if "device_id" in row:
        row["device_id"] = f"SW-{index + 1:02d}"
    for name, variable in profile.variables.items():
        row[name] = _sample_variable_value(name, variable.type, variable.default, index)
    return row


def _sample_variable_value(name: str, variable_type: str, default: Any, index: int) -> str:
    if default is not None and str(default).strip():
        return str(default).strip().lower() if isinstance(default, bool) else str(default)
    key = name.lower()
    if variable_type == "bool":
        return "true"
    if variable_type == "int":
        return str(100 + index * 10) if "vlan" in key else "1"
    if variable_type == "ipv4":
        if "mask" in key:
            return "255.255.255.0"
        if "gw" in key or "gateway" in key:
            return "192.0.2.1"
        return f"192.0.2.{11 + index}"
    if "secret" in key or "password" in key:
        return "CHANGE_ME_SECRET"
    if "host" in key or "name" in key:
        return f"SW-{index + 1:02d}"
    return f"sample-{index + 1}"


def build_records_from_table(headers: list[str], rows: list[dict[str, Any]]) -> list[DeviceRecord]:
    normalized_headers = [str(header).strip() for header in headers if str(header).strip()]
    records: list[DeviceRecord] = []
    for row_number, row in enumerate(rows, start=2):
        cleaned = _normalize_table_row(row, normalized_headers)
        if not any(value for key, value in cleaned.items() if key != "profile_id"):
            continue
        records.append(DeviceRecord(row_number=row_number, values=cleaned))
    return records


def _column_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _table_from_lines(lines: list[list[Any]]) -> tuple[list[str], list[dict[str, str]]]:
    """Headers and rows, each value under the header of its own column.

    The file is written back from this table, so a column with values is never
    left out: without a header, or with one that is already used, it gets a
    name of its own. An empty column without a header is dropped.
    """
    cells = [["" if value is None else str(value).strip() for value in line] for line in lines]
    first, body = (cells[0], cells[1:]) if cells else ([], [])
    if not any(first):
        return [], []
    columns: list[tuple[int, str]] = []
    names = {name for name in first if name}
    used: set[str] = set()
    for index in range(max(map(len, cells))):
        name = first[index] if index < len(first) else ""
        if not name or name in used:
            if not any(index < len(line) and line[index] for line in body):
                continue
            base = f"{name} (" if name else "제목 없음 ("
            letter = _column_letter(index)
            name = f"{base}{letter}열)"
            while name in names or name in used:
                name += "_"
        used.add(name)
        columns.append((index, name))
    rows = [
        {name: line[index] if index < len(line) else "" for index, name in columns}
        for line in body
    ]
    return [name for _index, name in columns], [row for row in rows if any(row.values())]


def _load_device_table_from_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        headers, rows = _table_from_lines([line for line in csv.reader(handle) if line])
    if not headers:
        raise ValueError("CSV 헤더를 찾을 수 없습니다.")
    return headers, rows


def _load_device_table_from_xlsx(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    from openpyxl import load_workbook  # only when an Excel file is opened

    workbook = load_workbook(path, data_only=False)
    sheet = workbook.active
    values = list(sheet.iter_rows(values_only=True))
    if not values:
        raise ValueError("엑셀 파일이 비어 있습니다.")
    headers, rows = _table_from_lines(values)
    if not headers:
        raise ValueError("엑셀 헤더를 찾을 수 없습니다.")
    return headers, rows


def _save_device_table_to_csv(
    path: Path,
    headers: list[str],
    rows: list[dict[str, str]],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({header: row.get(header, "") for header in headers})


def _save_device_table_to_xlsx(
    path: Path,
    headers: list[str],
    rows: list[dict[str, str]],
) -> None:
    from openpyxl import Workbook, load_workbook

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        workbook = load_workbook(path)
    else:
        workbook = Workbook()
    sheet = workbook.active
    if sheet.max_row:
        sheet.delete_rows(1, sheet.max_row)

    sheet.append(headers)
    for row in rows:
        sheet.append([row.get(header, "") for header in headers])
    workbook.save(path)


def _normalize_table_row(
    row: dict[str, Any],
    headers: list[str],
) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for header in headers:
        value = row.get(header, "")
        normalized[header] = "" if value is None else str(value).strip()
    return normalized
