"""
Network Device Inspection Tool - Ubiquoss Module

Ubiquoss 장비의 명령어, 파싱 규칙, 핸들러 클래스를 제공합니다.
지원 OS: e4020
"""

from core import telnet_compat as telnetlib
import time
import logging
from vendors.base import CustomDeviceHandler, register_handler, telnet_login
from core.ssh_compat import CompatibleSSHClient
import re

logger = logging.getLogger(__name__)

# Ubiquoss 장비 점검 명령어 정의
UBIQUOSS_INSPECTION_COMMANDS = {
    'ubiquoss': {
        'e4020': [
            'show running-config', # Hostname
            'show system',         # Model, Serial Number, S/W Version
            'show cpu usage',      # CPU Usage (명령어 확인)
            'show memory usage', # Memory Usage (명령어 변경)
            'show environment temperature', # Temperature, Fan (온도와 팬 명령어가 동일하여 분리 필요 - 팬은 cooling으로 변경)
            'show environment cooling',     # Fan Status
            'show environment power',       # Power Status
            'show uptime'          # Uptime
        ]
    }
}

# Ubiquoss 장비 설정 백업 명령어 정의
UBIQUOSS_BACKUP_COMMANDS = {
    'ubiquoss': {
        'e4020': 'show running-config'
    }
}

# --- 새로운 커스텀 파싱 함수들 ---
def parsing_ubiquoss_cpu_usage(output: str) -> str:
    # 예시 출력:
    #   5 min :   3.67%
    match = re.search(r"5 min\s*:\s*(\d+\.\d+)%", output)
    if match:
        cpu_usage = match.group(1)
        return f"{cpu_usage}%" # 숫자만 반환 후 % 추가
    return "Error: CPU 5min average not found"

_WORKING_RE = re.compile(r"(?i)(?:ok|normal|good)\b")
_NOT_INSTALLED_RE = re.compile(r"(?i)(?:not[\s-]*(?:present|installed)|absent|empty|none|n/?a)\b|-+$")


def _summarize_parts(states: list[tuple[str, str]]) -> str:
    """OK, or the numbers of the failed parts; empty when none was listed."""
    if not states:
        return ""
    failed = [
        name for name, state in states
        if not _WORKING_RE.match(state) and not _NOT_INSTALLED_RE.match(state)
    ]
    return "WARN: " + ", ".join(failed) if failed else "OK"


def parsing_ubiquoss_fan_status(output: str) -> str:
    # 예시: fan-module 1
    #         fan-tray 1 fan-status: OK
    #         fan-tray 2 fan-status: FAIL
    module = ""
    states = []
    for line in output.splitlines():
        module_match = re.search(r"fan-module\s+(\d+)", line)
        if module_match:
            module = module_match.group(1)
        status_match = re.search(r"fan-tray\s+(\d+)\s+fan-status:\s*(\S.*)", line)
        if status_match:
            tray, state = status_match.groups()
            states.append((f"{module}-{tray}" if module else tray, state))
    return _summarize_parts(states)


def parsing_ubiquoss_power_status(output: str) -> str:
    # 예시: power-supply 1
    #         power-supply 1 power-input: AC
    #         power-supply 1 power-output-status: FAIL
    # 전원 장치 안의 번호는 항상 1입니다.
    return _summarize_parts([
        (f"{number}-1", state)
        for number, state in re.findall(r"power-supply\s+(\d+)\s+power-output-status:[ \t]*(\S.*)", output)
    ])


