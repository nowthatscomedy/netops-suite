import re
from core.ssh_compat import compatible_connect_handler as ConnectHandler
import os
from datetime import datetime
import threading
import socket
import time
import logging
import traceback
import queue
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
import sys
from paramiko.ssh_exception import AuthenticationException, IncompatiblePeer
from core import answer_check
from core.answer_check import DeviceLostError
from core.legacy_ssh import LegacySSHError, validate_legacy_device
from core.netmiko_commands import BACKUP_READ_TIMEOUT, PromptedCommands, StoppedByUser
from core.ssh_diagnostics import with_action_hint
from core.jump_host import (
    JumpedDeviceHandler,
    JumpedDeviceLostError,
    JumpHostError,
    JumpHostLogins,
    JumpHostSession,
    JumpHostSpec,
    jump_spec_from_device,
)

from core.settings import canonicalize_column_name, make_profile_key
from core.connection_choice import (
    allows_general_ssh,
    choose_netmiko_driver,
    find_connection_problem,
    netmiko_supports,
    prefers_netmiko,
)
from core.profile_resolver import ResolvedDeviceProfile, resolve_device_profile
from vendors import CUSTOM_PARSERS, get_custom_handler
from vendors.base import EnableRefusedError, enable_over_netmiko

# Guards the lazy creation of a run's shared jump host sign-in state.
_JUMP_LOGINS_LOCK = threading.Lock()


