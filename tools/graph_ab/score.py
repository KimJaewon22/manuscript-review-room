"""Score faultbench runs and prepare side-by-side review of expected issues."""

import argparse
import json
import unicodedata
from pathlib import Path

from media_review.observations import has_chinese_language
from tools.faultbench.score import score as score_faults
from tools.graph_ab.run_ab import MODES, read_json


def language_metrics(result, dialogue):
    text = []
    for row in result["observations"]:
        text.extend(row.get(field, "") for field in ("claim", "impact", "action"))
    for row in result["revisions"]:
        text.extend(row.get(field, "") for field in ("reason", "proposed_text", "request"))
    for field in ("challenges", "responses"):
        text.extend(row.get("reason", "") for row in dialogue.get(field, []))
    han = sum(unicodedata.name(char, "").startswith(
        ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH")) for value in text for char in value)
    return {"han_characters": han, "han_zero": han == 0,
            "chinese_fields": sum(has_chinese_language(value) for value in text)}


def score_runs(summary, manual):
    papers = {row["id"]: row for row in summary["papers"]}
    rows = []
    for run in summary["runs"]:
        row = {key: run[key] for key in ("id", "orchestrator", "llm_calls", "seconds", "wall_seconds",
                                         "dialogue", "exit_code", "skipped")}
        rows.append(row)
        if run["exit_code"] or not run["result"]:
            continue
        path = Path(run["result"])
        result = read_json(path)
        dialogue_path = path.with_name("dialogue.json")
        dialogue = read_json(dialogue_path) if dialogue_path.exists() else {}
        quality = result["quality"]
        valid, rejected = quality["observations_valid"], quality["observations_rejected"]
        row.update(observations=result["observations"],
                   validation_pass_ratio=valid / (valid + rejected) if valid + rejected else None,
                   **language_metrics(result, dialogue))
        case = papers[run["id"]]
        judged = manual.get(run["id"], {}).get(run["orchestrator"], {})
        if "answer_key" in case:
            row["faultbench"] = score_faults(result["observations"], read_json(case["answer_key"]))
        else:
            verdicts = judged.get("expected_issues", {})
            ids = [issue["id"] for issue in case["expected_issues"]]
            reviewed = sum(verdicts.get(key) in ("hit", "partial", "miss") for key in ids)
            hits = sum(verdicts.get(key) == "hit" for key in ids)
            row["expected"] = {
                "total": len(ids), "reviewed": reviewed, "hits": hits, "verdicts": verdicts,
                "recall": hits / len(ids) if ids and reviewed == len(ids) else None,
            }
        if "false_positive_ids" in judged:
            known = {obs["id"] for obs in result["observations"] if obs["severity"] != "strength"}
            false = set(judged["false_positive_ids"])
            if not false <= known:
                raise ValueError("%s %s: 알 수 없는 오탐 관찰 ID" % (run["id"], run["orchestrator"]))
            row["manual_false_positives"] = len(false)
            row["manual_precision"] = (len(known) - len(false)) / len(known) if known else None
    return {"papers": list(papers.values()), "runs": rows}


def _cell(value):
    return "—" if value is None else " ".join(str(value).split()).replace("|", r"\|")


def markdown(scored):
    lines = ["# 오케스트레이터 A/B", "",
             "| 논문 | 방식 | 상태 | 호출 | 초 | 검증 통과율 | 기대 항목 재현율 | 주입 오류 재현율 | 주입 유형 미매칭 | 확인 오탐 | 한자 |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    runs = {(row["id"], row["orchestrator"]): row for row in scored["runs"]}
    for row in scored["runs"]:
        faults = row.get("faultbench", {})
        status = ("실패" if "observations" not in row else "부분" if row["skipped"] else "완료")
        values = (row["id"], row["orchestrator"], status, row["llm_calls"], row["seconds"],
                  row.get("validation_pass_ratio"), row.get("expected", {}).get("recall"),
                  faults.get("overall", {}).get("detection_rate"), faults.get("unmatched_observation_count"),
                  row.get("manual_false_positives"), row.get("han_characters"))
        lines.append("| " + " | ".join(map(_cell, values)) + " |")
    lines.extend(["", "한자 수는 모델이 작성한 관찰·수정안·교차 심사 문구에서 집계합니다. "
                  "인용 필드는 집계에서 제외합니다. 검증 통과율은 근거 검증 지표입니다. "
                  "오류 주입 유형과 매칭되지 않은 지적의 오탐 여부는 원문에서 확인합니다."])
    for paper in scored["papers"]:
        if "expected_issues" not in paper:
            continue
        lines.extend(["", "## " + paper["id"], "",
                      "기대 항목과 관찰은 각 열에 순서대로 표시합니다. 대응 여부는 원문을 보고 판정합니다.", "",
                      "| 기대 항목 | pipeline 판정 | graph 판정 | pipeline 관찰 | graph 관찰 |",
                      "|---|---|---|---|---|"])
        pair = [runs.get((paper["id"], key), {}) for key in MODES]
        expected = paper["expected_issues"]
        observations = [row.get("observations", []) for row in pair]
        for index in range(max(len(expected), *map(len, observations))):
            cells = [None, None, None]
            if index < len(expected):
                item = expected[index]
                cells = ["%s %s %s" % (item["id"], item["description"],
                                       " ".join("p.%s" % p for p in item.get("pages", [])))]
                cells.extend(row.get("expected", {}).get("verdicts", {}).get(item["id"], "판정 대기")
                             for row in pair)
            for column in observations:
                if index >= len(column):
                    cells.append(None)
                    continue
                obs = column[index]
                pages = ", ".join("p.%s" % p for p in obs["pages"])
                cells.append("%s [%s] %s %s" % (obs["id"], obs["confidence"], pages, obs["claim"]))
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--manual", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args()
    scored = score_runs(read_json(args.summary), read_json(args.manual) if args.manual else {})
    if args.json:
        args.json.write_text(json.dumps(scored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = markdown(scored)
    if args.markdown:
        args.markdown.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
