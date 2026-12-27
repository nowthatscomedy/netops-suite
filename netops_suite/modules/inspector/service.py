from __future__ import annotations

import codecs
import contextlib
import hashlib
import importlib.util
import logging
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any, Literal

import yaml

from netops_suite.core.yaml_files import load_yaml

from .backup_compare import BackupComparison, compare_run_backups


InspectorMode = Literal["inspection", "backup", "inspection_backup", "custom_commands"]
LOGGER = logging.getLogger("netops_suite.inspector")
_RUNTIME_MODULE_LOCK = RLock()
_RUNTIME_SOURCE_SIGNATURE: tuple[object, ...] | None = None
_MISSING_PROFILE_VALUE = object()
_PROFILE_RULE_SECTIONS = (
    "inspection_commands",
    "backup_commands",
    "parsing_rules",
    "connection_overrides",
    "handler_overrides",
    "profile_metadata",
)
_MODEL_PROFILE_SECTION = "model_profiles"


@dataclass(slots=True)
class InspectorRunRequest:
    inventory_path: str
    mode: InspectorMode = "inspection"
    inventory_password: str | None = None
    command_path: str | None = None
    commands: list[str] | None = None
    output_name: str = "inspection_results.xlsx"
    max_retries: int = 3
    timeout: int = 10
    max_workers: int = 10
    # SSH sessions one jump host may have at once; its devices are shared
    # among them. 1 runs them one after another over a single session.
    jump_sessions_per_host: int = 1
    # Run only the first N devices, to try a job before the whole list.
    device_limit: int | None = None
    # Run only these IPs, for example the devices that failed last time.
    only_ips: tuple[str, ...] | None = None
    # Account values typed in the app; they fill blank inventory cells only.
    # jump_command / jump_exit_command typed once in the app fill the blank
    # cells of the devices that have a jump_host.
    default_credentials: dict[str, str] | None = None
    # Per-device CLI handed over from the config builder, keyed by IP.
    commands_by_ip: dict[str, list[str]] | None = None
    # Rerun into an earlier run: reuse its timestamp so the result Excel,
    # backups and session logs land in the same files and folders, and keep
    # its rows for the devices that are not rerun.
    run_stamp: str | None = None
    merge_results: list[dict[str, Any]] | None = None


INVENTORY_CREDENTIAL_COLUMNS = ("username", "password", "enable_password")
# Commands for devices reached through a jump host; filled only on those rows.
# Jump host values typed once in the inspector screen; they fill the blank
# cells of rows that go through a jump host.
INVENTORY_JUMP_COLUMNS = (
    "jump_port",
    "jump_username",
    "jump_password",
    "jump_enable_password",
    "jump_command",
    "jump_exit_command",
)
# Taken as typed: a password may start or end with a space.
_UNSTRIPPED_JUMP_COLUMNS = frozenset({"jump_password", "jump_enable_password"})


@dataclass(slots=True)
class InspectorRunResult:
    mode: InspectorMode
    devices_total: int
    results_total: int
    result_excel: str | None
    backup_dir: str | None
    session_log_dir: str | None
    results: list[dict[str, Any]]
    run_stamp: str = ""
    # Devices actually contacted in this run; less than devices_total when
    # failed devices were rerun into an earlier result.
    devices_run: int | None = None
    # Each device's backup against its previous one, by IP. Worked out here,
    # in the worker thread: a hundred long configurations take a while.
    backup_comparisons: dict[str, BackupComparison] = field(default_factory=dict)


@dataclass(slots=True)
class ProfileTrialResult:
    """One device trial of a profile that may not be saved yet."""

    connection_type: str
    probe_mode: str = ""
    probe_summary: str = ""
    probe_details: str = ""
    outputs: list[dict[str, str]] = field(default_factory=list)
    error: str = ""
    session_log_dir: str | None = None

    @property
    def success(self) -> bool:
        return not self.error


@dataclass(frozen=True, slots=True)
class CustomCommandValidationSummary:
    command_count: int
    variable_names: tuple[str, ...]
    preview_device: str | None = None
    preview_commands: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeviceCommandValidationSummary:
    """Per-device CLI matched against an inventory."""

    matched_ips: tuple[str, ...]
    missing_ips: tuple[str, ...] = ()
    skipped_ips: tuple[str, ...] = ()
    preview_device: str | None = None
    preview_commands: tuple[str, ...] = ()

    @property
    def command_count(self) -> int:
        return len(self.preview_commands)

    @property
    def variable_names(self) -> tuple[str, ...]:
        return ()


