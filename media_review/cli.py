import argparse
import sys
from pathlib import Path

from .cli_status import backend_status, cross_unavailable_reason
from .config import ReviewConfig
from .user_messages import GRAPH_UNAVAILABLE
from .fields import FIELDS, normalize_fields
from .pipeline import ReviewInProgressError, ReviewPipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local-only media paper multi-agent review")
    parser.add_argument(
        "pdf", nargs="?", default=None,
        help="Local PDF path (URLs are rejected). Omit when using --batch-dir.",
    )
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--pdf-parser", choices=("pypdf", "odl"), default="pypdf",
                        help="PDF text extraction: pypdf (default) or local OpenDataLoader (Java required).")
    parser.add_argument("--field", action="append", choices=tuple(FIELDS), default=[],
                        help="Override detected media field; repeat up to twice.")
    parser.add_argument("--backend", choices=("ollama", "codex", "claude", "cross"), default="ollama",
                        help="cross = Claude Code CLI + Codex CLI split by stage (needs both logins).")
    parser.add_argument("--cross-full", action="store_true",
                        help="With --backend cross --mode precise: reviewers A and B run on both models (+2 calls).")
    parser.add_argument("--stability-pass", action="store_true",
                        help="Repeat reviewer B once at LOW tier; keep agreement and high-confidence singles (+1 call per B).")
    parser.add_argument("--model-tier", choices=("tiered", "uniform"), default="tiered",
                        help="Claude/Codex CLIs: tiered = a model per stage importance "
                             "(media_review/model_tiers.py); uniform = the CLI default model.")
    parser.add_argument("--chief", action=argparse.BooleanOptionalAction, default=False,
                        help="Run with the '총괄 편집장' (review plan, targeted re-review, chief letter; "
                             "+1~3 calls, +1~2 min). Default: off; --no-chief kept for compatibility.")
    parser.add_argument("--orchestrator", choices=("pipeline", "graph"), default="pipeline",
                        help="검토 방식. graph는 선택 기능이며 LangGraph가 필요합니다.")
    parser.add_argument("--no-arbiter", dest="arbiter", action="store_false",
                        help="그래프의 총괄 중재를 끕니다.")
    parser.add_argument("--max-llm-calls", type=int, default=0,
                        help="검토당 모델 호출 상한. 0은 검토 방식별 기본 상한을 사용합니다.")
    parser.add_argument("--output-root", type=Path, default=ReviewConfig().output_root,
                        help="검토 결과와 캐시를 저장할 폴더.")
    parser.add_argument("--rebuttal", action=argparse.BooleanOptionalAction, default=None,
                        help="Let reviewers contest editorial drops/downgrades once "
                             "(+2 calls). Default: the chief's review plan decides; "
                             "off unless --chief.")
    parser.add_argument("--knowledge-v2", action=argparse.BooleanOptionalAction, default=True,
                        help="Add retrieved review exemplars, method pitfalls, scales and criteria to prompts.")
    parser.add_argument("--align-check", action="store_true", default=False,
                        help="Ask reviewer A to check purpose, measurement, and conclusion alignment.")
    parser.add_argument("--scope-guard", action="store_true", default=False,
                        help="Enable deterministic safeguards for scope/generalisation findings.")
    parser.add_argument("--reviewer-max-tokens", type=int, default=2000,
                        help="Maximum output tokens per reviewer call (default: 2000).")
    parser.add_argument("--split-a", action="store_true", default=False,
                        help="Run reviewer A's argument, theory and included industry lenses separately.")
    parser.add_argument("--editorial-dedup", action="store_true", default=False,
                        help="Drop repeated identical evidence quotes from the editorial input; claims and [p.N] stay.")
    parser.add_argument("--concern-checklist", action="store_true", default=False,
                        help="Add the reviewer-concern check questions to reviewers A and B prompts.")
    parser.add_argument("--concern-checklist-max", type=int, default=12,
                        help="Maximum checklist items per prompt (default: 12).")
    parser.add_argument("--full-input", action=argparse.BooleanOptionalAction, default=True,
                        help="Let every non-reference page reach a reviewer (B split over several calls) "
                             "and show the editor the quoted source pages (default: on; use --no-full-input to disable).")
    parser.add_argument("--full-input-b-max-chunks", type=int, default=4,
                        help="Maximum reviewer B calls under --full-input (default: 4).")
    parser.add_argument("--full-input-editorial-chars", type=int, default=20000,
                        help="Maximum quoted source chars shown to the editor under --full-input (default: 20000).")
    parser.add_argument("--full-input-lens-split", action="store_true", default=False,
                        help="With --full-input and --split-a: give each reviewer A lens different sections.")
    parser.add_argument("--referee-mode", action=argparse.BooleanOptionalAction, default=True,
                        help="Referee-style prompts: allow checked omission findings, prioritise sample/purpose/method justification, verify only for outside information (default: on; use --no-referee-mode to disable).")
    parser.add_argument("--element-checks", action="store_true", default=False,
                        help="Add deterministic reporting-element checks to the result (no model calls).")
    parser.add_argument("--prompt-v3", action="store_true", default=False,
                        help="Use the rewritten recall-oriented reviewer and evidence-verifier editorial prompts.")
    parser.add_argument("--reviewer-b-max-chars", type=int, default=16000,
                        help="Maximum source text chars for reviewer B (default: 16000).")
    parser.add_argument("--editorial-full-context", action="store_true",
                        help="Keep source page text in the editorial prompt (default: compact).")
    parser.add_argument("--editorial-reasoning-effort", choices=("low", "medium", "high"), default=None,
                        help="Override Codex reasoning effort for editorial only; default keeps current tier.")
    parser.add_argument("--minor-pass-llm", action="store_true", default=False,
                        help="Opt in to one additional LOW-tier minor-point model call; deterministic checks run by default.")
    parser.add_argument("--allow-external", action="store_true", help="Confirm manuscript text may be sent to an external model service.")
    parser.add_argument("--ollama-host", default="http://127.0.0.1:11434")
    parser.add_argument(
        "--mode", choices=("fast", "balanced", "precise"), default="balanced"
    )
    parser.add_argument("--extract-only", action="store_true")
    parser.add_argument("--target-journal", default=None, help="Selected journal catalog ID or name; adds its sourced editorial requirements.")
    parser.add_argument(
        "--original-run", default=None,
        help=(
            "Path to a prior run directory (runs/<document_id>) for a "
            "resubmitted PDF. If set, also writes revision_trace.md tracking "
            "whether that run's major/minor issues were addressed."
        ),
    )
    parser.add_argument(
        "--batch-dir", default=None,
        help=(
            "Directory of PDFs to review one at a time instead of a single "
            "file. Runs sequentially against the local Ollama server; a "
            "failure on one PDF is reported and does not stop the rest. "
            "Not combinable with --extract-only or --original-run."
        ),
    )
    parser.add_argument(
        "--specialist-workers", type=int, default=0,
        help="Concurrent reviewers A/B/C. 0 = auto: 2 for local Ollama, "
             "one per reviewer (max 4) for Claude/Codex/cross.",
    )
    parser.add_argument(
        "--fact-card-workers", type=int, default=4,
        help="Concurrent per-chunk fact-card calls while building the dossier.",
    )
    parser.add_argument(
        "--chunk-workers", type=int, default=1,
        help=(
            "Concurrent per-chunk/batch calls inside one specialist "
            "(balanced/precise modes). Only helps if the local Ollama "
            "server accepts parallel requests (OLLAMA_NUM_PARALLEL>1)."
        ),
    )
    parser.add_argument(
        "--chunk-batch-size", type=int, default=1,
        help=(
            "Chunks combined into a single specialist LLM call in "
            "balanced/precise modes. Raising this cuts total call count "
            "and repeated dossier/system-prompt overhead."
        ),
    )
    parser.add_argument(
        "--request-timeout", type=int, default=ReviewConfig.request_timeout,
        help="Seconds to wait for a single local Ollama call before it counts as failed.",
    )
    parser.add_argument(
        "--request-retries", type=int, default=ReviewConfig.request_retries,
        help="Retries for a failed local Ollama call, with exponential backoff between attempts.",
    )
    parser.add_argument(
        "--context-tokens", type=int, default=ReviewConfig.context_tokens,
        help="num_ctx passed to Ollama; must fit the model's supported context window.",
    )
    parser.add_argument(
        "--max-output-tokens", type=int, default=ReviewConfig.max_output_tokens,
        help="Default num_predict cap for agent calls that don't set their own.",
    )
    parser.add_argument(
        "--temperature", type=float, default=ReviewConfig.temperature,
        help="Sampling temperature passed to Ollama.",
    )
    return parser


