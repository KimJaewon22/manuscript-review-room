"""Cross-model run (backend "cross"): stage -> model routing, the opposite-
model editorial auditor, login gating, no fallback to the other CLI, consent
and API-key rejection. No real CLI is called; a fake CrossBackend records
which model served which role."""

import json
import subprocess
from types import SimpleNamespace

import pytest

import v2_stub
from media_review import cross
from media_review.api_client import ReviewAPIClient
from media_review.budget import ModelCallFailed, call_limit
from media_review.cli import main
from media_review.cli_status import backend_status, cross_unavailable_reason
from media_review.config import ReviewConfig
from media_review.llm import CrossBackend, create_backend
from media_review.models import Observation, ReviewArtifact
from media_review.pipeline import ReviewPipeline
from media_review.rules import detect_cross_agreements, detect_disagreements
from media_review.security import SecurityError
from test_result_api import _error_code, api  # noqa: F401  (fixture)

QUOTES = {
    2: "RQ1: 플랫폼별 차이는 어떠한가?",
    3: "뉴스 신뢰 척도는 Kohring과 Matthes(2007)가 개발한 문항을 번안하여 사용하였다",
    5: "유튜브와 네이버 뉴스 플랫폼 이용자의 신뢰 차이는 저널리즘 실무에 시사점을 준다",
}
QUOTES[1] = v2_stub.make_paper().page_texts[1].splitlines()[-1]
QUOTES[4] = v2_stub.make_paper().page_texts[4].splitlines()[-1]
ROLES = {"'원고 분석가'": "reader", "'이론·신규성 심사위원'": "A",
         "'방법론·통계 심사위원'": "B", "'미디어 분야 심사위원'": "C",
         "'편집 감수자'": "editorial"}


def _role(prompt):
    return next(role for marker, role in ROLES.items() if marker in prompt)


class FakeCross(CrossBackend):
    """counts: observations returned per reviewer call, by model."""

    def __init__(self, counts=None, fail=(), fail_reasons=None):
        self.counts = counts or {"claude": 1, "codex": 1}
        self.fail = set(fail)
        self.fail_reasons = fail_reasons or {}
        self.calls = []  # (role, model)

    def chat_with(self, model, system, user, max_tokens=None, json_mode=False):
        role = _role(user)
        self.calls.append((role, model))
        if (role, model) in self.fail:
            raise ModelCallFailed(model, "simulated failure",
                                  self.fail_reasons.get((role, model), "model_failure"))
        if role == "reader":
            return json.dumps(v2_stub.READER_REPLY, ensure_ascii=False)
        if role == "editorial":
            return json.dumps({"audit": [], "verify": [], "disagreement": [],
                               "revisions": []})
        lens = {"A": "argument", "B": "methods", "C": "industry"}[role]
        # Reviewers now receive only their selected section pages. Keep the
        # fake evidence on pages that belong to each lens so this routing test
        # measures calls rather than triggering evidence-repair retries.
        role_pages = {"A": (2, 1, 5), "B": (3, 4), "C": (5, 3, 1)}[role]
        rows = []
        for page in role_pages[:self.counts[model]]:
            rows.append({"lens": lens, "severity": "minor",
                         "claim": "%s %s 지적 item%d" % (model, role, page),
                         "pages": [page], "evidence_quote": QUOTES[page],
                         "impact": "영향", "action": "조치", "confidence": "medium",
                         "refs": ["S1"] if role == "B" and page == 4 else []})
        return json.dumps({"observations": rows, "novelty": []}, ensure_ascii=False)


def run_cross(tmp_path, monkeypatch, mode="balanced", full=False, fake=None, chief=False):
    fake = fake or FakeCross()
    v2_stub.setup_library(tmp_path, lambda paper: monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: paper))
    v2_stub.write_catalog(tmp_path / "catalog.json")
    monkeypatch.setattr("media_review.pipeline.create_backend", lambda _config: fake)
    config = ReviewConfig(
        output_root=tmp_path / "runs", library_root=tmp_path / "library",
        journal_catalog=tmp_path / "catalog.json", review_mode=mode, backend="cross",
        allow_external=True, cross_full=full, specialist_workers=1,
        chief=chief)
    config.output_root.mkdir()
    pipeline = ReviewPipeline(config)
    paper = v2_stub.make_paper()
    run_dir = config.output_root / paper.document_id
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text(
        json.dumps({"page_count": paper.page_count}), encoding="utf-8")
    pipeline._review(paper, run_dir)
    return pipeline, fake, run_dir / (mode + "-cross")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