class NetworkInspector:
    def __init__(
        self,
        output_excel: str,
        backup_only: bool = False,
        inspection_only: bool = False,
        run_timestamp: str | None = None,
        inspection_excludes: dict[str, dict[str, list[str]]] | None = None,
        max_retries: int = 3,
        timeout: int = 10,
        max_workers: int = 10,
        column_aliases: dict[str, str] | None = None,
        status_callback: Callable[[dict[str, object]], None] | None = None,
        cancel_event: threading.Event | None = None,
        jump_sessions_per_host: int = 1,
    ):
        file_name, file_ext = os.path.splitext(output_excel)
        timestamp = run_timestamp or datetime.now().strftime('%Y%m%d_%H%M%S')
        self.output_dir = os.curdir
        os.makedirs(self.output_dir, exist_ok=True)
        self.output_excel = os.path.join(self.output_dir, f"{file_name}_{timestamp}{file_ext}")
        self.max_retries = max_retries
        self.timeout = timeout
        self.max_workers = max_workers
        # How many SSH sessions one jump host may have at the same time.
        self.jump_sessions_per_host = max(1, int(jump_sessions_per_host or 1))
        self.logger = logging.getLogger(__name__)
        self.backup_dir = os.path.join("backup", timestamp)
        self.session_log_dir = os.path.join("session_logs", timestamp)
        
        os.makedirs("session_logs", exist_ok=True)
        os.makedirs(self.session_log_dir, exist_ok=True)
        
        if not inspection_only:
            os.makedirs("backup", exist_ok=True)
            os.makedirs(self.backup_dir, exist_ok=True)
            
        self.backup_only = backup_only
        self.inspection_only = inspection_only
        
        self.devices = []
        self.results = []
        self.results_lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.cli_lock = threading.Lock()
        self.inspection_excludes = inspection_excludes or {}
        self.reconnect_cooldown = 0.5
        self.column_aliases = dict(column_aliases or {})
        self.status_callback = status_callback
        self.cancel_event = cancel_event
        # Set only by the profile trial run: an unsaved profile to apply, and
        # whether to hand back full command outputs instead of file previews.
        self.trial_profile: ResolvedDeviceProfile | None = None
        self.keep_command_outputs = False
        # Jump host sessions of the device group the current thread runs.
        self._jump_local = threading.local()
        # Sign-in state shared by every jump host session of this run.
        self._jump_logins = JumpHostLogins()

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    @staticmethod
    def _answer_was_cut_short(handler: object) -> bool:
        """Stopping the run ended a wait: never store that answer as complete."""
        return getattr(handler, "interrupted", False) is True

    def _save_backup(self, device: dict, command: str, output: str, handler: object = None) -> str:
        """Write the backup file. Raises when the text is not a whole configuration."""
        problem = answer_check.backup_problem(command, output, handler)
        if problem:
            raise ValueError(problem)
        path = os.path.join(self.backup_dir, f"{device['ip']}_{device['vendor']}_{device['os']}.txt")
        with open(path, 'w', encoding='utf-8') as file:
            file.write(output)
        self.logger.info("백업 파일 저장 완료: %s", path)
        self._print_cli_status(f"[{device['ip']}] 백업 파일 저장 완료: {path}")
        return path

    @staticmethod
    def _command_stop_message(error: Exception, index: int, total: int) -> str:
        """Which of the user's commands failed, and what is already done."""
        done = f"앞의 {index - 1}개는 이미 실행되었습니다. " if index > 1 else ""
        return (
            f"사용자 명령 실행 실패 ({total}개 중 {index}번째 명령): {error}. {done}"
            "명령이 두 번 들어가지 않도록 다시 시도하지 않았습니다."
        )

    @staticmethod
    def _after_commands_message(error: Exception) -> str:
        return (
            f"사용자 명령은 모두 실행했지만 그 뒤에 문제가 생겼습니다: {error}. "
            "명령이 두 번 들어가지 않도록 다시 시도하지 않았습니다."
        )

    def _wait_or_cancel(self, seconds: float) -> bool:
        if self.cancel_event is None:
            time.sleep(seconds)
            return False
        return self.cancel_event.wait(seconds)

    def _canonicalize_result_columns(self, raw: dict) -> dict:
        canonical_result: dict = {}
        for key, value in raw.items():
            canonical_key = canonicalize_column_name(key, self.column_aliases)
            if not canonical_key:
                continue

            if canonical_key not in canonical_result:
                canonical_result[canonical_key] = value
                continue

            existing = canonical_result[canonical_key]
            if existing in (None, "", []):
                canonical_result[canonical_key] = value
                continue
            if value in (None, "", []):
                continue

            existing_text = str(existing)
            incoming_text = str(value)
            if existing_text != incoming_text:
                canonical_result[canonical_key] = f"{existing_text}, {incoming_text}"

        return canonical_result

    @staticmethod
    def _resolve_device_profile(device: dict) -> ResolvedDeviceProfile:
        return resolve_device_profile(
            device.get("vendor", ""),
            device.get("os", ""),
            device.get("model", ""),
        )

    def _get_device_commands(
        self,
        vendor: str,
        os_name: str,
        device_model: str = "",
        *,
        resolved_profile: ResolvedDeviceProfile | None = None,
    ) -> list[str]:
        """장비별 점검 명령어를 가져옵니다."""
        try:
            profile = resolved_profile or resolve_device_profile(
                vendor, os_name, device_model
            )
            self.logger.debug(
                "장비 명령어 조회 시작: %s %s %s",
                profile.vendor,
                profile.os_name,
                profile.model,
            )
            cmds = list(profile.inspection_commands)
            excludes = set(
                self.inspection_excludes.get(profile.vendor, {}).get(
                    profile.os_name, []
                )
            )
            if excludes:
                filtered_cmds: list[str] = []
                for cmd in cmds:
                    if cmd in excludes:
                        continue
                    parse_ids = self._get_parse_ids_for_command(
                        profile.vendor,
                        profile.os_name,
                        cmd,
                        profile.model,
                        resolved_profile=profile,
                    )
                    if parse_ids and parse_ids.issubset(excludes):
                        continue
                    filtered_cmds.append(cmd)
                cmds = filtered_cmds
            if not cmds:
                self.logger.warning(
                    "점검 명령어를 찾을 수 없음: %s %s %s",
                    profile.vendor,
                    profile.os_name,
                    profile.model,
                )
            else:
                self.logger.debug("점검 명령어 목록: %s", cmds)
            return cmds
        except Exception as e:
            self.logger.error("장비 명령어 조회 중 오류 발생: %s", e)
            return []
    
    def _get_backup_command(
        self,
        vendor: str,
        os_name: str,
        device_model: str = "",
        *,
        resolved_profile: ResolvedDeviceProfile | None = None,
    ) -> str:
        """장비별 백업 명령어를 가져옵니다."""
        try:
            profile = resolved_profile or resolve_device_profile(
                vendor, os_name, device_model
            )
            self.logger.debug(
                "백업 명령어 조회 시작: %s %s %s",
                profile.vendor,
                profile.os_name,
                profile.model,
            )
            cmd = profile.backup_command
            if not cmd:
                self.logger.warning(
                    "백업 명령어를 찾을 수 없음: %s %s %s",
                    profile.vendor,
                    profile.os_name,
                    profile.model,
                )
            else:
                self.logger.debug("백업 명령어: %s", cmd)
            return cmd
        except Exception as e:
            self.logger.error("백업 명령어 조회 중 오류 발생: %s", e)
            return ""
    
    def _parse_command_output(
        self,
        vendor: str,
        os_name: str,
        command: str,
        output: str,
        device_model: str = "",
        *,
        resolved_profile: ResolvedDeviceProfile | None = None,
    ) -> dict:
        """명령어 출력을 파싱합니다."""
        self.logger.debug("명령어 출력 파싱 시작: %s", command)
        result = {}
        profile = resolved_profile or resolve_device_profile(
            vendor, os_name, device_model
        )
        excludes = set(
            self.inspection_excludes.get(profile.vendor, {}).get(
                profile.os_name, []
            )
        )
        if command in excludes:
            self.logger.debug("파싱 제외(명령어 단위): %s", command)
            return result
        
        if command not in profile.parsing_rules:
            self.logger.debug("파싱 규칙 없음 (명령어): %s", command)
            return result
        
        try:
            rules = profile.parsing_rules[command]
            
            if rules.get('parser_type') == 'split_fields':
                column = rules.get('output_column')
                if column:
                    value = self._parse_split_fields(output, rules)
                    if value:
                        result[column] = value
            elif rules.get('parser_type') == 'keyword_after':
                column = rules.get('output_column')
                keyword = str(rules.get('keyword', '') or '')
                if column and keyword:
                    value = self._parse_keyword_after(output, keyword)
                    if value:
                        result[column] = value
            elif rules.get('parser_type') == 'line_text':
                column = rules.get('output_column')
                if column:
                    value = self._parse_line_text(output, rules)
                    if value:
                        result[column] = value
            elif 'custom_parser' in rules:
                parser_name = rules['custom_parser']
                
                if parser_name in CUSTOM_PARSERS:
                    parser_func = CUSTOM_PARSERS[parser_name]
                    try:
                        parsed_value = parser_func(output)
                    except Exception:
                        self.logger.exception("커스텀 파서 실행 실패: %s (명령어: %s)", parser_name, command)
                        parsed_value = None

                    if isinstance(parsed_value, dict):
                        result.update(parsed_value)
                    elif parsed_value is not None and 'output_column' in rules:
                        column = rules['output_column']
                        result[column] = parsed_value
                else:
                    self.logger.error("커스텀 파서 함수 '%s'를 찾을 수 없습니다.", parser_name)

            elif 'pattern' in rules:
                pattern = rules['pattern']
                column = rules['output_column']
                matches = re.finditer(pattern, output, re.MULTILINE)
                values = [match.group(1) for match in matches]
                
                if rules.get('first_match_only', False) and values:
                    result[column] = values[0]
                else:
                    result[column] = ', '.join(values)
            elif 'patterns' in rules:
                for pattern_rule in rules['patterns']:
                    if pattern_rule.get('parser_type') == 'split_fields':
                        column = pattern_rule.get('output_column')
                        if column:
                            value = self._parse_split_fields(output, pattern_rule)
                            if value:
                                result[column] = value
                        continue

                    if pattern_rule.get('parser_type') == 'keyword_after':
                        column = pattern_rule.get('output_column')
                        keyword = str(pattern_rule.get('keyword', '') or '')
                        if column and keyword:
                            value = self._parse_keyword_after(output, keyword)
                            if value:
                                result[column] = value
                        continue

                    if pattern_rule.get('parser_type') == 'line_text':
                        column = pattern_rule.get('output_column')
                        if column:
                            value = self._parse_line_text(output, pattern_rule)
                            if value:
                                result[column] = value
                        continue

                    if 'custom_parser' in pattern_rule:
                        parser_name = pattern_rule['custom_parser']
                        column = pattern_rule['output_column']
                        
                        if parser_name in CUSTOM_PARSERS:
                            parser_func = CUSTOM_PARSERS[parser_name]
                            try:
                                result[column] = parser_func(output)
                            except Exception:
                                self.logger.exception("커스텀 파서 실행 실패: %s (명령어: %s)", parser_name, command)
                        else:
                            self.logger.error("커스텀 파서 함수 '%s'를 찾을 수 없습니다.", parser_name)
                        continue
                        
                    pattern = pattern_rule['pattern']
                    matches = list(re.finditer(pattern, output, re.MULTILINE))
                    
                    if not matches:
                        continue
                    
                    if 'output_columns' in pattern_rule and matches:
                        columns = pattern_rule['output_columns']
                        for i, col in enumerate(columns):
                            group_idx = i + 1
                            if group_idx < len(matches[0].groups()) + 1:
                                result[col] = matches[0].group(group_idx)
                        
                        if 'process' in pattern_rule:
                            process_info = pattern_rule['process']
                            
                            if process_info['type'] == 'percentage':
                                if 'inputs' in process_info and all(col in result for col in process_info['inputs']):
                                    inputs = process_info['inputs']
                                    try:
                                        numerator = float(result[inputs[0]])
                                        denominator = float(result[inputs[1]])
                                        if denominator > 0:
                                            percentage = round((numerator / denominator) * 100, 2)
                                            result[process_info['output_column']] = f"{percentage}%"
                                        else:
                                            self.logger.warning("분모가 0입니다: %s (명령어: %s)", inputs[1], command)
                                    except (ValueError, TypeError) as e:
                                        self.logger.warning("백분율 계산 실패: %s (명령어: %s)", e, command)
                                else:
                                    self.logger.warning(
                                        "'percentage' process: 'inputs' 키가 없거나, result에 해당 컬럼이 없습니다. (명령어: %s)",
                                        command
                                    )

                            elif process_info['type'] == 'calculate_usage_from_available':
                                if 'input_column' in process_info:
                                    input_col = process_info['input_column']
                                    output_col = process_info['output_column']
                                    if input_col in result:
                                        try:
                                            available_percent_str = result[input_col].replace('%', '')
                                            available_percent = float(available_percent_str)
                                            usage_percent = round(100.0 - available_percent, 2)
                                            result[output_col] = f"{usage_percent}%"
                                            if input_col in result:
                                                del result[input_col]
                                        except ValueError:
                                            self.logger.warning(
                                                "사용 가능한 메모리 백분율 계산 실패: %s (명령어: %s)",
                                                result[input_col], command
                                            )
                                    else:
                                        self.logger.warning(
                                            "'calculate_usage_from_available' process: 입력 컬럼 '%s'을 result에서 찾을 수 없습니다. (명령어: %s)",
                                            input_col, command
                                        )
                                else:
                                    self.logger.warning(
                                        "'calculate_usage_from_available' process: 'input_column' 키가 없습니다. (명령어: %s)",
                                        command
                                    )
                    elif 'output_column' in pattern_rule and matches:
                        column = pattern_rule['output_column']
                        values = [match.group(1) for match in matches]
                        
                        if pattern_rule.get('first_match_only', False) and values:
                            result[column] = values[0]
                        else:
                            result[column] = ', '.join(values)
            else:
                if 'output_column' in rules:
                    result[rules['output_column']] = output.strip()
                
            self.logger.debug("파싱 결과: %s", result)
        except (KeyError, AttributeError) as e:
            self.logger.warning("파싱 실패: %s", e)
            self.logger.debug("파싱 실패 예외 상세: %s", traceback.format_exc())
        if excludes:
            filtered = {}
            for key, value in result.items():
                parse_id = f"{command}::{key}"
                if parse_id in excludes:
                    continue
                filtered[key] = value
            result = filtered

        return self._canonicalize_result_columns(result)

    @staticmethod
    def _parse_split_fields(output: str, rules: dict) -> str:
        lines = output.splitlines()
        line_number = int(rules.get("line_number", 1) or 1)
        if line_number < 1 or line_number > len(lines):
            return ""
        line = lines[line_number - 1]
        delimiter = str(rules.get("delimiter", "whitespace") or "whitespace")
        if delimiter == "whitespace":
            fields = line.split()
        else:
            fields = [field.strip() for field in line.split(delimiter)]
        start_field = int(rules.get("start_field", 1) or 1)
        end_field = int(rules.get("end_field", start_field) or start_field)
        if start_field < 1 or start_field > len(fields):
            return ""
        end_field = min(max(end_field, start_field), len(fields))
        return " ".join(fields[start_field - 1:end_field]).strip()

    @staticmethod
    def _parse_keyword_after(output: str, keyword: str) -> str:
        for line in output.splitlines():
            if keyword in line:
                return line.split(keyword, 1)[1].strip(" :\t")
        return ""

    @staticmethod
    def _parse_line_text(output: str, rules: dict) -> str:
        lines = output.splitlines()
        line_number = int(rules.get("line_number", 1) or 1)
        if line_number < 1 or line_number > len(lines):
            return ""
        return lines[line_number - 1].strip()

    def _get_parse_ids_for_command(
        self,
        vendor: str,
        os_name: str,
        command: str,
        device_model: str = "",
        *,
        resolved_profile: ResolvedDeviceProfile | None = None,
    ) -> set[str]:
        profile = resolved_profile or resolve_device_profile(
            vendor, os_name, device_model
        )
        rules = profile.parsing_rules.get(command, {})
        if not isinstance(rules, dict):
            return set()

        parse_ids: set[str] = set()

        def add_column(column: str) -> None:
            if column:
                parse_ids.add(f"{command}::{column}")

        if "custom_parser" in rules:
            add_column(str(rules.get("output_column", "")).strip())
        elif "pattern" in rules:
            add_column(str(rules.get("output_column", "")).strip())
            process = rules.get("process", {})
            if isinstance(process, dict):
                add_column(str(process.get("output_column", "")).strip())
        elif "patterns" in rules:
            for pattern_rule in rules.get("patterns", []):
                if not isinstance(pattern_rule, dict):
                    continue
                if "custom_parser" in pattern_rule:
                    add_column(str(pattern_rule.get("output_column", "")).strip())
                output_columns = pattern_rule.get("output_columns", [])
                if isinstance(output_columns, list):
                    for col in output_columns:
                        if isinstance(col, str):
                            add_column(col.strip())
                add_column(str(pattern_rule.get("output_column", "")).strip())
                process = pattern_rule.get("process", {})
                if isinstance(process, dict):
                    add_column(str(process.get("output_column", "")).strip())
        else:
            add_column(str(rules.get("output_column", "")).strip())

        parse_ids.discard(f"{command}::")
        return parse_ids

    def _get_output_columns_for_command(
        self,
        vendor: str,
        os_name: str,
        command: str,
        device_model: str = "",
        *,
        resolved_profile: ResolvedDeviceProfile | None = None,
    ) -> list[str]:
        """명령어에 매핑되는 출력 컬럼 목록을 순서대로 반환합니다."""
        profile = resolved_profile or resolve_device_profile(
            vendor, os_name, device_model
        )
        rules = profile.parsing_rules.get(command, {})
        if not isinstance(rules, dict):
            return []

        columns: list[str] = []

        def add_column(column: str | None) -> None:
            if not column:
                return
            cleaned = str(column).strip()
            if cleaned and cleaned not in columns:
                columns.append(cleaned)

        if "custom_parser" in rules:
            add_column(rules.get("output_column"))
        elif "pattern" in rules:
            add_column(rules.get("output_column"))
            process = rules.get("process", {})
            if isinstance(process, dict):
                add_column(process.get("output_column"))
        elif "patterns" in rules:
            for pattern_rule in rules.get("patterns", []):
                if not isinstance(pattern_rule, dict):
                    continue
                if "custom_parser" in pattern_rule:
                    add_column(pattern_rule.get("output_column"))
                output_columns = pattern_rule.get("output_columns", [])
                if isinstance(output_columns, list):
                    for col in output_columns:
                        add_column(col)
                add_column(pattern_rule.get("output_column"))
                process = pattern_rule.get("process", {})
                if isinstance(process, dict):
                    add_column(process.get("output_column"))
        else:
            add_column(rules.get("output_column"))

        return columns

    def get_available_inspection_columns(self, devices: list[dict]) -> list[str]:
        """장비 목록 기준으로 점검 결과 컬럼을 순서대로 수집합니다."""
        ordered_columns: list[str] = []
        seen: set[str] = set()

        for device in devices:
            vendor = str(device.get("vendor", "")).strip()
            os_name = str(device.get("os", "")).strip()
            model = str(device.get("model", "")).strip()
            profile = self._resolve_device_profile(device)
            excludes = set(
                self.inspection_excludes.get(profile.vendor, {}).get(
                    profile.os_name, []
                )
            )

            commands = self._get_device_commands(
                vendor,
                os_name,
                model,
                resolved_profile=profile,
            )
            for cmd in commands:
                for col in self._get_output_columns_for_command(
                    vendor,
                    os_name,
                    cmd,
                    model,
                    resolved_profile=profile,
                ):
                    parse_id = f"{cmd}::{col}"
                    if cmd in excludes or parse_id in excludes:
                        continue
                    canonical_col = canonicalize_column_name(col, self.column_aliases)
                    if canonical_col and canonical_col not in seen:
                        seen.add(canonical_col)
                        ordered_columns.append(canonical_col)

        return ordered_columns

    def get_device_profile_keys(self, devices: list[dict] | None = None) -> list[str]:
        source = devices if devices is not None else self.devices
        profiles: list[str] = []
        seen: set[str] = set()

        for device in source:
            profile_key = make_profile_key(device.get("vendor", ""), device.get("os", ""))
            if not profile_key or profile_key in seen:
                continue
            seen.add(profile_key)
            profiles.append(profile_key)

        return profiles

    def _store_custom_command_outputs(self, device: dict, command_outputs: list[dict[str, str]]) -> dict[str, object]:
        if not command_outputs:
            return {"custom_commands_executed": 0}

        safe_name = f"{device.get('ip', 'unknown')}_{device.get('vendor', '')}_{device.get('os', '')}".replace(os.sep, "_")
        output_file = os.path.join(self.session_log_dir, f"{safe_name}_custom_commands.txt")
        with open(output_file, "w", encoding="utf-8") as file:
            for item in command_outputs:
                file.write(f"\n{'=' * 80}\n")
                file.write(f"COMMAND {item['index']}: {item['command']}\n")
                file.write(f"{'=' * 80}\n")
                file.write(item.get("output", ""))
                file.write("\n")

        summary: dict[str, object] = {
            "custom_commands_executed": len(command_outputs),
            "custom_output_file": output_file,
        }
        for item in command_outputs:
            index = item["index"]
            summary[f"command_{index}"] = item["command"]
            output = item.get("output", "")
            summary[f"command_{index}_output_preview"] = output[:500]
        if self.keep_command_outputs:
            summary["command_outputs"] = list(command_outputs)
        return summary
    
    @staticmethod
    def _ssh_stop_message(device: dict, error: Exception) -> str:
        """Name the real reason a deterministic SSH failure stopped retries."""
        text = str(error)
        if "인증 실패" in text or isinstance(error, AuthenticationException):
            message = f"SSH 인증 실패 (자동 재시도 중단): {text}"
            if not str(device.get("password", "") or "").strip():
                message += " 장비 목록의 password 칸이 비어 있습니다."
            return message
        return f"SSH 호환성 오류 (자동 재시도 중단): {text}"

    def _test_tcping(self, ip: str, port: int, timeout: int = 5) -> bool:
        """TCP 연결 테스트를 수행합니다."""
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout)
                result = sock.connect_ex((ip, port))
                return result == 0
        except Exception as e:
            self.logger.error("TCP 연결 테스트 실패 (%s:%s): %s", ip, port, e)
            return False

    def _connect_to_device(
        self,
        device: dict,
        inspection_mode: bool = True,
        backup_mode: bool = True,
        session_log_suffix: str | None = None,
        custom_commands: list[str] | None = None,
        on_phase_complete: Callable[[str], None] | None = None,
    ) -> tuple[dict, dict]:
        """장비에 연결하고 명령어를 실행합니다."""
        if self._is_cancelled():
            return device, {"error": "작업이 취소되었습니다."}
        try:
            validate_legacy_device(device)
        except LegacySSHError as exc:
            return device, {"error": str(exc)}
        resolved_profile = self.trial_profile or self._resolve_device_profile(device)
        if resolved_profile.model_requested and not resolved_profile.model_matched:
            warning = (
                f"[{device['ip']}] 모델 전용 프로파일이 없어 벤더/OS 프로파일을 "
                f"사용합니다: {resolved_profile.vendor} / "
                f"{resolved_profile.os_name} / {resolved_profile.model}"
            )
            self.logger.warning(warning)
            self._emit_status_event("warning", message=warning)
        jump_spec = jump_spec_from_device(device)
        if jump_spec is not None:
            # Only the jump host can reach this device; there is nothing to
            # test from this PC.
            self._print_cli_status(
                f"[{device['ip']}] 경유 장비 {jump_spec.label}를 거쳐 접속합니다"
            )
        else:
            self._print_cli_status(f"[{device['ip']}] 연결 테스트 시작 (TCP {device['port']})")

            if not self._test_tcping(device['ip'], device['port']):
                self.logger.error("TCP 연결 테스트 실패 (%s:%s)", device['ip'], device['port'])
                self._print_cli_status(f"[{device['ip']}] TCP 연결 테스트 실패")
                return device, {"error": "TCP 연결 테스트 실패"}
            self._print_cli_status(f"[{device['ip']}] TCP 연결 확인 완료")

        try:
            return self._connect_with_retries(
                device,
                resolved_profile,
                jump_spec,
                inspection_mode=inspection_mode,
                backup_mode=backup_mode,
                session_log_suffix=session_log_suffix,
                custom_commands=custom_commands,
                on_phase_complete=on_phase_complete,
            )
        finally:
            if jump_spec is not None and not getattr(self._jump_state(), "in_group", False):
                # Called on its own (not from a device group): do not leave
                # the jump host session open.
                self._close_jump_sessions()

    def _connect_with_retries(
        self,
        device: dict,
        resolved_profile: ResolvedDeviceProfile,
        jump_spec: JumpHostSpec | None,
        *,
        inspection_mode: bool,
        backup_mode: bool,
        session_log_suffix: str | None,
        custom_commands: list[str] | None,
        on_phase_complete: Callable[[str], None] | None,
    ) -> tuple[dict, dict]:
        retry_count = 0
        # The user's own commands are typed once: signing in again would repeat them.
        commands_sent = False

        session_log_filename = f"{device['ip']}_{device['vendor']}_{device['os']}"
        if session_log_suffix:
            session_log_filename = f"{session_log_filename}_{session_log_suffix}"
        session_log_file = os.path.join(self.session_log_dir, f"{session_log_filename}.log")
        
        while retry_count < self.max_retries:
            if self._is_cancelled():
                return device, {"error": "작업이 취소되었습니다."}
            try:
                with open(session_log_file, 'a', encoding='utf-8') as log:
                    log.write(f"\n{'='*50}\n")
                    log.write(f"연결 시도 {retry_count + 1} - {datetime.now()}\n")
                    log.write(f"장비: {device['ip']} ({device['vendor']} {device['os']})\n")
                    log.write(f"{'='*50}\n\n")

                prefer_netmiko = prefers_netmiko(resolved_profile)
                is_trial = self.trial_profile is not None
                if jump_spec is not None:
                    # Behind a jump host every vendor runs on the nested shell
                    # the jump host opens, with the profile's prompt settings.
                    custom_handler = JumpedDeviceHandler(
                        device,
                        self._jump_session(jump_spec),
                        self.timeout,
                        session_log_file,
                        handler_config=resolved_profile.handler_overrides,
                    )
                    custom_handler.drop_on_stop = not custom_commands
                    prefer_netmiko = False
                    use_generic_handler = False
                else:
                    custom_handler = (
                        None
                        if prefer_netmiko
                        else get_custom_handler(device, self.timeout, session_log_file)
                    )
                    use_generic_handler = allows_general_ssh(resolved_profile, trial=is_trial)
                if not custom_handler and use_generic_handler:
                    if device.get("connection_type", "").strip().lower() == "ssh":
                        from vendors.base import GenericParamikoHandler
                        handler_config = resolved_profile.handler_overrides
                        custom_handler = GenericParamikoHandler(
                            device, self.timeout, session_log_file,
                            handler_config=handler_config if handler_config else None
                        )
                    else:
                        self.logger.warning(
                            "커스텀 벤더/OS는 SSH만 Paramiko 공용 핸들러를 사용합니다: %s %s (%s)",
                            device.get('vendor'), device.get('os'), device.get('connection_type')
                        )
                if custom_handler:
                    self.logger.debug("커스텀 핸들러 사용: %s %s", device['vendor'], device['os'])
                    watch_cancel = getattr(custom_handler, "watch_cancel", None)
                    if callable(watch_cancel):
                        watch_cancel(self._is_cancelled)
                    custom_handler.typed_by_user = bool(custom_commands)
                    handler_connected = False
                    try_again = False
                    try:
                        self._print_cli_status(f"[{device['ip']}] 커스텀 핸들러 연결 시작")
                        custom_handler.connect()
                        handler_connected = True
                        custom_handler.enable()
                        self._print_cli_status(f"[{device['ip']}] 커스텀 핸들러 연결 완료")
                        
                        inspection_results = {}
                        
                        if inspection_mode:
                            commands = self._get_device_commands(
                                device['vendor'],
                                device['os'],
                                device.get('model', ''),
                                resolved_profile=resolved_profile,
                            )
                            self._print_cli_status(f"[{device['ip']}] 점검 명령 {len(commands)}개 실행 시작")
                            
                            unanswered: list[Exception] = []
                            still_there = True
                            for idx, cmd in enumerate(commands, start=1):
                                if self._is_cancelled():
                                    return device, {"error": "작업이 취소되었습니다."}
                                try:
                                    self._print_cli_status(f"[{device['ip']}] 점검 명령 실행 {idx}/{len(commands)}: {cmd}")
                                    try:
                                        still_there = False
                                        output = answer_check.ask(custom_handler, cmd)
                                        still_there = True
                                    except DeviceLostError as e:
                                        raise DeviceLostError(
                                            f"점검 명령 '{cmd}'을(를) 실행하던 중 {e}"
                                        ) from e
                                    except Exception as e:
                                        unanswered.append(e)
                                        raise
                                    if self._answer_was_cut_short(custom_handler):
                                        return device, {"error": "작업이 취소되었습니다."}
                                    
                                    parsed = self._parse_command_output(
                                        device['vendor'],
                                        device['os'],
                                        cmd,
                                        output,
                                        device.get('model', ''),
                                        resolved_profile=resolved_profile,
                                    )
                                    inspection_results.update(parsed)
                                except (DeviceLostError, JumpedDeviceLostError, StoppedByUser):
                                    raise  # the device is gone or stopped: fail it
                                except Exception as e:
                                    self.logger.error("명령어 실행 실패 (%s - %s): %s", cmd, device['ip'], e)
                                    inspection_results[f"error_{cmd}"] = str(e)
                            if not still_there and not self._is_cancelled():
                                # The last command got no answer. Press Enter: a
                                # device that is gone must not look inspected.
                                try:
                                    answer_check.ask(custom_handler, "")
                                except StoppedByUser:
                                    raise
                                except Exception as e:
                                    raise DeviceLostError(
                                        "점검 도중 장비가 응답을 멈췄습니다. 장비와 회선 상태를 확인하세요."
                                    ) from e
                            if commands and len(unanswered) == len(commands):
                                return device, {
                                    "error": f"점검 명령 {len(commands)}개가 모두 실패했습니다: {unanswered[0]}"
                                }

                        if on_phase_complete and inspection_mode:
                            on_phase_complete('inspection')

                        if custom_commands:
                            self._print_cli_status(f"[{device['ip']}] 사용자 명령 {len(custom_commands)}개 실행 시작")
                            for idx, cmd in enumerate(custom_commands, start=1):
                                if self._is_cancelled():
                                    return device, {"error": "작업이 취소되었습니다."}
                                try:
                                    self._print_cli_status(
                                        f"[{device['ip']}] 사용자 명령 실행 {idx}/{len(custom_commands)}: {cmd}"
                                    )
                                    commands_sent = True
                                    try:
                                        output = answer_check.ask(custom_handler, cmd)
                                    except DeviceLostError as e:
                                        if idx < len(custom_commands) or not answer_check.closes_session(cmd):
                                            raise
                                        output = e.output
                                    if self._answer_was_cut_short(custom_handler):
                                        return device, {"error": "작업이 취소되었습니다."}
                                    inspection_results[f"command_{idx}"] = cmd
                                    inspection_results[f"command_{idx}_output_preview"] = (output or "")[:500]
                                    inspection_results.setdefault("_custom_command_outputs", []).append(
                                        {"index": idx, "command": cmd, "output": output or ""}
                                    )
                                except JumpedDeviceLostError:
                                    raise
                                except Exception as e:
                                    self.logger.error("사용자 명령 실행 실패 (%s - %s번째): %s", device['ip'], idx, e)
                                    return device, {"error": self._command_stop_message(e, idx, len(custom_commands))}

                        if backup_mode:
                            if self._is_cancelled():
                                return device, {"error": "작업이 취소되었습니다."}
                            backup_cmd = self._get_backup_command(
                                device['vendor'],
                                device['os'],
                                device.get('model', ''),
                                resolved_profile=resolved_profile,
                            )
                            if backup_cmd:
                                try:
                                    self._print_cli_status(f"[{device['ip']}] 백업 명령 실행: {backup_cmd}")
                                    backup_output = answer_check.ask(custom_handler, backup_cmd, timeout=10)
                                    if self._answer_was_cut_short(custom_handler):
                                        return device, {"error": "작업이 취소되었습니다."}
                                    inspection_results["backup_file"] = self._save_backup(
                                        device, backup_cmd, backup_output, custom_handler
                                    )
                                except StoppedByUser as e:
                                    if not inspection_mode:
                                        raise
                                    # The finished inspection is kept.
                                    inspection_results["backup_error"] = str(e)
                                except JumpedDeviceLostError:
                                    raise
                                except DeviceLostError as e:
                                    self.logger.error("백업 실패 (%s): %s", device['ip'], e)
                                    inspection_results["backup_error"] = (
                                        f"설정을 받던 중 {e}. 반쪽 설정은 저장하지 않았습니다."
                                    )
                                except Exception as e:
                                    self.logger.error("백업 실패 (%s): %s", device['ip'], e)
                                    inspection_results["backup_error"] = str(e)

                        if on_phase_complete and backup_mode:
                            on_phase_complete('backup')
                        
                        if custom_commands:
                            inspection_results.update(
                                self._store_custom_command_outputs(
                                    device,
                                    inspection_results.pop("_custom_command_outputs", []),
                                )
                            )
                        return device, inspection_results
                    except StoppedByUser as e:
                        return device, {"error": str(e)}
                    except Exception as e:
                        self.logger.error("커스텀 핸들러 실행 실패 (%s): %s", device['ip'], e)
                        if isinstance(e, (LegacySSHError, IncompatiblePeer)):
                            return device, {"error": self._ssh_stop_message(device, e)}
                        if isinstance(e, JumpHostError) and not e.retryable:
                            return device, {"error": str(e)}
                        if isinstance(e, EnableRefusedError):
                            # Asking again with the same password could lock the account.
                            return device, {"error": str(e)}
                        if commands_sent:
                            return device, {"error": self._after_commands_message(e)}
                        retry_count += 1
                        
                        with open(session_log_file, 'a', encoding='utf-8') as log:
                            log.write(f"\n{'='*50}\n")
                            log.write(f"커스텀 핸들러 실행 실패 ({retry_count}) - {datetime.now()}\n")
                            log.write(f"오류: {str(e)}\n")
                            log.write(f"{'='*50}\n\n")
                        
                        if retry_count < self.max_retries:
                            if self._wait_or_cancel(2 ** retry_count):
                                return device, {"error": "작업이 취소되었습니다."}
                            try_again = True
                            continue
                        elif isinstance(e, (JumpHostError, DeviceLostError)):
                            return device, {"error": str(e)}
                        else:
                            return device, {"error": f"커스텀 핸들러 실행 실패: {str(e)}"}
                    finally:
                        if handler_connected:
                            try:
                                custom_handler.disconnect()
                                # Only a device that is signed in to again at once needs a
                                # moment: for another try, or as the jump host of others.
                                if try_again or device['ip'] in getattr(self, "_jump_host_ips", ()):
                                    self._wait_or_cancel(self.reconnect_cooldown)
                            except Exception as disconnect_error:
                                self.logger.debug(
                                    "커스텀 핸들러 종료 중 경고 (%s): %s",
                                    device['ip'],
                                    disconnect_error,
                                )
                else:
                    device_type, _named_by_profile = choose_netmiko_driver(
                        resolved_profile, device['connection_type']
                    )
                    if not netmiko_supports(device_type):
                        # Retrying cannot help: say what to change instead.
                        problem = find_connection_problem(device, resolved_profile, trial=is_trial)
                        return device, {"error": str(problem)}

                    safe_device = {
                        'ip': str(device['ip']),
                        'vendor': str(device['vendor']),
                        'os': str(device['os']),
                        'username': str(device.get('username', '')),
                        'password': str(device['password']),
                        'port': int(device['port']),
                        'connection_type': str(device['connection_type'])
                    }
                    
                    if 'enable_password' in device and device['enable_password']:
                        safe_device['enable_password'] = str(device['enable_password'])
                    
                    connection_params = {
                        'device_type': str(device_type),
                        'host': str(safe_device['ip']),
                        'username': str(safe_device['username']),
                        'password': str(safe_device['password']),
                        'port': int(safe_device['port']),
                        'secret': str(safe_device.get('enable_password') or safe_device['password']),
                        'timeout': int(self.timeout),
                        'session_log': str(session_log_file),
                        'fast_cli': False
                    }
                    try:
                        with ConnectHandler(compat_device=device, **connection_params) as conn:
                            self._print_cli_status(f"[{device['ip']}] Netmiko 연결 완료 ({device_type})")
                            enable_over_netmiko(conn, device)
                            try:
                                if not conn.check_enable_mode():
                                    enable_secret = safe_device.get('enable_password') or safe_device.get('password')
                                    self.logger.warning(
                                        "enable 모드 미진입 감지: %s (%s)", device['ip'], device_type
                                    )
                                    if enable_secret:
                                        output = conn.send_command_timing("enable")
                                        if "Password" in output or "password" in output:
                                            conn.send_command_timing(enable_secret)
                                    if not conn.check_enable_mode():
                                        self.logger.warning(
                                            "enable 모드 진입 실패: %s (%s)", device['ip'], device_type
                                        )
                            except Exception as e:
                                self.logger.warning(
                                    "enable 모드 확인/재시도 실패: %s (%s) - %s", device['ip'], device_type, e
                                )
                            shell = PromptedCommands(conn, None if custom_commands else self._is_cancelled)
                            if not (device['vendor'].lower() == 'axgate' and device['os'].lower() == 'axgate'):
                                shell.apply('terminal length 0')
                            
                            inspection_results = {}
                            if inspection_mode:
                                commands = self._get_device_commands(
                                    device['vendor'],
                                    device['os'],
                                    device.get('model', ''),
                                    resolved_profile=resolved_profile,
                                )
                                self._print_cli_status(f"[{device['ip']}] 점검 명령 {len(commands)}개 실행 시작")
                                for idx, cmd in enumerate(commands, start=1):
                                    if self._is_cancelled():
                                        return device, {"error": "작업이 취소되었습니다."}
                                    self._print_cli_status(f"[{device['ip']}] 점검 명령 실행 {idx}/{len(commands)}: {cmd}")
                                    output = shell.run(cmd, read_timeout=30)
                                    parsed = self._parse_command_output(
                                        device['vendor'],
                                        device['os'],
                                        cmd,
                                        output,
                                        device.get('model', ''),
                                        resolved_profile=resolved_profile,
                                    )
                                    inspection_results.update(parsed)

                            if on_phase_complete and inspection_mode:
                                on_phase_complete('inspection')

                            if custom_commands:
                                self._print_cli_status(f"[{device['ip']}] 사용자 명령 {len(custom_commands)}개 실행 시작")
                                for idx, cmd in enumerate(custom_commands, start=1):
                                    if self._is_cancelled():
                                        return device, {"error": "작업이 취소되었습니다."}
                                    self._print_cli_status(
                                        f"[{device['ip']}] 사용자 명령 실행 {idx}/{len(custom_commands)}: {cmd}"
                                    )
                                    commands_sent = True
                                    try:
                                        output = shell.type(cmd, read_timeout=30)
                                    except Exception as e:
                                        ended = answer_check.connection_ended(e)
                                        if not ended or idx < len(custom_commands) or not answer_check.closes_session(cmd):
                                            return device, {
                                                "error": self._command_stop_message(e, idx, len(custom_commands))
                                            }
                                        output = ""
                                    inspection_results[f"command_{idx}"] = cmd
                                    inspection_results[f"command_{idx}_output_preview"] = (output or "")[:500]
                                    inspection_results.setdefault("_custom_command_outputs", []).append(
                                        {"index": idx, "command": cmd, "output": output or ""}
                                    )
                            
                            if backup_mode:
                                if self._is_cancelled():
                                    return device, {"error": "작업이 취소되었습니다."}
                                backup_cmd = self._get_backup_command(
                                    device['vendor'],
                                    device['os'],
                                    device.get('model', ''),
                                    resolved_profile=resolved_profile,
                                )
                                if backup_cmd:
                                    self._print_cli_status(f"[{device['ip']}] 백업 명령 실행: {backup_cmd}")
                                    try:
                                        backup_output = shell.run(backup_cmd, read_timeout=BACKUP_READ_TIMEOUT)
                                    except StoppedByUser as e:
                                        if not inspection_mode:
                                            raise
                                        # The finished inspection is kept.
                                        inspection_results["backup_error"] = str(e)
                                    else:
                                        try:
                                            inspection_results["backup_file"] = self._save_backup(
                                                device, backup_cmd, backup_output
                                            )
                                        except ValueError as e:
                                            self.logger.error("백업 실패 (%s): %s", device['ip'], e)
                                            inspection_results["backup_error"] = str(e)

                            if on_phase_complete and backup_mode:
                                on_phase_complete('backup')

                            if custom_commands:
                                inspection_results.update(
                                    self._store_custom_command_outputs(
                                        device,
                                        inspection_results.pop("_custom_command_outputs", []),
                                    )
                                )
                            return device, inspection_results
                    except StoppedByUser as e:
                        return device, {"error": str(e)}
                    except Exception as e:
                        if isinstance(e, (LegacySSHError, IncompatiblePeer)):
                            return device, {"error": self._ssh_stop_message(device, e)}
                        if isinstance(e, EnableRefusedError):
                            return device, {"error": str(e)}
                        if commands_sent:
                            return device, {"error": self._after_commands_message(e)}
                        retry_count += 1
                        self.logger.warning("Netmiko 연결 시도 %d 실패 (%s): %s", retry_count, device['ip'], e)
                        if retry_count >= self.max_retries:
                            return device, {"error": f"Netmiko 연결 실패: {str(e)}"}
                        if self._wait_or_cancel(2 ** retry_count):
                            return device, {"error": "작업이 취소되었습니다."}
                        continue
            except Exception as e:
                if commands_sent:
                    return device, {"error": self._after_commands_message(e)}
                retry_count += 1
                self.logger.warning("연결 시도 %d 실패 (%s): %s", retry_count, device['ip'], e)
                
                with open(session_log_file, 'a', encoding='utf-8') as log:
                    log.write(f"\n{'='*50}\n")
                    log.write(f"연결 시도 {retry_count} 실패 - {datetime.now()}\n")
                    log.write(f"오류: {str(e)}\n")
                    log.write(f"{'='*50}\n\n")
                
                if retry_count < self.max_retries:
                    if self._wait_or_cancel(2 ** retry_count):
                        return device, {"error": "작업이 취소되었습니다."}
                    continue
                else:
                    return device, {"error": f"최종 연결 실패: {str(e)}"}
    
    def load_devices(self, devices: list[dict]):
        for idx, device in enumerate(devices, start=1):
            device['device_index'] = idx
        self.devices = devices

    # -- jump hosts ---------------------------------------------------------
    def _jump_state(self) -> threading.local:
        state = self.__dict__.get("_jump_local")
        if state is None:
            state = threading.local()
            self._jump_local = state
        return state

    def _jump_logins_state(self) -> JumpHostLogins:
        logins = self.__dict__.get("_jump_logins")
        if logins is None:
            with _JUMP_LOGINS_LOCK:
                logins = self.__dict__.get("_jump_logins")
                if logins is None:
                    logins = JumpHostLogins()
                    self._jump_logins = logins
        return logins

    def _jump_session(self, spec: JumpHostSpec) -> JumpHostSession:
        """The jump host session of the current device group (one per thread).

        It has no log file of its own; each device points it at its own
        session log while it uses the session.
        """
        state = self._jump_state()
        sessions = getattr(state, "sessions", None)
        if sessions is None:
            sessions = {}
            state.sessions = sessions
        session = sessions.get(spec.key)
        if session is None:
            session = JumpHostSession(
                spec,
                self.timeout,
                status=self._print_cli_status,
                max_connect_failures=self.max_retries,
                logins=self._jump_logins_state(),
            )
            sessions[spec.key] = session
        return session

    def _close_jump_sessions(self) -> None:
        state = self._jump_state()
        sessions = getattr(state, "sessions", None) or {}
        for session in sessions.values():
            try:
                session.close()
            except Exception as exc:
                self.logger.debug("경유 장비 세션 종료 중 경고: %s", exc)
        state.sessions = {}

    def _device_groups(self) -> list[list[dict]]:
        """Split the devices into groups that each run on one worker.

        A device without a jump host is a group of its own, as before. The
        devices behind one jump host are cut, in list order, into at most
        ``jump_sessions_per_host`` blocks of nearly equal size (six devices
        and three sessions: 1-2, 3-4, 5-6), so every device belongs to exactly
        one group. Each group runs its devices one after another over its own
        jump host session. When the jump host is
        itself in the list, the first of its groups inspects it before
        opening a jump host session, so the jump host never has more
        sessions at once than that number.
        """
        per_host = max(1, int(getattr(self, "jump_sessions_per_host", 1) or 1))
        jump_hosts = {
            spec.host
            for spec in (jump_spec_from_device(device) for device in self.devices)
            if spec is not None
        }
        self._jump_host_ips = jump_hosts
        # In list order: a direct device (its own group) or a jump host IP.
        order: list[list[dict] | str] = []
        behind: dict[str, list[dict]] = {}
        jump_host_rows: dict[str, list[dict]] = {}
        for device in self.devices:
            spec = jump_spec_from_device(device)
            ip = str(device.get('ip', '')).strip()
            host = spec.host if spec is not None else (ip if ip in jump_hosts else "")
            if not host:
                order.append([device])
                continue
            if host not in behind:
                behind[host] = []
                order.append(host)
            if spec is None:
                jump_host_rows.setdefault(host, []).append(device)
            else:
                behind[host].append(device)

        groups: list[list[dict]] = []
        for item in order:
            if isinstance(item, list):
                groups.append(item)
                continue
            devices = behind[item]
            count = max(1, min(per_host, len(devices)))
            size, extra = divmod(len(devices), count)
            blocks: list[list[dict]] = []
            start = 0
            for index in range(count):
                end = start + size + (1 if index < extra else 0)
                blocks.append(devices[start:end])
                start = end
            blocks[0][:0] = jump_host_rows.get(item, [])
            groups.extend(blocks)
        return groups

    def _dispatch(
        self, worker: Callable[[dict], dict]
    ) -> Iterator[tuple[dict, dict | None, Exception | None]]:
        """Run ``worker`` for every device and yield each one as it finishes."""
        finished: queue.Queue = queue.Queue()

        def run_group(group: list[dict]) -> None:
            # Every device of the group must be reported exactly once, or the
            # loop below would wait forever.
            reported = 0
            try:
                self._jump_state().in_group = True
                for device in group:
                    if self._is_cancelled():
                        outcome = (device, None, RuntimeError("작업이 취소되었습니다."))
                    else:
                        try:
                            outcome = (device, worker(device), None)
                        except Exception as exc:
                            outcome = (device, None, exc)
                    finished.put(outcome)
                    reported += 1
            except BaseException as exc:
                for device in group[reported:]:
                    finished.put((device, None, RuntimeError(f"장비 묶음 실행 중단: {exc}")))
                reported = len(group)
                if not isinstance(exc, Exception):
                    raise
            finally:
                for device in group[reported:]:
                    finished.put((device, None, RuntimeError("장비 묶음 실행 중단")))
                try:
                    self._jump_state().in_group = False
                    self._close_jump_sessions()
                except Exception as exc:
                    self.logger.debug("경유 장비 세션 정리 중 경고: %s", exc)

        submitted = 0
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            for group in self._device_groups():
                if self._is_cancelled():
                    break
                executor.submit(run_group, group)
                submitted += len(group)
            for _ in range(submitted):
                yield finished.get()

    def get_device_profiles(self) -> list[dict[str, object]]:
        """대시보드에 전달할 장비 프로파일(IP, 벤더, OS, 명령어 수)을 반환합니다."""
        profiles: list[dict[str, object]] = []
        for device in self.devices:
            vendor = str(device.get("vendor", "")).strip()
            os_name = str(device.get("os", "")).strip()
            model = str(device.get("model", "")).strip()
            profile = self._resolve_device_profile(device)
            cmd_count = len(
                self._get_device_commands(
                    vendor,
                    os_name,
                    model,
                    resolved_profile=profile,
                )
            )
            has_backup = bool(
                self._get_backup_command(
                    vendor,
                    os_name,
                    model,
                    resolved_profile=profile,
                )
            )
            profiles.append({
                "ip": device["ip"],
                "vendor": vendor,
                "os": os_name,
                "model": model,
                "command_count": cmd_count,
                "has_backup": has_backup,
                "model_profile_matched": profile.model_matched,
            })
        return profiles

    def _format_progress_bar(self, completed: int, total: int, width: int = 24) -> str:
        """진행률 표시를 ASCII 바 형태로 생성합니다."""
        if total <= 0:
            return f"[{'-' * width}] 0/0 (0%)"
        filled = int(width * completed / total)
        bar = "#" * filled + "-" * (width - filled)
        percent = int((completed / total) * 100)
        return f"[{bar}] {completed}/{total} ({percent}%)"

    def _print_cli_status(self, message: str) -> None:
        """로그 레벨과 무관하게 CLI에 진행 상황을 출력합니다."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        thread_name = threading.current_thread().name
        self._emit_status_event(
            "log",
            message=message,
            timestamp=timestamp,
            thread=thread_name,
        )

        if self.status_callback:
            return

        with self.cli_lock:
            sys.stdout.write(f"{timestamp} [{thread_name}] {message}\n")
            sys.stdout.flush()

    def _emit_status_event(self, event_type: str, **payload: object) -> None:
        """상태 콜백으로 이벤트를 전달합니다."""
        if not self.status_callback:
            return
        try:
            event: dict[str, object] = {"type": event_type}
            event.update(payload)
            self.status_callback(event)
        except Exception as e:
            self.logger.debug("상태 콜백 전달 실패: %s", e)

    def _print_pipeline_progress(
        self,
        insp_done: int,
        insp_total: int,
        bkup_done: int,
        bkup_total: int,
        stage: str,
        device_ip: str,
        status_msg: str,
    ) -> None:
        """파이프라인 진행률을 점검/백업 분리하여 표시합니다."""
        insp_bar = self._format_progress_bar(insp_done, insp_total, width=20)
        bkup_bar = self._format_progress_bar(bkup_done, bkup_total, width=20)
        self._print_cli_status(
            f"점검: {insp_bar} | 백업: {bkup_bar} | [{stage}] {device_ip}: {status_msg}"
        )

    def inspect_devices(self, backup_only: bool = False):
        """네트워크 장비를 점검하고 결과를 저장합니다."""
        if backup_only:
            self.logger.info("장비 백업 시작")
            self._print_cli_status("장비 백업을 시작합니다.")
        else:
            self.logger.info("장비 점검 시작")
            self._print_cli_status("장비 점검을 시작합니다.")
            
        total_devices = len(self.devices)
        completed_devices = 0
        success_count = 0
        fail_count = 0
        self._print_cli_status(f"총 장비 수: {total_devices}대")
        
        worker = self._backup_device if backup_only else self._inspect_device
        for device, outcome, failure in self._dispatch(worker):
            status_message = "성공"
            result = None
            try:
                if failure is not None:
                    raise failure
                result = outcome
                with self.results_lock:
                    self.results.append(result)
                if result.get('status') == 'error':
                    status_message = f"실패 - 오류: {result.get('error_message', '알 수 없는 오류')}"
            except Exception as e:
                self.logger.error("장비 처리 중 오류 발생: %s - %s", device['ip'], e)
                with self.results_lock:
                    self.results.append({
                        'ip': device['ip'],
                        'vendor': device['vendor'],
                        'os': device['os'],
                        'status': 'error',
                        'error_message': str(e)
                    })
                status_message = f"실패 - 오류: {str(e)}"
            finally:
                completed_devices += 1
                is_success = status_message.startswith("성공")
                if is_success:
                    success_count += 1
                else:
                    fail_count += 1
                elapsed_sec = result.get('_elapsed_seconds', 0) if isinstance(result, dict) else 0
                self._emit_status_event(
                    "device_complete",
                    success=is_success,
                    ip=device['ip'],
                    vendor=device.get('vendor', ''),
                    os=device.get('os', ''),
                    elapsed_seconds=elapsed_sec,
                )
                progress = self._format_progress_bar(completed_devices, total_devices)
                self.logger.info("진행 상황: %s | IP: %s | 상태: %s", progress, device['ip'], status_message)
                self._print_cli_status(
                    f"진행: {progress} | IP: {device['ip']} | 상태: {status_message} | 성공 {success_count} / 실패 {fail_count}"
                )

        with self.results_lock:
            device_order = {device['ip']: i for i, device in enumerate(self.devices)}
            self.results.sort(key=lambda r: device_order.get(r.get('ip'), float('inf')))
        
        if backup_only:
            self.logger.info("장비 백업 완료")
            self._print_cli_status(f"장비 백업 완료 (성공 {success_count} / 실패 {fail_count})")
        else:
            self.logger.info("장비 점검 완료")
            self._print_cli_status(f"장비 점검 완료 (성공 {success_count} / 실패 {fail_count})")

    def run_custom_commands(self, commands_by_device: dict[str, list[str]]):
        """사용자 명령어 목록을 장비에 순차 실행합니다."""
        self.logger.info("사용자 명령 실행 시작")
        self._print_cli_status("사용자 명령 실행을 시작합니다.")

        missing_devices = [
            str(device.get('ip', '')).strip()
            for device in self.devices
            if str(device.get('ip', '')).strip() not in commands_by_device
        ]
        if missing_devices:
            raise ValueError(
                "장비별 사용자 명령을 찾을 수 없습니다: "
                + ", ".join(missing_devices)
            )

        total_devices = len(self.devices)
        completed_devices = 0
        success_count = 0
        fail_count = 0
        self._print_cli_status(f"총 장비 수: {total_devices}대")

        def worker(device: dict) -> dict:
            return self._run_custom_commands_device(
                device, commands_by_device[str(device.get('ip', '')).strip()]
            )

        for device, outcome, failure in self._dispatch(worker):
            status_message = "성공"
            result = None
            try:
                if failure is not None:
                    raise failure
                result = outcome
                with self.results_lock:
                    self.results.append(result)
                if result.get('status') == 'error':
                    status_message = f"실패 - 오류: {result.get('error_message', '알 수 없는 오류')}"
            except Exception as e:
                self.logger.error("장비 처리 중 오류 발생: %s - %s", device['ip'], e)
                with self.results_lock:
                    self.results.append({
                        'ip': device['ip'],
                        'vendor': device['vendor'],
                        'os': device['os'],
                        'status': 'error',
                        'error_message': str(e)
                    })
                status_message = f"실패 - 오류: {str(e)}"
            finally:
                completed_devices += 1
                is_success = status_message.startswith("성공")
                if is_success:
                    success_count += 1
                else:
                    fail_count += 1
                elapsed_sec = result.get('_elapsed_seconds', 0) if isinstance(result, dict) else 0
                self._emit_status_event(
                    "device_complete",
                    success=is_success,
                    ip=device['ip'],
                    vendor=device.get('vendor', ''),
                    os=device.get('os', ''),
                    elapsed_seconds=elapsed_sec,
                )
                progress = self._format_progress_bar(completed_devices, total_devices)
                self.logger.info("진행 상황: %s | IP: %s | 상태: %s", progress, device['ip'], status_message)
                self._print_cli_status(
                    f"진행: {progress} | IP: {device['ip']} | 상태: {status_message} | 성공 {success_count} / 실패 {fail_count}"
                )

        with self.results_lock:
            device_order = {device['ip']: i for i, device in enumerate(self.devices)}
            self.results.sort(key=lambda r: device_order.get(r.get('ip'), float('inf')))

        self.logger.info("사용자 명령 실행 완료")
        self._print_cli_status(f"사용자 명령 실행 완료 (성공 {success_count} / 실패 {fail_count})")
            
    def inspect_and_backup_devices(self):
        """네트워크 장비를 단일 연결로 점검 후 백업합니다."""
        self.logger.info("장비 점검 및 백업 시작")
        self._print_cli_status("장비 점검 및 백업을 시작합니다.")
        total_devices = len(self.devices)
        self._print_cli_status(f"총 장비 수: {total_devices}대")

        inspection_done = 0
        backup_total = 0
        backup_done = 0
        counter_lock = threading.Lock()
        combined_results: dict[str, dict] = {}

        def on_inspection_done(ip: str, success: bool) -> None:
            nonlocal inspection_done, backup_total
            with counter_lock:
                inspection_done += 1
                if success:
                    backup_total += 1
                self._print_pipeline_progress(
                    inspection_done, total_devices,
                    backup_done, backup_total,
                    "점검완료" if success else "점검실패", ip,
                    "백업 진행 중" if success else "점검 실패"
                )

        def on_backup_done(ip: str, success: bool) -> None:
            nonlocal backup_done
            with counter_lock:
                backup_done += 1
                self._print_pipeline_progress(
                    inspection_done, total_devices,
                    backup_done, backup_total,
                    "백업완료" if success else "백업실패", ip,
                    "성공" if success else "실패"
                )

        def worker(device: dict) -> dict:
            return self._inspect_and_backup_device(
                device, on_inspection_done, on_backup_done
            )

        for device, outcome, failure in self._dispatch(worker):
            ip = device['ip']
            try:
                if failure is not None:
                    raise failure
                result = outcome
            except Exception as e:
                self.logger.error("점검+백업 처리 중 오류: %s - %s", ip, e)
                result = {
                    'ip': ip,
                    'vendor': device['vendor'],
                    'os': device['os'],
                    'status': 'error',
                    'error_message': str(e),
                    'inspection_results': {},
                    'backup_file': '',
                    '_elapsed_seconds': 0,
                }

            combined_results[ip] = {
                'ip': ip,
                'vendor': result.get('vendor', device['vendor']),
                'os': result.get('os', device['os']),
                'status': result.get('status', 'success'),
                'error_message': result.get('error_message', ''),
                'inspection_results': result.get('inspection_results', {}),
                'backup_file': result.get('backup_file', ''),
            }

            self._emit_status_event(
                "device_complete",
                success=result.get('status') != 'error',
                ip=ip,
                vendor=device.get('vendor', ''),
                os=device.get('os', ''),
                elapsed_seconds=result.get('_elapsed_seconds', 0),
            )

        with self.results_lock:
            device_order = {d['ip']: i for i, d in enumerate(self.devices)}
            self.results = list(combined_results.values())
            self.results.sort(key=lambda r: device_order.get(r.get('ip'), float('inf')))

        success_count = sum(1 for result in self.results if result.get('status') != 'error')
        fail_count = len(self.results) - success_count

        self.logger.info("장비 점검 및 백업 완료")
        self._print_cli_status(
            f"장비 점검 및 백업 완료 (성공 {success_count} / 실패 {fail_count})"
        )

    def _inspect_and_backup_device(
        self,
        device: dict,
        on_inspection_done: Callable[[str, bool], None] | None = None,
        on_backup_done: Callable[[str, bool], None] | None = None,
    ) -> dict:
        """단일 SSH 연결로 점검 후 백업을 수행합니다."""
        _start = time.monotonic()
        device_index = device.get('device_index', 'NA')
        threading.current_thread().name = f"Device-{device_index}"
        ip = device['ip']
        self.logger.info("장비 점검+백업 시작: %s", ip)
        self._print_cli_status(f"[{ip}] 점검+백업 시작")

        result: dict = {
            'ip': ip,
            'vendor': device['vendor'],
            'os': device['os'],
            'status': 'success',
            'error_message': '',
            'inspection_results': {},
            'backup_file': ''
        }

        inspection_reported = False

        def phase_callback(phase: str) -> None:
            nonlocal inspection_reported
            if phase == 'inspection' and not inspection_reported:
                inspection_reported = True
                if on_inspection_done:
                    on_inspection_done(ip, True)

        try:
            device, connection_results = self._connect_to_device(
                device,
                inspection_mode=True,
                backup_mode=True,
                on_phase_complete=phase_callback,
            )

            if 'error' in connection_results:
                result['status'] = 'error'
                result['error_message'] = with_action_hint(connection_results['error'])
                if not inspection_reported and on_inspection_done:
                    on_inspection_done(ip, False)
                return result

            result['inspection_results'] = {
                k: v for k, v in connection_results.items()
                if k not in ('backup_file', 'backup_error')
            }

            if 'backup_file' in connection_results:
                result['backup_file'] = connection_results['backup_file']
                if on_backup_done:
                    on_backup_done(ip, True)
            elif 'backup_error' in connection_results:
                result['status'] = 'error'
                result['error_message'] = f"백업: {connection_results['backup_error']}"
                if on_backup_done:
                    on_backup_done(ip, False)
            else:
                if on_backup_done:
                    on_backup_done(ip, True)

            self.logger.info("장비 점검+백업 완료: %s", ip)
            self._print_cli_status(f"[{ip}] 점검+백업 완료")
            return result

        except Exception as e:
            self.logger.error("장비 점검+백업 중 오류: %s - %s", ip, e)
            result['status'] = 'error'
            result['error_message'] = str(e)
            if not inspection_reported and on_inspection_done:
                on_inspection_done(ip, False)
            return result
        finally:
            result['_elapsed_seconds'] = time.monotonic() - _start

    def _inspect_device(self, device: dict, session_log_suffix: str | None = None) -> dict:
        """단일 장비를 점검합니다."""
        _start = time.monotonic()
        device_index = device.get('device_index', 'NA')
        threading.current_thread().name = f"Device-{device_index}:Inspect"
        self.logger.info("장비 점검 시작: %s", device['ip'])
        self._print_cli_status(f"[{device['ip']}] 점검 시작")
        result = {
            'ip': device['ip'],
            'vendor': device['vendor'],
            'os': device['os'],
            'status': 'success',
            'error_message': '',
            'inspection_results': {}
        }
        
        try:
            device, inspection_results = self._connect_to_device(
                device,
                inspection_mode=True,
                backup_mode=False,
                session_log_suffix=session_log_suffix
            )
            
            if 'error' in inspection_results:
                result['status'] = 'error'
                result['error_message'] = with_action_hint(inspection_results['error'])
                return result
                
            result['inspection_results'] = inspection_results
            
            self.logger.info("장비 점검 완료: %s", device['ip'])
            self._print_cli_status(f"[{device['ip']}] 점검 완료")
            return result

        except Exception as e:
            self.logger.error("장비 점검 중 오류 발생: %s - %s", device['ip'], e)
            result['status'] = 'error'
            result['error_message'] = str(e)
            return result
        finally:
            result['_elapsed_seconds'] = time.monotonic() - _start

    def _run_custom_commands_device(
        self,
        device: dict,
        commands: list[str],
        session_log_suffix: str | None = None
    ) -> dict:
        """단일 장비에 사용자 명령어를 실행합니다."""
        _start = time.monotonic()
        device_index = device.get('device_index', 'NA')
        threading.current_thread().name = f"Device-{device_index}:Cmds"
        self.logger.info("사용자 명령 실행 시작: %s", device['ip'])
        self._print_cli_status(f"[{device['ip']}] 사용자 명령 실행 시작")
        result = {
            'ip': device['ip'],
            'vendor': device['vendor'],
            'os': device['os'],
            'status': 'success',
            'error_message': '',
            'inspection_results': {}
        }

        try:
            device, command_results = self._connect_to_device(
                device,
                inspection_mode=False,
                backup_mode=False,
                session_log_suffix=session_log_suffix,
                custom_commands=commands
            )

            if 'error' in command_results:
                result['status'] = 'error'
                result['error_message'] = with_action_hint(command_results['error'])
                return result

            result['inspection_results'] = command_results

            self.logger.info("사용자 명령 실행 완료: %s", device['ip'])
            self._print_cli_status(f"[{device['ip']}] 사용자 명령 실행 완료")
            return result

        except Exception as e:
            self.logger.error("사용자 명령 실행 중 오류 발생: %s - %s", device['ip'], e)
            result['status'] = 'error'
            result['error_message'] = str(e)
            return result
        finally:
            result['_elapsed_seconds'] = time.monotonic() - _start

    def _backup_device(self, device: dict, session_log_suffix: str | None = None) -> dict:
        """단일 장비를 백업합니다."""
        _start = time.monotonic()
        device_index = device.get('device_index', 'NA')
        threading.current_thread().name = f"Device-{device_index}:Backup"
        self.logger.info("장비 백업 시작: %s", device['ip'])
        self._print_cli_status(f"[{device['ip']}] 백업 시작")
        result = {
            'ip': device['ip'],
            'vendor': device['vendor'],
            'os': device['os'],
            'status': 'success',
            'error_message': '',
            'backup_file': ''
        }
        
        try:
            device, connection_results = self._connect_to_device(
                device,
                inspection_mode=False,
                backup_mode=True,
                session_log_suffix=session_log_suffix
            )
            
            if 'error' in connection_results:
                result['status'] = 'error'
                result['error_message'] = with_action_hint(connection_results['error'])
                return result
            
            if 'backup_error' in connection_results:
                result['status'] = 'error'
                result['error_message'] = connection_results['backup_error']
                return result
                
            if 'backup_file' in connection_results:
                result['backup_file'] = connection_results['backup_file']
            
            self.logger.info("장비 백업 완료: %s", device['ip'])
            self._print_cli_status(f"[{device['ip']}] 백업 완료")
            return result

        except Exception as e:
            self.logger.error("장비 백업 중 오류 발생: %s - %s", device['ip'], e)
            result['status'] = 'error'
            result['error_message'] = str(e)
            return result
        finally:
            result['_elapsed_seconds'] = time.monotonic() - _start
