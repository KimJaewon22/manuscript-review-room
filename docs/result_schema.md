# 결과 JSON·수정안 스키마·로컬 API (PPR-4)

_상태: 확정(2026-10-19)._

재원 결정: 반응은 `human_feedback.json` version 2에 지적·수정안을 함께 저장한다. 이의 수정안은 Markdown 내보내기에서 `(이의)`로 남긴다. API는 `127.0.0.1` 바인딩, 정확한 `Host` 검사, 프로세스 시작마다 새 Bearer 토큰을 요구한다.

## 1. 결과 JSON 최상위 구조

```
{ "schema_version": "0.1", "meta": {...}, "observations": [...],
  "revisions": [...], "quality": {...} }
```

**meta (문서 메타)**

| 필드 | 뜻 |
|---|---|
| `document_id` | 원고 SHA-256 해시. 원본 파일명은 넣지 않는다(SECURITY.md) |
| `page_count` | 페이지 수 |
| `model`, `backend` | 모델명, `ollama` 또는 `codex` |
| `external_transmission` | 원고 파생 내용이 외부로 나갔는지(`codex`일 때만 true) |
| `mode` | 검토 모드 |
| `started_at`, `finished_at`, `duration_s` | 시작·종료 시각, 소요 시간(초) |
| `llm_calls`, `timed_out` | 모델 호출 수, 10분 제한 초과 여부 |
| `library_version` | 선행연구 라이브러리 버전(재현성) |
| `domains` | `auto`(자동분류 상위 2개), `user`(UI 수정값, 없으면 null) |

**observations (지적 목록)**: 기존 `Observation.as_dict()` 필드 그대로에 세 필드를 더한다.
`id`(= `observation_id`, 내용 해시 12자), `agent_id`, `user_reaction`.
`severity`는 기존 값(`strength`/`major`/`minor`/`verify`)을 유지한다.

**quality (품질 지표)**: `observations_valid`, `observations_rejected`, `revisions_valid`,
`revisions_rejected`, `rejection_categories`(기존 `classify_validation_error` 범주 + 아래 수정안 범주별 건수),
`cited_page_ratio`(근거로 인용된 페이지 수 / 전체 페이지), `timeouts`.

현재 `timed_out`와 `timeouts`는 전체 실행이 10분을 넘겼는지 기록한다. 요청별 재시도 시간초과 건수는 별도 계측하지 않는다.

## 2. 수정안(revision) 필드

| 필드 | 형식 | 뜻 |
|---|---|---|
| `id` | 문자열 | 내용 해시 12자(대상 인용+제안문+페이지). 재실행해도 같은 수정안이면 같은 id |
| `target` | `{page, quote}` | 대상 위치: 페이지와 원문 인용 |
| `problem_type` | 열거 | `overclaim`(과장) / `scope_mismatch`(범위 불일치) / `missing_report`(미보고) / `design_issue`(설계) / `terminology`(용어) / `other` |
| `domain` | 열거 | `effects_journalism` / `communication_theory` / `advertising_marketing` / `platform_algorithm` (루브릭 분야 4개) |
| `reason` | 문자열 | 수정 이유 |
| `revision_type` | 열거 | `rewrite`(다시 쓰기) / `supplementary_analysis`(보완 분석, 원고 자료 안만) |
| `proposed_text` | 문자열 | 제안문 |
| `priority` | 열거 | `critical`(치명적) / `important`(중요) / `optional`(선택) |
| `needs_human_judgment` | bool | 사람이 판단해야 하는 지점 |
| `evidence` | 배열, 1개 이상 | `{citation: "[p.N]", page, quote}` 목록. 부재 근거는 2.1절 |
| `needs_verification` | bool | 확인 필요. true면 `request`(저자에게 요청할 자료 한 줄) 필수 |
| `linked_observation_ids` | 배열 | 연결된 지적 id |
| `user_reaction` | 객체 | `{status: "accepted"(동의) / "disputed"(이의) / null, note: 메모}` |

**검증 규칙 (통과 못 하면 탈락, 탈락 수는 `quality`에 기록)**

1. `evidence`가 비었거나 없으면 탈락(`revision_no_evidence`). 근거 없는 수정안은 결과에 들어가지 않는다.
2. 각 `evidence.page`는 원고 페이지 범위 안, `quote`는 그 페이지 원문에 있어야 한다. 기존 `validate_observations`의 공백·대소문자 정규화를 그대로 쓴다(`revision_quote_mismatch`).
3. `target.quote`도 `target.page` 원문에 있어야 한다(`revision_target_mismatch`).
4. `citation`은 `page`에서 결정적으로 만든다. 모델이 쓴 값은 쓰지 않는다.
5. `priority=critical`은 `severity=major`인 지적에 연결될 때만 허용(루브릭 1절 5항). 아니면 탈락(`revision_priority_invalid`).
6. 열거 값 오류, `needs_verification=true`인데 `request` 없음은 탈락(`revision_schema_invalid`).
7. `linked_observation_ids`에 없는 id가 있으면 그 id만 빼고 통과시킨다.

