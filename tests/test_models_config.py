"""Offline validation tests for canonical model profiles (`MODELS.json` & `rsi_harbor.models`)."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from rsi_harbor.models import (
    DEFAULT_MODELS_PATH,
    get_model_profile,
    load_model_profiles,
    load_models_registry,
    main as models_main,
    validate_profile,
)


def test_default_models_json_loads_and_validates():
    assert DEFAULT_MODELS_PATH.is_file()
    registry = load_models_registry()
    assert registry["default_profile"] == "standard_v1"
    assert registry["protocol_invariants"]["thinking_effort"] == "high"
    assert registry["protocol_invariants"]["frontier_effort"] == "high"
    profiles = load_model_profiles()
    assert {"standard_v1", "pilot_fast"}.issubset(profiles.keys())

    std = get_model_profile("standard_v1")
    assert std.thinking_effort == "high"
    assert std.weak_models == ("deepseek-v4.1-flash",)
    assert std.strong_models == ("qwen4-max", "kimi-k3.1-pro", "glm-5.3")
    assert std.held_out_models == ("codex/gpt-6.2-sol", "claude/claude-opus-5-5", "gemini/gemini-4-neon")
    assert len(std.all_core_models()) == 7
    assert std.evolver_model == "codex-evolver/gpt-6.2-sol:high"
    assert std.swap_evolver_model == "claude-evolver/claude-opus-5-5:high"


def test_pilot_fast_is_strict_subset_of_standard_v1():
    std = get_model_profile("standard_v1")
    pilot = get_model_profile("pilot_fast")
    assert pilot.thinking_effort == std.thinking_effort == "high"
    assert pilot.weak_models == std.weak_models
    assert pilot.strong_models == std.strong_models
    assert pilot.evolver_model == std.evolver_model
    assert set(pilot.held_out_models).issubset(set(std.held_out_models))


def test_cli_flags_effort_suffix_and_swap_output(capsys):
    rc = models_main(["--profile", "standard_v1", "--format", "flags"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert "--evolver-model codex-evolver/gpt-6.2-sol:high" in out
    assert "--weak-models deepseek-v4.1-flash" in out
    assert "--strong-models qwen4-max kimi-k3.1-pro glm-5.3" in out
    assert "--held-out-models codex/gpt-6.2-sol claude/claude-opus-5-5 gemini/gemini-4-neon" in out

    rc = models_main(["--profile", "standard_v1", "--with-effort-suffix", "--format", "flags"])
    assert rc == 0
    out_high = capsys.readouterr().out.strip()
    assert "--held-out-models codex/gpt-6.2-sol:high claude/claude-opus-5-5:high gemini/gemini-4-neon:high" in out_high

    rc = models_main(["--profile", "standard_v1", "--swap", "--format", "json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["thinking_effort"] == "high"
    assert payload["evolver_model"] == "claude-evolver/claude-opus-5-5:high"
    assert payload["meta_model"] == "claude-evolver/claude-opus-5-5:high"


def test_validate_profile_rejects_overlapping_tiers():
    bad = {
        "description": "overlap test",
        "thinking_effort": "high",
        "evolver_model": "codex-evolver/gpt-6.2-sol:high",
        "meta_model": "codex-evolver/gpt-6.2-sol:high",
        "swap_evolver_model": "claude-evolver/claude-opus-5-5:high",
        "swap_meta_model": "claude-evolver/claude-opus-5-5:high",
        "weak_models": ["deepseek-v4.1-flash"],
        "strong_models": ["deepseek-v4.1-flash"],
        "held_out_models": ["codex/gpt-6.2-sol"],
    }
    with pytest.raises(ValueError, match="overlap"):
        validate_profile("bad", bad)

    bad_held = {**bad, "strong_models": ["qwen4-max"], "held_out_models": ["qwen4-max"]}
    with pytest.raises(ValueError, match="held_out_models overlap"):
        validate_profile("bad_held", bad_held)


def test_unknown_profile_raises_key_error(tmp_path: Path):
    with pytest.raises(KeyError):
        get_model_profile("does_not_exist")
