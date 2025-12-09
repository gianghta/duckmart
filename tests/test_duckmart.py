import pytest
import time
import datetime
from pathlib import Path
from unittest.mock import patch, Mock
import pandas as pd

from duckmart import normalize_sql, compute_template_id, OperationMode
from duckmart.schema import get_active_views


class TestFileRegistration:
    """Tests for file loading and registration."""

    def test_register_parquet_file(self, controller, sample_parquet):
        """Test loading Parquet files."""
        table_name = controller.register_file(sample_parquet)

        assert table_name == "lineitem_part1"
        assert "lineitem_part1.parquet" in controller.registered_files
        assert controller.registered_files["lineitem_part1.parquet"] == "lineitem_part1"

        # Verify table exists in database
        result = controller.con.execute(
            "SELECT COUNT(*) FROM lineitem_part1"
        ).fetchone()
        assert result[0] > 0

    def test_register_csv_file(self, controller, sample_csv):
        """Test loading CSV files."""
        table_name = controller.register_file(sample_csv)

        assert table_name == "lineitem_part2"
        assert "lineitem_part2.csv" in controller.registered_files

        # Verify table exists
        result = controller.con.execute(
            "SELECT COUNT(*) FROM lineitem_part2"
        ).fetchone()
        assert result[0] > 0

    def test_register_excel_file(self, controller, sample_excel):
        """Test loading Excel files."""
        table_name = controller.register_file(sample_excel)

        assert table_name == "orders"
        assert "orders.xlsx" in controller.registered_files

        # Verify table exists
        result = controller.con.execute("SELECT COUNT(*) FROM orders").fetchone()
        assert result[0] > 0

    def test_register_nonexistent_file(self, controller):
        """Test that registering nonexistent file raises error."""
        with pytest.raises(FileNotFoundError):
            controller.register_file("nonexistent.parquet")

    def test_register_unsupported_format(self, controller, tmp_path):
        """Test that unsupported file formats raise error."""
        dummy_file = tmp_path / "test.json"
        dummy_file.write_text('{"test": "data"}')

        with pytest.raises(RuntimeError, match="Failed to register"):
            controller.register_file(str(dummy_file))


class TestSchemaGeneration:
    """Tests for schema summary generation."""

    def test_empty_schema(self, controller):
        """Test schema summary with no tables."""
        schema = controller.get_schema_summary()
        assert "No tables or views available" in schema

    def test_schema_with_tables(self, controller, sample_parquet):
        """Test schema summary after loading data."""
        controller.register_file(sample_parquet)
        schema = controller.get_schema_summary()

        assert "Available Tables:" in schema
        assert "lineitem_part1" in schema
        assert "rows" in schema

    def test_schema_with_views(self, controller, sample_parquet):
        """Test schema summary includes views."""
        controller.register_file(sample_parquet)

        # Create a test view
        controller.con.execute(
            """
            CREATE VIEW test_view AS
            SELECT l_returnflag, COUNT(*) as count
            FROM lineitem_part1
            GROUP BY l_returnflag
        """
        )

        schema = controller.get_schema_summary()
        assert "Materialized Views:" in schema
        assert "test_view" in schema


class TestQueryNormalization:
    """Tests for SQL query normalization."""

    def test_normalize_removes_whitespace(self):
        """Test that normalization collapses whitespace."""
        query = "SELECT   *   FROM    table1"
        normalized = normalize_sql(query)
        assert "   " not in normalized

    def test_normalize_replaces_literals(self):
        """Test that normalization replaces literals with placeholders."""
        query = "SELECT * FROM table WHERE id = 42 AND name = 'Alice'"
        normalized = normalize_sql(query)
        assert "42" not in normalized
        assert "Alice" not in normalized
        assert "?" in normalized

    def test_normalize_uppercases_keywords(self):
        """Test that normalization uppercases SQL keywords."""
        query = "select * from table where id = 1"
        normalized = normalize_sql(query)
        assert "SELECT" in normalized
        assert "FROM" in normalized
        assert "WHERE" in normalized

    def test_normalize_removes_comments(self):
        """Test that normalization removes SQL comments."""
        query = "SELECT * FROM table -- this is a comment"
        normalized = normalize_sql(query)
        assert "comment" not in normalized

    def test_template_id_consistency(self):
        """Test that same normalized SQL produces same template ID."""
        query1 = "SELECT * FROM table WHERE id = 1"
        query2 = "SELECT * FROM table WHERE id = 2"

        norm1 = normalize_sql(query1)
        norm2 = normalize_sql(query2)

        assert norm1 == norm2  # Same template after normalization

        id1 = compute_template_id(norm1)
        id2 = compute_template_id(norm2)

        assert id1 == id2  # Same template ID


