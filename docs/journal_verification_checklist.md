# 저널 카탈로그 검증 체크리스트

`journal_catalog.json`의 `unverified` 항목 33개(저널 16개, 2026-11-30 기준). 공식 출처로 확인되면 값을 채우고 `unverified`에서 지운 뒤 `checked_at`을 갱신한다. 확인 못 하면 비워 둔다(지어내지 않는다).

2026-11-30 진행: (1) Haiku 조사 에이전트 5개 + 페이지 직접 대조로 9개 저널 18개 필드, (2) 브라우저(Chrome)로 직접 열어 5개 저널 10개 필드를 확인해 채웠다.

남은 항목의 원인: 학회 사이트 인증서 만료·불일치(`kaspr.net`, `journalcomm.org`, `kavic.or.kr`, `kcanet.or.kr`, `kosci.or.kr`)로 열리지 않음(경고 우회는 하지 않음), 투고 시스템이 https를 지원하지 않거나(`koads-paper.or.kr`, `submission.kace.kr`) 스크립트 연결이라 주소가 노출되지 않음.

| 저널 | 확인할 항목 | 현재 source_url |
|---|---|---|
| 광고학연구 (kja) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=000514 |
| PR연구 (구 홍보학연구) (pr-research) | scope, homepage_url, submission_url, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001026 |
| 사이버커뮤니케이션학보 (jcas) | scope | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001789 |
| 방송통신연구 (kjbtr) | scope | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000000521 |
| 지역과 커뮤니케이션 (locality-comm) | scope, homepage_url, submission_url, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000001556 |
| 글로벌문화콘텐츠 (global-cultural-contents) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000003070 |
| 정치커뮤니케이션연구 (political-communication) | scope, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=002092 |
| 정보사회와 미디어 (information-society-media) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000008957 |
| 한국콘텐츠학회 논문지 (korea-contents) | scope, submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001475 |
| 디지털콘텐츠학회논문지 (digital-contents) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001943 |
| 영상문화 (visual-culture) | scope, homepage_url, submission_url, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010067 |
| 문화산업연구 (culture-industry) | scope, homepage_url, submission_url, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010126 |
| 애니메이션연구 (animation-studies) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010318 |
| 문화경제연구 (cultural-economics) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000009837 |
| 커뮤니케이션학 연구 (communication-studies) | scope, homepage_url, submission_url, rules_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001501 |
| 한국게임학회 논문지 (korea-game) | submission_url | https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001683 |

확인 순서 제안: scope(9) → submission_url(13) → rules_url(6) → homepage_url(5).
