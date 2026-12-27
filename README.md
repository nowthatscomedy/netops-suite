# NetOps Suite

NetOps Suite는 Windows 현장 네트워크 작업을 한 앱에서 처리하기 위한 PySide6 기반 GUI 도구입니다.
기존 `netops-toolkit`, `netops-inspector`, `switch-config-builder` 기능을 통합해 인터페이스 설정, 진단, 파일 전송, 성능 테스트, 장비 점검, 설정 생성까지 한 화면에서 사용할 수 있게 정리했습니다.

## 시스템 요구사항

- 64비트 Windows 10 버전 1809(빌드 17763) 이상
- 공식 릴리스 빌드 환경: Python 3.11, Inno Setup 6

## 사용자 가이드

앱의 사이드바 `도움말` 또는 `F1`을 누르면 현재 화면에 맞는 오프라인 가이드를
열 수 있습니다. 저장소에서는 [처음 시작하기](docs/user/ko/getting-started.md)에서
기능별 가이드로 이동할 수 있습니다.

## 주요 기능

### 인터페이스

- Windows 네트워크 어댑터 조회
- DHCP / 고정 IP 전환
- 게이트웨이 / DNS 적용
- IP 프로파일 저장, 수정, 삭제, 재적용

### 진단

- 서브넷 계산
- ARP 스캔
- MAC / BSSID 기반 OUI 벤더 조회
- Ping / TCPing / nslookup / tracert / pathping
- DNS 캐시 비우기
- Ping / TCP 결과 CSV export와 개별 로그 저장

### 무선

- 현재 Wi-Fi 상태 조회
- 주변 AP 스캔
- SSID, BSSID, 채널, 밴드, 보안, 신호, 속도 표시
- 검색, 정렬, 자동 새로고침
- OUI 기반 AP 벤더 표시

### 전송 / 성능

- FTP / FTPS / SFTP / SCP / TFTP 클라이언트
- FTP / SCP / TFTP 임시 서버
- 전송 프로파일 관리
- iperf3 클라이언트 / 서버 모드
- winget 기반 iperf3 설치 / 업데이트 보조
- 공개 iperf3 서버 목록 캐시

### 장비 점검

- Excel 장비 목록 불러오기와 스키마 검증, 앱 안의 표에서 장비 목록 만들기·편집
- Excel의 빈 계정 칸에 적용하는 공통 계정(저장하지 않음)
- SSH / Telnet 기반 점검, 백업, 점검+백업
- 방화벽·서버(경유 장비)에 먼저 접속한 뒤 그 CLI에서 내부 관리망 장비로 차례로 들어가 점검
- 백업할 때 장비별로 이전 백업과 비교하고 바뀐 줄 보기
- 직접 입력 / TXT / Excel 명령 일괄 입력
- 명령 일괄 입력의 장비별 Excel 변수 치환
- 설정 명령 만들기에서 보낸 장비별 CLI를 같은 IP 장비에 실행
- 진행 막대, 장비별 성공·실패 표, 실패한 장비만 다시 실행
- 장비별 세션 로그
- 결과 Excel, 설정 백업 TXT, raw command output 저장
- 벤더 / 모델 / OS별 점검 프로파일 작성과 장비 목록의 장비로 시험
- 줄 번호 / 값 번호 기반 쉬운 파싱과 정규식 / Python 고급 추출 지원

명령 일괄 입력의 명령 파일에서는 장비 목록 Excel의 열을 `{{ variable_name }}` 형식으로
참조할 수 있습니다. 예를 들어 장비 목록에 `interface`, `vlan_id` 열을 추가한 뒤
다음 명령 파일을 선택하면 각 장비 행의 값으로 치환하여 실행합니다.

```text
show interface {{ interface }}
show vlan {{ vlan_id }}
```

변수명에는 영문 소문자, 숫자, 언더바만 사용할 수 있으며 숫자로 시작할 수 없습니다.
필터나 조건문은 지원하지 않고, 열 또는 값이 누락된 경우 장비 연결 전에 전체 실행을
차단합니다. `password`, `enable_password`는 변수로 사용할 수 없습니다. 실제 치환된
명령은 결과 Excel, 세션 로그, raw output에 기록될 수 있으므로 민감한 값을 넣지 마세요.

### 설정 생성

- YAML 프로파일 기반 Jinja2 설정 렌더링
- CSV / XLSX 장비 변수 편집
- 변수 검증, 블록 선택, CLI 미리보기
- 선택 장비 CLI 복사, 복사+다음, 적용 완료 상태
- 전체 / 선택 / 장비별 TXT 저장

### 산출물

