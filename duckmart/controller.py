"""
Controller: Main orchestrator for the self-driving MV manager.
"""

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import duckdb
import pandas as pd

from .config import DuckMartConfig, OperationMode
from .schema import init_system_tables, get_active_views
from .monitor import get_all_templates
from .advisor import Advisor, get_schema_summary
from .actuator import execute_decision
from .lifecycle import (
    register_source,
    invalidate_views_for_source,
    run_lifecycle_maintenance,
    get_lifecycle_stats,
)


class DuckMartController:
    """
    Self-driving materialized view controller for DuckDB.

    Orchestrates the Monitor, Advisor, Actuator, and Lifecycle Manager
    to automatically optimize analytical queries.
    """

    def __init__(
        self,
        openai_api_key: Optional[str] = None,
        config: Optional[DuckMartConfig] = None,
    ):
        """
        Initialize the DuckMart controller.

        Args:
            openai_api_key: OpenAI API key for LLM features
            config: Optional configuration (uses defaults if not provided)
        """
        # Initialize connection
        self.con = duckdb.connect(":memory:")

        # Initialize configuration
        self.config = config or DuckMartConfig()

        # Initialize system tables
        init_system_tables(self.con)

        # Initialize advisor
        self.advisor = Advisor(self.con, self.config, openai_api_key)

        # State tracking
        self.registered_files: Dict[str, str] = {}  # filename -> table_name
        self.system_logs: List[str] = []

    def register_file(self, filepath: str) -> str:
        """
        Register a data file (CSV, Parquet, or Excel) in DuckDB.

        Args:
            filepath: Path to the data file

        Returns:
            Table name created in DuckDB
        """
        path = Path(filepath)
        if not path.exists():
            raise FileNotFoundError(f"File not found: {filepath}")

        # Generate table name from filename
        table_name = path.stem.lower().replace("-", "_").replace(" ", "_")
        extension = path.suffix.lower()

        # Invalidate views that depend on this table before reloading
        source_id = f"table:{table_name}"
        invalidated = invalidate_views_for_source(
            self.con, source_id, self.system_logs, drop_immediately=True
        )
        for view_name in invalidated:
            self._log(f"Invalidated view '{view_name}' (depends on '{table_name}')")

        self._log(f"Registering {path.name} as table '{table_name}'...")

        try:
            if extension == ".parquet":
                self.con.execute(
                    f"""
                    CREATE OR REPLACE TABLE {table_name} AS
                    SELECT * FROM read_parquet('{filepath}')
                """
                )

            elif extension == ".csv":
                self.con.execute(
                    f"""
                    CREATE OR REPLACE TABLE {table_name} AS
                    SELECT * FROM read_csv_auto('{filepath}')
                """
                )

            elif extension in [".xlsx", ".xls"]:
                # Load Excel via Pandas
                df = pd.read_excel(filepath, engine="openpyxl")
                self.con.register(f"{table_name}_temp", df)
                self.con.execute(
                    f"""
                    CREATE OR REPLACE TABLE {table_name} AS
                    SELECT * FROM {table_name}_temp
                """
                )
                self.con.unregister(f"{table_name}_temp")

            else:
                raise ValueError(f"Unsupported file format: {extension}")

            # Track registered file
            self.registered_files[path.name] = table_name

            # Get row count
            row_count = self.con.execute(
                f"SELECT COUNT(*) FROM {table_name}"
            ).fetchone()[0]

            # Register source for lifecycle tracking
            register_source(
                self.con,
                object_id=f"file:{filepath}",
                object_type="file",
                file_path=str(path.absolute()),
                row_count=row_count,
            )
            register_source(
                self.con,
                object_id=f"table:{table_name}",
                object_type="table",
                row_count=row_count,
            )

            self._log(f"Loaded {row_count:,} rows into '{table_name}'")
            return table_name

        except Exception as e:
            raise RuntimeError(f"Failed to register {filepath}: {str(e)}")

    def ask(self, user_query: str) -> Dict[str, Any]:
        """
        Process a user query using LLM-guided optimization.

        Args:
            user_query: SQL query from user

        Returns:
            Dictionary containing execution results and metadata
        """
        # Increment query counter
        self.config.increment_query_count()

        # Run maintenance if needed
        maintenance_results = None
        if self.config.should_run_maintenance():
            maintenance_results = run_lifecycle_maintenance(
                self.con, self.config, self.system_logs
            )

        # Check operation mode
        if self.config.enabled_mode == OperationMode.OFF:
            # Execute directly without optimization
            return self._execute_raw(user_query, maintenance_results)

        # Get advisor decision (time this for overhead measurement)
        import time
        advisor_start = time.time()
        decision = self.advisor.get_decision(user_query)
        advisor_time = time.time() - advisor_start

        # In advisory mode, show recommendation but execute RAW
        if self.config.enabled_mode == OperationMode.ADVISORY:
            result = self._execute_raw(user_query, maintenance_results)
            result["recommended_strategy"] = decision.strategy.value
            result["recommendation"] = decision.reason
            result["recommended_ddl"] = decision.view_sql
            result["advisor_time"] = advisor_time
            return result

        # Full mode: execute the decision
        result = execute_decision(self.con, decision, self.system_logs)

        # Add advisor timing
        result["advisor_time"] = advisor_time

        # Add maintenance info
        if maintenance_results:
            result["maintenance"] = maintenance_results

        return result

    def _execute_raw(
        self, query: str, maintenance_results: Optional[dict] = None
    ) -> Dict[str, Any]:
        """
        Execute a query without optimization.

        Args:
            query: SQL query
            maintenance_results: Optional maintenance results to include

        Returns:
            Execution result dictionary
        """
        import time

        start_time = time.time()
        try:
            result_df = self.con.execute(query).fetchdf()
            execution_time = time.time() - start_time
            success = True
            error = None
        except Exception as e:
            result_df = pd.DataFrame()
            execution_time = time.time() - start_time
            success = False
            error = str(e)

        result = {
            "result": result_df,
            "execution_time": execution_time,
            "strategy": "RAW",
            "reasoning": "Executed without optimization (mode: off/advisory)",
            "ddl": None,
            "sql": query,
            "success": success,
        }

        if error:
            result["error"] = error

        if maintenance_results:
            result["maintenance"] = maintenance_results

        return result

    def prune_views(self, ttl_minutes: Optional[int] = None) -> List[str]:
        """
        Manually trigger view pruning.

        Args:
            ttl_minutes: Override TTL for this prune operation

        Returns:
            List of pruned view names
        """
        from .lifecycle import prune_by_ttl

        # Temporarily override TTL if specified
        original_ttl = self.config.min_ttl_minutes
        if ttl_minutes is not None:
            self.config.min_ttl_minutes = ttl_minutes

        try:
            pruned = prune_by_ttl(self.con, self.config, self.system_logs)
            return pruned
        finally:
            self.config.min_ttl_minutes = original_ttl

    def invalidate_views(self, table_name: str) -> List[str]:
        """
        Invalidate views that depend on a specific table.

        Args:
            table_name: Table name that was updated

        Returns:
            List of invalidated view names
        """
        source_id = f"table:{table_name}"
        return invalidate_views_for_source(
            self.con, source_id, self.system_logs, drop_immediately=True
        )

    def get_view_count(self) -> int:
        """Get the number of active views."""
        result = self.con.execute(
            """
            SELECT COUNT(*)
            FROM duckmart_views
            WHERE status = 'active'
        """
        ).fetchone()
        return result[0] if result else 0

    def get_view_statistics(self) -> pd.DataFrame:
        """
        Get statistics about all active views.

        Returns:
            DataFrame with view statistics
        """
        views = get_active_views(self.con)

        if not views:
            return pd.DataFrame(
                columns=["View Name", "Hits", "Speedup", "Created", "Last Used"]
            )

        now = datetime.now()
        stats = []

        for v in views:
            # Calculate time since last use
            last_used = v.get("last_used_at")
            if last_used:
                minutes_ago = (now - last_used).total_seconds() / 60
                last_used_str = f"{minutes_ago:.1f} min ago"
            else:
                last_used_str = "N/A"

            # Format created time
            created_at = v.get("created_at")
            created_str = created_at.strftime("%H:%M:%S") if created_at else "N/A"

            # Format speedup
            speedup = v.get("avg_speedup")
            speedup_str = f"{speedup:.1f}x" if speedup else "N/A"

            stats.append(
                {
                    "View Name": v["view_name"],
                    "Hits": v.get("num_hits", 0),
                    "Speedup": speedup_str,
                    "Created": created_str,
                    "Last Used": last_used_str,
                }
            )

        return pd.DataFrame(stats)

    def get_template_statistics(self) -> pd.DataFrame:
        """
        Get statistics about query templates.

        Returns:
            DataFrame with template statistics
        """
        templates = get_all_templates(self.con, limit=50)

        if not templates:
            return pd.DataFrame(
                columns=["Template", "Count", "Avg Latency", "Strategy", "View"]
            )

        stats = []
        for t in templates:
            # Truncate normalized SQL for display
            normalized = t.get("normalized_sql", "")
            if len(normalized) > 60:
                normalized = normalized[:60] + "..."

            stats.append(
                {
                    "Template": normalized,
                    "Count": t.get("total_count", 0),
                    "Avg Latency": f"{t.get('avg_latency_ms', 0):.1f} ms",
                    "Strategy": t.get("last_strategy", "N/A"),
                    "View": t.get("associated_view", "-"),
                }
            )

        return pd.DataFrame(stats)

    def get_lifecycle_stats(self) -> dict:
        """Get lifecycle statistics."""
        return get_lifecycle_stats(self.con)

    def get_schema_summary(self) -> str:
        """Get schema summary for display."""
        return get_schema_summary(self.con)

    def get_system_logs(self, last_n: int = 20) -> List[str]:
        """
        Get recent system logs.

        Args:
            last_n: Number of recent logs to return

        Returns:
            List of log messages
        """
        return self.system_logs[-last_n:] if self.system_logs else []

    def clear_system_logs(self) -> None:
        """Clear all system logs."""
        self.system_logs = []

    def get_config(self) -> dict:
        """Get current configuration."""
        return self.config.to_dict()

    def set_mode(self, mode: str) -> None:
        """
        Set operation mode.

        Args:
            mode: "off", "advisory", or "full"
        """
        self.config.enabled_mode = OperationMode(mode)
        self._log(f"Operation mode changed to: {mode}")

    def _log(self, message: str) -> None:
        """Add a message to system logs."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.system_logs.append(f"[{timestamp}] {message}")

    def close(self) -> None:
        """Close the database connection."""
        self.con.close()
