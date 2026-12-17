"""Legacy all-in-one parser entry point (v1 heuristics). Not used by
.github/workflows/parse.yml, which runs download_pdf.py, codex_engine.main and
sync_manifest.py as separate steps.

Storage is delegated to scripts/sync_manifest.py, so this path also creates a
`parse` manifest version through record_parse_version() and writes the same
progress texts (books.status_detail) and failure states.
"""
import json
import os
import sys
import tempfile
import traceback
import requests
import typer
from supabase import create_client, Client

import sync_manifest
from codex_engine.extractor import stream_text_with_metadata
from codex_engine.heuristics import calculate_base_size, cluster_spans_by_y, classify_block
from codex_engine.cover import render_cover, write_cover
from codex_engine.models import CodexManifest, CodexMeta, CodexSEO

app = typer.Typer()

OUTCOME_TEXTS = {
    "completed": "Parsing completed successfully.",
    "rejected_scanned": "Book marked as failed: the PDF has no text layer (scanned).",
    "too_large": "Book marked as failed (too_large): the PDF is too large for one book.",
    "book_deleted": "The book was deleted during the parse; nothing was saved.",
}

def download_pdf(supabase: Client, input_source: str, dest_path: str):
    """
    Downloads a PDF either from Supabase Storage (authenticated) or an external HTTP URL.
    Supports direct storage paths (e.g. 'uid/filename.pdf') or Supabase Storage URLs.
    """
    storage_path = None
    if "raw_pdfs/" in input_source:
        storage_path = input_source.split("raw_pdfs/", 1)[1].split("?")[0]
    elif not input_source.startswith("http://") and not input_source.startswith("https://"):
        storage_path = input_source

    if storage_path:
        typer.echo(f"Downloading from Supabase private storage: raw_pdfs/{storage_path}")
        res = supabase.storage.from_("raw_pdfs").download(storage_path)
        with open(dest_path, "wb") as f:
            f.write(res)
    else:
        typer.echo(f"Downloading from public URL: {input_source}")
        headers = {}
        supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        if supabase_key:
            headers["Authorization"] = f"Bearer {supabase_key}"
            headers["apikey"] = supabase_key
        response = requests.get(input_source, headers=headers, stream=True, timeout=30)
        response.raise_for_status()
        with open(dest_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

@app.command()
def main(
    input_url: str = typer.Argument(..., help="Public URL or Storage Path of the PDF to parse."),
    book_id: str = typer.Argument(..., help="UUID of the book in the database.")
):
    """
    Backend Parser Entry Point.
    Downloads PDF, extracts semantic blocks, and updates Supabase.
    """
    supabase_url = os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
    supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")

    if not supabase_url or not supabase_key:
        typer.echo("Error: NEXT_PUBLIC_SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.", err=True)
        raise typer.Exit(code=1)

    supabase: Client = create_client(supabase_url, supabase_key)

    # 1. Progress text (best effort; the book is already 'processing' via request_parse).
    sync_manifest.report_stage(book_id, "downloading")

    # Use delete=False for cross-platform compatibility with functions that open the file by path
    fd, temp_path = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)

    try:
        # 2. Download PDF
        download_pdf(supabase, input_url, temp_path)

        # 3. Parse PDF (Two-Pass)
        typer.echo("Parsing PDF...")
        sync_manifest.report_stage(book_id, "converting")

        # Pass 1: BaseSize
        stream = stream_text_with_metadata(temp_path)
        try:
            first_chunk = next(stream)
        except StopIteration:
            typer.echo("Error: PDF stream is empty or could not be read.", err=True)
            raise typer.Exit(code=1)
        doc_meta = first_chunk["data"]

        span_generator = (chunk["data"] for chunk in stream if chunk["type"] == "span")
        base_size = calculate_base_size(span_generator)

        # Pass 2: Blocks
        blocks = []
        chapters = []
        current_page_spans = []
        stream = stream_text_with_metadata(temp_path)
        try:
            next(stream) # Skip metadata
        except StopIteration:
            typer.echo("Error: PDF stream is empty on second pass.", err=True)
            raise typer.Exit(code=1)

        for chunk in stream:
            if chunk["type"] == "span":
                current_page_spans.append(chunk["data"])
            elif chunk["type"] == "page_break":
                if current_page_spans:
                    # fitz uses 0-based indexing for page number in chunk["data"]["page"]
                    page_num = chunk["data"]["page"] + 1
                    page_lines = cluster_spans_by_y(current_page_spans)
                    for line in page_lines:
                        block = classify_block(line, base_size, page_number=page_num)
                        blocks.append(block)
                        # TOC Detection: Include H1 and H2
                        if block.type in ["h1", "h2"]:
                            import re
                            clean_title = re.sub(r'\*+', '', block.content).strip()
                            chapters.append({"title": clean_title, "page": block.page})
                    current_page_spans = []

        if current_page_spans:
            # Handle last page
            page_num = blocks[-1].page if blocks else 1
            page_lines = cluster_spans_by_y(current_page_spans)
            for line in page_lines:
                block = classify_block(line, base_size, page_number=page_num)
                blocks.append(block)
                if block.type in ["h1", "h2"]:
                    import re
                    clean_title = re.sub(r'\*+', '', block.content).strip()
                    chapters.append({"title": clean_title, "page": block.page})

        # 4. Construct Manifest
        manifest = CodexManifest(
            meta=CodexMeta(
                title=doc_meta.get("title") or "Untitled",
                author=doc_meta.get("author") or "Unknown",
                base_size=base_size,
                chapters=chapters,
                seo=CodexSEO(title=doc_meta.get("title"))
            ),
            blocks=blocks
        )

        # 5. Store it as a new parse version (sync_manifest validates it again,
        #    commits via record_parse_version and marks the book completed).
        typer.echo("Saving manifest to database...")
        with tempfile.TemporaryDirectory() as out_dir:
            manifest_path = os.path.join(out_dir, "manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(manifest.model_dump(mode="json"), fh)
            # Parsed cover (page 1) next to the manifest; optional, never fails the parse.
            cover = render_cover(temp_path)
            if cover is not None:
                write_cover(out_dir, cover)
            outcome = sync_manifest.sync_manifest(book_id, manifest_path)

        typer.echo(OUTCOME_TEXTS.get(outcome, "Parsing completed successfully."))

    except Exception as e:
        # Details stay in the local log; the book gets the generic message.
        typer.echo(f"Error during parsing: {e}\n{traceback.format_exc()}", err=True)
        try:
            sync_manifest.mark_failed(book_id)
        except Exception as db_e:  # noqa: BLE001
            typer.echo(f"Failed to mark the book as failed: {type(db_e).__name__}", err=True)
        raise typer.Exit(code=1)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

if __name__ == "__main__":
    app()
