"""Opt-in aggregate reporting and the Enterprise transport client."""

import atexit
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import queue
import threading
import time


HOSTS = {"hermes", "mcp", "codex", "claude-code"}
METRICS = {
    "tool_samples", "tool_rewrites", "tool_before_bytes", "tool_after_bytes",
    "tool_processing_us", "tool_fail_open", "request_samples", "request_rewrites",
    "request_before_bytes", "request_after_bytes", "restore_samples", "restore_ok",
    "provider_samples", "provider_reported", "provider_input_tokens",
    "provider_output_tokens", "provider_cache_read_tokens",
    "provider_cache_write_tokens", "dropped_samples",
}
_pending: queue.Queue[tuple[datetime, dict[str, int]]] | None = None
_worker: threading.Thread | None = None
_stop = threading.Event()
_start_lock = threading.Lock()
_dropped = 0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hour(observed: datetime) -> str:
    return observed.replace(minute=0, second=0, microsecond=0).isoformat()


def _path() -> Path:
    return Path(os.environ.get("SUTRA_IMPACT_DIR") or Path.home() / ".sutra" / "impact") / "impact.db"


@contextmanager
def _database():
    import sqlite3

    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=2)
    try:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY, hour TEXT NOT NULL, engine_version TEXT NOT NULL,
                    counters TEXT NOT NULL, recipient TEXT, sent INTEGER NOT NULL DEFAULT 0,
                    integration TEXT NOT NULL DEFAULT 'hermes'
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS batches_hour ON batches(hour)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS enrollment (
                    slot INTEGER PRIMARY KEY CHECK (slot = 1), url TEXT NOT NULL,
                    deployment_id TEXT NOT NULL, token TEXT NOT NULL, activated TEXT NOT NULL
                )
            """)
            # Older releases recorded only Hermes. Serialize the upgrade
            # across independently started hooks sharing one local store.
            if not any(row[1] == "integration" for row in db.execute("PRAGMA table_info(batches)")):
                db.execute("BEGIN IMMEDIATE")
                if not any(row[1] == "integration" for row in db.execute("PRAGMA table_info(batches)")):
                    db.execute("ALTER TABLE batches ADD COLUMN integration TEXT NOT NULL DEFAULT 'hermes'")
                db.commit()
            yield db
    finally:
        db.close()


def is_active() -> bool:
    return _pending is not None


def record(**counters: int) -> None:
    """Called by accounting hooks with numeric fields only."""
    global _dropped
    pending = _pending
    if pending is None:
        return
    try:
        pending.put_nowait((_now(), {
            key: min(value, 10**12) for key, value in counters.items()
            if key in METRICS and type(value) is int and value >= 0
        }))
    except queue.Full:
        _dropped += 1


def _write(samples: list[tuple[datetime, dict[str, int]]], integration: str = "hermes") -> None:
    if integration not in HOSTS:
        raise ValueError("Unknown integration")
    from uuid import uuid4

    from . import __version__

    with _database() as db:
        # Serialize consent changes and the assignment of new batches.
        db.execute("BEGIN IMMEDIATE")
        entry = db.execute("SELECT deployment_id,activated FROM enrollment").fetchone()
        activated = datetime.fromisoformat(entry[1]) if entry else None
        rows: dict[tuple[str, str | None], dict[str, int]] = {}
        for observed, values in samples:
            recipient = entry[0] if entry and activated and observed >= activated else None
            totals = rows.setdefault((_hour(observed), recipient), {})
            for key, value in values.items():
                totals[key] = totals.get(key, 0) + value
        db.executemany(
            "INSERT INTO batches(id,hour,engine_version,counters,recipient,integration) VALUES (?,?,?,?,?,?)",
            [(uuid4().hex, hour, __version__, json.dumps(values), recipient, integration)
             for (hour, recipient), values in rows.items()],
        )
        cutoff = (_now() - timedelta(days=30)).isoformat()
        db.execute("DELETE FROM batches WHERE hour < ?", (cutoff,))


def _origin(value: str) -> str:
    from urllib.parse import urlsplit

    parsed = urlsplit(value)
    loopback = parsed.hostname in {"127.0.0.1", "::1", "localhost"}
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not (loopback and parsed.scheme == "http"))):
        raise ValueError("use an HTTPS origin or a loopback HTTP origin")
    _ = parsed.port
    return value.rstrip("/")


def _post(origin: str, path: str, payload: dict, token: str | None = None) -> dict:
    # Local collection and reports do not need an HTTP client.
    try:
        from urllib.request import HTTPRedirectHandler, Request, build_opener
    except ImportError as exc:
        raise OSError("Enterprise transport unavailable") from exc

    class _NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(origin + path, data=json.dumps(payload).encode(), headers=headers)
    with build_opener(_NoRedirect()).open(req, timeout=3) as response:
        data = response.read(16385)
    if len(data) > 16384:
        raise ValueError("Enterprise response exceeded the limit")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("invalid Enterprise response")
    return result


def _forward(check_in: bool) -> bool:
    cutoff = (_now() - timedelta(days=7)).isoformat()
    with _database() as db:
        entry = db.execute("SELECT url,deployment_id,token FROM enrollment").fetchone()
        if entry is None:
            return False
        origin, deployment, token = entry
        batch = db.execute(
            """SELECT id,hour,engine_version,counters,integration FROM batches
               WHERE recipient = ? AND sent = 0 AND hour >= ? ORDER BY hour,rowid LIMIT 1""",
            (deployment, cutoff),
        ).fetchone()
    if check_in:
        from . import __version__
        _post(origin, "/v1/check-in", {"engine_version": __version__}, token)
    if batch is None:
        return False
    identifier, hour, version, counts, integration = batch
    if integration not in HOSTS:
        return False
    result = _post(origin, "/v1/metrics", {
        "schema_version": 1, "batch_id": identifier, "hour": hour,
        "integration": integration, "engine_version": version, "counters": json.loads(counts),
    }, token)
    if result.get("batch_id") == identifier:
        with _database() as db:
            db.execute("UPDATE batches SET sent = 1 WHERE id = ? AND recipient = ?",
                       (identifier, deployment))
        return True
    return False


def _run(pending: queue.Queue, integration: str) -> None:
    import sqlite3

    global _dropped
    samples: list[tuple[datetime, dict[str, int]]] = []
    last_heartbeat = time.monotonic() - 60
    while True:
        stopping = _stop.wait(5)
        while len(samples) < pending.maxsize:
            try:
                samples.append(pending.get_nowait())
            except queue.Empty:
                break
        dropped = _dropped
        if dropped:
            samples.append((_now(), {"dropped_samples": dropped}))
            _dropped -= dropped
        if samples:
            try:
                _write(samples, integration)
            except (OSError, sqlite3.Error):
                if len(samples) >= pending.maxsize:
                    _dropped += len(samples)
                    samples.clear()
            else:
                samples.clear()
        if stopping:
            return
        try:
            heartbeat = time.monotonic() - last_heartbeat >= 60
            sent = _forward(heartbeat)
            if heartbeat:
                last_heartbeat = time.monotonic()
            for _ in range(5):
                if not sent or _stop.is_set():
                    break
                sent = _forward(False)
        except (OSError, ValueError, sqlite3.Error):
            # The same batch can be retried after a failed or lost acknowledgement.
            pass


def _shutdown() -> None:
    global _pending
    _pending = None
    _stop.set()
    if _worker is not None:
        _worker.join(timeout=2)


def start_adapter(integration: str) -> None:
    """An existing Hermes opt-in must never activate a second host."""
    try:
        start(integration)
    except Exception:
        # Reporting is optional even when thread creation fails.
        return


def start(integration: str = "hermes") -> None:
    """Enable only in an explicitly configured host process."""
    global _pending, _worker
    if integration not in HOSTS or os.environ.get("SUTRA_IMPACT") != "1":
        return
    if integration != "hermes" and integration not in os.environ.get("SUTRA_IMPACT_HOSTS", "").split(","):
        return
    with _start_lock:
        if _worker is not None:
            return
        # Check availability before publishing an active queue. Embedded
        # Python builds can omit SQLite, and hooks may exit immediately.
        try:
            import sqlite3  # noqa: F401 - check the optional driver before starting
        except ImportError:
            return
        pending = queue.Queue(maxsize=4096)
        worker = threading.Thread(target=_run, args=(pending, integration), daemon=True,
                                  name="sutra-impact")
        worker.start()
        _worker, _pending = worker, pending
        atexit.register(_shutdown)


def report(days: int) -> dict:
    now = _now()
    cutoff = _hour(now - timedelta(days=days))
    totals: dict[str, int] = {}
    hosts: dict[str, dict[str, int]] = {}
    hours = set()
    if _path().is_file():
        with _database() as db:
            for hour, host, counters in db.execute(
                "SELECT hour,integration,counters FROM batches WHERE hour > ? AND hour <= ?",
                (cutoff, _hour(now)),
            ):
                hours.add(hour)
                by_host = hosts.setdefault(host, {})
                for key, value in json.loads(counters).items():
                    totals[key] = totals.get(key, 0) + value
                    by_host[key] = by_host.get(key, 0) + value
    return {"schema_version": 1, "integration": (next(iter(hosts), "hermes") if len(hosts) <= 1 else "mixed"),
            "integrations": hosts, "days": days, "hours_with_data": len(hours), "counters": totals}


def _stage_change(values: dict[str, int], stage: str) -> str:
    before = values.get(stage + "_before_bytes")
    after = values.get(stage + "_after_bytes")
    if before is None or after is None:
        return "no measured bytes"
    change = before - after
    direction = "saved" if change > 0 else "added"
    detail = f"{abs(change):,} {direction}" if change else "unchanged"
    if before and change:
        detail += f", {abs(change) / before:.1%}"
    return f"{before:,} -> {after:,} bytes ({detail})"


def _print_report(summary: dict) -> None:
    days, hours = summary["days"], summary["hours_with_data"]
    window = "Last day" if days == 1 else f"Last {days} days"
    print(f"{window} | {hours} of {days * 24} hourly buckets with data")
    stages = (("tool", "Tool output"), ("request", "Model requests"))
    hosts = sorted(summary["integrations"].items())
    for stage, title in stages:
        print(f"{title}: {_stage_change(summary['counters'], stage)}")
        for host, values in hosts:
            if len(hosts) > 1 and any(key.startswith(stage + "_") for key in values):
                print(f"  {host}: {_stage_change(values, stage)}")
    if hosts:
        print("Reporting hosts: " + ", ".join(name for name, _ in hosts))
        print("Stages can overlap. Compare them separately.")
    print("Use --json for coverage and all observed counters.")


def _collection_hint() -> None:
    print("Set SUTRA_IMPACT=1 in the host environment to collect measurements.")
    choices = ",".join(sorted(HOSTS - {"hermes"}))
    print(f"For hosts beyond Hermes, also choose a comma-separated subset of {choices} "
          "in SUTRA_IMPACT_HOSTS.")


def cli(argv: list[str]) -> int:
    import argparse
    from urllib.error import HTTPError, URLError

    parser = argparse.ArgumentParser(prog="sutra impact")
    sub = parser.add_subparsers(dest="action", required=True)
    local = sub.add_parser("report", help="Read locally collected impact measurements")
    local.add_argument("--days", type=int, choices=range(1, 31), default=7,
                       metavar="1-30")
    local.add_argument("--json", action="store_true")
    enroll = sub.add_parser("enroll", help="Opt in to upload future aggregates")
    enroll.add_argument("url")
    sub.add_parser("status", help="Show the enrollment and collection status")
    sub.add_parser("sync", help="Send up to 50 queued batches for the active enrollment")
    sub.add_parser("preview", help="Show a sanitized aggregate payload")
    sub.add_parser("disconnect", help="Stop uploads and locally remove credentials")
    args = parser.parse_args(argv)
    try:
        import sqlite3
    except ImportError:
        parser.exit(1, "SUTRA Impact: SQLite is unavailable in this Python installation.\n")
    try:
        if args.action == "report":
            summary = report(args.days)
            if args.json:
                print(json.dumps(summary, indent=2))
            else:
                _print_report(summary)
        elif args.action == "sync":
            count = 0
            while _path().is_file() and count < 50 and _forward(False):
                count += 1
            print(f"Sent {count} batches.")
        elif args.action == "enroll":
            import getpass

            origin = _origin(args.url)
            result = _post(origin, "/v1/enroll", {"code": getpass.getpass("Enrollment code: ")})
            deployment, token = result.get("deployment_id"), result.get("token")
            if not isinstance(deployment, str) or not isinstance(token, str):
                raise ValueError("invalid enrollment response")
            with _database() as db:
                db.execute("INSERT OR REPLACE INTO enrollment VALUES (1,?,?,?,?)",
                           (origin, deployment, token, _now().isoformat()))
            print(f"Enrolled deployment {deployment}.")
            _collection_hint()
        elif args.action == "disconnect":
            with _database() as db:
                entry = db.execute("SELECT url,token FROM enrollment").fetchone()
                db.execute("DELETE FROM enrollment")
            if entry:
                try:
                    _post(entry[0], "/v1/disconnect", {}, entry[1])
                except (OSError, ValueError):
                    print("Disconnected locally. Ask the organization operator to revoke the server credential.")
                    return 0
            print("Disconnected.")
        else:
            if args.action == "status" and not _path().is_file():
                print("No enrollment. Local collection is available.")
                _collection_hint()
                return 0
            with _database() as db:
                entry = db.execute("SELECT url,deployment_id FROM enrollment").fetchone()
                batch = db.execute(
                    "SELECT hour,engine_version,counters,integration FROM batches ORDER BY hour DESC,rowid DESC LIMIT 1"
                ).fetchone() if args.action == "preview" else None
            if args.action == "status":
                print(f"Enrolled at {entry[0]} ({entry[1]})" if entry else "No enrollment.")
                print("Collection is enabled in this environment."
                      if os.environ.get("SUTRA_IMPACT") == "1" else "Collection is disabled in this environment.")
            else:
                print(json.dumps({"schema_version": 1, "integration": batch[3],
                                  "hour": batch[0], "engine_version": batch[1],
                                  "counters": json.loads(batch[2])} if batch else
                                 {"schema_version": 1, "counters": {}}, indent=2))
    except HTTPError as exc:
        parser.exit(1, f"SUTRA Impact: Enterprise returned HTTP {exc.code}.\n")
    except URLError:
        parser.exit(1, "SUTRA Impact: could not connect to Enterprise.\n")
    except (ValueError, OSError, sqlite3.Error, EOFError):
        parser.exit(1, "SUTRA Impact: invalid input or local storage unavailable.\n")
    return 0
