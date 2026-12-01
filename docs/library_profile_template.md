# 문헌 프로필 가져오기

`library_profile_template.json`을 복사하고 `EXAMPLE - DELETE`로 시작하는 가짜 예시 두 행을 실제 서지와 요약으로 교체하세요. 파일은 UTF-8 JSON 배열로 저장합니다.

| 필드 | 형식 | 내용과 제한 |
| --- | --- | --- |
| `title` | 필수 문자열 | 논문 제목, 최대 500자. `EXAMPLE`로 시작하는 제목은 거부됩니다. |
| `authors` | 문자열 또는 문자열 배열 | 저자명. 저장되는 문자열은 최대 2,000자입니다. |
| `year` | 정수 | 출판 연도, 1800~2200. 모르면 생략하거나 `null`을 입력합니다. |
| `journal` | 문자열 | 학술지명, 최대 500자. |
| `doi` | 문자열 | DOI, 최대 500자. DOI 주소도 입력할 수 있습니다. |
| `keywords` | 문자열 또는 문자열 배열 | 검색 키워드. 저장되는 문자열은 최대 2,000자입니다. |
| `abstract` | 문자열 | 초록, 최대 5,000자. |
| `research_questions` | 문자열 배열 | 연구 질문. |
| `hypotheses` | 문자열 배열 | 연구 가설. |
| `theories` | 문자열 배열 | 이론이나 개념적 틀. |
| `methods` | 문자열 배열 | 연구 방법 또는 분석 기법. |
| `sample` | 문자열 | 표본, 자료 범위 또는 관찰 단위, 최대 2,000자. |
| `findings` | 문자열 배열 | 주요 결과 요약. |
| `limitations` | 문자열 배열 | 연구의 한계. |
| `source_url` | 필수 문자열 | `https://`로 시작하는 출처 주소, 최대 2,048자. DB에 주소 문자열을 저장합니다. |
| `license_note` | 문자열 | 서지와 요약의 이용 조건이나 출처 메모, 최대 2,000자. |

문자열 배열은 최대 30개, 항목당 최대 500자입니다. 선택 필드는 생략하거나 `null`을 입력할 수 있습니다. DOI는 대소문자와 DOI 주소 접두사를 정리해 비교합니다. 제목은 대소문자와 연속 공백을 정규화하고 연도와 함께 비교합니다. 연도가 비어 있는 두 행도 제목이 같으면 중복입니다.

```powershell
python -m media_review.library_cli import-profiles profiles.json --dry-run
python -m media_review.library_cli import-profiles profiles.json
```

두 명령 모두 통과·거부 건수와 거부된 행의 번호 및 사유를 출력합니다. `--dry-run`은 DB를 읽기 전용으로 열며, DB가 없으면 파일을 만들지 않습니다. 가져온 문헌은 `list`, `profile <문헌ID>`, `search <검색어>`에서 바로 확인할 수 있습니다. `search --hybrid`에는 기존 `index` 명령으로 임베딩을 만든 뒤 표시됩니다.
