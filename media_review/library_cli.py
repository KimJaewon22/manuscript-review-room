import argparse
import json
from pathlib import Path

from .embeddings import LocalEmbedder
from .literature import LiteratureStore, diagnose_pdf, inspect_metadata
from .literature.metadata import load_approved_metadata
from .literature.profiles import import_profiles


def _year(value: str) -> int:
    year = int(value)
    if year < 1800 or year > 2200:
        raise argparse.ArgumentTypeError("year must be between 1800 and 2200")
    return year


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage the local literature library")
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add")
    add.add_argument("pdf")
    add.add_argument("--title", default="")
    add.add_argument("--authors", default="")
    add.add_argument("--year", type=_year)
    add.add_argument("--journal", default="")
    add.add_argument("--doi", default="")
    add.add_argument("--keywords", default="")
    add.add_argument("--license-note", default="")
    add.add_argument(
        "--metadata-json",
        help="Human-reviewed JSON created by the inspect command",
    )
    inspect = sub.add_parser("inspect")
    inspect.add_argument("pdf")
    inspect.add_argument("--output", required=True)
    diagnose = sub.add_parser("diagnose")
    diagnose.add_argument("pdf")
    sub.add_parser("list")
    profiles = sub.add_parser("import-profiles", help="PDF 없이 서지와 요약을 가져옵니다.")
    profiles.add_argument("json_file")
    profiles.add_argument("--dry-run", action="store_true")
    search = sub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=8)
    search.add_argument("--hybrid", action="store_true")
    search.add_argument("--year-from", type=_year)
    search.add_argument("--year-to", type=_year)
    search.add_argument("--journal", default="")
    index = sub.add_parser("index")
    index.add_argument("--model", default="bge-m3")
    remove = sub.add_parser("remove")
    remove.add_argument("document_id")
    profile = sub.add_parser("profile")
    profile.add_argument("document_id")
    profile.add_argument("--json", dest="profile_json")
    bulk_inspect = sub.add_parser(
        "bulk-inspect",
        help="Run inspect on every PDF under a folder; writes one candidate "
        "metadata JSON per PDF for human review (nothing is added yet).",
    )
    bulk_inspect.add_argument("folder")
    bulk_inspect.add_argument("--output-dir", required=True)
    bulk_add = sub.add_parser(
        "bulk-add",
        help="Add every metadata JSON in a folder that has approved: true "
        "(as written by bulk-inspect + human review); skips the rest.",
    )
    bulk_add.add_argument("meta_dir")
    bulk_add.add_argument(
        "--index", action="store_true",
        help="Also run embedding indexing once, after all adds finish.",
    )
    bulk_add.add_argument("--model", default="bge-m3")
    return parser


def _bulk_inspect(folder: Path, output_dir: Path) -> list:
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for pdf_path in sorted(folder.rglob("*.pdf")):
        try:
            candidate = inspect_metadata(str(pdf_path))
        except Exception as exc:
            results.append({"pdf": str(pdf_path), "status": "error", "error": str(exc)})
            continue
        # source_pdf isn't part of MetadataCandidate (inspect works on one
        # PDF at a time and normally takes its path as a separate CLI arg);
        # bulk-add needs it to know which file an approved JSON belongs to.
        payload = json.loads(candidate.to_json())
        payload["source_pdf"] = str(pdf_path)
        meta_path = output_dir / (pdf_path.stem + ".json")
        meta_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        results.append({
            "pdf": str(pdf_path), "metadata_json": str(meta_path),
            "needs_ocr": payload["extraction_quality"]["needs_ocr"],
            "status": "inspected",
        })
    return results