# -- routing -----------------------------------------------------------------
def test_stage_models_split_claude_and_codex():
    assert cross.stage_models(("A", "B", "C"), False) == {
        "reader": "claude", "literature_search": "claude",
        "reviewer_A": "claude", "reviewer_B": "codex", "reviewer_C": "codex"}
    assert cross.reviewer_plan(("A", "B"), False) == [
        ("A", "claude", False), ("B", "codex", False)]  # fast: C folded into A
    assert cross.reviewer_plan(("A", "B", "C"), True)[-2:] == [
        ("A", "codex", True), ("B", "claude", True)]


def test_balanced_cross_routes_each_stage_and_keeps_call_count(tmp_path, monkeypatch):
    pipeline, fake, out = run_cross(tmp_path, monkeypatch)
    by_role = dict(fake.calls)
    assert by_role["reader"] == "claude" and by_role["A"] == "claude"
    assert by_role["B"] == "codex" and by_role["C"] == "codex"
    # same count as the single high-performance balanced run: 1 + 3 + 1
    assert len(fake.calls) == pipeline.llm_calls == 5
    models = read(out / "cross_models.json")
    assert models["stages"]["reviewer_B"] == "codex"
    assert models["full_cross"] is False
    assert {row["model"] for row in read(out / "call_log.json")} == {"claude", "codex"}
    meta = read(out / "result.json")["meta"]
    assert meta["backend"] == "cross" and meta["external_transmission"] is True


def test_fast_cross_has_no_reviewer_c(tmp_path, monkeypatch):
    _, fake, _ = run_cross(tmp_path, monkeypatch, mode="fast")
    assert sorted(role for role, _ in fake.calls) == ["A", "B", "editorial", "reader"]


def test_full_cross_adds_two_calls_and_raises_the_cap(tmp_path, monkeypatch):
    pipeline, fake, out = run_cross(tmp_path, monkeypatch, mode="precise", full=True)
    roles = [call for call in fake.calls if call[0] != "editorial"]
    assert sorted(roles) == sorted([
        ("reader", "claude"), ("A", "claude"), ("A", "codex"), ("B", "codex"),
        ("B", "claude"), ("C", "codex")])
    assert pipeline.llm_calls == 7  # single precise is 5; full cross is +2
    assert call_limit("precise", "cross_full") == 10
    assert read(out / "call_budget.json")["limit"] == 10  # rebuttal is opt-in
    assert (out / "specialists" / "argument.codex.md").exists()
    assert read(out / "cross_models.json")["full_cross"] is True


def test_cross_full_needs_precise_and_cross():
    with pytest.raises(ValueError):
        ReviewPipeline(ReviewConfig(backend="cross", allow_external=True,
                                    review_mode="balanced", cross_full=True))
    with pytest.raises(ValueError):
        ReviewPipeline(ReviewConfig(review_mode="precise", cross_full=True))


# -- editorial auditor --------------------------------------------------------
def test_auditor_for_rule():
    assert cross.auditor_for({"claude": 5, "codex": 2}) == "codex"
    assert cross.auditor_for({"claude": 2, "codex": 5}) == "claude"
    assert cross.auditor_for({"claude": 0, "codex": 0}) == "codex"
    assert cross.auditor_for({"claude": 4, "codex": 4}) == "codex"


@pytest.mark.parametrize("counts,auditor", [
    ({"claude": 3, "codex": 1}, "codex"),   # Claude 3 vs Codex 2 -> Codex audits
    ({"claude": 1, "codex": 2}, "claude"),  # Claude 1 vs Codex 4 -> Claude audits
    ({"claude": 2, "codex": 1}, "codex"),   # tie 2 vs 2 -> Codex audits
])
def test_editorial_auditor_is_the_opposite_model(tmp_path, monkeypatch, counts, auditor):
    # Claude serves reviewer A only; Codex serves B and C (two calls).
    _, fake, out = run_cross(tmp_path, monkeypatch, fake=FakeCross(counts=counts))
    models = read(out / "cross_models.json")
    assert models["observation_counts"] == {
        "claude": counts["claude"], "codex": counts["codex"] * 2}
    assert dict(fake.calls)["editorial"] == auditor
    assert models["stages"]["editorial"] == auditor


