from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Tuple


@dataclass
class ReviewConfig:
    target_journal: Optional[str] = None
    # Extra knowledge DBs in the reviewer/editor prompts (+0 LLM calls); off for A/B.
    knowledge_v2: bool = True
    # Opt-in reader-to-reviewer-A purpose/measurement/conclusion alignment check.
    align_check: bool = False
    # Opt-in deterministic suppression of overbroad scope/generalisation findings.
    scope_guard: bool = False
    # Requested reviewer output-token cap; CLI backends receive their supported cap setting.
    reviewer_max_tokens: int = 2000
    # Split reviewer A into one call per configured lens.
    split_a: bool = False
    # Opt-in rewritten reviewer/editorial prompts (recall-oriented, evidence-gated).
    prompt_v3: bool = False
    # Opt-in: drop repeated evidence quotes (same quote and pages) from the editorial input.
    editorial_dedup: bool = False
    # Opt-in: add the reviewer-concern check questions (knowledge/concern_checklist.json) to reviewers A and B.
    concern_checklist: bool = False
    concern_checklist_max: int = 12
    # Default on (--no-full-input disables; suffix -full-v1): every non-reference
    # page reaches a reviewer (B split over several calls) and the editor sees source pages.
    full_input: bool = True
    full_input_b_max_chunks: int = 4
    full_input_editorial_chars: int = 20000
    # Sub-option: split reviewer A's lenses by input sections (needs split_a).
    full_input_lens_split: bool = False
    # Default referee prompt variant (-ref-v1); --no-referee-mode restores the compact legacy behavior.
    referee_mode: bool = True
    # Opt-in deterministic checks for common reporting elements (+0 model calls).
    element_checks: bool = False
    # Prompt-size controls; compact prompts preserve source evidence and the
    # reviewer B cap never changes the number of planned review stages.
    reviewer_b_max_chars: int = 16000
    compact_editorial_prompt: bool = True
    editorial_reasoning_effort: Optional[str] = None
    # Deterministic high-precision minor checks are on by default; the optional
    # low-tier model call is separately opt-in.
    minor_pass: bool = True
    minor_pass_llm: bool = False
    media_fields: Tuple[str, ...] = ()
    pdf_parser: str = "pypdf"
    backend: str = "ollama"
    allow_external: bool = False
    # backend "cross" only, precise mode only: reviewers A and B run on both
    # models (+2 calls).
    cross_full: bool = False
    # One additional LOW-tier B review; default call count is unchanged.
    stability_pass: bool = False
    # '총괄 편집장' (agents/chief_agent.py): review plan, targeted re-review
    # and chief letter (+1~3 calls). Off by default (tier_ab: +70~130 s, no
    # recall gain); --chief turns it on.
    chief: bool = False
    # Model per stage for the Claude/Codex CLIs (model_tiers.py): 'tiered'
    # passes an explicit model by stage importance; 'uniform' passes none
    # (CLI default, the pre-tier behaviour).
    model_tier: str = "tiered"
    # One rebuttal round after the editor (see rebuttal.py). True/False
    # decide; None leaves it to the chief's plan (off without the chief).
    rebuttal: Optional[bool] = None
    orchestrator: str = "pipeline"
    graph_rounds: int = 2
    graph_max_loops: int = 1
    model: str = "qwen2.5:7b"
    ollama_host: str = "http://127.0.0.1:11434"
    embedding_model: str = "bge-m3"
    review_mode: str = "balanced"
    chunk_chars: int = 6000
    overlap_chars: int = 500
    max_output_tokens: int = 900
    context_tokens: int = 8192
    temperature: float = 0.1
    request_timeout: int = 420  # Opus stages on a real-length manuscript exceeded 120 s
    request_retries: int = 1
    run_timeout_seconds: int = 1800
    keep_alive: str = "30m"
    # 0 = auto (pipeline._reviewer_worker_count): 2 on local Ollama (CPU bound),
    # one per reviewer (max 4) on the Claude/Codex/cross CLI backends.
    specialist_workers: int = 0
    # LLM call cap per run (0 = budget.CALL_LIMITS by mode and profile).
    # Past it a stage is recorded as '미수행' and the report is partial.
    max_llm_calls: int = 0
    # Fact cards are independent per chunk and safe to parallelize by default
    # (ThreadPoolExecutor.map preserves input order, so dossier output is
    # unaffected). Chunk-level concurrency inside one specialist and chunk
    # batching default to the old fully-sequential, one-chunk-per-call
    # behavior; raise them only once the local Ollama server is confirmed to
    # handle concurrent requests (see OLLAMA_NUM_PARALLEL).
    fact_card_workers: int = 4
    chunk_workers: int = 1
    chunk_batch_size: int = 1
    # Overrides for evaluation.DEFAULT_QUALITY_THRESHOLDS; only the keys
    # given here are replaced. Leave empty to use the defaults.
    quality_thresholds: Dict[str, float] = field(default_factory=dict)
    output_root: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[1] / "runs"
    )
    library_root: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[1] / "literature_library"
    )
    journal_catalog: Path = field(
        default_factory=lambda: Path(__file__).resolve().parents[1] / "journal_catalog.json"
    )
    arbiter: bool = True
