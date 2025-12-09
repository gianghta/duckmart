"""
Advisor: LLM-based decision engine for MV optimization.
"""

import json
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional

import duckdb
from openai import OpenAI

from .config import DuckMartConfig
from .schema import get_active_views


class Strategy(Enum):
    """Query execution strategies."""

    RAW = "RAW"
    CREATE_VIEW = "CREATE_VIEW"
    USE_VIEW = "USE_VIEW"


@dataclass
class AdvisorDecision:
    """
    Structured decision from the LLM advisor.

    Attributes:
        strategy: Execution strategy to use
        view_name: Name of view to create or use (if applicable)
        view_sql: DDL for view creation (if CREATE_VIEW)
        query_sql: SQL query to execute
        base_objects: List of tables/files the view depends on
        expected_benefit: Expected speedup description
        reason: Natural language explanation
        raw_response: Original LLM response (for debugging)
    """

    strategy: Strategy
    view_name: Optional[str]
    view_sql: Optional[str]
    query_sql: str
    base_objects: list[str]
    expected_benefit: Optional[str]
    reason: str
    raw_response: Optional[dict] = None

    def is_valid(self) -> bool:
        """Check if the decision is valid and complete."""
        if self.strategy == Strategy.CREATE_VIEW:
            if not self.view_sql or not self.view_name:
                return False
            if not self._is_safe_identifier(self.view_name):
                return False
        elif self.strategy == Strategy.USE_VIEW:
            if not self.view_name:
                return False

        return bool(self.query_sql)

    @staticmethod
    def _is_safe_identifier(name: str) -> bool:
        """Check if a name is a safe SQL identifier"""
        return bool(
            re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*$", name)
        )  # Allow alphanumeric and underscores only


def build_advisor_prompt(
    user_query: str, schema_summary: str, view_stats: list[dict], config: DuckMartConfig
) -> str:
    """
    Build the prompt for the LLM advisor.

    Args:
        user_query: User's SQL query
        schema_summary: Current database schema description
        view_stats: Statistics about active views
        config: DuckMart configuration

    Returns:
        Formatted prompt string
    """
    # Format view stats for context
    view_context = ""
    if view_stats:
        view_lines = []
        for v in view_stats[:10]:  # Limit to 10 views
            view_lines.append(
                f"  - {v['view_name']}: hits={v.get('num_hits', 0)}, "
                f"speedup={v.get('avg_speedup', 'N/A')}, "
                f"last_used={v.get('last_used_at', 'N/A')}"
            )
        view_context = "\n## Active Views:\n" + "\n".join(view_lines)

    return f"""You are an intelligent database query optimizer for DuckMart, a self-driving materialized view manager.

Your job is to analyze the user's SQL query and decide the optimal execution strategy.

## Current Database Schema:
{schema_summary}
{view_context}

## User Query:
{user_query}

## Decision Strategies:

1. **CREATE_VIEW**: Create a new materialized view when:
   - Query involves aggregations (GROUP BY, SUM, AVG, COUNT, etc.) on large tables
   - No suitable existing view can answer the query
   - Expected speedup is significant (target: >{config.min_speedup_threshold}x)

2. **USE_VIEW**: Reuse an existing view when:
   - An active view can answer the query (exactly or with minor filtering)
   - The view's grouping/aggregation matches the query needs

3. **RAW**: Execute directly on base tables when:
   - Query is simple (no aggregations, just filtering/projection)
   - Query is very ad-hoc and unlikely to repeat
   - Query result set would be too large to benefit from caching

## Preferences:
- PREFER creating views for aggregation queries (GROUP BY, SUM, AVG, COUNT, etc.)
- When multiple tables exist with similar schemas (e.g., part1, part2), consider UNION views
- View names should be descriptive (e.g., view_revenue_by_flag, view_customer_orders)
- View names must be valid SQL identifiers (alphanumeric + underscore, starting with letter)

## Output Format (strict JSON):
{{
  "strategy": "CREATE_VIEW" | "USE_VIEW" | "RAW",
  "view_name": "mv_name_if_any_or_null",
  "view_sql": "CREATE VIEW ... AS SELECT ...",
  "query_sql": "SELECT ...",
  "base_objects": ["table1", "table2"],
  "expected_benefit": "cold: 250ms, warm: 10ms, ~25x speedup",
  "reason": "natural language explanation for user"
}}

## Requirements:
- "strategy" is MANDATORY
- "view_sql" is required for CREATE_VIEW (the DDL to create the view)
- "query_sql" is MANDATORY (the SQL to actually execute after any MV changes)
  - For CREATE_VIEW: query_sql should SELECT from the new view (e.g., "SELECT * FROM view_name")
  - For USE_VIEW: query_sql should SELECT from the existing view (e.g., "SELECT * FROM existing_view_name")
  - For RAW: query_sql should be the original user query
- "base_objects" should list ALL base tables referenced
- "view_name" is required for CREATE_VIEW and USE_VIEW strategies
- Ensure all SQL is valid DuckDB syntax
- If strategy is RAW, set view_sql and view_name to null

## Important Notes:
- When using USE_VIEW strategy, the query_sql MUST query the VIEW, not the base tables
- The view already contains aggregated data, so query_sql should just SELECT from it
- Example: If view has GROUP BY l_returnflag, query_sql should be "SELECT * FROM view_name" or filter on it
"""


