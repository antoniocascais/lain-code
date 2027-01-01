"""Unit tests for meta-only Vibe normalization and Mistral pricing."""

import json
from pathlib import Path

import pytest

from app import friendly_name
from vibe_sessions import (
    VIBE_MODEL_PRICING,
    VibeMetaError,
    discover_vibe_sessions,
    estimate_vibe_cost,
    parse_vibe_session,
    vibe_project_key,
)


def make_meta(
    root: Path,
    session_id: str = "session-1",
    *,
    cwd: str = "/home/user/git/ac/demo",
    model: str = "mistral-5-0-flash",
    input_tokens: int = 1_000,
    cached_input_tokens: int = 250,
    output_tokens: int = 500,
    total_tokens: int | None = None,
) -> Path:
    directory = root / session_id
    directory.mkdir(parents=True, exist_ok=True)
    meta = {
        "session_id": session_id,
        "title": "A Vibe session",
        "start_time": "2026-01-15T09:00:00+00:00",
        "end_time": "2026-01-15T10:00:00+00:00",
        "environment": {"working_directory": cwd},
        "origin_directory": cwd,
        "config": {"active_model": model, "model_name": model},
        "token_usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_input_tokens,
            "total_tokens": (
                input_tokens + output_tokens if total_tokens is None else total_tokens
            ),
        },
    }
    path = directory / "meta.json"
    path.write_text(json.dumps(meta))
    return path


def test_meta_normalizes_cached_input_as_subset(tmp_path):
    meta_path = make_meta(tmp_path)
    session = parse_vibe_session(meta_path, tmp_path, friendly_name)

    assert session["source"] == "vibe"
    assert session["input_tokens"] == 750
    assert session["output_tokens"] == 500
    assert session["cache_read_tokens"] == 250
    assert session["cache_create_tokens"] == 0
    assert session["reported_input_tokens"] == 1_000
    assert session["cached_input_tokens"] == 250
    assert session["total_tokens"] == 1_500
    assert session["api_calls"] is None
    assert session["api_calls_available"] is False
    assert session["api_calls_complete"] is False
    assert session["filepath"] == "session-1/meta.json"
    assert session["project"] == "demo"
    assert session["project_folder"] == vibe_project_key("/home/user/git/ac/demo")
    assert session["models"] == {"mistral-5-0-flash": None}


def test_zero_and_fully_cached_input_boundaries(tmp_path):
    zero = parse_vibe_session(
        make_meta(tmp_path, "zero", cached_input_tokens=0), tmp_path, friendly_name
    )
    full = parse_vibe_session(
        make_meta(
            tmp_path,
            "full",
            input_tokens=1_000,
            cached_input_tokens=1_000,
            output_tokens=0,
        ),
        tmp_path,
        friendly_name,
    )

    assert zero["input_tokens"] == 1_000
    assert zero["cache_read_tokens"] == 0
    assert full["input_tokens"] == 0
    assert full["cache_read_tokens"] == 1_000
    assert full["total_tokens"] == 1_000


def test_flash_global_price_uses_uncached_and_cached_rates():
    cost = estimate_vibe_cost(750_000, 500_000, 250_000, "mistral-5-0-flash")
    assert cost == pytest.approx(0.46375)
    assert VIBE_MODEL_PRICING["mistral-5-0-flash"] == (0.21, 0.025, 0.6)


def test_nano_global_price_has_no_regional_multiplier():
    cost = estimate_vibe_cost(800_000, 100_000, 200_000, "mistral-5-0-nano")
    assert cost == pytest.approx(0.1165)
    assert cost != pytest.approx(0.1165 * 1.1)


def test_glm_5_3_global_rate_and_observed_usage_cost(tmp_path):
    assert VIBE_MODEL_PRICING["zai-glm-5-3"] == (1.4, 0.14, 4.4)
    meta_path = make_meta(
        tmp_path,
        "glm-observed",
        model="zai-glm-5-3",
        input_tokens=83_623,
        cached_input_tokens=73_024,
        output_tokens=4_273,
    )
    session = parse_vibe_session(meta_path, tmp_path, friendly_name)

    assert session["input_tokens"] == 10_599
    assert session["reported_input_tokens"] == 83_623
    assert session["cached_input_tokens"] == 73_024
    assert session["output_tokens"] == 4_273
    assert session["cost"] == pytest.approx(0.04386316)
    assert estimate_vibe_cost(10_599, 4_273, 73_024, "zai-glm-5-3") == pytest.approx(
        0.04386316
    )


def test_glm_5_3_flash_global_rate_and_cost():
    assert VIBE_MODEL_PRICING["zai-glm-5-3-flash"] == (0.15, 0.03, 0.5)
    cost = estimate_vibe_cost(800_000, 100_000, 200_000, "zai-glm-5-3-flash")
    assert cost == pytest.approx(0.176)


