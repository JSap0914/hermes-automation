from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .config import AppConfig
from .ledger import ActionLedger


def run_doctor(config: AppConfig) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    db_path = Path(config.runtime.database_path)
    unsafe = any(part.lower() in {"onedrive", "dropbox", "google drive"} for part in db_path.parts)
    add("sqlite_path", not unsafe, "unsafe synced/network path" if unsafe else str(db_path))
    try:
        ActionLedger(db_path)
        add("sqlite_migration", True, "schema created/verified")
    except Exception as exc:  # pragma: no cover - surfaced in CLI smoke
        add("sqlite_migration", False, repr(exc))
    add("dry_run_default", config.runtime.dry_run_default, "dry-run is default" if config.runtime.dry_run_default else "dry-run disabled")
    add("live_adapters_disabled", not any(a.live_enabled for a in config.adapters.values()), "no adapter live_enabled by default")
    add("telegram_credentials", bool(os.environ.get("TELEGRAM_BOT_TOKEN")), "missing is ok for dry-run" if not os.environ.get("TELEGRAM_BOT_TOKEN") else "present")
    add("discord_credentials", bool(os.environ.get("DISCORD_BOT_TOKEN")), "missing is ok for dry-run" if not os.environ.get("DISCORD_BOT_TOKEN") else "present")
    add("x_readiness", config.adapter("x").ready_for_live(), "live gated until all readiness flags true")
    add("threads_readiness", config.adapter("threads").ready_for_live(), "live gated until all readiness flags true")
    add("instagram_readiness", config.adapter("instagram").ready_for_live(), "live gated until all readiness flags true")
    add("command_surface", bool(config.adapter("telegram").enabled or config.adapter("discord").enabled), "telegram/discord control plane configured")
    return {"ok": all(c["ok"] or "missing is ok" in c["detail"] or "live gated" in c["detail"] for c in checks), "checks": checks}
