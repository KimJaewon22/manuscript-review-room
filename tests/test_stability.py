"""Stability uses synthetic manuscript text and mocked calls only."""
import copy
import json
from contextlib import contextmanager

import pytest

from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import build_parser, _config_from_args
from media_review.config import ReviewConfig
from media_review.model_tiers import current_stage, stage_tier, LOW
from media_review.models import Observation
from media_review.pipeline import ReviewPipeline, _cache_key, _effective_prompt_version
from media_review.preprocess import build_pre
from media_review.trace import build_trace
from test_reviewers_v2 import ScriptedLlm, _obs
from v2_stub import make_paper


def response(claim, confidence='medium', cause='신뢰도'):
    row = _obs('methods', claim, 3, '뉴스 신뢰 척도는 Kohring과 Matthes(2007)가 개발한 문항을 번안하여 사용하였다')
    row.update(confidence=confidence, action='뉴스 신뢰 척도의 ' + cause + ' 근거를 보고한다')
    return row


def run_repeat(monkeypatch, first, second, cap=10, uniform=False):
    config = ReviewConfig(stability_pass=True, model_tier='uniform' if uniform else 'tiered')
    pipeline = ReviewPipeline(config)
    pipeline._call_cap = cap
    paper = make_paper()
    pre = build_pre(paper)
    reading = {'map': {}, 'claims': []}
    agent = ReviewerAgent(ScriptedLlm({'observations': first}), 'B', profile='full')
    outcome = agent.review(paper, pre, reading)
    tiers = []
    configs = []
    class Backend:
        def chat(self, *args, **kwargs):
            tiers.append(stage_tier(current_stage.get()))
            return json.dumps({'observations': second}, ensure_ascii=False)
    def backend(config):
        configs.append(config)
        return Backend()
    monkeypatch.setattr('media_review.pipeline.create_backend', backend)
    result = pipeline._stability_review(agent, outcome, paper, pre, reading)
    return pipeline, agent, result, tiers, configs


def test_default_off_cli_and_separate_cache():
    assert not ReviewConfig().stability_pass
    assert not _config_from_args(build_parser().parse_args([])).stability_pass
    assert _config_from_args(build_parser().parse_args(['--stability-pass'])).stability_pass
    assert _cache_key(ReviewConfig()) != _cache_key(ReviewConfig(stability_pass=True))
    assert 'dedup2' in _effective_prompt_version(ReviewConfig())


def test_repeat_agreement_and_high_confidence_singles_from_both_runs(monkeypatch):
    first = [response('뉴스 신뢰 척도의 신뢰도가 보고되지 않았다'),
             response('H1의 이론 근거가 부족하다', 'high'),
             response('표본 크기가 작아 검정력이 부족하다')]
    second = [response('뉴스 신뢰 척도에 대한 신뢰도 보고가 누락되었다'),
              response('뉴스 신뢰 척도의 타당도가 확인되지 않았다', 'high', '타당도')]
    pipeline, agent, result, tiers, configs = run_repeat(monkeypatch, first, second, uniform=True)
    claims = [obs.claim for _, obs, _ in result['rows']]
    assert claims == [first[0]['claim'], first[1]['claim'], second[1]['claim']]
    assert pipeline.llm_calls == 1 and tiers == [LOW]
    assert configs[0].model_tier == 'tiered'
    artifacts = agent.artifacts(result)
    trace = build_trace(artifacts, artifacts, {'status': 'completed'}, [])
    repeated = next(row for row in trace['candidates'] if ':stability:' in row['candidate_id'])
    assert repeated['final']['observation_ids']
    assert all(obs.pages and obs.evidence_quote for r in artifacts for obs in r.observations)
    assert any(row['stability']['status'] == 'not_repeated' for row in trace['candidates'])


def test_repeat_does_not_vote_for_same_variable_different_cause(monkeypatch):
    _, _, result, _, _ = run_repeat(monkeypatch,
        [response('뉴스 신뢰 척도의 신뢰도 근거가 부족하다')],
        [response('뉴스 신뢰 척도의 타당도 근거가 부족하다', cause='타당도')])
    assert result['rows'] == []


def test_repeat_invalid_evidence_dropped_without_second_call(monkeypatch):
    bad = response('뉴스 신뢰 척도의 신뢰도 근거가 부족하다', 'high')
    bad['evidence_quote'] = '원고에 없는 가짜 인용문'
    pipeline, _, result, tiers, _ = run_repeat(monkeypatch, [], [bad])
    assert result['rows'] == [] and pipeline.llm_calls == 1 and tiers == [LOW]


