"""lain-code: FastAPI backend for Claude Code and Mistral Vibe analytics."""

import asyncio
import logging
import os
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from analyze_sessions import run_patterns, run_stats, build_analysis_prompt, parse_all
from vibe_sessions import (
    VIBE_MODEL_PRICING,
    VIBE_PRICING_SOURCE,
    discover_vibe_sessions,
    estimate_vibe_cost,
    parse_vibe_session,
    vibe_project_key,
)

app = FastAPI()

DATA_DIR = os.environ.get("LAIN_DATA_DIR", os.path.expanduser("~/.claude/projects"))
VIBE_DATA_DIR = os.environ.get(
    "LAIN_VIBE_DATA_DIR", os.path.expanduser("~/.vibe/logs/session/unified")
)
CLAUDE_PRICING_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"

# Per 1M tokens: (input, output, cache_read, cache_create)
# Source: https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-07-19)
MODEL_PRICING = {
    "claude-fable-5":         (10,   50,   1.0,  12.5),
    "claude-mythos-5":        (10,   50,   1.0,  12.5),
    "claude-mythos-preview":  (10,   50,   1.0,  12.5),
    "claude-opus-4-8":        (5,    25,   0.5,  6.25),
    "claude-opus-4-7":        (5,    25,   0.5,  6.25),
    "claude-opus-4-6":        (5,    25,   0.5,  6.25),
    "claude-opus-4-5":        (5,    25,   0.5,  6.25),
    "claude-opus-4-1":        (15,   75,   1.5,  18.75),
    "claude-opus-4":          (15,   75,   1.5,  18.75),
    "claude-sonnet-4-6":      (3,    15,   0.3,  3.75),
    "claude-sonnet-4-5":      (3,    15,   0.3,  3.75),
    "claude-sonnet-4":        (3,    15,   0.3,  3.75),
    "claude-sonnet-3-7":      (3,    15,   0.3,  3.75),
    "claude-haiku-4-5":       (1,     5,   0.1,  1.25),
    "claude-haiku-3-5":       (0.8,   4,   0.08, 1.0),
    "claude-opus-3":          (15,   75,   1.5,  18.75),
    "claude-haiku-3":         (0.25,  1.25, 0.03, 0.3),
}
FALLBACK_PRICING = (3, 15, 0.3, 3.75)

# Models whose rate changes on a date. Entries are (effective_from, prices) in
# ascending date order; the last entry on or before the session date wins.
SCHEDULED_PRICING = {
    "claude-sonnet-5": [
        ("",           (2, 10, 0.20, 2.50)),  # introductory, through 2026-08-31
        ("2026-09-01", (3, 15, 0.30, 3.75)),
    ],
}

# Claude Code sometimes logs a bare alias instead of a full model ID. These
# track the current generation — update when the default model moves.
ALIASES = {
    "opus":   "claude-opus-4-8",
    "sonnet": "claude-sonnet-5",
    "haiku":  "claude-haiku-4-5",
    "fable":  "claude-fable-5",
}


def _file_version(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=4096)
def _file_cwd(path: Path, version: tuple[int, ...]) -> str | None:
    with path.open() as handle:
        for line in handle:
            if line.strip() and (cwd := json.loads(line).get("cwd")):
                return cwd
    return None


def _read_cwd_from_jsonl(files: list[Path]) -> str | None:
    """Read the cwd from the first JSONL entry that has one."""
    for path in files:
        try:
            if cwd := _file_cwd(path, _file_version(path)):
                return cwd
        except (OSError, json.JSONDecodeError):
            continue
    return None


def friendly_name(cwd: str | None, folder: str) -> str:
    """Derive a short display name from the session's working directory."""
    if not cwd:
        return folder

    # Strip home prefix
    home_prefixes = ["/home/", "/Users/"]
    path = cwd
    for hp in home_prefixes:
        if path.startswith(hp):
            # Strip /home/<username>/
            rest = path[len(hp):]
            slash = rest.find("/")
            path = rest[slash:] if slash >= 0 else ""
            break

    # Strip common leading path segments
    for prefix in ("/.claude/projects/", "/git/ac/", "/git/indoc/", "/git/", "/Documents/", "/"):
        if path.startswith(prefix):
            path = path[len(prefix):]
            break

    return path or folder


