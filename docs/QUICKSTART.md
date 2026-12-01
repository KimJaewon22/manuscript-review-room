# 원고 검토실 · 개발자용 빠른 시작

일반 사용자는 [START_HERE_ko.md](START_HERE_ko.md)를 보세요. 이 문서는 소스에서 실행하거나 배포 압축을 만드는 개발자용입니다.

## 소스에서 실행 (Windows / Mac / Linux)

Python 3.9~3.14가 필요합니다.

```
python -m pip install -r requirements.txt
python -m media_review.app
```

- 정밀 PDF 읽기(표가 복잡한 논문용)는 선택 기능입니다. `python -m pip install -r requirements-optional.txt`와 Java가 있을 때만 화면에 선택 칸이 나타납니다. 배포 압축에는 들어 있지 않고, 없어도 `pypdf`로 동작합니다.
- 옵션: `--check`(설치 상태만 확인), `--no-browser`(브라우저 자동 열기 생략).
- 실제 검토에는 Claude 또는 ChatGPT(Codex) 구독 로그인이 필요합니다. 둘 다 없으면 로컬 모드로 시작하며, 이때만 Ollama와 `qwen2.5:3b`가 필요합니다(품질 낮음).
- 배포 압축(`실행.bat`)은 Windows 전용입니다. Mac/Linux는 위 명령으로만 실행합니다.

## 테스트

```
python -m pytest -q
```

## 배포 압축 만들기

인터넷이 되는 Windows x64 PC에서, **비어 있는** 폴더를 지정합니다.

```
python tools/build_portable.py --output <빈 폴더>
```

결과 폴더 전체를 zip으로 압축해 배포합니다. 폴더에는 앱, Python 임베디드 런타임(`runtime/`), vendoring한 `pypdf`가 들어갑니다. 내려받는 Python과 pypdf 휠은 SHA-256으로 검증합니다. 복사 대상 파일 목록은 `tools/build_portable.py`의 `APP_FILES`에 있습니다.

## 저장소 구성

| 경로 | 내용 |
|---|---|
| `media_review/` | 앱 본체 (`app.py` 진입점, `web/` 화면, `pipeline.py` 검토 흐름) |
| `tests/` | pytest 테스트 |
| `tools/` | `build_portable.py`(배포 빌드), `faultbench/`(오류 주입 평가) |
| `docs/` | 사용자 안내, 설계 문서 |
| `실행.bat` | Windows 실행기 (시스템 Python 우선, 없으면 `runtime\python.exe`) |
| `journal_catalog.json` | 저널 추천용 카탈로그 |

설계는 [../ARCHITECTURE.md](../ARCHITECTURE.md)와 [architecture_v2.md](architecture_v2.md)를 보세요.
