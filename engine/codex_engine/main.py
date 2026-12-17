import json
import os
import re
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Optional
import typer
from rich.console import Console

from .extractor import stream_text_with_metadata
from .heuristics import calculate_base_size, cluster_spans_by_y, classify_block
from .models import CodexManifest, CodexMeta, CodexSEO, CodexChapter, CodexBlockType

if TYPE_CHECKING:
    from .pipeline.enhance import Enhancer

app = typer.Typer(help="Project Codex: PDF to JSON Semantic Parser")
console = Console()


PIPELINES = ("v1", "v2")


def default_pipeline() -> str:
    """Pipeline used when none is requested: $CODEX_PIPELINE, else "v2".

    v2 is the staged pipeline in codex_engine/pipeline/ (see pipeline/ir.py) and
    the default since the end of Phase 1. v1 is the legacy line-per-block parser,
    still selectable with ``--pipeline v1`` or CODEX_PIPELINE=v1.
    """
    value = os.environ.get("CODEX_PIPELINE", "v2")
    if value not in PIPELINES:
        raise ValueError(f"CODEX_PIPELINE must be one of {PIPELINES}, got {value!r}")
    return value


def convert(pdf_path: Path, console: Optional[Console] = None, pipeline: Optional[str] = None) -> CodexManifest:
    """
    Runs the full PDF -> CodexManifest pipeline and returns the manifest.

    ``pipeline`` selects "v2" (staged) or "v1" (legacy); default: default_pipeline(),
    which is v2 unless $CODEX_PIPELINE says otherwise.
    v2 may also produce asset files (images); use convert_with_assets() to get them.

    Pure with respect to the filesystem (reads ``pdf_path`` only, writes nothing).
    When ``console`` is given, progress messages are printed exactly as the
    ``parse`` CLI command always has; when omitted, the conversion is silent.
    """
    pdf_path = Path(pdf_path)
    pipeline = pipeline or default_pipeline()
    if pipeline == "v2":
        from .pipeline import run as run_v2
        return run_v2(pdf_path).manifest
    if pipeline != "v1":
        raise ValueError(f"unknown pipeline {pipeline!r}; expected one of {PIPELINES}")

    def _print(*args, **kwargs):
        if console is not None:
            console.print(*args, **kwargs)

    def _status(message: str):
        return console.status(message) if console is not None else nullcontext()

    # 1. First pass: Calculate Base Size for the document
    all_spans = []
    metadata = {"title": "", "author": ""}

    with _status("[bold green]Extracting text and calculating base font size..."):
        for chunk in stream_text_with_metadata(str(pdf_path)):
            if chunk["type"] == "metadata":
                metadata = chunk["data"]
            elif chunk["type"] == "span":
                all_spans.append(chunk["data"])

    if not all_spans:
        _print("[yellow]Warning:[/yellow] No text content found in PDF.")
        base_size = 12.0
        global_max_size = 12.0
    else:
        base_size = calculate_base_size(all_spans)
        global_max_size = max((float(span.get("size", 0)) for span in all_spans), default=base_size)

    _print(f"[green]Base font size detected:[/green] {base_size}pt")

    # 2. Second pass: Cluster spans and classify blocks
    blocks = []
    chapters = []
    with _status("[bold green]Classifying semantic blocks..."):
        lines = cluster_spans_by_y(all_spans)
        for line in lines:
            try:
                # Every span in the line should have the same page number
                # thanks to our update to cluster_spans_by_y
                page_number = line[0].get("page", 1) + 1 # fitz uses 0-based indexing

                block = classify_block(line, base_size, page_number=page_number, global_max_size=global_max_size)
                blocks.append(block)

                # Automatic TOC detection: Detect chapters from H1, H2, and H3 blocks
                if block.type in [CodexBlockType.H1, CodexBlockType.H2, CodexBlockType.H3]:
                    clean_title = re.sub(r'\*+', '', block.content).strip()
                    chapters.append(CodexChapter(title=clean_title, page=block.page))
            except ValueError:
                continue

    # 3. Assemble the Manifest
    return CodexManifest(
        meta=CodexMeta(
            title=metadata.get("title") or pdf_path.stem.replace("_", " ").title(),
            author=metadata.get("author") or "Unknown Author",
            base_size=base_size,
            chapters=chapters,
            seo=CodexSEO(
                title=metadata.get("title"),
                description=f"Digitized version of {pdf_path.name}"
            )
        ),
        blocks=blocks,
        assets={}
    )