def _resolve_schedule(key: str, when: str | None):
    """Pick the rate in effect for `key` on ISO date `when` (default: today)."""
    when = when or date.today().isoformat()
    prices = SCHEDULED_PRICING[key][0][1]
    for effective_from, scheduled in SCHEDULED_PRICING[key]:
        if effective_from <= when:
            prices = scheduled
    return prices


def _lookup_pricing(model: str, when: str | None = None):
    """Match model ID to pricing, stripping date suffixes if needed.

    `when` is the session's ISO date — models with introductory pricing must be
    billed at the rate in effect when the session ran, not today's rate.
    """
    model = ALIASES.get(model, model)
    if model in SCHEDULED_PRICING:
        return _resolve_schedule(model, when)
    if model in MODEL_PRICING:
        return MODEL_PRICING[model]
    # Longest key first so "claude-opus-4-N" can't fall through to "claude-opus-4".
    keys = list(MODEL_PRICING) + list(SCHEDULED_PRICING)
    for key in sorted(keys, key=len, reverse=True):
        if model.startswith(key):
            if key in SCHEDULED_PRICING:
                return _resolve_schedule(key, when)
            return MODEL_PRICING[key]
    return FALLBACK_PRICING


def estimate_cost(input_t: int, output_t: int, cache_read: int, cache_create: int,
                  model: str, when: str | None = None) -> float:
    p = _lookup_pricing(model, when)
    return (
        input_t * p[0] / 1_000_000
        + output_t * p[1] / 1_000_000
        + cache_read * p[2] / 1_000_000
        + cache_create * p[3] / 1_000_000
    )


def parse_session(filepath: str) -> dict | None:
    try:
        session = _cached_session(filepath, _file_version(Path(filepath)), date.today())
    except OSError:
        return None
    if session is None:
        return None
    # Request-specific project and path fields must never enter the cache.
    return {**session, "models": session["models"].copy()}


@lru_cache(maxsize=4096)
def _cached_session(filepath: str, version: tuple[int, ...], today: date) -> dict | None:
    models = defaultdict(int)
    input_tokens = 0
    output_tokens = 0
    cache_read = 0
    cache_create = 0
    first_ts = None
    last_ts = None
    session_id = None
    title = None

    with open(filepath) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            ts = obj.get("timestamp")
            if ts:
                if first_ts is None or ts < first_ts:
                    first_ts = ts
                if last_ts is None or ts > last_ts:
                    last_ts = ts

            if not session_id:
                session_id = obj.get("sessionId")

            if obj.get("type") == "custom-title":
                title = obj.get("customTitle")

            if obj.get("type") == "assistant":
                msg = obj.get("message", {})
                if not isinstance(msg, dict):
                    continue
                model = msg.get("model", "")
                if model:
                    models[model] += 1
                usage = msg.get("usage", {})
                input_tokens += usage.get("input_tokens", 0)
                output_tokens += usage.get("output_tokens", 0)
                cache_read += usage.get("cache_read_input_tokens", 0)
                cache_create += usage.get("cache_creation_input_tokens", 0)
    if not models:
        return None

    dominant_model = max(models, key=models.get)
    session_date = first_ts[:10] if first_ts else None
    cost = estimate_cost(input_tokens, output_tokens, cache_read, cache_create,
                         dominant_model, when=session_date or today.isoformat())

    return {
        "session_id": session_id or Path(filepath).stem,
        "title": title,
        "date": first_ts[:10] if first_ts else None,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "models": dict(models),
        "api_calls": sum(models.values()),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read,
        "cache_create_tokens": cache_create,
        "cost": round(cost, 4),
        "filepath": filepath,
    }


def _claude_projects() -> dict:
    projects = {}
    base = Path(DATA_DIR)
    if not base.exists():
        return projects

    for d in sorted(base.iterdir()):
        if not d.is_dir():
            continue
        jsonl_files = list(d.rglob("*.jsonl"))
        if not jsonl_files:
            continue
        folder = d.name
        cwd = _read_cwd_from_jsonl(jsonl_files)
        projects[folder] = {
            "folder": folder,
            "name": friendly_name(cwd, folder),
            "sessions": len(jsonl_files),
            "source": "claude",
        }
    return projects


def _vibe_projects(discovery: dict) -> dict:
    projects = {}
    for session in discovery["sessions"]:
        folder = session["project_folder"]
        if folder not in projects:
            projects[folder] = {
                "folder": folder,
                "name": session["project"],
                "sessions": 0,
                "source": "vibe",
            }
        projects[folder]["sessions"] += 1
    return projects


