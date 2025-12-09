"""
A self-driving materialized view manager that automatically creates, reuses,
and prunes materialized views based on workload patterns using LLM guidance.
"""

import os
import streamlit as st
from pathlib import Path
from dotenv import load_dotenv

from duckmart import DuckMartController, DuckMartConfig, OperationMode

# Load environment variables from .env file
load_dotenv()


# Page configuration
st.set_page_config(
    page_title="DuckMart - Self-Driving MV Manager",
    page_icon="🦆",
    layout="wide",
    initial_sidebar_state="expanded",
)


def init_session_state():
    """Initialize Streamlit session state."""
    if "controller" not in st.session_state:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            st.warning("OPENAI_API_KEY not found. LLM features will be disabled.")

        # Create configuration
        config = DuckMartConfig(
            enabled_mode=OperationMode.FULL,
            min_ttl_minutes=10,
            min_speedup_threshold=2.0,
            min_hits_before_eval=5,
            maintenance_interval_queries=10,
        )

        st.session_state.controller = DuckMartController(
            openai_api_key=api_key, config=config
        )
        st.session_state.chat_history = []
        st.session_state.loaded_files = []


def render_sidebar():
    """Render the sidebar for data file management and controls."""
    st.sidebar.title("🦆 DuckMart")
    st.sidebar.markdown("**Self-Driving MV Manager**")
    st.sidebar.divider()

    # Operation Mode Toggle (A/B Switch)
    st.sidebar.subheader("⚙️ Operation Mode")

    controller = st.session_state.controller
    current_mode = controller.config.enabled_mode.value

    mode_options = {
        "full": "🟢 Self-Driving ON",
        "advisory": "🟡 Advisory Mode",
        "off": "🔴 Self-Driving OFF",
    }

    selected_mode = st.sidebar.radio(
        "Select mode:",
        options=list(mode_options.keys()),
        format_func=lambda x: mode_options[x],
        index=list(mode_options.keys()).index(current_mode),
        help="OFF: Execute queries without optimization\n"
        "ADVISORY: Show recommendations but don't apply\n"
        "FULL: Automatically create and use views",
    )

    if selected_mode != current_mode:
        controller.set_mode(selected_mode)
        st.rerun()

    st.sidebar.divider()

    # Data Management Section
    st.sidebar.subheader("📁 Data Management")

    # Check if data directory exists
    data_dir = Path("data")
    if not data_dir.exists():
        st.sidebar.warning(
            "No 'data' directory found. Run `python setup_data.py` first."
        )
        return

    # Get available files
    available_files = sorted(
        [
            f.name
            for f in data_dir.glob("*")
            if f.suffix in [".parquet", ".csv", ".xlsx", ".xls"]
        ]
    )

    if not available_files:
        st.sidebar.info("No data files found in 'data/' directory.")
        return

    # File selector
    selected_file = st.sidebar.selectbox(
        "Select a file to load:", options=[""] + available_files, index=0
    )

    # Load button
    if st.sidebar.button("📥 Load File", disabled=not selected_file):
        if selected_file:
            try:
                filepath = data_dir / selected_file
                is_reload = selected_file in st.session_state.loaded_files

                table_name = controller.register_file(str(filepath))

                if not is_reload:
                    st.session_state.loaded_files.append(selected_file)

                if is_reload:
                    st.sidebar.success(f"Reloaded '{table_name}' (stale views dropped)")
                else:
                    st.sidebar.success(f"Loaded as '{table_name}'")

                st.rerun()

            except Exception as e:
                st.sidebar.error(f"Failed to load file: {str(e)}")

    # Show loaded files
    st.sidebar.divider()
    st.sidebar.subheader("📊 Loaded Tables")

    if st.session_state.loaded_files:
        for file in st.session_state.loaded_files:
            st.sidebar.markdown(f"- ✓ {file}")
    else:
        st.sidebar.info("No files loaded yet")

    # Lifecycle Stats
    st.sidebar.divider()
    st.sidebar.subheader("📈 Lifecycle Stats")

    stats = controller.get_lifecycle_stats()
    col1, col2 = st.sidebar.columns(2)

    with col1:
        view_counts = stats.get("view_counts", {})
        active_count = view_counts.get("active", 0)
        st.metric("Active Views", active_count)

    with col2:
        total_hits = stats.get("total_hits", 0)
        st.metric("Total Hits", total_hits)

    col3, col4 = st.sidebar.columns(2)

    with col3:
        memory_mb = stats.get("memory_usage_mb", 0)
        st.metric("Memory", f"{memory_mb:.1f} MB")

    with col4:
        avg_speedup = stats.get("avg_speedup")
        if avg_speedup:
            st.metric("Avg Speedup", f"{avg_speedup:.1f}x")
        else:
            st.metric("Avg Speedup", "N/A")

    # Active Views Panel
    st.sidebar.divider()
    st.sidebar.subheader("🔍 Active Views")

    view_stats = controller.get_view_statistics()
    if not view_stats.empty:
        st.sidebar.dataframe(view_stats, width="stretch", hide_index=True)
    else:
        st.sidebar.info("No active views yet")

    # Garbage Collector Button
    st.sidebar.divider()
    col1, col2 = st.sidebar.columns([2, 1])

    with col2:
        ttl_input = st.number_input(
            "TTL (min)",
            min_value=1,
            max_value=60,
            value=10,
            label_visibility="collapsed",
        )

    with col1:
        if st.button("🗑️ Run Garbage Collector", use_container_width=True):
            pruned = controller.prune_views(ttl_minutes=ttl_input)
            if pruned:
                for view_name in pruned:
                    st.sidebar.success(f"Pruned '{view_name}'")
            else:
                st.sidebar.info("No views to prune")
            st.rerun()

    # System Logs
    st.sidebar.divider()
    with st.sidebar.expander("📋 System Logs", expanded=False):
        logs = controller.get_system_logs(last_n=20)
        if logs:
            for log in reversed(logs):
                st.text(log)
        else:
            st.info("No system logs yet")

        if st.button("Clear Logs"):
            controller.clear_system_logs()
            st.rerun()

    # Schema summary
    st.sidebar.divider()
    if st.sidebar.button("🔍 Show Schema"):
        schema = controller.get_schema_summary()
        st.sidebar.code(schema, language="markdown")