def test_repeat_cap_does_not_silently_drop_first_run(monkeypatch):
    # First call is counted before invoking the repeat; explicit cap is final.
    first = [response('뉴스 신뢰 척도의 신뢰도 근거가 부족하다')]
    config = ReviewConfig(stability_pass=True)
    pipeline = ReviewPipeline(config)
    pipeline._call_cap = pipeline.llm_calls = 1
    agent = ReviewerAgent(ScriptedLlm({'observations': first}), 'B', profile='full')
    paper = make_paper()
    pre = build_pre(paper)
    original = agent.review(paper, pre, {'map': {}, 'claims': []})
    monkeypatch.setattr('media_review.pipeline.create_backend', lambda cfg: ScriptedLlm({'observations': []}))
    result = pipeline._stability_review(agent, original, paper, pre, {'map': {}, 'claims': []})
    assert len(result['rows']) == 1 and result['skipped_chunks'] == 1
    assert pipeline.llm_calls == 1

@pytest.mark.parametrize('enabled,extra', [(False, 0), (True, 1)])
def test_pipeline_repeat_call_count_cache_and_trace(tmp_path, monkeypatch, enabled, extra):
    import v2_stub
    from media_review.models import ReviewArtifact
    v2_stub.write_catalog(tmp_path / 'catalog.json')
    config = ReviewConfig(output_root=tmp_path / 'output', library_root=tmp_path / 'library',
                          journal_catalog=tmp_path / 'catalog.json', review_mode='fast',
                          stability_pass=enabled, specialist_workers=1)
    config.output_root.mkdir()
    paper = make_paper()
    run_dir = config.output_root / paper.document_id
    run_dir.mkdir()
    llm = v2_stub.StubLLM()
    monkeypatch.setattr('media_review.pipeline.create_backend', lambda cfg: llm)
    pipeline = ReviewPipeline(config)
    pipeline._review(paper, run_dir)
    assert pipeline.llm_calls == 3 + extra
    stages = [row['stage'] for row in pipeline.call_log]
    assert stages.count('stability_B') == extra
    result_dir = run_dir / 'fast-ollama'
    state = json.loads((result_dir / 'run_state.json').read_text(encoding='utf-8')) if (result_dir / 'run_state.json').exists() else json.loads((run_dir / 'run_state.json').read_text(encoding='utf-8'))
    assert state['stability_pass'] == enabled
    again = ReviewPipeline(config)
    again._review(paper, run_dir)
    assert again.llm_calls == 0


def test_dedup_reason_and_original_ids_reach_final_trace():
    first = response('뉴스 신뢰 척도의 신뢰도가 보고되지 않았다')
    second = response('뉴스 신뢰 척도에 대한 신뢰도 보고가 누락되었다')
    paper = make_paper()
    agent = ReviewerAgent(ScriptedLlm({'observations': [first, second]}), 'B', profile='full')
    outcome = agent.review(paper, build_pre(paper), {'map': {}, 'claims': []})
    artifacts = agent.artifacts(outcome)
    trace = build_trace(artifacts, artifacts, {'status': 'completed'}, [])
    records = [r for c in trace['candidates'] for r in c['merge']['records']]
    assert records and all(r['reason'] and len(r['original_ids']) == 2 for r in records)
    assert all(c['final']['observation_ids'] for c in trace['candidates'])


def test_cross_repeat_uses_same_provider_low_model_and_keeps_failure_visible(monkeypatch):
    from media_review.llm import CrossBackend
    from media_review.budget import ModelCallFailed
    from media_review.model_tiers import model_id
    config = ReviewConfig(backend='cross', allow_external=True, stability_pass=True)
    pipeline = ReviewPipeline(config)
    pipeline._call_cap = 10
    agent = ReviewerAgent(ScriptedLlm({'observations': [response('뉴스 신뢰 척도의 신뢰도가 보고되지 않았다')]}),
                          'B', profile='full', model='codex')
    paper = make_paper()
    pre = build_pre(paper)
    outcome = agent.review(paper, pre, {'map': {}, 'claims': []})
    providers = []
    class Backend(CrossBackend):
        def __init__(self):
            pass
        def chat_with(self, provider, *args, **kwargs):
            providers.append(provider)
            assert stage_tier(current_stage.get()) == LOW
            raise ModelCallFailed(provider, 'synthetic failure', 'model_failure')
    monkeypatch.setattr('media_review.pipeline.create_backend', lambda cfg: Backend())
    result = pipeline._stability_review(agent, outcome, paper, pre, {'map': {}, 'claims': []})
    assert providers == ['codex'] and pipeline.llm_calls == 1
    assert len(result['rows']) == 1 and result['skipped_chunks'] == 0
    assert result['failed_chunks'] == 1
    assert pipeline.call_log[0]['model_id'] == model_id('codex', 'tiered', 'literature_search')
    assert pipeline.call_log[0]['status'] == 'model_failure'
