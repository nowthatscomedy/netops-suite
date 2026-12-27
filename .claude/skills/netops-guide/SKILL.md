---
name: netops-guide
description: NetOps Suite의 화면, 버튼 이름, 문구, 기본값, 오류 메시지, 동작을 바꿀 때 설명서·설명서 그림·앱 묶음을 함께 맞추는 순서
---

# 화면을 바꾼 뒤 설명서 맞추기

1. 연결된 설명서 찾기: `docs/guide_manifest.json`에서 고친 파일이 든 `source_paths`를 찾습니다. 새 파일이면 가장 가까운 설명서에 추가합니다.
2. `docs/user/ko/*.md`를 고칩니다. 버튼과 메뉴 이름은 화면 글자를 그대로 `` ` ``로 감쌉니다. 프로그램에 없는 이름은 검사가 잡아냅니다. 값이 들어가는 이름은 `<벤더>`처럼 적습니다.
3. 새 화면을 그림으로 보여야 하면 `qa/offscreen/scenarios.json`과 `qa/offscreen/guide_scenarios.json`에 같은 장면을 넣고 매니페스트의 `qa_capture_ids`에 연결합니다.
4. 그림과 묶음:

   ```powershell
   python scripts/run_offscreen_qa.py --refresh-guides
   ```

   그림을 모두 다시 찍습니다(약 10초). 모양이 같으면 예전 파일을 그대로 두고, 바뀐 그림의 이름을 말해 줍니다. 바뀐 그림은 직접 열어 확인합니다. 예상하지 못한 그림이 바뀌었으면 우연이 아니라 원인을 찾습니다.
5. `python scripts/run_checks.py --changed`

새 기능의 설명서 초안:

```powershell
python scripts/generate_guides.py scaffold <feature.id> --title "표시 제목" --parent-id <parent.id> --source-path app/path/to/feature.py
```

`TODO`를 모두 실제 순서·성공 조건·오류 해결로 바꿉니다. 자세한 규칙은 `CONTRIBUTING.md`에 있습니다.

디자인을 바꿀 때는 많이 고치기 전에 대표 화면 한두 장을 먼저 찍어 사용자에게 보여 줍니다. 색을 모두 빼거나 칸을 카드로 나누는 것은 개선이 아닙니다. 사용자는 "칙칙하지 않고, 보기 좋고, 쓰기 쉬운" 화면을 원합니다.
