"""Domain adapter registry for Harbor-native RSI-Bench."""

from __future__ import annotations

from .arc_agi2 import ArcAgi2Adapter
from .base import BaseBenchmarkAdapter
from .bird_sql import BirdSQLAdapter
from .dabstep import DABstepAdapter
from .harbor_import import ExternalHarborAdapter
from .interactive_world import InteractiveWorldAdapter
from .ops_terminal import OpsTerminalAdapter
from .reasoning_gym_adapter import ReasoningGymAdapter
from .spider2_dbt import Spider2DBTAdapter
from .spreadsheetbench import SpreadsheetBenchAdapter
from .tool_policy import ToolPolicyAdapter

ADAPTER_REGISTRY: dict[str, BaseBenchmarkAdapter] = {
    "arc_agi2": ArcAgi2Adapter(),
    "bird_sql": BirdSQLAdapter(),
    "dabstep": DABstepAdapter(),
    "interactive_world": InteractiveWorldAdapter(),
    "ops_terminal": OpsTerminalAdapter(),
    "reasoning_gym": ReasoningGymAdapter(),
    "spider2_dbt": Spider2DBTAdapter(),
    "spreadsheetbench": SpreadsheetBenchAdapter(),
    "tool_policy": ToolPolicyAdapter(),
}


def get_adapter(domain: str) -> BaseBenchmarkAdapter:
    if domain in ADAPTER_REGISTRY:
        return ADAPTER_REGISTRY[domain]
    return ExternalHarborAdapter(domain_name=domain)


__all__ = [
    "ADAPTER_REGISTRY",
    "ArcAgi2Adapter",
    "BaseBenchmarkAdapter",
    "BirdSQLAdapter",
    "DABstepAdapter",
    "InteractiveWorldAdapter",
    "ReasoningGymAdapter",
    "SpreadsheetBenchAdapter",
    "Spider2DBTAdapter",
    "ToolPolicyAdapter",
    "OpsTerminalAdapter",
    "ExternalHarborAdapter",
    "get_adapter",
]
