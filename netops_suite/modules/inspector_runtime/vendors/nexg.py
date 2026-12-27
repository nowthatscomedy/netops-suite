"""
Network Device Inspection Tool - NexG Module

NexG 장비의 명령어, 파싱 규칙, 핸들러 클래스를 제공합니다.
지원 OS: vforce
"""

from core import telnet_compat as telnetlib
import logging
from core.ssh_compat import CompatibleSSHClient
import time
from vendors.base import PASSWORD_ANSWER_SECONDS, CustomDeviceHandler, register_handler, telnet_login

logger = logging.getLogger(__name__)

# NexG 장비 점검 명령어 정의
NEXG_INSPECTION_COMMANDS = {
    'nexg': {
        'vforce': [
            'show version',
            'show running-config'
        ]
    }
}

# NexG 장비 설정 백업 명령어 정의
NEXG_BACKUP_COMMANDS = {
    'nexg': {
        'vforce': 'show running-config'
    }
}

# NexG 장비 출력 파싱 규칙
NEXG_PARSING_RULES = {
    'nexg': {
        'vforce': {
            'show version': {
                'patterns': [
                    {
                        'pattern': r'Version\s+:\s+([\d\.]+)',
                        'output_column': 'Version'
                    },
                    {
                        'pattern': r'Hostname\s+:\s+(\S+)',
                        'output_column': 'Hostname'
                    },
                    {
                        'pattern': r'Uptime\s+:\s+(.*)',
                        'output_column': 'Uptime'
                    },
                    {
                        'pattern': r'Model\s+:\s+(\S+)',
                        'output_column': 'Model'
                    },
                    {
                        'pattern': r'Serial Number\s+:\s+(\S+)',
                        'output_column': 'Serial Number'
                    }
                ]
            }
        }
    }
}

