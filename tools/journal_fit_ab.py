"""Compare fixed editorial judgments on the main and current catalog/ranker."""
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from media_review.journals import JournalCatalog, JournalProfile


def main_file(path):
    return subprocess.check_output(["git", "show", f"main:{path}"], cwd=ROOT).decode("utf-8")


def rank(profiles, cases):
    return {row["id"]: [item.journal_id for item in JournalCatalog.rank_for_dossier(
        profiles, dossier(row))[:3]] for row in cases}


def dossier(row):
    return f'{row["title"]}\n[p.1]\n\uad6d\ubb38 \ucd08\ub85d: {row["abstract"]}\n[p.2]\n\uc5f0\uad6c \ubc29\ubc95\n{row["methods"]}'


def compare(cases):
    original = [JournalProfile(**row) for row in json.loads(main_file("journal_catalog.json"))["journals"]]
    knowledge = {kind: json.loads(main_file(f"media_review/knowledge/{kind}.json"))["items"]
                 for kind in ("journal_profiles", "journal_requirements")}
    baseline = ModuleType("media_review.journal_fit")
    exec(compile(main_file("media_review/journal_fit.py"), "main:journal_fit.py", "exec"), baseline.__dict__)
    baseline.load_knowledge = knowledge.__getitem__
    with patch.dict(sys.modules, {"media_review.journal_fit": baseline}):
        before = rank(original, cases)
    after = rank(JournalCatalog(ROOT / "journal_catalog.json").load(), cases)
    return before, after


def main():
    cases = json.loads((ROOT / "tests/fixtures/journal_fit/editorial_cases.json").read_text(encoding="utf-8"))
    before, after = compare(cases)
    print("| case | main top 3 | main hits | current top 3 | current hits |")
    print("|---|---|---:|---|---:|")
    totals = [0, 0]
    for row in cases:
        name, plausible = row["id"], set(row["plausible"])
        b, a = before[name], after[name]
        hits = [len(plausible.intersection(ranked)) for ranked in (b, a)]
        totals = [prior + hit for prior, hit in zip(totals, hits)]
        print(f"| {name} | {', '.join(b)} | {hits[0]}/3 | {', '.join(a)} | {hits[1]}/3 |")
    print(f"| Total | | {totals[0]}/{3 * len(cases)} | | {totals[1]}/{3 * len(cases)} |")


if __name__ == "__main__":
    main()
