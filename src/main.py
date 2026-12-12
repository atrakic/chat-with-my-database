import streamlit as st
from dotenv import load_dotenv

from utils import init_db, process_agent, validate_api_key

load_dotenv()


def main() -> None:
    st.set_page_config(page_title="Chat with my database", 
                       page_icon=":speech_balloon:")
    st.title("Chat with my database")
    st.caption(
        "Use natural language to query SQLite database. Powered by OpenAI's GPT models and Pydantic AI."
    )

    if "api_key" not in st.session_state:
        st.session_state.api_key = None

    if not st.session_state.api_key:
        api_key_input = st.text_input(
            "Please add your OpenAI API key to continue.",
            type="password",
            placeholder="sk-...",
            help="Stored only for this session.",
        )
        if api_key_input:
            st.session_state.api_key = api_key_input
            is_valid, error_message = validate_api_key(st.session_state.api_key)
            if not is_valid:
                st.error(f"Invalid OpenAI API key: {error_message}")
                st.session_state.api_key = None
                st.stop()
        else:
            st.stop()

    if "db_initialized" not in st.session_state:
        init_db()
        st.session_state.db_initialized = True

    user_input = st.text_input(
        "Ask a question about my data:",
        placeholder="Example: Show all employees",
    )

    if user_input:
        st.subheader("Result:")
        result = process_agent(user_input, api_key=st.session_state.api_key)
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
    # See: https://bartbroere.eu/2023/06/17/adding-a-main-to-streamlit/
    if "__streamlitmagic__" not in locals():
        import streamlit.web.bootstrap

        streamlit.web.bootstrap.run(__file__, False, [], {})

    main()