# Ubiquoss 장비 출력 파싱 규칙
UBIQUOSS_PARSING_RULES = {
    'ubiquoss': {
        'e4020': {
            'show running-config': {
                'pattern': r"^\s*hostname\s+(\S+)",
                'output_column': 'Hostname',
                'first_match_only': True
            },
            'show system': {
                'patterns': [
                    {
                        'pattern': r"^\s*Model Name\s*:\s*(\S+)",
                        'output_column': 'Model',
                        'first_match_only': True
                    },
                    {
                        'pattern': r"^\s*Serial Number\s*:\s*(\S+)",
                        'output_column': 'Serial Number',
                        'first_match_only': True
                    },
                    {
                        'pattern': r"^\s*S/W Version\s*:\s*(\S+)",
                        'output_column': 'Version',
                        'first_match_only': True
                    }
                ]
            },
            'show cpu usage': {
                'custom_parser': 'parsing_ubiquoss_cpu_usage',
                'output_column': 'CPU Usage'
            },
            'show memory usage': { # 명령어 키 및 파싱 규칙 변경
                'patterns': [
                    {
                        # 예: 506916K total,   245216K used,   261700K free,  51.63% available
                        'pattern': r"(\d+K)\s+total,\s*(\d+K)\s+used,\s*(\d+K)\s+free,\s*(\d+\.\d+)%\s+available",
                        'output_columns': ['Memory Total', 'Memory Used', 'Memory Free', 'Memory Available %'],
                        'first_match_only': True,
                        'process': { # Memory Usage % 계산 추가
                            'type': 'calculate_usage_from_available',
                            'input_column': 'Memory Available %', # 이 값을 사용
                            'output_column': 'Memory Usage'
                        }
                    }
                ]
            },
            'show environment temperature': { # 온도는 이 명령어로
                'pattern': r"^\s*current\s*:\s*(.+)", # "current" 라인에서 콜론 이후 모든 문자열 추출
                'output_column': 'System Temperature',
                'first_match_only': True
            },
            'show environment cooling': { # 팬은 이 명령어로
                'custom_parser': 'parsing_ubiquoss_fan_status',
                'output_column': 'Fan Status'
            },
            'show environment power': {
                'custom_parser': 'parsing_ubiquoss_power_status',
                'output_column': 'Power Status'
            },
            'show uptime': {
                # 예: 0 days, 1 hours, 8 mins, 58 secs since boot
                # 또는 3 hours, 10 mins, 5 secs since boot
                # 또는 10 mins, 5 secs since boot
                # 또는 5 secs since boot
                'pattern': r"((?:\d+\s+days,\s+)?(?:\d+\s+hours,\s+)?(?:\d+\s+mins,\s+)?\d+\s+secs)\s+since boot",
                'output_column': 'Uptime',
                'first_match_only': True
            }
        }
    }
}