def _config_from_args(args) -> ReviewConfig:
    return ReviewConfig(
        target_journal=args.target_journal,
        knowledge_v2=args.knowledge_v2,
        align_check=args.align_check,
        scope_guard=args.scope_guard,
        reviewer_max_tokens=max(1, args.reviewer_max_tokens),
        split_a=args.split_a,
        prompt_v3=args.prompt_v3,
        concern_checklist=args.concern_checklist,
        concern_checklist_max=max(1, args.concern_checklist_max),
        referee_mode=args.referee_mode,
        element_checks=args.element_checks,
        full_input=args.full_input,
        full_input_b_max_chunks=max(1, args.full_input_b_max_chunks),
        full_input_editorial_chars=max(1000, args.full_input_editorial_chars),
        full_input_lens_split=args.full_input_lens_split,
        editorial_dedup=args.editorial_dedup,
        reviewer_b_max_chars=args.reviewer_b_max_chars,
        compact_editorial_prompt=not args.editorial_full_context,
        editorial_reasoning_effort=args.editorial_reasoning_effort,
        minor_pass=True,
        minor_pass_llm=args.minor_pass_llm,
        media_fields=normalize_fields(args.field),
        pdf_parser=args.pdf_parser,
        backend=args.backend,
        cross_full=args.cross_full,
        stability_pass=args.stability_pass,
        chief=args.chief,
        orchestrator=args.orchestrator,
        arbiter=args.arbiter,
        max_llm_calls=args.max_llm_calls,
        output_root=args.output_root,
        model_tier=args.model_tier,
        rebuttal=args.rebuttal,
        allow_external=args.allow_external,
        model=args.model,
        ollama_host=args.ollama_host,
        review_mode=args.mode,
        specialist_workers=args.specialist_workers,
        fact_card_workers=args.fact_card_workers,
        chunk_workers=args.chunk_workers,
        chunk_batch_size=args.chunk_batch_size,
        request_timeout=args.request_timeout,
        request_retries=args.request_retries,
        context_tokens=args.context_tokens,
        max_output_tokens=args.max_output_tokens,
        temperature=args.temperature,
    )


