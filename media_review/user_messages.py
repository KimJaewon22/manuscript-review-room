"""Plain-Korean messages for failures a non-technical user can fix.

The API and the web screen show these instead of exception class names or
English validator text. Matching is by a stable fragment of the internal
message; anything unknown falls back to a generic sentence that never exposes
an exception name.
"""

GENERIC_RUN = ("알 수 없는 문제로 검토가 중단됐습니다. 앱을 다시 실행해 같은 PDF로 한 번 더 "
               "시도해 보고, 같으면 개발자에게 알려 주세요.")
GENERIC_INPUT = "올린 내용을 확인하지 못했습니다. PDF 파일과 설정을 확인하고 다시 시도하세요."
GRAPH_UNAVAILABLE = ("그래프 검토를 사용하려면 Python 3.10 이상과 LangGraph가 필요합니다. "
                     "LangGraph가 설치된 환경에서 실행하거나 기존 검토 방식(pipeline)을 선택하세요.")
INVALID_ORCHESTRATOR = "검토 방식은 pipeline 또는 graph만 선택할 수 있습니다."

# (fragment of the internal message, message shown to the user)
_RUN = (
    ("Journal profile is stale or future-dated",
     "학술지 카탈로그 확인 날짜가 만료됐거나 미래로 되어 있습니다. 출처와 확인일을 갱신해 주세요."),
    ("Extracted text is too short",
     "이 PDF에서 글자를 읽을 수 없습니다. 스캔한 이미지 PDF는 지원하지 않습니다. "
     "글자를 마우스로 드래그해 선택할 수 있는 PDF를 올려 주세요."),
    ("Missing PDF header", "PDF 파일이 아닌 것 같습니다. 파일 형식을 확인하세요."),
    ("Empty upload", "빈 파일입니다. 다른 PDF를 선택하세요."),
    ("PDF exceeds", "PDF가 너무 큽니다. 100MB 이하 파일을 선택하세요."),
    ("OpenDataLoader", "정밀 PDF 읽기에 실패했습니다. '정밀 PDF 읽기' 체크를 끄고 다시 시도하세요."),
)
_INPUT = _RUN + (
    (GRAPH_UNAVAILABLE, GRAPH_UNAVAILABLE),
    (INVALID_ORCHESTRATOR, INVALID_ORCHESTRATOR),
    ("External backend CLI login is required",
     "Claude 또는 ChatGPT 로그인이 확인되지 않았습니다. 왼쪽의 '구독 계정 연결'에서 로그인한 뒤 "
     "다시 시도하세요."),
    ("External backends require allow_external",
     "논문 처리 방식 안내를 읽고 동의 칸을 눌러 주세요."),
    ("PDF part required", "PDF 파일을 먼저 선택하세요."),
)


def _lookup(table, exc, default):
    text = str(exc)
    for fragment, message in table:
        if fragment in text:
            return message
    return default


def friendly_run_error(exc) -> str:
    """Why a started review stopped, as a sentence for the person who ran it."""
    return _lookup(_RUN, exc, GENERIC_RUN)


def friendly_input_error(exc) -> str:
    """Why an upload was refused before the review started."""
    return _lookup(_INPUT, exc, GENERIC_INPUT)