def parse_advisor_response(response_text: str, original_query: str) -> AdvisorDecision:
    """
    Parse the LLM response into a structured decision.

    Args:
        response_text: JSON response from LLM
        original_query: Original user query (for fallback)

    Returns:
        AdvisorDecision object

    Raises:
        ValueError: If response cannot be parsed
    """
    try:
        data = json.loads(response_text)
    except json.JSONDecodeError as e:
        raise ValueError(f"Invalid JSON response: {e}")

    strategy_str = data.get("strategy", "RAW").upper()
    try:
        strategy = Strategy(strategy_str)
    except ValueError:
        strategy = Strategy.RAW

    return AdvisorDecision(
        strategy=strategy,
        view_name=data.get("view_name"),
        view_sql=data.get("view_sql"),
        query_sql=data.get("query_sql", original_query),
        base_objects=data.get("base_objects", []),
        expected_benefit=data.get("expected_benefit"),
        reason=data.get("reason", "No reasoning provided"),
        raw_response=data,
    )


def validate_sql(
    con: duckdb.DuckDBPyConnection, sql: str
) -> tuple[bool, Optional[str]]:
    """
    Validate SQL syntax using EXPLAIN.

    Args:
        con: DuckDB connection
        sql: SQL statement to validate

    Returns:
        Tuple of (is_valid, error_message)
    """
    try:
        con.execute(f"EXPLAIN {sql}")
        return True, None
    except Exception as e:
        return False, str(e)


def get_schema_summary(con: duckdb.DuckDBPyConnection) -> str:
    """
    Get a text summary of all tables and views in the database.

    Args:
        con: DuckDB connection

    Returns:
        Formatted schema description for LLM context
    """
    schema_parts = []

    # Get all tables (excluding system tables)
    tables_query = """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'main'
          AND table_type = 'BASE TABLE'
          AND table_name NOT LIKE 'duckmart_%'
          AND table_name NOT LIKE '%_temp'
        ORDER BY table_name
    """
    tables = con.execute(tables_query).fetchall()

    if tables:
        schema_parts.append("## Available Tables:")
        for (table_name,) in tables:
            # Get column info
            cols = con.execute(
                f"""
                SELECT column_name, data_type
                FROM information_schema.columns
                WHERE table_name = '{table_name}'
                ORDER BY ordinal_position
            """
            ).fetchall()

            col_info = ", ".join([f"{name} ({dtype})" for name, dtype in cols])
            row_count = con.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0]

            schema_parts.append(f"- **{table_name}** ({row_count:,} rows): {col_info}")

    # Get all views (excluding system views)
    views_query = """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'main'
          AND table_type = 'VIEW'
          AND table_name NOT LIKE 'duckmart_%'
        ORDER BY table_name
    """
    views = con.execute(views_query).fetchall()

    if views:
        schema_parts.append("\n## Materialized Views:")
        for (view_name,) in views:
            # Get view definition
            view_def = con.execute(
                f"""
                SELECT sql FROM duckdb_views()
                WHERE view_name = '{view_name}'
            """
            ).fetchone()

            if view_def:
                # Truncate long definitions
                definition = view_def[0]
                if len(definition) > 200:
                    definition = definition[:200] + "..."
                schema_parts.append(f"- **{view_name}**: `{definition}`")

    return "\n".join(schema_parts) if schema_parts else "No tables or views available."


