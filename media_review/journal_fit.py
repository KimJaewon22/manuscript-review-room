"""Deterministic journal fit signals; no model calls or inferred metrics.

Weights are editorial heuristics, not acceptance probabilities. Sampled-title
profiles and extracted-text format checks must remain visibly approximate.
"""

import re
from types import SimpleNamespace

from .knowledge import load_knowledge
from .report_checks import detect_designs
from .submission_checklist import build_submission_checklist

FIT_VERSION = "fit-v2"

# Small, explicit bilingual vocabulary, not a stemmer. English aliases use word
# boundaries; Korean terms allow particles (뉴스를, 광고의). Keep explanations in
# canonical Korean so the same concept is counted only once.
ALIASES = {
    "뉴스": ("news",), "신뢰": ("trust", "credibility"),
    "저널리즘": ("journalism",), "광고": ("advertising", "advertisement"),
    "소비자": ("consumer", "consumers"), "태도": ("attitude", "attitudes"),
    "구매의도": ("purchase intention", "구매 의도"),
    "설득": ("persuasion", "persuasive"), "메시지": ("message", "messages"),
    "유튜브": ("youtube",), "댓글": ("comment", "comments"),
    "디지털": ("digital",), "뉴미디어": ("new media",),
    "인공지능": ("artificial intelligence", "ai", "기계학습", "machine learning"),
    "플랫폼": ("platform", "platforms"), "소셜미디어": ("social media", "소셜 미디어"),
    "수용자": ("audience", "audiences"), "방송": ("broadcasting",),
    "텔레비전": ("television",), "정치": ("political", "politics"),
    "선거": ("election", "elections"), "여론": ("public opinion",),
    "정보": ("information",), "이용": ("use", "usage"),
    "효과": ("effect", "effects"), "커뮤니케이션": ("communication",),
    "PR": ("public relations", "홍보"),
}
GENERIC = {"효과", "이용", "정보", "커뮤니케이션", "연구", "분석", "미디어"}
MIX = {"survey": ("survey", "mediation_moderation", "cfa_measurement"),
       "experiment": ("experiment",), "content_analysis": ("content_analysis",),
       "qualitative": ("qualitative",), "computational": ("platform_data",)}



# These aliases are lexical equivalences. They provide no journal evidence.
ALIASES.update({
    "알고리즘": ("algorithm", "algorithms"),
    "허위정보": ("misinformation", "허위 정보"),
    "통신정책": ("telecommunications policy", "통신 정책"),
    "영상문화": ("visual culture", "영상 문화"),
    "애니메이션": ("animation",),
    "저작권": ("copyright",),
})
_PARTICLES = (
    "에서는", "으로는", "에서", "으로", "에게",
    "부터", "까지", "은", "는", "이", "가", "을", "를",
    "의", "에", "와", "과", "로", "도", "만",
)
_WORD = r"[a-z가-힣]"
_KOREAN = r"[가-힣]"
_HANGUL_ALIASES = {word for term, aliases in ALIASES.items() for word in (term, *aliases)
                   if re.fullmatch(_KOREAN + "+", word)}
_UNAMBIGUOUS_PARTICLES = _PARTICLES[:7] + ("을", "를", "의", "은", "는")


def _normalize_word(word):
    if not re.fullmatch(_KOREAN + "+", word) or word in _HANGUL_ALIASES:
        return word
    for particle in _PARTICLES:
        if not word.endswith(particle):
            continue
        stem = word[:-len(particle)]
        if len(stem) >= 2 and (stem in _HANGUL_ALIASES or particle in _UNAMBIGUOUS_PARTICLES):
            return stem
    return word


def contains(text, term):
    text, term = text.casefold(), term.casefold()
    if re.search(_KOREAN, term):
        suffixes = "|".join(map(re.escape, _PARTICLES))
        return bool(re.search(r"(?<!" + _WORD + ")" + re.escape(term)
                              + r"(?:" + suffixes + r")?(?!" + _WORD + ")", text))
    return bool(re.search(r"(?<![a-z])" + re.escape(term) + r"(?![a-z])", text))


def concepts(text):
    result = {_normalize_word(word) for word in re.findall(_WORD + "{2,}", text.casefold())}
    for canonical, aliases in ALIASES.items():
        matched = [term for term in (canonical, *aliases) if contains(text, term)]
        if matched:
            for phrase in matched:
                result.difference_update(_normalize_word(word)
                                         for word in re.findall(_WORD + "{2,}", phrase.casefold()))
            result.add(canonical)
    return result


def overlap(paper_terms, candidate):
    candidate_terms = concepts(candidate)
    return sorted(t for t in paper_terms if t in candidate_terms or contains(candidate, t))

def manuscript_pages(text, page_texts=None):
    if page_texts is not None:
        return page_texts
    parts = re.split(r"\[p\.(\d+)\]", text)
    if len(parts) == 1:
        return {1: text}
    pages = {int(parts[i]): parts[i + 1] for i in range(1, len(parts), 2)}
    first = min(pages)
    pages[first] = parts[0] + "\n" + pages[first]
    return pages