def test_unknown_model_never_uses_claude_fallback(tmp_path):
    assert estimate_vibe_cost(1_000_000, 0, 0, "mistral-unknown") is None
    session = parse_vibe_session(
        make_meta(tmp_path, model="mistral-unknown"), tmp_path, friendly_name
    )
    assert session["cost"] is None
    assert session["pricing_available"] is False
    assert session["pricing_status"] == "unknown_model"
    assert session["unpriced"] is True


def test_project_key_is_stable_and_working_directory_specific():
    first = vibe_project_key("/home/user/git/ac/one")
    assert first == vibe_project_key("/home/user/git/ac/one")
    assert first.startswith("vibe-")
    assert first != vibe_project_key("/home/user/git/ac/two")
    assert len(first) == len("vibe-") + 64


def test_origin_directory_and_model_name_are_supported_fallbacks(tmp_path):
    meta_path = make_meta(tmp_path)
    meta = json.loads(meta_path.read_text())
    del meta["environment"]
    del meta["config"]["active_model"]
    meta_path.write_text(json.dumps(meta))

    session = parse_vibe_session(meta_path, tmp_path, friendly_name)
    assert session["project"] == "demo"
    assert session["model"] == "mistral-5-0-flash"


@pytest.mark.parametrize(
    "usage, message",
    [
        ({"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": -1, "total_tokens": 15}, "cached"),
        ({"input_tokens": 10, "output_tokens": 5, "cached_input_tokens": 2, "total_tokens": 99}, "total"),
        ({"input_tokens": -1, "output_tokens": 5, "cached_input_tokens": 0, "total_tokens": 4}, "input"),
        ({"input_tokens": True, "output_tokens": 5, "cached_input_tokens": 0, "total_tokens": 5}, "input"),
    ],
)
def test_invalid_token_usage_is_rejected(tmp_path, usage, message):
    meta_path = make_meta(tmp_path)
    meta = json.loads(meta_path.read_text())
    meta["token_usage"] = usage
    meta_path.write_text(json.dumps(meta))

    with pytest.raises(VibeMetaError, match=message):
        parse_vibe_session(meta_path, tmp_path, friendly_name)


def test_discovery_skips_child_without_meta_and_does_not_read_journals(tmp_path, monkeypatch):
    make_meta(tmp_path, "parent")
    child = tmp_path / "child-no-meta"
    journal = child / "journal"
    journal.mkdir(parents=True)
    (journal / "large.jsonl").write_text('{"token_usage": {"input_tokens": 999999}}\n')
    original_open = Path.open

    def guarded_open(self, *args, **kwargs):
        if "journal" in self.parts:
            raise AssertionError("journal must not be read for stats")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    discovery = discover_vibe_sessions(tmp_path, friendly_name)

    assert len(discovery["sessions"]) == 1
    assert discovery["sessions"][0]["input_tokens"] == 750
    assert discovery["files_scanned"] == 1
    assert discovery["skipped_child_session_ids"] == ["child-no-meta"]
    assert discovery["double_counting_uncertain"] is True


def test_child_with_independent_meta_is_separate_and_flagged(tmp_path):
    make_meta(tmp_path, "parent", input_tokens=1_000, cached_input_tokens=100)
    make_meta(
        tmp_path,
        "child-independent",
        input_tokens=2_000,
        cached_input_tokens=500,
        output_tokens=250,
    )

    discovery = discover_vibe_sessions(tmp_path, friendly_name)
    parent = next(s for s in discovery["sessions"] if s["session_id"] == "parent")
    child = next(s for s in discovery["sessions"] if s["session_id"] == "child-independent")

    assert parent["input_tokens"] == 900
    assert child["input_tokens"] == 1_500
    assert child["child_session"] is True
    assert child["double_counting_uncertain"] is True
    assert discovery["child_sessions_included"] == 1
    assert discovery["double_counting_uncertain"] is True
    assert any("overlap is unverified" in warning for warning in discovery["warnings"])


def test_malformed_meta_is_reported_and_skipped(tmp_path):
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "meta.json").write_text("not json")
    make_meta(tmp_path, "valid")

    discovery = discover_vibe_sessions(tmp_path, friendly_name)
    assert [s["session_id"] for s in discovery["sessions"]] == ["valid"]
    assert discovery["skipped_session_ids"] == ["broken"]
    assert discovery["files_scanned"] == 2


@pytest.mark.parametrize("cached, expected", [(None, 0), (1500, 1000)])
def test_provider_name_and_cache_normalization(tmp_path, cached, expected):
    path = make_meta(tmp_path)
    meta = json.loads(path.read_text())
    meta["config"]["active_model"] = "local-alias"
    if cached is None:
        del meta["token_usage"]["cached_input_tokens"]
    else:
        meta["token_usage"]["cached_input_tokens"] = cached
    path.write_text(json.dumps(meta))
    session = parse_vibe_session(path)
    assert session["model"] == "mistral-5-0-flash"
    assert session["cache_read_tokens"] == expected
    assert session["input_tokens"] == 1000 - expected
