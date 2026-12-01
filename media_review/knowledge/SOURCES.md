# Knowledge sources (accessed 2026-10-22)

All item texts are Korean paraphrases; no long quotations. No paid services, keys or logins used.
`verification` per item: `fetched` = page read on the access date; `paraphrase-of-literature` = summarised from the cited paper, URL is its DOI (page not fetched, content not re-checked online); `landing-page` = only the publisher landing page was cited; `editorial-convention` = common usage, not an official glossary.

| File | Source | License / terms | Verification |
|---|---|---|---|
| reporting_standards (RS-QUANT/QUAL) | Appelbaum et al. 2018 https://doi.org/10.1037/amp0000191 ; Levitt et al. 2018 https://doi.org/10.1037/amp0000151 | APA copyright; ideas paraphrased, no text copied | paraphrase-of-literature (APA JARS web pages are script-rendered and returned no text) |
| RS-MIXED | https://www.apa.org/pubs/journals/resources/publishing-resources-jars | APA terms | landing-page |
| RS-EXP | CONSORT 2025 https://www.consort-spirit.org/ | page states no license; paraphrase only | fetched (site confirms a 30-item checklist and flow diagram; individual items were not on the page, so RS-EXP items follow standard CONSORT themes) |
| RS-CA | Lombard, Snyder-Duch & Bracken https://matthewlombard.com/reliability/ | author site, no license stated | fetched |
| RS-SVY | AAPOR disclosure standards https://aapor.org/standards-and-ethics/disclosure-standards/ | AAPOR terms | fetched |
| RS-CSS / RS-AUD | Freelon 2018 https://doi.org/10.1080/10584609.2018.1477506 ; Metaxa et al. 2021 https://doi.org/10.1561/1100000083 | publisher copyright | paraphrase-of-literature |
| RS-MED | Preacher & Hayes 2008 https://doi.org/10.3758/BRM.40.3.879 ; Hayes 2015 https://doi.org/10.1080/00273171.2014.962683 | publisher copyright | paraphrase-of-literature |
| RS-MEAS | Hu & Bentler 1999 https://doi.org/10.1080/10705519909540118 (CFI/SRMR cutoffs partly confirmed via a secondary page); Fornell & Larcker 1981 https://doi.org/10.1177/002224378101800104 ; Podsakoff et al. 2003 https://doi.org/10.1037/0021-9010.88.5.879 | publisher copyright | paraphrase-of-literature. RMSEA .06 is the Hu & Bentler value, not re-verified online |
| journal_requirements | Each society's official rules page (URL per item): comm.or.kr (한국언론학보), kabs.or.kr (한국방송학보, 방송통신연구), mediasociety.or.kr (언론과 사회), kacis.or.kr (한국언론정보학보), koads.or.kr (광고학연구), kadpr.or.kr (한국광고홍보학보, 광고연구) | public society pages; robots.txt not separately inspected, one request per page | fetched. Fees omitted. Figures can change; re-check before relying |
| terminology_ko_en | Convention in the journals above (e.g. 국문 표기 후 원어 병기) | n/a | editorial-convention |

Not covered (no readable official page found): 사이버커뮤니케이션학보 (cybercom.or.kr, no rules URL in the catalog), 언론과학연구, 커뮤니케이션 이론, PR연구, 한국언론학보 detailed 논문작성규정 (reference/keyword sections), 한국방송학보 지침 2014 full text. No journal metrics were created.

## Prompt use

`prompt_context.py` selects at most 12 design-specific reporting questions for reviewer B.
Fetched items come first; an equivalent fetched check suppresses its literature fallback.
Uncovered checks may use explicitly labelled unverified literature summaries. These are
questions, never evidence of a manuscript defect. Mediation/moderation and CFA/measurement
questions require their own detected method, rather than appearing in every survey.
Each prompt receives at most 1,500 added characters, including method terminology guidance.
Quotes and the existing page/statistic/absence evidence rules are unchanged.