@app.get("/api/projects")
def get_projects(source: Literal["all", "claude", "vibe"] = "claude"):
    projects = {}
    if source in ("claude", "all"):
        projects.update(_claude_projects())
    if source in ("vibe", "all"):
        discovery = discover_vibe_sessions(VIBE_DATA_DIR, friendly_name)
        projects.update(_vibe_projects(discovery))
    return projects


def _normalize_bound(s: str, *, is_end: bool = False) -> str:
    """Pad a datetime boundary for inclusive lexicographic comparison.

    Start: '2025-01-15T09:00' → '2025-01-15T09:00:00'
    End:   '2025-01-15T17:30' → '2025-01-15T17:30:59.999Z'
    Date-only and empty strings pass through unchanged.
    """
    if not s or "T" not in s:
        return s
    if len(s) == 16:  # YYYY-MM-DDTHH:MM
        s += ":59.999Z" if is_end else ":00"
    elif is_end and not s.endswith("Z"):
        s += "Z"
    return s


_MINUTE_PRECISION = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?:Z|[+-]\d{2}:?\d{2})?$",
    re.IGNORECASE,
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_iso_datetime(value: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError("timestamp must be a string")
    candidate = value.strip()
    if candidate.endswith(("Z", "z")):
        candidate = candidate[:-1] + "+00:00"
    return _as_utc(datetime.fromisoformat(candidate))


def _parse_bound(value: str, *, is_end: bool = False) -> date | datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="Invalid date bound")
    candidate = value.strip()
    if not candidate:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate):
            return date.fromisoformat(candidate)
        parsed = _parse_iso_datetime(candidate)
        if is_end and _MINUTE_PRECISION.fullmatch(candidate):
            parsed += timedelta(seconds=59, microseconds=999999)
        return parsed
    except (TypeError, ValueError, OverflowError) as exc:
        bound_name = "end" if is_end else "start"
        raise HTTPException(
            status_code=400, detail=f"Invalid {bound_name} bound: {value}"
        ) from exc


def _coerce_bound(value: object, *, is_end: bool = False) -> date | datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, date):
        return value
    return _parse_bound(value, is_end=is_end)


def _session_in_range(session: dict, norm_start: object, norm_end: object) -> bool:
    start = _coerce_bound(norm_start)
    end = _coerce_bound(norm_end, is_end=True)
    if start is None and end is None:
        return True
    raw_timestamp = session.get("first_ts")
    if not raw_timestamp:
        return True
    try:
        session_dt = _parse_iso_datetime(raw_timestamp)
    except (TypeError, ValueError, OverflowError):
        return True
    session_date = session_dt.date()
    if isinstance(start, datetime):
        if session_dt < start:
            return False
    elif isinstance(start, date) and session_date < start:
        return False
    if isinstance(end, datetime):
        if session_dt > end:
            return False
    elif isinstance(end, date) and session_date > end:
        return False
    return True


_MIN_SESSION_TIMESTAMP = datetime.min.replace(tzinfo=timezone.utc)


def _session_sort_key(session: dict) -> datetime:
    raw_timestamp = session.get("first_ts")
    if not raw_timestamp:
        return _MIN_SESSION_TIMESTAMP
    try:
        return _parse_iso_datetime(raw_timestamp)
    except (TypeError, ValueError, OverflowError):
        return _MIN_SESSION_TIMESTAMP


