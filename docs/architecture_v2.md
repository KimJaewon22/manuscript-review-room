# 아키텍처 v2: LLM 최소·필요한 곳만 (설계안, 미구현)

> **참고(2026-11-26):** 이 문서가 언급하는 `eval/`(평가 스크립트·결과)과 `docs/perf`·`docs/qa`·`docs/design`(개발 실험 보고서)은 배포 폴더에서 뺐다. 태그 `dev-archive-2026-11-26`에 그대로 있으며 `git show dev-archive-2026-11-26:eval/results/baseline.md`처럼 꺼낼 수 있다.


기준 코드: main `d4c9277`(지시서의 `81ca460` 다음 커밋, 병합 1건 + 실행기 수정). 근거 페이지 `[p.N]` 강제, 저널 지표 생성 금지, 선행연구는 로컬 DB만 사용하는 원칙은 그대로 유지한다.
원칙: **결정적 코드가 추출·검색·검증·렌더링을 하고, LLM은 판단과 서술만 한다.** LLM 출력은 결정적 후보의 ID(`S3`, `C7`, `p.12`)를 참조하게 해서 검증을 기계적으로 만든다.

## 1. 현행 점검표

N = 청크 수(기본 `chunk_chars=6000`, 25쪽 원고 ≈ 14). 호출 수는 JSON 수리 재호출 제외.

| 현행 단계 (파일) | 현재 호출 | 판정 | 이유 |
|---|---|---|---|
| 편집자 사실카드 (`editor_agent._fact_card*`) | fast ⌈N/3⌉, 그 외 N | **병합 → 독해자** + 일부 하드코딩 | 통계·표본·변수·가설(H1/RQ1)은 정규식으로 충분, 나머지 요약만 독해자가 한 번에 |
| 편집자 지도 (`build_dossier`) | 1 | **병합 → 독해자** | 연구 논리 사슬 서술은 판단이지만 사실카드와 같은 입력을 쓰므로 한 호출로 |
| 편집자 종합 (`synthesize`) | 1 | **하드코딩** | 판정은 이미 `deterministic_decision`; 검증된 JSON → 템플릿 렌더링. 요약 문단은 독해자 출력 재사용 |
| claim (`claim_agent`) | N | **병합 → 독해자** | 주장 카드는 독해와 같은 작업. 후보 문장은 정규식(가설·"결과적으로" 등)으로 먼저 뽑음 |
| literature_search (`literature_search_agent`) | 2 | **하드코딩**(검색어) + **병합**(종합 → 검토자 A) | 검색어는 제목·키워드·가설 명사구에서 추출, FTS5+임베딩 검색은 이미 결정적 |
| novelty (`novelty_agent`) | 1 | **병합 → 검토자 A** | 선행연구 대비 판단은 LLM 필요하나 별도 호출일 이유 없음 |
| journal (`journal_agent`) | 1 | **하드코딩** | `rank_for_dossier` 점수 + 카탈로그 필드 템플릿. 지표를 생성하지 않으므로 LLM이 더할 것이 없음 |
| 전문 5개 (`argument/theory/methods/industry/evidence`) | fast 5, balanced 3N+2, precise 5N+5 | **LLM 필요, 5 → 2~3 관점 묶음** | 비평은 판단. 청크별 반복 호출이 호출 수의 대부분 |
| verification (`verification_agent`) | 0~1 | **병합 → 감사자** | `collect_verification_targets`는 결정적, 판정만 감사 호출에 포함 |
| disagreement (`disagreement_agent`) | 0~1 | **병합 → 감사자** | `detect_disagreements`는 결정적, 조정 판단만 감사 호출에 포함 |
| audit (`audit_agent`) | 1 | **LLM 필요** | 과장·국소근거 일반화 판단 |
| revision_suggestion (`revision_suggestion_agent`) | 1 | **병합 → 감사자** | 같은 관찰 목록을 입력으로 씀; 검증은 `validate_revisions`가 결정적으로 |

