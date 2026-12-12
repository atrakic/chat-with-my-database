import os
import streamlit as st
from dotenv import load_dotenv

try:
    from .utils import get_db, init_db, process_agent
except ImportError:
    from utils import get_db, init_db, process_agent


def main() -> None:
    st.set_page_config(page_title="Chat with my database", page_icon=":speech_balloon:")
    st.title("Chat with my database")
    st.caption(
        "Use natural language to query SQLite database. Powered by OpenAI's GPT models and Pydantic AI."
    )

    if not os.getenv("OPENAI_API_KEY"):
        api_key_input = st.text_input(
            "Please add your OpenAI API key to continue.",
            type="password",
            placeholder="sk-...",
            help="Stored only for this session.",
        )
        if api_key_input:
            os.environ["OPENAI_API_KEY"] = api_key_input
        else:
            st.stop()

    if "db_initialized" not in st.session_state:
        with get_db() as conn:
            init_db(conn)
            st.session_state.db_initialized = True

    user_input = st.text_input(
        "Ask a question about my data:",
        placeholder="Example: Show all employees",
    )

    if user_input:
        if not os.getenv("OPENAI_API_KEY"):
            st.error("OPENAI_API_KEY is not set.")
            st.stop()

        st.subheader("Result:")
        with get_db() as conn:
            result = process_agent(user_input, conn)
        if isinstance(result, str):
            st.error(result)
        else:
            st.dataframe(result, width="stretch")

    with st.expander("Help & Examples"):
        st.markdown(
            """
        ### Natural Language Examples:
        - Show all employees
        - List employees in Engineering
        - Find the employee with the highest salary
        - What's the average salary?
        - Show employee count by department
        """
        )


if __name__ == "__main__":
    load_dotenv()

    # See: https://bartbroere.eu/2023/06/17/adding-a-main-to-streamlit/
    if "__streamlitmagic__" not in locals():
        import streamlit.web.bootstrap

        streamlit.web.bootstrap.run(__file__, False, [], {})

    main()