@app.get("/api/stats")
def get_stats(
    projects: str = Query("", description="Comma-separated folder names"),
    start: str = Query("", description="Start date or datetime (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)"),
    end: str = Query("", description="End date or datetime (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SS)"),
    source: Literal["all", "claude", "vibe"] = "claude",
):
    selected = set(projects.split(",")) if projects else set()
    norm_start = _parse_bound(start)
    norm_end = _parse_bound(end, is_end=True)
    sessions_list = []
    claude_files_scanned = 0
    vibe_discovery = {
        "sessions": [],
        "files_scanned": 0,
        "listing_files_scanned": 0,
        "stale_fallbacks": 0,
        "skipped_session_ids": [],
        "skipped_child_session_ids": [],
        "child_sessions_included": 0,
        "double_counting_uncertain": False,
        "warnings": [],
    }

    if source in ("claude", "all"):
        base = Path(DATA_DIR)
        if base.exists():
            for d in base.iterdir():
                if not d.is_dir():
                    continue
                folder = d.name
                if selected and folder not in selected:
                    continue
                jsonl_files = list(d.rglob("*.jsonl"))
                cwd = _read_cwd_from_jsonl(jsonl_files)
                display_name = friendly_name(cwd, folder)
                for f in jsonl_files:
                    claude_files_scanned += 1
                    session = parse_session(str(f))
                    if not session or not _session_in_range(session, norm_start, norm_end):
                        continue
                    session["source"] = "claude"
                    session["api_calls_available"] = True
                    session["api_calls_complete"] = True
                    session["api_calls_completeness"] = "complete"
                    session["project"] = display_name
                    session["project_folder"] = folder
                    try:
                        session["filepath"] = str(Path(session["filepath"]).relative_to(base))
                    except ValueError:
                        pass
                    sessions_list.append(session)

    if source in ("vibe", "all") and (
        not selected or any(re.fullmatch(r"vibe-[0-9a-f]{64}", key) for key in selected)
    ):
        def matches_vibe(cwd, first_ts):
            if selected and cwd and vibe_project_key(cwd) not in selected:
                return False
            return _session_in_range({"first_ts": first_ts}, norm_start, norm_end)

        filtered = selected or norm_start or norm_end
        vibe_discovery = discover_vibe_sessions(
            VIBE_DATA_DIR, friendly_name, matches=matches_vibe if filtered else None,
        )
        sessions_list.extend(vibe_discovery["sessions"])

    sessions_list.sort(key=_session_sort_key, reverse=True)
    total_models = defaultdict(int)
    model_sessions = defaultdict(int)
    for session in sessions_list:
        if session["source"] == "claude":
            for model, count in session["models"].items():
                total_models[model] += count
        for model in session["models"] or ("unknown",):
            model_sessions[model] += 1

    total_input = sum(session["input_tokens"] for session in sessions_list)
    total_output = sum(session["output_tokens"] for session in sessions_list)
    total_cache_read = sum(session["cache_read_tokens"] for session in sessions_list)
    total_cache_create = sum(session["cache_create_tokens"] for session in sessions_list)
    total_cost = sum(
        session["cost"] for session in sessions_list if session["cost"] is not None
    )
    unpriced_sessions = sum(
        session["cost"] is None for session in sessions_list
    )
    # Numeric cost is a priced-session subtotal; completeness is separate.
    cost_available = not sessions_list or unpriced_sessions < len(sessions_list)
    claude_api_calls = sum(total_models.values())
    vibe_sessions = [s for s in sessions_list if s["source"] == "vibe"]
    claude_sessions = [s for s in sessions_list if s["source"] == "claude"]
    provisional = sum(s["usage_provisional"] for s in vibe_sessions)
    fallback_costs = [s["cost"] for s in vibe_sessions if s["pricing_fallback"]]
    skipped_child_ids = vibe_discovery["skipped_child_session_ids"]
    skipped_ids = vibe_discovery["skipped_session_ids"]
    double_counting_uncertain = vibe_discovery["double_counting_uncertain"]
    discovery_incomplete = bool(
        skipped_ids
        or skipped_child_ids
        or double_counting_uncertain
        or vibe_discovery["stale_fallbacks"]
        or vibe_discovery.get("root_error", False)
    )

    # Availability describes included sessions; completeness also covers discovery gaps.
    api_calls_available = bool(sessions_list) and all(
        session.get("api_calls_available", False) for session in sessions_list
    )
    api_calls_total = sum(
        session["api_calls"] for session in sessions_list
        if session["api_calls"] is not None
    )
    if sessions_list:
        api_calls_value = api_calls_total if api_calls_available else None
    else:
        api_calls_value = 0 if source == "claude" else None
    api_calls_complete = api_calls_available and not discovery_incomplete
    pricing_complete = unpriced_sessions == 0 and not discovery_incomplete
    stats_complete = pricing_complete and api_calls_complete and not provisional
    if not api_calls_available:
        api_calls_completeness = "unavailable"
    elif not api_calls_complete:
        api_calls_completeness = "partial"
    else:
        api_calls_completeness = "complete"
    if not cost_available:
        pricing_status = "incomplete"
    elif not pricing_complete:
        pricing_status = "partial"
    elif provisional:
        pricing_status = "provisional"
    elif fallback_costs:
        pricing_status = "estimated"
    else:
        pricing_status = "complete"

    included_sources = {session["source"] for session in sessions_list}
    pricing_sources = [
        url
        for source_name, url in (
            ("claude", CLAUDE_PRICING_SOURCE),
            ("vibe", VIBE_PRICING_SOURCE),
        )
        if source_name in included_sources
    ]
    pricing_source = pricing_sources[0] if len(pricing_sources) == 1 else None
    raw_totals_complete = (
        bool(vibe_sessions)
        and len(vibe_sessions) == len(sessions_list)
        and not discovery_incomplete
        and not provisional
    )

    return {
        "api_calls": api_calls_value,
        "api_calls_available": api_calls_available,
        "api_calls_complete": api_calls_complete,
        "api_calls_completeness": api_calls_completeness,
        "claude_api_calls": claude_api_calls,
        "sessions": len(sessions_list),
        "claude_sessions": len(claude_sessions),
        "vibe_sessions": len(vibe_sessions),
        "input_tokens": total_input,
        "output_tokens": total_output,
        "cache_read_tokens": total_cache_read,
        "cache_create_tokens": total_cache_create,
        "reported_input_tokens": sum(s["reported_input_tokens"] for s in vibe_sessions),
        "cached_input_tokens": sum(s["cached_input_tokens"] for s in vibe_sessions),
        "total_tokens": sum(s["total_tokens"] for s in vibe_sessions),
        "raw_token_totals_available": bool(vibe_sessions),
        "raw_token_totals_complete": raw_totals_complete,
        "raw_token_totals_scope": "vibe_only",
        "models": dict(total_models),
        "model_sessions": dict(model_sessions),
        "model_call_counts_available": api_calls_available,
        "files_scanned": (
            claude_files_scanned + vibe_discovery["files_scanned"]
            + vibe_discovery["listing_files_scanned"]
        ),
        "vibe_listing_files_scanned": vibe_discovery["listing_files_scanned"],
        "vibe_stale_fallbacks": vibe_discovery["stale_fallbacks"],
        "vibe_updating_sessions": provisional,
        "usage_provisional": bool(provisional),
        "pricing_estimated": bool(fallback_costs),
        "vibe_cache_clamped_sessions": sum(s["cache_clamped"] for s in vibe_sessions),
        "pricing_fallback_sessions": len(fallback_costs),
        "pricing_fallback_cost": round(sum(fallback_costs), 2),
        "claude_files_scanned": claude_files_scanned,
        "vibe_meta_files_scanned": vibe_discovery["files_scanned"],
        "cost": round(total_cost, 2) if cost_available else None,
        "cost_available": cost_available,
        "pricing_available": cost_available,
        "pricing_complete": pricing_complete,
        "pricing_status": pricing_status,
        "pricing_source": pricing_source,
        "pricing_sources": pricing_sources,
        "unpriced_sessions": unpriced_sessions,
        "unpriced_models": sorted({
            s.get("model") or "unknown" for s in sessions_list if s["cost"] is None
        }),
        "skipped_sessions": len(skipped_ids),
        "skipped_session_ids": skipped_ids,
        "skipped_child_sessions": len(skipped_child_ids),
        "skipped_child_session_ids": skipped_child_ids,
        "child_sessions_included": vibe_discovery["child_sessions_included"],
        "double_counting_uncertain": double_counting_uncertain,
        "stats_complete": stats_complete,
        "warnings": vibe_discovery["warnings"],
        "source": source,
        "sessions_list": sessions_list,
    }


