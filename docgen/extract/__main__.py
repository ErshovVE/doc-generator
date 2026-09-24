"""Extract a structural template from a real PDF or image (+ optional screenshots).

    python -m docgen.extract --input contract.pdf --output templates/contract_v1.yaml
    python -m docgen.extract --input scan.pdf --vision-backend dots_ocr --output templates/scan.yaml
    python -m docgen.extract --input scan.jpg --vision-backend llm_vision --output templates/scan.yaml

Note: --vision-backend llm_vision makes real, billed calls to a
vision-capable LLM, via whichever provider LLM_PROVIDER selects (see
docgen/extract/llm_clients.py): "anthropic" (default, reads
ANTHROPIC_API_KEY/ANTHROPIC_BASE_URL), "openai" (any OpenAI-compatible
endpoint, reads OPENAI_API_KEY/OPENAI_BASE_URL) or "g4f" (gpt4free, reads
G4F_MODEL/G4F_PROVIDER). LLM_MODEL overrides the model for any provider.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from .llm_vision_backend import VisionBackendConfigError
from .pipeline import extract_template, write_template

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, required=True, help="source PDF or image (.pdf/.jpg/.jpeg/.png)")
    parser.add_argument("--screenshot", type=Path, action="append", default=[], help="extra page image(s), repeatable")
    parser.add_argument("--vision-backend", choices=["none", "dots_ocr", "paddleocr_vl", "llm_vision"], default="none")
    parser.add_argument("--output", type=Path, required=True, help="template YAML path")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--save-renders", action="store_true", help="keep the per-page PNGs next to --output")
    parser.add_argument(
        "--max-refine-iterations",
        type=int,
        default=1,
        help="LLM self-correction retries for the llm_vision backend (0 disables)",
    )
    parser.add_argument(
        "--refine-log",
        type=Path,
        default=None,
        help="write per-page refine similarity scores/diffs as JSON",
    )
    args = parser.parse_args()

    if not args.input.exists():
        raise SystemExit(f"input file does not exist: {args.input}")

    is_pdf = args.input.suffix.lower() == ".pdf"
    if not is_pdf and args.input.suffix.lower() not in _IMAGE_SUFFIXES:
        raise SystemExit(f"unsupported --input suffix: {args.input.suffix!r} (expected .pdf/.jpg/.jpeg/.png)")

    try:
        doc = extract_template(
            pdf_path=args.input if is_pdf else None,
            screenshots=(args.screenshot if is_pdf else [args.input, *args.screenshot]),
            vision_backend_name=args.vision_backend,
            dpi=args.dpi,
            save_renders=args.save_renders,
            render_dir=args.output.parent / f"{args.output.stem}_renders",
            max_refine_iterations=args.max_refine_iterations,
            refine_log_path=args.refine_log,
        )
    except (NotImplementedError, VisionBackendConfigError) as exc:
        raise SystemExit(str(exc)) from exc

    write_template(doc, args.output)
    print(f"template written to {args.output}")


if __name__ == "__main__":
    main()