이미 결정적인 부분(유지): PDF 페이지 경계·청크(`documents.py`), 섹션·표지 탐지(`sections.py`), 결정적 신호·수치 충돌 후보(`rules.deterministic_signals`), 페이지 인용·인용문 검증(`observations.validate_observations`, `observation_support_status`), 판정(`deterministic_decision`), 불일치 탐지, Evidence Trace·수정안·사람 의견 렌더링, 품질 평가(`evaluation.py`). 분야 분류(`fields.classify_fields`)는 지금 LLM 지도의 "연구 분야:" 줄을 먼저 보므로, v2에서는 **키워드 점수가 1순위**, 1·2위 점수가 같거나 0일 때만 독해자의 `field_hint`를 쓴다. 재수정 검토(`revision_agent`, 재투고 흐름)는 범위 밖, 현행 유지.

## 2. 새 구조

```
PDF ─▶ [결정적 전처리 pre.json] ─▶ 독해자(1) ─▶ 검토자 A·B(·C) (병렬) ─▶ 감사·수정안(1) ─▶ [결정적 검증·판정·템플릿] ─▶ 보고서
            │                         ▲  선행연구 검색(결정적) ─┘ 검토자 A 입력
            └ 섹션·통계·가설·인용후보·페이지 발췌·저널 순위
```

**결정적 전처리 `pre.json`** (새 모듈, LLM 없음): `sections[]`(이름, 페이지 범위), `stats[]`(`S1: N=412 [p.6]`, p값·β·M/SD·t/F/χ²·α), `hypotheses[]`(H/RQ 문장), `claim_candidates[]`(`C1` 문장+페이지), `citations[]`(저자·연도 후보), `signals`(현행 `deterministic_signals`), `page_index`(페이지별 발췌), `lit_queries[]`, `lit_hits[]`(문헌 ID·페이지), `journal_rank[]`(카탈로그 값 그대로).

| 에이전트 | 입력 | 출력 JSON (요지) | 호출 상한 |
|---|---|---|---|
| 독해자 | 고성능: 원문 전체 + `pre.json` / 로컬: 섹션별 압축본(초록·서론 끝·방법·결과·결론, ≤6천 자) + `pre.json` | `map{question,theory,design,findings,contribution}`, `claims[{id,text,pages,support:[S*,C*]}]`, `field_hint[≤2]`, `summary` | 1 (+수리 1) |
| 검토자 A 논증·이론·신규성 | 지도, 주장 카드, `lit_hits`, 해당 섹션 페이지 | `observations[{lens,claim,severity,confidence,pages,quote}]`, `novelty[{hit_id,relation}]` | 1 (+수리 1) |
| 검토자 B 방법·근거 | 지도, `stats`, `signals`, 방법·결과 페이지 | `observations[...]` (통계 항목은 `S*` 참조 필수) | 1 (+수리 1) |
| 검토자 C 분야(산업) 루브릭 | 지도, 분야 루브릭(`media_rubric.md` 분야 2개), 관련 페이지 | `observations[...]` | 1 (+수리 1), fast에서는 A에 흡수 |
| 감사·수정안 | 전체 관찰, 결정적 `verify_targets`·`disagreements`, 대상 페이지 원문 | `audit[{obs_id,action:keep/downgrade/drop,reason}]`, `verify[{target_id,verdict,pages}]`, `disagreement[{cluster_id,resolution}]`, `revisions[{obs_id,priority:치명적/중요/선택,...}]` | 1 (+수리 1) |

모든 LLM 출력은 현행 검증기(`validate_observations`, `validate_revisions`)를 그대로 통과해야 하고, 실패 항목은 버린다(수리 재호출 1회만). 검토자는 서로 다른 호출이어야 `detect_disagreements`가 의미 있으므로 **최소 2개 검토 호출은 유지**한다.

**프로필별 차이**
- 고성능(Codex CLI·Claude Code CLI): 원문 전체를 한 번에 넣는다. 검토자 2~3개 병렬. 목표 4~5회(precise 6).
- 로컬(Ollama `qwen2.5:3b`·CPU, `num_ctx 8192`): 같은 에이전트 구성. 원문 전체 대신 **결정적으로 고른 페이지**만 넣는다(검토자 B는 방법·결과 섹션, A는 서론·이론·논의). balanced/precise만 해당 섹션을 청크 2~4개로 나눠 읽되 에이전트당 청크 호출 상한을 둔다. 출력 토큰 상한을 낮춘다(검토자 600, 독해자 700).
- 호출 상한은 `_counted_backend`에서 강제: 상한을 넘으면 예외 대신 해당 단계를 "미수행"으로 기록하고 남은 결정적 단계로 보고서를 낸다(부분 결과 보존).

