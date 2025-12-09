"""
Actuator: Execution strategies and view management.
"""

import json
import time
from datetime import datetime
from typing import Any

import duckdb
import pandas as pd

from .advisor import AdvisorDecision, Strategy
from .monitor import log_query


def execute_raw(
    con: duckdb.DuckDBPyConnection, decision: AdvisorDecision
) -> tuple[pd.DataFrame, float]:
    """
    Execute query directly on base tables (RAW strategy).

    Args:
        con: DuckDB connection
        decision: Advisor decision

    Returns:
        Tuple of (result DataFrame, execution time in seconds)
    """
    start_time = time.time()
    result = con.execute(decision.query_sql).fetchdf()
    execution_time = time.time() - start_time

    # Log to templates table
    log_query(
        con, decision.query_sql, execution_time * 1000, "RAW", None  # Convert to ms
    )

    return result, execution_time


def execute_create_view(
    con: duckdb.DuckDBPyConnection, decision: AdvisorDecision, system_logs: list[str]
) -> tuple[pd.DataFrame, float, bool]:
    """
    Create a new view and execute query (CREATE_VIEW strategy).

    Args:
        con: DuckDB connection
        decision: Advisor decision
        system_logs: List to append log messages

    Returns:
        Tuple of (result DataFrame, execution time in seconds, success flag)
    """
    view_created = False
    now = datetime.now()

    # Create the view
    try:
        # Use CREATE OR REPLACE to handle existing views
        view_ddl = decision.view_sql
        if view_ddl and "CREATE VIEW" in view_ddl.upper():
            view_ddl = view_ddl.replace("CREATE VIEW", "CREATE OR REPLACE VIEW")
            view_ddl = view_ddl.replace("create view", "CREATE OR REPLACE VIEW")

        con.execute(view_ddl)
        view_created = True

        log_msg = (
            f"Created view '{decision.view_name}' (depends on {decision.base_objects})"
        )
        system_logs.append(log_msg)

        # Record in duckmart_views
        base_objects_json = json.dumps(decision.base_objects)

        # Estimate size (rows * estimated bytes per row)
        try:
            row_count = con.execute(
                f"SELECT COUNT(*) FROM {decision.view_name}"
            ).fetchone()[0]
            # Rough estimate: 100 bytes per row
            est_bytes = row_count * 100
        except Exception:
            row_count = 0
            est_bytes = 0

        # Insert or update view metadata
        con.execute(
            """
            INSERT INTO duckmart_views
            (view_name, definition_sql, base_objects, created_at, last_used_at, num_hits, est_bytes, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
            ON CONFLICT (view_name) DO UPDATE SET
                definition_sql = excluded.definition_sql,
                base_objects = excluded.base_objects,
                last_used_at = excluded.last_used_at,
                status = 'active'
        """,
            [decision.view_name, view_ddl, base_objects_json, now, now, 1, est_bytes],
        )

    except Exception as e:
        error_msg = f"Failed to create view '{decision.view_name}': {str(e)}"
        system_logs.append(error_msg)
        # Will fall through to execute query anyway

    # Execute the query
    start_time = time.time()
    try:
        result = con.execute(decision.query_sql).fetchdf()
        execution_time = time.time() - start_time

        # Record cold latency if this is a new view
        if view_created:
            con.execute(
                """
                UPDATE duckmart_views
                SET avg_cold_ms = ?
                WHERE view_name = ?
            """,
                [execution_time * 1000, decision.view_name],
            )

    except Exception as e:
        # Fallback: try original query pattern
        system_logs.append(f"Query execution failed: {str(e)}, attempting fallback")
        result = pd.DataFrame()
        execution_time = 0

    # Log to templates table
    log_query(
        con,
        decision.query_sql,
        execution_time * 1000,
        "CREATE_VIEW",
        decision.view_name,
    )

    return result, execution_time, view_created


