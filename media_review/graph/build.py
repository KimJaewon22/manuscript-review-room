"""Assemble the bounded review graph around the pipeline's counted backend."""

from collections import defaultdict
from itertools import product
from time import monotonic

from ..budget import CallBudgetExceeded, ModelCallFailed, skipped_stage
from ..cross import CHIEF_PLAN_MODEL, OPPOSITE
from ..observations import merge_observations, render_observations
from . import chief_arbiter, chief_gate, dialogue
from .runtime import load_runtime
from .state import State


def _challengers(targets, reviewers, cross):
    eligible = {}
    for key, models in reviewers.items():
        for model in models:
            eligible[key, model] = {
                oid: item for oid, item in targets.items() if key != item.author[0]
                and (not cross or model == OPPOSITE[item.author[1]])
            }
    # Full cross may have two providers for A or B. Pick one per reviewer
    # to cover as many distinct targets as possible. Ties favor primaries.
    combinations = product(*([(key, model) for model in models]
                             for key, models in reviewers.items()))
    selected = max(combinations, key=lambda pairs: len(
        {oid for pair in pairs for oid in eligible[pair]}))
    return {pair: eligible[pair] for pair in selected if eligible[pair]}


def run_graph(reviews, paper, pre, reviewers, llm, followup_review,
              call_count, remaining, stage_models, *, cross=False, rounds=2, max_loops=1,
              arbiter=True):
    end, start, graph_type = load_runtime()
    initial_calls = call_count()

    def note_skip(state, stage, error):
        model_failure = isinstance(error, ModelCallFailed)
        state["skipped"].append(skipped_stage(
            stage, "모델 호출 실패" if model_failure else "호출 상한 도달",
            reason="cli_error" if model_failure else "call_limit"))
        state["done"] = True

    def call(stage, model, system, prompt, max_tokens):
        if cross:
            stage_models[stage] = model
        with llm.stage(stage):
            return llm.chat(system, prompt, max_tokens=max_tokens, json_mode=True)

    def cross_exam(state):
        data = state["dialogue"]
        targets = {}
        for review in state["reviews"]:
            for obs in review.observations:
                if (state["loop"] == 0 or obs.observation_id in state["new_ids"]):
                    oid = "O%d" % (len(data["final"]) + len(targets) + 1)
                    targets[oid] = dialogue.make_target(review, obs, paper.page_texts)
        challenges, responses, revisions = [], [], {}
        challengeable = {oid: item for oid, item in targets.items() if item.excerpts}
        groups = _challengers(challengeable, reviewers, cross)
        eligible = {oid for selected in groups.values() for oid in selected}
        try:
            state["round"] = 1
            for (key, model), selected in groups.items():
                stage = "graph_challenge_" + key
                raw = call(stage, model, dialogue.SYSTEM,
                           dialogue.challenge_prompt(selected, key, cross), 2500)
                checked = dialogue.check_challenges(raw, selected)
                challenges.extend(checked)
                data["challenges"].extend({**row, "reviewer": key, "model": model,
                                            "loop": state["loop"]} for row in dialogue.record(checked))
            if rounds == 2:
                by_author = defaultdict(dict)
                for row in challenges:
                    if row["stance"] == "dispute":
                        oid = row["target"]
                        by_author[targets[oid].author][oid] = targets[oid]
                if by_author:
                    state["round"] = 2
                for (key, model), selected in by_author.items():
                    suffix = "-" + model if cross and model != reviewers[key][0] else ""
                    stage = "graph_response_" + key + suffix
                    disputes = [row for row in challenges if row["stance"] == "dispute"
                                and row["target"] in selected]
                    raw = call(stage, model, dialogue.SYSTEM,
                               dialogue.response_prompt(selected, disputes), 2600)
                    checked, revised = dialogue.check_responses(raw, selected, paper.page_texts, pre)
                    responses.extend(checked)
                    revisions.update(revised)
                    data["responses"].extend({**row, "reviewer": key, "model": model,
                                               "loop": state["loop"]} for row in dialogue.record(checked))
        except CallBudgetExceeded as exc:
            note_skip(state, stage, exc)
        updated, statuses = dialogue.final_state(targets, challenges, responses, revisions)
        for oid, status in statuses.items():
            if oid not in challengeable:
                status["unexamined_reason"] = "no_cited_page"
            elif oid not in eligible:
                status["unexamined_reason"] = "no_eligible_challenger"
        replacements = {id(targets[oid].observation): value for oid, value in updated.items()}
        for review in state["reviews"]:
            rows = [replacements.get(id(obs), obs) for obs in review.observations]
            review.observations = [obs for obs in rows if obs is not None]
        data["final"].update(statuses)

    def gate(state):
        stage = "graph_chief_gate"
        disputed = [{"target": oid, "observation_id": row["observation_id"],
                     "reasons": [event["reason"] for event in state["dialogue"]["challenges"]
                                 if event["target"] == oid and event["stance"] == "dispute"]}
                    for oid, row in state["dialogue"]["final"].items() if row["status"] == "disputed"]
        summary = chief_gate.coverage(state["reviews"], pre, paper.page_texts, disputed)
        try:
            raw = call(stage, CHIEF_PLAN_MODEL, chief_gate.SYSTEM, chief_gate.prompt(
                summary, reviewers, paper.page_texts, state["previous"]), 1500)
        except CallBudgetExceeded as exc:
            note_skip(state, stage, exc)
            return
        plans, rejected = chief_gate.check_plan(raw, reviewers, paper.page_texts, state["previous"])
        state["dialogue"]["plans"].append({
            "loop": state["loop"],
            "accepted": [{"reviewer": row["reviewer"], "pages": row["pages"]} for row in plans],
            "rejected": rejected,
        })
        state["followups"] = plans
        if plans and state["loop"] < max_loops and not remaining():
            note_skip(state, "graph_followup_" + plans[0]["reviewer"], CallBudgetExceeded())

    def arbitrate(state):
        """The chief consolidates repeated findings and rules on disputes (one call, code-checked)."""
        stage = "graph_chief_arbiter"
        items = chief_arbiter.make_items(state["reviews"], state["dialogue"], paper.page_texts)
        if not arbiter or len(items) < 2:
            state["dialogue"]["arbiter"] = chief_arbiter.record([], [], [], items)
            return
        try:
            raw = call(stage, CHIEF_PLAN_MODEL, chief_arbiter.SYSTEM, chief_arbiter.prompt(items), 2200)
        except CallBudgetExceeded as exc:
            note_skip(state, stage, exc)
            return
        merges, rulings, rejected = chief_arbiter.check_decisions(raw, items, paper.page_texts)
        chief_arbiter.apply(merges, rulings, items)
        state["dialogue"]["arbiter"] = chief_arbiter.record(merges, rulings, rejected, items)

    def followup(state):
        known = {obs.observation_id for review in state["reviews"] for obs in review.observations}
        known.update(row["original_id"] for row in state["dialogue"]["final"].values())
        new_ids = []
        for plan in state["followups"]:
            key = plan["reviewer"]
            stage = "graph_followup_" + key
            model = reviewers[key][0]
            if cross:
                stage_models[stage] = model
            state["previous"].append(plan)
            try:
                with llm.stage(stage):
                    artifacts = followup_review(key, plan["pages"], plan["question"])
            except CallBudgetExceeded as exc:
                note_skip(state, stage, exc)
                break
            for artifact in artifacts:
                review = next(item for item in state["reviews"]
                              if item.agent_id == artifact.agent_id
                              and item.metadata["reviewer"].split("-")[0] == key
                              and item.metadata.get("model", "") == model)
                for field in ("refs", "comparison_evidence"):
                    review.metadata.setdefault(field, {}).update(artifact.metadata.get(field, {}))
                review.metadata.setdefault("validation_failures", []).extend(
                    artifact.metadata.get("validation_failures", []))
                for obs in merge_observations(artifact.observations):
                    if obs.observation_id not in known:
                        review.observations.append(obs)
                        known.add(obs.observation_id)
                        new_ids.append(obs.observation_id)
        state["new_ids"] = new_ids
        state["loop"] += 1

    def finish(state):
        state["done"] = True
        data = state["dialogue"]
        pending = set(state["new_ids"]) - {row["original_id"] for row in data["final"].values()}
        disputed = defaultdict(list)
        for oid, row in data["final"].items():
            if row["status"] == "disputed":
                disputed[row["observation_id"]].extend(
                    event["reason"] for event in data["challenges"]
                    if event["target"] == oid and event["stance"] == "dispute")
        for review in state["reviews"]:
            for obs in review.observations:
                if obs.observation_id in pending:
                    oid = "O%d" % (len(data["final"]) + 1)
                    item = dialogue.make_target(review, obs, {})
                    _, statuses = dialogue.final_state({oid: item}, (), (), {})
                    data["final"].update(statuses)
                if obs.observation_id in disputed and obs.confidence == "low":
                    review.metadata.setdefault("graph_disputed", {})[obs.observation_id] = (
                        disputed[obs.observation_id])
            review.content = render_observations(review.observations)

    def node(name, function):
        def run(state):
            started, count = monotonic(), call_count()
            function(state)
            state["calls_used"] = call_count() - initial_calls
            state["trace"].append({"node": name, "loop": state["loop"], "round": state["round"],
                                   "calls": call_count() - count,
                                   "seconds": round(monotonic() - started, 3)})
            return state
        return run

    graph = graph_type(State)
    graph.add_node("cross_exam", node("cross_exam", cross_exam))
    graph.add_node("chief_gate", node("chief_gate", gate))
    graph.add_node("arbiter", node("arbiter", arbitrate))
    graph.add_node("followup", node("followup", followup))
    graph.add_node("finish", node("finish", finish))
    graph.add_edge(start, "cross_exam")
    # cross_exam -> [chief_gate -> followup -> cross_exam ...] -> arbiter -> finish
    graph.add_conditional_edges("cross_exam", lambda s: (
        "finish" if s["done"] else ("chief_gate" if max_loops > 0 else "arbiter")),
        ["finish", "chief_gate", "arbiter"])
    graph.add_conditional_edges("chief_gate", lambda s: (
        "followup" if not s["done"] and s["followups"] and s["loop"] < max_loops and remaining()
        else "arbiter"), ["followup", "arbiter"])
    graph.add_conditional_edges("followup", lambda s: (
        "cross_exam" if not s["done"] and s["new_ids"] else "arbiter"), ["cross_exam", "arbiter"])
    graph.add_edge("arbiter", "finish")
    graph.add_edge("finish", end)
    state = State(reviews=reviews, dialogue={"challenges": [], "responses": [], "plans": [], "final": {}},
                  trace=[], round=0, loop=0, calls_used=0, skipped=[], done=False,
                  followups=[], previous=[], new_ids=[])
    # Longest path: cross_exam, (gate, followup, cross_exam) x loops, gate, arbiter, finish.
    return graph.compile().invoke(state, {"recursion_limit": 8 + 3 * max_loops})
