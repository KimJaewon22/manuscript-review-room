# 원고 검토실

논문 PDF를 올리면 Claude와 ChatGPT(본인의 유료 구독 로그인 사용)가 심사위원처럼 읽고, 쪽 번호가 붙은 지적, 수정 제안, 저널 추천 목록을 보여 주는 Windows용 도구입니다. 브라우저 화면으로 쓰며, 결과는 내 컴퓨터의 `runs` 폴더에만 저장됩니다. API 키는 쓰지 않습니다.

- **사용자**: [docs/START_HERE_ko.md](docs/START_HERE_ko.md)에서 시작하세요(압축 풀기, 계정 연결, 외부 전송 안내, 결과 읽는 법).
- **개발자**: [docs/QUICKSTART.md](docs/QUICKSTART.md)(소스 실행, 테스트, 배포 빌드). 설계는 [ARCHITECTURE.md](ARCHITECTURE.md), [docs/architecture_v2.md](docs/architecture_v2.md).

## 배포 압축 만들기

인터넷이 되는 Windows x64 PC에서 실행합니다. 출력 폴더는 비어 있어야 합니다.

```
python tools/build_portable.py --output dist/portable
```

`dist/portable/`에 앱, Python 3.14 임베디드 런타임(`runtime/`), vendoring한 `pypdf`가 만들어집니다. Python 공식 배포 파일과 PyPI 휠은 SHA-256으로 검증합니다. 결과 폴더를 zip으로 묶어 배포합니다. 사용자는 아무것도 설치하지 않습니다. `실행.bat`은 사용 가능한 시스템 Python(3.9~3.14, `pypdf` 포함)이 있으면 그것을 우선 쓰고, 없으면 동봉된 `runtime\python.exe`를 씁니다. 생성된 배포 폴더와 Python 파일은 저장소에 커밋하지 않습니다.

## 개인정보와 보안

- 앱은 `127.0.0.1`에서만 열립니다. 원본 PDF는 결과 폴더에 저장하지 않습니다.
- Claude/ChatGPT로 검토하면 원고 내용이 해당 서비스로 전송되며, 실행마다 동의가 필요합니다.
- 보안 관련 내용은 [SECURITY.md](SECURITY.md)를 보세요.

## 라이선스

[LICENSE.txt](LICENSE.txt): 제작자가 직접 전달한 사람의 연구·학습 목적 개인 사용만 허용하며, 재배포·공유·판매와 서면 동의 없는 상업적 이용은 허용하지 않습니다. 함께 들어 있는 제3자 소프트웨어는 [THIRD_PARTY.md](THIRD_PARTY.md)를 보세요.
