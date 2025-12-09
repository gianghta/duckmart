# DuckMart: Self-Driving Materialized Views for DuckDB

**An LLM-powered materialized view manager that automatically optimizes analytical queries on raw data files.**

DuckMart solves a common analytics problem: analysts want to quickly explore data without setting up infrastructure, but repeatedly scanning raw files is slow. DuckMart uses an LLM to automatically decide when to create materialized views, reuse existing views, or scan raw data—and manages view lifecycles to ensure correctness and prevent memory bloat.

## Features

- **LLM-Driven Optimization**: Uses GPT-4o-mini to analyze queries and decide optimal execution strategies
- **Multi-Format Support**: Query Parquet, CSV, and Excel files directly without ETL
- **Automatic View Creation**: Creates materialized views for aggregation queries automatically
- **Intelligent Reuse**: Recognizes when existing views can answer new queries
- **Lifecycle Management**: Invalidates stale views when data changes, prunes unused views based on TTL
- **Full Transparency**: Every decision is explained in plain language with metrics tracked
- **Interactive UI**: Streamlit-based chat interface for natural query exploration

## Quick Start

### Prerequisites

- Python 3.9 or higher
- DuckDB installed locally
- OpenAI API key (for LLM-powered optimization)
- [uv](https://github.com/astral-sh/uv) package manager (recommended) or pip

### Installation

**Option 1: Using uv (recommended)**
```bash
# Clone the repository
git clone https://github.com/yourusername/duckmart.git
cd duckmart

# Install dependencies
uv sync
```

**Option 2: Using pip**
```bash
# Clone the repository
git clone https://github.com/yourusername/duckmart.git
cd duckmart

# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### Configuration

Create a `.env` file in the project root:

```bash
OPENAI_API_KEY=your-api-key-here
OPENAI_MODEL=gpt-4o-mini
```

### Generate Sample Data

```bash
# Using uv
uv run python setup_data.py

# Using pip
python setup_data.py
```

This generates TPC-H benchmark data (scale factor 0.1) in the `data/` directory:
- `lineitem_part1.parquet` (~300K rows)
- `lineitem_part2.csv` (~300K rows)
- `orders.xlsx` (~15K rows)
- `customer.parquet` (~15K rows)

### Run the Application

```bash
# Using uv
uv run streamlit run app.py

# Using pip
streamlit run app.py
```

The application will open at `http://localhost:8501`

## Usage

### Basic Workflow

1. **Load Data**: Click "Load Data" button and select files from the `data/` directory
2. **Run Queries**: Type SQL queries in the chat interface
3. **Watch DuckMart Work**:
   - In FULL mode, DuckMart automatically creates/reuses views
   - View the "Active Views" panel to see created views and metrics
   - Check execution times to see speedups

### Operation Modes

DuckMart supports three operation modes (toggle in sidebar):

- **OFF**: Execute all queries directly on raw data (baseline)
- **ADVISORY**: LLM suggests optimizations but doesn't apply them (dry-run mode)
- **FULL**: Full self-driving mode with automatic view creation and reuse

### Example Session

```sql
-- Load lineitem_part1.parquet first via UI

-- Query 1: Aggregation query
SELECT l_returnflag, SUM(l_extendedprice) as revenue
FROM lineitem_part1
GROUP BY l_returnflag;
-- → DuckMart creates a materialized view
-- → Execution: ~3.5ms

-- Query 2: Similar query with filter
SELECT l_returnflag, SUM(l_extendedprice) as revenue
FROM lineitem_part1
WHERE l_shipdate > '1995-01-01'
GROUP BY l_returnflag;
-- → DuckMart reuses existing view with filter
-- → Execution: ~0.2ms (18x faster!)

-- Reload lineitem_part1.parquet via UI
-- → DuckMart automatically invalidates dependent views

-- Query 3: Run the original query again
-- → DuckMart creates a fresh view on updated data
```


### Decision Strategies

1. **CREATE_VIEW**: Query has aggregations (GROUP BY, SUM, AVG, COUNT), no suitable view exists
2. **USE_VIEW**: Existing view can answer the query (exact or with filtering)
3. **RAW**: Simple query, ad-hoc pattern, or scanning is acceptable

### Lifecycle Management

- **Invalidation**: When data is reloaded, dependent views are automatically dropped to ensure correctness
- **Pruning**: Views not accessed within TTL (configurable, default 10 minutes) are automatically removed
- **Manual GC**: Garbage collection can be triggered manually via UI button

## Project Structure

```
duckmart/
├── app.py                    # Streamlit UI application
├── setup_data.py             # TPC-H data generation script
├── duckmart/                 # Core package
│   ├── __init__.py
│   ├── config.py             # Configuration and operation modes
│   ├── schema.py             # System metadata tables
│   ├── monitor.py            # Query observation and normalization
│   ├── advisor.py            # LLM decision engine
│   ├── actuator.py           # Execution strategies
│   ├── lifecycle.py          # View invalidation and pruning
│   └── controller.py         # Main orchestration logic
├── tests/                    # Pytest test suite
│   ├── conftest.py           # Test fixtures
│   └── test_duckmart.py      # Unit and integration tests
├── data/                     # Generated test data (not in git)
├── pyproject.toml            # Python project configuration
├── requirements.txt          # Pip-compatible dependencies
├── .env                      # API credentials (not in git)
├── .gitignore
└── README.md                 # This file
```

## Testing

DuckMart includes a comprehensive test suite covering all components.

```bash
# Run all tests (using uv)
uv run pytest

# Run all tests (using pip)
pytest

# Run with verbose output
pytest -v

# Run with coverage report
pytest --cov=duckmart --cov-report=html
```


## Configuration Options

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `OPENAI_API_KEY` | OpenAI API key (required) | - |
| `OPENAI_MODEL` | OpenAI model to use | `gpt-4o-mini` |

### Runtime Configuration

Available in `duckmart/config.py`:

| Parameter | Description | Default |
|-----------|-------------|---------|
| `enabled_mode` | Operation mode (off/advisory/full) | `full` |
| `max_cache_size_mb` | Total view storage budget | 512 MB |
| `min_speedup_threshold` | Minimum speedup to keep a view | 2.0x |
| `min_ttl_minutes` | Minimum time before pruning | 10 min |
| `openai_temperature` | LLM temperature | 0.1 |


## Limitations

- **In-Memory Only**: DuckDB database resets on application restart (no persistence)
- **OpenAI Dependency**: Requires API key and network access for optimization features


## License

MIT License - See LICENSE file for details.

This project was developed as part of CS6530 (Data Management Systems) coursework at the University of Utah.
