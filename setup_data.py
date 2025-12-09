"""
Setup script to generate TPC-H test data in multiple formats.
This demonstrates DuckMart's ability to handle heterogeneous data sources.
"""

import duckdb
import pandas as pd
from pathlib import Path


def generate_tpch_data(scale_factor: float = 0.1):
    """
    Generate TPC-H data at specified scale factor and save in multiple formats.

    Args:
        scale_factor: TPC-H scale factor (0.1 = ~100MB of data)
    """
    print(f"Generating TPC-H data at scale factor {scale_factor}...")

    # Create data directory
    data_dir = Path("data")
    data_dir.mkdir(exist_ok=True)

    # Connect to DuckDB and generate TPC-H data
    con = duckdb.connect()

    # Install and load TPC-H extension
    con.execute("INSTALL tpch")
    con.execute("LOAD tpch")

    # Generate TPC-H data
    con.execute(f"CALL dbgen(sf={scale_factor})")

    # Split lineitem table into two parts to simulate dynamic data loading
    print("Splitting lineitem table...")

    # Get total row count
    total_rows = con.execute("SELECT COUNT(*) FROM lineitem").fetchone()[0]
    split_point = total_rows // 2

    print(f"  Total lineitem rows: {total_rows}")
    print(f"  Part 1 (Parquet): {split_point} rows")
    print(f"  Part 2 (CSV): {total_rows - split_point} rows")

    # Part 1: Save first half as Parquet
    con.execute(f"""
        COPY (
            SELECT * FROM lineitem
            ORDER BY l_orderkey, l_linenumber
            LIMIT {split_point}
        ) TO '{data_dir}/lineitem_part1.parquet' (FORMAT PARQUET)
    """)
    print(f"  ✓ Created {data_dir}/lineitem_part1.parquet")

    # Part 2: Save second half as CSV
    con.execute(f"""
        COPY (
            SELECT * FROM lineitem
            ORDER BY l_orderkey, l_linenumber
            OFFSET {split_point}
        ) TO '{data_dir}/lineitem_part2.csv' (FORMAT CSV, HEADER TRUE)
    """)
    print(f"  ✓ Created {data_dir}/lineitem_part2.csv")

    # Save orders table as Excel
    print("Saving orders table as Excel...")
    orders_df = con.execute("SELECT * FROM orders").fetchdf()
    orders_df.to_excel(f"{data_dir}/orders.xlsx", index=False, engine='openpyxl')
    print(f"  ✓ Created {data_dir}/orders.xlsx ({len(orders_df)} rows)")

    # Save customer table as Parquet for additional queries
    print("Saving customer table as Parquet...")
    con.execute(f"COPY customer TO '{data_dir}/customer.parquet' (FORMAT PARQUET)")
    print(f"  ✓ Created {data_dir}/customer.parquet")

    con.close()

    print("\n✓ Data generation complete!")
    print(f"\nGenerated files in {data_dir}/:")
    for file in sorted(data_dir.glob("*")):
        size_mb = file.stat().st_size / (1024 * 1024)
        print(f"  - {file.name} ({size_mb:.2f} MB)")


if __name__ == "__main__":
    generate_tpch_data(scale_factor=0.1)