def convert_with_assets(
    pdf_path: Path, console: Optional[Console] = None, pipeline: Optional[str] = None,
    enhancer: Optional["Enhancer"] = None,
) -> tuple[CodexManifest, dict[str, bytes]]:
    """
    Like convert(), but also returns the asset files referenced by the manifest
    as ``{manifest-relative path: bytes}`` (e.g. ``{"assets/p1-img1.webp": b"..."}``).

    Only the v2 pipeline produces assets; for v1 the dict is always empty and the
    manifest is exactly what convert() returns.

    ``enhancer`` (v2 only, default None = off) enables the optional AI enhancer stage;
    see codex_engine/pipeline/enhance.py and docs/ai_enhancer.md.
    """
    pipeline = pipeline or default_pipeline()
    if pipeline == "v2":
        from .pipeline import run as run_v2
        result = run_v2(Path(pdf_path)) if enhancer is None else run_v2(Path(pdf_path), enhancer=enhancer)
        return result.manifest, dict(result.assets)
    if enhancer is not None:
        raise ValueError("the AI enhancer needs the v2 pipeline")
    return convert(pdf_path, console=console, pipeline=pipeline), {}


def write_assets(output: Path, assets: dict[str, bytes]) -> int:
    """
    Write asset files next to the manifest at ``output`` (``<output dir>/assets/<file>``).

    Every path is re-validated against the strict asset pattern and must resolve
    inside ``<output dir>/assets``; anything else raises ValueError before writing.
    """
    from .pipeline.assemble import ASSET_DIR, ASSET_EXT, IMAGE_ID_RE

    asset_dir = (Path(output).resolve().parent / ASSET_DIR)
    targets = []
    for rel, data in assets.items():
        prefix = f"{ASSET_DIR}/"
        name = rel[len(prefix):] if rel.startswith(prefix) else ""
        stem = name[: -len(ASSET_EXT)] if name.endswith(ASSET_EXT) else ""
        if not IMAGE_ID_RE.match(stem):
            raise ValueError("unsafe asset path")
        target = (asset_dir / name).resolve()
        if target.parent != asset_dir.resolve():
            raise ValueError("unsafe asset path")
        targets.append((target, data))
    if targets:
        asset_dir.mkdir(parents=True, exist_ok=True)
    for target, data in targets:
        target.write_bytes(data)
    return len(targets)


def write_cover_files(pdf_path: Path, output: Path) -> bool:
    """Render the parsed cover (PDF page 1) next to the manifest at ``output``.

    Never fails the conversion: a cover that cannot be rendered or written only
    prints a warning, and the book is stored without a cover.
    """
    from .cover import render_cover, write_cover

    files = render_cover(pdf_path)
    if files is not None:
        try:
            write_cover(Path(output).resolve().parent, files)
        except OSError as exc:
            console.print(f"[yellow]Warning:[/yellow] cover not written ({type(exc).__name__}).")
            return False
        console.print("[green]Wrote the cover[/green] (cover.webp, cover-192.png, cover-512.png)")
        return True
    console.print("[yellow]Warning:[/yellow] cover not rendered; the book is stored without one.")
    return False