Journal rules enter only the editorial prompt when `ReviewConfig.target_journal`, CLI
`--target-journal`, or the upload API field `target_journal` selects a known journal ID or
exact name. Rankings do not select a journal. Unknown/uncovered journals add no rules.

## review_exemplars.json (accessed 2026-10-23)

Individual reviewer critiques taken from open peer-review reports and rewritten as short, generalised Korean paraphrases (no quotes). 300 items from 68 papers (F1000Research and Gates Open Research; report pages carry CC BY 4.0). `source_url` points to the reviewer report (`#referee-response-<id>` on the article page, or the DOI of the article version). `severity` follows how the reviewer framed the point.
Fetched with plain HTTP, at least 2 s between requests, no logins/keys. Not usable: Wellcome Open Research, Open Research Europe, PeerJ, Royal Society (Cloudflare challenge); Springer/BMC/Nature (robots.txt disallows); PLOS ONE (30 s crawl delay and few papers publish review history). The six evaluation papers in `eval/real/CORPUS.md` and their reviews are excluded. Many topics are health-communication adjacent (vaccine hesitancy, health apps); design labels follow the paper under review. Not wired into prompts.
## journal_profiles.json (접근일 2026-10-23)

학술지별 최근(2021-2026) 게재 논문 프로파일. 집계값만 저장(초록·본문 없음). 지표 수치는 만들지 않았다.

| 항목 | 출처 | 약관/제약 | 검증 |
|---|---|---|---|
| 논문 제목·DOI·쪽수 | Crossref 공개 REST API `https://api.crossref.org/journals/<ISSN>/works` (키 없음, 요청 간 2초 이상, mailto 지정) | 서지 메타데이터는 공개 | fetched. Crossref 제목은 영문 번역 형태이며 초록이 등록되어 있지 않아 주제·방법은 제목만으로 집계 |
| 범위 문장 | 기존 `journal_catalog.json`의 scope(학회 공개 페이지 기반)를 그대로 옮김, 비어 있으면 null | 카탈로그 출처 | 카탈로그 승계 |

한계: 주제어 빈도는 영문 제목을 한국어 주제 사전(수작업 정규식)으로 집계한 값이고, 방법 비중은 제목 단서 규칙이라 약 60-80%가 `unclassified`다. 실제 방법 구성이 아니라 제목에 드러난 비율로만 쓸 것. 쪽수는 인쇄 쪽수이며 글자수가 아니다.

KCI 사이트(kci.go.kr)는 robots.txt가 `User-agent: * / Disallow: /`라서 사용하지 않았다(KCI Open API는 키가 필요해 제외). 광고학연구(kja), PR연구(pr-research), 언론정보연구(jcr-snu)는 `status: unavailable`과 사유를 기록했다. 평가용 6편 논문(F1000Research/Open Research Europe)은 카탈로그 학술지가 아니며 제목 필터로도 걸러냈다.
## measurement_scales.json (accessed 2026-10-23, collect-only, not wired into prompts)

71 scales used in media, communication and advertising research. Each item holds the bibliographic
record of the original scale paper (first-author family name, year, title, journal, DOI), confirmed
through the free Crossref REST API (api.crossref.org, no key, polite User-Agent, >= 2.2 s between requests;
best title match >= 0.85 and year +-1 required, 6 candidates without a clean match were dropped).
`source_url` is the DOI link. No item wording is stored.

- `n_items`, `response_format`: written by hand from the original papers, not re-fetched; null when unsure. Re-check before relying.
- `typical_reliability`: null for every scale; no public source stating it was read.
- `korean_validation`: filled only where Crossref returned a clearly matching Korean study (UCLA Loneliness v3, Social Media Disorder Scale) or the scale was developed on a Korean sample (SAS, SAS-SV). Otherwise null; a Korean-version search was not exhaustive.
- `common_misuse`: editor's notes from general measurement/analysis practice, not claims of the cited papers.
- TRUST-AUT: the DOI resolves to the 1998 technical report with the same title; the journal version is IJCE 2000.
- Not used: KCI Open API (needs a key), any evaluation-corpus paper or review.
## method_pitfalls.json (accessed 2026-10-23)