def _bulk_add(store: LiteratureStore, meta_dir: Path) -> list:
    results = []
    for meta_path in sorted(meta_dir.glob("*.json")):
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if data.get("approved") is not True:
            results.append({"metadata_json": str(meta_path), "status": "skipped_unapproved"})
            continue
        pdf_value = data.get("source_pdf")
        if not pdf_value:
            results.append({"metadata_json": str(meta_path), "status": "missing_source_pdf"})
            continue
        try:
            document_id = store.add(
                pdf_value,
                str(data.get("title", "")),
                str(data.get("authors", "")),
                data.get("year"),
                str(data.get("journal", "")),
                str(data.get("doi", "")),
                str(data.get("keywords", "")),
                str(data.get("license_note", "")),
                str(data.get("abstract", "")),
            )
            results.append({
                "metadata_json": str(meta_path), "status": "added",
                "document_id": document_id,
            })
        except ValueError as exc:
            results.append({
                "metadata_json": str(meta_path), "status": "error", "error": str(exc),
            })
    return results


def main() -> int:
    args = build_parser().parse_args()
    root = Path(__file__).resolve().parents[1] / "literature_library"
    if args.command == "import-profiles":
        try:
            accepted, rejected = import_profiles(
                root, Path(args.json_file).expanduser(), dry_run=args.dry_run
            )
        except ValueError as exc:
            print(f"가져오기 오류: {exc}")
            return 1
        for number, reason in rejected:
            print(f"{number}행 거부: {reason}")
        print(f"통과 {accepted}건, 거부 {len(rejected)}건")
        return 0
    store = LiteratureStore(root)
    if args.command == "add":
        metadata = load_approved_metadata(args.metadata_json) if args.metadata_json else {}
        document_id = store.add(
            args.pdf,
            str(metadata.get("title", args.title)),
            str(metadata.get("authors", args.authors)),
            metadata.get("year", args.year),
            str(metadata.get("journal", args.journal)),
            str(metadata.get("doi", args.doi)),
            str(metadata.get("keywords", args.keywords)),
            str(metadata.get("license_note", args.license_note)),
            str(metadata.get("abstract", "")),
        )
        print("Added:", document_id)
    elif args.command == "inspect":
        candidate = inspect_metadata(args.pdf)
        output = Path(args.output).expanduser().resolve()
        output.write_text(candidate.to_json(), encoding="utf-8")
        print("Review the metadata, set approved=true, then add with --metadata-json:", output)
    elif args.command == "diagnose":
        print(json.dumps(
            diagnose_pdf(args.pdf).__dict__, ensure_ascii=False, indent=2
        ))
    elif args.command == "list":
        print(json.dumps(store.list_papers(), ensure_ascii=False, indent=2))
    elif args.command == "search":
        if args.hybrid:
            embedder = LocalEmbedder()
            hits = store.hybrid_search(
                args.query, embedder, args.limit,
                args.year_from, args.year_to, args.journal,
            )
        else:
            hits = store.search(args.query, args.limit)
        print("\n\n".join(hit.as_context() for hit in hits) or "No results.")
    elif args.command == "index":
        embedder = LocalEmbedder(model=args.model)
        indexed = store.index_embeddings(embedder)
        print("Indexed %d chunks with %s." % (indexed, args.model))
    elif args.command == "remove":
        print("Removed." if store.remove(args.document_id) else "Not found.")
    elif args.command == "profile":
        if args.profile_json:
            profile_data = json.loads(
                Path(args.profile_json).read_text(encoding="utf-8")
            )
            store.set_profile(args.document_id, profile_data)
            print("Profile updated.")
        print(json.dumps(
            store.get_profile(args.document_id), ensure_ascii=False, indent=2
        ))
    elif args.command == "bulk-inspect":
        results = _bulk_inspect(
            Path(args.folder).expanduser().resolve(),
            Path(args.output_dir).expanduser().resolve(),
        )
        print(json.dumps(results, ensure_ascii=False, indent=2))
    elif args.command == "bulk-add":
        results = _bulk_add(store, Path(args.meta_dir).expanduser().resolve())
        print(json.dumps(results, ensure_ascii=False, indent=2))
        if args.index:
            embedder = LocalEmbedder(model=args.model)
            indexed = store.index_embeddings(embedder)
            print("Indexed %d chunks with %s." % (indexed, args.model))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