**Precise 원문 재확인(고성능 전용):** 편집 감수자 단계 뒤, `major`로 판정된 보류 확인 대상만 원문 인용 페이지와 함께 한 번 더 확인한다. 호출은 재수리 없이 최대 1회이며, 고성능 `precise` 전체 호출 상한 8회에 포함한다. 원문에 없는 페이지는 전달하지 않는다.

## 3. 백엔드 정책 (god 결정 반영)

- 백엔드 3종: 로컬 Ollama(loopback 전용), Codex CLI, Claude Code CLI. 두 CLI는 빈 임시 폴더와 도구 비활성화 상태로 실행하고 stdin으로 프롬프트를 받는다. Claude의 정확한 플래그는 설치된 claude --help로 확인했다.
- 권장: 공개·투고 완료 원고 → 고성능, 미공개 원고 → 로컬. UI에 이 문구를 백엔드 선택 옆에 표시.
- UI 기본값: 로그인된 CLI가 있으면 고성능을 미리 선택. 로그인 여부는 **CLI 자체의 상태 명령 종료 코드로만** 판단(예: `codex login status`; Claude는 구현 시 해당 명령 확인). 토큰 파일(`~/.codex/auth.json`, Claude 자격 증명)은 읽지도, 존재 검사도 하지 않는다.
- 실행 조건: 고성능 백엔드는 **업로드마다** "원고가 외부 서버로 전송됨" 동의 체크가 있어야 실행 버튼이 켜진다. 동의는 저장하지 않고 실행마다 `allow_external=True`로만 전달, 감사로그에 문서 해시·동의 이벤트만 기록. CLI 명령에도 `--allow-external` 필수(현행 유지).
- 거부: `OPENAI_API_KEY`·`CODEX_API_KEY`·`AZURE_OPENAI_API_KEY`(현행), `ANTHROPIC_API_KEY`·`ANTHROPIC_AUTH_TOKEN`(신규)이 환경에 있으면 실행 전과 호출마다 거부.
- 선행연구 임베딩(`bge-m3`)과 저널 카탈로그는 백엔드와 무관하게 항상 로컬.

### 5단계 구현 정책

- Claude Code는 `claude -p --output-format json`으로 호출한다. 빈 임시 작업 폴더에서 stdin으로 프롬프트를 전달하며, `--tools ""`, `--setting-sources ""`, `--strict-mcp-config`, `--no-session-persistence`를 사용해 도구와 파일 접근 및 세션 저장을 끈다. 플래그는 설치된 `claude --help`에서 확인했다.
- 로그인 여부는 `claude auth status`와 `codex login status`의 종료 코드만 사용한다. 인증 토큰 파일은 읽거나 존재 여부를 검사하지 않는다. 로그인된 CLI가 있으면 UI 기본값은 Claude, 다음은 Codex, 둘 다 아니면 Ollama다.
- 외부 백엔드는 업로드마다 동의 체크가 켜져야 실행된다. 동의는 저장하지 않으며 API의 `allow_external`로만 전달한다. 감사 로그에는 문서 해시와 백엔드, 해시 동의 이벤트만 남기고 원고 내용은 쓰지 않는다. 미공개 원고는 로컬 사용을 권장한다.
- `ANTHROPIC_API_KEY`와 `ANTHROPIC_AUTH_TOKEN` 환경변수는 Claude 백엔드에서 거부한다. 임베딩과 선행연구 DB는 계속 로컬에 둔다.

## 4. 호출 예산 표

현행은 N=14, 선행연구 DB·카탈로그 있음, 검증·불일치 0~2회 기준. v2는 수리 재호출 제외 상한.

