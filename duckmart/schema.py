"""
Schema: System table definitions and management.
"""

import duckdb
from typing import Optional


# System table creation SQL
DUCKMART_VIEWS_DDL = """
CREATE TABLE IF NOT EXISTS duckmart_views (
    view_name       TEXT PRIMARY KEY,
    definition_sql  TEXT NOT NULL,
    base_objects    TEXT,           -- JSON-encoded list of tables/files
    created_at      TIMESTAMP NOT NULL,
    last_used_at    TIMESTAMP,
    num_hits        BIGINT DEFAULT 0,
    est_bytes       BIGINT,         -- approximate storage size
    avg_cold_ms     DOUBLE,         -- first execution latency
    avg_warm_ms     DOUBLE,         -- latency when using the MV
    avg_speedup     DOUBLE,         -- cold_ms / warm_ms
    status          TEXT NOT NULL DEFAULT 'active'
    -- 'active' | 'stale' | 'dropped'
)
"""

DUCKMART_QUERY_TEMPLATES_DDL = """
CREATE TABLE IF NOT EXISTS duckmart_query_templates (
    template_id     TEXT PRIMARY KEY,   -- hash of normalized SQL
    normalized_sql  TEXT NOT NULL,
    example_sql     TEXT,               -- one representative original query
    total_count     BIGINT DEFAULT 0,
    avg_latency_ms  DOUBLE,
    last_seen_at    TIMESTAMP,
    last_strategy   TEXT,               -- 'RAW', 'CREATE_VIEW', 'USE_VIEW'
    associated_view TEXT                -- optional FK to duckmart_views.view_name
)
"""

DUCKMART_SOURCES_DDL = """
CREATE TABLE IF NOT EXISTS duckmart_sources (
    object_id       TEXT PRIMARY KEY,   -- e.g., "file:/path/to/file" or "table:name"
    object_type     TEXT NOT NULL,      -- 'file' | 'table'
    file_path       TEXT,               -- full path for files
    last_mtime      TIMESTAMP NOT NULL, -- file modification time
    last_checked    TIMESTAMP NOT NULL, -- when we last checked
    row_count       BIGINT              -- cached row count
)
"""


def init_system_tables(con: duckdb.DuckDBPyConnection) -> None:
    """
    Initialize all DuckMart system tables if they don't exist.

    Args:
        con: DuckDB connection
    """
    con.execute(DUCKMART_VIEWS_DDL)
    con.execute(DUCKMART_QUERY_TEMPLATES_DDL)
    con.execute(DUCKMART_SOURCES_DDL)


def reset_system_tables(con: duckdb.DuckDBPyConnection) -> None:
    """
    Drop and recreate all system tables. Mostly for testing.

    Args:
        con: DuckDB connection
    """
    con.execute("DROP TABLE IF EXISTS duckmart_views")
    con.execute("DROP TABLE IF EXISTS duckmart_query_templates")
    con.execute("DROP TABLE IF EXISTS duckmart_sources")
    init_system_tables(con)


def get_view_by_name(con: duckdb.DuckDBPyConnection, view_name: str) -> Optional[dict]:
    """
    Get view metadata by name.

    Args:
        con: DuckDB connection
        view_name: Name of the view

    Returns:
        Dictionary with view metadata or None if not found
    """
    result = con.execute(
        "SELECT * FROM duckmart_views WHERE view_name = ?", [view_name]
    ).fetchone()

    if result:
        columns = [
            "view_name",
            "definition_sql",
            "base_objects",
            "created_at",
            "last_used_at",
            "num_hits",
            "est_bytes",
            "avg_cold_ms",
            "avg_warm_ms",
            "avg_speedup",
            "status",
        ]
        return dict(zip(columns, result))
    return None


def get_active_views(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """
    Get all active views.

    Args:
        con: DuckDB connection

    Returns:
        List of dictionaries with view metadata
    """
    result = con.execute(
        "SELECT * FROM duckmart_views WHERE status = 'active' ORDER BY last_used_at DESC"
    ).fetchall()

    columns = [
        "view_name",
        "definition_sql",
        "base_objects",
        "created_at",
        "last_used_at",
        "num_hits",
        "est_bytes",
        "avg_cold_ms",
        "avg_warm_ms",
        "avg_speedup",
        "status",
    ]
    return [dict(zip(columns, row)) for row in result]


def get_template_by_id(
    con: duckdb.DuckDBPyConnection, template_id: str
) -> Optional[dict]:
    """
    Get query template by ID.

    Args:
        con: DuckDB connection
        template_id: Hash of normalized SQL

    Returns:
        Dictionary with template metadata or None if not found
    """
    result = con.execute(
        "SELECT * FROM duckmart_query_templates WHERE template_id = ?", [template_id]
    ).fetchone()

    if result:
        columns = [
            "template_id",
            "normalized_sql",
            "example_sql",
            "total_count",
            "avg_latency_ms",
            "last_seen_at",
            "last_strategy",
            "associated_view",
        ]
        return dict(zip(columns, result))
    return None


def get_source_by_id(con: duckdb.DuckDBPyConnection, object_id: str) -> Optional[dict]:
    """
    Get source metadata by ID.

    Args:
        con: DuckDB connection
        object_id: Source identifier (e.g., "file:/path" or "table:name")

    Returns:
        Dictionary with source metadata or None if not found
    """
    result = con.execute(
        "SELECT * FROM duckmart_sources WHERE object_id = ?", [object_id]
    ).fetchone()

    if result:
        columns = [
            "object_id",
            "object_type",
            "file_path",
            "last_mtime",
            "last_checked",
            "row_count",
        ]
        return dict(zip(columns, result))
    return None