class TestSystemTables:
    """Tests for DuckMart system tables."""

    def test_system_tables_exist(self, controller):
        """Test that system tables are created on initialization."""
        tables = controller.con.execute(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_name LIKE 'duckmart_%'
        """
        ).fetchall()

        table_names = [t[0] for t in tables]
        assert "duckmart_views" in table_names
        assert "duckmart_query_templates" in table_names
        assert "duckmart_sources" in table_names

    def test_source_tracking(self, controller, sample_parquet):
        """Test that sources are tracked when files are loaded."""
        controller.register_file(sample_parquet)

        sources = controller.con.execute(
            """
            SELECT object_id, object_type FROM duckmart_sources
        """
        ).fetchall()

        assert len(sources) >= 1  # At least the file source


class TestLifecycleManagement:
    """Tests for view lifecycle management (invalidation and pruning)."""

    def test_view_invalidation_on_reload(
        self, controller_with_mock_llm, sample_parquet
    ):
        """Test that views are invalidated when source table is reloaded."""
        controller_with_mock_llm.register_file(sample_parquet)

        # Create a view by running a query
        result = controller_with_mock_llm.ask("SELECT * FROM lineitem_part1")

        # Verify view was created
        active_views = get_active_views(controller_with_mock_llm.con)
        assert len(active_views) >= 1

        # Reload the file (should trigger invalidation)
        controller_with_mock_llm.register_file(sample_parquet)

        # Verify views were dropped or marked stale
        logs = controller_with_mock_llm.get_system_logs()
        assert any("Invalidated" in log or "Dropped" in log for log in logs)

    def test_view_pruning_by_ttl(self, controller, sample_parquet):
        """Test that views are pruned after TTL expires."""
        controller.register_file(sample_parquet)

        # Create a view manually
        controller.con.execute(
            """
            CREATE VIEW test_view AS SELECT * FROM lineitem_part1 LIMIT 10
        """
        )

        # Insert into duckmart_views with old timestamp
        old_time = datetime.datetime.now() - datetime.timedelta(minutes=15)
        controller.con.execute(
            """
            INSERT INTO duckmart_views
            (view_name, definition_sql, base_objects, created_at, last_used_at, num_hits, status)
            VALUES (?, ?, ?, ?, ?, ?, 'active')
        """,
            [
                "test_view",
                "CREATE VIEW test_view AS SELECT * FROM lineitem_part1 LIMIT 10",
                '["lineitem_part1"]',
                old_time,
                old_time,
                0,
            ],
        )

        # Run pruning with 10-minute TTL
        pruned = controller.prune_views(ttl_minutes=10)

        # Verify view was pruned
        assert len(pruned) >= 1

    def test_view_not_pruned_if_recently_accessed(
        self, controller_with_mock_llm, sample_parquet
    ):
        """Test that recently accessed views are not pruned."""
        controller_with_mock_llm.register_file(sample_parquet)

        # Create a view
        result = controller_with_mock_llm.ask("SELECT * FROM lineitem_part1")

        # Run pruning immediately (view was just accessed)
        pruned = controller_with_mock_llm.prune_views(ttl_minutes=10)

        # Verify view was NOT pruned (it was just created)
        assert len(pruned) == 0


class TestLLMIntegration:
    """Tests for LLM-guided query optimization with mocked LLM."""

    def test_ask_with_create_view_strategy(
        self, controller_with_mock_llm, sample_parquet
    ):
        """Test query execution with CREATE_VIEW strategy."""
        controller_with_mock_llm.register_file(sample_parquet)

        result = controller_with_mock_llm.ask(
            "SELECT l_returnflag, SUM(l_extendedprice) FROM lineitem_part1 GROUP BY l_returnflag"
        )

        assert "result" in result
        assert "execution_time" in result
        assert result["strategy"] == "CREATE_VIEW"
        assert "reasoning" in result
        assert result.get("ddl") is not None

    def test_ask_without_api_key_returns_raw(self, controller):
        """Test that asking without API key falls back to RAW."""
        controller.register_file
        # Mode is FULL but no LLM, should return RAW with explanation
        controller.con.execute("CREATE TABLE test_table AS SELECT 1 as id")
        result = controller.ask("SELECT * FROM test_table")

        assert result["strategy"] == "RAW"
        assert "LLM" in result["reasoning"] or "not configured" in result["reasoning"]


class TestOperationModes:
    """Tests for different operation modes."""

    def test_mode_off_executes_raw(self, controller, sample_parquet):
        """Test that OFF mode executes queries without optimization."""
        controller.register_file(sample_parquet)
        controller.set_mode("off")

        result = controller.ask("SELECT COUNT(*) FROM lineitem_part1")

        assert result["strategy"] == "RAW"
        assert controller.config.enabled_mode == OperationMode.OFF

    def test_mode_advisory_shows_recommendations(
        self, controller_with_mock_llm, sample_parquet
    ):
        """Test that ADVISORY mode shows recommendations but doesn't apply."""
        controller_with_mock_llm.register_file(sample_parquet)
        controller_with_mock_llm.set_mode("advisory")

        result = controller_with_mock_llm.ask("SELECT * FROM lineitem_part1")

        assert result["strategy"] == "RAW"  # Executes raw
        assert "recommended_strategy" in result  # But shows recommendation

    def test_mode_full_applies_optimization(
        self, controller_with_mock_llm, sample_parquet
    ):
        """Test that FULL mode applies optimizations."""
        controller_with_mock_llm.register_file(sample_parquet)
        controller_with_mock_llm.set_mode("full")

        result = controller_with_mock_llm.ask("SELECT * FROM lineitem_part1")

        assert result["strategy"] == "CREATE_VIEW"


class TestViewStatistics:
    """Tests for view statistics and metadata tracking."""

    def test_get_view_count_empty(self, controller):
        """Test view count when no views exist."""
        assert controller.get_view_count() == 0

    def test_get_view_count_with_views(self, controller, sample_parquet):
        """Test view count after creating views."""
        controller.register_file(sample_parquet)

        controller.con.execute(
            "CREATE VIEW view1 AS SELECT * FROM lineitem_part1 LIMIT 10"
        )
        controller.con.execute(
            "CREATE VIEW view2 AS SELECT * FROM lineitem_part1 LIMIT 20"
        )

        # Insert into duckmart_views
        now = datetime.datetime.now()
        controller.con.execute(
            """
            INSERT INTO duckmart_views (view_name, definition_sql, created_at, status)
            VALUES ('view1', 'CREATE VIEW view1 AS SELECT * FROM lineitem_part1 LIMIT 10', ?, 'active'),
                   ('view2', 'CREATE VIEW view2 AS SELECT * FROM lineitem_part1 LIMIT 20', ?, 'active')
        """,
            [now, now],
        )

        assert controller.get_view_count() == 2

    def test_get_view_statistics_empty(self, controller):
        """Test view statistics when no views exist."""
        stats = controller.get_view_statistics()
        assert isinstance(stats, pd.DataFrame)
        assert len(stats) == 0

    def test_get_template_statistics(self, controller_with_mock_llm, sample_parquet):
        """Test template statistics after running queries."""
        controller_with_mock_llm.register_file(sample_parquet)

        # Run a query to create a template entry
        controller_with_mock_llm.ask("SELECT * FROM lineitem_part1")

        stats = controller_with_mock_llm.get_template_statistics()
        assert isinstance(stats, pd.DataFrame)
        # Template may or may not be recorded depending on implementation


class TestSystemLogs:
    """Tests for system logging functionality."""

    def test_system_logs_empty(self, controller):
        """Test that system logs start empty."""
        logs = controller.get_system_logs()
        assert len(logs) == 0

    def test_system_logs_record_events(self, controller, sample_parquet):
        """Test that events are logged."""
        controller.register_file(sample_parquet)

        logs = controller.get_system_logs()
        assert len(logs) > 0  # Should have logged the file load

    def test_clear_system_logs(self, controller):
        """Test clearing system logs."""
        controller.system_logs.append("Test log 1")
        controller.system_logs.append("Test log 2")

        assert len(controller.get_system_logs()) == 2

        controller.clear_system_logs()
        assert len(controller.get_system_logs()) == 0

    def test_get_system_logs_limit(self, controller):
        """Test that get_system_logs respects the limit parameter."""
        for i in range(50):
            controller.system_logs.append(f"Log {i}")

        logs = controller.get_system_logs(last_n=10)
        assert len(logs) == 10


class TestDatabaseOperations:
    """Tests for direct database operations."""

    def test_query_execution(self, controller, sample_parquet):
        """Test basic query execution."""
        controller.register_file(sample_parquet)

        result = controller.con.execute(
            "SELECT COUNT(*) as count FROM lineitem_part1"
        ).fetchdf()

        assert isinstance(result, pd.DataFrame)
        assert "count" in result.columns
        assert result["count"][0] > 0

    def test_view_creation_and_query(self, controller, sample_parquet):
        """Test creating and querying views."""
        controller.register_file(sample_parquet)

        controller.con.execute(
            """
            CREATE VIEW test_aggregation AS
            SELECT l_returnflag, COUNT(*) as count, SUM(l_extendedprice) as total
            FROM lineitem_part1
            GROUP BY l_returnflag
        """
        )

        result = controller.con.execute("SELECT * FROM test_aggregation").fetchdf()

        assert len(result) > 0
        assert "l_returnflag" in result.columns
        assert "count" in result.columns
        assert "total" in result.columns

    def test_multiple_file_formats(
        self, controller, sample_parquet, sample_csv, sample_excel
    ):
        """Test loading multiple file formats simultaneously."""
        controller.register_file(sample_parquet)
        controller.register_file(sample_csv)
        controller.register_file(sample_excel)

        tables = controller.con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'BASE TABLE'"
        ).fetchall()

        table_names = [t[0] for t in tables]
        assert "lineitem_part1" in table_names
        assert "lineitem_part2" in table_names
        assert "orders" in table_names