class Advisor:
    """
    LLM-based advisor for MV optimization decisions.
    """

    def __init__(
        self,
        con: duckdb.DuckDBPyConnection,
        config: DuckMartConfig,
        openai_api_key: Optional[str] = None,
    ):
        """
        Initialize the advisor.

        Args:
            con: DuckDB connection
            config: DuckMart configuration
            openai_api_key: OpenAI API key
        """
        self.con = con
        self.config = config
        self.client = OpenAI(api_key=openai_api_key) if openai_api_key else None

    def get_decision(self, user_query: str) -> AdvisorDecision:
        """
        Get optimization decision for a query.

        Args:
            user_query: User's SQL query

        Returns:
            AdvisorDecision with recommended strategy

        Raises:
            RuntimeError: If OpenAI client not configured
        """
        if not self.client:
            # Fallback to RAW decision if no LLM available
            return AdvisorDecision(
                strategy=Strategy.RAW,
                view_name=None,
                view_sql=None,
                query_sql=user_query,
                base_objects=[],
                expected_benefit=None,
                reason="LLM not configured, executing raw query",
            )

        # Build context
        schema = get_schema_summary(self.con)
        view_stats = get_active_views(self.con)
        prompt = build_advisor_prompt(user_query, schema, view_stats, self.config)

        try:
            # Call OpenAI API
            response = self.client.chat.completions.create(
                model=self.config.openai_model,
                messages=[
                    {
                        "role": "system",
                        "content": "You are a database query optimizer. Always respond with valid JSON.",
                    },
                    {"role": "user", "content": prompt},
                ],
                response_format={"type": "json_object"},
                temperature=self.config.openai_temperature,
            )

            response_text = response.choices[0].message.content
            decision = parse_advisor_response(response_text, user_query)

            # Validate the decision
            if decision.strategy == Strategy.CREATE_VIEW:
                if decision.view_sql:
                    is_valid, error = validate_sql(
                        self.con,
                        decision.view_sql.replace(
                            "CREATE VIEW", "CREATE OR REPLACE VIEW"
                        ),
                    )
                    if not is_valid:
                        # Fall back to RAW on invalid DDL
                        return AdvisorDecision(
                            strategy=Strategy.RAW,
                            view_name=None,
                            view_sql=None,
                            query_sql=user_query,
                            base_objects=[],
                            expected_benefit=None,
                            reason=f"Fallback to RAW: Invalid view DDL - {error}",
                        )
                # Skip query_sql validation for CREATE_VIEW since it references
                # the view that will be created by the actuator
            elif decision.strategy == Strategy.USE_VIEW:
                # Skip query_sql validation for USE_VIEW since it may reference
                # views or use view-specific column names
                pass
            elif decision.query_sql:
                # Only validate query_sql for RAW strategy
                is_valid, error = validate_sql(self.con, decision.query_sql)
                if not is_valid:
                    # Fall back to original query
                    decision = AdvisorDecision(
                        strategy=Strategy.RAW,
                        view_name=None,
                        view_sql=None,
                        query_sql=user_query,
                        base_objects=[],
                        expected_benefit=None,
                        reason=f"Fallback to RAW: Invalid query SQL - {error}",
                    )

            return decision

        except Exception as e:
            # Fallback to RAW on any error
            return AdvisorDecision(
                strategy=Strategy.RAW,
                view_name=None,
                view_sql=None,
                query_sql=user_query,
                base_objects=[],
                expected_benefit=None,
                reason=f"Fallback to RAW: LLM error - {str(e)}",
            )
