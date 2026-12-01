import json
from collections import defaultdict

import pytest

from tools.retrieval_eval import core
from tools.retrieval_eval.queries_tool import main


def _write(path, rows):
    path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return path


def _query(query_id, query, *references, note=""):
    return {"id": query_id, "query": query, "relevant": list(references), "note": note}


def _check(queries, profiles):
    return main(["check", str(queries), "--profiles", str(profiles)])


def _split(queries, profiles, dev, holdout, *options):
    return main([
        "split", str(queries), "--profiles", str(profiles),
        "--dev", str(dev), "--holdout", str(holdout), *options,
    ])


@pytest.fixture
def profiles(tmp_path):
    return _write(tmp_path / "profiles.json", [
        {"title": "지역 뉴스 이용 시민 참여", "year": 2024, "doi": "10.1234/news"},
        {"title": "Community Media Practices", "year": 2025, "doi": ""},
        {"title": "example - 삭제할 예시", "year": 2025, "doi": "10.1234/sample"},
    ])


@pytest.mark.parametrize("per_paper", [None, 3])
def test_skeleton_defaults_custom_count_and_references(tmp_path, profiles, per_paper):
    output = tmp_path / "skeleton.json"
    options = [] if per_paper is None else ["--per-paper", str(per_paper)]
    assert main(["skeleton", str(profiles), "--out", str(output), *options]) == 0
    rows = json.loads(output.read_text(encoding="utf-8"))
    count = per_paper or 2
    assert rows == [
        _query(f"q-{i:03d}", "", ref, note=f"TODO: {title} 에 대한 질의를 쓰세요")
        for i, (ref, title) in enumerate(
            [("10.1234/news", "지역 뉴스 이용 시민 참여")] * count
            + [("Community Media Practices|2025", "Community Media Practices")] * count,
            1,
        )
    ]
    with pytest.raises(ValueError, match="empty query"):
        core.load_queries(output)


def test_check_reports_every_required_error(tmp_path, profiles, capsys):
    queries = _write(tmp_path / "queries.json", [
        _query("q-1", "   ", "10.1234/news", note="TODO: 삭제"),
        _query("q-1", "현장 조사 방법", "10.1234/unknown"),
        _query("q-3", "설문과 면담"),
    ])
    assert _check(queries, profiles) == 1
    errors = capsys.readouterr().err
    for message in ("질의가 비어", "TODO가 남아", "ID가 중복", "정답 논문을 프로필에서 찾을 수 없습니다",
                    "정답 논문이 한 편 이상"):
        assert message in errors
    assert "오류:" in errors


def test_check_warnings_keep_success_and_use_evaluator_aliases(tmp_path, profiles, capsys):
    queries = _write(tmp_path / "queries.json", [
        _query("q-1", "지역 뉴스 이용 시민 대상 조사", "https://doi.org/10.1234/NEWS"),
        _query("q-2", "지역  뉴스 이용 시민 대상 조사", "지역 뉴스: 이용 시민 참여|2024"),
        _query("q-3", "어떤 수단이 사용됐는가?", "community media practices|2025"),
    ])
    assert _check(queries, profiles) == 0
    output = capsys.readouterr().err
    for message in ("제목을 베낀 질의", "과대평가", "질의 문자열이 1행과 중복",
                    "논문당 질의 수에 편차"):
        assert message in output
    assert "경고:" in output and "오류:" not in output


def test_check_below_title_copy_threshold_and_balanced(tmp_path, profiles, capsys):
    queries = _write(tmp_path / "queries.json", [
        _query("q-1", "지역 뉴스 이용은 어떤 변화를 낳았나?", "10.1234/news"),
        _query("q-2", "What was the sampling frame?", "Community Media Practices|2025"),
    ])
    assert _check(queries, profiles) == 0
    assert capsys.readouterr().err == ""


@pytest.fixture
def split_data(tmp_path):
    profiles = _write(tmp_path / "profiles.json", [
        {"title": f"Title {i}", "year": 2024, "doi": f"10.1234/paper{i}"}
        for i in range(12)
    ])
    rows = [
        row
        for i in range(12)
        for row in (
            _query(f"q-{i}-a", f"Respondent recruitment example {i}", f"10.1234/paper{i}"),
            _query(f"q-{i}-b", f"Study observation example {i}", f"TITLE: {i}|2024"),
        )
    ]
    queries = _write(tmp_path / "queries.json", rows)
    return profiles, queries, tmp_path / "dev.json", tmp_path / "holdout.json"


def test_split_is_reproducible_disjoint_and_stable_when_inputs_grow(split_data, capsys):
    profiles, queries, dev, holdout = split_data
    options = ("--seed", "repeatable", "--holdout-ratio", "0.5")
    assert _split(queries, profiles, dev, holdout, *options) == 0
    assert "홀드아웃이 작아 효과를 주장할 수 없음" in capsys.readouterr().err

    def assignment():
        papers = defaultdict(set)
        for side, path in (("dev", dev), ("holdout", holdout)):
            for row in core.load_queries(path):
                for reference in row["relevant"]:
                    key = core.normalize_relevant(reference)
                    number = key.partition("paper")[2] if key.startswith("doi:") else key[11:].partition("|")[0]
                    papers[number].add(side)
        return papers

    before = assignment()
    assert len(before) == 12
    assert all(len(sides) == 1 for sides in before.values())
    original_outputs = (dev.read_bytes(), holdout.read_bytes())
    assert _split(queries, profiles, dev, holdout, *options) == 0
    assert (dev.read_bytes(), holdout.read_bytes()) == original_outputs

    rows = list(reversed(core.load_queries(queries)))
    rows.extend([
        _query("new-existing", "Additional question", "10.1234/paper0"),
        _query("new-paper", "Another topic", "10.1234/paper12"),
    ])
    _write(queries, rows)
    profile_rows = json.loads(profiles.read_text(encoding="utf-8"))
    _write(profiles, profile_rows + [{"title": "Title 12", "year": 2024, "doi": "10.1234/paper12"}])
    assert _split(queries, profiles, dev, holdout, *options) == 0
    after = assignment()
    assert len(after) == 13
    assert {number: after[number] for number in before} == before


def test_split_rejects_crossing_multi_paper_query_without_overwriting_outputs(split_data, capsys):
    profiles, queries, dev, holdout = split_data
    assert _split(queries, profiles, dev, holdout) == 0
    original = dev.read_bytes(), holdout.read_bytes()
    left, right = core.load_queries(dev)[0], core.load_queries(holdout)[0]
    rows = core.load_queries(queries)
    rows.append(_query("conflict", "Cross-paper comparison", left["relevant"][0], right["relevant"][0]))
    _write(queries, rows)
    assert _split(queries, profiles, dev, holdout) == 1
    assert "정답 논문이 양쪽에 배정" in capsys.readouterr().err
    assert (dev.read_bytes(), holdout.read_bytes()) == original


def test_split_requires_valid_input_and_nonempty_outputs(tmp_path, profiles, capsys):
    queries, dev, holdout = [tmp_path / name for name in ("queries.json", "dev.json", "holdout.json")]
    _write(queries, [_query("q1", "", "10.1234/news")])
    assert _split(queries, profiles, dev, holdout) == 1
    assert "질의가 비어" in capsys.readouterr().err
    _write(queries, [_query("q1", "What data were used?", "10.1234/news")])
    assert _split(queries, profiles, dev, holdout) == 1
    assert "한쪽 질의 세트가 비어" in capsys.readouterr().err
    assert not dev.exists() and not holdout.exists()