class TestConfiguration:
    """Tests for configuration management."""

    def test_config_defaults(self, controller):
        """Test default configuration values."""
        config = controller.get_config()

        assert config["enabled_mode"] == "full"
        assert config["min_ttl_minutes"] == 10
        assert config["min_speedup_threshold"] == 2.0

    def test_config_mode_change(self, controller):
        """Test changing operation mode."""
        controller.set_mode("off")
        assert controller.config.enabled_mode == OperationMode.OFF

        controller.set_mode("advisory")
        assert controller.config.enabled_mode == OperationMode.ADVISORY

        controller.set_mode("full")
        assert controller.config.enabled_mode == OperationMode.FULL


class TestLifecycleStats:
    """Tests for lifecycle statistics."""

    def test_lifecycle_stats_empty(self, controller):
        """Test lifecycle stats with no views."""
        stats = controller.get_lifecycle_stats()

        assert "view_counts" in stats
        assert "memory_usage_mb" in stats
        assert stats["memory_usage_mb"] == 0

    def test_lifecycle_stats_with_views(self, controller, sample_parquet):
        """Test lifecycle stats after creating views."""
        controller.register_file(sample_parquet)

        # Create a view and register it
        controller.con.execute(
            "CREATE VIEW test_view AS SELECT * FROM lineitem_part1 LIMIT 100"
        )

        now = datetime.datetime.now()
        controller.con.execute(
            """
            INSERT INTO duckmart_views
            (view_name, definition_sql, created_at, num_hits, est_bytes, avg_speedup, status)
            VALUES ('test_view', 'CREATE VIEW test_view AS SELECT * FROM lineitem_part1 LIMIT 100',
                    ?, 5, 10000, 3.5, 'active')
        """,
            [now],
        )

        stats = controller.get_lifecycle_stats()

        assert stats["view_counts"].get("active", 0) >= 1
        assert stats["total_hits"] >= 5