### 2.1 부재 근거 (`kind: absence`, 재원 승인 2026-10-19)

"~이 보고되지 않았다"는 인용할 문장이 없으므로, 자동 점검표(`pre.json` `report_checks[]`, ID `R*`)를 근거로 삼는다. 근거 강제 원칙은 그대로이며 quote 근거 규칙은 바뀌지 않는다.

| 위치 | 형식 |
|---|---|
| 수정안 `evidence[]` 항목 | `{"kind": "absence", "check_id": "R3"}`. `kind`를 쓰지 않으면 `quote`(기존 결과와 호환). absence는 `quote`·`page`를 요구하지 않는다. 통과하면 `{kind, check_id, quote: "원고 전체에서 <항목> 보고 없음(자동 점검 R3)", citation: "자동 점검 R3"}`로 저장하고 `page`는 없다 |
| 지적 | 모델 출력에 `evidence_kind: "absence"`, `check_id`. 통과하면 결과의 지적에 `evidence_kind`, `check_id`, `needs_human_check: true`가 붙고 `pages`는 `[]`, `evidence_quote`는 위 고정 문구다. quote 지적에는 이 세 필드가 없다 |

**검증 (결정적, 모델 출력은 문구에 쓰이지 않음)**

1. `check_id`가 `report_checks`에 없거나 없는 목록이 주어지지 않으면 탈락(`absence_unknown_check`).
2. 해당 R*의 `status`가 `present`이면 탈락(`absence_contradicted`).
3. `status=absent`일 때만 통과한다. 따라서 모델은 R* 목록 밖의 "없다"를 만들 수 없다.
4. 부재 지적의 `severity=major`는 `minor`로 낮추고, `strength`는 탈락(`absence_invalid`). `evidence_kind` 값이 둘 외이면 탈락(`evidence_kind_invalid`).
5. 부재 근거가 하나라도 있는 수정안은 `needs_human_judgment`·`needs_verification`을 true로 고정하고(`request`가 비면 "저자에게 R* 보고 여부 확인 요청"), `priority=critical`은 `important`로 낮춘다. `target`은 여전히 원문 인용이어야 한다.
6. 수정안의 탈락 범주 이름은 지적과 같다(`absence_*`)이고 `quality.rejection_categories`에 합산된다.

표시: "근거: 원고 전체에서 <항목> 보고 없음(자동 점검 R3)" + "사람 확인 필요". 부재 지적이 된 R*는 보고서의 "저자에게 확인할 질문"에서 중복 제거한다. 검증 확인 요청(V*) 대상에서도 빠진다(R*가 이미 결정적 확인).

## 3. 로컬 API (127.0.0.1 전용, 개요)

모든 요청은 `127.0.0.1`에만 바인딩한다. 같은 PC의 웹페이지가 요청을 보내는 공격을 막기 위해
`Host` 헤더가 `127.0.0.1:<port>`인지 검사하고, 실행 때마다 만든 토큰을 `Authorization` 헤더로 요구한다.
`{id}`는 실행 폴더를 식별하는 SHA-256 앞 16자리이며, 결과 `meta.document_id`는 전체 SHA-256이다.

실행: `python -m media_review.api_server --port 8765`. 콘솔에 표시되는 세션 토큰을 `media_review.api_client.ReviewAPIClient(port, token)`에 전달한다. 토큰을 URL이나 로그에 넣지 않는다.

| 메서드·경로 | 요청 | 응답 |
|---|---|---|
| `POST /api/runs` | multipart PDF, `mode`, `backend`, `allow_external`(codex면 필수 true) | `202 {id, status_url}`. PDF는 디스크에 쓰지 않고 메모리 처리 |
| `GET /api/runs/{id}/status` | - | `{state: queued/running/done/failed/timed_out, stage, llm_calls, elapsed_s}` |
| `GET /api/runs/{id}/result` | - | 결과 JSON 전체. 실행 중이면 `409` |
| `PUT /api/runs/{id}/reactions/{item_id}` | `{status: accepted/disputed, note}` | 갱신된 `user_reaction`. 지적·수정안 공용 |
| `DELETE /api/runs/{id}/reactions/{item_id}` | - | `204`. 반응 지움 |
| `DELETE /api/runs/{id}` | `?confirm={id}` | `204`. `runs/<hash>` 삭제, 감사로그에 해시와 삭제 이벤트만 기록 |
| `GET /api/runs/{id}/export.md` | - | `text/markdown` 첨부 파일. 기존 `render_observations`·`render_feedback_section` 재사용 |

오류: `400`(형식), `401`(토큰), `404`(없음), `409`(실행 중), `413`(파일 크기 초과).
반응 저장은 기존 `feedback.py`의 `human_feedback.json`을 쓰고, 이의 제기된 지적은 지금처럼 판정에서 빠진다.

## 4. 확정 결정

1. 반응은 기존 `human_feedback.json` version 2에 지적·수정안을 함께 저장한다.
2. 이의 제기된 수정안은 Markdown에 `(이의)`를 표시해 남긴다.
3. API는 루프백 바인딩에 더해 정확한 `Host`와 실행별 Bearer 토큰을 요구한다.
