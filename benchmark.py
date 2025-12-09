"""
Clean benchmark to measure:
1. Baseline query performance
2. MV speedup (with manually-created views for reliability)
3. LLM advisor overhead (measured separately)
"""

import os
import time
from pathlib import Path
from dotenv import load_dotenv
from duckmart import DuckMartController, DuckMartConfig, OperationMode

# Load environment variables
load_dotenv()


def measure_baseline(controller, queries, runs=3):
    """Measure baseline query times without MVs."""
    times = {}
    for qid, desc, sql in queries:
        exec_times = []
        for _ in range(runs):
            result = controller.ask(sql)
            exec_times.append(result["execution_time"] * 1000)
        times[qid] = sorted(exec_times)[len(exec_times) // 2]
    return times


def measure_mv_speedup(controller, queries, runs=3):
    """Measure MV query times with manually-created materialized tables."""
    # Manually create optimal materialized tables (using TABLE, not VIEW, for true materialization)
    view_ddls = {
        "Q1": "CREATE TABLE mv_q1 AS SELECT l_returnflag, l_linestatus, SUM(l_quantity) as sum_qty, SUM(l_extendedprice) as sum_base_price, COUNT(*) as count_order FROM lineitem_part1 GROUP BY l_returnflag, l_linestatus",
        "Q2": "CREATE TABLE mv_q2 AS SELECT l_returnflag, AVG(l_discount) as avg_discount, AVG(l_quantity) as avg_quantity, COUNT(*) as num_items FROM lineitem_part1 GROUP BY l_returnflag",
        "Q3": "CREATE TABLE mv_q3 AS SELECT o_orderpriority, COUNT(*) as order_count, SUM(l_quantity) as total_quantity FROM orders o JOIN lineitem_part1 l ON o.o_orderkey = l.l_orderkey GROUP BY o_orderpriority",
        "Q4": "CREATE TABLE mv_q4 AS SELECT l_shipmode, COUNT(*) as count, SUM(l_extendedprice * (1 - l_discount)) as revenue FROM lineitem_part1 WHERE l_shipdate >= '1994-01-01' GROUP BY l_shipmode",
    }

    reuse_queries = {
        "Q1": "SELECT * FROM mv_q1",
        "Q2": "SELECT * FROM mv_q2",
        "Q3": "SELECT * FROM mv_q3",
        "Q4": "SELECT * FROM mv_q4",
    }

    # Create views
    for qid, ddl in view_ddls.items():
        controller.con.execute(ddl)

    # Measure query times
    times = {}
    for qid, _, _ in queries:
        exec_times = []
        for _ in range(runs):
            start = time.time()
            controller.con.execute(reuse_queries[qid]).fetchall()
            exec_times.append((time.time() - start) * 1000)
        times[qid] = sorted(exec_times)[len(exec_times) // 2]

    return times


def measure_llm_overhead(controller, queries, runs=5):
    """Measure LLM advisor overhead separately."""
    import time

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return None

    llm_times = []

    # Sample query for measuring LLM overhead
    sample_query = "SELECT l_returnflag, SUM(l_quantity) FROM lineitem_part1 GROUP BY l_returnflag"

    for _ in range(runs):
        start = time.time()
        decision = controller.advisor.get_decision(sample_query)
        llm_times.append((time.time() - start) * 1000)

    median_llm = sorted(llm_times)[len(llm_times) // 2]
    return median_llm, llm_times


def run_benchmark():
    """Run comprehensive benchmark."""

    # Check data
    data_dir = Path("data")
    if not data_dir.exists():
        print("Error: 'data' directory not found. Run: python setup_data.py")
        return

    # Test queries
    queries = [
        ("Q1", "Revenue by return flag", """
            SELECT l_returnflag, l_linestatus,
                   SUM(l_quantity) as sum_qty,
                   SUM(l_extendedprice) as sum_base_price,
                   COUNT(*) as count_order
            FROM lineitem_part1
            GROUP BY l_returnflag, l_linestatus
        """),
        ("Q2", "Average discount by flag", """
            SELECT l_returnflag,
                   AVG(l_discount) as avg_discount,
                   AVG(l_quantity) as avg_quantity,
                   COUNT(*) as num_items
            FROM lineitem_part1
            GROUP BY l_returnflag
        """),
        ("Q3", "Order priority analysis", """
            SELECT o_orderpriority,
                   COUNT(*) as order_count,
                   SUM(l_quantity) as total_quantity
            FROM orders o
            JOIN lineitem_part1 l ON o.o_orderkey = l.l_orderkey
            GROUP BY o_orderpriority
        """),
        ("Q4", "Revenue by ship mode", """
            SELECT l_shipmode,
                   COUNT(*) as count,
                   SUM(l_extendedprice * (1 - l_discount)) as revenue
            FROM lineitem_part1
            WHERE l_shipdate >= '1994-01-01'
            GROUP BY l_shipmode
        """),
    ]

    print("=" * 80)
    print("DuckMart Performance Benchmark (Clean)")
    print("=" * 80)

    # Phase 1: Baseline
    print("\nPhase 1: Baseline (RAW execution)")
    print("-" * 80)

    config_off = DuckMartConfig(enabled_mode=OperationMode.OFF)
    controller_baseline = DuckMartController(config=config_off)
    controller_baseline.register_file(str(data_dir / "lineitem_part1.parquet"))
    controller_baseline.register_file(str(data_dir / "orders.xlsx"))

    baseline_times = measure_baseline(controller_baseline, queries)
    for qid in ["Q1", "Q2", "Q3", "Q4"]:
        print(f"{qid}: {baseline_times[qid]:.1f} ms")

    controller_baseline.close()

    # Phase 2: MV Speedup
    print("\nPhase 2: Materialized View Speedup")
    print("-" * 80)

    controller_mv = DuckMartController(config=config_off)
    controller_mv.register_file(str(data_dir / "lineitem_part1.parquet"))
    controller_mv.register_file(str(data_dir / "orders.xlsx"))

    mv_times = measure_mv_speedup(controller_mv, queries)
    for qid in ["Q1", "Q2", "Q3", "Q4"]:
        speedup = baseline_times[qid] / mv_times[qid]
        print(f"{qid}: {mv_times[qid]:.1f} ms (speedup: {speedup:.1f}×)")

    controller_mv.close()

    # Phase 3: LLM Overhead
    print("\nPhase 3: LLM Advisor Overhead")
    print("-" * 80)

    api_key = os.getenv("OPENAI_API_KEY")
    if api_key:
        controller_llm = DuckMartController(
            config=DuckMartConfig(enabled_mode=OperationMode.FULL),
            openai_api_key=api_key
        )
        controller_llm.register_file(str(data_dir / "lineitem_part1.parquet"))

        median_llm, all_llm_times = measure_llm_overhead(controller_llm, queries, runs=5)
        print(f"LLM decision latency (median of 5 runs): {median_llm:.1f} ms")
        print(f"Range: {min(all_llm_times):.1f} - {max(all_llm_times):.1f} ms")

        controller_llm.close()
    else:
        print("OPENAI_API_KEY not set, skipping LLM overhead measurement")
        median_llm = None

    # Summary Table
    print("\n" + "=" * 80)
    print("Summary")
    print("=" * 80)
    print(f"\n{'Query':<6} {'Description':<28} {'Baseline':<12} {'MV':<12} {'Speedup':<10}")
    print("-" * 80)

    speedups = []
    for qid, desc, _ in queries:
        baseline = baseline_times[qid]
        mv = mv_times[qid]
        speedup = baseline / mv
        speedups.append(speedup)
        print(f"{qid:<6} {desc:<28} {baseline:>8.1f} ms  {mv:>8.1f} ms  {speedup:>6.1f}×")

    avg_speedup = sum(speedups) / len(speedups)
    print("-" * 80)
    print(f"{'Average MV Speedup:':<57} {avg_speedup:>6.1f}×")

    if median_llm:
        print(f"{'LLM Overhead (per query):':<57} {median_llm:>6.1f} ms")
        print("\nNote: LLM timing includes network latency for OpenAI API calls (gpt-4o-mini).")
        print("      Local model deployment would have significantly lower latency.")

    print("=" * 80)


if __name__ == "__main__":
    run_benchmark()
