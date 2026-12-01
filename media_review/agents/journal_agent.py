import re
from typing import Optional

from ..fields import FIELDS, classify_fields
from ..journal_fit import FIT_VERSION
from ..journals import JournalCatalog, JournalProfile
from ..models import ReviewArtifact
from ..journal_fit import profile_fit


_CONSTRAINT_LABELS = {
    "fields": "분야", "word_limit": "원고 분량 제한",
    "abstract_word_limit": "초록 분량 제한", "keyword_limit": "키워드 수",
    "submission_url": "투고 안내", "scope_source_url": "범위 출처",
    "unverified": "미확인 항목", "abstract_limit": "초록 분량 제한",
    "fields_basis": "분야 근거", "homepage_url": "학회 홈페이지",
    "issn": "국제 표준 연속 간행물 번호", "kci_recertification_year": "KCI 재인증 연도",
    "kci_status": "KCI 등재 상태", "kci_status_since": "KCI 등재 연도",
    "rules_url": "투고 규정 출처", "source_note": "출처 설명",
    "abstract_ko": "국문 초록", "abstract_en": "영문 초록",
    "since": "등재 연도", "recertification": "재인증 연도",
    "publisher": "발행처",
}
_DISPLAY_TOKENS = {
    "abstract_ko": "국문 초록", "abstract_en": "영문 초록",
    "kci_status": "KCI 등재 상태", "since": "등재 연도",
    "recertification": "재인증 연도", "issn": "국제 표준 연속 간행물 번호",
    "publisher": "발행처", "submission_url": "투고 안내 주소",
}


def _display_text(value):
    text = str(value)
    for token, label in _DISPLAY_TOKENS.items():
        text = re.sub(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(token),
                      label, text)
    return text


def _display_value(value):
    if value is None:
        return "미확인"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(filter(None, (_display_value(item) for item in value)))
    if isinstance(value, dict):
        return "; ".join("%s: %s" % (key, _display_value(item))
                         for key, item in value.items())
    if isinstance(value, bool):
        return "예" if value else "아니오"
    return _display_text(value)


