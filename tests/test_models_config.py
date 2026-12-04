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
    profiles = load_model_profiles()
    assert {"standard_v1", "pilot_fast"}.issubset(profiles.keys())

    std = get_model_profile("standard_v1")
    assert std.weak_models == ("deepseek-v4.1-flash", "qwen3.8-27b")
    assert std.strong_models == ("deepseek-v4-pro", "qwen4-max")
    assert std.held_out_models == ("codex/gpt-6.2-sol", "claude/claude-opus-5-5")
    assert std.evolver_model == "codex-evolver/gpt-6.2-sol:medium"
    assert std.swap_evolver_model == "claude-evolver/claude-opus-5-5:medium"


def test_pilot_fast_is_strict_subset_of_standard_v1():
    std = get_model_profile("standard_v1")
    pilot = get_model_profile("pilot_fast")
    assert pilot.weak_models == std.weak_models
    assert pilot.strong_models == std.strong_models
    assert pilot.evolver_model == std.evolver_model
    assert set(pilot.held_out_models).issubset(set(std.held_out_models))


def test_cli_flags_and_swap_output(capsys):
    rc = models_main(["--profile", "standard_v1", "--format", "flags"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert "--evolver-model codex-evolver/gpt-6.2-sol:medium" in out
    assert "--weak-models deepseek-v4.1-flash qwen3.8-27b" in out
    assert "--strong-models deepseek-v4-pro qwen4-max" in out
    assert "--held-out-models codex/gpt-6.2-sol claude/claude-opus-5-5" in out

    rc = models_main(["--profile", "standard_v1", "--swap", "--format", "json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["evolver_model"] == "claude-evolver/claude-opus-5-5:medium"
    assert payload["meta_model"] == "claude-evolver/claude-opus-5-5:medium"


def test_validate_profile_rejects_overlapping_tiers():
    bad = {
        "description": "overlap test",
        "evolver_model": "codex-evolver/gpt-6.2-sol:medium",
        "meta_model": "codex-evolver/gpt-6.2-sol:medium",
        "swap_evolver_model": "claude-evolver/claude-opus-5-5:medium",
        "swap_meta_model": "claude-evolver/claude-opus-5-5:medium",
        "weak_models": ["deepseek-v4.1-flash"],
        "strong_models": ["deepseek-v4.1-flash"],
        "held_out_models": ["codex/gpt-6.2-sol"],
    }
    with pytest.raises(ValueError, match="overlap"):
        validate_profile("bad", bad)

    bad_held = {**bad, "strong_models": ["deepseek-v4-pro"], "held_out_models": ["deepseek-v4-pro"]}
    with pytest.raises(ValueError, match="held_out_models overlap"):
        validate_profile("bad_held", bad_held)


def test_unknown_profile_raises_key_error(tmp_path: Path):
    with pytest.raises(KeyError):
        get_model_profile("does_not_exist")
