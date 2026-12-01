import json
import re
import warnings
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Dict, List
from urllib.parse import urlparse


@dataclass
class JournalProfile:
    journal_id: str
    name: str
    publisher: str
    scope: str
    indexing: List[str]
    metrics: Dict[str, object]
    constraints: Dict[str, object]
    recent_articles: List[Dict[str, object]]
    source_url: str
    checked_at: str


class JournalCatalog:
    ALLOWED_INDEXES = {"SSCI", "SCIE", "ESCI", "SCOPUS", "KCI"}

    def __init__(self, path: Path):
        self.path = path.resolve()

    def load(self, max_age_days: int = 400) -> List[JournalProfile]:
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        profiles = [JournalProfile(**item) for item in data.get("journals", [])]
        for profile in profiles:
            self._validate(profile, max_age_days)
        notice = self.expiry_notice(profiles, max_age_days)
        if notice:
            warnings.warn(notice, stacklevel=2)
        return profiles

    @staticmethod
    def expiry_notice(profiles, max_age_days: int = 400) -> str:
        today = date.today()
        expiring = [(profile.name, max_age_days - (today - datetime.strptime(
            profile.checked_at, "%Y-%m-%d").date()).days) for profile in profiles]
        expiring = [(name, remaining) for name, remaining in expiring if 0 <= remaining <= 60]
        if not expiring:
            return ""
        return ("학술지 카탈로그 출처 재확인이 필요합니다. "
                "만료까지 남은 날짜 " +
                ", ".join("%s %d일" % pair for pair in expiring))

    @classmethod
    def _validate(cls, profile: JournalProfile, max_age_days: int) -> None:
        unknown = set(profile.indexing).difference(cls.ALLOWED_INDEXES)
        if unknown:
            raise ValueError("Unknown journal indexes: %s" % ", ".join(sorted(unknown)))
        parsed = urlparse(profile.source_url)
        if parsed.scheme != "https" or not parsed.netloc:
            raise ValueError("Journal source_url must be an HTTPS source.")
        checked = datetime.strptime(profile.checked_at, "%Y-%m-%d").date()
        age = (date.today() - checked).days
        if age < 0 or age > max_age_days:
            raise ValueError(
                "Journal profile is stale or future-dated: %s" % profile.name
            )
        for metric_name, metric in profile.metrics.items():
            if not isinstance(metric, dict):
                raise ValueError("Metric %s must include value/year/source." % metric_name)
            required = {"value", "year", "source_url"}
            if not required.issubset(metric):
                raise ValueError("Metric %s is missing provenance." % metric_name)

    def render_for_prompt(self, profiles: List[JournalProfile]) -> str:
        return json.dumps(
            [profile.__dict__ for profile in profiles],
            ensure_ascii=False,
            indent=2,
        )

    @staticmethod
    def rank_for_dossier(
        profiles: List[JournalProfile], dossier: str,
        field_selection=None, topic_terms=None, **fit_options,
    ) -> List[JournalProfile]:
        """Order by the shared topic + method + format fit score."""
        return [row["profile"] for row in JournalCatalog.rank_details_for_dossier(
            profiles, dossier, field_selection=field_selection,
            topic_terms=topic_terms, **fit_options)]

    @staticmethod
    def _terms(text: str) -> set:
        return set(re.findall(r"[A-Za-z\uac00-\ud7a3]{2,}", str(text).casefold()))

    @classmethod
    def dossier_topic_terms(cls, dossier: str, topic_terms=None) -> set:
        """Prefer supplied/preprocessed topics, then title and keyword lines."""
        if topic_terms:
            source = " ".join(str(term) for term in topic_terms)
        else:
            lines = [line.strip() for line in dossier.splitlines() if line.strip()]
            title = lines[0] if lines else ""
            match = re.search(
                r"(?:\uc8fc\uc81c\uc5b4|\ud0a4\uc6cc\ub4dc|key\s*words?)\s*[:\uFF1A]\s*([^\r\n]+)",
                dossier, re.I)
            source = title + " " + (match.group(1) if match else "")
        from .journal_fit import concepts
        return concepts(source)

    @classmethod
    def rank_details_for_dossier(
        cls, profiles: List[JournalProfile], dossier: str,
        field_selection=None, topic_terms=None, use_profiles=True,
        designs=(), page_texts=None,
    ) -> List[Dict[str, object]]:
        """Add topic, method and known format evidence on one scoring path."""
        from .fields import classify_fields
        from .journal_fit import score_rows

        fields = tuple(field_selection or classify_fields(dossier, dossier))
        paper_terms = cls.dossier_topic_terms(dossier, topic_terms)
        return score_rows(profiles, dossier, fields, paper_terms,
                          use_profiles=use_profiles, designs=designs,
                          page_texts=page_texts)