def _build_cli_enhancer(mode: str, model: Optional[str], pipeline: Optional[str]) -> Optional["Enhancer"]:
    """Resolve the ``--enhance`` options of ``parse`` into an Enhancer, or None (off).

    Usage errors (unknown mode, ``--enhance`` with v1, ``--enhance-model`` without
    ``--enhance``) raise typer.BadParameter. A missing API key or SDK only warns: the
    book is then converted without the enhancer.
    """
    from .pipeline.enhance import ENHANCE_MODES, EnhancerUnavailable, build_enhancer

    if mode not in ENHANCE_MODES:
        raise typer.BadParameter(f"must be one of {', '.join(ENHANCE_MODES)}", param_hint="--enhance")
    if mode == "none":
        if model:
            raise typer.BadParameter("needs --enhance simulated, anthropic or gemini", param_hint="--enhance-model")
        return None
    if (pipeline or default_pipeline()) != "v2":
        raise typer.BadParameter("the AI enhancer needs the v2 pipeline (not --pipeline v1)",
                                 param_hint="--enhance")
    try:
        return build_enhancer(mode, model=model)
    except EnhancerUnavailable as exc:
        console.print(f"[yellow]Warning:[/yellow] AI enhancer unavailable ({exc}); "
                      "converting without it.")
        return None


def _print_enhance_summary(mode: str, enhancer: "Enhancer") -> None:
    """Usage and cost summary after an enhanced conversion (tokens are estimates for 'simulated')."""
    usage = enhancer.total_usage
    res = enhancer.last_result
    cost = "n/a (no price for this model)" if usage.cost_usd is None else f"${usage.cost_usd:.4f}"
    est = " (estimated)" if usage.estimated else ""
    console.print(f"[green]AI enhancer:[/green] {mode} ({enhancer.client.model})")
    if res is not None:
        console.print(f"  chunks {res.chunks_sent}/{res.chunks_total}, ops applied {len(res.applied)}, "
                      f"rejected {len(res.rejected)}, warnings {len(res.warnings)}")
    console.print(f"  requests {usage.requests}, tokens{est}: input {usage.input_tokens}, "
                  f"output {usage.output_tokens}, cache write {usage.cache_creation_input_tokens}, "
                  f"cache read {usage.cache_read_input_tokens}, total {usage.total_tokens}")
    console.print(f"  estimated cost: {cost}")


@app.command()
def parse(
    pdf_path: Path = typer.Argument(..., help="Path to the source PDF file", exists=True, dir_okay=False, readable=True),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Path to save the generated JSON manifest"),
    pretty: bool = typer.Option(False, "--pretty", help="Pretty-print the JSON output"),
    pipeline: Optional[str] = typer.Option(None, "--pipeline", help="Parser pipeline: v2 (staged) or v1 (legacy). Default: $CODEX_PIPELINE or v2."),
    enhance: str = typer.Option(
        "none", "--enhance",
        help="Optional AI enhancer stage (v2 only): none (default), simulated (offline) or "
             "anthropic (sends block text to the Claude API; needs ANTHROPIC_API_KEY). "
             "See docs/ai_enhancer.md."),
    enhance_model: Optional[str] = typer.Option(
        None, "--enhance-model", help="Model for --enhance anthropic (default: the enhancer's DEFAULT_MODEL)."),
    cover: bool = typer.Option(
        True, "--cover/--no-cover",
        help="With --output: also write cover.webp, cover-192.png and cover-512.png (PDF page 1) "
             "next to the manifest. A cover that cannot be rendered only warns."),
):
    """
    Parses a PDF file and generates a semantic Codex JSON manifest.
    """
    if not pdf_path.exists():
        console.print(f"[red]Error:[/red] File {pdf_path} does not exist.")
        raise typer.Exit(code=1)

    enhancer = _build_cli_enhancer(enhance, enhance_model, pipeline)

    console.print(f"[blue]Processing:[/blue] {pdf_path.name}")

    manifest, assets = convert_with_assets(pdf_path, console=console, pipeline=pipeline, enhancer=enhancer)
    if enhancer is not None:
        _print_enhance_summary(enhance, enhancer)

    # 4. Export
    json_data = manifest.model_dump(mode='json')

    if output:
        with open(output, "w", encoding="utf-8") as f:
            json.dump(json_data, f, indent=4 if pretty else None)
        console.print(f"[bold green]Success![/bold green] Manifest saved to {output}")
        if assets:
            count = write_assets(output, assets)
            console.print(f"[green]Wrote {count} asset file(s)[/green] to {Path(output).parent / 'assets'}")
        if cover:
            write_cover_files(pdf_path, output)
    else:
        # Print to stdout
        console.print_json(data=json_data)

if __name__ == "__main__":
    app()