| 모드 | 현행 | v2 고성능 | v2 로컬 |
|---|---|---|---|
| fast | 32~34 (사실 5·지도 1·claim 14·선행 2·신규 1·저널 1·전문 5·감사 1·수정 1·종합 1·조건부 0~2) | **4** (독해 1·A(+C) 1·B 1·감사 1; 검토 2개는 불일치 탐지용 최소치) | **4** (독해 1·A 1·B 1·감사 1) |
| balanced | 80~82 (전문 3N+2 = 44) | **5** (독해 1·A·B·C 3·감사 1) | **≤9** (독해 1·A 1·B 청크 ≤3·C 1·감사 1·수리 여유 2) |
| precise | 111~113 (전문 5N+5 = 75) | **≤6** (balanced + 원문 재확인 검증 1) | **≤14** (A·B 청크 각 ≤4·C 1·독해·감사·수리 여유) |

소요 시간 근거
- 로컬 실측(`eval/results/baseline_short.json`, 2026-10-19, i5-1135G7, RAM 15.7GB 중 여유 2.3GB, `qwen2.5:3b`, workers 1): fast에서 **7회 호출에 675.6초, 호출당 약 96초**, 10분 시간초과로 사실카드 2·지도·전문 1개까지만 완료. 현행 fast 32회는 이 속도로 약 51분.
- v2 로컬 fast 4회 × 약 96초 ≈ **6~7분**으로 10분 한도 안. 입력이 줄고 출력 상한이 낮아지면 더 짧아질 수 있으나 **미측정**. balanced ≤9회는 약 14분으로 10분을 넘을 수 있어, 10분 한도는 fast 기준으로만 약속한다.
- 고성능: CLI 호출당 시간은 **측정한 적 없음**(긴 원고 1회당 1~3분 가정). 검토자 병렬로 balanced 벽시계 ≈ 독해 1 + 검토 1 + 감사 1 = 3회분. 단계 1에서 실측해 이 표를 갱신한다.

## 5. 구현 순서와 위험

각 단계 완료 기준: **pytest 통과 + `eval/benchmark/compare.py`로 기준선 대비 품질 지표(인용 유효율·인용문 페이지 일치율·섹션 완결성·심어 둔 문제 재현율) 회귀 없음 + 결과 JSON의 `llm_calls` 감소 + 시간초과 수 증가 없음.**

1. **결정적 전처리·하드코딩 대체**: `pre.json` 모듈, 선행연구 검색어 추출, 저널 템플릿, 최종 보고서 템플릿(종합 호출 제거), 분야 키워드 1순위. 호출 −3~4(검색어·저널·종합). 고성능 1회 호출 시간 실측도 이 단계에서.
2. **독해자 통합**: 사실카드·지도·claim → 독해자 1회. fast 기준 사실 5·지도 1·claim 14 → 1, 약 −19로 가장 큰 감소. 지도·증거카드 산출물 파일명은 유지해 UI·평가 호환.
3. **검토자 묶음**: 전문 5개 → A·B·C, 신규성·선행연구 종합을 A로. 로컬 청크 상한 적용. balanced −40 이상.
   - 구현(v2-stage3): `agents/reviewer_agents.py`. 관찰마다 `lens`(기존 agent_id)를 달아 lens별 산출물로 나눠 `observations.json`·`specialists/<id>.md` 호환. 로컬 청크 상한 fast A1·B1 / balanced A1·B3·C1 / precise A4·B4·C1, 검토자당 수리 1회. B의 통계 지적은 `S*` 참조가 없으면 탈락, B·C의 과장·인과화 지적은 탈락(A 소유). 불일치 탐지는 같은 검토자 호출의 lens끼리는 비교하지 않음. 같은 stub 기준 llm_calls 9/24/39 → 4/5/5.
