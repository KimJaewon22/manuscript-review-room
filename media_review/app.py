"""Start the local review UI and its token-protected loopback API."""

import argparse
import importlib.util
import json
import shutil
import sqlite3
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
REQUIRED_MODEL = "qwen2.5:3b"
EMBEDDING_MODEL = "bge-m3"


def _library_has_papers(root=None):
    """Inspect the existing local DB without creating one during preflight."""
    if root is None:
        from media_review.config import ReviewConfig
        root = ReviewConfig().library_root
    database = Path(root) / "literature.sqlite3"
    if not database.is_file():
        return False
    try:
        with sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True) as connection:
            return bool(connection.execute("SELECT 1 FROM papers LIMIT 1").fetchone())
    except sqlite3.Error:
        # Unknown/corrupt libraries are not assumed empty.
        return True


def _models():
    """Read only Ollama's loopback model list. No model call or download."""
    with urlopen("http://127.0.0.1:11434/api/tags", timeout=3) as response:
        payload = json.load(response)
    return {str(row.get("name", "")) for row in payload.get("models", [])}


def preflight():
    """Return actionable Korean errors, without starting a review."""
    errors = []
    if not (3, 9) <= sys.version_info[:2] <= (3, 14):
        errors.append("Python 3.9~3.14가 필요합니다. 실행.bat으로 지원 버전을 자동 선택하세요.")
    for module in ("pypdf",):
        if importlib.util.find_spec(module) is None:
            errors.append("필요한 Python 패키지가 없습니다. 이 폴더에서 python -m pip install -r requirements.txt 를 실행하세요.")
            break
    java_available = shutil.which("java") is not None
    odl_available = importlib.util.find_spec("opendataloader_pdf") is not None
    print("선택 PDF 추출기: Java %s, opendataloader-pdf %s." % (
        "설치됨" if java_available else "없음",
        "설치됨" if odl_available else "없음"))
    if not (java_available and odl_available):
        print("OpenDataLoader 실행 조건이 없어 PDF 텍스트 추출은 pypdf로 진행합니다.")
    if importlib.util.find_spec("media_review.api_server") is None:
        errors.append("로컬 API 모듈이 없습니다. 단계 3 변경사항을 병합한 뒤 실행하세요.")
    try:
        installed = _models()
    except (OSError, URLError, TimeoutError, ValueError):
        print("선택 사항: Ollama에 연결할 수 없습니다. 로컬 모드에는 Ollama와 qwen2.5:3b가 필요합니다.")
    else:
        if REQUIRED_MODEL not in installed and REQUIRED_MODEL + ":latest" not in installed:
            print("선택 사항: 로컬 모드 모델 qwen2.5:3b가 없습니다. 로컬 모드를 쓰려면 ollama pull qwen2.5:3b를 실행하세요.")
        if (_library_has_papers() and EMBEDDING_MODEL not in installed
                and EMBEDDING_MODEL + ":latest" not in installed):
            print("선택 사항: bge-m3가 없습니다. 로컬 선행연구 검색을 쓰려면 ollama pull bge-m3를 실행하세요.")
    return errors


def _run_web(args):
    """Serve the HTML/CSS/JS screen and the review API from one loopback port."""
    from media_review.api_server import ReviewAPIServer
    from media_review.config import ReviewConfig
    server = ReviewAPIServer(port=0, config=ReviewConfig(model="qwen2.5:3b"))
    url = "http://127.0.0.1:%d/" % server.server_port
    print("원고 검토실을 여는 중입니다. 종료하려면 이 창에서 Ctrl+C를 누르세요.")
    print("브라우저 주소: " + url)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("검토실을 종료합니다.")
    finally:
        server.server_close()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="원고 검토실 실행")
    parser.add_argument("--check", action="store_true", help="설치와 모델 상태만 확인")
    parser.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 생략")
    args = parser.parse_args(argv)
    errors = preflight()
    if errors:
        print("실행 준비가 필요합니다:", file=sys.stderr)
        for error in errors:
            print("- " + error, file=sys.stderr)
        return 1
    if args.check:
        print("준비 완료: Python 패키지를 확인했습니다. Ollama와 로컬 모델은 선택 사항입니다.")
        return 0

    return _run_web(args)


if __name__ == "__main__":
    raise SystemExit(main())
