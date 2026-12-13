import hmac
import os
import secrets
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

if __package__:
    from .schema import (
        SchemaMismatchError,
        load_contract,
        operation_path,
    )
    from .utils import get_db, process_agent
else:
    from schema import (
        SchemaMismatchError,
        load_contract,
        operation_path,
    )
    from utils import get_db, process_agent


HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    expected = {
        (path, method.upper())
        for path, operations in load_contract()["paths"].items()
        for method in operations
        if method in HTTP_METHODS
    }
    actual = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute) and route.include_in_schema
        for method in (route.methods or set())
    }
    if expected != actual:
        raise ValueError("OpenAPI operations do not match the implemented API routes.")
    token = os.getenv("API_BEARER_TOKEN")
    if not token:
        token = secrets.token_urlsafe(32)
        print(f"Generated API bearer token: {token}", flush=True)
    app.state.api_bearer_token = token
    yield


app = FastAPI(lifespan=lifespan)
app.openapi = load_contract
bearer_scheme = HTTPBearer(auto_error=False)

contract = load_contract()
question_schema = contract["components"]["schemas"]["AIQuery"]["properties"]["question"]
openai_key_header = contract["components"]["securitySchemes"]["openAIKey"]["name"]


class AIQuery(BaseModel):
    question: str = Field(
        min_length=question_schema["minLength"], max_length=question_schema["maxLength"]
    )


def require_api_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> None:
    token: str | None = getattr(request.app.state, "api_bearer_token", None)
    if not token:
        raise HTTPException(
            status_code=503, detail="API bearer token is not initialized."
        )
    if credentials is None or not hmac.compare_digest(
        credentials.credentials.encode("utf-8"), token.encode("utf-8")
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.post(
    operation_path("queryDatabase", "post"), dependencies=[Depends(require_api_token)]
)
def query_database(
    request: AIQuery,
    openai_key: Annotated[str | None, Header(alias=openai_key_header)] = None,
) -> list[dict[str, object]]:
    if openai_key is not None:
        openai_key = openai_key.strip()
        if not openai_key:
            raise HTTPException(
                status_code=422, detail="OpenAI API key must not be blank."
            )
    if openai_key is None and not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(status_code=503, detail="OpenAI API key is not configured.")

    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="Question must not be blank.")
    try:
        with get_db() as conn:
            result = process_agent(question, conn, api_key=openai_key)
    except (sqlite3.OperationalError, SchemaMismatchError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error

    if result == "No results found.":
        return []
    if isinstance(result, str):
        raise HTTPException(status_code=502, detail=result)
    return result


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
