---
name: netops-check
description: NetOps Suite에서 테스트나 화면 검사를 돌리거나, 실패·비정상 종료·건너뜀을 읽거나, 윈도우에서만 나는 문제를 확인할 때 사용
---

# 검사 돌리기

| 언제 | 명령 | 걸리는 시간 |
| --- | --- | --- |
| 고칠 때마다 | `python scripts/run_checks.py --fast` | 약 10초 |
| 한 덩어리를 마쳤을 때 | `python scripts/run_checks.py --changed` | 바뀐 만큼 |
| 끝내기 전 한 번 | `python scripts/run_checks.py` | 몇 분 (도구의 시간 제한을 10분으로) |
| 화면 하나 | `python scripts/run_offscreen_qa.py --scenario ID --output 폴더` | 약 5초 |
| 실패한 화면만 다시 | `python scripts/run_offscreen_qa.py --failed --output 같은_폴더` | |

시나리오 ID는 `qa/offscreen/scenarios.json`에 있습니다. 옵션은 추측하지 말고 `--help`로 확인합니다.

## 기다리는 법

- 명령을 그대로 앞에서 실행하고 시간 제한을 넉넉히 줍니다. 출력에서 "passed" 같은 낱말을 기다리는 반복문을 만들지 않습니다. 죽은 실행은 그 낱말을 영원히 출력하지 않습니다.
- 뒤에서 돌려야 하면 프로세스가 끝났는지와 종료 코드를 봅니다.
- 전체 출력은 `.runtime/checks/`에 남습니다. 다시 돌리지 말고 그 파일을 읽습니다.
- 같은 전체 실행을 되풀이하지 않습니다. 실패한 테스트만 다시 돌려 고친 뒤 전체는 마지막에 한 번 돌립니다.

## 결과 읽기

- `CRASHED`: 파이썬 자체가 죽었습니다(보통 Qt). 그 테스트만 여러 번 돌려 되풀이되는지 봅니다. "우연"으로 넘기지 않습니다. Qt 안의 순서(스타일, 창 닫기, 타이머)를 바꿨다면 그 변경을 의심합니다.
- `A window waited for an answer`: 테스트가 확인 창을 띄웠습니다. 테스트에서 그 창의 대답을 정해 줍니다.
- 건너뛴 테스트: 예전 SSH(DSA) 테스트 30여 개는 `python scripts/setup_legacy_ssh.py`로 준비하면 돕니다. 준비하지 않았으면 개수를 사용자에게 말합니다.
- 파일마다 1ms도 안 걸리는 실패가 한꺼번에 나오면 코드가 아니라 실행 환경(폴더, 모듈 경로)을 먼저 봅니다.

## 윈도우에서만 나는 문제

리눅스에서 통과해도 윈도우에서 실패한 일이 여러 번 있었습니다: 글꼴 폭, 파일 잠금, 경로의 `\`, `encoding`을 적지 않은 파일(한글 윈도우는 cp949), 레지스트리, 포트 재사용.

1. 글자 폭: `python scripts/run_offscreen_qa.py --wide-letters --output 폴더` (전체 실행에 들어 있음)
2. 나머지: 사용자가 올려도 된다고 했을 때 작업 브랜치에 올리고 PR을 만들면 윈도우 자동 검사(CI)가 돕니다. `gh run list --branch 브랜치`로 찾고 끝날 때까지 기다립니다.
3. 둘 다 못 했으면 "윈도우에서는 확인하지 못했습니다"라고 답에 적습니다.