class InspectorService:
    """GUI-friendly wrapper around the migrated netops-inspector runtime."""

    def __init__(
        self,
        runtime_dir: str | Path | None = None,
        work_dir: str | Path | None = None,
        user_data_dir: str | Path | None = None,
    ) -> None:
        package_root = Path(__file__).resolve().parents[1]
        self.runtime_dir = (
            Path(runtime_dir) if runtime_dir else package_root / "inspector_runtime"
        )
        self.work_dir = Path(work_dir) if work_dir else Path.cwd()
        self.user_data_dir = Path(user_data_dir) if user_data_dir else self.work_dir
        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        self.custom_parsers_dir.mkdir(parents=True, exist_ok=True)
        self.bundled_vendor_profiles_dir = (
            package_root / "inspector" / "vendor_profiles"
        )
        self.vendor_profiles_dir = self.user_data_dir / "vendor_profiles"

    @property
    def custom_rules_path(self) -> Path:
        return self.user_data_dir / "custom_rules.yaml"

    @property
    def custom_parsers_dir(self) -> Path:
        return self.user_data_dir / "custom_parsers"

    def supported_profiles(self) -> dict[str, list[str]]:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from vendors import INSPECTION_COMMANDS

            return {
                vendor: sorted(os_map.keys())
                for vendor, os_map in sorted(INSPECTION_COMMANDS.items())
            }

    def handler_connection_types(self, vendor: str, os_name: str) -> tuple[str, ...]:
        """Connection types that have a dedicated handler for vendor/OS."""
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from vendors.base import HANDLER_REGISTRY

            vendor_key = str(vendor or "").strip().lower()
            os_key = str(os_name or "").strip().lower()
            return tuple(
                sorted(
                    conn
                    for (handler_vendor, handler_os, conn) in HANDLER_REGISTRY
                    if handler_vendor == vendor_key and handler_os == os_key
                )
            )

    def supported_profile_definitions(self) -> list[dict[str, Any]]:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from vendors import (
                BACKUP_COMMANDS,
                CONNECTION_OVERRIDES,
                CUSTOM_PARSERS,
                HANDLER_OVERRIDES,
                INSPECTION_COMMANDS,
                MODEL_PROFILES,
                PARSING_RULES,
                is_custom_rule_pair,
            )
            from core.profile_resolver import resolve_device_profile

            profiles: list[dict[str, Any]] = []
            custom_parsers = sorted(CUSTOM_PARSERS.keys())
            for vendor, os_map in sorted(INSPECTION_COMMANDS.items()):
                for os_name, commands in sorted(os_map.items()):
                    command_list = list(commands or [])
                    parse_rules = PARSING_RULES.get(vendor, {}).get(os_name, {})
                    output_columns = self._collect_output_columns(parse_rules)
                    backup_command = BACKUP_COMMANDS.get(vendor, {}).get(os_name, "")
                    connection = CONNECTION_OVERRIDES.get(vendor, {}).get(os_name, {})
                    handler = HANDLER_OVERRIDES.get(vendor, {}).get(os_name, {})
                    profiles.append(
                        {
                            "vendor": vendor,
                            "model": "",
                            "os": os_name,
                            "os_version": "",
                            "key": f"{vendor}|{os_name}",
                            "command_count": len(command_list),
                            "commands": command_list,
                            "backup_command": backup_command,
                            "has_backup": bool(backup_command),
                            "parse_rule_count": len(parse_rules)
                            if isinstance(parse_rules, dict)
                            else 0,
                            "parsing_rules": parse_rules
                            if isinstance(parse_rules, dict)
                            else {},
                            "output_columns": output_columns,
                            "connection_overrides": dict(connection)
                            if isinstance(connection, dict)
                            else {},
                            "handler_overrides": dict(handler)
                            if isinstance(handler, dict)
                            else {},
                            "custom_parsers": custom_parsers,
                            "is_custom": is_custom_rule_pair(vendor, os_name),
                            "is_reference": False,
                            "display_name": f"{vendor} / {os_name}",
                            "source": "runtime",
                            "profile_scope": "base",
                        }
                    )
            for vendor, os_map in sorted(MODEL_PROFILES.items()):
                if not isinstance(os_map, dict):
                    continue
                for os_name, model_map in sorted(os_map.items()):
                    if not isinstance(model_map, dict):
                        continue
                    for model in sorted(model_map):
                        raw_profile = model_map.get(model, {})
                        if not isinstance(raw_profile, dict):
                            continue
                        resolved = resolve_device_profile(vendor, os_name, model)
                        output_columns = list(resolved.output_columns) or self._collect_output_columns(
                            resolved.parsing_rules
                        )
                        profiles.append(
                            {
                                "vendor": resolved.vendor,
                                "model": resolved.model,
                                "os": resolved.os_name,
                                "os_version": resolved.os_version,
                                "key": f"{resolved.vendor}|{resolved.os_name}|{resolved.model}",
                                "command_count": len(resolved.inspection_commands),
                                "commands": list(resolved.inspection_commands),
                                "backup_command": resolved.backup_command,
                                "has_backup": bool(resolved.backup_command),
                                "parse_rule_count": len(resolved.parsing_rules),
                                "parsing_rules": resolved.parsing_rules,
                                "output_columns": output_columns,
                                "connection_overrides": dict(
                                    raw_profile.get("connection_overrides", {})
                                ),
                                "handler_overrides": dict(
                                    raw_profile.get("handler_overrides", {})
                                ),
                                "effective_connection_overrides": (
                                    resolved.connection_overrides
                                ),
                                "effective_handler_overrides": (
                                    resolved.handler_overrides
                                ),
                                "custom_parsers": custom_parsers,
                                "is_custom": True,
                                "is_reference": False,
                                "display_name": (
                                    f"{resolved.vendor} / {resolved.os_name} / "
                                    f"{resolved.model} (모델 전용)"
                                ),
                                "source": "model_profiles",
                                "profile_scope": "model",
                            }
                        )
            existing_keys = {str(profile["key"]) for profile in profiles}
            profiles.extend(
                self._load_reference_profile_files(existing_keys, custom_parsers)
            )
            return profiles

    def build_vendor_profile_yaml(self, vendor: str, os_name: str) -> str:
        vendor_key = self._normalize_key(vendor)
        os_key = self._normalize_key(os_name)
        if not vendor_key or not os_key:
            raise ValueError("벤더와 OS 이름이 필요합니다.")

        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from vendors import (
                BACKUP_COMMANDS,
                CONNECTION_OVERRIDES,
                HANDLER_OVERRIDES,
                INSPECTION_COMMANDS,
                PARSING_RULES,
            )

            document = {
                "inspection_commands": {
                    vendor_key: {
                        os_key: list(
                            INSPECTION_COMMANDS.get(vendor_key, {}).get(os_key, [])
                        )
                    }
                },
                "backup_commands": {
                    vendor_key: {
                        os_key: BACKUP_COMMANDS.get(vendor_key, {}).get(os_key, "")
                    }
                },
                "parsing_rules": {
                    vendor_key: {
                        os_key: PARSING_RULES.get(vendor_key, {}).get(os_key, {})
                    }
                },
                "connection_overrides": {
                    vendor_key: {
                        os_key: CONNECTION_OVERRIDES.get(vendor_key, {}).get(os_key, {})
                    }
                },
                "handler_overrides": {
                    vendor_key: {
                        os_key: HANDLER_OVERRIDES.get(vendor_key, {}).get(os_key, {})
                    }
                },
            }
        return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)

    def ensure_vendor_profile_files(self) -> int:
        self.vendor_profiles_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        for profile in self.supported_profile_definitions():
            if profile.get("profile_scope") == "model":
                continue
            vendor = profile["vendor"]
            os_name = profile["os"]
            path = (
                self.vendor_profiles_dir
                / f"{self._safe_file_part(vendor)}__{self._safe_file_part(os_name)}.yaml"
            )
            path.write_text(
                self.build_vendor_profile_yaml(vendor, os_name), encoding="utf-8"
            )
            count += 1
        return count

    def load_custom_rules_text(self) -> str:
        if self.custom_rules_path.exists():
            return self.custom_rules_path.read_text(encoding="utf-8")
        example = self.runtime_dir / "custom_rules.example.yaml"
        if example.exists():
            return example.read_text(encoding="utf-8")
        return ""

    def save_custom_rules_text(self, text: str) -> Path:
        return self._save_custom_rules(self._load_custom_rules_document(text))

    def _save_custom_rules(self, data: dict[str, Any]) -> Path:
        normalized_text = yaml.safe_dump(
            data, sort_keys=False, allow_unicode=True
        )
        self.user_data_dir.mkdir(parents=True, exist_ok=True)
        self._backup_custom_rules_file()
        self._atomic_write_text(self.custom_rules_path, normalized_text)
        self.reload_runtime_modules()
        return self.custom_rules_path

    def merge_custom_profile_rules_text(self, text: str) -> Path:
        """Replace only the profiles included in *text*, preserving all others."""

        incoming = self._load_custom_rules_document(text)
        targets = self._profile_keys(incoming.get("inspection_commands"))
        model_targets = self._model_profile_keys(incoming.get(_MODEL_PROFILE_SECTION))
        if targets and model_targets:
            raise ValueError("한 번에 공통 프로파일과 모델 전용 프로파일을 함께 저장할 수 없습니다.")
        if model_targets:
            return self._merge_model_profile_document(incoming, model_targets)
        if not targets:
            raise ValueError(
                "저장할 inspection_commands의 벤더와 OS 프로파일이 필요합니다."
            )

        existing: dict[str, Any] = {}
        if self.custom_rules_path.is_file():
            existing = self._load_custom_rules_document(
                self.custom_rules_path.read_text(encoding="utf-8")
            )
        merged = dict(existing)

        for section_name in _PROFILE_RULE_SECTIONS:
            current_section = self._mapping_copy(merged.get(section_name))
            incoming_section = self._mapping_copy(incoming.get(section_name))
            for vendor_key, os_key in targets:
                vendor_map: dict[str, Any] = {}
                for existing_vendor in list(current_section):
                    if self._normalize_key(existing_vendor) != vendor_key:
                        continue
                    vendor_map.update(
                        self._mapping_copy(current_section.pop(existing_vendor))
                    )
                for existing_os in list(vendor_map):
                    if self._normalize_key(existing_os) == os_key:
                        vendor_map.pop(existing_os)

                incoming_value = self._profile_section_value(
                    incoming_section, vendor_key, os_key
                )
                if incoming_value is not _MISSING_PROFILE_VALUE:
                    vendor_map[os_key] = incoming_value
                if vendor_map:
                    current_section[vendor_key] = vendor_map
            if current_section:
                merged[section_name] = current_section
            else:
                merged.pop(section_name, None)

        for key, value in incoming.items():
            if key not in _PROFILE_RULE_SECTIONS:
                merged[key] = value
        return self._save_custom_rules(merged)

    def custom_profile_exists(
        self, vendor: str, os_name: str, model: str | None = None
    ) -> bool:
        vendor_key = self._normalize_key(vendor)
        os_key = self._normalize_key(os_name)
        if not vendor_key or not os_key or not self.custom_rules_path.is_file():
            return False
        try:
            data = self._load_custom_rules_document(
                self.custom_rules_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError, yaml.YAMLError):
            return False
        if model is not None:
            model_key = self._normalize_key(model)
            return (vendor_key, os_key, model_key) in self._model_profile_keys(
                data.get(_MODEL_PROFILE_SECTION)
            )
        return (vendor_key, os_key) in self._profile_keys(data.get("inspection_commands"))

    def _merge_model_profile_document(
        self,
        incoming: dict[str, Any],
        targets: set[tuple[str, str, str]],
    ) -> Path:
        existing: dict[str, Any] = {}
        if self.custom_rules_path.is_file():
            existing = self._load_custom_rules_document(
                self.custom_rules_path.read_text(encoding="utf-8")
            )
        merged = dict(existing)
        current = self._mapping_copy(merged.get(_MODEL_PROFILE_SECTION))
        incoming_section = self._mapping_copy(incoming.get(_MODEL_PROFILE_SECTION))

        for vendor_key, os_key, model_key in targets:
            vendor_map: dict[str, Any] = {}
            for existing_vendor in list(current):
                if self._normalize_key(existing_vendor) == vendor_key:
                    vendor_map.update(self._mapping_copy(current.pop(existing_vendor)))

            os_map: dict[str, Any] = {}
            for existing_os in list(vendor_map):
                if self._normalize_key(existing_os) == os_key:
                    os_map.update(self._mapping_copy(vendor_map.pop(existing_os)))
            for existing_model in list(os_map):
                if self._normalize_key(existing_model) == model_key:
                    os_map.pop(existing_model)

            incoming_value = self._model_profile_section_value(
                incoming_section, vendor_key, os_key, model_key
            )
            if incoming_value is not _MISSING_PROFILE_VALUE:
                os_map[model_key] = incoming_value
            if os_map:
                vendor_map[os_key] = os_map
            if vendor_map:
                current[vendor_key] = vendor_map

        if current:
            merged[_MODEL_PROFILE_SECTION] = current
        else:
            merged.pop(_MODEL_PROFILE_SECTION, None)
        for key, value in incoming.items():
            if key != _MODEL_PROFILE_SECTION:
                merged[key] = value
        return self._save_custom_rules(merged)

    @staticmethod
    def _load_custom_rules_document(text: str) -> dict[str, Any]:
        data = load_yaml(text) or {}
        if not isinstance(data, dict):
            raise ValueError("custom_rules YAML 최상위 구조는 object여야 합니다.")
        return data

    @staticmethod
    def _mapping_copy(value: object) -> dict[str, Any]:
        return dict(value) if isinstance(value, dict) else {}

    @classmethod
    def _profile_keys(cls, section: object) -> set[tuple[str, str]]:
        keys: set[tuple[str, str]] = set()
        for vendor_key, os_map in cls._mapping_copy(section).items():
            if not isinstance(os_map, dict):
                continue
            vendor = cls._normalize_key(vendor_key)
            keys.update(
                (vendor, cls._normalize_key(os_key))
                for os_key in os_map
                if vendor and cls._normalize_key(os_key)
            )
        return keys

    @classmethod
    def _model_profile_keys(
        cls, section: object
    ) -> set[tuple[str, str, str]]:
        keys: set[tuple[str, str, str]] = set()
        for vendor_value, os_map in cls._mapping_copy(section).items():
            vendor = cls._normalize_key(vendor_value)
            if not vendor or not isinstance(os_map, dict):
                continue
            for os_value, model_map in os_map.items():
                os_name = cls._normalize_key(os_value)
                if not os_name or not isinstance(model_map, dict):
                    continue
                keys.update(
                    (vendor, os_name, cls._normalize_key(model_value))
                    for model_value in model_map
                    if cls._normalize_key(model_value)
                )
        return keys

    @classmethod
    def _profile_section_value(
        cls, section: object, vendor: str, os_name: str
    ) -> object:
        for vendor_key, os_map in cls._mapping_copy(section).items():
            if cls._normalize_key(vendor_key) != vendor or not isinstance(os_map, dict):
                continue
            for os_key, value in os_map.items():
                if cls._normalize_key(os_key) == os_name:
                    return value
        return _MISSING_PROFILE_VALUE

    @classmethod
    def _model_profile_section_value(
        cls,
        section: object,
        vendor: str,
        os_name: str,
        model: str,
    ) -> object:
        for vendor_value, os_map in cls._mapping_copy(section).items():
            if cls._normalize_key(vendor_value) != vendor or not isinstance(os_map, dict):
                continue
            for os_value, model_map in os_map.items():
                if cls._normalize_key(os_value) != os_name or not isinstance(model_map, dict):
                    continue
                for model_value, profile in model_map.items():
                    if cls._normalize_key(model_value) == model:
                        return profile
        return _MISSING_PROFILE_VALUE

    def _backup_custom_rules_file(self) -> Path | None:
        source = self.custom_rules_path
        if not source.is_file():
            return None
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup = source.with_name(f"{source.stem}.backup-{stamp}{source.suffix}")
        suffix = 1
        while backup.exists():
            backup = source.with_name(
                f"{source.stem}.backup-{stamp}-{suffix:02d}{source.suffix}"
            )
            suffix += 1
        shutil.copy2(source, backup)
        return backup

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_path, path)
        except Exception:
            with contextlib.suppress(OSError):
                temporary_path.unlink()
            raise

    def build_simple_custom_rules_yaml(
        self,
        *,
        vendor: str,
        os_name: str,
        inspection_commands: list[str],
        backup_command: str = "",
        default_device_type: str = "",
        telnet_device_type: str = "",
        parser_rows: list[dict[str, Any]] | None = None,
        handler_overrides: dict[str, Any] | None = None,
        model: str = "",
        os_version: str = "",
        output_columns: list[str] | None = None,
        parsing_rules: dict[str, Any] | None = None,
        model_specific: bool = False,
    ) -> str:
        vendor_key = self._normalize_key(vendor)
        os_key = self._normalize_key(os_name)
        if not vendor_key or not os_key:
            raise ValueError("벤더와 OS 이름이 필요합니다.")
        cleaned_commands = [
            command.strip() for command in inspection_commands if command.strip()
        ]
        if not cleaned_commands:
            raise ValueError("점검 명령을 하나 이상 입력하세요.")

        connection_override: dict[str, str] = {}
        if default_device_type.strip():
            connection_override["default"] = default_device_type.strip()
            connection_override["ssh"] = default_device_type.strip()
        if telnet_device_type.strip():
            connection_override["telnet"] = telnet_device_type.strip()

        rule_map = (
            parsing_rules
            if isinstance(parsing_rules, dict)
            else self._build_parsing_rules_from_rows(parser_rows or [])
        )
        cleaned_handler = {
            key: value
            for key, value in (handler_overrides or {}).items()
            if value not in ("", None)
        }
        model_handler = {
            key: value
            for key, value in (handler_overrides or {}).items()
            if value is not None
        }
        if connection_override:
            model_handler.setdefault("handler_type", "netmiko")
            cleaned_handler.setdefault("handler_type", "netmiko")
        cleaned_columns = [
            str(column).strip()
            for column in (output_columns or [])
            if str(column).strip()
        ]

        if model_specific:
            model_key = self._normalize_key(model)
            if not model_key:
                raise ValueError("모델 전용 프로파일에는 장비 모델이 필요합니다.")
            document = {
                _MODEL_PROFILE_SECTION: {
                    vendor_key: {
                        os_key: {
                            model_key: {
                                "os_version": os_version.strip(),
                                "inspection_commands": cleaned_commands,
                                "backup_command": backup_command.strip(),
                                "parsing_rules": rule_map,
                                "connection_overrides": connection_override,
                                "handler_overrides": model_handler,
                                "output_columns": cleaned_columns,
                            }
                        }
                    }
                }
            }
            return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)

        document: dict[str, Any] = {
            "inspection_commands": {vendor_key: {os_key: cleaned_commands}}
        }
        if backup_command.strip():
            document["backup_commands"] = {vendor_key: {os_key: backup_command.strip()}}
        if connection_override:
            document["connection_overrides"] = {
                vendor_key: {os_key: connection_override}
            }
        if rule_map:
            document["parsing_rules"] = {vendor_key: {os_key: rule_map}}
        if cleaned_handler:
            document["handler_overrides"] = {vendor_key: {os_key: cleaned_handler}}

        metadata = {
            key: value
            for key, value in {
                "model": model.strip(),
                "os_version": os_version.strip(),
            }.items()
            if value
        }
        if cleaned_columns:
            metadata["output_columns"] = cleaned_columns
        if metadata:
            document["profile_metadata"] = {vendor_key: {os_key: metadata}}

        return yaml.safe_dump(document, sort_keys=False, allow_unicode=True)

    def reload_runtime_modules(self) -> None:
        global _RUNTIME_SOURCE_SIGNATURE
        with _RUNTIME_MODULE_LOCK:
            self._drop_runtime_modules()
            _RUNTIME_SOURCE_SIGNATURE = self._runtime_source_signature()

    @staticmethod
    def _drop_runtime_modules() -> None:
        for module_name in list(sys.modules):
            if module_name in {"core", "vendors"} or module_name.startswith(
                ("core.", "vendors.")
            ):
                sys.modules.pop(module_name, None)

    def _ensure_runtime_modules_current(self) -> None:
        global _RUNTIME_SOURCE_SIGNATURE
        signature = self._runtime_source_signature()
        with _RUNTIME_MODULE_LOCK:
            if signature == _RUNTIME_SOURCE_SIGNATURE:
                return
            self._drop_runtime_modules()
            _RUNTIME_SOURCE_SIGNATURE = signature

    def _runtime_source_signature(self) -> tuple[object, ...]:
        source_files = [
            self.custom_rules_path,
            self.user_data_dir / "custom_rules.json",
            *sorted(
                self.custom_parsers_dir.glob("*.py"),
                key=lambda path: path.name.casefold(),
            ),
        ]
        signatures: list[tuple[str, int, str]] = []
        for path in source_files:
            if not path.is_file():
                continue
            try:
                payload = path.read_bytes()
            except OSError as exc:
                signatures.append((str(path.resolve(strict=False)), -1, repr(exc)))
                continue
            signatures.append(
                (
                    str(path.resolve(strict=False)),
                    len(payload),
                    hashlib.sha256(payload).hexdigest(),
                )
            )
        return (
            str(self.runtime_dir.resolve(strict=False)),
            str(self.user_data_dir.resolve(strict=False)),
            *signatures,
        )

    def load_inventory(
        self,
        path: str,
        password: str | None = None,
        default_credentials: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from core.file_handler import read_excel_file
            from core.validator import normalize_device_dataframe, validate_dataframe

            df = read_excel_file(path, password)
            if default_credentials:
                df = self._fill_default_credentials(
                    normalize_device_dataframe(df), default_credentials
                )
            validated = validate_dataframe(df)
            return validated.to_dict("records")

    def load_inventory_rows(
        self,
        path: str,
        password: str | None = None,
        default_credentials: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Read inventory rows without validating vendor/OS or addresses.

        The inventory editor and the profile trial use this, because a list
        for a device that has no profile yet must still open.
        """
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from core.file_handler import read_excel_file
            from core.validator import normalize_device_dataframe

            df = normalize_device_dataframe(read_excel_file(path, password))
            if default_credentials:
                df = self._fill_default_credentials(df, default_credentials)
            rows: list[dict[str, Any]] = []
            for record in df.to_dict("records"):
                rows.append(
                    {
                        str(key): self._cell_text(value)
                        for key, value in record.items()
                        if str(key)
                    }
                )
            return rows

    @staticmethod
    def _cell_text(value: object) -> str:
        if value is None:
            return ""
        if isinstance(value, float):
            if value != value:  # NaN
                return ""
            if value.is_integer():
                return str(int(value))
        text = str(value).strip()
        return "" if text.casefold() in {"nan", "nat", "none"} else text

    @classmethod
    def _fill_default_credentials(cls, df, defaults: dict[str, str]):
        """Put app-entered values into blank inventory cells only.

        Account values go to every row. A jump host IP typed in the app goes
        to every row whose jump_host is blank, except the jump host's own
        row. The other jump values then go only to the rows that name a
        jump_host, so devices connected directly stay as they are.
        """
        filled = df.copy()
        for column in INVENTORY_CREDENTIAL_COLUMNS:
            value = str(defaults.get(column) or "")
            if not value:
                continue
            if column not in filled.columns:
                filled[column] = value
                continue
            series = filled[column].astype(object)
            blank = series.map(lambda cell: cls._cell_text(cell) == "")
            filled[column] = series.where(~blank, value)
        jump_host = str(defaults.get("jump_host") or "").strip()
        if jump_host:
            if "jump_host" not in filled.columns:
                filled["jump_host"] = ""
            series = filled["jump_host"].astype(object)
            blank = series.map(lambda cell: cls._cell_text(cell) == "")
            # The jump host's own row is connected directly.
            ips = filled["ip"] if "ip" in filled.columns else series
            own_row = ips.map(lambda cell: cls._cell_text(cell) == jump_host)
            filled["jump_host"] = series.where(~(blank & ~own_row), jump_host)
        if "jump_host" in filled.columns:
            jumped = filled["jump_host"].map(lambda cell: cls._cell_text(cell) != "")
            for column in INVENTORY_JUMP_COLUMNS:
                value = str(defaults.get(column) or "")
                if column not in _UNSTRIPPED_JUMP_COLUMNS:
                    value = value.strip()
                if not value:
                    continue
                if column not in filled.columns:
                    filled[column] = ""
                series = filled[column].astype(object)
                blank = series.map(lambda cell: cls._cell_text(cell) == "")
                filled[column] = series.where(~(blank & jumped), value)
        return filled

    def unsupported_inventory_profiles(
        self, rows: list[dict[str, Any]]
    ) -> list[tuple[str, str]]:
        """Vendor/OS pairs in the rows that no profile covers yet."""
        self._ensure_runtime_modules_current()
        pairs: list[tuple[str, str]] = []
        with self._runtime_import_path():
            from core.profile_resolver import (
                normalize_profile_part,
                resolve_device_profile,
            )
            from vendors import INSPECTION_COMMANDS

            for row in rows:
                vendor = normalize_profile_part(row.get("vendor", ""))
                os_name = normalize_profile_part(row.get("os", ""))
                if not vendor or not os_name:
                    continue
                profile = resolve_device_profile(vendor, os_name, row.get("model", ""))
                supported = os_name in INSPECTION_COMMANDS.get(vendor, {})
                if supported or profile.model_matched:
                    continue
                if (vendor, os_name) not in pairs:
                    pairs.append((vendor, os_name))
        return pairs

    def connection_problem(self, device: dict[str, Any]) -> Any | None:
        """Why a device cannot be reached with its connection type, if so.

        The answer has a ``reason``, a ``remedy`` and the ``other`` type that
        works. A device type without a profile yet is not judged.
        """
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from core.connection_choice import find_connection_problem
            from core.profile_resolver import resolve_device_profile
            from vendors import INSPECTION_COMMANDS

            profile = resolve_device_profile(
                device.get("vendor", ""), device.get("os", ""), device.get("model", "")
            )
            if not profile.model_matched and profile.os_name not in INSPECTION_COMMANDS.get(profile.vendor, {}):
                return None
            return find_connection_problem(device, profile)

    def inventory_profile_warnings(
        self, devices: list[dict[str, Any]]
    ) -> tuple[str, ...]:
        """Return deterministic warnings for requested models without a match."""

        self._ensure_runtime_modules_current()
        warnings: list[str] = []
        seen: set[tuple[str, str, str]] = set()
        with self._runtime_import_path():
            from core.profile_resolver import resolve_device_profile

            for device in devices:
                profile = resolve_device_profile(
                    device.get("vendor", ""),
                    device.get("os", ""),
                    device.get("model", ""),
                )
                key = (profile.vendor, profile.os_name, profile.model)
                if (
                    not profile.model_requested
                    or profile.model_matched
                    or key in seen
                ):
                    continue
                seen.add(key)
                warnings.append(
                    f"{profile.vendor} / {profile.os_name} / {profile.model}: "
                    "모델 전용 프로파일이 없어 벤더/OS 프로파일을 사용합니다."
                )
        return tuple(warnings)

    def read_command_file(self, path: str) -> list[str]:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from core.file_handler import read_command_file

            return read_command_file(path)

    def validate_custom_commands(
        self,
        commands: list[str],
        devices: list[dict[str, Any]],
    ) -> CustomCommandValidationSummary:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from core.command_patterns import prepare_custom_commands

            prepared = prepare_custom_commands(commands, devices)
        preview_device, preview_commands = next(
            iter(prepared.commands_by_device.items()), (None, [])
        )
        return CustomCommandValidationSummary(
            command_count=prepared.command_count,
            variable_names=prepared.variable_names,
            preview_device=preview_device,
            preview_commands=tuple(preview_commands),
        )

    def inspect_command_patterns(
        self,
        commands: list[str],
    ) -> CustomCommandValidationSummary:
        """Check command syntax and variables without an inventory."""
        return self.validate_custom_commands(commands, [])

    def validate_custom_command_file(
        self,
        path: str,
        devices: list[dict[str, Any]],
    ) -> CustomCommandValidationSummary:
        return self.validate_custom_commands(self.read_command_file(path), devices)

    @staticmethod
    def clean_device_commands(lines: list[str]) -> list[str]:
        """Drop blank lines and '!' separator lines from a rendered CLI."""
        cleaned: list[str] = []
        for line in lines:
            text = str(line).rstrip()
            if not text.strip() or set(text.strip()) == {"!"}:
                continue
            cleaned.append(text)
        return cleaned

    def validate_device_commands(
        self,
        commands_by_ip: dict[str, list[str]],
        devices: list[dict[str, Any]],
    ) -> DeviceCommandValidationSummary:
        """Match per-device CLI to inventory rows by IP."""
        normalized = {
            str(ip).strip(): self.clean_device_commands(lines)
            for ip, lines in commands_by_ip.items()
            if str(ip).strip()
        }
        inventory_ips = [str(device.get("ip", "")).strip() for device in devices]
        matched = [ip for ip in inventory_ips if normalized.get(ip)]
        if not matched:
            raise ValueError(
                "장비 목록에 설정 명령 만들기에서 받은 장비 IP가 하나도 없습니다. "
                "같은 IP가 들어 있는 장비 목록을 선택하세요."
            )
        missing = [ip for ip in normalized if ip not in inventory_ips]
        skipped = [ip for ip in inventory_ips if ip not in normalized]
        preview_ip = matched[0]
        return DeviceCommandValidationSummary(
            matched_ips=tuple(matched),
            missing_ips=tuple(missing),
            skipped_ips=tuple(skipped),
            preview_device=preview_ip,
            preview_commands=tuple(normalized[preview_ip]),
        )

    def probe_ssh_device(self, host: str, port: int = 22, timeout: float = 5.0):
        """Read the algorithms an SSH server offers, without logging in."""
        with self._runtime_import_path():
            from core.ssh_diagnostics import probe_ssh

            return probe_ssh(host, port, timeout)

    def run_profile_trial(
        self,
        device: dict[str, Any],
        *,
        commands: list[str],
        ssh_device_type: str = "",
        telnet_device_type: str = "",
        timeout: int = 15,
        progress_callback: Any | None = None,
        cancel_event: Event | None = None,
    ) -> ProfileTrialResult:
        """Log in to one device and run a draft profile's commands once.

        Connection selection mirrors what the profile does once saved, so a
        passing trial means the saved profile reaches the device the same way.
        """

        def emit(message: str) -> None:
            if progress_callback is None:
                return
            event = {"type": "progress", "message": message}
            if hasattr(progress_callback, "emit"):
                progress_callback.emit(event)
            else:
                progress_callback(event)

        cleaned = [command.strip() for command in commands if command.strip()]
        if not cleaned:
            raise ValueError("시험할 명령이 없습니다. 점검 명령을 먼저 입력하세요.")
        connection_type = str(device.get("connection_type") or "ssh").strip().lower()
        target = {
            "ip": str(device.get("ip", "")).strip(),
            "port": int(device.get("port") or (23 if connection_type == "telnet" else 22)),
            "vendor": str(device.get("vendor", "")).strip(),
            "os": str(device.get("os", "")).strip(),
            "model": str(device.get("model", "") or "").strip(),
            "username": str(device.get("username", "") or ""),
            "password": str(device.get("password", "") or ""),
            "enable_password": str(device.get("enable_password", "") or ""),
            "connection_type": connection_type,
            "device_index": 1,
        }
        if not target["ip"]:
            raise ValueError("시험할 장비 IP를 입력하세요.")
        if not target["vendor"] or not target["os"]:
            raise ValueError("장비 정보 탭에서 벤더와 OS를 먼저 입력하세요.")

        self._raise_if_cancelled(cancel_event)
        self._ensure_runtime_modules_current()
        result = ProfileTrialResult(connection_type=connection_type)
        with self._runtime_import_path(), self._working_directory():
            from core.inspector import NetworkInspector
            from core.profile_resolver import (
                ResolvedDeviceProfile,
                normalize_profile_part,
            )
            from core.ssh_compat import remember_legacy_endpoint
            from core.ssh_diagnostics import SSHProbeError, probe_ssh, with_action_hint

            if connection_type == "ssh":
                emit(f"{target['ip']}:{target['port']} SSH 방식 확인 중")
                try:
                    probe = probe_ssh(target["ip"], target["port"], min(timeout, 10))
                except SSHProbeError as exc:
                    result.probe_summary = str(exc)
                else:
                    result.probe_mode = probe.mode
                    result.probe_summary = probe.summary()
                    result.probe_details = probe.details()
                    if probe.mode == "legacy":
                        remember_legacy_endpoint(target)

            overrides: dict[str, str] = {}
            if ssh_device_type.strip():
                overrides["default"] = overrides["ssh"] = ssh_device_type.strip()
            if telnet_device_type.strip():
                overrides["telnet"] = telnet_device_type.strip()
            trial_profile = ResolvedDeviceProfile(
                vendor=normalize_profile_part(target["vendor"]),
                os_name=normalize_profile_part(target["os"]),
                model=normalize_profile_part(target["model"]),
                inspection_commands=tuple(cleaned),
                backup_command="",
                parsing_rules={},
                connection_overrides=overrides,
                handler_overrides={"handler_type": "netmiko"} if overrides else {},
            )
            inspector = NetworkInspector(
                "profile_trial.xlsx",
                inspection_only=True,
                max_retries=1,
                timeout=timeout,
                max_workers=1,
                status_callback=lambda event: emit(str(event.get("message", ""))),
                cancel_event=cancel_event,
            )
            inspector.trial_profile = trial_profile
            inspector.keep_command_outputs = True
            emit(f"{target['ip']}에 로그인해 명령 {len(cleaned)}개 실행 중")
            session_log = Path(inspector.session_log_dir) / (
                f"{target['ip']}_{target['vendor']}_{target['os']}_profile_test.log"
            )
            stop_tail = Event()
            tail = Thread(
                target=self._tail_session_log,
                args=(session_log, stop_tail, progress_callback),
                name="ProfileTrialSessionTail",
                daemon=True,
            )
            tail.start()
            try:
                _device, outcome = inspector._connect_to_device(
                    target,
                    inspection_mode=False,
                    backup_mode=False,
                    session_log_suffix="profile_test",
                    custom_commands=cleaned,
                )
            finally:
                stop_tail.set()
                tail.join(timeout=5)
            session_dir = Path(inspector.session_log_dir)
            if session_dir.is_dir():
                result.session_log_dir = str(session_dir.resolve())
            if "error" in outcome:
                result.error = with_action_hint(str(outcome["error"]))
            else:
                result.outputs = [
                    {"command": item["command"], "output": item.get("output", "")}
                    for item in outcome.get("command_outputs", [])
                ]
        return result

    @staticmethod
    def _tail_session_log(
        path: Path, stop: Event, progress_callback: Any | None
    ) -> None:
        """Stream what the session log records, so the CLI shows up live."""
        if progress_callback is None:
            return
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        position = 0
        while True:
            finished = stop.wait(0.25)
            data = b""
            try:
                with path.open("rb") as stream:
                    stream.seek(0, os.SEEK_END)
                    if stream.tell() < position:
                        # Netmiko reopens the log in write mode after connecting.
                        position = 0
                    stream.seek(position)
                    data = stream.read()
                    position += len(data)
            except OSError:
                pass
            text = decoder.decode(data, final=finished)
            if text:
                event = {"type": "session", "text": text}
                if hasattr(progress_callback, "emit"):
                    progress_callback.emit(event)
                else:
                    progress_callback(event)
            if finished:
                return

    def run(
        self,
        request: InspectorRunRequest,
        progress_callback: Any | None = None,
        cancel_event: Event | None = None,
    ) -> InspectorRunResult:
        def emit(event: dict[str, Any]) -> None:
            if progress_callback is None:
                return
            if hasattr(progress_callback, "emit"):
                progress_callback.emit(event)
            else:
                progress_callback(event)

        run_stamp = request.run_stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
        self._raise_if_cancelled(cancel_event)
        self._ensure_runtime_modules_current()
        with self._runtime_import_path(), self._working_directory():
            from core.command_patterns import prepare_custom_commands
            from core.file_handler import save_results_to_excel
            from core.inspector import NetworkInspector
            from core.settings import load_settings, resolve_inspection_column_order

            emit({"type": "running", "message": "대상 장비 목록을 불러오는 중입니다."})
            settings = load_settings()
            if request.default_credentials:
                devices = self.load_inventory(
                    request.inventory_path,
                    request.inventory_password,
                    request.default_credentials,
                )
            else:
                devices = self.load_inventory(
                    request.inventory_path, request.inventory_password
                )
            all_devices = list(devices)
            device_commands: dict[str, list[str]] | None = None
            if request.mode == "custom_commands" and request.commands_by_ip:
                device_commands = {
                    str(ip).strip(): self.clean_device_commands(lines)
                    for ip, lines in request.commands_by_ip.items()
                }
                devices = [
                    device
                    for device in devices
                    if device_commands.get(str(device.get("ip", "")).strip())
                ]
                if not devices:
                    raise ValueError(
                        "장비 목록에 설정 명령 만들기에서 받은 장비 IP가 없습니다."
                    )
            if request.only_ips:
                wanted = {str(ip).strip() for ip in request.only_ips}
                devices = [
                    device
                    for device in devices
                    if str(device.get("ip", "")).strip() in wanted
                ]
                if not devices:
                    raise ValueError("다시 실행할 장비가 장비 목록에 없습니다.")
            if request.device_limit:
                devices = devices[: request.device_limit]
            self._raise_if_cancelled(cancel_event)
            for device in devices:
                device.setdefault("username", "")
                device.setdefault("enable_password", "")

            commands = list(request.commands or [])
            if request.command_path:
                commands = self.read_command_file(request.command_path)

            prepared_custom_commands = None
            if request.mode == "custom_commands" and device_commands is None:
                prepared_custom_commands = prepare_custom_commands(commands, devices)

            inspector = NetworkInspector(
                request.output_name,
                backup_only=request.mode == "backup",
                inspection_only=request.mode == "inspection",
                run_timestamp=run_stamp,
                inspection_excludes=settings.inspection_excludes,
                max_retries=request.max_retries or settings.max_retries,
                timeout=request.timeout or settings.timeout,
                max_workers=request.max_workers or settings.max_workers,
                column_aliases=settings.column_aliases,
                status_callback=emit,
                cancel_event=cancel_event,
                jump_sessions_per_host=request.jump_sessions_per_host or 1,
            )
            inspector.load_devices(devices)
            emit(
                {
                    "type": "progress",
                    "message": f"장비 {len(devices)}대를 실행 대기열에 올렸습니다.",
                    "total": len(devices),
                }
            )

            column_order: list[str] | None = None
            merging = request.merge_results is not None
            column_devices = all_devices if merging else devices
            if request.mode in {"inspection", "inspection_backup"}:
                column_order = resolve_inspection_column_order(
                    inspector.get_available_inspection_columns(column_devices),
                    inspector.get_device_profile_keys(column_devices),
                    settings,
                )

            def merged_results() -> list[dict[str, Any]]:
                if not merging:
                    return inspector.results
                return self.merge_retry_results(
                    request.merge_results or [],
                    inspector.results,
                    [str(device.get("ip", "")).strip() for device in all_devices],
                )

            if request.mode == "backup":
                inspector.inspect_devices(backup_only=True)
                self._raise_if_cancelled(cancel_event)
                result_excel = inspector.output_excel.replace(
                    "inspection_results", "backup_summary"
                )
                save_results_to_excel(
                    merged_results(),
                    result_excel,
                    column_order=column_order,
                    column_aliases=settings.column_aliases,
                )
            elif request.mode == "inspection_backup":
                inspector.inspect_and_backup_devices()
                self._raise_if_cancelled(cancel_event)
                result_excel = inspector.output_excel
                save_results_to_excel(
                    merged_results(),
                    result_excel,
                    column_order=column_order,
                    column_aliases=settings.column_aliases,
                )
            elif request.mode == "custom_commands":
                if device_commands is not None:
                    commands_by_device = {
                        str(device["ip"]).strip(): device_commands[
                            str(device["ip"]).strip()
                        ]
                        for device in devices
                    }
                else:
                    assert prepared_custom_commands is not None
                    commands_by_device = prepared_custom_commands.commands_by_device
                inspector.run_custom_commands(commands_by_device)
                self._raise_if_cancelled(cancel_event)
                result_excel = inspector.output_excel.replace(
                    "inspection_results", "command_results"
                )
                save_results_to_excel(
                    merged_results(),
                    result_excel,
                    column_aliases=settings.column_aliases,
                )
            else:
                inspector.inspect_devices(backup_only=False)
                self._raise_if_cancelled(cancel_event)
                result_excel = inspector.output_excel
                save_results_to_excel(
                    merged_results(),
                    result_excel,
                    column_order=column_order,
                    column_aliases=settings.column_aliases,
                )

            final_results = list(merged_results())
            backup_comparisons: dict[str, BackupComparison] = {}
            if request.mode in {"backup", "inspection_backup"}:
                backup_comparisons = compare_run_backups(
                    final_results,
                    Path(inspector.backup_dir).resolve(),
                    self.work_dir,
                    warn=lambda message: emit({"type": "warning", "message": message}),
                )
            emit({"type": "done", "message": "장비 점검 작업이 완료되었습니다."})
            return InspectorRunResult(
                mode=request.mode,
                devices_total=len(final_results) if merging else len(devices),
                results_total=len(final_results),
                result_excel=str(Path(result_excel).resolve())
                if result_excel
                else None,
                backup_dir=str(Path(inspector.backup_dir).resolve())
                if Path(inspector.backup_dir).exists()
                else None,
                session_log_dir=str(Path(inspector.session_log_dir).resolve())
                if Path(inspector.session_log_dir).exists()
                else None,
                results=final_results,
                run_stamp=run_stamp,
                devices_run=len(devices),
                backup_comparisons=backup_comparisons,
            )

    @staticmethod
    def merge_retry_results(
        previous: list[dict[str, Any]],
        rerun: list[dict[str, Any]],
        device_order: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Replace the rerun devices' rows in an earlier result, keeping the rest."""
        rerun_by_ip = {str(row.get("ip", "")).strip(): row for row in rerun}
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in previous:
            ip = str(row.get("ip", "")).strip()
            merged.append(rerun_by_ip.get(ip, row))
            seen.add(ip)
        merged.extend(row for ip, row in rerun_by_ip.items() if ip not in seen)
        if device_order:
            position = {ip: index for index, ip in enumerate(device_order)}
            merged.sort(
                key=lambda row: position.get(str(row.get("ip", "")).strip(), len(position))
            )
        return merged

    @staticmethod
    def _raise_if_cancelled(cancel_event: Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("장비 점검 작업이 취소되었습니다.")

    @contextlib.contextmanager
    def _runtime_import_path(self):
        runtime_path = str(self.runtime_dir)
        previous_data_dir = os.environ.get("NETOPS_SUITE_INSPECTOR_DATA_DIR")
        os.environ["NETOPS_SUITE_INSPECTOR_DATA_DIR"] = str(self.user_data_dir)
        inserted = False
        if runtime_path not in sys.path:
            sys.path.insert(0, runtime_path)
            inserted = True
        try:
            yield
        finally:
            if previous_data_dir is None:
                os.environ.pop("NETOPS_SUITE_INSPECTOR_DATA_DIR", None)
            else:
                os.environ["NETOPS_SUITE_INSPECTOR_DATA_DIR"] = previous_data_dir
            if inserted:
                with contextlib.suppress(ValueError):
                    sys.path.remove(runtime_path)

    @staticmethod
    def _normalize_key(value: str) -> str:
        return " ".join(str(value or "").strip().casefold().split())

    @staticmethod
    def _safe_file_part(value: str) -> str:
        return (
            "".join(
                ch if ch.isalnum() or ch in {"-", "_"} else "_"
                for ch in value.strip().lower()
            )
            or "profile"
        )

    @staticmethod
    def _collect_output_columns(parse_rules: object) -> list[str]:
        columns: list[str] = []

        def add(column: object) -> None:
            text = str(column or "").strip()
            if text and text not in columns:
                columns.append(text)

        if not isinstance(parse_rules, dict):
            return columns
        for rules in parse_rules.values():
            if not isinstance(rules, dict):
                continue
            add(rules.get("output_column"))
            output_columns = rules.get("output_columns", [])
            if isinstance(output_columns, list):
                for column in output_columns:
                    add(column)
            pattern_rules = rules.get("patterns", [])
            if isinstance(pattern_rules, list):
                for pattern_rule in pattern_rules:
                    if not isinstance(pattern_rule, dict):
                        continue
                    add(pattern_rule.get("output_column"))
                    nested_columns = pattern_rule.get("output_columns", [])
                    if isinstance(nested_columns, list):
                        for column in nested_columns:
                            add(column)
                    process = pattern_rule.get("process", {})
                    if isinstance(process, dict):
                        add(process.get("output_column"))
            process = rules.get("process", {})
            if isinstance(process, dict):
                add(process.get("output_column"))
        return columns

    def _load_reference_profile_files(
        self,
        existing_keys: set[str],
        custom_parsers: list[str],
    ) -> list[dict[str, Any]]:
        profiles: list[dict[str, Any]] = []
        profile_paths: list[Path] = []
        for directory in (self.vendor_profiles_dir, self.bundled_vendor_profiles_dir):
            if directory.exists():
                profile_paths.extend(
                    sorted(
                        [*directory.glob("*.yaml"), *directory.glob("*.yml")],
                        key=lambda item: item.name.casefold(),
                    )
                )

        for path in profile_paths:
            try:
                data = load_yaml(path.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            if not isinstance(data, dict):
                continue

            inspection_commands = data.get("inspection_commands", {})
            if not isinstance(inspection_commands, dict):
                continue
            backup_commands = data.get("backup_commands", {})
            parsing_rules = data.get("parsing_rules", {})
            connection_overrides = data.get("connection_overrides", {})
            handler_overrides = data.get("handler_overrides", {})
            profile_metadata = data.get("profile_metadata", {})

            for vendor_key, os_map in inspection_commands.items():
                vendor = self._normalize_key(vendor_key)
                if not vendor or not isinstance(os_map, dict):
                    continue
                for os_key, commands in os_map.items():
                    os_name = self._normalize_key(os_key)
                    key = f"{vendor}|{os_name}"
                    if (
                        not os_name
                        or key in existing_keys
                        or not isinstance(commands, list)
                    ):
                        continue

                    command_list = [
                        str(command).strip()
                        for command in commands
                        if str(command).strip()
                    ]
                    if not command_list:
                        continue

                    vendor_backup = (
                        backup_commands.get(vendor_key, {})
                        if isinstance(backup_commands, dict)
                        else {}
                    )
                    vendor_rules = (
                        parsing_rules.get(vendor_key, {})
                        if isinstance(parsing_rules, dict)
                        else {}
                    )
                    vendor_connection = (
                        connection_overrides.get(vendor_key, {})
                        if isinstance(connection_overrides, dict)
                        else {}
                    )
                    vendor_handler = (
                        handler_overrides.get(vendor_key, {})
                        if isinstance(handler_overrides, dict)
                        else {}
                    )
                    vendor_metadata = (
                        profile_metadata.get(vendor_key, {})
                        if isinstance(profile_metadata, dict)
                        else {}
                    )

                    backup_command = (
                        vendor_backup.get(os_key, "")
                        if isinstance(vendor_backup, dict)
                        else ""
                    )
                    parse_rules = (
                        vendor_rules.get(os_key, {})
                        if isinstance(vendor_rules, dict)
                        else {}
                    )
                    connection = (
                        vendor_connection.get(os_key, {})
                        if isinstance(vendor_connection, dict)
                        else {}
                    )
                    handler = (
                        vendor_handler.get(os_key, {})
                        if isinstance(vendor_handler, dict)
                        else {}
                    )
                    metadata = (
                        vendor_metadata.get(os_key, {})
                        if isinstance(vendor_metadata, dict)
                        else {}
                    )
                    if not isinstance(metadata, dict):
                        metadata = {}
                    output_columns = metadata.get("output_columns")
                    if not isinstance(output_columns, list):
                        output_columns = self._collect_output_columns(parse_rules)

                    profiles.append(
                        {
                            "vendor": vendor,
                            "model": str(metadata.get("model", "")),
                            "os": os_name,
                            "os_version": str(metadata.get("os_version", "")),
                            "key": key,
                            "command_count": len(command_list),
                            "commands": command_list,
                            "backup_command": backup_command,
                            "has_backup": bool(backup_command),
                            "parse_rule_count": len(parse_rules)
                            if isinstance(parse_rules, dict)
                            else 0,
                            "parsing_rules": parse_rules
                            if isinstance(parse_rules, dict)
                            else {},
                            "output_columns": [
                                str(column) for column in output_columns
                            ],
                            "connection_overrides": dict(connection)
                            if isinstance(connection, dict)
                            else {},
                            "handler_overrides": dict(handler)
                            if isinstance(handler, dict)
                            else {},
                            "custom_parsers": custom_parsers,
                            "is_custom": False,
                            "is_reference": bool(
                                metadata.get(
                                    "reference",
                                    path.name.startswith(("reference", "example")),
                                )
                            ),
                            "display_name": str(
                                metadata.get("display_name") or f"{vendor} / {os_name}"
                            ),
                            "source": str(path),
                        }
                    )
                    existing_keys.add(key)
        return profiles

    def available_custom_parsers(self) -> list[str]:
        self._ensure_runtime_modules_current()
        with self._runtime_import_path():
            from vendors import CUSTOM_PARSERS

            return sorted(CUSTOM_PARSERS.keys())

    def discover_user_custom_parsers(self) -> list[str]:
        parsers: set[str] = set()
        for path in sorted(self.custom_parsers_dir.glob("*.py")):
            spec = importlib.util.spec_from_file_location(
                f"netops_user_parser_{path.stem}", path
            )
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(module)
            except Exception:
                LOGGER.exception("Failed to load user Python parser file: %s", path)
                continue
            for name in dir(module):
                if name.startswith("parsing_") and callable(getattr(module, name)):
                    parsers.add(name)
        return sorted(parsers)

    def save_custom_parser(self, function_name: str, code: str) -> Path:
        function_name = self._normalize_parser_function_name(function_name)
        self._load_custom_parser_function(function_name, code)
        path = self.custom_parsers_dir / f"{function_name}.py"
        path.write_text(code.rstrip() + "\n", encoding="utf-8")
        self.reload_runtime_modules()
        return path

    def test_custom_parser_code(
        self, function_name: str, code: str, sample_output: str
    ) -> Any:
        function_name = self._normalize_parser_function_name(function_name)
        parser = self._load_custom_parser_function(function_name, code)
        try:
            return parser(sample_output)
        except Exception:
            LOGGER.exception(
                "Python custom parser failed during test: %s", function_name
            )
            raise

    def _load_custom_parser_function(self, function_name: str, code: str):
        namespace: dict[str, Any] = {}
        try:
            exec(compile(code, f"<{function_name}>", "exec"), namespace)
        except Exception:
            LOGGER.exception(
                "Failed to compile or load Python custom parser: %s", function_name
            )
            raise
        parser = namespace.get(function_name)
        if not callable(parser):
            LOGGER.warning(
                "Python custom parser function not found or not callable: %s",
                function_name,
            )
            raise ValueError(f"{function_name} 함수를 찾을 수 없습니다.")
        return parser

    @staticmethod
    def _normalize_parser_function_name(function_name: str) -> str:
        name = str(function_name or "").strip()
        if not name:
            raise ValueError("함수 이름을 입력하세요. 예: parsing_cpu_usage")
        if not name.startswith("parsing_"):
            name = f"parsing_{name}"
        if not re.fullmatch(r"parsing_[A-Za-z_][A-Za-z0-9_]*", name):
            raise ValueError(
                "함수 이름은 parsing_으로 시작하고 영문/숫자/밑줄만 사용할 수 있습니다."
            )
        return name

    @staticmethod
    def _build_parsing_rules_from_rows(
        rows: list[dict[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        parsing_rules: dict[str, dict[str, Any]] = {}
        for row in rows:
            command = str(row.get("command", "")).strip()
            column = str(row.get("output_column", "")).strip()
            pattern = str(row.get("pattern", "")).strip()
            patterns_text = str(row.get("patterns", "")).strip()
            custom_parser = str(row.get("custom_parser", "")).strip()
            parser_type = str(row.get("parser_type", "")).strip()
            process_text = str(row.get("process", "")).strip()
            first_match_text = str(row.get("first_match_only", "true")).strip().lower()
            if not command:
                continue
            rule: dict[str, Any] = {}
            if parser_type in {"split_fields", "keyword_after", "line_text"}:
                if not column:
                    continue
                rule["parser_type"] = parser_type
                rule["output_column"] = column
                if parser_type in {"split_fields", "line_text"}:
                    rule["line_number"] = int(row.get("line_number", 1) or 1)
                if parser_type == "split_fields":
                    rule["start_field"] = int(row.get("start_field", 1) or 1)
                    rule["end_field"] = int(
                        row.get("end_field", row.get("start_field", 1))
                        or row.get("start_field", 1)
                        or 1
                    )
                    rule["delimiter"] = str(
                        row.get("delimiter", "whitespace") or "whitespace"
                    )
                if parser_type == "keyword_after":
                    rule["keyword"] = str(row.get("keyword", "")).strip()
                    if not rule["keyword"]:
                        continue
            elif custom_parser:
                rule["custom_parser"] = custom_parser
                if column:
                    rule["output_column"] = column
            elif patterns_text:
                loaded_patterns = yaml.safe_load(patterns_text)
                if not isinstance(loaded_patterns, list):
                    raise ValueError(f"patterns는 YAML list여야 합니다: {command}")
                rule["patterns"] = loaded_patterns
            elif pattern and column:
                rule["pattern"] = pattern
                rule["output_column"] = column
                rule["first_match_only"] = first_match_text not in {
                    "false",
                    "0",
                    "no",
                    "n",
                }
            else:
                continue
            if process_text:
                loaded_process = yaml.safe_load(process_text)
                if not isinstance(loaded_process, dict):
                    raise ValueError(f"process는 YAML object여야 합니다: {command}")
                rule["process"] = loaded_process
            if command in parsing_rules:
                existing = parsing_rules[command]
                if "patterns" in existing and isinstance(existing["patterns"], list):
                    existing["patterns"].append(rule)
                else:
                    parsing_rules[command] = {"patterns": [existing, rule]}
            else:
                parsing_rules[command] = rule
        return parsing_rules

    @contextlib.contextmanager
    def _working_directory(self):
        previous = Path.cwd()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        os.chdir(self.work_dir)
        try:
            yield
        finally:
            os.chdir(previous)
