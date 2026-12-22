from __future__ import annotations

import ipaddress
import logging
import math
from collections import Counter
from typing import Any

import pandas as pd

from core.custom_exceptions import ValidationError
from core.i18n import t
from core.jump_host import resolve_jump_columns
from core.legacy_ssh import LegacySSHError, validate_legacy_device, legacy_worker_command
from core.profile_resolver import normalize_profile_part, resolve_device_profile
from core.settings import REQUIRED_INPUT_COLUMNS, canonicalize_input_column_name
from vendors import INSPECTION_COMMANDS

logger = logging.getLogger(__name__)


def _validate_ip(ip: str) -> bool:
    try:
        ipaddress.ip_address(ip)
        return True
    except ValueError:
        return False


def _validate_port(port: object) -> bool:
    try:
        port_num = int(port)
        return 1 <= port_num <= 65535
    except (TypeError, ValueError):
        return False


def _validate_connection_type(connection_type: object) -> bool:
    return str(connection_type).strip().lower() in {"ssh", "telnet"}


def normalize_device_dataframe(
    df: pd.DataFrame,
    input_column_aliases: dict[str, str] | None = None,
) -> pd.DataFrame:
    normalized = df.copy()
    normalized_columns: list[str] = []
    for column in normalized.columns:
        canonical = canonicalize_input_column_name(column, input_column_aliases)
        normalized_columns.append(canonical or str(column).strip().lower())

    duplicated_columns = sorted(
        [name for name, count in Counter(normalized_columns).items() if count > 1],
    )
    if duplicated_columns:
        raise ValidationError(
            t(
                "validator.duplicate_columns",
                columns=", ".join(duplicated_columns),
            ),
        )

    normalized.columns = normalized_columns
    return normalized


def validate_device_info(device: dict[str, Any]) -> tuple[bool, str]:
    try:
        if validate_legacy_device(device):
            legacy_worker_command()
    except LegacySSHError as exc:
        return False, str(exc)
    for field in REQUIRED_INPUT_COLUMNS:
        if field not in device or pd.isna(device[field]):
            message = t(
                "validator.required_field_missing",
                field=field,
                ip=device.get("ip", "N/A"),
            )
            logger.error(message)
            return False, message

    ip = str(device["ip"]).strip()
    if not _validate_ip(ip):
        return False, t("validator.invalid_ip", ip=ip)

    connection_type = str(device["connection_type"]).strip()
    if not _validate_connection_type(connection_type):
        return False, t(
            "validator.invalid_connection_type",
            connection_type=connection_type,
            ip=ip,
        )

    port = device["port"]
    if not _validate_port(port):
        return False, t("validator.invalid_port", port=port, ip=ip)

    vendor = normalize_profile_part(device["vendor"])
    os_model = normalize_profile_part(device["os"])
    profile = resolve_device_profile(vendor, os_model, device.get("model", ""))

    if vendor not in INSPECTION_COMMANDS and not profile.model_matched:
        return False, t("validator.unsupported_vendor", vendor=vendor, ip=ip)
    if os_model not in INSPECTION_COMMANDS.get(vendor, {}) and not profile.model_matched:
        return False, t(
            "validator.unsupported_os",
            os_model=os_model,
            vendor=vendor,
            ip=ip,
        )

    if profile.model_requested and not profile.model_matched:
        logger.warning(
            "모델 전용 프로파일을 찾지 못해 벤더/OS 프로파일을 사용합니다: "
            "%s / %s / %s (IP: %s)",
            profile.vendor,
            profile.os_name,
            profile.model,
            ip,
        )

    return True, ""


def _credential_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        if math.isnan(value):
            return ""
        # A numeric column with a blank cell turns 1234 into 1234.0.
        if value.is_integer():
            return str(int(value))
    return str(value)


def validate_dataframe(
    df: pd.DataFrame,
    input_column_aliases: dict[str, str] | None = None,
) -> pd.DataFrame:
    if df.empty:
        raise ValidationError(t("validator.empty_excel"))

    normalized_df = normalize_device_dataframe(df, input_column_aliases)

    if "model" in normalized_df.columns:
        normalized_df["model"] = normalized_df["model"].fillna("").map(
            lambda value: str(value).strip()
        )

    # A blank password cell means the device has no password: some devices
    # (for example AxGate without a login password) open straight to the CLI.
    for column in (
        "username", "password", "enable_password", "jump_username", "jump_password", "jump_enable_password",
    ):
        if column in normalized_df.columns:
            normalized_df[column] = normalized_df[column].map(_credential_text)

    missing_columns = [col for col in REQUIRED_INPUT_COLUMNS if col not in normalized_df.columns]
    if missing_columns:
        raise ValidationError(
            t("validator.missing_columns", columns=", ".join(missing_columns)),
        )

    if normalized_df["ip"].duplicated().any():
        duplicated_ips = normalized_df[normalized_df["ip"].duplicated()]["ip"].astype(str).tolist()
        raise ValidationError(t("validator.duplicate_ips", ips=", ".join(duplicated_ips)))

    all_errors: list[str] = []
    if "jump_host" in normalized_df.columns:
        # Devices reached from a firewall/server CLI take the jump host's
        # account from its own row when the jump_* cells are blank.
        records = normalized_df.to_dict("records")
        all_errors.extend(resolve_jump_columns(records))
        normalized_df = pd.DataFrame(records, index=normalized_df.index)

    for _, device in normalized_df.iterrows():
        is_valid, error_message = validate_device_info(device.to_dict())
        if not is_valid:
            all_errors.append(error_message)

    if all_errors:
        raise ValidationError(
            t("validator.device_info_errors", errors="\n".join(all_errors)),
        )

    return normalized_df
