import os
import sqlite3

import streamlit as st
import yaml
from dotenv import load_dotenv
from openai import APIError, AuthenticationError

if __package__:
    from .schema import check_database_schema
    from .utils import get_db, init_missing_db, process_agent, validate_api_key
else:
    from schema import check_database_schema
    from utils import get_db, init_missing_db, process_agent, validate_api_key


def main() -> None:
    st.set_page_config(page_title="Chat with my database", page_icon=":speech_balloon:")
    st.title("Chat with my database")
    st.caption(
        "Use natural language to query SQLite database. Powered by OpenAI's GPT models and Pydantic AI."
    )

    try:
        init_missing_db()
        with get_db() as conn:
            check_database_schema(conn)
    except (OSError, sqlite3.Error, ValueError, yaml.YAMLError) as error:
        st.error(f"Database initialization or validation failed: {error}")
        st.stop()

    if "api_key" not in st.session_state:
        st.session_state.api_key = os.getenv("OPENAI_API_KEY")

    if not st.session_state.api_key:
        api_key_input = st.text_input(
            "Please add your OpenAI API key to continue.",
            type="password",
            placeholder="sk-...",
            help="Stored only for this session.",
        )
        if api_key_input:
            try:
                validate_api_key(api_key_input)
            except AuthenticationError:
                st.error("OpenAI rejected the API key. Please check it and try again.")
                st.stop()
            except APIError:
                st.error(
                    "Could not validate the API key with OpenAI. Please try again."
                )
                st.stop()
            st.session_state.api_key = api_key_input
        else:
            st.stop()

    user_input = st.text_input(
        "Ask a question about my data:",
        placeholder="Example: How many records are there?",
    )

    if user_input:
        st.subheader("Result:")
        with get_db() as conn:
            result = process_agent(user_input, conn, api_key=st.session_state.api_key)
        if isinstance(result, str):
            st.error(result)
        else:
            st.dataframe(result, width="stretch")

    with st.expander("Help & Examples"):
        st.markdown(
            """
        ### Natural Language Examples:
        Ask about the tables and columns in your database, for example:
        - How many records are in a table?
        - Summarize values by category.
        """
        )


if __name__ == "__main__":
    load_dotenv()

    # See: https://bartbroere.eu/2023/06/17/adding-a-main-to-streamlit/
    if "__streamlitmagic__" not in locals():
        import streamlit.web.bootstrap

        streamlit.web.bootstrap.run(__file__, False, [], {})

    main()
