from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _env_file_value(name: str, default: str = "") -> str:
    # Do not print secret values. strategy.config loads dotenv at import time;
    # this parser is deliberately tiny and only used for diagnostics.
    value = os.getenv(name)
    if value is not None:
        return value.strip()
    path = ROOT / ".env"
    if not path.exists():
        return default
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        if key.strip() == name:
            return val.strip().strip("'\"")
    return default


def _db_path() -> Path:
    raw = _env_file_value("FOJ_DB_PATH", "data/foj_state.sqlite3")
    path = Path(raw).expanduser()
    return path if path.is_absolute() else ROOT / path


def _sqlite_report(path: Path) -> dict:
    if not path.exists():
        return {"status": "MISSING", "path": str(path)}
    try:
        uri = f"file:{path.as_posix()}?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=5) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            tables = {r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            report = {"status": "OK" if integrity == "ok" else "ERROR",
                      "integrity": integrity, "tables": sorted(tables)}
            if "outbox" in tables:
                report["outbox"] = dict(db.execute(
                    "SELECT status, COUNT(*) FROM outbox GROUP BY status"
                ).fetchall())
            if "setups" in tables:
                report["setups"] = db.execute(
                    "SELECT COUNT(*) FROM setups"
                ).fetchone()[0]
            if "events" in tables:
                report["events"] = db.execute(
                    "SELECT COUNT(*) FROM events"
                ).fetchone()[0]
            if "economic_events" in tables:
                report["economic_events"] = db.execute(
                    "SELECT COUNT(*) FROM economic_events"
                ).fetchone()[0]
            return report
    except Exception as exc:
        return {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}"}


def _tcp_probe(host: str, port: int, timeout: float = 3.0) -> dict:
    if not host or not port:
        return {"status": "NOT_CONFIGURED"}
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"status": "REACHABLE", "host": host, "port": port}
    except Exception as exc:
        return {"status": "UNREACHABLE", "host": host, "port": port,
                "error": f"{type(exc).__name__}: {exc}"}


def run() -> dict:
    db = _db_path()
    disk = shutil.disk_usage(ROOT)
    bridge_host = _env_file_value("MT5_BRIDGE_HOST")
    bridge_port_raw = _env_file_value("MT5_BRIDGE_PORT", "8001")
    try:
        bridge_port = int(bridge_port_raw)
    except ValueError:
        bridge_port = 0

    required = {
        "TELEGRAM_BOT_TOKEN": bool(_env_file_value("TELEGRAM_BOT_TOKEN")),
        "FOJ_DATA_PROVIDER": (_env_file_value("FOJ_DATA_PROVIDER", "mt5").lower()
                              in {"mt5"}),
    }
    ai_enabled = _env_file_value("AI_ENABLED", "true").lower() == "true"
    ai_key_available = any(
        _env_file_value(key)
        for key in ("AI_API_KEY", "AI_FALLBACK_API_KEY", "DASHSCOPE_API_KEY")
    )
    required["AI_API_KEY_OR_FALLBACK"] = not ai_enabled or ai_key_available

    result = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "project_root": str(ROOT),
        "python": sys.version.split()[0],
        "disk": {"total_gb": round(disk.total / 1024**3, 2),
                 "free_gb": round(disk.free / 1024**3, 2)},
        "configuration_checks": required,
        "database": _sqlite_report(db),
        "mt5_bridge": _tcp_probe(bridge_host, bridge_port),
        "economic_calendar": {
            "enabled": _env_file_value("FOJ_ECONOMIC_CALENDAR_ENABLED", "false").lower() == "true",
            "endpoint_configured": bool(_env_file_value("FOJ_ECONOMIC_CALENDAR_URL")),
            "api_key_configured": bool(_env_file_value("FOJ_ECONOMIC_CALENDAR_API_KEY")),
        },
        "watchlist": {
            "path": str(ROOT / "data" / "watchlist.txt"),
            "exists": (ROOT / "data" / "watchlist.txt").exists(),
            "symbols": sum(
                1 for line in (ROOT / "data" / "watchlist.txt").read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ) if (ROOT / "data" / "watchlist.txt").exists() else 0,
        },
    }
    return result


def make_backup(source: Path, destination: Path) -> None:
    source = source.resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise FileExistsError(destination)
    # SQLite's backup API gives a consistent snapshot even with WAL enabled.
    src = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(destination))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="FOJ read-only operational doctor")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--backup-db", metavar="PATH",
                        help="create a consistent SQLite backup at PATH")
    args = parser.parse_args()

    if args.backup_db:
        source = _db_path()
        if not source.exists():
            print(f"Database not found: {source}", file=sys.stderr)
            return 2
        target = Path(args.backup_db).expanduser()
        if not target.is_absolute():
            target = ROOT / target
        make_backup(source, target)
        print(f"Database backup created: {target}")
        return 0

    report = run()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("FOJ OPERATIONS DOCTOR")
        print(json.dumps(report, indent=2))
    db_status = report["database"].get("status")
    config_ok = all(report["configuration_checks"].values())
    return 0 if db_status in {"OK", "MISSING"} and config_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
