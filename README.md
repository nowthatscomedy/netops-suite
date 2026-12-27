# NetOps Suite

네트워크 엔지니어가 현장에서 쓰는 Windows 프로그램입니다. 연결 문제를 확인하고, 여러 장비를 한 번에 점검·백업하고, 장비에 넣을 설정 명령을 만들고, 파일을 주고받는 일을 한 앱에서 합니다.

![시작 화면](docs/user/ko/assets/generated/home-overview.png)

## 설치

64비트 Windows 10 버전 1809(빌드 17763) 이상에서 동작합니다. [최신 버전 받기](https://github.com/nowthatscomedy/netops-suite/releases/latest)에서 둘 중 하나를 고릅니다.

| 파일 | 쓰는 방법 | 설정과 결과가 저장되는 곳 |
| --- | --- | --- |
| `NetOpsSuite-setup-<버전>.exe` | 실행해서 설치합니다. | `%LOCALAPPDATA%\NetOps Suite` |
| `NetOpsSuite-portable-<버전>.zip` | 압축을 풀고 `NetOpsSuite.exe`를 실행합니다. USB에 담아 쓸 수 있습니다. | 압축을 푼 폴더의 `data` |

지금 게시된 파일에는 코드 서명이 없어서 Windows가 `알 수 없는 게시자` 경고를 표시할 수 있습니다. 이 저장소의 Releases에서 받은 파일인지 확인하고, 필요하면 함께 게시된 `SHA256SUMS.txt`와 파일의 SHA-256 값을 비교하세요.

## 업데이트

`설정 > 프로그램 > 업데이트 확인`을 누릅니다. 새 버전이 있으면 파일을 받아 SHA-256을 확인한 뒤, 설치본은 설치 프로그램을 실행하고 포터블(v1.6.0 이상)은 그 폴더의 프로그램 파일을 바꿉니다. 설정과 결과는 그대로 남습니다.

**v1.8.0 이하에서 `업데이트 확인 실패`가 나온다면** PC에 남은 만료된 옛 인증서 때문일 수 있습니다. [최신 버전](https://github.com/nowthatscomedy/netops-suite/releases/latest)을 한 번만 직접 설치하면 다음부터는 앱 안에서 업데이트할 수 있습니다.

- 설치본: 앱을 끄고 새 `NetOpsSuite-setup-<버전>.exe`를 실행합니다.
- 포터블: 앱을 끄고, 쓰던 폴더의 `NetOpsSuite.exe`와 `_internal` 폴더를 지운 뒤 새것을 넣습니다. `data` 폴더는 그대로 둡니다.

## 할 수 있는 일

| 화면 | 하는 일 |
| --- | --- |
| `시작` | 이 PC, 게이트웨이, DNS 서버 중 어디까지 연결되는지 확인하고, 최근 결과 파일을 엽니다. |
| `내 PC 네트워크` | 어댑터의 주소를 보고 DHCP나 수동 IP, 게이트웨이, DNS를 적용합니다. 자주 쓰는 설정은 IP 프로파일로 저장합니다. |
| `연결 진단` | 멀티 Ping, 포트 확인(TCPing), DNS 조회, 경로 추적, 대역폭 측정(iperf3), 같은 대역 장비 찾기(ARP), 서브넷 계산, MAC 제조사 조회(OUI)를 합니다. |
| `Wi-Fi 확인` | 현재 연결의 신호와 속도, 주변 AP의 채널·대역·보안·제조사를 봅니다. |
| `장비 점검·백업` | Excel 장비 목록으로 여러 장비를 점검하고, 설정을 백업하고, 명령을 한꺼번에 입력합니다. |
| `설정 명령 만들기` | 장비별 값과 프로파일로 CLI를 만들어 미리 보고 저장합니다. 장비 점검·백업으로 보내 실행할 수도 있습니다. |
| `파일 전송` | FTP, FTPS, SFTP, SCP, TFTP로 파일을 주고받거나 이 PC에서 임시 서버를 엽니다. |

화면마다 쓰는 방법은 앱에서 `도움말`이나 `F1`을 누르면 나옵니다. 인터넷이 없어도 볼 수 있습니다. 저장소에서는 [시작](docs/user/ko/getting-started.md)부터 읽으면 됩니다.

### 장비 점검·백업에서 되는 것

![장비별 성공과 실패](docs/user/ko/assets/generated/inspector-run-results.png)

- 장비 목록은 Excel 파일을 열거나 앱 안의 표에서 만듭니다. 비어 있는 계정 칸에는 공통 계정을 쓸 수 있고, 이 계정은 저장하지 않습니다.
- SSH와 Telnet으로 접속합니다. 방화벽이나 서버(경유 장비)에 먼저 접속한 뒤 그 안쪽 장비로 들어가 점검할 수도 있습니다.
- 장비마다 성공과 실패, 실패한 이유를 보여 주고, 실패한 장비만 다시 실행합니다.
- 설정 백업은 같은 장비의 이전 백업과 비교해 바뀐 줄을 보여 줍니다.
- 명령 일괄 입력은 직접 입력하거나 TXT·Excel 파일로 하고, 장비마다 다른 값을 넣을 수 있습니다.
- 결과 Excel, 설정 백업, 장비별 접속 기록을 파일로 남깁니다.
- 제조사·모델·OS마다 점검 프로파일을 만들고, 장비 목록의 장비 한 대로 시험해 볼 수 있습니다.

### 명령에 장비별 값 넣기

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
명령은 결과 Excel, 장비별 세션 로그, 명령 일괄 입력의 원문 출력에 기록될 수 있으므로 민감한 값을 넣지 마세요.

## 참고용 장비 프로파일과 예시

이 저장소의 장비 프로파일과 설정 명령 만들기 예시는 운영용 정답이 아니라 사용자가 구조를 보고 자기 환경에 맞게 복사/수정하기 위한 참고 자료입니다.
실제 장비 모델, OS, OS 버전에 따라 명령어와 출력 형식이 다르므로 그대로 운영 반영하지 마세요.

- 장비 점검 참고 예시: `netops_suite/modules/inspector/vendor_profiles/reference__inspection_examples.yaml`
- Python 추출 함수 참고 예시: `netops_suite/modules/inspector_runtime/custom_parsers.example.py`
- 설정 명령 만들기 참고 프로파일: `netops_suite/modules/config_builder/profiles/sample_*.yaml`
- 설정 명령 만들기 장비 값 참고 CSV: `netops_suite/modules/config_builder/device_values/sample_*.csv`

## 관리자 권한

조회, 진단, Wi-Fi 확인, 장비 점검, 설정 명령 만들기는 일반 권한으로 됩니다. 다음 작업에는 관리자 권한이 필요하거나, Windows 환경에 따라 필요할 수 있습니다. 왼쪽 메뉴의 `관리자로 다시 실행`을 누르면 관리자 권한으로 다시 열립니다.

- IP, 게이트웨이, DNS를 바꿔 적용할 때 (필요)
- DNS 캐시를 비울 때 (환경에 따라)

## 데이터 저장 위치

모든 설정과 결과는 데이터 폴더 하나에 저장됩니다.

- 설치본: `%LOCALAPPDATA%\NetOps Suite`
- 설치 없이 실행(소스 실행 또는 압축을 푼 실행 파일): 프로그램 폴더의 `data`
- `NETOPS_SUITE_DATA_ROOT` 환경 변수로 다른 폴더를 지정할 수 있습니다.

```text
<데이터 폴더>
├─ config/          앱 설정, IP·FTP·SCP 프로파일, FTP 키
├─ inspector/       직접 만든 점검 프로파일·파서
├─ config_builder/  설정 명령 만들기의 사용자 프로파일·장비 값
├─ results/         점검 결과 Excel, backup/<시각>, session_logs/<시각>, 내보낸 파일
└─ logs/            app.log
```

설치 없이 처음 실행할 때 `data`가 비어 있고 이 PC에 설치본 데이터가 있으면 설정과 사용자 프로파일을 복사해 옵니다. 이전 버전이 `logs/exports`, `inspector/runs`, `config_builder/outputs`에 저장한 결과는 첫 실행 때 `results`로 옮겨지며, 같은 이름의 파일은 덮어쓰지 않습니다.

운영 민감 데이터가 포함될 수 있는 항목:

- 장비 점검 결과 Excel
- 설정 백업 TXT
- 장비별 세션 로그
- 명령 일괄 입력의 원문 출력
- 생성된 CLI 설정 파일

---

아래는 프로그램을 고치거나 직접 만드는 사람을 위한 내용입니다.

## 소스에서 실행

```powershell
.\scripts\install_dev.ps1
.\scripts\run_dev.ps1
```

가상 환경을 만든 뒤에는 `run_netops_suite.bat`로도 실행할 수 있습니다. 변경을 보내는 방법은 [기여 가이드](CONTRIBUTING.md)에 있습니다.

## 테스트

```powershell
python scripts/run_checks.py --fast      # 고칠 때마다
python scripts/run_checks.py --changed   # 바뀐 파일과 관련된 테스트까지
python scripts/run_checks.py             # 전체
```

종료 코드가 0이면 통과입니다. 건너뛴 테스트의 수와 이유도 함께 나옵니다. 의존성은 따로 확인합니다.

```powershell
python -m pip check
python scripts/audit_dependencies.py
```

릴리즈 전에는 Git 히스토리까지 secret scan을 통과해야 합니다.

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

앱 안의 업데이트가 확인하는 저장소(`nowthatscomedy/netops-suite`)와 설치 파일 이름은 프로그램에 고정되어 있습니다. 기본 Program Files 설치를 업데이트하면 이전 실행 파일과 `_internal`을 임시로 백업한 뒤 교체하고, 성공했을 때만 백업을 지웁니다. 사용자 데이터와 설치 폴더의 알 수 없는 파일은 정리하지 않지만, 새 배포본과 이름이 같은 파일은 덮어쓸 수 있습니다.

## 프로젝트 구조

```text
netops-suite/
  main.py             시작 파일
  app/                화면, 진단·전송·업데이트 기능
    version.py        버전 숫자
    services/
    ui/
  netops_suite/
    core/
    modules/
      config_builder/     설정 명령 만들기
      inspector/          장비 점검 화면과 엔진을 잇는 부분, 점검 프로파일
      inspector_runtime/  장비 점검 엔진과 제조사별 처리
    ui/
  config/             기본 설정
  docs/user/ko/       사용자 설명서 원본
  assets/             아이콘
  installer/          설치 프로그램
  release-notes/      버전별 게시 글
  scripts/            실행, 검사, 빌드
  qa/                 화면 검사
  evals/              지침과 도구 평가 사례
  tests/
```