- 최근 점검 결과, 백업, 세션 로그, raw output, 설정 생성 파일, 앱 로그 확인
- 파일 열기, 폴더 열기, 경로 복사
- 운영 민감 데이터 저장 위치 표시

## 참고용 장비 프로파일과 예시

이 저장소의 장비 프로파일과 설정 생성 예시는 운영용 정답이 아니라 사용자가 구조를 보고 자기 환경에 맞게 복사/수정하기 위한 참고 자료입니다.
실제 장비 모델, OS, OS 버전에 따라 명령어와 출력 형식이 다르므로 그대로 운영 반영하지 마세요.

- 장비 점검 참고 예시: `netops_suite/modules/inspector/vendor_profiles/reference__inspection_examples.yaml`
- Python 추출 함수 참고 예시: `netops_suite/modules/inspector_runtime/custom_parsers.example.py`
- 설정 생성 참고 프로파일: `netops_suite/modules/config_builder/profiles/sample_*.yaml`
- 설정 생성 장비 변수 참고 CSV: `netops_suite/modules/config_builder/device_values/sample_*.csv`

## 실행 방법

```powershell
.\scripts\install_dev.ps1
.\scripts\run_dev.ps1
```

설치 없이 실행하면 설정·결과·로그가 모두 프로젝트 폴더의 `data/` 하나에 저장되므로 폴더째 옮겨 쓸 수 있습니다. 가상 환경을 만든 뒤에는 `run_netops_suite.bat`로도 실행할 수 있습니다.

## 관리자 권한

다음 작업은 Windows 관리자 권한이 필요할 수 있습니다.

- DHCP 적용
- 고정 IP 적용
- 게이트웨이 / DNS 변경
- 일부 어댑터 고급 설정 변경
- 일부 DNS 캐시 작업

조회, Ping, TCPing, nslookup, tracert, pathping, Wi-Fi 스캔, 설정 생성, 장비 점검 기능은 일반 권한에서도 대부분 사용할 수 있습니다.

## 데이터 저장 위치

모든 설정과 결과는 데이터 폴더 하나에 저장됩니다.

- 설치본: `%LOCALAPPDATA%\NetOps Suite`
- 설치 없이 실행(소스 실행 또는 압축을 푼 실행 파일): 프로그램 폴더의 `data`
- `NETOPS_SUITE_DATA_ROOT` 환경 변수로 다른 폴더를 지정할 수 있습니다.

```text
<데이터 폴더>
├─ config/          앱 설정, IP·FTP·SCP 프로파일, FTP 키
├─ inspector/       장비 점검 사용자 규칙·파서
├─ config_builder/  설정 생성 사용자 프로파일·장비 값
├─ results/         점검 결과 Excel, backup/<시각>, session_logs/<시각>, 내보낸 파일
└─ logs/            app.log
```

설치 없이 처음 실행할 때 `data`가 비어 있고 이 PC에 설치본 데이터가 있으면 설정과 사용자 프로파일을 복사해 옵니다. 이전 버전이 `logs/exports`, `inspector/runs`, `config_builder/outputs`에 저장한 결과는 첫 실행 때 `results`로 옮겨지며, 같은 이름의 파일은 덮어쓰지 않습니다.

운영 민감 데이터가 포함될 수 있는 항목:

- 장비 점검 결과 Excel
- 설정 백업 TXT
- 장비별 세션 로그
- 명령 일괄 입력 raw output
- 생성된 CLI 설정 파일

## 업데이트

- 공식 GitHub 저장소: `nowthatscomedy/netops-suite` (앱 내부 고정)
- 공식 설치 파일 패턴: `NetOpsSuite-setup.*\.exe$` (앱 내부 고정)
- GitHub Releases의 최신 정식 버전을 확인합니다.
- 설치 파일은 SHA-256으로 파일 무결성을 검증한 뒤 실행합니다.
- SHA-256은 다운로드 파일 변조 확인용이며, 게시자 신뢰는 Windows 코드서명 정보로 별도 확인해야 합니다.
- 기본 Program Files 설치를 상위 버전으로 업데이트하면 기존 실행 파일과 PyInstaller 런타임을 함께 임시 백업한 뒤 새 페이로드로 교체합니다. 성공한 경우에만 이전 백업 제거를 시도하며 `%LOCALAPPDATA%\NetOps Suite`의 사용자 데이터와 설치 폴더 루트의 알 수 없는 파일은 정리하지 않습니다. 단, 새 배포본과 이름이 같은 루트 파일은 정상 설치 과정에서 덮어쓸 수 있습니다.

## 테스트

```powershell
python -m ruff check .
python scripts/validate_guides.py
python scripts/generate_guides.py sync-capabilities --check
python scripts/generate_guides.py build --check
python -m pytest
python -m compileall main.py app netops_suite qa scripts tests
python scripts/run_offscreen_qa.py
python -m pip check
python scripts/audit_dependencies.py
```

