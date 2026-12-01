# 그래프 A/B 평가

공개 실증 논문 두 편의 로컬 PDF와 기대 항목을 준비합니다. `dev-archive-2026-11-26` 태그에는 평가 기록과 후보 목록이 있습니다. PDF와 공개 논문의 기대 항목 원본은 태그 트리에 없습니다.

오류 주입 대조군은 별도 파일로 만듭니다. 입력 PDF와 생성 파일은 `runs/`나 저장소 밖에 보관합니다.

```powershell
python tools/faultbench/inject.py runs/graph_ab_inputs/public1.pdf runs/graph_ab_inputs/fault01 --seed 42
```

`runs/graph_ab_inputs/manifest.json` 예시입니다. PDF와 정답표 경로는 이 파일의 위치를 기준으로 해석합니다. 주입 논문은 같은 형식으로 추가합니다.

```json
{
  "papers": [
    {"id": "public1", "pdf": "public1.pdf", "expected_issues": [
      {"id": "P1-01", "description": "처치 문구에 출처 안내가 함께 들어감", "pages": [9]}
    ]},
    {"id": "public2", "pdf": "public2.pdf", "expected_issues": [
      {"id": "P2-01", "description": "공시 인지 실패자 제외 흐름 미보고", "pages": [25]}
    ]},
    {"id": "fault01", "pdf": "fault01/mutated.pdf", "answer_key": "fault01/answer_key.json"}
  ]
}
```

LangGraph가 설치된 Python에서 계획을 확인합니다. Dry-run은 입력 경로에 파일이 없어도 가능하며 폴더 생성이나 모델 호출 없이 명령을 출력합니다. 실제 측정은 확인을 받은 뒤 새 출력 경로와 `--run`으로 실행합니다. 외부 백엔드는 `--allow-external` 동의를 함께 전달해야 합니다. 논문별로 pipeline이 끝난 뒤 graph를 실행하고, 두 실행은 독립적인 결과·캐시 폴더를 사용합니다. `summary.json`에는 결과 파일 경로, 호출 수, 소요 시간, 미수행 단계, 대화 집계가 들어갑니다.

```powershell
python -m tools.graph_ab.run_ab runs/graph_ab_inputs/manifest.json --output runs/graph_ab_01 --backend cross --mode balanced --dry-run
python -m tools.graph_ab.score runs/graph_ab_01/summary.json --markdown runs/graph_ab_01/review.md --json runs/graph_ab_01/scores.json
```

공개 논문은 두 관찰 열을 원문·기대 항목과 대조하고, 기대 항목별로 `hit`, `partial`, `miss`를 적습니다. 한 논문의 해당 방식에서 모든 항목을 판정한 뒤 strict recall을 계산합니다. 오탐을 함께 검토했다면 `false_positive_ids`에 관찰 ID를 기록합니다. 확인 결과를 저장한 뒤 점수 명령에 `--manual`과 그 파일 경로를 전달합니다.

```json
{
  "public1": {
    "pipeline": {"expected_issues": {"P1-01": "miss"}, "false_positive_ids": []},
    "graph": {"expected_issues": {"P1-01": "hit"}, "false_positive_ids": []}
  }
}
```

주입 논문은 faultbench의 유형·쪽·변경 단서가 일치할 때 적중으로 집계합니다. JSON에는 주입별 매칭과 유형 미매칭 후보가 포함됩니다. 검증 통과율, 오탐, 재현율과 함께 모델 작성 문구의 한자 수를 확인합니다. 팩트 카드나 그 밖의 중간 산출물을 언어 검수할 때는 별도로 확인합니다.

## 총괄 중재자 재생
`run_ab`에 `--only graph --no-arbiter`를 전달하면 총괄 중재를 끈 그래프 결과를 생성합니다.
중재자 없이 끝난 그래프 실행의 캐시 위에서 중재자만 한 번 호출해, 사라지는 지적과 잃는 주입을 센다. 논문당 모델 호출 1회. 먼저 `--dry-run`으로 대상을 확인하고, 측정용 `--model-tier`는 같은 등급끼리만 비교한다.

```powershell
python -m tools.graph_ab.arbiter_replay runs/graph_ab_faults/summary.json --backend claude --allow-external --json runs/arbiter_replay.json
```

### 한 번에 실행 (홀드아웃 14편)
`tools/graph_ab/measure_arbiter.ps1`가 두 단계를 묶는다. 기본은 계획만 출력하고(모델 호출 0) `-Run`을 줄 때만 호출한다. 출력 폴더가 이미 있으면 덮어쓰지 않고 멈춘다.

```powershell
.\tools\graph_ab\measure_arbiter.ps1                      # 계획 확인
.\tools\graph_ab\measure_arbiter.ps1 -Run                 # 1단계(중재자 없이 14편) + 2단계(재생)
.\tools\graph_ab\measure_arbiter.ps1 -Run -Step Replay    # 1단계가 끝났다면 재생만
```

- 호출 수: 개발용 3편이 편당 18~19회였으므로 1단계 약 260회, 2단계 14회.
- `--model-tier`는 두 단계에 같은 값(`tiered`/`uniform`)을 넘긴다. 같은 등급끼리만 비교한다. 기본 `tiered`는 `media_review/model_tiers.py`에 정해진 단계별 모델이라 운영과 같은 설정이다(`reviewer_*`·`graph_*`는 최상위 등급이라 비용이 크다). `uniform`은 CLI 기본 모델 하나로 통일하는 저비용 설정이며 운영과 달라 결과를 운영 효과로 주장할 수 없다.
- 재생은 실제 그래프와 같은 단계 이름(`graph_chief_arbiter`)으로 호출해 같은 등급이 선택된다.
