"""
Local stand-in for the GitHub Actions parse job (.github/workflows/parse.yml).

Usage:
    ./dev worker                 # loads the local stack's env, then runs this
    python scripts/dev_worker.py [--once] [--interval SECONDS]

It polls the LOCAL Supabase stack for books with status 'processing' that have
a parse request (a public.parse_requests row, written by request_parse()), and
for each one runs the same three steps as parse.yml, in separate processes:

    1. scripts/download_pdf.py <book_id> <storage_path> <tmp>/input.pdf
    2. python -m codex_engine.main <tmp>/input.pdf --output <tmp>/codex-out/manifest.json
    3. scripts/sync_manifest.py <book_id> <tmp>/codex-out/manifest.json
       (on failure after a successful download: sync_manifest.py --mark-failed <book_id>)

The steps are invoked through their command-line entry points on purpose: the
worker does not import or duplicate their logic, so changes to those scripts
(for example manifest versions and private images) apply here automatically,
as long as their CLI arguments stay the same. If parse.yml changes its
commands, update build_steps() to match.

As in parse.yml, the parse step gets no Supabase credentials: it processes an
untrusted PDF.

Environment (from `supabase status -o env`, which `./dev worker` loads):
    SUPABASE_URL or API_URL                      must be a local host
    SUPABASE_SERVICE_ROLE_KEY or SERVICE_ROLE_KEY  local service-role key (never printed)

Safety: the worker refuses to start unless the URL's host is localhost,
127.0.0.1, ::1 or host.docker.internal. It never falls back to
NEXT_PUBLIC_SUPABASE_URL, which may point at production in a developer's .env.

Only one worker runs per stack (a file lock in the temp directory). Each parse
request is attempted at most once per worker process; a new request_parse()
call creates a new request and is picked up again.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
ENGINE_DIR = REPO_ROOT / "engine"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from pipeline_security import ValidationError, validate_book_id, validate_storage_path  # noqa: E402

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "host.docker.internal"})
RAW_PDFS_MARKER = "/raw_pdfs/"
BATCH_LIMIT = 50
STEP_TIMEOUT_SECONDS = 20 * 60  # parse.yml job timeout
TIMEOUT = httpx.Timeout(10.0, read=30.0)

# Variables removed from the parse step's environment (parse.yml gives it no secrets).
# A name is secret if it mentions Supabase or has a KEY/SECRET/TOKEN/PASSWORD/PAT word
# (ANTHROPIC_API_KEY, GITHUB_PAT, JWT_SECRET, ...). PATH and friends are kept.
_SECRET_WORDS = frozenset({"KEY", "KEYS", "SECRET", "TOKEN", "PASSWORD", "PAT", "JWT"})
_SECRET_SUBSTRINGS = ("SUPABASE", "SERVICE_ROLE")


class WorkerError(RuntimeError):
    """Configuration or safety error; the message is safe to print."""


class AlreadyRunning(WorkerError):
    pass


# --------------------------------------------------------------------------- config


@dataclass(frozen=True)
class Config:
    url: str
    key: str = field(repr=False)


def require_local_url(value: str | None) -> str:
    """Return the URL without a trailing slash if it points at a local stack, else raise."""
    if not value:
        raise WorkerError(
            "SUPABASE_URL is not set. Start the local stack (supabase start) and use ./dev worker, "
            "which loads `supabase status -o env`."
        )
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host not in LOCAL_HOSTS:
        raise WorkerError(
            "Refusing to run: the dev worker only talks to a LOCAL Supabase stack "
            f"(host must be one of {', '.join(sorted(LOCAL_HOSTS))}). "
            "Production parsing runs in GitHub Actions."
        )
    if parsed.query or parsed.fragment:
        raise WorkerError("SUPABASE_URL is malformed")
    return value.rstrip("/")


def load_config(env: Mapping[str, str]) -> Config:
    url = require_local_url(env.get("SUPABASE_URL") or env.get("API_URL"))
    key = env.get("SUPABASE_SERVICE_ROLE_KEY") or env.get("SERVICE_ROLE_KEY")
    if not key:
        raise WorkerError(
            "Service-role key not set (SUPABASE_SERVICE_ROLE_KEY or SERVICE_ROLE_KEY). "
            "Use ./dev worker, which loads it from `supabase status -o env`."
        )
    return Config(url=url, key=key)


# --------------------------------------------------------------------------- locking


class WorkerLock:
    """Non-blocking exclusive file lock: one worker per local stack."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._fh = None

    @staticmethod
    def default_path(url: str) -> Path:
        digest = hashlib.sha256(url.encode()).hexdigest()[:12]
        return Path(tempfile.gettempdir()) / f"codex-dev-worker-{digest}.lock"

    def acquire(self) -> None:
        fh = open(self.path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise AlreadyRunning(f"Another dev worker is already running for this stack ({self.path}).")
        self._fh = fh

    def release(self) -> None:
        if self._fh is not None:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "WorkerLock":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


# --------------------------------------------------------------------------- selection


@dataclass(frozen=True)
class Job:
    book_id: str
    request_id: str
    storage_path: str


def storage_path_from_url(url: object) -> str:
    """Extract and validate the raw_pdfs object path from books.original_pdf_url."""
    if not isinstance(url, str) or RAW_PDFS_MARKER not in url:
        raise ValidationError("original_pdf_url does not point into raw_pdfs")
    path = url.split("?", 1)[0].split("#", 1)[0].split(RAW_PDFS_MARKER, 1)[1]
    return validate_storage_path(path)


def select_jobs(
    books: Iterable[Mapping[str, Any]],
    requests: Iterable[Mapping[str, Any]],
    attempted: set[str],
    log: Callable[[str], None] = print,
) -> list[Job]:
    """
    Pick the work to do, oldest request first.

    A book is eligible when its status is 'processing' and it has at least one
    parse request; its newest request identifies the job. Requests already in
    `attempted` are skipped, so a book whose run failed without leaving
    'processing' is not retried in a loop. Books with an invalid id or PDF path
    are logged, marked attempted and skipped.
    """
    latest: dict[str, Mapping[str, Any]] = {}
    for req in requests:
        book_id = req.get("book_id")
        if not book_id or not req.get("id"):
            continue
        current = latest.get(book_id)
        key = (str(req.get("requested_at") or ""), str(req["id"]))
        if current is None or key > (str(current.get("requested_at") or ""), str(current["id"])):
            latest[book_id] = req

    jobs: list[tuple[str, Job]] = []
    for book in books:
        if book.get("status") != "processing":
            continue
        req = latest.get(str(book.get("id")))
        if req is None:
            continue  # uploaded but never requested (trigger-parser not called / failed early)
        request_id = str(req["id"])
        if request_id in attempted:
            continue
        try:
            book_id = validate_book_id(book.get("id"))
            storage_path = storage_path_from_url(book.get("original_pdf_url"))
        except ValidationError as exc:
            attempted.add(request_id)
            log(f"skip book {book.get('id')!s:.8}: {exc}")
            continue
        jobs.append((str(req.get("requested_at") or ""), Job(book_id, request_id, storage_path)))
    jobs.sort(key=lambda item: item[0])
    return [job for _, job in jobs]


# --------------------------------------------------------------------------- fetching


def _headers(key: str) -> dict[str, str]:
    return {"apikey": key, "Authorization": f"Bearer {key}"}


def fetch_candidates(client: httpx.Client, cfg: Config) -> tuple[list[dict], list[dict]]:
    """Return (processing books, their parse requests) from the local REST API."""
    books_resp = client.get(
        f"{cfg.url}/rest/v1/books",
        headers=_headers(cfg.key),
        params={
            "status": "eq.processing",
            "select": "id,owner_id,original_pdf_url,status",
            "order": "updated_at.asc",
            "limit": str(BATCH_LIMIT),
        },
    )
    books_resp.raise_for_status()
    books = books_resp.json()
    if not books:
        return [], []
    ids = ",".join(str(b["id"]) for b in books if b.get("id"))
    req_resp = client.get(
        f"{cfg.url}/rest/v1/parse_requests",
        headers=_headers(cfg.key),
        params={"book_id": f"in.({ids})", "select": "id,book_id,requested_at", "order": "requested_at.desc"},
    )
    req_resp.raise_for_status()
    return books, req_resp.json()


# --------------------------------------------------------------------------- running


@dataclass(frozen=True)
class Step:
    name: str
    argv: list[str]
    env: dict[str, str]
    critical: bool = True  # a failure ends the job


def is_secret_name(name: str) -> bool:
    upper = name.upper()
    return any(s in upper for s in _SECRET_SUBSTRINGS) or bool(_SECRET_WORDS & set(upper.split("_")))


def _scrubbed_env(base: Mapping[str, str]) -> dict[str, str]:
    """Copy of the environment without credentials or Supabase settings."""
    return {k: v for k, v in base.items() if not is_secret_name(k)}


def build_steps(job: Job, cfg: Config, workdir: Path, python: str, base_env: Mapping[str, str]) -> dict[str, Step]:
    """The parse.yml steps as subprocess invocations. Keep in sync with parse.yml."""
    clean = _scrubbed_env(base_env)
    engine_path = str(ENGINE_DIR)
    secret_env = {
        **clean,
        "PYTHONPATH": engine_path,
        "NEXT_PUBLIC_SUPABASE_URL": cfg.url,
        "SUPABASE_SERVICE_ROLE_KEY": cfg.key,
    }
    parse_env = {**clean, "PYTHONPATH": engine_path, "CODEX_PIPELINE": base_env.get("CODEX_PIPELINE", "v2")}
    pdf = workdir / "input.pdf"
    manifest = workdir / "codex-out" / "manifest.json"
    return {
        "download": Step(
            "download",
            [python, str(SCRIPTS_DIR / "download_pdf.py"), job.book_id, job.storage_path, str(pdf)],
            secret_env,
        ),
        "parse": Step(
            "parse",
            [python, "-m", "codex_engine.main", str(pdf), "--output", str(manifest)],
            parse_env,
        ),
        "sync": Step(
            "sync",
            [python, str(SCRIPTS_DIR / "sync_manifest.py"), job.book_id, str(manifest)],
            secret_env,
        ),
        "mark_failed": Step(
            "mark_failed",
            [python, str(SCRIPTS_DIR / "sync_manifest.py"), "--mark-failed", job.book_id],
            secret_env,
            critical=False,
        ),
    }


Runner = Callable[[Step], int]


def subprocess_runner(step: Step) -> int:
    try:
        return subprocess.run(step.argv, env=step.env, cwd=REPO_ROOT, timeout=STEP_TIMEOUT_SECONDS).returncode
    except subprocess.TimeoutExpired:
        print(f"  step {step.name} timed out")
        return 124


def run_job(
    job: Job,
    cfg: Config,
    runner: Runner = subprocess_runner,
    python: str = sys.executable,
    base_env: Mapping[str, str] | None = None,
    log: Callable[[str], None] = print,
) -> bool:
    """Run download -> parse -> sync. Returns True on success."""
    env = dict(os.environ if base_env is None else base_env)
    with tempfile.TemporaryDirectory(prefix="codex-dev-worker-") as tmp:
        workdir = Path(tmp)
        (workdir / "codex-out").mkdir()
        steps = build_steps(job, cfg, workdir, python, env)
        downloaded = False
        for name in ("download", "parse", "sync"):
            log(f"  {name}...")
            if runner(steps[name]) != 0:
                log(f"  {name} failed")
                # Like parse.yml: only mark failed once the download verified ownership.
                if downloaded:
                    runner(steps["mark_failed"])
                return False
            if name == "download":
                downloaded = True
    return True


def poll_once(
    client: httpx.Client,
    cfg: Config,
    attempted: set[str],
    runner: Runner = subprocess_runner,
    log: Callable[[str], None] = print,
) -> int:
    """One polling pass. Returns the number of jobs run."""
    books, requests = fetch_candidates(client, cfg)
    jobs = select_jobs(books, requests, attempted, log=log)
    for job in jobs:
        attempted.add(job.request_id)  # claim before running: never loop on a failing book
        log(f"book {job.book_id[:8]}: parsing")
        ok = run_job(job, cfg, runner=runner, log=log)
        log(f"book {job.book_id[:8]}: {'done' if ok else 'failed'}")
    return len(jobs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local stand-in for the GitHub Actions parse job.")
    parser.add_argument("--once", action="store_true", help="run one polling pass and exit")
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between polls (default 3)")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(os.environ)
        lock = WorkerLock(WorkerLock.default_path(cfg.url))
        lock.acquire()
    except WorkerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(f"Dev worker polling {cfg.url} every {args.interval:g}s (Ctrl+C to stop)")
    attempted: set[str] = set()
    try:
        with httpx.Client(timeout=TIMEOUT, follow_redirects=False) as client:
            while True:
                try:
                    poll_once(client, cfg, attempted)
                except httpx.HTTPStatusError as exc:
                    print(f"poll failed: HTTP {exc.response.status_code}", file=sys.stderr)
                except httpx.HTTPError:
                    print("poll failed: cannot reach the local stack (is `supabase start` running?)",
                          file=sys.stderr)
                if args.once:
                    return 0
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nDev worker stopped.")
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
