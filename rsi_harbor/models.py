"""Canonical unified model profiles loaded from repo-root `MODELS.json`."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import shlex
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODELS_PATH = REPO_ROOT / "MODELS.json"
_FRONTIER_PREFIXES = ("codex/", "claude/", "gemini/", "agy/")


@dataclass(frozen=True)
class ModelProfile:
    name: str
    description: str
    thinking_effort: str
    evolver_model: str
    meta_model: str
    swap_evolver_model: str
    swap_meta_model: str
    weak_models: tuple[str, ...]
    strong_models: tuple[str, ...]
    held_out_models: tuple[str, ...]
    optional_extended_held_out: tuple[str, ...] = ()

    def _format_held_out(self, model: str, with_effort_suffix: bool) -> str:
        if with_effort_suffix and model.startswith(_FRONTIER_PREFIXES) and ":" not in model:
            return f"{model}:{self.thinking_effort}"
        return model

    def all_core_models(self) -> tuple[str, ...]:
        return (*self.weak_models, *self.strong_models, *self.held_out_models)

    def to_cli_args(
        self,
        *,
        swap: bool = False,
        include_extended_held_out: bool = False,
        with_effort_suffix: bool = False,
    ) -> list[str]:
        evolver = self.swap_evolver_model if swap else self.evolver_model
        meta = self.swap_meta_model if swap else self.meta_model
        held_out = [self._format_held_out(m, with_effort_suffix) for m in self.held_out_models]
        if include_extended_held_out:
            held_out.extend(self._format_held_out(m, with_effort_suffix) for m in self.optional_extended_held_out)
        args = [
            "--evolver-model", evolver,
            "--meta-model", meta,
            "--weak-models", *self.weak_models,
            "--strong-models", *self.strong_models,
        ]
        if held_out:
            args.extend(["--held-out-models", *held_out])
        return args

    def to_shell_flags(
        self,
        *,
        swap: bool = False,
        include_extended_held_out: bool = False,
        with_effort_suffix: bool = False,
    ) -> str:
        return " ".join(
            shlex.quote(tok)
            for tok in self.to_cli_args(
                swap=swap,
                include_extended_held_out=include_extended_held_out,
                with_effort_suffix=with_effort_suffix,
            )
        )


def _as_nonempty_str(raw: Any, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return raw.strip()


def _as_str_tuple(raw: Any, label: str, *, allow_empty: bool = False) -> tuple[str, ...]:
    if not isinstance(raw, list) or (not allow_empty and not raw):
        raise ValueError(f"{label} must be a {'list' if allow_empty else 'non-empty list'} of strings")
    items: list[str] = []
    seen: set[str] = set()
    for idx, entry in enumerate(raw):
        val = _as_nonempty_str(entry, f"{label}[{idx}]")
        if val in seen:
            raise ValueError(f"Duplicate model {val!r} in {label}")
        seen.add(val)
        items.append(val)
    return tuple(items)


def load_models_registry(path: Path | str = DEFAULT_MODELS_PATH) -> dict[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("MODELS.json root must be a JSON object")
    if raw.get("schema_version") != 1:
        raise ValueError(f"Unsupported MODELS.json schema_version: {raw.get('schema_version')!r}")
    profiles = raw.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise ValueError("MODELS.json must define at least one profile")
    default_profile = _as_nonempty_str(raw.get("default_profile"), "default_profile")
    if default_profile not in profiles:
        raise ValueError(f"default_profile {default_profile!r} not found in profiles")
    return raw


def validate_profile(name: str, data: dict[str, Any]) -> ModelProfile:
    if not isinstance(data, dict):
        raise ValueError(f"Profile {name!r} must be a JSON object")
    effort = _as_nonempty_str(data.get("thinking_effort", "high"), f"{name}.thinking_effort")
    if effort not in ("low", "medium", "high", "xhigh"):
        raise ValueError(f"Profile {name!r}: invalid thinking_effort {effort!r}")
    profile = ModelProfile(
        name=name,
        description=_as_nonempty_str(data.get("description"), f"{name}.description"),
        thinking_effort=effort,
        evolver_model=_as_nonempty_str(data.get("evolver_model"), f"{name}.evolver_model"),
        meta_model=_as_nonempty_str(data.get("meta_model"), f"{name}.meta_model"),
        swap_evolver_model=_as_nonempty_str(data.get("swap_evolver_model"), f"{name}.swap_evolver_model"),
        swap_meta_model=_as_nonempty_str(data.get("swap_meta_model"), f"{name}.swap_meta_model"),
        weak_models=_as_str_tuple(data.get("weak_models"), f"{name}.weak_models"),
        strong_models=_as_str_tuple(data.get("strong_models"), f"{name}.strong_models"),
        held_out_models=_as_str_tuple(data.get("held_out_models"), f"{name}.held_out_models"),
        optional_extended_held_out=_as_str_tuple(
            data.get("optional_extended_held_out", []),
            f"{name}.optional_extended_held_out",
            allow_empty=True,
        ),
    )
    weak_set = set(profile.weak_models)
    strong_set = set(profile.strong_models)
    held_set = set(profile.held_out_models)
    ext_set = set(profile.optional_extended_held_out)
    if weak_set & strong_set:
        raise ValueError(f"Profile {name!r}: weak_models and strong_models overlap: {sorted(weak_set & strong_set)}")
    in_loop = weak_set | strong_set
    if in_loop & held_set:
        raise ValueError(f"Profile {name!r}: held_out_models overlap in-loop ladder: {sorted(in_loop & held_set)}")
    if (in_loop | held_set) & ext_set:
        raise ValueError(
            f"Profile {name!r}: optional_extended_held_out overlaps core tiers: {sorted((in_loop | held_set) & ext_set)}"
        )
    return profile


def load_model_profiles(path: Path | str = DEFAULT_MODELS_PATH) -> dict[str, ModelProfile]:
    raw = load_models_registry(path)
    return {name: validate_profile(name, cfg) for name, cfg in raw["profiles"].items()}


def get_model_profile(name: str | None = None, path: Path | str = DEFAULT_MODELS_PATH) -> ModelProfile:
    raw = load_models_registry(path)
    target = name or raw["default_profile"]
    profiles = {k: validate_profile(k, v) for k, v in raw["profiles"].items()}
    if target not in profiles:
        raise KeyError(f"Unknown model profile {target!r}; available: {sorted(profiles)}")
    return profiles[target]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rsi_harbor.models",
        description="Inspect or emit CLI flags for canonical RSI-Bench model profiles (MODELS.json)",
    )
    parser.add_argument("--profile", default=None, help="Profile name from MODELS.json (default: default_profile)")
    parser.add_argument("--swap", action="store_true", help="Emit cross-family swap evolver/meta models")
    parser.add_argument("--include-extended", action="store_true", help="Append optional_extended_held_out models")
    parser.add_argument(
        "--with-effort-suffix",
        action="store_true",
        help="Append ':<thinking_effort>' to frontier held-out model specs (e.g., codex/gpt-6.2-sol:high)",
    )
    parser.add_argument("--format", choices=("flags", "json", "table"), default="table")
    args = parser.parse_args(argv)

    profile = get_model_profile(args.profile)
    if args.format == "flags":
        print(
            profile.to_shell_flags(
                swap=args.swap,
                include_extended_held_out=args.include_extended,
                with_effort_suffix=args.with_effort_suffix,
            )
        )
    elif args.format == "json":
        held = [profile._format_held_out(m, args.with_effort_suffix) for m in profile.held_out_models]
        if args.include_extended:
            held.extend(profile._format_held_out(m, args.with_effort_suffix) for m in profile.optional_extended_held_out)
        payload = {
            "name": profile.name,
            "description": profile.description,
            "thinking_effort": profile.thinking_effort,
            "evolver_model": profile.swap_evolver_model if args.swap else profile.evolver_model,
            "meta_model": profile.swap_meta_model if args.swap else profile.meta_model,
            "weak_models": list(profile.weak_models),
            "strong_models": list(profile.strong_models),
            "held_out_models": held,
        }
        print(json.dumps(payload, indent=2))
    else:
        evolver = profile.swap_evolver_model if args.swap else profile.evolver_model
        meta = profile.swap_meta_model if args.swap else profile.meta_model
        held = [profile._format_held_out(m, args.with_effort_suffix) for m in profile.held_out_models]
        print(f"Profile      : {profile.name}{' (cross-family swap)' if args.swap else ''}")
        print(f"Description  : {profile.description}")
        print(f"Think Effort : {profile.thinking_effort}")
        print(f"Evolver      : {evolver}")
        print(f"Meta-Evolver : {meta}")
        print(f"Weak Tier    : {', '.join(profile.weak_models)}")
        print(f"Strong Tier  : {', '.join(profile.strong_models)}")
        print(f"Held-Out     : {', '.join(held)}")
        if profile.optional_extended_held_out:
            print(f"Extended Opt : {', '.join(profile.optional_extended_held_out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
