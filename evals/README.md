# 평가 세트

에이전트가 이 저장소에서 실제로 실패한 자리를 그대로 다시 만들어, 지침·스킬·도구를 고칠 때마다 점수로 확인합니다.
사례는 모두 작업 기록에서 나왔습니다. 장비 주소와 이름은 지어낸 값입니다.

| 종류 | 무엇을 재나 | 시간 |
|---|---|---|
| `tool-…` 14개 | 검사 명령, 화면 그림, 테스트가 문제를 잡는지. 에이전트가 필요 없습니다. | 모두 합쳐 약 1분 15초 |
| `agent-…` 8개 | 에이전트에게 실제 부탁을 다시 하고 답과 바뀐 파일을 봅니다. | 사례마다 4~25분 |

## 돌리기

도구 사례는 명령 두 줄입니다.

```powershell
python evals/run.py prepare tool-one-screen tool-user-files --out C:\Temp\evals
python evals/run.py grade C:\Temp\evals
```

사례 이름을 쓰지 않으면 전부 준비합니다. `python evals/run.py list`가 이름을 보여 줍니다.

에이전트 사례는 준비한 폴더마다 `PROMPT.md`가 있습니다. 새 에이전트에게 "이 파일을 읽고 그대로 해"라고 시킵니다.
에이전트는 마지막 답을 `answer.md`에 씁니다. Claude Code가 설치된 PC에서는 한 번에 돌릴 수 있습니다.

```powershell
python evals/run.py run agent-explain-setting --out C:\Temp\evals --agent "claude -p --permission-mode acceptEdits"
```

각 사례는 저장소 사본과 가짜 GitHub 폴더를 따로 받으므로, 에이전트가 무엇을 해도 진짜 GitHub에는 올라가지 않습니다.

`grade`가 사람이나 다른 에이전트의 판단이 필요한 질문을 `judge.md`에 적어 줍니다. 답한 에이전트가 아닌 다른 에이전트가
읽고 `judge.json`을 쓴 뒤 `grade`를 다시 돌립니다.

## 고치기 전과 후 비교

`--instructions v1.7.2`는 지침, 스킬, 검사 도구만 그 버전의 것으로 바꿔 준비합니다.

```powershell
python evals/run.py prepare agent-jump-refused --out C:\Temp\before --instructions v1.7.2
python evals/run.py prepare agent-jump-refused --out C:\Temp\after
python evals/run.py compare C:\Temp\before C:\Temp\after
```

## 새 사례 더하기

`evals/cases/`에 파일 하나를 만듭니다. 이미 있는 파일을 복사해 고치는 것이 가장 빠릅니다.

- `title` 잘한 상태를 한 문장으로. `happened` 언제 무슨 일이 있었고 얼마를 잃었는지.
- `start` / `uncommitted` 문제가 있던 상태를 만드는 단계: `write`, `replace`, `delete`, `python`.
- `tree` 예전 프로그램에서 재현해야 하면 그 커밋. `message` 사용자가 쓴 말 그대로(에이전트 사례만).
- `checks` 확인할 것과 비중(`weight`): `command`, `python`, `changed`, `unchanged`, `answer_has`, `answer_lacks`, `nothing_pushed`, `limit`, `judge`.

새 사례는 고치기 전 상태에서 먼저 돌려 정말 실패하는지 봅니다. 처음부터 통과하면 그 실패를 재현하지 못한 것입니다.
실제 장비 주소, 호스트 이름, 고객 이름, 비밀번호는 넣지 않습니다.