class JournalRecommendationAgent:
    """Recommends journals only from a provenance-checked local catalog.

    v2: rendered from a template. The ranking is the deterministic
    `rank_for_dossier` score. Metrics are copied from the catalog with
    year/source; title profiles and format measurements remain approximate.
    """

    agent_id = "journal_recommendation"
    title = "저널 적합도 추천 에이전트"
    max_journals = 5

    def __init__(self, llm, catalog: JournalCatalog):
        self.llm = llm  # kept for signature compatibility; never called
        self.catalog = catalog

    @staticmethod
    def _render_profile(rank: int, profile: JournalProfile,
                        field_matches=(), topic_overlaps=(), profile_fit=None) -> str:
        # Use the overlap data that also drove ranking. In particular, the
        # ranker deliberately reports no topic fit for a blank catalog scope.
        shared = sorted(topic_overlaps)
        lines = [
            "## %d. %s" % (rank, profile.name),
            "- 출판사: %s" % (profile.publisher or "카탈로그에 없음"),
            "- 범위(카탈로그 기재): %s" % (profile.scope or "카탈로그에 없음"),
            "- 등재(카탈로그 기재): %s" % (", ".join(profile.indexing) or "카탈로그에 없음"),
        ]
        profile_terms = profile_fit.get("terms", []) if profile_fit else []
        if shared:
            lines.append("- 범위 문구 겹침: " + ", ".join(shared[:12]))
        elif profile_terms:
            lines.append("- 범위 문구 겹침 없음 (프로파일 기준 일치: %s)" %
                         ", ".join(profile_terms[:12]))
        else:
            lines.append("- 범위 문구 겹침 없음")
        reasons = []
        if field_matches:
            reasons.append("분야 일치: " + ", ".join(FIELDS[key] for key in field_matches))
        if topic_overlaps:
            reasons.append("저널 범위 주제어 겹침: " + ", ".join(topic_overlaps[:12]))
        if profile_terms:
            reasons.append("프로파일 기준 일치: " + ", ".join(profile_terms[:12]))
        if not reasons:
            reasons.append("일치하는 분야·주제어 확인 안 됨")
        lines.append("- 추천 사유: " + "; ".join(reasons))
        if not profile.scope.strip():
            lines.append("- 투고 범위 미확인")
        for name, metric in sorted(profile.metrics.items()):
            lines.append("- %s: %s (기준연도 %s, 출처 %s)" % (
                name, metric.get("value"), metric.get("year"), metric.get("source_url")))
        for key, value in sorted(profile.constraints.items()):
            if key == "unverified" and not value:
                continue
            label = _CONSTRAINT_LABELS.get(key, key.replace("_", " ").capitalize())
            if key == "fields" and isinstance(value, (list, tuple)):
                value = [FIELDS.get(item, item) for item in value]
            elif key == "unverified" and isinstance(value, (list, tuple)):
                value = [_CONSTRAINT_LABELS.get(item, str(item).replace("_", " "))
                         for item in value]
            lines.append("- 제출 조건 · %s: %s" % (label, _display_value(value)))
        for article in profile.recent_articles[:3]:
            lines.append("- 카탈로그의 최근 유사 논문: %s (%s)" % (
                article.get("title", ""), article.get("year", "연도 미상")))
        lines.append("- 확인 출처: %s (확인일 %s)" % (profile.source_url, profile.checked_at))
        return "\n".join(lines)

    @staticmethod
    def _basis_lines(row) -> str:
        fit, form = row["profile_fit"], row["format_fit"]
        methods = []
        for design in row["designs"]:
            if isinstance(design, dict):
                methods.append(design["design"] + " " + " ".join(
                    "[p.%s]" % page for page in design.get("pages", [])))
            else:
                methods.append(str(design))
        topic = ", ".join(row["topic_overlaps"]) or "저널 범위 주제어 미확인"
        if fit:
            topic += "; 프로파일 기준 일치: " + (", ".join(fit["terms"]) or "일치 없음")
        else:
            topic += "; 프로파일 미확인"
        method = "%s; 표본 %s편, 기간 %s" % (
            ", ".join(methods) or "방법 미기재",
            fit["n"] if fit else "미확인",
            fit["period"] if fit and fit["period"] is not None else "미확인")
        method_label = "방법 일치 근거 약함" if row["method_score"] == 0 else "방법 적합 근거"
        method_label += " · 신뢰도 " + row["confidence"]
        method_share = fit["method_share"] * 100 if fit else 0
        method_source = fit["source_url"] if fit else "미확인"
        scope_source = (row["profile"].constraints.get("scope_source_url")
                        or row["profile"].source_url)
        lines = [
            "\n- 주제 적합도 %.2f: %s (출처 %s)" % (
                row["topic_score"], topic, scope_source),
            "- %s %.2f: %s; 방법 비중 %.1f%% (프로파일 출처 %s)" % (
                method_label, row["method_score"], method, method_share, method_source),
            "- 형식 적합도 %.2f" % row["format_score"],
        ]
        signals = form["signals"] or ["규정·분량·초록·참고문헌 형식 미확인"]
        lines.extend("- 형식 근거: " + _display_text(signal) for signal in signals)
        lines.append("- 형식 출처: %s (확인일 %s) · 총점 %.2f" % (
            form["source_url"], form["accessed"], row["score"]))
        return "\n".join(lines)

    @staticmethod
    def _fit_lines(fit) -> str:
        """Legacy helper retained for callers; ranking uses _basis_lines."""
        if not fit:
            return ""
        return "\n- 프로파일 기반 적합도(근사): %s; 방법 비중 합 %.1f%%, 출처 %s" % (
            ", ".join(fit["terms"]), fit["method_share"] * 100, fit["source_url"])

    def review(self, dossier: str, basis_text: Optional[str] = None,
               field_selection=None, topic_terms=None, use_profiles: bool = True,
               designs=(), page_texts=None) -> ReviewArtifact:
        profiles = self.catalog.load()
        if not profiles:
            return ReviewArtifact(
                self.agent_id,
                self.title,
                "검증된 저널 카탈로그가 비어 있어 저널을 추천하지 않았습니다.",
            )
        basis = basis_text if basis_text is not None else dossier
        fields = tuple(field_selection or classify_fields(basis, basis))
        ranked = self.catalog.rank_details_for_dossier(
            profiles, basis, field_selection=fields, topic_terms=topic_terms,
            use_profiles=use_profiles, designs=designs, page_texts=page_texts)
        selected = ranked[:self.max_journals]
        content = "\n\n".join(
            ["# 저널 적합도 후보 (카탈로그 기반 결정적 순위)",
             "순위 점수는 주로 주제 적합도로 정해집니다. 방법·형식 점수는 보조 근거이며, 방법 근거가 약하면 별도 표시합니다.",
             "* 표본은 편수, 기간은 프로파일 기재값, 방법 비중은 % 단위입니다. 자료에 없는 값은 미확인으로 표시합니다.",
             "순위 점수 = 주제 적합도(분야·범위·한영 주제어) + 방법 적합도(근사) + 형식 적합도(근사). "
             "이는 편집상 가중치이며 게재 확률이 아니다. 제목에 방법 단서가 없다고 해당 방법을 거부하는 것은 아니다. "
             "프로파일 미확인은 낮은 신뢰도로 표시하며 제외하지 않는다. "
             "등재 상태·지표·제출 조건은 카탈로그 값을 기준연도·출처와 함께 그대로 옮긴 것이며, "
             "최신 값은 투고 전에 각 출처에서 다시 확인해야 한다. JIF와 CiteScore는 서로 다른 지표다."]
            + ([notice] if (notice := self.catalog.expiry_notice(profiles)) else [])
            + (["상위 두 후보 점수 차이가 작습니다. 점수만으로 우열을 단정하지 말고 제출 범위와 편집 정책을 확인하세요.\n"]
                if len(selected) > 1 and
                abs(selected[0]["score"] - selected[1]["score"]) < 0.5 else [])
            + [self._render_profile(rank, row["profile"],
                                    row["field_matches"], row["topic_overlaps"],
                                    row["profile_fit"])
               + self._basis_lines(row)
               for rank, row in enumerate(selected, start=1)]
        )
        return ReviewArtifact(
            self.agent_id, self.title, content,
            {
                "catalog_path": str(self.catalog.path),
                "journal_count": len(profiles),
                "ranked": [row["profile"].journal_id for row in selected],
                "template": True,
                "fit_version": FIT_VERSION,
                "scores": [{key: value for key, value in row.items()
                            if key not in {"profile", "designs"}}
                           for row in selected],
            },
        )
