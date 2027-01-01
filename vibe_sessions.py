"""Unified session ingestion and global Mistral pricing for Vibe sessions."""

from __future__ import annotations

import hashlib
import json
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


VIBE_PRICING_SOURCE = "https://docs.mistral.ai/inference/pricing"
# Global rates per 1M tokens: uncached input, cached input, output.
VIBE_MODEL_PRICING = {
    "mistral-5-0-flash": (0.21, 0.025, 0.6),
    "mistral-5-0-nano": (0.105, 0.0125, 0.3),
    "zai-glm-5-3": (1.4, 0.14, 4.4),
    "zai-glm-5-3-flash": (0.15, 0.03, 0.5),
}


class VibeMetaError(ValueError):
    """Raised when metadata cannot support reliable normalized statistics."""


def _text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _first_text(candidates: tuple[object, ...]) -> str | None:
    for candidate in candidates:
        value = _text(candidate)
        if value is not None:
            return value
    return None


def vibe_working_directory(meta: dict) -> str | None:
    environment = meta.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    return _first_text((
        environment.get("working_directory"),
        meta.get("working_directory"),
        meta.get("origin_directory"),
        meta.get("cwd"),
    ))


def vibe_model(meta: dict) -> str:
    config = meta.get("config")
    config = config if isinstance(config, dict) else {}
    return _first_text((
        config.get("model_name"),
        config.get("active_model"),
        meta.get("model"),
        meta.get("model_id"),
    )) or ""


def vibe_project_key(working_directory: str) -> str:
    digest = hashlib.sha256(working_directory.encode("utf-8")).hexdigest()
    return f"vibe-{digest}"


def estimate_vibe_cost(
    uncached_input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
    model: str,
) -> float | None:
    pricing = VIBE_MODEL_PRICING.get(model)
    if pricing is None:
        return None
    input_rate, cached_rate, output_rate = pricing
    return (
        uncached_input_tokens * input_rate
        + cached_input_tokens * cached_rate
        + output_tokens * output_rate
    ) / 1_000_000


