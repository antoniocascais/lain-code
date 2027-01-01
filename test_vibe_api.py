"""API contract tests for combined Claude and Vibe analytics."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as app_module
from vibe_sessions import vibe_project_key


def write_vibe(
    root: Path,
    directory_name: str = "vibe-session-1",
    *,
    cwd: str = "/home/user/git/ac/vibe-demo",
    model: str = "mistral-5-0-flash",
    input_tokens: int = 1_000,
    cached_input_tokens: int = 250,
    output_tokens: int = 500,
) -> Path:
    directory = root / directory_name
    directory.mkdir(parents=True, exist_ok=True)
    meta = {
        "session_id": directory_name,
        "title": "Vibe API session",
        "start_time": "2026-01-15T09:00:00+00:00",
        "end_time": "2026-01-15T10:00:00+00:00",
        "environment": {"working_directory": cwd},
        "origin_directory": cwd,
        "config": {"active_model": model, "model_name": model},
        "token_usage": {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
    }
    path = directory / "meta.json"
    path.write_text(json.dumps(meta))
    journal = directory / "journal"
    journal.mkdir(exist_ok=True)
    (journal / "0000000000000001.jsonl").write_text("not a Claude event\n")
    return path


def write_claude(root: Path) -> Path:
    project = root / "claude-project"
    project.mkdir(parents=True)
    path = project / "claude.jsonl"
    records = [
        {
            "type": "user",
            "cwd": "/home/user/git/ac/claude-demo",
            "timestamp": "2026-01-15T08:00:00Z",
            "sessionId": "claude-session-1",
            "message": {"content": "hello"},
        },
        {
            "type": "assistant",
            "timestamp": "2026-01-15T08:01:00Z",
            "sessionId": "claude-session-1",
            "message": {
                "model": "claude-sonnet-4",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


@pytest.fixture
def api_env(tmp_path):
    claude_root = tmp_path / "claude"
    vibe_root = tmp_path / "vibe"
    claude_root.mkdir()
    vibe_root.mkdir()
    write_claude(claude_root)
    write_vibe(vibe_root)
    old_dirs = app_module.DATA_DIR, app_module.VIBE_DATA_DIR
    app_module.DATA_DIR = str(claude_root)
    app_module.VIBE_DATA_DIR = str(vibe_root)
    with TestClient(app_module.app) as client:
        yield SimpleNamespace(
            client=client,
            claude_root=claude_root,
            vibe_root=vibe_root,
            tmp_path=tmp_path,
        )
    app_module.DATA_DIR, app_module.VIBE_DATA_DIR = old_dirs


def test_default_source_preserves_claude_api(api_env):
    projects = api_env.client.get("/api/projects")
    stats = api_env.client.get("/api/stats")

    assert projects.status_code == 200
    assert set(projects.json()) == {"claude-project"}
    assert projects.json()["claude-project"]["source"] == "claude"
    assert stats.status_code == 200
    data = stats.json()
    assert data["source"] == "claude"
    assert data["sessions"] == 1
    assert data["api_calls"] == 1
    assert data["input_tokens"] == 100
    assert data["sessions_list"][0]["source"] == "claude"
    assert data["vibe_sessions"] == 0


def test_source_all_with_claude_only_data_preserves_call_availability(api_env):
    empty_vibe = api_env.tmp_path / "empty-vibe"
    empty_vibe.mkdir()
    app_module.VIBE_DATA_DIR = str(empty_vibe)

    data = api_env.client.get("/api/stats", params={"source": "all"}).json()

    assert data["sessions"] == 1
    assert data["claude_sessions"] == 1
    assert data["vibe_sessions"] == 0
    assert data["api_calls"] == 1
    assert data["api_calls_available"] is True
    assert data["api_calls_complete"] is True
    assert data["api_calls_completeness"] == "complete"
    assert data["model_call_counts_available"] is True
    assert data["pricing_source"] == app_module.CLAUDE_PRICING_SOURCE
    assert data["pricing_sources"] == [app_module.CLAUDE_PRICING_SOURCE]
    assert data["pricing_complete"] is True
    assert data["stats_complete"] is True


def test_vibe_projects_use_stable_prefixed_hash_and_friendly_name(api_env):
    write_vibe(api_env.vibe_root, "vibe-session-2")
    write_vibe(
        api_env.vibe_root,
        "vibe-session-other-project",
        cwd="/home/user/git/ac/other",
    )

    response = api_env.client.get("/api/projects", params={"source": "vibe"})
    data = response.json()
    expected_key = vibe_project_key("/home/user/git/ac/vibe-demo")

    assert response.status_code == 200
    assert expected_key in data
    assert data[expected_key]["name"] == "vibe-demo"
    assert data[expected_key]["sessions"] == 2
    assert data[expected_key]["source"] == "vibe"
    assert all(key.startswith("vibe-") for key in data)
    assert len(data) == 2


def test_source_all_merges_and_source_filters_isolate_sessions(api_env):
    all_stats = api_env.client.get("/api/stats", params={"source": "all"}).json()
    vibe_stats = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    claude_stats = api_env.client.get("/api/stats", params={"source": "claude"}).json()

    assert all_stats["sessions"] == 2
    assert {s["source"] for s in all_stats["sessions_list"]} == {"claude", "vibe"}
    assert all_stats["api_calls"] is None
    assert all_stats["api_calls_available"] is False
    assert all_stats["api_calls_complete"] is False
    assert all_stats["claude_api_calls"] == 1
    assert vibe_stats["sessions"] == 1
    assert vibe_stats["sessions_list"][0]["source"] == "vibe"
    assert claude_stats["sessions"] == 1
    assert claude_stats["sessions_list"][0]["source"] == "claude"

    vibe_key = vibe_project_key("/home/user/git/ac/vibe-demo")
    filtered = api_env.client.get(
        "/api/stats", params={"source": "all", "projects": vibe_key}
    ).json()
    assert filtered["sessions"] == 1
    assert filtered["sessions_list"][0]["source"] == "vibe"
    filtered = api_env.client.get(
        "/api/stats", params={"source": "all", "projects": "claude-project"}
    ).json()
    assert filtered["sessions"] == 1
    assert filtered["sessions_list"][0]["source"] == "claude"


def test_pricing_attribution_matches_included_sources(api_env):
    vibe = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    mixed = api_env.client.get("/api/stats", params={"source": "all"}).json()

    assert vibe["pricing_source"] == app_module.VIBE_PRICING_SOURCE
    assert vibe["pricing_sources"] == [app_module.VIBE_PRICING_SOURCE]
    assert mixed["pricing_source"] is None
    assert mixed["pricing_sources"] == [
        app_module.CLAUDE_PRICING_SOURCE,
        app_module.VIBE_PRICING_SOURCE,
    ]


def test_vibe_stats_expose_normalized_and_raw_tokens_and_price(api_env):
    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    session = data["sessions_list"][0]

    assert data["input_tokens"] == 750
    assert data["output_tokens"] == 500
    assert data["cache_read_tokens"] == 250
    assert data["cache_create_tokens"] == 0
    assert data["reported_input_tokens"] == 1_000
    assert data["cached_input_tokens"] == 250
    assert data["total_tokens"] == 1_500
    assert session["input_tokens"] == 750
    assert session["reported_input_tokens"] == 1_000
    assert session["cached_input_tokens"] == 250
    assert session["total_tokens"] == 1_500
    assert session["cost"] == pytest.approx(0.00046375)
    assert session["pricing_available"] is True
    assert session["api_calls"] is None
    assert session["filepath"] == "vibe-session-1/meta.json"
    assert data["vibe_meta_files_scanned"] == 1
    assert data["files_scanned"] == 1


def test_mixed_priced_and_unpriced_sessions_return_priced_subtotal(api_env):
    root = api_env.tmp_path / "mixed-vibe"
    root.mkdir()
    write_vibe(
        root,
        "glm-observed",
        model="zai-glm-5-3",
        input_tokens=83_623,
        cached_input_tokens=73_024,
        output_tokens=4_273,
    )
    write_vibe(root, "unknown-model", model="mistral-unknown")
    app_module.VIBE_DATA_DIR = str(root)

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    observed = next(s for s in data["sessions_list"] if s["session_id"] == "glm-observed")
    unknown = next(s for s in data["sessions_list"] if s["session_id"] == "unknown-model")

    assert observed["input_tokens"] == 10_599
    assert observed["reported_input_tokens"] == 83_623
    assert observed["cached_input_tokens"] == 73_024
    assert observed["output_tokens"] == 4_273
    assert observed["cost"] == pytest.approx(0.04386316)
    assert unknown["cost"] is None
    assert unknown["pricing_available"] is False
    assert unknown["pricing_status"] == "unknown_model"
    assert data["cost"] == pytest.approx(0.04)
    assert data["cost_available"] is True
    assert data["pricing_available"] is True
    assert data["pricing_complete"] is False
    assert data["pricing_status"] == "partial"
    assert data["unpriced_sessions"] == 1
    assert data["unpriced_models"] == ["mistral-unknown"]
    assert data["stats_complete"] is False
    assert data["api_calls"] is None


def test_all_unpriced_nonempty_selection_returns_null_cost(api_env):
    root = api_env.tmp_path / "all-unpriced-vibe"
    root.mkdir()
    write_vibe(root, "unknown-one", model="mistral-unknown")
    write_vibe(root, "unknown-two", model="another-unknown")
    app_module.VIBE_DATA_DIR = str(root)

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    assert data["sessions"] == 2
    assert all(s["cost"] is None for s in data["sessions_list"])
    assert data["cost"] is None
    assert data["cost_available"] is False
    assert data["pricing_available"] is False
    assert data["pricing_complete"] is False
    assert data["pricing_status"] == "incomplete"
    assert data["unpriced_sessions"] == 2
    assert data["stats_complete"] is False


def test_glm_flash_session_uses_new_global_price(api_env):
    root = api_env.tmp_path / "glm-flash-vibe"
    root.mkdir()
    write_vibe(
        root,
        "glm-flash",
        model="zai-glm-5-3-flash",
        input_tokens=1_000_000,
        cached_input_tokens=200_000,
        output_tokens=100_000,
    )
    app_module.VIBE_DATA_DIR = str(root)

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    session = data["sessions_list"][0]
    assert session["model"] == "zai-glm-5-3-flash"
    assert session["cost"] == pytest.approx(0.176)
    assert session["pricing_available"] is True
    assert data["cost"] == pytest.approx(0.18)
    assert data["cost_available"] is True
    assert data["pricing_complete"] is True
    assert data["pricing_status"] == "complete"
    assert data["unpriced_sessions"] == 0


def test_vibe_date_filters_use_meta_timestamps(api_env):
    included = api_env.client.get(
        "/api/stats",
        params={"source": "vibe", "start": "2026-01-15", "end": "2026-01-15"},
    ).json()
    excluded = api_env.client.get(
        "/api/stats", params={"source": "vibe", "start": "2026-01-16"}
    ).json()
    assert included["sessions"] == 1
    assert excluded["sessions"] == 0


def test_child_without_meta_is_reported_not_counted(api_env):
    for name in ("child-no-meta", "child-no-meta-2"):
        child = api_env.vibe_root / name
        (child / "journal").mkdir(parents=True)
        (child / "journal" / "large.jsonl").write_text('{"input_tokens": 999999}\n')

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    assert data["sessions"] == 1
    assert data["input_tokens"] == 750
    assert data["skipped_child_sessions"] == 2
    assert data["skipped_child_session_ids"] == ["child-no-meta", "child-no-meta-2"]
    assert data["double_counting_uncertain"] is True
    assert data["cost"] is not None
    assert data["cost_available"] is True
    assert data["pricing_available"] is True
    assert data["pricing_complete"] is False
    assert data["pricing_status"] == "partial"
    assert data["raw_token_totals_complete"] is False
    assert data["stats_complete"] is False
    assert len(data["warnings"]) == 1
    assert "Skipped 2 child sessions" in data["warnings"][0]
    assert "child-no-meta" not in data["warnings"][0]


def test_included_child_overlap_makes_complete_flags_false(api_env):
    write_vibe(api_env.vibe_root, "child-independent")

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    assert data["sessions"] == 2
    assert data["skipped_child_sessions"] == 0
    assert data["child_sessions_included"] == 1
    assert data["double_counting_uncertain"] is True
    assert data["cost_available"] is True
    assert data["pricing_complete"] is False
    assert data["stats_complete"] is False
    assert len(data["warnings"]) == 1
    assert "Included 1 child session" in data["warnings"][0]


def test_events_default_to_claude_and_vibe_is_explicitly_unsupported(api_env):
    claude = api_env.client.get(
        "/api/session/events", params={"file": "claude-project/claude.jsonl"}
    )
    vibe = api_env.client.get(
        "/api/session/events",
        params={"source": "vibe", "file": "vibe-session-1/meta.json"},
    )

    assert claude.status_code == 200
    assert len(claude.json()["events"]) == 2
    assert vibe.status_code == 501
    assert "unsupported" in vibe.json()["detail"].lower()
    assert "normalization" in vibe.json()["detail"].lower()


def test_events_enforce_selected_root_and_traversal_protection(api_env):
    outside = api_env.tmp_path / "outside.jsonl"
    outside.write_text("{}\n")
    link = api_env.vibe_root / "linked.jsonl"
    link.symlink_to(outside)

    vibe_traversal = api_env.client.get(
        "/api/session/events",
        params={"source": "vibe", "file": "../claude/claude-project/claude.jsonl"},
    )
    claude_traversal = api_env.client.get(
        "/api/session/events",
        params={"source": "claude", "file": "../vibe/vibe-session-1/meta.json"},
    )
    symlink = api_env.client.get(
        "/api/session/events", params={"source": "vibe", "file": "linked.jsonl"}
    )
    absolute = api_env.client.get(
        "/api/session/events", params={"source": "vibe", "file": str(outside)}
    )

    assert vibe_traversal.status_code == 400
    assert claude_traversal.status_code == 400
    assert symlink.status_code == 400
    assert absolute.status_code == 400


def test_invalid_source_values_are_rejected(api_env):
    assert api_env.client.get("/api/stats", params={"source": "other"}).status_code == 422
    assert api_env.client.get("/api/projects", params={"source": "other"}).status_code == 422
    assert api_env.client.get(
        "/api/session/events",
        params={"source": "all", "file": "claude-project/claude.jsonl"},
    ).status_code == 422


def test_empty_claude_root_preserves_zero_with_honest_availability(api_env):
    empty_claude = api_env.tmp_path / "empty-claude"
    empty_vibe = api_env.tmp_path / "empty-vibe-for-claude"
    empty_claude.mkdir()
    empty_vibe.mkdir()
    app_module.DATA_DIR = str(empty_claude)
    app_module.VIBE_DATA_DIR = str(empty_vibe)

    data = api_env.client.get("/api/stats").json()
    assert data["sessions"] == 0
    assert data["cost"] == 0
    assert data["cost_available"] is True
    assert data["pricing_complete"] is True
    assert data["pricing_status"] == "complete"
    assert data["api_calls"] == 0
    assert data["api_calls_available"] is False
    assert data["api_calls_complete"] is False
    assert data["api_calls_completeness"] == "unavailable"
    assert data["model_call_counts_available"] is False
    assert data["stats_complete"] is False


def test_empty_vibe_root_has_no_call_availability(api_env):
    empty_claude = api_env.tmp_path / "empty-claude-for-vibe"
    empty_vibe = api_env.tmp_path / "empty-vibe"
    empty_claude.mkdir()
    empty_vibe.mkdir()
    app_module.DATA_DIR = str(empty_claude)
    app_module.VIBE_DATA_DIR = str(empty_vibe)

    data = api_env.client.get("/api/stats", params={"source": "vibe"}).json()
    assert data["sessions"] == 0
    assert data["cost"] == 0
    assert data["cost_available"] is True
    assert data["pricing_complete"] is True
    assert data["pricing_status"] == "complete"
    assert data["api_calls"] is None
    assert data["api_calls_available"] is False
    assert data["api_calls_complete"] is False
    assert data["api_calls_completeness"] == "unavailable"
    assert data["model_call_counts_available"] is False
    assert data["stats_complete"] is False


def test_analyze_rejects_vibe_before_any_processing(api_env, monkeypatch):
    def fail_if_called(*args, **kwargs):
        raise AssertionError("Vibe data must not reach Claude analysis")

    monkeypatch.setattr(app_module, "parse_all", fail_if_called)
    response = api_env.client.post(
        "/api/analyze",
        json={"source": "vibe", "filepaths": ["vibe-session-1/meta.json"]},
    )
    assert response.status_code == 422


def test_analyze_rejects_vibe_even_when_roots_overlap(api_env, monkeypatch):
    app_module.DATA_DIR = str(api_env.tmp_path)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Vibe data must not reach Claude analysis")

    monkeypatch.setattr(app_module, "parse_all", fail_if_called)
    response = api_env.client.post(
        "/api/analyze",
        json={
            "source": "claude",
            "filepaths": ["vibe/vibe-session-1/journal/0000000000000001.jsonl"],
        },
    )
    assert response.status_code == 400
    assert "Vibe" in response.json()["detail"]


def test_docker_has_both_read_only_roots_and_vibe_module():
    root = Path(__file__).parent
    compose = (root / "docker-compose.yml").read_text()
    dockerfile = (root / "Dockerfile").read_text()

    assert "LAIN_DATA_DIR=/data" in compose
    assert "LAIN_VIBE_DATA_DIR=/vibe-data" in compose
    assert ":/data:ro" in compose
    assert ":/vibe-data:ro" in compose
    assert "~/.vibe/logs/session/unified" in compose
    assert "vibe_sessions.py" in dockerfile


def test_filtered_discovery_uses_child_listing_only_for_scope(api_env):
    cwd = "/home/user/git/ac/vibe-demo"
    write_vibe(api_env.vibe_root, "child-independent", cwd="/other")
    for name, created, project in (
        ("child-match", 1768435200000, cwd),
        ("child-earlier", 1768435199999, cwd),
        ("child-other", 1768435200000, "/other"),
    ):
        child = api_env.vibe_root / name
        child.mkdir()
        (child / "listing-summary.json").write_text(json.dumps({"entry": {
            "session": {"id": name, "createdAt": created, "tokenUsage": {"inputTokens": 999999}},
            "metadata": {"cwd": project},
        }}))

    params = {"source": "all", "projects": vibe_project_key(cwd), "start": "2026-01-15"}
    data = api_env.client.get("/api/stats", params=params).json()
    assert data["skipped_child_session_ids"] == ["child-match"]
    assert data["child_sessions_included"] == 0
    assert data["input_tokens"] == 750
    assert data["pricing_complete"] is False

    params["start"] = "2026-01-16"
    data = api_env.client.get("/api/stats", params=params).json()
    assert data["warnings"] == []
    assert data["pricing_complete"] is True


def test_unknown_child_scope_is_conservative_only_for_vibe(api_env):
    child = api_env.vibe_root / "child-unknown"
    child.mkdir()
    (child / "listing-summary.json").write_text("invalid")
    params = {"source": "all", "start": "2026-01-15"}
    data = api_env.client.get("/api/stats", params=params).json()
    assert data["skipped_child_sessions"] == 1
    params["projects"] = "claude-project"
    data = api_env.client.get("/api/stats", params=params).json()
    assert data["warnings"] == []
    assert data["stats_complete"] is True


def write_listing(directory, *, parent=None):
    import hashlib

    directory.mkdir(exist_ok=True)
    name = directory.name
    pointer = json.dumps({"snapshot_sequence": 7, "session_id": name}).encode()
    (directory / "CURRENT").write_bytes(pointer + b"\n")
    journal = directory / "journal" / "0000000000000008.jsonl"
    journal.parent.mkdir(exist_ok=True)
    journal.write_bytes(b"not session data")
    entry = {
        "session_id": name,
        "key": {
            "current_sha256": hashlib.sha256(pointer).hexdigest(),
            "journal_path": "journal/" + journal.name,
            "journal_size": journal.stat().st_size,
            "journal_mtime_ns": str(journal.stat().st_mtime_ns),
        },
        "identity": {
            "kind": "subagent" if parent else "root", "session_id": name,
            "parent_session_id": parent, "root_session_id": parent or name,
        },
        "metadata": {"cwd": "/home/user/git/ac/vibe-demo", "active_model": None},
        "session": {
            "id": name, "parentSessionId": parent, "rootSessionId": parent or name,
            "createdAt": 1768435200000,
            "tokenUsage": {
                "inputTokens": 2000000, "outputTokens": 300000,
                "cachedInputTokens": 1000000, "totalTokens": 2300000,
            },
        },
    }
    path = directory / "listing-summary.json"
    path.write_text(json.dumps({"summary_version": 1, "entry": entry}))
    return path


def test_listing_replaces_saved_usage_and_counts_subagent_once(api_env):
    root = api_env.vibe_root
    write_listing(root / "vibe-session-1")
    write_listing(root / "child-one", parent="vibe-session-1")
    params = {"source": "vibe", "start": "2026-01-15", "end": "2026-01-15"}
    data = api_env.client.get("/api/stats", params=params).json()
    assert data["sessions"] == 2
    assert data["child_sessions_included"] == 1
    assert data["input_tokens"] == 2000000
    assert data["cache_read_tokens"] == 2000000
    assert data["output_tokens"] == 600000
    assert data["total_tokens"] == 4600000
    assert data["raw_token_totals_complete"] is True
    assert data["double_counting_uncertain"] is False
    assert data["warnings"] == []
    assert data["unpriced_sessions"] == 0
    assert data["pricing_complete"] is True
    assert data["pricing_fallback_sessions"] == 1
    assert data["pricing_estimated"] is True
    assert data["pricing_status"] == "estimated"
    assert data["usage_provisional"] is False
    assert data["cost"] == 0.83
    assert data["api_calls"] is None
    assert data["model_sessions"] == {"mistral-5-0-flash": 1, "unknown": 1}
    child = next(s for s in data["sessions_list"] if s["child_session"])
    assert child["parent_session_id"] == "vibe-session-1"
    assert child["usage_source"] == "listing-summary.json"
    assert child["model"] is None
    assert child["pricing_fallback"] is True
    assert child["pricing_model"] == "mistral-5-0-flash"
    assert child["cost"] == pytest.approx(0.415)
    parent = next(s for s in data["sessions_list"] if not s["child_session"])
    assert parent["cost"] == pytest.approx(0.415)
    projects = api_env.client.get("/api/projects?source=vibe").json()
    assert projects[child["project_folder"]]["sessions"] == 2


@pytest.mark.parametrize("failure", ["digest", "size", "mtime", "path", "id", "usage", "invalid"])
def test_untrusted_listing_falls_back_to_saved_usage(api_env, failure):
    directory = api_env.vibe_root / "vibe-session-1"
    path = write_listing(directory)
    summary = json.loads(path.read_text())
    entry = summary["entry"]
    if failure == "digest":
        (directory / "CURRENT").write_text("{}")
    elif failure == "size":
        entry["key"]["journal_size"] += 1
    elif failure == "mtime":
        entry["key"]["journal_mtime_ns"] = "0"
    elif failure == "path":
        entry["key"]["journal_path"] = "../outside.jsonl"
    elif failure == "id":
        entry["identity"]["session_id"] = "other"
    elif failure == "usage":
        entry["session"]["tokenUsage"]["totalTokens"] = 1
    path.write_text("{" if failure == "invalid" else json.dumps(summary))
    data = api_env.client.get("/api/stats?source=vibe").json()
    assert data["total_tokens"] == 1500
    assert data["vibe_stale_fallbacks"] == 1
    assert data["raw_token_totals_complete"] is False
    assert data["sessions_list"][0]["usage_source"] == "meta.json"
    assert data["warnings"]


def test_stale_child_listing_is_skipped(api_env):
    directory = api_env.vibe_root / "child-old"
    write_listing(directory, parent="vibe-session-1")
    (directory / "journal" / "0000000000000008.jsonl").write_text("new data")
    data = api_env.client.get("/api/stats?source=vibe").json()
    assert data["skipped_child_sessions"] == 1
    assert data["total_tokens"] == 1500


@pytest.mark.parametrize("parent, model, priced, fallback", [
    ("vibe-session-1", None, True, True),
    ("absent", None, False, False),
    ("vibe-session-1", "mistral-5-0-nano", True, False),
    ("vibe-session-1", "unknown-model", False, False),
])
def test_subagent_pricing_with_root_outside_filter(api_env, parent, model, priced, fallback):
    path = write_listing(api_env.vibe_root / "child-one", parent=parent)
    summary = json.loads(path.read_text())
    summary["entry"]["metadata"]["active_model"] = model
    path.write_text(json.dumps(summary))
    data = api_env.client.get("/api/stats?source=vibe&end=2026-01-15T01:00").json()
    child, = data["sessions_list"]
    assert child["model"] == model
    assert child["pricing_fallback"] is fallback
    assert child["pricing_available"] is priced
    assert (data["cost"] is not None) is priced
    assert data["pricing_complete"] is priced


def test_growing_journal_is_provisional_then_expires(api_env, monkeypatch):
    directory = api_env.vibe_root / "vibe-session-1"
    write_listing(directory)
    journal = directory / "journal" / "0000000000000008.jsonl"
    with journal.open("ab") as handle:
        handle.write(b"more records")
    modified = journal.stat().st_mtime_ns
    monkeypatch.setattr("vibe_sessions.time.time_ns", lambda: modified + 500_000_000)
    data = api_env.client.get("/api/stats?source=vibe").json()
    assert data["vibe_updating_sessions"] == 1
    assert data["pricing_status"] == "provisional"
    assert data["usage_provisional"] is True
    assert data["pricing_estimated"] is False
    assert data["total_tokens"] == 2300000
    assert data["raw_token_totals_complete"] is False
    assert data["warnings"] == []
    monkeypatch.setattr("vibe_sessions.time.time_ns", lambda: modified + 6_000_000_000)
    data = api_env.client.get("/api/stats?source=vibe").json()
    assert data["vibe_updating_sessions"] == 0
    assert data["total_tokens"] == 1500
    assert data["vibe_stale_fallbacks"] == 1
    assert data["warnings"]


def test_cache_clamp_diagnostic_counts_only_selected_sessions(api_env):
    directory = api_env.vibe_root / "vibe-session-1"
    path = write_listing(directory)
    summary = json.loads(path.read_text())
    summary["entry"]["session"]["tokenUsage"]["cachedInputTokens"] = 2000001
    path.write_text(json.dumps(summary))
    write_vibe(api_env.vibe_root, "other", cached_input_tokens=1001)
    data = api_env.client.get("/api/stats?source=vibe").json()
    assert data["vibe_cache_clamped_sessions"] == 2
    assert data["input_tokens"] == 0
    assert all(s["cache_clamped"] for s in data["sessions_list"])
    excluded = api_env.client.get("/api/stats?source=vibe&start=2026-02-01").json()
    assert excluded["vibe_cache_clamped_sessions"] == 0


def test_listing_scope_survives_empty_or_invalid_metadata(api_env):
    directory = api_env.vibe_root / "vibe-session-1"
    write_listing(directory)
    meta = directory / "meta.json"
    meta.write_text(json.dumps({"cwd": None, "start_time": ""}))
    data = api_env.client.get("/api/stats?source=vibe&start=2026-01-15").json()
    session, = data["sessions_list"]
    assert session["date"] == "2026-01-15"
    assert session["project"] == "vibe-demo"

    meta.write_text("{")
    (directory / "CURRENT").write_text("{}")
    excluded = api_env.client.get("/api/stats?source=vibe&start=2026-01-16").json()
    assert excluded["warnings"] == []
    included = api_env.client.get("/api/stats?source=vibe&start=2026-01-15").json()
    assert included["skipped_sessions"] == 1
