"""
Monitor: Query normalization and template detection.
"""

import hashlib
import re
from datetime import datetime
from typing import Optional

import duckdb


def normalize_sql(query: str) -> str:
    """
    Normalize a SQL query to a canonical template form.

    Transformations:
    - Strip comments (both -- and /* */ styles)
    - Normalize whitespace (collapse multiple spaces, trim)
    - Canonicalize keyword casing (uppercase)
    - Replace literal constants with placeholders:
      - Numbers: 42 -> ?
      - Strings: 'Alice' -> ?
      - Dates/timestamps in quotes -> ?

    Args:
        query: Raw SQL query string

    Returns:
        Normalized SQL template string
    """
    sql = query

    sql = re.sub(r"--[^\n]*", "", sql)  # single-line comments
    sql = re.sub(r"/\*.*?\*/", "", sql, flags=re.DOTALL)  # multi-line comments
    sql = re.sub(
        r"\s+", " ", sql
    ).strip()  # collapse multiple spaces/newlines/tabs to single space

    # Replace string literals with placeholder
    # Handles both single and double quoted strings
    sql = re.sub(r"'[^']*'", "?", sql)
    sql = re.sub(r'"[^"]*"', "?", sql)

    # Replace numeric literals with placeholder
    # Match integers and decimals, but not identifiers like column_1
    sql = re.sub(r"\b\d+\.?\d*\b", "?", sql)

    # Canonicalize SQL keywords to uppercase
    keywords = [
        "SELECT",
        "FROM",
        "WHERE",
        "AND",
        "OR",
        "NOT",
        "IN",
        "LIKE",
        "BETWEEN",
        "IS",
        "NULL",
        "TRUE",
        "FALSE",
        "AS",
        "ON",
        "JOIN",
        "LEFT",
        "RIGHT",
        "INNER",
        "OUTER",
        "FULL",
        "CROSS",
        "UNION",
        "ALL",
        "DISTINCT",
        "GROUP",
        "BY",
        "HAVING",
        "ORDER",
        "ASC",
        "DESC",
        "LIMIT",
        "OFFSET",
        "INSERT",
        "INTO",
        "VALUES",
        "UPDATE",
        "SET",
        "DELETE",
        "CREATE",
        "DROP",
        "ALTER",
        "TABLE",
        "VIEW",
        "INDEX",
        "IF",
        "EXISTS",
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "END",
        "CAST",
        "SUM",
        "AVG",
        "COUNT",
        "MIN",
        "MAX",
        "OVER",
        "PARTITION",
        "WINDOW",
        "ROWS",
        "RANGE",
        "UNBOUNDED",
        "PRECEDING",
        "FOLLOWING",
        "CURRENT",
        "ROW",
        "WITH",
        "RECURSIVE",
        "NULLS",
        "FIRST",
        "LAST",
        "EXCEPT",
        "INTERSECT",
        "USING",
        "NATURAL",
        "REPLACE",
        "FILTER",
    ]

    for kw in keywords:
        # Match keyword as whole word (case insensitive), replace with uppercase
        pattern = r"\b" + kw + r"\b"
        sql = re.sub(pattern, kw, sql, flags=re.IGNORECASE)

    return sql


def compute_template_id(normalized_sql: str) -> str:
    """
    Compute a stable hash ID for a normalized SQL template.

    Args:
        normalized_sql: Normalized SQL string

    Returns:
        Hex digest of SHA-256 hash (first 16 chars for brevity)
    """
    return hashlib.sha256(normalized_sql.encode()).hexdigest()[:16]