def _token_usage(meta: dict) -> dict[str, int]:
    usage = meta.get("token_usage")
    if not isinstance(usage, dict):
        raise VibeMetaError("token_usage is missing")
    values: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "cached_input_tokens", "total_tokens"):
        value = usage.get(key, 0 if key == "cached_input_tokens" else None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise VibeMetaError(f"invalid {key}")
        values[key] = value
    if values["total_tokens"] != values["input_tokens"] + values["output_tokens"]:
        raise VibeMetaError("total_tokens does not match input plus output")
    return values


def parse_vibe_session(
    meta_path: str | Path,
    data_root: str | Path | None = None,
    name_formatter: Callable[[str | None, str], str] | None = None,
) -> dict:
    """Parse one meta.json without reading journals or other session files."""
    meta_path = Path(meta_path)
    root = Path(data_root) if data_root is not None else meta_path.parent.parent
    return _parse_meta(_read_meta(meta_path), meta_path, root, name_formatter)


def _read_meta(meta_path: Path) -> dict:
    try:
        with meta_path.open(encoding="utf-8") as handle:
            meta = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise VibeMetaError("unreadable or invalid meta.json") from exc
    if not isinstance(meta, dict):
        raise VibeMetaError("meta.json must contain an object")
    return meta


def _parse_meta(
    meta: dict, meta_path: Path, root: Path,
    name_formatter: Callable[[str | None, str], str] | None,
) -> dict:
    usage = _token_usage(meta)
    cwd = vibe_working_directory(meta)
    if cwd is None:
        raise VibeMetaError("working directory is missing")
    try:
        relative_path = meta_path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise VibeMetaError("meta.json is outside the Vibe data root") from exc

    reported_input = usage["input_tokens"]
    cached_input = min(usage["cached_input_tokens"], reported_input)
    output = usage["output_tokens"]
    uncached_input = reported_input - cached_input
    model = vibe_model(meta)
    cost = estimate_vibe_cost(uncached_input, output, cached_input, model)
    first_ts = _text(meta.get("start_time"))
    last_ts = _text(meta.get("end_time")) or first_ts
    session_id = _text(meta.get("session_id")) or meta_path.parent.name
    folder = vibe_project_key(cwd)
    formatter = name_formatter or (lambda value, fallback: value or fallback)
    is_child = meta_path.parent.name.startswith("child-")
    from_listing = meta_path.name == "listing-summary.json"

    return {
        "session_id": session_id,
        "usage_source": meta_path.name,
        "usage_provisional": False,
        "parent_session_id": _text(meta.get("parent_session_id")),
        "root_session_id": _text(meta.get("root_session_id")),
        "title": _text(meta.get("title")),
        "date": first_ts[:10] if first_ts else None,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "source": "vibe",
        "model": model or None,
        # Vibe metadata has no reliable per-model API-call count.
        "models": {model: None} if model else {},
        "api_calls": None,
        "api_calls_available": False,
        "api_calls_complete": False,
        "api_calls_completeness": "unavailable",
        "input_tokens": uncached_input,
        "output_tokens": output,
        "cache_read_tokens": cached_input,
        "cache_create_tokens": 0,
        "reported_input_tokens": reported_input,
        "cached_input_tokens": cached_input,
        "cache_clamped": usage["cached_input_tokens"] > reported_input,
        "total_tokens": usage["total_tokens"],
        "cost": cost,
        "pricing_model": model or None,
        "pricing_fallback": False,
        "pricing_available": cost is not None,
        "pricing_status": "priced" if cost is not None else "unknown_model",
        "pricing_source": VIBE_PRICING_SOURCE,
        "unpriced": cost is None,
        "filepath": relative_path.as_posix(),
        "project": formatter(cwd, folder),
        "project_folder": folder,
        "child_session": is_child,
        "double_counting_uncertain": is_child and not from_listing,
        "events_supported": False,
    }


def _listing_state(directory: Path, key: dict) -> str:
    # Vibe keys its cache by the CURRENT digest and the active journal's stat.
    pointer = directory / "CURRENT"
    if pointer.is_symlink() or not pointer.is_file():
        return "stale"
    raw = pointer.read_bytes()
    if hashlib.sha256(raw.strip()).hexdigest() != key["current_sha256"]:
        return "stale"
    current = json.loads(raw)
    if current["session_id"] != directory.name:
        return "stale"
    seq = current["snapshot_sequence"]
    if type(seq) is not int or seq < 0:
        return "stale"
    relative = f"journal/{seq + 1:016d}.jsonl"
    journal = directory / relative
    if key["journal_path"] != relative or journal.parent.is_symlink() or journal.is_symlink():
        return "stale"
    info = journal.lstat()
    size = key["journal_size"]
    mtime = key["journal_mtime_ns"]
    if not stat.S_ISREG(info.st_mode) or type(size) is not int or size < 0:
        return "stale"
    if not isinstance(mtime, str) or not mtime.isdecimal():
        return "stale"
    if info.st_size == size and info.st_mtime_ns == int(mtime):
        return "current"
    # Vibe defers running listings until a second of quiet. Only tolerate
    # recent growth of the same journal, never truncation or rotation.
    if (info.st_size > size and info.st_mtime_ns >= int(mtime)
            and 0 <= time.time_ns() - info.st_mtime_ns <= 5_000_000_000):
        return "updating"
    return "stale"


def _listing_metadata(directory: Path) -> dict:
    path = directory / "listing-summary.json"
    if path.is_symlink() or not path.is_file():
        return {}
    scope = {}
    try:
        summary = _read_meta(path)
        entry = summary["entry"]
        session = entry["session"]
        if session["id"] != directory.name:
            return {}
        created = session["createdAt"]
        if type(created) is not int:
            return {}
        scope = {
            "start_time": datetime.fromtimestamp(created / 1000, timezone.utc).isoformat(),
            "cwd": _text(entry["metadata"]["cwd"]),
        }
        # A stale cache can still locate a skipped child for date/project filtering.
        identity = entry["identity"]
        child = directory.name.startswith("child-")
        if (
            summary["summary_version"] != 1
            or entry["session_id"] != directory.name
            or identity["session_id"] != directory.name
            or identity["kind"] != ("subagent" if child else "root")
        ):
            return scope
        if child and (
            not _text(session["parentSessionId"]) or not _text(session["rootSessionId"])
            or identity["parent_session_id"] != session["parentSessionId"]
            or identity["root_session_id"] != session["rootSessionId"]
        ):
            return scope
        state = _listing_state(directory, entry["key"])
        if state == "stale":
            return scope
        usage = session["tokenUsage"]
        tokens = _token_usage({"token_usage": {
            "input_tokens": usage["inputTokens"],
            "output_tokens": usage["outputTokens"],
            "cached_input_tokens": usage.get("cachedInputTokens", 0),
            "total_tokens": usage["totalTokens"],
        }})
        return {
            **scope,
            "session_id": directory.name,
            "parent_session_id": session.get("parentSessionId"),
            "root_session_id": session.get("rootSessionId"),
            "title": _text(session.get("title")),
            "model": _text(entry["metadata"].get("active_model")),
            "token_usage": tokens,
            "usage_provisional": state == "updating",
        }
    except (OSError, ValueError, OverflowError, TypeError, KeyError):
        return scope


def discover_vibe_sessions(
    data_root: str | Path,
    name_formatter: Callable[[str | None, str], str] | None = None,
    *,
    matches: Callable[[str | None, str | None], bool] | None = None,
) -> dict:
    """Filter before accounting for skipped or overlapping sessions."""
    base = Path(data_root).resolve()
    result = {
        "sessions": [],
        "files_scanned": 0,
        "listing_files_scanned": 0,
        "stale_fallbacks": 0,
        "skipped_session_ids": [],
        "skipped_child_session_ids": [],
        "child_sessions_included": 0,
        "double_counting_uncertain": False,
        "root_error": False,
        "warnings": [],
    }
    try:
        directories = sorted(base.iterdir(), key=lambda path: path.name) if base.is_dir() else []
    except OSError:
        result["root_error"] = True
        result["warnings"].append("Vibe data root could not be read")
        return result

    root_models = {}
    for directory in directories:
        if directory.is_symlink() or not directory.is_dir():
            continue
        is_child = directory.name.startswith("child-")
        meta_path = directory / "meta.json"
        summary_path = directory / "listing-summary.json"
        meta = {}
        listing = {}
        meta_error = None
        try:
            has_listing = not summary_path.is_symlink() and summary_path.is_file()
            if has_listing:
                result["listing_files_scanned"] += 1
                listing = _listing_metadata(directory)
            if not meta_path.is_symlink() and meta_path.is_file():
                result["files_scanned"] += 1
                try:
                    meta = _read_meta(meta_path)
                except VibeMetaError as exc:
                    meta_error = exc
            elif not has_listing and not is_child:
                continue

            if "token_usage" in listing and meta.get("session_id") not in (None, directory.name):
                meta = {}
            # A selected child can belong to a root outside the date/project filter.
            if not is_child and meta.get("session_id", directory.name) == directory.name:
                root_models[directory.name] = vibe_model(meta) or vibe_model(listing)
            cwd = vibe_working_directory(meta) or vibe_working_directory(listing)
            start = _text(meta.get("start_time")) or listing.get("start_time")
            if matches and not matches(cwd, start):
                continue

            if "token_usage" in listing:
                # Usage is cumulative. Replace the saved measurement exactly once.
                combined = {
                    **listing, **meta, "token_usage": listing["token_usage"],
                    "cwd": cwd, "start_time": start,
                }
                session = _parse_meta(combined, summary_path, base, name_formatter)
                session["usage_provisional"] = listing["usage_provisional"]
                session["root_session_id"] = listing["root_session_id"]
                session["parent_session_id"] = listing["parent_session_id"]
            else:
                if meta_error:
                    raise meta_error
                session = _parse_meta(meta, meta_path, base, name_formatter)
                if has_listing:
                    result["stale_fallbacks"] += 1
        except (OSError, RuntimeError, VibeMetaError) as exc:
            if is_child:
                result["skipped_child_session_ids"].append(directory.name)
            else:
                result["skipped_session_ids"].append(directory.name)
                result["warnings"].append(f"Skipped {directory.name}: {exc}")
            continue

        if is_child:
            result["child_sessions_included"] += 1
        result["sessions"].append(session)

    for child in result["sessions"]:
        if not child["child_session"] or child["model"] or child["double_counting_uncertain"]:
            continue
        model = root_models.get(child["root_session_id"])
        if model not in VIBE_MODEL_PRICING:
            continue
        child.update(
            pricing_model=model, pricing_fallback=True, pricing_available=True,
            pricing_status="estimated", unpriced=False,
            cost=estimate_vibe_cost(
                child["input_tokens"], child["output_tokens"], child["cache_read_tokens"], model,
            ),
        )

    unverified = sum(s["double_counting_uncertain"] for s in result["sessions"])
    result["double_counting_uncertain"] = bool(result["skipped_child_session_ids"] or unverified)
    if result["stale_fallbacks"]:
        result["warnings"].append(
            f'Used saved meta.json usage for {result["stale_fallbacks"]} Vibe session(s) '
            'with an outdated or invalid listing. Totals may be incomplete.'
        )
    skipped_children = len(result["skipped_child_session_ids"])
    if skipped_children:
        noun = "session" if skipped_children == 1 else "sessions"
        result["warnings"].append(
            f"Skipped {skipped_children} child {noun} without valid usage metadata. "
            "Totals are incomplete."
        )
    if unverified:
        noun = "session" if unverified == 1 else "sessions"
        result["warnings"].append(
            f"Included {unverified} child {noun} from independent metadata; "
            "parent/child overlap is unverified"
        )
    return result