@register_handler('nexg', 'vforce', 'ssh')
class VForceSSHHandler(CustomDeviceHandler):
    """NexG VForce SSH 장비 핸들러 (Axgate와 유사한 접속 방식)"""
    
    def __init__(self, device, timeout=30, session_log_file=None):
        super().__init__(device, timeout, session_log_file)
        self.channel = None
        self.ssh = None
    
    def connect(self):
        """SSH로 장비에 연결"""
        if self.device['connection_type'].lower() != 'ssh':
            raise ValueError("VForceSSHHandler는 SSH 연결만 지원합니다")
        
        self.logger.debug("VForce 장비 SSH 접속 시작: %s", self.device['ip'])

        # 디버깅을 위한 기본 연결 정보 출력
        self.logger.debug("연결 정보 - IP: %s, PORT: %s, USER: %s", self.device['ip'], self.device['port'], self.device['username'])
        
        try:
            # 소켓 및 Transport 설정 (사용자 이름 직접 처리)
            self.ssh = CompatibleSSHClient(self.device, self.session_log_file)
            self.ssh.connect(
                hostname=self.device['ip'], port=int(self.device['port']),
                username=str(self.device['username']), timeout=self.timeout,
                allow_agent=False, look_for_keys=False, auth_mode="none",
            )
            self.channel = self.ssh.invoke_shell()
            self.channel.settimeout(self.timeout)
            
            # 초기 응답 확인 (비밀번호 프롬프트 대기)
            self._pause(2)
            output = self._read_channel()
            self.log_output("초기 응답", output)
            
            # 비밀번호 프롬프트가 늦게 나오는 장비를 기다림
            deadline = time.monotonic() + PASSWORD_ANSWER_SECONDS
            nudged = False
            while "assword:" not in output and not self._at_prompt(output) and time.monotonic() < deadline:
                if not output.strip() and not nudged:
                    self._type("")  # 엔터를 눌러야 묻는 장비
                    nudged = True
                self._pause(1)
                output += self._read_channel()
            
            if "assword:" not in output and self._at_prompt(output):
                self.logger.debug("비밀번호 없이 바로 열린 장비: %s", self.device['ip'])
                return True
            if "assword:" not in output:
                raise ConnectionError("로그인 실패: 장비가 비밀번호를 묻지도, > 나 # 를 보여 주지도 않습니다.")
            
            self._type(self.device['password'], secret=True)
            self._pause(2)
            
            # 로그인 성공 확인: 프롬프트가 나와야 로그인된 것
            output = self._read_channel()
            self.log_output("비밀번호 입력 후 응답", output)
            self._confirm_login(output)
            self.logger.debug("로그인 성공: %s", self.device['ip'])
            return True
            
        except Exception as e:
            self.logger.error("VForce SSH 연결 실패: %s", e)
            if self.ssh:
                self.ssh.close()
            if self.session_log_file:
                with open(self.session_log_file, 'a', encoding='utf-8') as log:
                    log.write(f"\nSSH 연결 실패: {str(e)}\n")
                    log.write("-"*50 + "\n")
            raise
    
    def _read_channel(self):
        """채널에서 데이터를 읽어 문자열로 반환합니다."""
        try:
            return self._answers.read()
        except Exception as e:
            self.logger.warning("채널 읽기 중 오류: %s", e)
        return self._answers.unread()
    
    def enable(self):
        """특권 모드 진입 - VForce는 enable 명령어가 필요할 수 있음"""
        self.logger.debug("VForce enable 모드 확인: %s", self.device['ip'])
        
        # 로그에 기록
        if self.session_log_file:
            with open(self.session_log_file, 'a', encoding='utf-8') as log:
                log.write("\nVForce enable 모드 확인\n")
                log.write("-"*50 + "\n")
                
        # 현재 프롬프트 확인
        self._type("")
        self._pause(0.5)
        output = self._read_channel()
        
        # '>' 프롬프트이면 enable 모드로 전환 시도
        if ">" in output and "#" not in output:
            before = output.strip().splitlines()[-1].strip()
            self.logger.debug("일반 모드(>)에서 특권 모드(#)로 전환 시도")
            self._type("enable")
            self._pause(1)
            
            # enable 비밀번호를 물으면 입력. 틀리면 여기서 실패로 끝남
            output = self._read_channel()
            if "password:" in output.lower():
                self._enter_enable_password(1, self._read_channel, before)
    
    def send_command(self, command, timeout=None):
        """명령어 실행"""
        if timeout is None:
            timeout = 5  # SSH는 기본 타임아웃을 조금 더 길게 설정
        
        self.log_output(f"명령어 실행: {command}", "")
        
        # 채널 초기화 (기존 출력 비우기)
        self._read_channel()
        
        # 명령어 전송
        self._type(command)
        
        # 명령어 실행 결과 대기 (답이 끝나면 바로 진행)
        self._pause(timeout)
        
        # 출력 수집
        output = self._read_channel()
        
        # 명령어 및 프롬프트 제거 로직
        lines = output.splitlines()
        
        # 'show running-config'와 같은 페이징 명령어를 위한 처리
        if '--More--' in output:
            self.logger.debug("페이징 명령어 감지됨, 전체 출력 수집")
            # 스페이스바를 전송하여 다음 페이지 요청
            full_output = page_output = output
            max_pages = 200  # 안전을 위한 최대 페이지 수 제한
            
            for _ in range(max_pages):
                # 방금 받은 페이지에 More 표시가 있을 때만 계속 넘김
                if '--More--' in page_output:
                    # 스페이스바 전송
                    self._press(" ")
                    self._pause(1)
                    page_output = self._read_channel()
                    full_output += page_output
                else:
                    break
            
            # 전체 출력을 라인 단위로 분할
            lines = full_output.splitlines()
        
        # 출력 처리
        if len(lines) > 0:
            # 첫 줄은 명령어 자체이거나 빈 줄일 수 있으므로 검사
            if command.strip() in lines[0]:
                lines = lines[1:]  # 명령어 줄 제거
            
            # 마지막 줄이 프롬프트인지 확인
            if lines and ('#' in lines[-1] or '>' in lines[-1]):
                lines = lines[:-1]  # 프롬프트 줄 제거
            
            # '--More--' 표시가 있는 줄 정리
            clean_lines = []
            for line in lines:
                # '--More--' 제거하고 해당 줄의 나머지 부분만 유지
                if '--More--' in line:
                    clean_line = line.split('--More--')[0].strip()
                    if clean_line:  # 빈 줄이 아니면 추가
                        clean_lines.append(clean_line)
                else:
                    clean_lines.append(line)
            
            # 정리된 출력 합치기
            cleaned_output = "\n".join(clean_lines)
        else:
            cleaned_output = ""
        
        self.log_output("출력", cleaned_output)
        
        return cleaned_output
    
    def disconnect(self):
        """SSH 연결 종료"""
        try:
            if self.channel:
                self.channel.close()
                
            # Transport 종료
            if self.ssh:
                self.ssh.close()
                
            # 세션 로그 종료
            if self.session_log_file:
                with open(self.session_log_file, 'a', encoding='utf-8') as log:
                    log.write(f"\n{'='*50}\n")
                    log.write("세션 완료\n")
                    log.write(f"{'='*50}\n\n")
        except Exception as e:
            self.logger.warning("연결 종료 중 오류: %s", e)