def render_main_area():
    """Render the main chat interface."""
    controller = st.session_state.controller
    mode = controller.config.enabled_mode

    # Header with mode indicator
    col1, col2 = st.columns([4, 1])

    with col1:
        st.title("DuckMart: Self-Driving MV Manager")

    with col2:
        mode_badges = {
            OperationMode.FULL: ("🟢 Self-Driving", "success"),
            OperationMode.ADVISORY: ("🟡 Advisory", "warning"),
            OperationMode.OFF: ("🔴 Manual", "error"),
        }
        badge_text, badge_type = mode_badges.get(mode, ("Unknown", "info"))
        if badge_type == "success":
            st.success(badge_text)
        elif badge_type == "warning":
            st.warning(badge_text)
        else:
            st.error(badge_text)

    st.markdown(
        """
    Ask analytical queries about your data. DuckMart will automatically create
    and manage materialized views to optimize your query performance.
    """
    )

    # Template Statistics Panel (collapsible)
    with st.expander("📊 Query Template Statistics", expanded=False):
        template_stats = controller.get_template_statistics()
        if not template_stats.empty:
            st.dataframe(template_stats, width="stretch", hide_index=True)
        else:
            st.info("No query templates recorded yet. Start running queries!")

    st.divider()

    # Display chat history
    for message in st.session_state.chat_history:
        with st.chat_message(message["role"]):
            if message["role"] == "user":
                st.markdown(message["content"])
            else:
                render_assistant_message(message["data"])

    # Chat input
    if prompt := st.chat_input("Enter a SQL query..."):
        # Check if any files are loaded
        if not st.session_state.loaded_files:
            st.error("Please load at least one data file from the sidebar first.")
            return

        # Add user message to chat
        st.session_state.chat_history.append({"role": "user", "content": prompt})

        # Display user message
        with st.chat_message("user"):
            st.markdown(prompt)

        # Process query with controller
        with st.chat_message("assistant"):
            with st.spinner("Analyzing query and optimizing..."):
                try:
                    result = controller.ask(prompt)

                    # Store assistant response
                    st.session_state.chat_history.append(
                        {"role": "assistant", "data": result}
                    )

                    # Rerun to display the new message properly
                    st.rerun()

                except Exception as e:
                    st.error(f"Query failed: {str(e)}")


def render_assistant_message(data: dict):
    """Render an assistant message with structured output."""
    # Show maintenance info if present
    maintenance = data.get("maintenance")
    if maintenance:
        pruned_count = (
            len(maintenance.get("ttl_pruned", []))
            + len(maintenance.get("speedup_pruned", []))
            + len(maintenance.get("memory_pruned", []))
        )
        if pruned_count > 0:
            st.warning(f"🗑️ Maintenance: Pruned {pruned_count} view(s)")

    # Strategy badge
    strategy = data.get("strategy", "RAW")
    strategy_badges = {
        "CREATE_VIEW": ("🟢", "Created new view"),
        "USE_VIEW": ("🔵", "Reused existing view"),
        "RAW": ("🔴", "Direct query"),
    }
    badge, desc = strategy_badges.get(strategy, ("⚪", "Unknown"))

    st.markdown(f"**{badge} Strategy:** {strategy} - {desc}")

    # Reasoning
    reasoning = data.get("reasoning", "No reasoning provided")
    st.info(reasoning)

    # Show recommendation in advisory mode
    if data.get("recommended_strategy"):
        st.markdown("**📋 Recommendation (not applied):**")
        st.markdown(f"- Strategy: {data['recommended_strategy']}")
        st.markdown(f"- Reason: {data.get('recommendation', 'N/A')}")
        if data.get("recommended_ddl"):
            st.code(data["recommended_ddl"], language="sql")

    # Performance metrics
    col1, col2, col3 = st.columns([1, 2, 1])

    with col1:
        exec_time = data.get("execution_time", 0)
        st.metric("Execution Time", f"{exec_time:.3f}s")

    with col2:
        ddl = data.get("ddl")
        if ddl:
            st.code(ddl, language="sql")

    with col3:
        result_df = data.get("result")
        if result_df is not None:
            st.metric("Rows Returned", f"{len(result_df):,}")

    # Show Advisor Logic expander
    with st.expander("🧠 See Advisor Logic", expanded=False):
        st.markdown("**Generated SQL:**")
        st.code(data.get("sql", "N/A"), language="sql")

        st.markdown("**Strategy Decision:**")
        st.json(
            {
                "strategy": data.get("strategy"),
                "reasoning": data.get("reasoning"),
                "ddl": data.get("ddl"),
                "view_name": data.get("view_name"),
            }
        )

    # Show result preview
    result_df = data.get("result")
    if result_df is not None and not result_df.empty:
        with st.expander("📋 View Results", expanded=len(result_df) <= 10):
            st.dataframe(result_df, width="stretch")


def main():
    """Main application entry point."""
    init_session_state()

    render_sidebar()
    render_main_area()


if __name__ == "__main__":
    main()