@register_handler('ubiquoss', 'e4020', 'ssh')
class UbiquossE4020SSHHandler(CustomDeviceHandler):
    """Ubiquoss E4020 장비 SSH 핸들러"""
    
    def __init__(self, device, timeout=30, session_log_file=None):
        super().__init__(device, timeout, session_log_file)
        self.ssh = None
        self.channel = None
        self.prompt_char = None # 현재 프롬프트 문자 ('>' 또는 '#')
    
    def connect(self):
        """SSH로 장비에 연결"""
        if self.device['connection_type'].lower() != 'ssh':
            raise ValueError("UbiquossE4020SSHHandler는 SSH 연결만 지원합니다")
        
        self.logger.debug("Ubiquoss E4020 SSH 접속 시작: %s", self.device['ip'])
        
        try:
            self.ssh = CompatibleSSHClient(self.device, self.session_log_file)

            self.ssh.connect(
                hostname=self.device['ip'],
                port=int(self.device['port']),
                username=self.device['username'],
                password=self.device['password'],
                timeout=self.timeout,
                allow_agent=False,
                look_for_keys=False
            )

            self.channel = self.ssh.invoke_shell(width=200, height=1000)
            self.channel.settimeout(self.timeout)
            
            self.logger.debug("SSH 셸 호출 후 초기 프롬프트 대기 시작...")
            # 초기 셸 안정화 및 프롬프트 로드 시간 증가
            self._pause(2.5) # 기존 1초에서 2.5초로 늘림
            output = self._read_channel() # 첫번째 읽기

            # 만약 초기 출력이 비어있거나 프롬프트가 없다면 엔터키로 유도
            if not output.strip() or (not output.strip().endswith('>') and not output.strip().endswith('#')):
                self.logger.debug("초기 출력에 프롬프트 없음. 엔터키 전송 시도.")
                self._type("")
                self._pause(1) # 엔터 후 응답 대기
                output += self._read_channel() # 추가 출력 읽기
            
            self.log_output("SSH 초기 접속 및 프롬프트 확인 시도 후 출력", output)

            # 최종 프롬프트 확인
            if output.strip().endswith('>'):
                self.prompt_char = '>'
                self.logger.info("Ubiquoss E4020 SSH 초기 프롬프트 '%s' 확인", self.prompt_char)
                return True
            elif output.strip().endswith('#'):
                self.prompt_char = '#'
                self.logger.info("Ubiquoss E4020 SSH 초기 프롬프트 '%s' 확인 (이미 enable 모드)", self.prompt_char)
                return True
            else:
                self.logger.error("Ubiquoss E4020 SSH 초기 프롬프트를 확인할 수 없습니다. 최종 출력: %s", output)
                raise ConnectionError("Ubiquoss E4020 SSH 초기 프롬프트 확인 실패")

        except Exception as e:
            self.logger.error("Ubiquoss E4020 SSH 접속 실패: %s", e)
            if self.ssh:
                self.ssh.close()
            raise
    
    def _read_channel(self):
        """SSH 채널에서 사용 가능한 모든 데이터 읽기"""
        return self._answers.read(gap=0.05)
    
    def enable(self):
        """특권 모드 진입"""
        self.logger.debug("Ubiquoss E4020 enable 모드 진입 시도: %s", self.device['ip'])
        if self.prompt_char == '#':
            self.logger.info("이미 특권 모드(#)입니다.")
            # 페이징 비활성화 시도 (이미 # 모드일 경우도 대비)
            self._type("terminal length 0")
            self._pause(0.5)
            self.log_output("terminal length 0 시도 (이미 # 모드)", self._read_channel())
            return True

        if self.prompt_char != '>':
            self.logger.error("특권 모드 진입을 위해 사용자 모드(>)여야 합니다.")
            return False
            
        self._type("enable")
        self._pause(0.5) # 명령어 전송 후 대기
        output = self._read_channel()
        self.log_output("enable 명령어 전송 후", output)

        if "password:" in output.lower():
            if not self.enable_secret:
                raise ConnectionError("장비가 enable 비밀번호를 묻는데 enable_password 칸과 password 칸이 모두 비어 있습니다.")
            
            # 비밀번호가 틀리면 여기서 실패로 끝남
            self._enter_enable_password(1, self._read_channel)
        elif not output.strip().endswith('#'):
            self.logger.error("Enable 모드 진입 실패: 'Password:' 프롬프트를 찾을 수 없습니다. 출력: %s", output)
            return False
        
        self.prompt_char = '#'
        self.logger.info("Enable 모드 진입 성공 (# 프롬프트 확인)")
        # 페이징 비활성화 시도
        self._type("terminal length 0") # Ubiquoss에서 이 명령어가 동작하는지 확인 필요
        self._pause(0.5)
        self.log_output("terminal length 0 명령어 실행 시도", self._read_channel())
        return True
    
    def send_command(self, command, timeout=None):
        """명령어 실행 (페이징 처리 포함)"""
        # 실제 timeout은 내부 폴링 로직의 타임아웃에 의해 결정됨
        
        if self.prompt_char != '#':
            self.logger.warning("명령어 실행은 특권 모드(#)에서 권장됩니다.")
            # 비-특권 모드에서도 실행은 허용하나, 결과가 다를 수 있음

        self.log_output(f"명령어 실행: {command}", "")
        self._read_channel() # 이전 출력 버퍼 비우기
        
        self._type(command)
        
        full_output = ""
        # 명령어 에코를 포함하여 첫 출력을 기다림 (답이 끝나면 바로 진행)
        finished = self._pause(0.5)
        full_output += self._read_channel()

        if not finished and not self._answers.at_more:
            # 추가 데이터가 있는지 잠시 더 확인
            time.sleep(0.3) # 최종 데이터 수집을 위한 짧은 대기
            full_output += self._read_channel()
        full_output = self._read_pages(full_output) # --More-- 가 나오면 끝까지 넘김
        
        # 명령어 에코 및 프롬프트 제거
        lines = full_output.splitlines()
        cleaned_lines = []
        
        command_strip = command.strip()
        prompt_char_str = str(self.prompt_char) # None일 경우 대비

        for i, line in enumerate(lines):
            line_strip = line.strip()
            # 명령어 에코 제거 (첫 줄에만 해당 가능성 높음)
            if i == 0 and command_strip == line_strip:
                continue
            # 프롬프트 라인 제거 (마지막 라인일 가능성 높음)
            # 주의: 프롬프트 문자만으로 끝나는지, 아니면 "hostname#" 형태인지 확인 필요
            # 여기서는 단순하게 프롬프트 문자로 끝나는 경우만 고려
            if line_strip.endswith(prompt_char_str) and not line_strip.startswith(prompt_char_str) and len(line_strip) > len(prompt_char_str): # "hostname#"
                 # Check if it's just the prompt or part of the output
                is_prompt_line = True
                # (더 정교한 프롬프트 패턴 확인 로직 추가 가능)
                if is_prompt_line and i == len(lines) -1 : # 마지막 줄의 프롬프트만 제거 시도
                    continue

            # "--More--" 문자열 자체를 포함하는 라인 정리 (이미 스페이스로 넘겼으므로 실제 출력에선 제거)
            if "--More--" in line or " --More--" in line:
                 # --More-- 앞부분만 취하거나, 아예 라인을 버릴 수도 있음. 여기서는 일단 유지하되, 파싱 시 문제될 수 있음.
                 # 더 나은 방법은 --More-- 이전까지만 취하는 것.
                 more_idx = line.find("--More--")
                 if more_idx != -1:
                     cleaned_lines.append(line[:more_idx].rstrip())
                     continue # 다음 라인으로
            
            cleaned_lines.append(line)
            
        result = "\n".join(cleaned_lines)
        # \r 문자 제거 추가
        result = result.replace('\r', '')
        self.log_output("정리된 명령어 결과", result)
        return result
    
    def disconnect(self):
        """SSH 연결 종료"""
        self.logger.debug("Ubiquoss E4020 SSH 연결 종료 시도: %s", self.device['ip'])
        if self.channel:
            try:
                # 채널을 통해 exit 명령어 전송 (선택 사항, 이미 셸이므로 큰 의미 없을 수 있음)
                # self.channel.send("exit\\n") 
                # time.sleep(0.5)
                self.channel.close()
                self.logger.debug("SSH 채널 닫힘.")
            except Exception as e:
                self.logger.warning("SSH 채널 닫기 중 오류: %s", e)
        if self.ssh:
            try:
                self.ssh.close()
                self.logger.debug("SSH 연결 닫힘.")
            except Exception as e:
                self.logger.warning("SSH 연결 닫기 중 오류: %s", e)
        
        self.channel = None
        self.ssh = None
        if self.session_log_file:
            with open(self.session_log_file, 'a', encoding='utf-8') as log:
                log.write(f"\n{'='*50}\n")
                log.write("세션 완료 (Ubiquoss SSH)\n")
                log.write(f"{'='*50}\n\n")

