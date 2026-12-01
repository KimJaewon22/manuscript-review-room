# 검색 측정 도구 (모델 호출 0)

문헌 라이브러리(`LiteratureStore`)의 검색 품질을 모델 없이 잰다. 청킹·하이브리드·재순위기를 바꿀 때 전후를 반복해서 싸게 비교하는 용도다. 네트워크와 모델은 쓰지 않는다.

## 정답 질의 파일
JSON 목록. 정답은 **논문 단위**다.

```json
[{"id": "q1", "query": "검색어", "relevant": ["10.1000/abc", "논문 제목|2020"], "note": "메모"}]
```
- `relevant` 항목은 DOI(`10.…`, `https://doi.org/` 접두사 허용) 또는 `제목|연도`(대소문자·공백·기호 무시).
- 질의마다 정답이 1개 이상 있어야 하고 `id`는 중복 불가.
- `note`가 `EXAMPLE`로 시작하면 예시로 보고 경고한다. `examples/queries.example.json`은 가짜 항목이다.

## 실행
```
python -m tools.retrieval_eval run --library <폴더> --queries <json> --mode keyword [--k 1,3,5,10] [--out a.json]
python -m tools.retrieval_eval run ... --mode hybrid --embedder my_pkg.mod:make_embedder --out b.json
python -m tools.retrieval_eval compare a.json b.json
```
- 청크 결과는 논문 단위로 접는다(논문의 최고 순위 유지).
- 지표: `recall@k`, `hit@k`, `MRR`(질의 평균). 질의별 결과는 `--out` JSON에 남는다.
- `--mode hybrid --embedder ollama`는 루프백 Ollama에서 `bge-m3`를 사용한다. `ollama:모델명`과 기존 `모듈:팩토리`도 지정할 수 있다.
- 같은 모델로 먼저 `python -m media_review.library_cli index --model bge-m3`를 실행한다. 임베더나 색인이 없거나 임베딩 요청이 실패하면 전체 질의를 keyword로 평가한다. JSON에 `fallback_reason`과 `embedder`를 기록하며 `compare`는 임베더 지정이 다르면 경고한다.
- 질의가 20개 미만이면 "표본이 작아 차이를 주장할 수 없음" 경고가 뜬다.

## 주의
개발에 쓴 질의로 재면 과대평가된다. 질의를 **개발용/홀드아웃** 파일로 나눠 관리하고, 개선 효과는 홀드아웃으로만 주장한다.

## 질의 만들기

1. 실제 문헌 프로필 JSON을 작성하고 `python -m media_review.library_cli import-profiles profiles.json`으로 가져온다.
2. `python -m tools.retrieval_eval.queries_tool skeleton profiles.json --out queries.json`으로 논문당 빈 질의 두 개를 만든다. 각 `query`를 사람이 작성하고 `note`의 TODO를 지운다.
3. `python -m tools.retrieval_eval.queries_tool check queries.json --profiles profiles.json`으로 점검한다. 오류를 수정하고 제목을 베끼거나 중복된 질의, 논문별 질의 수 편차를 확인한다.
4. `python -m tools.retrieval_eval.queries_tool split queries.json --profiles profiles.json --dev dev.json --holdout holdout.json --seed 0`으로 나눈다. 배정은 논문 키와 시드를 기준으로 고정되며 `--holdout-ratio` 기본값은 0.5다. 정답이 여러 편인 질의는 정답 논문이 모두 같은 쪽에 속해야 한다.
5. `python -m tools.retrieval_eval run --library literature_library --queries dev.json --mode keyword`으로 개발 중 성능을 확인한다. 홀드아웃은 튜닝이 끝난 뒤 같은 명령에서 `holdout.json`을 지정해 평가한다. 홀드아웃 질의가 20개 미만이면 개선 효과를 주장할 수 없다.
