"""Replay the chief arbiter on one finished graph run: one model call per paper.

The run must have been made without the arbiter, so result.json holds the
findings for arbitration. New runs mark this in run_state.json.
The same call and the same code checks as the live graph are used; nothing else
is re-run. Findings the arbiter removes are scored against the fault answer key
before and after, so a lost real finding shows up as a lost injection.

    python -m tools.graph_ab.arbiter_replay <summary.json> --backend claude --allow-external --dry-run
"""

import argparse
import json
import re
import sys
from pathlib import Path

from media_review.graph import chief_arbiter
from media_review.models import Observation, ReviewArtifact
from tools.faultbench.score import score

FIELDS = ("severity", "claim", "pages", "evidence_quote", "impact", "action", "confidence")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def load_page_texts(run_dir):
    """Page texts from the run's chunk files ('--- PAGE n ---' markers)."""
    pages = {}
    for path in sorted((Path(run_dir) / "chunks").glob("*.txt")):
        parts = re.split(r"^--- PAGE (\d+) ---$", path.read_text(encoding="utf-8"), flags=re.M)
        for number, text in zip(parts[1::2], parts[2::2]):
            pages.setdefault(int(number), text.strip())
    return pages


def load_reviews(rows):
    """One ReviewArtifact per reviewer id; rows keep their report order."""
    reviews = {}
    for row in rows:
        review = reviews.setdefault(row["agent_id"], ReviewArtifact(
            row["agent_id"], row["agent_id"], "", metadata={"reviewer": row["agent_id"]}))
        review.observations.append(Observation(**{key: row[key] for key in FIELDS}))
    return list(reviews.values())


def already_arbitrated(run_dir, dialogue):
    if "arbiter" not in dialogue:
        return False
    state = run_dir / "run_state.json"
    return not state.is_file() or read_json(state).get("arbiter") is not False


def replay(run_dir, key, chat):
    """Return the arbiter's decisions and the before/after fault score for one run."""
    run_dir = Path(run_dir)
    result, dialogue = read_json(run_dir / "result.json"), read_json(run_dir / "dialogue.json")
    if already_arbitrated(run_dir, dialogue):
        raise ValueError("%s: 이미 중재자가 돈 실행입니다. 중재 이전 실행이 필요합니다." % run_dir)
    rows = result["observations"]
    pages = load_page_texts(run_dir)
    reviews = load_reviews(rows)
    items = chief_arbiter.make_items(reviews, dialogue, pages)
    out = {"findings": len(items), "merges": [], "rulings": [], "rejected": [], "removed": []}
    if len(items) >= 2:
        raw = chat(chief_arbiter.SYSTEM, chief_arbiter.prompt(items))
        merges, rulings, rejected = chief_arbiter.check_decisions(raw, items, pages)
        removed = chief_arbiter.apply(merges, rulings, items)
        out.update(merges=merges, rulings=rulings, rejected=rejected)
        gone = {items[int(fid[1:]) - 1].observation.observation_id for fid in removed}
    else:
        gone = set()
    after = [row for row in rows if Observation(**{k: row[k] for k in FIELDS}).observation_id not in gone]
    out["removed"] = sorted(gone)
    out["observations_before"], out["observations_after"] = len(rows), len(after)
    if key is not None:
        before_score, after_score = score(rows, key), score(after, key)
        out.update(injections=before_score["overall"]["injected"],
                   detected_before=before_score["overall"]["detected"],
                   detected_after=after_score["overall"]["detected"],
                   lost=[(a["type"], a["page"]) for a, b in zip(before_score["per_injection"],
                                                                after_score["per_injection"])
                         if a["detected"] and not b["detected"]])
    return out


def run_dir_of(run):
    return Path(run["result"]).parent


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--backend", default="claude")
    parser.add_argument("--allow-external", action="store_true")
    parser.add_argument("--model-tier", choices=("tiered", "uniform"), default=None,
                        help="tiered(기본)는 단계별 모델, uniform은 CLI 기본 모델. 중재 실행(run_ab)과 같은 값을 써야 한다")
    parser.add_argument("--json", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="호출 없이 대상과 호출 수만 출력")
    args = parser.parse_args(argv)
    summary = read_json(args.summary)
    papers = {paper["id"]: paper for paper in summary["papers"]}
    targets = [(run, papers[run["id"]]) for run in summary["runs"]
               if run.get("result") and "answer_key" in papers[run["id"]]]
    if args.dry_run:
        for run, _ in targets:
            run_dir = run_dir_of(run)
            dialogue = read_json(run_dir / "dialogue.json")
            state = "이미 중재됨" if already_arbitrated(run_dir, dialogue) else "대상"
            sys.stdout.write("%s: %s (모델 호출 1회)\n" % (run["id"], state))
        sys.stdout.write("총 호출 %d회 이하\n" % len(targets))
        return 0
    from media_review.config import ReviewConfig
    from media_review.llm import create_backend
    options = {"backend": args.backend, "allow_external": args.allow_external}
    if args.model_tier:
        options["model_tier"] = args.model_tier
    backend = create_backend(ReviewConfig(**options))

    def chat(system, prompt):
        # Same stage name as the live graph, so a tiered run picks the same model.
        from media_review.model_tiers import current_stage
        current_stage.set("graph_chief_arbiter")
        return backend.chat(system, prompt, max_tokens=2200, json_mode=True)

    results = {}
    for run, paper in targets:
        results[run["id"]] = replay(run_dir_of(run), read_json(paper["answer_key"]), chat)
        row = results[run["id"]]
        sys.stdout.write("%s: 지적 %d→%d, 적중 %d→%d/%d, 묶음 %d, 판정 %d, 거부 %d, 잃은 주입 %s\n" % (
            run["id"], row["observations_before"], row["observations_after"],
            row["detected_before"], row["detected_after"], row["injections"],
            len(row["merges"]), len(row["rulings"]), len(row["rejected"]), row["lost"] or "없음"))
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
