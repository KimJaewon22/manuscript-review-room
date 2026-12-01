import json
from pathlib import Path

import pytest

from media_review import concern_checklist as cc
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.pipeline import _cache_key, _effective_prompt_version

FIXTURE = Path(__file__).parent / "fixtures" / "concern_checklist_synthetic.json"
READING = {"map": {}, "claims": []}


def test_real_knowledge_file_not_shipped_yet_and_loader_degrades():
    assert cc.select_concerns(["survey"]) == [] or cc.CHECKLIST_PATH.exists()


def test_loader_excludes_uncheckable_and_orders_by_design_then_frequency():
    survey = [row["type"] for row in cc.select_concerns({"survey"}, path=FIXTURE)]
    assert survey[:2] == ["일반화 범위", "표본 대표성"]
    assert "윤리 승인 실제 이행" not in survey
    # design-mismatched items come last
    assert survey[-2:] == ["코딩 신뢰도", "조작 점검"]
    experiment = [row["type"] for row in cc.select_concerns({"experiment"}, path=FIXTURE)]
    assert experiment == ["일반화 범위", "표본 대표성", "조작 점검", "코딩 신뢰도"]


def test_limit_and_default():
    assert len(cc.select_concerns((), limit=2, path=FIXTURE)) == 2
    assert cc.DEFAULT_MAX_ITEMS == 12 and ReviewConfig().concern_checklist_max == 12


@pytest.mark.parametrize("mutate", [
    lambda rows: rows[0].pop("check_questions"),
    lambda rows: rows[0].update(check_questions=[]),
    lambda rows: rows[0].update(text_checkable="yes"),
    lambda rows: rows[0].update(freq_papers="many"),
    lambda rows: rows[1].update(type=rows[0]["type"]),
])
def test_loader_rejects_malformed(tmp_path, mutate):
    rows = json.loads(FIXTURE.read_text(encoding="utf-8"))
    mutate(rows)
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError):
        cc.load_concerns(bad)


def _prompt(key, pre, **kwargs):
    return ReviewerAgent(None, key, mode="fast", profile="full", **kwargs)._prompt(
        pre, READING, "[p.1] source", "scope")


@pytest.mark.parametrize("key", ["A", "B"])
def test_off_prompt_is_byte_identical_and_on_adds_only_the_block(key):
    items = cc.select_concerns({"survey"}, path=FIXTURE)
    off = _prompt(key, {})
    assert _prompt(key, {"concern_checklist": []}) == off
    assert "<심사자 지적 점검표>" not in off
    on = _prompt(key, {"concern_checklist": items})
    block = cc.concern_block(items)
    assert block in on and on.replace(block + "\n", "", 1) == off
    assert "SECRET_EXAMPLE_QUOTE" not in on and "표집 방법과 응답률" in on


def test_split_a_lens_prompts_and_reviewer_c_get_block_only_for_a_b():
    items = cc.select_concerns((), path=FIXTURE)
    pre = {"concern_checklist": items}
    split = _prompt("A", pre, lens_only="theory")
    assert "<심사자 지적 점검표>" in split and "- industry:" not in split
    assert "<심사자 지적 점검표>" not in _prompt("C", pre)


def test_config_cli_version_and_cache_key():
    default = _config_from_args(build_parser().parse_args(["paper.pdf"]))
    assert default.concern_checklist is False
    cfg = _config_from_args(build_parser().parse_args(
        ["paper.pdf", "--concern-checklist", "--concern-checklist-max", "5"]))
    assert cfg.concern_checklist and cfg.concern_checklist_max == 5
    assert "-ccl-v1" not in _effective_prompt_version(ReviewConfig(full_input=False, referee_mode=False))
    assert _effective_prompt_version(ReviewConfig(full_input=False, referee_mode=False, concern_checklist=True)).endswith("-ccl-v1")
    assert _cache_key(ReviewConfig(full_input=False, referee_mode=False)) == _cache_key(ReviewConfig(full_input=False, referee_mode=False, concern_checklist=False))
    assert _cache_key(ReviewConfig(full_input=False, referee_mode=False)) != _cache_key(ReviewConfig(full_input=False, referee_mode=False, concern_checklist=True))


@pytest.mark.parametrize("enabled", [False, True])
def test_pipeline_records_items_in_call_log_and_prompt(tmp_path, monkeypatch, enabled):
    import v2_stub
    from test_stability import make_paper
    from media_review.pipeline import ReviewPipeline
    monkeypatch.setattr(cc, "CHECKLIST_PATH", FIXTURE)
    v2_stub.write_catalog(tmp_path / "catalog.json")
    config = ReviewConfig(full_input=False, referee_mode=False, output_root=tmp_path / "output", library_root=tmp_path / "library",
                          journal_catalog=tmp_path / "catalog.json", review_mode="fast",
                          specialist_workers=1, concern_checklist=enabled, concern_checklist_max=3)
    config.output_root.mkdir()
    paper = make_paper()
    run_dir = config.output_root / paper.document_id
    run_dir.mkdir()
    llm = v2_stub.StubLLM()
    monkeypatch.setattr("media_review.pipeline.create_backend", lambda cfg: llm)
    pipeline = ReviewPipeline(config)
    pipeline._review(paper, run_dir)
    reviewer_rows = [row for row in pipeline.call_log if row["stage"].startswith(("reviewer_A", "reviewer_B"))]
    assert reviewer_rows
    if enabled:
        assert all(row["concern_checklist_items"] == 3 for row in reviewer_rows)
        hits = [p for p in llm.prompts if "<심사자 지적 점검표>" in p]
        assert len(hits) == len(reviewer_rows) and all("SECRET_EXAMPLE_QUOTE" not in p for p in hits)
    else:
        assert all("concern_checklist_items" not in row for row in pipeline.call_log)
        assert not any("<심사자 지적 점검표>" in p for p in llm.prompts)


REAL = Path(__file__).parent / "fixtures" / "concerns_real_format.json"


def test_loader_reads_real_public_review_file_format():
    rows = cc.load_concerns(REAL)
    assert len(rows) == 15
    picked = cc.select_concerns({"survey"}, path=REAL)
    assert 0 < len(picked) <= 12 and all(row["text_checkable"] for row in picked)
    assert len(cc.select_concerns((), limit=50, path=REAL)) == sum(r["text_checkable"] for r in rows)
    block = cc.concern_block(picked)
    assert all(row["check_questions"][0] in block for row in picked)
    assert not any(ex["quote"] in block for row in picked for ex in row["examples"])