# -- failure: not run, no substitution -----------------------------------------
def test_codex_failure_is_not_run_and_never_falls_back_to_claude(tmp_path, monkeypatch):
    fake = FakeCross(fail={("B", "codex"), ("C", "codex")})
    _, fake, out = run_cross(tmp_path, monkeypatch, fake=fake)
    assert ("B", "claude") not in fake.calls and ("C", "claude") not in fake.calls
    skipped = {row["stage"]: row
               for row in read(out / "call_budget.json")["skipped_stages"]}
    assert set(skipped) >= {"reviewer_B", "reviewer_C"}
    assert skipped["reviewer_B"]["reason"] == "model_failure"
    assert skipped["reviewer_B"]["model"] == "codex"
    assert read(out / "cross_models.json")["not_run"]
    final = (out / "final_review.md").read_text(encoding="utf-8")
    assert "미수행" in final and "모델 호출 실패" in final and "호출 상한" not in final
    assert read(out / "run_state.json")["skipped_stages"]  # partial: not reused


def test_claude_reader_failure_is_not_run_without_codex_substitute(tmp_path, monkeypatch):
    fake = FakeCross(fail={("reader", "claude")})
    _, fake, out = run_cross(tmp_path, monkeypatch, fake=fake)
    assert ("reader", "codex") not in fake.calls
    assert any(row["stage"] == "reader" and row["reason"] == "model_failure"
               for row in read(out / "call_budget.json")["skipped_stages"])


def test_reader_timeout_is_not_reported_as_call_cap(tmp_path, monkeypatch):
    fake = FakeCross(fail={("reader", "claude")},
                     fail_reasons={("reader", "claude"): "timeout"})
    _, _, out = run_cross(tmp_path, monkeypatch, mode="fast", fake=fake)
    skipped = {row["stage"]: row for row in read(out / "call_budget.json")["skipped_stages"]}
    assert skipped["reader"]["reason"] == "timeout"
    reading = read(out / "reader.json")
    assert reading["failure"] == "timeout"
    assert "호출 상한" not in " ".join(reading["errors"])


def test_editorial_failure_stays_on_its_assigned_model(tmp_path, monkeypatch):
    # Claude 2 vs Codex 1+1 observations is a tie, so Codex audits.
    fake = FakeCross(counts={"claude": 2, "codex": 1}, fail={("editorial", "codex")})
    _, fake, out = run_cross(tmp_path, monkeypatch, fake=fake)
    assert [c for c in fake.calls if c[0] == "editorial"] == [("editorial", "codex")]
    assert any(row["stage"] == "editorial"
               for row in read(out / "call_budget.json")["skipped_stages"])


def test_cross_backend_does_not_call_the_other_cli_on_failure(monkeypatch):
    seen = []
    monkeypatch.setattr("media_review.llm.shutil.which",
                        lambda name: name + "-fake")

    def fake_run(command, **kwargs):
        seen.append(command[0])
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("media_review.llm.time.sleep", lambda _s: None)
    backend = CrossBackend(ReviewConfig(backend="cross", allow_external=True,
                                        request_retries=0))
    with pytest.raises(ModelCallFailed) as caught:
        backend.chat_with("codex", "s", "u")
    assert caught.value.model == "codex"
    assert set(seen) == {"codex-fake"}
    with pytest.raises(RuntimeError):
        backend.chat("s", "u")  # a model must always be named


# -- login gating ----------------------------------------------------------------
@pytest.mark.parametrize("claude,codex,available", [
    (True, True, True), (True, False, False), (False, True, False),
    (False, False, False)])
def test_cross_needs_both_cli_logins(monkeypatch, claude, codex, available):
    monkeypatch.setattr("media_review.cli_status.cli_auth",
                        lambda name, run=None, which=None: ({"claude": claude, "codex": codex}[name], ""))
    monkeypatch.setattr("media_review.cli_status.ollama_available", lambda: True)
    status = backend_status()
    assert status["cross"] is available
    reason = cross_unavailable_reason(status)
    assert bool(reason) is (not available)
    if not claude:
        assert "Claude Code" in reason
    if not codex:
        assert "Codex" in reason


def test_cli_refuses_cross_when_one_login_is_missing(monkeypatch):
    monkeypatch.setattr("media_review.cli.backend_status",
                        lambda: {"claude": True, "codex": False})
    monkeypatch.setattr("sys.argv", ["review", "p.pdf", "--backend", "cross",
                                     "--allow-external"])
    with pytest.raises(SystemExit, match="Codex"):
        main()