4. **감사 통합 + 호출 상한 강제**: 감사·검증·불일치·수정안 → 1회, `_counted_backend` 상한과 부분 결과 처리.
   - 구현(v2-stage4): `agents/editorial_agent.py`(편집 감수자). 관찰은 O*, 확인 요청은 V*, 불일치는 D* ID로 넣고 출력은 기계적으로 적용: downgrade는 확신도를 low로(관찰 ID 유지, 판정에서 빠짐), drop은 보고서에서 제외, verify의 major/minor는 `validate_observations` 통과 시 `verification_round` 관찰, 판정 없는 불일치는 '판단 보류'(Iron Rule 유지), 수정안은 `validate_revisions`. 관찰이 0건이면 호출하지 않는다. 산출물 이름(`adversarial_audit.md`, `verification_round.md`, `disagreement_resolution.md`, `revisions.json`)과 캐시 경로 유지, 새 `editorial.json`·`call_budget.json`.
   - 호출 상한(`budget.CALL_LIMITS`, `ReviewConfig.max_llm_calls`로 덮어쓰기): 고성능 6/7/8, 로컬 6/9/14(수리 포함). 넘는 호출은 `CallBudgetExceeded`로 막고 해당 단계를 `run_state.json`의 `skipped_stages`(status '미수행')와 보고서 끝 '미수행 단계' 절에 남긴다. 부분 결과는 캐시·완료 재사용하지 않아 재실행 때 빠진 단계만 호출한다.
   - 수정안 구체성 게이트: rewrite는 target.quote와 다르고 명령형 지시만이 아니어야(따옴표 안 대체문은 인정), supplementary_analysis는 pre.json의 S*, 원고에 있는 표·그림 번호, 원고에 있는 따옴표 변수명 중 하나를 참조해야 한다. 탈락은 `revision_generic`으로 집계.
   - 같은 stub 기준 llm_calls: 지적 없는 stub 4/5/5 → 3/4/4, 지적 있는 stub 5/6/6 → 4/5/5.
5. **Claude Code CLI 백엔드 + 동의 UI + 표시 이름**: 위 3절의 실행·로그인·동의 정책, 보안 테스트, 결과 UI/Markdown 표시 이름 매핑을 구현한다. 내부 `agent_id`와 결과 스키마는 유지한다.

위험과 대응
- **3b 모델이 큰 통합 스키마에서 JSON을 자주 깨뜨림** → 로컬 프로필은 스키마를 작게(필드 축소), Ollama `format=json` 유지, 수리 1회도 호출 상한에 포함.
- **로컬 8k 문맥 초과** → 독해자 입력을 결정적으로 6천 자 이하로 자르고 잘린 섹션을 산출물에 기록(뒷부분 누락을 숨기지 않음).
- **호출 통합으로 관점 독립성 감소** → 검토 호출 최소 2개 유지, 심어 둔 문제 재현율로 확인.
- **에이전트 ID·산출물 이름 변경이 UI·`result_schema.md`·평가를 깨뜨림** → 기존 `agent_id`를 관찰의 `lens` 값으로 보존, 파일명 유지, `PROMPT_VERSION` 올려 캐시 무효화.
- **구독 CLI 속도·사용 한도·출력 잡음** → 재시도 1회, 표준출력에서 JSON만 추출, 실패 시 로컬로 자동 전환하지 않음(외부 전송 동의 범위가 바뀌므로 사용자에게 알림만).
- **판단을 규칙으로 옮겨 생기는 누락**(예: 검색어 품질) → 규칙 결과를 산출물로 남겨 사람이 확인 가능하게, 기준선 비교로 검증.

## 6. 전문가 표시 이름 (재원 확정, 2026-10-19)

UI, 보고서, Markdown에는 다음 이름을 표시한다. 내부 `agent_id`는 결과 호환성을 위해 그대로 보존한다.

| 내부 agent_id | 표시 이름 |
|---|---|
| `argument`, `claim` | 원고 분석가 |
| `theory`, `novelty` | 이론·신규성 심사위원 |
| `methods`, `evidence` | 방법론·통계 심사위원 |
| `industry` | 미디어 분야 심사위원 |
| `editor`, `adversarial_audit`, `revision_suggestion`, `revision_check` | 편집 감수자 |
| `chief` (계획·표적 재검토·총평) | 총괄 편집장 |

## 7. 총괄 편집장 (재원 확정안 B, 2026-10-20)

배포는 `media_paper_review` 폴더만 하므로 총괄은 앱 안의 `media_review/agents/chief_agent.py`에 있다. 편집장 LLM이 판단하고, 선택지·예산·근거 검증은 코드가 강제한다. 기본은 꺼짐이다(`eval/results/tier_ab.md`: 켜면 +70~130초·호출 +3~5인데 recall 이득 없음). `--chief`(UI 체크박스, API `chief=true`)로 켠다. `--no-chief`도 호환용으로 남아 있고, 꺼진 실행은 이전과 같은 순서·호출·산출물로 돈다.

