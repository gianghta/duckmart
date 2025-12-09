"""
System settings and SLO knobs.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Self


class OperationMode(Enum):
    """DuckMart operation modes."""

    OFF = "off"  # Skip LLM advisor, execute all queries RAW
    ADVISORY = "advisory"  # Run advisor, show recommendations, but don't auto-apply
    FULL = "full"  # Full self-driving loop


@dataclass
class DuckMartConfig:
    """
    Configuration for DuckMart self-driving MV manager.

    Attributes:
        enabled_mode: Operation mode (off/advisory/full)
        max_cache_size_mb: Total MV storage budget in MB
        min_speedup_threshold: Minimum speedup required to keep a view
        min_hits_before_eval: Number of hits before evaluating view value
        min_ttl_minutes: Minimum time before a view can be pruned
        maintenance_interval_queries: Run maintenance every N queries
    """

    enabled_mode: OperationMode = OperationMode.FULL
    max_cache_size_mb: int = 512
    min_speedup_threshold: float = 2.0
    min_hits_before_eval: int = 5
    min_ttl_minutes: int = 10
    maintenance_interval_queries: int = 10

    # LLM settings
    openai_model: str = "gpt-4o-mini"
    openai_temperature: float = 0.1

    # Internal state
    _queries_since_maintenance: int = field(default=0, repr=False)

    def should_run_maintenance(self) -> bool:
        """Check if it's time to run lifecycle maintenance."""
        return self._queries_since_maintenance >= self.maintenance_interval_queries

    def increment_query_count(self) -> None:
        """Increment query counter."""
        self._queries_since_maintenance += 1

    def reset_maintenance_counter(self) -> None:
        """Reset maintenance counter after running maintenance."""
        self._queries_since_maintenance = 0

    @classmethod
    def from_dict(cls, d: dict) -> Self:
        """Create config from dictionary."""
        mode = d.get("enabled_mode", "full")
        if isinstance(mode, str):
            mode = OperationMode(mode)

        return cls(
            enabled_mode=mode,
            max_cache_size_mb=d.get("max_cache_size_mb", 512),
            min_speedup_threshold=d.get("min_speedup_threshold", 2.0),
            min_hits_before_eval=d.get("min_hits_before_eval", 5),
            min_ttl_minutes=d.get("min_ttl_minutes", 10),
            maintenance_interval_queries=d.get("maintenance_interval_queries", 10),
            openai_model=d.get("openai_model", "gpt-4o-mini"),
            openai_temperature=d.get("openai_temperature", 0.1),
        )

    def to_dict(self) -> dict:
        """Convert config to dictionary."""
        return {
            "enabled_mode": self.enabled_mode.value,
            "max_cache_size_mb": self.max_cache_size_mb,
            "min_speedup_threshold": self.min_speedup_threshold,
            "min_hits_before_eval": self.min_hits_before_eval,
            "min_ttl_minutes": self.min_ttl_minutes,
            "maintenance_interval_queries": self.maintenance_interval_queries,
            "openai_model": self.openai_model,
            "openai_temperature": self.openai_temperature,
        }
