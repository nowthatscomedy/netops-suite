# NetOps Suite 기여 가이드

## 개발 완료 기준

기능 변경은 코드, 테스트, 사용자 가이드, 생성된 오프라인 번들이 함께 검토 가능한 상태여야 완료됩니다. 특히 버튼 이름, 기본값, 권한, 저장 위치, 오류 메시지, 작업 결과가 달라지면 사용자 영향 변경입니다.

가이드의 단일 원본은 `docs/user/<locale>/`이고 등록 정보는 `docs/guide_manifest.json`입니다. `app/resources/guides/`는 앱에 포함되는 결정적 생성물이므로 직접 고치지 마세요.

## 새 기능 또는 변경 기능 문서화

사용자에게 보이는 새 기능은 먼저 `app/guides/capabilities.py`의 공개 기능 계약에 등록합니다. 공개 화면명, 가이드 ID·경로, 검색 의도, 지원 수준, 입력·제약·위험도와 연결된 내부 도구를 작성한 뒤 다음 명령을 실행합니다.

```powershell
python scripts/generate_guides.py sync-capabilities
```

이 명령은 기존 수동 가이드 본문을 덮어쓰지 않고 manifest의 공개 메타데이터를 동기화합니다. 새로운 `guide_id`이면 표준 구역과 `TODO`가 있는 비파괴 초안을 자동 생성합니다. 생성된 모든 `TODO`는 실제 절차로 교체해야 빌드할 수 있습니다.

기능 계약을 사용하지 않는 참고 문서는 기존 안전한 scaffold 명령으로 시작할 수 있습니다.

```powershell
python scripts/generate_guides.py scaffold diagnostics.example `
  --title "예제 진단" `
  --parent-id diagnostics `
  --route diagnostics:example `
  --source-path app/ui/tabs/diagnostics/example.py `
  --source-path app/services/example_service.py `
  --keyword "예제 진단" `
  --risk low
```

명령은 기존 ID나 문서를 덮어쓰지 않습니다. 생성된 문서의 모든 필수 구역과 `TODO`를 실제 사용자 관점의 내용으로 교체하세요. 기존 기능은 매니페스트의 `source_paths`로 연결된 문서를 직접 갱신합니다.

매니페스트의 각 `guides` 항목은 다음 계약을 사용합니다.

- `id`: 고유한 소문자 점 표기 기능 ID
- `parent_id`: 상위 가이드 ID 또는 `null`
- `title`, `locale`, `path`: 표시 제목, 언어, 원본 Markdown 경로
- `anchor`: 문서 내 안정적인 소문자 ASCII 앵커 또는 빈 문자열
- `route`: 앱 도움말 문맥 경로(예: `diagnostics:ping`)
- `source_paths`: 기능을 구현하는 저장소 상대 경로 또는 glob
- `keywords`, `risk`: 검색어와 `low`/`medium`/`high` 위험도
- `qa_capture_ids`: 오프스크린 QA 시나리오 ID 목록
- `capability_ids`: 해당 가이드와 연결된 공개 기능 계약 ID 목록(동기화 명령이 관리)

가이드에는 매니페스트의 `required_sections`가 모두 있어야 하며, 로컬 링크·이미지는 저장소 안의 실제 파일만 가리켜야 합니다. 외부 연결 없이 읽을 수 있도록 locale 아래의 에셋도 번들에 복사됩니다.

## 로컬 검증

```powershell
python scripts/validate_guides.py
python scripts/generate_guides.py sync-capabilities --check
python scripts/generate_guides.py build
python scripts/generate_guides.py build --check
test.bat
```

`build --check`는 임시 위치에 다시 생성한 결과를 커밋된 번들과 바이트 단위로 비교하며 누락, 오래된 파일, 불필요하게 남은 파일을 모두 실패 처리합니다.

PR에서는 변경된 기능 소스가 `source_paths`로 어떤 가이드 ID에 연결되는지 추가 검사합니다. 연결된 원본 가이드가 함께 바뀌지 않았거나 사용자-facing Python 파일이 어느 가이드에도 매핑되지 않으면 검사가 실패합니다.

## `guide-not-required` 예외

사용자 행동, 출력, 문구, 권한, 저장 형식에 영향이 없는 내부 변경만 예외 대상입니다. 기여자는 PR 본문의 `Guide exception reason:` 줄에 구체적인 이유를 적고 유지관리자에게 검토를 요청합니다. 유지관리자가 `guide-not-required` 라벨을 적용해야 영향도 검사만 예외 처리됩니다. 매니페스트 오류, 깨진 링크, 미완성 문구, 오래된 생성물 등 구조 검사는 라벨로 우회할 수 없습니다.

## 소스에서 실행

```powershell
.\scripts\install_dev.ps1
.\scripts\run_dev.ps1
```

가상 환경을 만든 뒤에는 `run_netops_suite.bat`로도 실행할 수 있습니다. `NETOPS_SUITE_DATA_ROOT` 환경 변수로 설정과 결과를 저장할 폴더를 바꿀 수 있습니다.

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

## 참고용 장비 프로파일과 예시

이 저장소의 장비 프로파일과 설정 명령 만들기 예시는 운영용 정답이 아니라 사용자가 구조를 보고 자기 환경에 맞게 복사/수정하기 위한 참고 자료입니다.
실제 장비 모델, OS, OS 버전에 따라 명령어와 출력 형식이 다르므로 그대로 운영 반영하지 마세요.

- 장비 점검 참고 예시: `netops_suite/modules/inspector/vendor_profiles/reference__inspection_examples.yaml`
- Python 추출 함수 참고 예시: `netops_suite/modules/inspector_runtime/custom_parsers.example.py`
- 설정 명령 만들기 참고 프로파일: `netops_suite/modules/config_builder/profiles` 안의 `sample_`로 시작하는 파일
- 설정 명령 만들기 장비 값 참고 CSV: `netops_suite/modules/config_builder/device_values` 안의 `sample_`로 시작하는 파일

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