def _run_batch(pipeline: ReviewPipeline, batch_dir: str) -> int:
    directory = Path(batch_dir)
    if not directory.is_dir():
        raise SystemExit("Batch directory not found: %s" % directory)
    pdfs = sorted(directory.glob("*.pdf"))
    if not pdfs:
        raise SystemExit("No PDF files found in %s" % directory)
    failures = 0
    for pdf in pdfs:
        try:
            final_path = pipeline.run(str(pdf))
        except ReviewInProgressError:
            print("이미 검토 중인 원고입니다.", file=sys.stderr)
            return 2
        except Exception as exc:  # noqa: BLE001 - one bad PDF must not stop the batch
            failures += 1
            print("FAILED: %s (%s: %s)" % (pdf.name, type(exc).__name__, exc))
        else:
            print("Final review: %s -> %s" % (pdf.name, final_path))
    print("Batch complete: %d/%d succeeded" % (len(pdfs) - failures, len(pdfs)))
    return 1 if failures else 0


def main() -> int:
    args = build_parser().parse_args()
    if args.batch_dir and (args.pdf or args.extract_only or args.original_run):
        raise SystemExit(
            "--batch-dir cannot be combined with a pdf path, --extract-only or --original-run."
        )
    if not args.batch_dir and not args.pdf:
        raise SystemExit("Provide a PDF path or --batch-dir.")
    if args.cross_full and (args.backend != "cross" or args.mode != "precise"):
        raise SystemExit("--cross-full requires --backend cross --mode precise.")
    if args.max_llm_calls < 0:
        raise SystemExit("--max-llm-calls는 0 이상의 정수여야 합니다.")
    if args.orchestrator == "graph":
        from .graph.runtime import available
        if not available():
            raise SystemExit(GRAPH_UNAVAILABLE)
    if args.backend in {"codex", "claude", "cross"}:
        provider = {"claude": "Anthropic via Claude Code CLI", "codex": "OpenAI via Codex CLI",
                    "cross": "Anthropic and OpenAI, both servers, via Claude Code CLI and Codex CLI"
                    }[args.backend]
        print("WARNING: Manuscript text will be sent externally (%s)." % provider, file=sys.stderr)
        if not args.allow_external:
            raise SystemExit("External backends require --allow-external.")
    if args.backend == "cross":
        reason = cross_unavailable_reason(backend_status())
        if reason:
            raise SystemExit(reason)
    config = _config_from_args(args)
    pipeline = ReviewPipeline(config)
    if args.batch_dir:
        return _run_batch(pipeline, args.batch_dir)
    try:
        if args.extract_only:
            paper, run_dir = pipeline.extract(args.pdf)
            print("Extracted %d pages into %d chunks: %s" % (
                paper.page_count, len(paper.chunks), run_dir
            ))
        elif args.original_run:
            final_path = pipeline.review_revision(args.pdf, Path(args.original_run))
            print("Final review: %s (revision trace: %s)" % (
                final_path, final_path.parent / "revision_trace.md"
            ))
        else:
            print("Final review: %s" % pipeline.run(args.pdf))
    except ReviewInProgressError:
        print("이미 검토 중인 원고입니다.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
