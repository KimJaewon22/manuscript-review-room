# Third-party references

코드를 무분별하게 복사하지 않고 라이선스가 명확한 공개 프로젝트의 설계/API를 참고했다.

- [AgentReview](https://github.com/Ahren09/AgentReview), Apache-2.0:
  리뷰어와 area chair 역할 분리 및 단계적 종합 개념. 기존 로컬 사본을 분석했다.
- [PaperQA2](https://github.com/Future-House/paper-qa), Apache-2.0:
  과학 문서의 근거 중심 검색·종합 패턴을 참고했다.
- [Docling](https://github.com/docling-project/docling), MIT:
  구조 보존형 로컬 문서 변환 방향을 참고했다. Python 3.10+와 큰 의존성 때문에 기본
  설치에는 넣지 않았다.
- [ollama-python](https://github.com/ollama/ollama-python), MIT:
  로컬 Ollama `/api/chat` 요청 형식을 참고했다. 공급망과 의존성을 줄이기 위해
  Python 표준 라이브러리 HTTP 클라이언트로 같은 로컬 API를 직접 호출한다.
- [pypdf](https://github.com/py-pdf/pypdf), BSD-3-Clause:
  로컬 PDF 텍스트 추출 의존성.
- [FlagEmbedding / BGE-M3](https://github.com/FlagOpen/FlagEmbedding), MIT:
  한국어·영어 선행연구의 로컬 의미 검색용 다국어 임베딩 모델.

- [Pretendard](https://github.com/orioncactus/pretendard) v1.3.9, SIL OFL 1.1:
  검토 화면 글꼴. Regular·SemiBold를 KS X 1001 한글 2,350자와 라틴 문자로 서브셋해
  `media_review/web/`에 동봉하고 로컬에서만 서빙한다(외부 웹폰트 링크 없음). 라이선스 전문은
  `media_review/web/Pretendard-OFL.txt`.

글꼴 파일 외에는 제3자 소스 파일을 vendoring하지 않았으며 각 패키지는 원 라이선스를 따른다.