공개 저장소 전환 또는 릴리즈 전에는 Git 히스토리까지 secret scan을 통과해야 합니다.

```powershell
gitleaks git --no-banner --redact .
gitleaks dir --no-banner --redact .
```

## 빌드

```powershell
pip install -r requirements-dev-lock.txt
pip install "pyinstaller==6.21.0" "pyinstaller-hooks-contrib==2026.6"
powershell -ExecutionPolicy Bypass -File .\scripts\build_release.ps1 -Version X.Y.Z -Clean
```

`X.Y.Z`에는 `app/version.py`에 적힌 버전을 넣습니다. 버전 숫자는 그 파일 한 곳에만 적습니다.
Windows 설치 파일 빌드에는 Inno Setup 6가 필요합니다.
`requirements-lock.txt`와 `requirements-dev-lock.txt`는 Python 3.11/Windows용 해시 고정 파일입니다.
의존성을 변경하면 아래 명령으로 두 파일을 함께 갱신하고 보안 감사를 다시 통과해야 합니다.

```powershell
uv pip compile requirements.txt --python-platform windows --python-version 3.11 --generate-hashes --output-file requirements-lock.txt
uv pip compile requirements-dev.txt --python-platform windows --python-version 3.11 --generate-hashes --output-file requirements-dev-lock.txt
```
앱은 Paramiko 5를 사용하고, SHA-1·DSS만 지원하는 구형 장비용 Paramiko 3.5.1은
`requirements-legacy-ssh-lock.txt`로 따로 고정합니다. 릴리즈 빌드는 이것을 설치 폴더의 `_internal\legacy_ssh`에
넣고 별도 프로세스(`NetOpsSuite.exe --legacy-ssh-worker`)에서만 불러옵니다. 개발 환경에서는
`python scripts/setup_legacy_ssh.py`로 격리된 런타임을 만들어야 실제 구형 SSH 테스트가 실행됩니다.

GitHub Actions 릴리즈 빌드는 `workflow_dispatch`로 수동 실행하며, 저장소 공개 전환이나 `main` push와
릴리즈 게시를 분리합니다. 한 번 공개한 릴리즈와 asset은 교체하지 않습니다. 게시 전 draft 릴리즈를
복구할 때만 `allow_asset_replace`를 명시적으로 켤 수 있습니다.
릴리즈를 실행하기 전에 `release-notes/vX.Y.Z.md`를 작성해야 합니다. 이 파일은 이전 버전과 달라진 점,
새 기능, 개선·수정, 설치 주의사항과 검증 결과를 포함하며 GitHub 릴리즈 본문으로 그대로 게시됩니다.
대응하는 노트가 없거나 필수 섹션이 비어 있으면 태그와 초안을 만들기 전에 릴리즈를 중단합니다.
작성 형식은 `release-notes/TEMPLATE.md`를 참고하세요.
공개 설치 파일에는 `LICENSE`와 `THIRD_PARTY_NOTICES.md`를 포함해야 합니다.
공식 GitHub 릴리즈는 기본적으로 Windows 코드서명을 필수로 검증합니다. 저장소 Actions secret에
`WINDOWS_CODESIGN_CERT_BASE64`(PFX 파일의 Base64 값)와 `WINDOWS_CODESIGN_CERT_PASSWORD`를
설정해야 하며, 둘 중 하나라도 없거나 서명 검증이 실패하면 게시하지 않습니다. 기존 배포 정책과
호환되는 무서명 릴리즈가 명시적으로 승인된 경우에만 `allow_unsigned_release`를 켜서 예외를 기록합니다.
로컬 시험 빌드는 서명 없이 만들 수 있습니다.

로컬에서 서명 빌드를 확인할 때는 다음처럼 실행합니다.

```powershell
$env:WINDOWS_CODESIGN_CERT_PATH = "C:\path\codesign.pfx"
$env:WINDOWS_CODESIGN_CERT_PASSWORD = "<pfx password>"
powershell -ExecutionPolicy Bypass -File .\scripts\build_release.ps1 -Version X.Y.Z -Clean -RequireCodeSigning
```

## 프로젝트 구조

```text
netops-suite/
  main.py
  requirements.txt
  requirements-dev.txt
  requirements-lock.txt
  requirements-dev-lock.txt
  app/
    main_window.py
    services/
    ui/
  netops_suite/
    core/
    modules/
      config_builder/
      inspector/
      inspector_runtime/
    ui/
  config/
  logs/
  assets/
  installer/
  scripts/
  tests/
```