120 method-specific pitfalls (MP-CA/SV/EX/MD/SM/CP/QL/MR) in Korean paraphrase; fields: id, design, pitfall, how_to_detect, fix, severity_hint (치명적/중요/선택), source_url, accessed, verification. Loaded by `load_method_pitfalls()` (not part of `FILES`; no `applies_to`/`text`, wiring must map `design` itself). Not wired into prompts.

- Sources: 117 distinct methodological papers, each cited by DOI (https://doi.org/...). Topics: content-analysis reliability and sampling (Krippendorff, Lacy & Riffe, Lombard), common method bias and survey data quality (Podsakoff, Berinsky, Meade, AAPOR nonprobability report), experiments (Montgomery, Aronow, Judd, Zhou), mediation and moderation (Hayes, Zhao, Maxwell & Cole, Bullock), SEM/CFA (Hu & Bentler follow-ups, MacCallum, Cheung), platform data and computational methods (Morstatter, Ruths, Grimmer, Gilardi, Ziems), qualitative (Braun & Clarke, Hennink, Tracy), reviews (PRISMA 2020, PRISMA-S).
- Verification (`doi-resolved-paraphrase-of-literature`): every DOI was looked up on the public Crossref API (no key, 2 s between requests) and the returned title matched the cited paper. Paper bodies were NOT fetched or re-read; item content is a paraphrase from the cited paper's known recommendations. Ten DOIs from memory were wrong and replaced with the Crossref-returned DOI of the same title.
- Items overlapping `reporting_standards.json` themes (percent agreement, Sobel test, fixed fit cutoffs, bootstrap CI) were left out or reframed as detectable manuscript errors.
- Leakage: no item uses any of the six evaluation papers or reviews in CORPUS.md.
## review_criteria_ko (data only, not wired into prompts)

Reviewer-side criteria, decision categories and ethics rules, paraphrased in Korean from each society's public rules page (accessed 2026-10-23, one request per page, >=2 s between requests, no login/API key). Loader: `load_review_criteria()` (separate from `FILES`). Per journal `evaluation_form_status`: `items_public` = evaluation items listed online; `not_public` = rules public but form items/scores not; `not_found` = no rules page reachable.

| Journal | Pages used | Result |
|---|---|---|
| 한국언론학보 | https://comm.or.kr/academic/journal/1/5.do (논문심사규정), /2.do (편집위원회 규정), /3.do (투고자격·논문기준), /7.do (윤리강령) | 4-level decision, 3 reviewers, exclusions, IRB recommendation; 평가기준표 items not public |
| 언론과 사회 | https://mediasociety.or.kr/homepage/custom/judge , /Ethics | 4 grades, item-wise scale (items not shown), rejection reasons, plagiarism, AI rules |
| 한국언론정보학보 | https://kacis.or.kr/homepage/custom/EthicalRegulations , /ThesisSubmission | ethics, AI use by reviewers; form not public (JAMS) |
| 한국방송학보 / 방송통신연구 | https://kabs.or.kr/homepage/custom/journal (공통규정) | common research-ethics rules only; no review form found |
| 한국광고홍보학보 / 광고연구 | https://kadpr.or.kr/homepage/custom/promotion , /ad_research | 심사규정 and reviewer-combination table; no evaluation items |
| 광고학연구 | http://www.koads.or.kr/html/content.html?cID=9 (심사규정), cID=11 (연구윤리규정) | evaluation items for empirical/descriptive/case studies, decision table, 15-day/180-day limits |
| 사이버커뮤니케이션학보, 한국소통학보 | cybercom.or.kr (redirect error), kscom.or.kr (no rules link on home) | not_found; nothing recorded beyond status |

Notes: the pages are society-authored rules; text is paraphrased, no passage over ~15 words is quoted. No numeric plagiarism-rate threshold appears on the pages read (similarity checks are mentioned only in journal_requirements). KCI Open API and paywalled sources were not used. `common_criteria` items list `source_journals`; CC-10 is single-source (광고학연구 only). Re-check rules before relying on them.

## concern_checklist.json
- 출처: 공개 심사평 100편(F1000Research, Wellcome/Gates Open Research, Open Research Europe; CC BY) 중 실증 85편에서 지적 유형 집계. 평가 논문 제외. 원자료: 브랜치 v2-reviewbank research/review_bank (9af4e71).

## 2026-11-27 KCI catalog expansion

KCI details establish publisher, ISSN and indexing. One KCI issue per new journal was checked for titles. A single issue is recorded as a title sample and excluded from topic and method scoring. Scope and rules are paraphrases.

| Journal | KCI detail | Issue titles | Scope / home / submission / rules | Unverified |
|---|---|---|---|---|
| 언론과학연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001590) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001590) | [scope_source_url](https://krcra.jams.or.kr/co/main/jmMain.kci) [homepage_url](https://krcra.jams.or.kr/co/main/jmMain.kci) [submission_url](https://krcra.jams.or.kr/co/main/jmMain.kci) [rules_url](https://krcra.jams.or.kr/co/com/EgovMenu.kci?s_url=/sj/config/soceHomePgConf/guide/sjGuidEssiontialView.kci?guidDivCd=02&s_MenuId=MENU-000000000011000&s_tabId=1) | - |
| 한국소통학보 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001779) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001779) | [homepage_url](https://ksmca.or.kr/homepage/custom/rules3) [rules_url](https://ksmca.or.kr/homepage/custom/rules3) | scope, submission_url |
| 정보통신정책연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=000415) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=000415) | [homepage_url](https://itpr.jams.or.kr/co/main/jmMain.kci) [submission_url](https://itpr.jams.or.kr/co/main/jmMain.kci) [rules_url](https://itpr.jams.or.kr/co/com/EgovMenu.kci?s_url=/sj/config/soceHomePgConf/guide/sjGuidEssiontialView.kci?guidDivCd=02&s_MenuId=MENU-000000000011000&s_tabId=1) | scope |
| 문화콘텐츠연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000003759) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000003759) | - | scope, homepage_url, submission_url, rules_url |
| 글로벌문화콘텐츠 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000003070) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000003070) | - | scope, homepage_url, submission_url, rules_url |
| 미디어 경제와 문화 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001893) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001893) | - | scope, homepage_url, submission_url, rules_url |
| 미디어, 젠더 & 문화 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=002077) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=002077) | [homepage_url](https://kwacs.jams.or.kr/co/main/jmMain.kci) [submission_url](https://kwacs.jams.or.kr/co/main/jmMain.kci) [rules_url](https://kwacs.jams.or.kr/co/com/EgovMenu.kci?s_url=/sj/config/soceHomePgConf/guide/sjGuidEssiontialView.kci?guidDivCd=02&s_MenuId=MENU-000000000011000&s_tabId=1) | scope |
| 정치커뮤니케이션연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=002092) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=002092) | - | scope, homepage_url, submission_url, rules_url |
| 언론과 법 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001997) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001997) | [homepage_url](https://klep.or.kr/homepage/custom/rules_1) [submission_url](https://klep.jams.or.kr/co/main/jmMain.kci) | scope, rules_url |
| 헬스커뮤니케이션연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000004238) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000004238) | [homepage_url](https://healthcom.or.kr/46) | scope, submission_url, rules_url |
| 정보사회와 미디어 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000008957) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000008957) | - | scope, homepage_url, submission_url, rules_url |
| 한국콘텐츠학회 논문지 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001475) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001475) | - | scope, homepage_url, submission_url, rules_url |
| 디지털콘텐츠학회논문지 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001943) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001943) | - | scope, homepage_url, submission_url, rules_url |
| 영상문화 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010067) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000010067) | - | scope, homepage_url, submission_url, rules_url |
| 광고PR실학연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000003129) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000003129) | [scope_source_url](https://adpr.jams.or.kr/co/com/EgovMenu.kci?s_url=/sj/config/soceHomePgConf/guide/sjGuidEssiontialView.kci?guidDivCd=02&s_MenuId=MENU-000000000011000&s_tabId=1) [homepage_url](https://adpr.jams.or.kr/co/main/jmMain.kci) [submission_url](https://adpr.jams.or.kr/co/main/jmMain.kci) [rules_url](https://adpr.jams.or.kr/co/com/EgovMenu.kci?s_url=/sj/config/soceHomePgConf/guide/sjGuidEssiontialView.kci?guidDivCd=02&s_MenuId=MENU-000000000011000&s_tabId=1) | - |
| 문화산업연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010126) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000010126) | - | scope, homepage_url, submission_url, rules_url |
| 영상기술연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010267) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000010267) | - | scope, homepage_url, submission_url, rules_url |
| 애니메이션연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000010318) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000010318) | - | scope, homepage_url, submission_url, rules_url |
| 문화경제연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000009837) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=SER000009837) | - | scope, homepage_url, submission_url, rules_url |
| 커뮤니케이션학 연구 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001501) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001501) | - | scope, homepage_url, submission_url, rules_url |
| 한국게임학회 논문지 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=001683) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=001683) | - | scope, homepage_url, submission_url, rules_url |
| 문화정책논총 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=002099) | [Issue](https://www.kci.go.kr/kciportal/po/search/poSereArtiList.kci?sereId=002099) | - | scope, homepage_url, submission_url, rules_url |
| 커뮤니케이션 이론 | [KCI](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000009172) | - | [scope_source_url](https://comm.or.kr/academic/journal/2/2.do) [homepage_url](https://www.comm.or.kr) [submission_url](https://ksjcs.jams.or.kr/co/main/jmMain.kci) [rules_url](https://comm.or.kr/academic/journal/2/3.do) | - |

Excluded: [Culture and Convergence](https://www.kci.go.kr/kciportal/po/search/poCitaView.kci?sereId=SER000003938) (KCI cancellation in August 2024); Speech & Communication (former title of Korea Speech and Communication Research); Journalism Studies (same KCI ID as Locality and Communication). Search did not yield conclusive detail records for Eonron Jungjae, Journal of Broadcast Engineering, or Media and Performing Arts Research.

Access: the KSMCA paper search returned HTTP 403 and its submission host could not be confirmed. Some KCI institution pages embedded regulations naming a different journal, so those fields remain unverified. A health communication call for a specific issue was not used as a standing rule.

### Publisher follow-up, 2026-11-27

| Journal | Verified links | Unverified |
|---|---|---|
| 광고학연구 | [scope_source_url](https://www.koads.or.kr/html/content.html?cID=14) [homepage_url](https://www.koads.or.kr) [rules_url](https://www.koads.or.kr/html/content.html?cID=8) | submission_url |
| 한국광고홍보학보 | [scope_source_url](https://kadpr.or.kr/homepage/custom/promotion) [homepage_url](https://kadpr.or.kr/) [submission_url](https://kadpr.jams.or.kr/co/main/jmMain.kci) [rules_url](https://kadpr.or.kr/homepage/custom/promotion) | - |
| 광고연구 | [homepage_url](https://kadpr.or.kr/) [submission_url](https://kadpr.jams.or.kr/co/main/jmMain.kci) [rules_url](https://kadpr.or.kr/homepage/custom/ad_research) | scope |
| PR연구 (구 홍보학연구) | - | scope, homepage_url, submission_url, rules_url |
| 언론정보연구 | [homepage_url](https://icr.snu.ac.kr/) [submission_url](https://snujcr.jams.or.kr/) | scope, rules_url |
| 사이버커뮤니케이션학보 | [homepage_url](https://www.cybercom.or.kr) [submission_url](https://cybercommo.jams.or.kr/) | scope, rules_url |
| 지역과 커뮤니케이션 | - | scope, homepage_url, submission_url, rules_url |
| 문화콘텐츠연구 | [scope_source_url](https://www.journalricc.org/journal-information/instructions-for-authors/) [homepage_url](https://www.journalricc.org/journal-information/instructions-for-authors/) [rules_url](https://www.journalricc.org/journal-information/instructions-for-authors/) | submission_url |
| 글로벌문화콘텐츠 | [scope_source_url](https://www.aagcc.or.kr/subList/32000000658) [homepage_url](https://www.aagcc.or.kr/subList/32000000658) [rules_url](https://www.aagcc.or.kr/subList/32000000658) | submission_url |
| 미디어 경제와 문화 | [scope_source_url](https://programs.sbs.co.kr/special/jomec/basicinfo/66897) [homepage_url](https://programs.sbs.co.kr/special/jomec/main) [submission_url](https://programs.sbs.co.kr/special/jomec/basicinfo/66897) [rules_url](https://programs.sbs.co.kr/special/jomec/basicinfo/66897) | - |
| 정치커뮤니케이션연구 | [homepage_url](https://kpca.jams.or.kr/co/main/jmMain.kci) [submission_url](https://kpca.jams.or.kr/co/main/jmMain.kci) | scope, rules_url |
| 헬스커뮤니케이션연구 | [homepage_url](https://healthcom.or.kr/44) [submission_url](https://hcr.jams.or.kr/) | scope, rules_url |
| 정보사회와 미디어 | [homepage_url](https://infoso.org/homepage/custom/rules1) [rules_url](https://infoso.org/homepage/custom/rules2) | scope, submission_url |
| 한국콘텐츠학회 논문지 | [homepage_url](https://kocona.or.kr/pages/journal-rule) [rules_url](https://kocona.or.kr/pages/journal-rule) | scope, submission_url |
| 디지털콘텐츠학회논문지 | [scope_source_url](https://dcs.or.kr/homepage/custom/rule) [homepage_url](https://dcs.or.kr/homepage/custom/rule2) [rules_url](https://dcs.or.kr/homepage/custom/rule) | submission_url |
| 애니메이션연구 | [scope_source_url](https://koreananimation.org/homepage/custom/paperPolicy) [homepage_url](https://koreananimation.org/homepage/custom/rule) [rules_url](https://koreananimation.org/homepage/custom/paperPolicy) | submission_url |

HTTPS checks failed for www.koads-paper.or.kr (connection closed), kaspr.net and www.journalcomm.org (TLS). Those links were cleared. The indexed electronic ISSN for PR Research is stored in normalized form. DCS's conference submission form was excluded because it refers to an event, not the journal.

The [telecommunications society's journal introduction](https://katp.or.kr/sub04/sub01.php) also confirms the scope of the International Telecommunications Policy Review (checked 2026-11-27).

Direct journal or publisher homepages, verified 2026-11-27:

- [한국소통학보](https://ksmca.or.kr/)
- [문화콘텐츠연구](https://www.journalricc.org/)
- [글로벌문화콘텐츠](https://www.aagcc.or.kr/index.ink)
- [언론과 법](https://klep.or.kr/)
- [헬스커뮤니케이션연구](https://journal.kci.go.kr/hcr)
- [한국콘텐츠학회 논문지](https://kocona.or.kr/pages/journal)
- [디지털콘텐츠학회논문지](https://dcs.or.kr/)
- [애니메이션연구](https://koreananimation.org/)
