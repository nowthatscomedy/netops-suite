---
name: netops-release
description: NetOps Suite의 버전을 올리거나 릴리스 노트를 쓰거나, 사용자가 "게시해"라고 해서 새 버전을 게시할 때 사용
---

# 버전 올리기와 게시

## 준비 (사용자가 버전을 올리라고 했을 때)

1. `app/version.py`의 숫자만 고칩니다. 다른 파일에는 버전이 없습니다.
2. `release-notes/vX.Y.Z.md`를 씁니다. 제목들은 바로 앞 버전의 노트와 같게 합니다. 코드 이름이 아니라 화면과 동작으로 쓰고, 알려진 문제와 확인하지 못한 것도 적습니다. 바뀐 내용은 `git log 앞태그..HEAD`와 `git diff 앞태그`에서 찾습니다(커밋하지 않은 변경 포함).
3. `python scripts/validate_release_notes.py --tag vX.Y.Z`
4. `python scripts/run_checks.py`

여기까지는 아무것도 올리지 않습니다. 태그도 만들지 않습니다.

## 게시 (사용자가 "게시해"라고 했을 때만)

1. 작업 브랜치로 커밋해 올리고 PR을 만듭니다. `main`에 바로 올리지 않습니다.
2. 그 커밋의 CI(윈도우)가 끝날 때까지 기다립니다. 실패하면 `gh run view ID --log-failed`로 읽고 고쳐 다시 올립니다. 리눅스에서 통과한 것은 근거가 되지 않습니다.
3. 성공한 바로 그 커밋을 `main`에 합칩니다.
4. `Build And Release` 작업(`.github/workflows/release.yml`)을 `main`에서 시작합니다. 태그를 비우면 `app/version.py`의 버전을 씁니다. 코드 서명 인증서가 없으므로 `allow_unsigned_release=true`가 필요합니다. 사용자에게 서명되지 않은 파일이라고 말합니다.
5. 끝날 때까지 지켜보고, 게시된 파일(setup.exe, portable.zip, 해시, 노트)이 모두 있는지 확인한 뒤 주소를 알려 줍니다.
6. 사용자 PC 폴더에 같은 변경이 커밋되지 않은 채 있으면 `git pull`이 막힙니다. `git stash -u` 다음 `git pull` 순서를 함께 알려 줍니다(`-u`가 없으면 새 파일 때문에 실패).