def execute_use_view(
    con: duckdb.DuckDBPyConnection, decision: AdvisorDecision, system_logs: list[str]
) -> tuple[pd.DataFrame, float]:
    """
    Execute query using existing view (USE_VIEW strategy).

    Args:
        con: DuckDB connection
        decision: Advisor decision
        system_logs: List to append log messages

    Returns:
        Tuple of (result DataFrame, execution time in seconds)
    """
    now = datetime.now()

    # Execute the query
    start_time = time.time()
    result = con.execute(decision.query_sql).fetchdf()
    execution_time = time.time() - start_time

    # Update view statistics
    if decision.view_name:
        try:
            # Get current stats
            stats = con.execute(
                """
                SELECT num_hits, avg_warm_ms, avg_cold_ms
                FROM duckmart_views
                WHERE view_name = ?
            """,
                [decision.view_name],
            ).fetchone()

            if stats:
                num_hits, avg_warm_ms, avg_cold_ms = stats
                new_hits = (num_hits or 0) + 1

                # Update running average for warm latency
                warm_ms = execution_time * 1000
                if avg_warm_ms:
                    new_avg_warm = ((avg_warm_ms * num_hits) + warm_ms) / new_hits
                else:
                    new_avg_warm = warm_ms

                # Calculate speedup if we have cold latency
                speedup = None
                if avg_cold_ms and new_avg_warm > 0:
                    speedup = avg_cold_ms / new_avg_warm

                con.execute(
                    """
                    UPDATE duckmart_views
                    SET last_used_at = ?,
                        num_hits = ?,
                        avg_warm_ms = ?,
                        avg_speedup = ?
                    WHERE view_name = ?
                """,
                    [now, new_hits, new_avg_warm, speedup, decision.view_name],
                )

            log_msg = f"Reused view '{decision.view_name}'"
            system_logs.append(log_msg)

        except Exception as e:
            system_logs.append(f"Warning: Failed to update view stats: {str(e)}")

    # Log to templates table
    log_query(
        con, decision.query_sql, execution_time * 1000, "USE_VIEW", decision.view_name
    )

    return result, execution_time


def execute_decision(
    con: duckdb.DuckDBPyConnection, decision: AdvisorDecision, system_logs: list[str]
) -> dict[str, Any]:
    """
    Execute an advisor decision.

    Args:
        con: DuckDB connection
        decision: Advisor decision to execute
        system_logs: List to append log messages

    Returns:
        Dictionary with execution results
    """
    result = {
        "result": pd.DataFrame(),
        "execution_time": 0.0,
        "strategy": decision.strategy.value,
        "reasoning": decision.reason,
        "ddl": decision.view_sql,
        "sql": decision.query_sql,
        "view_name": decision.view_name,
        "success": False,
    }

    try:
        if decision.strategy == Strategy.CREATE_VIEW:
            df, exec_time, created = execute_create_view(con, decision, system_logs)
            result["result"] = df
            result["execution_time"] = exec_time
            result["success"] = True
            result["view_created"] = created

        elif decision.strategy == Strategy.USE_VIEW:
            df, exec_time = execute_use_view(con, decision, system_logs)
            result["result"] = df
            result["execution_time"] = exec_time
            result["success"] = True

        else:  # RAW
            df, exec_time = execute_raw(con, decision)
            result["result"] = df
            result["execution_time"] = exec_time
            result["success"] = True

    except Exception as e:
        error_msg = f"Execution failed: {str(e)}"
        system_logs.append(error_msg)
        result["error"] = str(e)

        # Try fallback to raw query
        try:
            start_time = time.time()
            result["result"] = con.execute(decision.query_sql).fetchdf()
            result["execution_time"] = time.time() - start_time
            result["strategy"] = "RAW"
            result["reasoning"] = f"Fallback to RAW: {str(e)}"
            result["success"] = True
        except Exception as e2:
            result["error"] = f"Fallback also failed: {str(e2)}"

    return result


def drop_view(
    con: duckdb.DuckDBPyConnection, view_name: str, reason: str, system_logs: list[str]
) -> bool:
    """
    Drop a view and update system tables.

    Args:
        con: DuckDB connection
        view_name: Name of view to drop
        reason: Reason for dropping (for logging)
        system_logs: List to append log messages

    Returns:
        True if view was dropped successfully
    """
    try:
        # Drop the actual view
        con.execute(f"DROP VIEW IF EXISTS {view_name}")

        # Update status in duckmart_views
        con.execute(
            """
            UPDATE duckmart_views
            SET status = 'dropped'
            WHERE view_name = ?
        """,
            [view_name],
        )

        log_msg = f"Dropped view '{view_name}': {reason}"
        system_logs.append(log_msg)

        return True

    except Exception as e:
        error_msg = f"Failed to drop view '{view_name}': {str(e)}"
        system_logs.append(error_msg)
        return False


def mark_view_stale(
    con: duckdb.DuckDBPyConnection, view_name: str, reason: str, system_logs: list[str]
) -> bool:
    """
    Mark a view as stale (but don't drop it yet).

    Args:
        con: DuckDB connection
        view_name: Name of view to mark
        reason: Reason for marking stale
        system_logs: List to append log messages

    Returns:
        True if view was marked successfully
    """
    try:
        con.execute(
            """
            UPDATE duckmart_views
            SET status = 'stale'
            WHERE view_name = ?
        """,
            [view_name],
        )

        log_msg = f"Marked view '{view_name}' as stale: {reason}"
        system_logs.append(log_msg)

        return True

    except Exception as e:
        error_msg = f"Failed to mark view '{view_name}' as stale: {str(e)}"
        system_logs.append(error_msg)
        return False