def log_query(
    con: duckdb.DuckDBPyConnection,
    raw_sql: str,
    latency_ms: float,
    strategy: str,
    associated_view: Optional[str] = None,
) -> str:
    """
    Log a query execution to the templates table.

    Args:
        con: DuckDB connection
        raw_sql: Original SQL query
        latency_ms: Execution latency in milliseconds
        strategy: Strategy used ('RAW', 'CREATE_VIEW', 'USE_VIEW')
        associated_view: Optional view name if strategy involves a view

    Returns:
        template_id of the logged query
    """
    normalized = normalize_sql(raw_sql)
    template_id = compute_template_id(normalized)
    now = datetime.now()

    # Check if template exists
    existing = con.execute(
        "SELECT template_id, total_count, avg_latency_ms FROM duckmart_query_templates WHERE template_id = ?",
        [template_id],
    ).fetchone()

    if existing:
        # Update existing template
        _, total_count, avg_latency = existing
        new_count = total_count + 1
        # Running average
        new_avg = ((avg_latency or 0) * total_count + latency_ms) / new_count

        con.execute(
            """
            UPDATE duckmart_query_templates
            SET total_count = ?,
                avg_latency_ms = ?,
                last_seen_at = ?,
                last_strategy = ?,
                associated_view = COALESCE(?, associated_view)
            WHERE template_id = ?
        """,
            [new_count, new_avg, now, strategy, associated_view, template_id],
        )
    else:
        # Insert new template
        con.execute(
            """
            INSERT INTO duckmart_query_templates
            (template_id, normalized_sql, example_sql, total_count, avg_latency_ms, last_seen_at, last_strategy, associated_view)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
            [
                template_id,
                normalized,
                raw_sql,
                1,
                latency_ms,
                now,
                strategy,
                associated_view,
            ],
        )

    return template_id


def get_template_stats(
    con: duckdb.DuckDBPyConnection, template_id: str
) -> Optional[dict]:
    """
    Get statistics for a query template.

    Args:
        con: DuckDB connection
        template_id: Template hash ID

    Returns:
        Dictionary with template stats or None if not found
    """
    result = con.execute(
        """
        SELECT template_id, normalized_sql, example_sql, total_count,
               avg_latency_ms, last_seen_at, last_strategy, associated_view
        FROM duckmart_query_templates
        WHERE template_id = ?
    """,
        [template_id],
    ).fetchone()

    if result:
        return {
            "template_id": result[0],
            "normalized_sql": result[1],
            "example_sql": result[2],
            "total_count": result[3],
            "avg_latency_ms": result[4],
            "last_seen_at": result[5],
            "last_strategy": result[6],
            "associated_view": result[7],
        }
    return None


def find_similar_template(
    con: duckdb.DuckDBPyConnection, normalized_sql: str
) -> Optional[dict]:
    """
    Find a template that matches the given normalized SQL.

    Args:
        con: DuckDB connection
        normalized_sql: Normalized SQL to match

    Returns:
        Template dict if found, None otherwise
    """
    template_id = compute_template_id(normalized_sql)
    return get_template_stats(con, template_id)


def get_recurring_templates(
    con: duckdb.DuckDBPyConnection, min_count: int = 2
) -> list[dict]:
    """
    Get templates that have been executed multiple times.

    Args:
        con: DuckDB connection
        min_count: Minimum execution count to be considered recurring

    Returns:
        List of template dictionaries
    """
    results = con.execute(
        """
        SELECT template_id, normalized_sql, example_sql, total_count,
               avg_latency_ms, last_seen_at, last_strategy, associated_view
        FROM duckmart_query_templates
        WHERE total_count >= ?
        ORDER BY total_count DESC
    """,
        [min_count],
    ).fetchall()

    return [
        {
            "template_id": r[0],
            "normalized_sql": r[1],
            "example_sql": r[2],
            "total_count": r[3],
            "avg_latency_ms": r[4],
            "last_seen_at": r[5],
            "last_strategy": r[6],
            "associated_view": r[7],
        }
        for r in results
    ]


def get_all_templates(con: duckdb.DuckDBPyConnection, limit: int = 100) -> list[dict]:
    """
    Get all query templates.

    Args:
        con: DuckDB connection
        limit: Maximum number of templates to return

    Returns:
        List of template dictionaries
    """
    results = con.execute(
        """
        SELECT template_id, normalized_sql, example_sql, total_count,
               avg_latency_ms, last_seen_at, last_strategy, associated_view
        FROM duckmart_query_templates
        ORDER BY last_seen_at DESC
        LIMIT ?
    """,
        [limit],
    ).fetchall()

    return [
        {
            "template_id": r[0],
            "normalized_sql": r[1],
            "example_sql": r[2],
            "total_count": r[3],
            "avg_latency_ms": r[4],
            "last_seen_at": r[5],
            "last_strategy": r[6],
            "associated_view": r[7],
        }
        for r in results
    ]