def _resolve_jsonl(base: Path, fp: str) -> Path:
    """Resolve a relative path to a JSONL file under base, with traversal protection."""
    resolved = (base / fp).resolve()
    if not resolved.is_relative_to(base):
        raise HTTPException(status_code=400, detail=f"Invalid path: {fp}")
    if not resolved.is_file() or resolved.suffix != ".jsonl":
        raise HTTPException(status_code=404, detail=f"File not found: {fp}")
    return resolved


def _resolve_vibe_file(base: Path, fp: str) -> Path:
    resolved = (base / fp).resolve()
    if not resolved.is_relative_to(base):
        raise HTTPException(status_code=400, detail=f"Invalid path: {fp}")
    if not resolved.is_file() or resolved.suffix not in (".json", ".jsonl"):
        raise HTTPException(status_code=404, detail=f"File not found: {fp}")
    return resolved


@app.get("/api/session/events")
def get_session_events(
    file: str = Query(..., description="File path relative to the selected data root"),
    after: int = Query(0, description="Return events after this line number"),
    limit: int = Query(500, description="Max events to return per request"),
    source: Literal["claude", "vibe"] = "claude",
):
    base = Path(DATA_DIR if source == "claude" else VIBE_DATA_DIR).resolve()
    if source == "vibe":
        _resolve_vibe_file(base, file)
        raise HTTPException(
            status_code=501,
            detail=(
                "Unsupported Vibe session events: journals are chunked recovery "
                "records without a reliable Claude-compatible event normalization"
            ),
        )
    filepath = _resolve_jsonl(base, file)

    try:
        with open(filepath) as f:
            total = 0
            events = []
            for line in f:
                total += 1
                if total <= after:
                    continue
                if len(events) >= limit:
                    total -= 1  # cursor = last processed line
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    events.append({"type": "error", "message": {"content": line}})
    except (PermissionError, OSError):
        raise HTTPException(status_code=500, detail="Failed to read session file")

    return {"events": events, "total": total}


