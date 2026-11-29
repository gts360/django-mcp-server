# Parity suite

A small reference shop app (`django_app/`) published through django-mcp-server,
a fixed corpus of 107 `tools/call` cases, and the golden answers to them. The
suite pins the library's observable MCP behaviour: HTTP/session handling,
`tools/list` output and every tool result, byte for byte.

It comes from [ror-mcp-server](https://github.com/frutik/ror-mcp-server), a
Rails port of this library that uses these goldens as its specification. The
goldens were recorded from django-mcp-server `0599c7d` on mcp 1.30; the only
change for mcp 2.x is that `initialize` no longer advertises an empty
`experimental` capability.

```
fixtures/data.json        rows loaded into the reference app
django_app/               reference app (shop/models.py, shop/mcp.py)
pipelines/corpus.json     107 tools/call cases, each tagged with the behaviour it pins
expected/django/          golden output on SQLite
client/mcp_parity.py      raw HTTP/JSON-RPC client: record | check
client/sdk_smoke.py       same endpoints through the official MCP Python SDK client
bin/django-server         reset the DB from the fixture, serve on :8765
bin/check                 start the server, run both clients, stop it
```

## Running

```sh
python -m venv .venv && .venv/bin/pip install -r test/parity/requirements.txt
PYTHON=.venv/bin/python test/parity/bin/check            # must be 100%
```

Or by hand:

```sh
PYTHON=.venv/bin/python test/parity/bin/django-server &   # :8765
.venv/bin/python test/parity/client/mcp_parity.py check
.venv/bin/python test/parity/client/mcp_parity.py check --only lookup-basic,group-null
.venv/bin/python test/parity/client/sdk_smoke.py
```

Re-record the goldens only for an intended behaviour change, against a freshly
started `bin/django-server`, then review the diff of `expected/django/`:
`mcp_parity.py record`.

## Databases

Django's answers differ slightly per database (JSON key order, exact vs rounded
decimal averages, NULL and group ordering), so PostgreSQL and MySQL have their
own goldens, `expected/django-postgresql` and `expected/django-mysql`:

```sh
# empty database; psycopg / mysqlclient in the venv
PARITY_DATABASE_URL=postgres://postgres@127.0.0.1:5433/parity_django PYTHON=.venv/bin/python test/parity/bin/django-server &
.venv/bin/python test/parity/client/mcp_parity.py check --expected test/parity/expected/django-postgresql
```

## What is compared

- **HTTP/session** (`expected/django/http.json`): 400 without a session, 404
  for an unknown or deleted session, `Mcp-Session-Id` issued on `initialize`,
  202 for notifications, stateless second server, 401 + `WWW-Authenticate:
  Bearer` without a valid token.
- **tools/list** per server: tool names, descriptions (including the full
  `query_data_collections` text) and input schemas, ignoring pydantic `title` keys
  and a top-level `"$schema"`. Collection sections in the description are
  compared in any order.
- **Every corpus case**: the `content` array, byte for byte, error messages
  included. Use `--semantic` to accept JSON that only differs in formatting, and
  `--loose-errors` to accept any error, from the same tool, where the golden has
  one (for a port that words errors differently). `structuredContent` is not
  compared.
- A case with `"parity_deviation"` in the corpus is reported as `dev`, not as
  a failure.

## Behaviour the golden files pin

Quirks of django-mcp-server that the golden output records. Changing any of
them changes the goldens:

- The `$jsonSchema` in the `query_data_collections` description is Python
  `repr` (single quotes, `True`, `None`) inside a ```` ```json ```` fence, not JSON.
- "Full text search is supported on the following fields: …" joins a Python
  `set`, so its order is arbitrary. The checker compares that line
  order-insensitively. `bin/django-server` pins `PYTHONHASHSEED=0` so the
  golden files are stable.
- `BigAutoField` PKs come out as `bsonType: "int"` (`IntegerField` matches first).
- `$group` by a single field puts the key under the field's name (`"status"`),
  not under `_id`. Alias paths become nested objects (`{"p": {"category": 2}}`).
- `$and`/`$or`/`$nor` return early, so other keys in the same `$match` object
  are silently dropped (`match-or-ignores-siblings`).
- `$sort` doesn't translate `alias.field` and fails (`sort-on-alias`).
- Decimals render as JSON floats in query results (`499.9`). DRF serializers
  (tool output) render them as strings (`"1398.00"`). Averages carry SQLite
  float noise (`1016.16333333333`).
- CSV output sorts columns alphabetically, flattens JSON columns
  (`metadata.channel`), and prints datetimes as `2024-11-26 12:23:00+00:00`.
- Custom tools: a `dict` return is pretty-printed JSON (indent 2), and a
  `list` return becomes one text content per element.
