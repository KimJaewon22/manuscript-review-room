# Fault injection benchmark

Local deterministic heuristics for extracted paper text. No model or review is run.

```
python tools/faultbench/inject.py paper.json output --seed 42
python tools/faultbench/inject.py paper.pdf output --types sample_size ethics_approval
python tools/faultbench/score.py runs/<id>/observations.json output/answer_key.json --output scores.json
```

JSON input is an array of strings, one per physical page, or an object with a `pages` array. PDF input is extracted with pypdf. Output: `pages.json`, `answer_key.json`, and `mutated.pdf`. Original files are never modified. The app rejects extracted text shorter than 500 characters, and only loads PDF.

## What the injector does

1. **Normalises first**: rejoins PDF hard line wraps and collapses spaces (so `pages.json` and the PDF hold the normalised text, and the key's `original` strings come from it), then splits sentences with decimals (`0.78`), `et al.`, `e.g.`, `Fig.` and initials protected.
2. **Seven types**, each independent via `--types`; the seed picks among eligible matches; one injection per type, one-based page, exact original and replacement; types with no candidate are listed in `not_injected`.
   - `sample_size`, `intercoder_reliability`, `ethics_approval`: delete one body sentence (wider patterns: `n = 40`, `small sample`, `kappa`, `independently coded`, `ethical approval/waiver`, `IRB`).
   - `numeric_mismatch`: changes statistics only (percent, `n=`, thousands-separated counts) and numbers in `Table N` rows. Hyphenated ids (`COVID-19`), years 1900-2099, and anything inside a word are never touched.
   - `conclusion_overclaim`: `may/might/could` becomes `will certainly`, or `suggest` becomes `prove`; prefers the second half of the paper.
   - `unanswered_rq`: adds an `RQ999` line after an existing RQ line; without any RQ, after the aim/purpose sentence on the first four pages.
   - `missing_reference`: removes an author-year reference-list entry whose author is cited earlier; otherwise appends a fabricated citation with no list entry, in the paper's style (`(Hartmann & Osei, 2018)` for author-year, `[999]` for numbered).
3. **Windows-1252**: characters outside it are folded to ASCII look-alikes (`Đ` to `D`, diacritics stripped, `?` last resort) before injection, so a PDF is always produced; affected pages are listed in `transliterated_pages`. `--keep-unicode` disables folding and skips the PDF when needed.

## PDF limit

`mutated.pdf` is a text-only reconstruction (8 pt Helvetica, 95 columns), not the original layout. A Unicode font is not possible within the current dependencies: pypdf cannot embed TrueType fonts and no other PDF writer is a dependency. Hence the ASCII folding above.

## Scoring

`score.py` reads the app's `observations.json` as is (a list of observations, or `{"observations": [...]}`), classifies `claim`, `impact`, `action` and `evidence_quote` by keywords, and reports per injected type `detection_rate` and `page_match_rate` (detections whose observation `pages` include the injected page), an `overall` summary, and `unmatched_observation_count`: non-`strength` observations matching no injected type. This is an estimate of findings outside the injections, not a verified false-positive count. `null` means the denominator is zero. Review classifications and source context before drawing conclusions.