@register_handler('nexg', 'vforce', 'telnet')
class VForceTelnetHandler(CustomDeviceHandler):
    """NexG VForce 장비 Telnet 핸들러"""
    
    def __init__(self, device, timeout=30, session_log_file=None):
        super().__init__(device, timeout, session_log_file)
        self.tn = None
    
    def connect(self):
        """텔넷으로 장비에 연결"""
        if self.device['connection_type'].lower() != 'telnet':
            raise ValueError("VForceTelnetHandler는 텔넷 연결만 지원합니다")
        
        self.logger.debug("VForce 장비 Telnet 접속 시작: %s", self.device['ip'])
        
        self.tn = telnetlib.Telnet(self.device['ip'], port=self.device['port'], timeout=self.timeout)
        
        # 장비가 실제로 묻는 프롬프트에만 답합니다. 비밀번호가 없으면 바로 CLI가 열립니다.
        output = telnet_login(
            self.tn, self.device.get('username', ''), self.device.get('password', ''), self.timeout
        )
        self.log_output("로그인 후 출력", output)
        self._answers.note(output)
        
        return True
    
    def enable(self):
        """특권 모드 진입 - NexG VForce도 필요할 수 있음"""
        self.logger.debug("VForce enable 모드 확인: %s", self.device['ip'])
        
        # 현재 프롬프트 확인
        self._type("")
        self._pause(1)
        output = self._answers.read()
        
        # '>' 프롬프트이면 enable 모드로 전환 시도
        if ">" in output and "#" not in output:
            before = output.strip().splitlines()[-1].strip()
            self.logger.debug("일반 모드(>)에서 특권 모드(#)로 전환 시도")
            self._type("enable")
            self._pause(1)
            
            # enable 비밀번호 입력 (있는 경우). 틀리면 여기서 실패로 끝남
            output = self._answers.read()
            if "password:" in output.lower():
                self._enter_enable_password(2, self._answers.read, before)
        
        # 로그에 기록
        if self.session_log_file:
            with open(self.session_log_file, 'a', encoding='utf-8') as log:
                log.write("\nVForce enable 모드 확인 완료\n")
                log.write("-"*50 + "\n")
    
    def send_command(self, command, timeout=None):
        """명령어 실행"""
        if timeout is None:
            timeout = 3  # 기본 타임아웃 값
        
        self.log_output(f"명령어 실행: {command}", "")
        
        self._answers.read()  # 앞 명령에서 늦게 온 출력 비우기
        self._type(command)
        self._pause(timeout)  # 명령어 실행 결과 기다림
        
        # 출력 수집
        output = self._answers.read()
        
        # 'More' 혹은 '--More--' 프롬프트 처리
        full_output = page_output = output
        max_pages = 200  # 안전을 위한 최대 페이지 수 제한
        
        for _ in range(max_pages):
            # 방금 받은 페이지에 More 표시가 있을 때만 계속 넘김
            if '--More--' in page_output:
                # 스페이스바 전송하여 다음 페이지 요청
                self._press(" ")
                self._pause(1)
                page_output = self._answers.read()
                full_output += page_output
            else:
                break
        
        # 출력 처리 (명령어 줄과 프롬프트 줄 제거)
        lines = full_output.splitlines()
        
        # 출력 처리
        if len(lines) > 1:
            # 첫 줄은 명령어 자체일 가능성이 높음
            if command.strip() in lines[0]:
                lines = lines[1:]
            
            # 마지막 줄은 프롬프트일 가능성이 높음
            if lines and ('#' in lines[-1] or '>' in lines[-1]):
                lines = lines[:-1]
            
            # '--More--' 표시가 있는 줄 정리
            clean_lines = []
            for line in lines:
                # '--More--' 제거하고 해당 줄의 나머지 부분만 유지
                if '--More--' in line or ' --More-- ' in line:
                    clean_line = line.split('--More--')[0].strip()
                    if not clean_line and ' --More-- ' in line:
                        clean_line = line.split(' --More-- ')[0].strip()
                    if clean_line:  # 빈 줄이 아니면 추가
                        clean_lines.append(clean_line)
                else:
                    clean_lines.append(line)
            
            # 정리된 출력 합치기
            cleaned_output = "\n".join(clean_lines)
        else:
            cleaned_output = full_output
        
        self.log_output("출력", cleaned_output)
        
        return cleaned_output
    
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
