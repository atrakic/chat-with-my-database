# chat-with-my-database

[![CI](https://github.com/atrakic/chat-with-my-database/actions/workflows/ci.yml/badge.svg)](https://github.com/atrakic/chat-with-my-database/actions/workflows/ci.yml)

![Example Usage](docs/example.png)

## Description
`chat-with-my-database` is a project that enables users to interact with database using natural language.

## Usage
1. Clone the repository:
   ```bash
   git clone https://github.com/atrakic/chat-with-my-database.git
   cd chat-with-my-database
   ```

2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and
   make sure Python 3.12 or newer is available.

3. Define tables in [openspec.yml](openspec.yml), then install dependencies and
   initialize the database:
   ```bash
   make init-db
   ```

4. Optionally add sample rows to [openspec.yml](openspec.yml) and load them:
   ```bash
   make init-db-samples
   ```

5. Optionally set `OPENAI_API_KEY` in your environment or `.env` file. Otherwise,
   enter an OpenAI API key in the app; it is validated and kept in your Streamlit
   session rather than the process environment.

6. Start the application:
   ```bash
   make ui
   ```

7. Open the application in your browser and start interacting with database using natural language queries.

Docker is optional. `make docker` builds and starts the UI with a separate,
persistent Docker volume for its database. At each startup it initializes the
schema and loads missing sample rows, if any are declared.


## Schema and data

[openspec.yml](openspec.yml) defines the OpenAPI contract and SQLite tables.
Object schemas with `x-table` become tables;
`x-primary-key`, `x-autoincrement`, and `x-sqlite-strict` specify SQLite
behavior. Database columns currently support `string`, `integer`, and `number`.
Unsupported database column constraints are rejected rather than ignored.
Put sample rows in `x-sample-data` on each table schema. `load-samples` inserts
rows not already present, matching all specified fields; it never updates existing
rows. Repeated loads are idempotent. A conflicting primary key or invalid row
aborts and rolls back the entire load.

`make init-db` creates missing tables from the specification and can be run repeatedly.
It preserves existing rows and unrelated tables. If a declared table differs from
the specification, initialization fails without changing the database; update the
table manually after backing up the database, or recreate a disposable database.
The AI receives the actual SQLite table schemas and executes queries read-only.

`make clean` deletes the database selected by `DATABASE_URL` (or `mydatabase.db`
by default) and removes Docker Compose resources, volumes, and local images when
Compose is installed. Stop the application first; database deletion is permanent.

The `insert` command derives its table names, options, types, and required fields
from the current schema. For example:
```bash
uv run python -m src.cli insert employees --name Ada --title Engineer --department Tech --salary 100
uv run python -m src.cli insert employees -h
```
When there is only one table, its name may be omitted. `insert-row` accepts a
JSON object for any declared table:
```bash
uv run python -m src.cli insert-row employees '{"name":"Ada","title":"Engineer","department":"Tech","salary":100}'
```

## AI API

Start the API:

```bash
make api
```

Alternatively, run `uv run uvicorn src.api:app`. If `API_BEARER_TOKEN` is not
set, a token is generated and printed to the server console at startup.
To use a fixed token and an optional server-side OpenAI key instead:

```bash
export API_BEARER_TOKEN='replace-with-a-long-random-token'
export OPENAI_API_KEY='replace-with-your-openai-key'
make api
```

Open `/docs` and use **Authorize** to enter the bearer token and your OpenAI API
key. The OpenAI key is sent with each request; it overrides `OPENAI_API_KEY` in
the server environment, which remains available as a fallback. Send keys only
over HTTPS (except when connecting locally). Swagger displays the key in its
generated curl command; avoid sharing it. Protect request headers from logging.

For example:

```bash
API_BEARER_TOKEN=...
OPENAI_API_KEY=...
curl -X POST http://127.0.0.1:8000/v1/ai/query \
  -H "Authorization: Bearer $API_BEARER_TOKEN" \
  -H "X-OpenAI-Key: $OPENAI_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"question":"Show all data"}'
```