def test_api_refuses_cross_when_one_login_is_missing(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr("media_review.api_server.backend_status", lambda: {
        "ollama": True, "claude": True, "codex": False, "cross": False})
    client = ReviewAPIClient(api.server_port, api.token)
    assert _error_code(lambda: client.create_run(
        b"%PDF-1.4\nx", backend="cross", allow_external=True)) == 400
    assert not api.jobs


def test_api_cross_requires_consent_and_records_both_providers(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr("media_review.api_server.backend_status", lambda: {
        "ollama": True, "claude": True, "codex": True, "cross": True})
    client = ReviewAPIClient(api.server_port, api.token)
    assert _error_code(lambda: client.create_run(b"%PDF-1.4\nx", backend="cross")) == 400
    assert _error_code(lambda: client.create_run(
        b"%PDF-1.4\nx", mode="balanced", backend="cross", allow_external=True,
        cross_full=True)) == 400  # full cross is precise-only
    run_id = client.create_run(b"%PDF-1.4\nx", backend="cross",
                               allow_external=True)["id"]
    records = [json.loads(line) for line in (api.config.output_root / "audit.jsonl")
               .read_text(encoding="utf-8").splitlines()]
    consent = next(row for row in records
                   if row["event"] == "external_transmission_consent")
    assert consent["document_id"] == run_id
    assert consent["details"]["providers"] == ["anthropic", "openai"]


# -- consent and keys ---------------------------------------------------------------
def test_cross_cannot_run_without_consent(tmp_path):
    with pytest.raises(SecurityError, match="Anthropic and OpenAI"):
        create_backend(ReviewConfig(backend="cross"))
    with pytest.raises(SecurityError):
        ReviewPipeline(ReviewConfig(backend="cross", output_root=tmp_path))
    assert not list(tmp_path.iterdir())


def test_cli_cross_needs_allow_external(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["review", "p.pdf", "--backend", "cross"])
    with pytest.raises(SystemExit, match="allow-external"):
        main()
    assert "Anthropic and OpenAI" in capsys.readouterr().err


@pytest.mark.parametrize("name", [
    "OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY",
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
def test_cross_rejects_api_key_environment(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(SecurityError):
        create_backend(ReviewConfig(backend="cross", allow_external=True))


def test_cli_cross_full_requires_precise(monkeypatch):
    monkeypatch.setattr("sys.argv", ["review", "p.pdf", "--backend", "cross",
                                     "--allow-external", "--cross-full"])
    with pytest.raises(SystemExit, match="precise"):
        main()


# -- agreement / conflict -----------------------------------------------------------
def _review(agent_id, reviewer, model, lens, *rows):
    return ReviewArtifact(agent_id, "t-" + reviewer, "x", observations=list(rows),
                          metadata={"reviewer": reviewer, "model": model, "lens": lens})


def test_same_finding_from_two_models_is_agreement_and_opposite_is_conflict():
    same = Observation("major", "표본 대표성이 부족하다", [3], "q1", "i", "a", "high")
    also = Observation("major", "표본 대표성이 충분하지 않다", [3], "q2", "i", "a", "high")
    opposite = Observation("strength", "표본이 대표성을 갖는다", [3, 4], "q3", "i", "a", "high")
    reviews = [
        _review("methods", "B", "codex", "methods", same),
        _review("methods", "B-claude", "claude", "methods", also),
        _review("argument", "A", "claude", "argument", opposite),
    ]
    agreements = detect_cross_agreements(reviews)
    assert len(agreements) == 1
    assert agreements[0]["label"] == "모델 간 합의"
    assert agreements[0]["models"] == ["codex", "claude"]
    conflicts = [c for c in detect_disagreements(reviews) if c.get("cross_model")]
    assert conflicts and all(c["cross_model"] == "모델 간 불일치" for c in conflicts)
    assert all(set(c["models"]) == {"codex", "claude"} for c in conflicts)


def test_non_cross_runs_are_untouched():
    strength = Observation("strength", "좋다", [3], "q1", "i", "a", "high")
    major = Observation("major", "나쁘다", [3], "q2", "i", "a", "high")
    plain = [ReviewArtifact("methods", "m", "x", observations=[strength]),
             ReviewArtifact("argument", "a", "x", observations=[major])]
    assert detect_cross_agreements(plain) == []
    assert "cross_model" not in detect_disagreements(plain)[0]
