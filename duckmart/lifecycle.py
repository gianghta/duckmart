"""
Lifecycle Manager: Pruning and staleness policies.
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import duckdb

from .actuator import drop_view, mark_view_stale
from .config import DuckMartConfig


def get_file_mtime(file_path: str) -> Optional[datetime]:
    """
    Get file modification time.

    Args:
        file_path: Path to file

    Returns:
        Modification time as datetime, or None if file doesn't exist
    """
    try:
        mtime = os.path.getmtime(file_path)
        return datetime.fromtimestamp(mtime)
    except (OSError, FileNotFoundError):
        return None


def register_source(
    con: duckdb.DuckDBPyConnection,
    object_id: str,
    object_type: str,
    file_path: Optional[str] = None,
    row_count: Optional[int] = None,
) -> None:
    """
    Register or update a data source in the sources table.

    Args:
        con: DuckDB connection
        object_id: Source identifier (e.g., "file:/path" or "table:name")
        object_type: Type of source ('file' or 'table')
        file_path: Full path for files
        row_count: Number of rows in source
    """
    now = datetime.now()

    # Get mtime for files
    mtime = now
    if object_type == "file" and file_path:
        file_mtime = get_file_mtime(file_path)
        if file_mtime:
            mtime = file_mtime

    con.execute(
        """
        INSERT INTO duckmart_sources
        (object_id, object_type, file_path, last_mtime, last_checked, row_count)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT (object_id) DO UPDATE SET
            last_mtime = excluded.last_mtime,
            last_checked = excluded.last_checked,
            row_count = COALESCE(excluded.row_count, duckmart_sources.row_count)
    """,
        [object_id, object_type, file_path, mtime, now, row_count],
    )


def check_source_freshness(
    con: duckdb.DuckDBPyConnection, system_logs: list[str]
) -> list[str]:
    """
    Check all file sources for modifications and mark dependent views as stale.

    Args:
        con: DuckDB connection
        system_logs: List to append log messages

    Returns:
        List of stale source IDs
    """
    stale_sources = []
    now = datetime.now()

    # Get all file sources
    sources = con.execute(
        """
        SELECT object_id, file_path, last_mtime
        FROM duckmart_sources
        WHERE object_type = 'file'
    """
    ).fetchall()

    for object_id, file_path, last_mtime in sources:
        if not file_path:
            continue

        current_mtime = get_file_mtime(file_path)
        if current_mtime and last_mtime:
            if current_mtime > last_mtime:
                stale_sources.append(object_id)
                system_logs.append(f"Source '{object_id}' has been modified")

                # Update last_checked
                con.execute(
                    """
                    UPDATE duckmart_sources
                    SET last_checked = ?, last_mtime = ?
                    WHERE object_id = ?
                """,
                    [now, current_mtime, object_id],
                )

    return stale_sources


def invalidate_views_for_source(
    con: duckdb.DuckDBPyConnection,
    source_id: str,
    system_logs: list[str],
    drop_immediately: bool = True,
) -> list[str]:
    """
    Invalidate all views that depend on a specific source.

    Args:
        con: DuckDB connection
        source_id: Source identifier (can be partial match)
        system_logs: List to append log messages
        drop_immediately: If True, drop views; otherwise just mark stale

    Returns:
        List of affected view names
    """
    affected_views = []

    # Find views that depend on this source
    # source_id could be "table:lineitem" or "file:/path/to/file"
    # base_objects is JSON array like ["lineitem_part1", "lineitem_part2"]

    views = con.execute(
        """
        SELECT view_name, base_objects
        FROM duckmart_views
        WHERE status = 'active'
    """
    ).fetchall()

    # Extract the table/file name from source_id
    if source_id.startswith("table:"):
        source_name = source_id[6:]
    elif source_id.startswith("file:"):
        # Extract filename without extension
        source_name = (
            Path(source_id[5:]).stem.lower().replace("-", "_").replace(" ", "_")
        )
    else:
        source_name = source_id

    for view_name, base_objects_json in views:
        try:
            base_objects = json.loads(base_objects_json) if base_objects_json else []
        except json.JSONDecodeError:
            base_objects = []

        # Check if source_name is in base_objects
        if source_name in base_objects:
            affected_views.append(view_name)

            if drop_immediately:
                drop_view(
                    con,
                    view_name,
                    f"depends on modified source '{source_id}'",
                    system_logs,
                )
            else:
                mark_view_stale(
                    con,
                    view_name,
                    f"depends on modified source '{source_id}'",
                    system_logs,
                )

    return affected_views


def prune_by_ttl(
    con: duckdb.DuckDBPyConnection, config: DuckMartConfig, system_logs: list[str]
) -> list[str]:
    """
    Prune views that haven't been used within the TTL period.

    Args:
        con: DuckDB connection
        config: DuckMart configuration
        system_logs: List to append log messages

    Returns:
        List of pruned view names
    """
    pruned = []
    cutoff_time = datetime.now() - timedelta(minutes=config.min_ttl_minutes)

    # Find views older than TTL with zero hits (never used after creation)
    stale_views = con.execute(
        """
        SELECT view_name
        FROM duckmart_views
        WHERE status = 'active'
          AND (
              (num_hits = 0 AND created_at < ?)
              OR (last_used_at IS NOT NULL AND last_used_at < ?)
          )
    """,
        [cutoff_time, cutoff_time],
    ).fetchall()

    for (view_name,) in stale_views:
        if drop_view(
            con,
            view_name,
            f"TTL expired (idle > {config.min_ttl_minutes} min)",
            system_logs,
        ):
            pruned.append(view_name)

    return pruned


def prune_by_speedup(
    con: duckdb.DuckDBPyConnection, config: DuckMartConfig, system_logs: list[str]
) -> list[str]:
    """
    Prune views that don't meet the minimum speedup threshold.

    Args:
        con: DuckDB connection
        config: DuckMart configuration
        system_logs: List to append log messages

    Returns:
        List of pruned view names
    """
    pruned = []

    # Find views with enough hits but poor speedup
    low_value_views = con.execute(
        """
        SELECT view_name, avg_speedup
        FROM duckmart_views
        WHERE status = 'active'
          AND num_hits >= ?
          AND avg_speedup IS NOT NULL
          AND avg_speedup < ?
    """,
        [config.min_hits_before_eval, config.min_speedup_threshold],
    ).fetchall()

    for view_name, avg_speedup in low_value_views:
        reason = f"low speedup ({avg_speedup:.2f}x < {config.min_speedup_threshold}x threshold)"
        if drop_view(con, view_name, reason, system_logs):
            pruned.append(view_name)

    return pruned


def prune_by_memory_budget(
    con: duckdb.DuckDBPyConnection, config: DuckMartConfig, system_logs: list[str]
) -> list[str]:
    """
    Prune views to stay within memory budget.

    Drops lowest-value views first (by avg_speedup, then by num_hits).

    Args:
        con: DuckDB connection
        config: DuckMart configuration
        system_logs: List to append log messages

    Returns:
        List of pruned view names
    """
    pruned = []
    max_bytes = config.max_cache_size_mb * 1024 * 1024

    # Get total estimated size
    total_size = con.execute(
        """
        SELECT COALESCE(SUM(est_bytes), 0)
        FROM duckmart_views
        WHERE status = 'active'
    """
    ).fetchone()[0]

    if total_size <= max_bytes:
        return pruned

    # Need to prune. Get views ordered by value (lowest first)
    views_to_consider = con.execute(
        """
        SELECT view_name, est_bytes, COALESCE(avg_speedup, 0) as speedup, COALESCE(num_hits, 0) as hits
        FROM duckmart_views
        WHERE status = 'active'
        ORDER BY speedup ASC, hits ASC
    """
    ).fetchall()

    for view_name, est_bytes, speedup, hits in views_to_consider:
        if total_size <= max_bytes:
            break

        reason = f"memory budget exceeded (freeing {est_bytes / 1024 / 1024:.2f} MB)"
        if drop_view(con, view_name, reason, system_logs):
            pruned.append(view_name)
            total_size -= est_bytes or 0

    return pruned


def run_lifecycle_maintenance(
    con: duckdb.DuckDBPyConnection, config: DuckMartConfig, system_logs: list[str]
) -> dict:
    """
    Run all lifecycle maintenance tasks.

    Args:
        con: DuckDB connection
        config: DuckMart configuration
        system_logs: List to append log messages

    Returns:
        Dictionary with maintenance results
    """
    results = {
        "stale_sources": [],
        "invalidated_views": [],
        "ttl_pruned": [],
        "speedup_pruned": [],
        "memory_pruned": [],
    }

    # 1. Check for stale sources (file modifications)
    results["stale_sources"] = check_source_freshness(con, system_logs)

    # 2. Invalidate views for stale sources
    for source_id in results["stale_sources"]:
        invalidated = invalidate_views_for_source(
            con, source_id, system_logs, drop_immediately=True
        )
        results["invalidated_views"].extend(invalidated)

    # 3. TTL-based pruning
    results["ttl_pruned"] = prune_by_ttl(con, config, system_logs)

    # 4. Speedup-based pruning
    results["speedup_pruned"] = prune_by_speedup(con, config, system_logs)

    # 5. Memory budget enforcement
    results["memory_pruned"] = prune_by_memory_budget(con, config, system_logs)

    # Reset maintenance counter
    config.reset_maintenance_counter()

    return results


def get_lifecycle_stats(con: duckdb.DuckDBPyConnection) -> dict:
    """
    Get statistics about view lifecycle.

    Args:
        con: DuckDB connection

    Returns:
        Dictionary with lifecycle statistics
    """
    stats = {}

    # View counts by status
    status_counts = con.execute(
        """
        SELECT status, COUNT(*) as count
        FROM duckmart_views
        GROUP BY status
    """
    ).fetchall()

    stats["view_counts"] = {status: count for status, count in status_counts}

    # Total estimated memory usage
    memory_usage = con.execute(
        """
        SELECT COALESCE(SUM(est_bytes), 0)
        FROM duckmart_views
        WHERE status = 'active'
    """
    ).fetchone()[0]

    stats["memory_usage_mb"] = memory_usage / 1024 / 1024

    # Average speedup across active views
    avg_speedup = con.execute(
        """
        SELECT AVG(avg_speedup)
        FROM duckmart_views
        WHERE status = 'active' AND avg_speedup IS NOT NULL
    """
    ).fetchone()[0]

    stats["avg_speedup"] = avg_speedup

    # Total hits
    total_hits = con.execute(
        """
        SELECT COALESCE(SUM(num_hits), 0)
        FROM duckmart_views
        WHERE status = 'active'
    """
    ).fetchone()[0]

    stats["total_hits"] = total_hits

    return stats