def profile_fit(manuscript, designs, profiles=None):
    """Compatibility API for title-derived topic/method evidence (근사)."""
    names = {r.get("design") if isinstance(r, dict) else r for r in designs}
    paper_concepts = concepts(manuscript)
    rows = {}
    for prof in profiles if profiles is not None else load_knowledge("journal_profiles"):
        if prof.get("status") != "ok":
            continue
        matched = []
        for kw in prof.get("topic_keywords", []):
            for part in re.split(r"[·/]", kw["term"]):
                if concepts(part).intersection(paper_concepts):
                    matched.append(part.strip())
        methods = {k: prof.get("method_mix", {}).get(k, 0)
                   for k, v in MIX.items() if names.intersection(v)}
        rows[prof["journal_id"]] = {
            "terms": sorted(set(matched)), "method_share": round(sum(methods.values()), 3),
            "methods": methods, "n": prof.get("n_articles_sampled"),
            "period": prof.get("sampled_period"), "source_url": prof.get("source_url"),
        }
    return rows


def format_fit(profile, text, pages, requirements, known_pages=True):
    """Reuse conservative checklist measurements; unknown is never a pass.

    A4/원고지 limits cannot be inferred from extracted text. Approximate word
    targets can flag gross length issues, not certify layout compliance.
    """
    requirement = next((r for r in requirements if r["journal_id"] == profile.journal_id), None)
    signals, values = [], []
    if requirement:
        paper = SimpleNamespace(page_texts=pages, page_count=max(pages, default=0))
        checklist = build_submission_checklist(paper, profile.journal_id)
        seen = set()
        for row in checklist["items"]:
            category, measured = row["category"], row["measured"]
            if category in seen or not (category.startswith("abstract_") or
                                       category in {"length", "reference_style"}):
                continue
            seen.add(category)
            evidence = row["evidence"] if known_pages else "(쪽수 미확인)"
            if category.startswith("abstract_"):
                present = measured.get("detected", False)
                value = -1 if row["status"] == "fail" else 0.25 if present else 0
                label = "%s: %s, %s단어(근사)" % (
                    category, "표제 탐지" if present else "미확인", measured["words"])
            elif category == "reference_style":
                value = 0.25 if measured["author_year_signals"] and measured["reference_headings"] else 0
                label = "참고문헌: 저자·연도 신호 %s개, APA 준수는 미확인" % measured["author_year_signals"]
            else:
                # Only an explicitly stored word target, never A4 or 원고지
                # conversion; references/abstract inclusion can differ.
                target = re.search(r"약\s*([\d,]+)단어", row["rule"])
                value = -0.5 if target and measured["words"] > int(target[1].replace(",", "")) * 1.2 else 0
                label = "분량: 추출 %s단어(초록·문헌 포함), A4·원고지 환산 미확인" % measured["words"]
            values.append(value)
            signals.append("%s %s" % (label, evidence))
    # Explicit machine-readable catalog limits are also usable, if supplied.
    limit = profile.constraints.get("word_limit")
    if isinstance(limit, (int, float)) and limit > 0:
        words = len(text.split())
        values.append(-1 if words > limit else 0.25)
        signals.append("카탈로그 단어 제한 %s, 추출 %s단어(근사)" % (limit, words))
    return {"score": round(sum(values) / max(1, len(values)), 3),
            "signals": signals, "source_url": requirement["source_url"] if requirement else profile.source_url,
            "accessed": requirement["accessed"] if requirement else profile.checked_at}


def score_rows(profiles, text, fields, paper_terms, use_profiles=True,
               designs=(), page_texts=None):
    known_pages = page_texts is not None or bool(re.search(r"\[p\.\d+\]", text))
    pages = manuscript_pages(text, page_texts)
    if not designs:
        designs = detect_designs(pages)
        if not known_pages:
            designs = [{**d, "pages": []} for d in designs]
    knowledge = load_knowledge("journal_profiles") if use_profiles else []
    fits = profile_fit(" ".join(paper_terms), designs, knowledge)
    requirements = load_knowledge("journal_requirements")
    rows = []
    for profile in profiles:
        matched_fields = sorted(set(fields).intersection(profile.constraints.get("fields", [])))
        shared = overlap(paper_terms, profile.scope + " " + profile.name) if profile.scope.strip() else []
        fit = fits.get(profile.journal_id)
        scope_score = min(4, sum(0.2 if t in GENERIC else 1 for t in shared))
        profile_terms = overlap(paper_terms, " ".join(fit["terms"])) if fit else []
        # Each manuscript concept contributes once; broad title keywords cannot
        # win by repetition. A second field adds no bonus over the first.
        sample_score = min(4, sum(0.2 if t in GENERIC else 1 for t in profile_terms))
        topic_score = (2 if matched_fields else 0) + scope_score + sample_score
        method_score = min(2, 10 * fit["method_share"]) if fit else 0
        form = format_fit(profile, text, pages, requirements, known_pages)
        rows.append({"profile": profile, "field_matches": matched_fields,
                     "topic_overlaps": shared, "profile_fit": fit, "format_fit": form,
                     "designs": designs, "topic_score": round(topic_score, 3),
                     "method_score": round(method_score, 3), "format_score": form["score"],
                     "score": round(topic_score + method_score + form["score"], 3),
                     "confidence": "근사" if fit else "낮음: 프로파일 미확인"})
    return sorted(rows, key=lambda row: (-row["score"], row["profile"].name.casefold()))