@register_handler('ubiquoss', 'e4020', 'telnet')
class UbiquossE4020Handler(CustomDeviceHandler):
    """유비쿼스 E4020 장비 핸들러"""
    
    def __init__(self, device, timeout=10, session_log_file=None):
        super().__init__(device, timeout, session_log_file)
        self.tn = None
    
    def connect(self):
        """텔넷으로 장비에 연결"""
        if self.device['connection_type'].lower() != 'telnet':
            raise ValueError("UbiquossE4020Handler는 텔넷 연결만 지원합니다")
        
        self.logger.debug("유비쿼스 장비 Telnet 접속 시작: %s", self.device['ip'])
        
        self.tn = telnetlib.Telnet(self.device['ip'], port=self.device['port'], timeout=self.timeout)
        
        # 장비가 실제로 묻는 프롬프트에만 답합니다. 비밀번호가 없으면 바로 CLI가 열립니다.
        output = telnet_login(
            self.tn, self.device.get('username', ''), self.device.get('password', ''), self.timeout
        )
        self.log_output("로그인 후 출력", output)
        self._answers.note(output)
        
        return True
    
    def enable(self):
        """특권 모드 진입"""
        self._type("enable")
        self._pause(1)
        
        # 비밀번호를 물을 때만 입력. 비밀번호 없이 특권 모드로 들어간 장비에는 명령으로 입력하지 않음
        asked = self._answers.read()
        if "password:" not in asked.lower() and not self._at_prompt(asked):
            asked += self.tn.read_until(b"Password:", timeout=10).decode("utf-8", errors="ignore")
            self._answers.note(asked)
        if "password:" in asked.lower():
            self._enter_enable_password(2, self._answers.read)
        
        # terminal length 0 명령어 실행 (스크롤 없이 전체 출력)
        self._type("terminal length 0")
        self._pause(1)
        output = self._answers.read()
        self.log_output("terminal length 0 명령어 실행 결과", output)
    
    def send_command(self, command, timeout=None):
        """명령어 실행"""
        if timeout is None:
            timeout = 3  # 기본 타임아웃 값
        
        self.log_output(f"명령어 실행: {command}", "")
        
        self._type(command)
        self._pause(timeout)  # 명령어 실행 결과 기다림
        output = self._read_pages(self._answers.read())
        
        # \r 문자 제거 추가
        output = output.replace('\r', '')
        
        self.log_output("출력", output)
        
        return output
    
    def disconnect(self):
        """텔넷 연결 종료"""
        if self.tn:
            self.tn.write(b"exit\n")
            self.tn.close()
            self.tn = None
            
            # 세션 로그 종료
            if self.session_log_file:
                with open(self.session_log_file, 'a', encoding='utf-8') as log:
                    log.write(f"\n{'='*50}\n")
                    log.write("세션 완료\n")
                    log.write(f"{'='*50}\n\n") 