| 단계 | 위치 | LLM | 코드가 강제하는 것 | 산출물 |
|---|---|---|---|---|
| 1. 검토 계획 | 독해자 뒤, 검토자 앞 | 1회 | 검토자(A·B 필수, C만 생략 가능), 검토자별 중점 렌즈(자기 렌즈 1~2개), 설계별 기준(설문·실험·내용분석·질적연구·플랫폼 데이터 중 2개 이하), 분야 루브릭 2개 이하, 반론 사용 여부(true/false), 우선 점검 섹션 3개 이하. 목록 밖 값·상한 초과는 그 필드만 기본 계획으로 대체 | `plan.json`(LLM 원안·기본안·채택안·대체 사유) |
| 2. 표적 재검토 | 감수(+원문 재확인) 뒤 | 0~1회 | 후보는 코드가 고른다: ① 확신도 low로 남은 중대 지적 ② verify 지적 ③ 원고에 보고가 없는데 아무도 지적하지 않은 설계 점검(R*). 검토자 1명이 해당 페이지만 1회 다시 읽고(수리 호출 없음), 결과는 `validate_observations`·dedup·기계 감사 규칙을 거친다. 약한 원 지적과 같은 결과는 원 지적을 대체, 다른 기존 지적과 같으면 중복으로 버림 | `chief_rereview.json`(후보·지시 사유·추가/대체/중복) |
| 3. 편집장 총평 | 최종 보고서 조립 뒤 | 0~1회(관찰 0건이면 생략) | 판정은 `deterministic_decision` 그대로. 다른 판정은 관찰 ID 근거가 있을 때만 '편집장 조정 제안'으로 병기. 문장마다 유효한 [p.N] 또는 관찰 ID 필수, 근거에 없는 수치·원고에 없는 문헌·없는 페이지가 든 문장은 제거 | `chief_letter.json`, 보고서 맨 앞 `# 편집장 총평` |
| 4. 결정적 총괄 | `ChiefOrchestrator` | 0 | 편집장 단계 실패 시 같은 모델로 1회 재시도 후 '미수행'(호출 상한·교차 CLI 실패는 재시도하지 않음), 미수행은 `skipped_stages`와 부분 보고서에 기록. 교차 모드: 계획은 Codex(감수자 결정 전), 총평은 감수자의 반대 모델, 재검토는 그 검토자의 원래 모델 | `call_budget.json`, `cross_models.json` stages |

- 호출 예산: `budget.CHIEF_CALLS`(계획 1·재검토 1·총평 1)를 모드 상한에 더한다(고성능 9/10/11, 로컬 9/12/17, 전체 교차 13). `max_llm_calls`를 직접 주면 그 값이 우선.
- 같은 stub 기준 llm_calls(편집장 끔 → 켬): 지적 없음 3/4/4 → 5/6/6(계획 1 + 설계 재검토 1, 총평 생략), 지적 있음 4/5/5 → 7/7/7(balanced·precise는 stub 계획이 C를 뺌), 교차 지적 있음 4/5/5 → 7/8/8.
- 캐시: 채택 계획의 digest가 검토자·감수·재검토·총평 캐시 이름에 들어가 계획이 바뀌면 다시 호출한다. `run_state.json`에 `chief`를 기록해 켬/끔이 다른 완료 결과는 재사용하지 않는다. 결과 스키마(`result.json`)는 바뀌지 않는다.
- 반론 사용: `config.rebuttal`(`--rebuttal/--no-rebuttal`)이 True/False면 그대로, None(기본)이면 편집장 켜짐일 때 채택안 `rebuttal`을 따르고 편집장 꺼짐이면 끈다. 계획이 반론을 켜면 호출 상한에 +2. 기준: 감수자가 근거 부족으로 다수 탈락시킬 것으로 보이는 쟁점 많은 원고에만 true. 순서는 감수자 → 반론 → 표적 재검토 → 총평.
- 배포 독립성: `tests/test_deploy_independence.py`가 패키지 코드에 절대 경로·상위 폴더 경로·hive/작업공간 참조·선언되지 않은 외부 import가 없는지 검사한다.
