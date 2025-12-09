import pytest
from pathlib import Path
from unittest.mock import Mock, MagicMock, patch
import pandas as pd

from duckmart import DuckMartController, DuckMartConfig, OperationMode
from duckmart.schema import reset_system_tables


@pytest.fixture
def controller():
    """Create a DuckMartController instance without OpenAI API key."""
    config = DuckMartConfig(
        enabled_mode=OperationMode.FULL,
        min_ttl_minutes=10,
        min_speedup_threshold=2.0,
        maintenance_interval_queries=100,  # Disable auto-maintenance in tests
    )
    return DuckMartController(config=config)


def create_mock_llm_response(user_message: str) -> Mock:
    """Create a mock LLM response based on the query content."""
    mock_response = Mock()
    mock_response.choices = [Mock()]

    # If lineitem_part1 in query, create aggregation view
    if "lineitem_part1" in user_message:
        mock_response.choices[
            0
        ].message.content = """{
            "strategy": "CREATE_VIEW",
            "reason": "Test reasoning for aggregation query",
            "view_sql": "CREATE VIEW test_view_agg AS SELECT l_returnflag, COUNT(*) as cnt, SUM(l_extendedprice) as total FROM lineitem_part1 GROUP BY l_returnflag",
            "query_sql": "SELECT * FROM test_view_agg",
            "base_objects": ["lineitem_part1"],
            "view_name": "test_view_agg",
            "expected_benefit": "10x speedup"
        }"""
    else:
        mock_response.choices[
            0
        ].message.content = """{
            "strategy": "RAW",
            "reason": "Simple query, no view needed",
            "view_sql": null,
            "query_sql": "SELECT 1",
            "base_objects": [],
            "view_name": null
        }"""

    return mock_response


@pytest.fixture
def controller_with_mock_llm():
    """Create a DuckMartController instance with mocked OpenAI client."""
    config = DuckMartConfig(
        enabled_mode=OperationMode.FULL,
        min_ttl_minutes=10,
        min_speedup_threshold=2.0,
        maintenance_interval_queries=100,  # Disable auto-maintenance in tests
    )

    # Create controller without API key first
    ctrl = DuckMartController(config=config)

    # Create a mock OpenAI client
    mock_client = MagicMock()

    def mock_create(*args, **kwargs):
        messages = kwargs.get("messages", [])
        user_message = next((m["content"] for m in messages if m["role"] == "user"), "")
        return create_mock_llm_response(user_message)

    mock_client.chat.completions.create.side_effect = mock_create

    # Set the mock client on the advisor
    ctrl.advisor.client = mock_client

    return ctrl


# Backwards compatibility aliases
@pytest.fixture
def advisor(controller):
    """Backwards compatibility alias for controller."""
    return controller


@pytest.fixture
def advisor_with_mock_llm(controller_with_mock_llm):
    """Backwards compatibility alias for controller_with_mock_llm."""
    return controller_with_mock_llm


@pytest.fixture
def sample_data_dir():
    """Return path to data directory, skip if not exists."""
    data_dir = Path("data")
    if not data_dir.exists():
        pytest.skip("Data directory not found. Run 'python setup_data.py' first.")
    return data_dir


@pytest.fixture
def sample_parquet(sample_data_dir):
    """Return path to sample Parquet file."""
    parquet_file = sample_data_dir / "lineitem_part1.parquet"
    if not parquet_file.exists():
        pytest.skip("Sample Parquet file not found. Run 'python setup_data.py' first.")
    return str(parquet_file)


@pytest.fixture
def sample_csv(sample_data_dir):
    """Return path to sample CSV file."""
    csv_file = sample_data_dir / "lineitem_part2.csv"
    if not csv_file.exists():
        pytest.skip("Sample CSV file not found. Run 'python setup_data.py' first.")
    return str(csv_file)


@pytest.fixture
def sample_excel(sample_data_dir):
    """Return path to sample Excel file."""
    excel_file = sample_data_dir / "orders.xlsx"
    if not excel_file.exists():
        pytest.skip("Sample Excel file not found. Run 'python setup_data.py' first.")
    return str(excel_file)