CREDENTIALS_PATH = os.environ.get(
    "LAIN_CREDENTIALS",
    os.path.expanduser("~/.claude/.credentials.json"),
)


@app.get("/api/analyze/status")
def analyze_status():
    if Path(CREDENTIALS_PATH).is_file():
        return {"available": True}
    return {"available": False, "reason": "Claude credentials not found"}


class AnalyzeRequest(BaseModel):
    filepaths: list[str]
    source: Literal["claude"] = "claude"


@app.post("/api/analyze")
async def analyze_sessions(req: AnalyzeRequest):
    if len(req.filepaths) > 20:
        raise HTTPException(status_code=400, detail="Maximum 20 sessions")
    if not req.filepaths:
        raise HTTPException(status_code=400, detail="No sessions selected")

    base = Path(DATA_DIR).resolve()
    vibe_base = Path(VIBE_DATA_DIR).resolve()
    if base.is_relative_to(vibe_base) or vibe_base.is_relative_to(base):
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid analysis configuration: Claude and Vibe data roots overlap; "
                "configure disjoint LAIN_DATA_DIR and LAIN_VIBE_DATA_DIR roots"
            ),
        )
    paths: list[Path] = []
    for fp in req.filepaths:
        path = _resolve_jsonl(base, fp)
        if path.is_relative_to(vibe_base):
            raise HTTPException(status_code=400, detail="Vibe sessions cannot be analyzed")
        paths.append(path)

    async def stream():
        try:
            parsed = await asyncio.to_thread(parse_all, paths)
            patterns = await asyncio.to_thread(run_patterns, paths, _parsed=parsed)
            stats = await asyncio.to_thread(run_stats, paths, _parsed=parsed)
            prompt = build_analysis_prompt(patterns, stats)

            try:
                from claude_agent_sdk import query, ClaudeAgentOptions, ResultMessage
                from claude_agent_sdk.types import StreamEvent

                async for msg in query(
                    prompt=prompt,
                    options=ClaudeAgentOptions(
                        permission_mode="bypassPermissions",
                        max_turns=1,
                        disallowed_tools=["Bash", "Write", "Edit", "Read", "Glob", "Grep"],
                        include_partial_messages=True,
                    ),
                ):
                    if isinstance(msg, StreamEvent):
                        event = msg.event
                        if event.get("type") == "content_block_delta":
                            delta = event.get("delta", {})
                            if delta.get("type") == "text_delta":
                                text = delta.get("text", "")
                                yield f"event: token\ndata: {json.dumps(text)}\n\n"
                    elif isinstance(msg, ResultMessage):
                        yield "event: done\ndata: {}\n\n"

            except ImportError as exc:
                yield f"event: token\ndata: {json.dumps(f'[claude-agent-sdk not available: {exc}]\\n\\n')}\n\n"
                yield f"event: token\ndata: {json.dumps(prompt)}\n\n"
                yield "event: done\ndata: {}\n\n"

        except Exception as e:
            logging.exception("Analyze stream error")
            yield f"event: error\ndata: {json.dumps({'message': 'Analysis failed'})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


app.mount("/static", StaticFiles(directory="static"), name="static")


@app.get("/")
def root():
    return FileResponse("static/index.html")
