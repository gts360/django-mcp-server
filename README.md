# Django MCP Server

[![PyPI version](https://img.shields.io/pypi/v/django-mcp-server)](https://pypi.org/project/django-mcp-server/)
![License](https://img.shields.io/pypi/l/django-mcp-server)
[![Published on Django Packages](https://img.shields.io/badge/Published%20on-Django%20Packages-0c3c26)](https://djangopackages.org/packages/p/django-mcp-server/)
![Python versions](https://img.shields.io/pypi/pyversions/django-mcp-server)
[![Django versions](https://img.shields.io/pypi/frameworkversions/django/django-mcp-server)](https://pypi.org/project/django-mcp-server/)

**Django MCP Server** is an implementation of the **Model Context Protocol (MCP)** extension for Django. This module allows **MCP Clients** and **AI agents** to interact with **any Django application** seamlessly.

🚀 Django-Style declarative style tools to allow AI Agents and MCP clients tool to interact with Django.<br/>
🚀 Expose Django models for AI Agents and MCP Tools to query in 2 lines of code in a safe way.<br/>
🚀 Convert Django Rest Framework APIs to MCP tools with one annotation.<br/>
✅ Working on both WSGI and ASGI without infrastructure change.<br/>
✅ Validated as a Remote Integration with Claude AI.<br/>
🤖 Any MCP Client or AI Agent supporting MCP , (Google Agent Developement Kit, Claude AI, Claude Desktop ...) can interact with your application.

Many thanks 🙏 to [all the contributor community](https://github.com/omarbenhamid/django-mcp-server/graphs/contributors)

Maintained ✨ with care by [Smart GTS software engineering](https://www.smart-gts.com/#contact).

Licensed under the **MIT License**.

---

> [!IMPORTANT]
> **This is a fork** of [gts360/django-mcp-server](https://github.com/gts360/django-mcp-server).
> It runs on mcp 2.x, fixes bugs in the query tool (several of which exposed data a collection doesn't publish),
> and adds skills and confirmations. See [Differences from upstream](#differences-from-upstream).

## Differences from upstream

Compared with upstream at `0599c7d` (v0.5.6 + 16 commits).

### Breaking changes

- **Requires mcp 2.x** (`mcp>=2.0.0,<3`).
- **Queries stay inside what a collection publishes.** `fields`, `exclude_fields` and `get_queryset()`
  now bound what `query_data_collections` can read, also through `$lookup`. Clients that read
  unpublished columns or joined rows outside a scope now get an error or `null`.
- **Exceptions in custom tools are hidden from the client** (mcp 2.x default): the client sees
  `Error executing tool <name>`. Raise `mcp.server.mcpserver.exceptions.ToolError` to show a message.
- **Stricter pipelines:** a `$sort` direction other than `1`/`-1` and a `$project` mixing inclusion and
  exclusion are errors.

### mcp 2.x support

- Runs on mcp 2.x: `FastMCP` → `MCPServer` (from upstream PR #70). Upstream fails on import with
  mcp 2.x: `cannot import name 'FastMCP' from 'mcp.server'`.
- Query errors (bad pipeline, unknown field, malformed date or number) and DRF errors (validation,
  permission, not found) keep their message. On mcp 2.x they reached the client as a bare
  `Error executing tool <name>`.

### Stateless mode and the 2026-07-28 protocol

See [Stateful and stateless servers](#stateful-and-stateless-servers) for how the two modes differ.

- **Stateless servers accept the 2026-07-28 protocol** (`server/discover`, then every call without
  `initialize`). Upstream's mcp 1.x doesn't know this protocol. After the move to mcp 2.x these
  requests failed with a 500, because the Django-to-ASGI adapter sent a `str` header name; that's fixed.
- **Stateful servers answer only 2025-xx.** A 2026-07-28 client sends no session id, gets 400, and has
  to fall back to `initialize`.
- **Skills** are advertised only by stateless servers (2025-xx has no way to declare extensions).
- The default is still stateful, so existing setups behave as before. Stateless is recommended unless
  tools keep state in `self.request.session`.

### Query tool: wrong results and errors

- A `$lookup` on a reference with `_id` inside its name (`billing_identity`) works; it failed.
- `{"$sum": 1}` and `{"$count": 1}` work on models whose primary key isn't `id`; they failed.
- `$sort` on a lookup alias field (`c.name`) and `alias._id` work; they failed.
- `$skip` and `$limit` apply in pipeline order: `$skip` always ran after `$limit`, so
  `[{"$skip": 2}, {"$limit": 3}]` returned 1 row.
- A `$match`, `$sort`, `$search` or `$group` after `$limit` works on the rows inside the limit; it failed
  ("Cannot filter a query once a slice has been taken").
- Keys next to `$and`/`$or`/`$nor` in a `$match` are applied: `{"$or": [...], "customer": 2}`
  ignored `customer` and returned every customer's rows.
- `$group` without accumulators returns one row per group, not one per record. `{"_id": {}}` is one
  group of every row.
- A `$sort` before a `$group` by field no longer splits the groups by the sorted column.

### Query tool: data a collection doesn't publish

- Without `$project`, rows held every column of the model, including fields left out of `fields` or
  listed in `exclude_fields`. They now hold the published fields.
- `$match`, `$sort`, `$group`, `$project` and lookup aliases could reach any column, also through
  `__` paths (`customer__email`) and Django lookups in field names (`name__icontains`, which also
  bypassed `extra_filters`). They now reach published fields and the primary key only.
- `$lookup` ignored the target collection's `get_queryset()`, so a join read rows the collection
  hides (another tenant's, say). It now reads through it: a reference outside it reads as `null`.
- `$lookup.from` wasn't checked against the reference, so a join could reach a model no collection
  publishes. It must now name the collection the reference points at (a proxy of its model counts).
- `$text` and `$search` searched fields listed in `exclude_fields`.

### Query tool: other changes

- `$project` supports exclusion: `{"status": 0}` drops fields, `{"_id": 0}` the primary key.
- An empty result returns `[]` instead of no content.

### New features

- **Skills:** `DjangoMCP(skills=<dir>)` publishes `SKILL.md` playbooks through the MCP Skills extension
  (`io.modelcontextprotocol/skills`), ported from ror-mcp-server. See [Skills](#skills).
- **Confirming writes:** `@confirm` on a toolset method makes the client ask the user before the tool
  runs (MCP elicitation), ported from ror-mcp-server. See
  [Asking the user before a tool runs](#asking-the-user-before-a-tool-runs).
- `requestState` (multi-round tool calls) is sealed with a key from `SECRET_KEY`, so every worker
  accepts it. The SDK's default key is per process.

### Testing

- A parity suite (`test/parity/`, from [ror-mcp-server](https://github.com/frutik/ror-mcp-server)):
  a reference app, 119 recorded calls and their exact output on SQLite, PostgreSQL and MySQL.
  See [test/parity/README.md](test/parity/README.md).

---

## Features

- Expose Django models and logic as **MCP tools**.
- Serve an MCP endpoint inside your Django app.
- Easily integrate with AI agents, MCP Clients, or tools like Google ADK.

---

## Quick Start

### 1️⃣ Install

This fork isn't on PyPI: `pip install django-mcp-server` installs upstream, without the changes listed in
[Differences from upstream](#differences-from-upstream). Install it from GitHub:

```bash
pip install "django-mcp-server @ git+https://github.com/frutik/django-mcp-server.git"
```

With [skills](#skills) support (adds PyYAML):

```bash
pip install "django-mcp-server[skills] @ git+https://github.com/frutik/django-mcp-server.git"
```

Pin a commit for reproducible installs, for example in `requirements.txt`:

```
django-mcp-server[skills] @ git+https://github.com/frutik/django-mcp-server.git@<commit-sha>
```

With Poetry: `poetry add "git+https://github.com/frutik/django-mcp-server.git" --extras skills`.
With uv: `uv add "django-mcp-server[skills] @ git+https://github.com/frutik/django-mcp-server.git"`.

---

### 2️⃣ Configure Django

✅ Add `mcp_server` to your `INSTALLED_APPS`:

```python
INSTALLED_APPS = [
    # your apps...
    'mcp_server',
]
```

✅ Add the **MCP endpoint** to your `urls.py`:

```python
from django.urls import path, include

urlpatterns = [
    # your urls...
    path("", include('mcp_server.urls')),
]
```

By default, the MCP endpoint will be available at `/mcp`.

---

### 3️⃣ Define MCP Tools

In mcp.py create a subclass of `ModelQueryToolset` to give access to a model :

```python
from mcp_server import ModelQueryToolset
from .models import *


class BirdQueryTool(ModelQueryToolset):
    model = Bird

    def get_queryset(self):
        """self.request can be used to filter the queryset"""
        return super().get_queryset().filter(location__isnull=False)

class LocationTool(ModelQueryToolset):
    model = Location

class CityTool(ModelQueryToolset):
    model = City

```

A collection publishes only what its `fields` and `exclude_fields` allow: query results, `$match`,
`$sort`, `$group` and `$lookup` aliases cannot reach other columns, nor references to models that
no collection of the same server publishes. The primary key can always be queried. `get_queryset()`
bounds the collection's rows, also when another collection joins it through `$lookup`: a reference
to a row outside it reads as null.

Or create a sub class of `MCPToolset` to publish generic methods (private _ methods are not published) 

Example:
```python
from mcp_server import MCPToolset
from django.core.mail import send_mail

class MyAITools(MCPToolset):
    def add(self, a: int, b: int) -> list[dict]:
        """A service to add two numbers together"""
        return a+b

    def send_email(self, to_email: str, subject: str, body: str):
        """ A tool to send emails"""

        send_mail(
             subject=subject,
             message=body,
             from_email='your_email@example.com',
             recipient_list=[to_email],
             fail_silently=False,
         )
```

---

### Verify with MCP Inspect

Use the management commande mcp_inspect to ensure your tools are correctly declared : 

```bash
python manage.py mcp_inspect
```

### Use the MCP with any MCP Client

The mcp tool is now published on your Django App at `/mcp` endpoint. 

**IMPORTANT** For production setup, on non-public data, consider enabling 
authorization through : DJANGO_MCP_AUTHENTICATION_CLASSES

### Test with MCP Python SDK

You can test it with the python mcp SDK :

```python
from mcp.client.streamable_http import streamable_http_client
from mcp import ClientSession


async def main():
    # Connect to a streamable HTTP server
    async with streamable_http_client("http://localhost:8000/mcp") as (
        read_stream,
        write_stream,
    ):
        # Create a session using the client streams
        async with ClientSession(read_stream, write_stream) as session:
            # Initialize the connection
            await session.initialize()
            # Call a tool
            tool_result = await session.call_tool("get_alerts", {"state": "NY"})
            print(tool_result)

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())
```

Replace `http://localhost:8000/mcp` by the acutal Django host and run this cript.

### Use from Claude AI

As of **June 2025** Claude AI support now MCPs through streamable HTTP protocol with preè-requisites :
* 
* Setup OAuth2, for example :
  * Install [Django Oauth Toolkit](https://django-oauth-toolkit.readthedocs.io/en/latest/))
  * Include `'oauth2_provider.contrib.rest_framework.OAuth2Authentication'` in `DJANGO_MCP_AUTHENTICATION_CLASSES` in `settings.py`
* Claude AI requires Dynamic Client Registration. as of today [it is not supported by django oauth toolkit](github.com/jazzband/django-oauth-toolkit/issues/670) but you can use [This Django Oauth Toolkit DCR Add-On](https://github.com/omarbenhamid/django-oauth-toolkit-dcr)
* Unless you implement OAuth server Metadata RFC correctly, you need to keep OAuth2 URLS (`/register`, `/token` and `/authorize` at their default location).


### Test in Claude Desktop

You can [test MCP servers in Claude Desktop](https://modelcontextprotocol.io/quickstart/server). As for now
claude desktop only supports local MCP Servers. So you need to have your app installed on the same machine, in a
dev setting probably.

For this you need :

1. To install Claude Desktop from [claude.ai](https://claude.ai)
2. Open File > Settings > Developer and click **Edit Config**
3. Open `claude_desktop_config.json` and setup your MCP server :
   ```json
   {
    "mcpServers": {
        "test_django_mcp": {
            "command": "/path/to/interpreter/python",
            "args": [
                "/path/to/your/project/manage.py",
                "stdio_server"
            ]
        }
    }
   ```

**NOTE** `/path/to/interpreter/` should point to a python interpreter you use (can be in your venv for example)
and `/path/to/your/project/` is the path to your django project.



## Demo app

[`examples/mcpexample`](examples/mcpexample) is a small Django project, a bird counter, that uses every
feature in this README. Run it:

```bash
pip install -e ".[skills]" djangorestframework-csv drf-excel
cd examples/mcpexample
python manage.py runserver
```

The bundled `db.sqlite3` already has birds, locations and cities in it.

### Endpoints

| Endpoint | Server | Auth | Serves |
|---|---|---|---|
| `/mcp` | global (`mymcp`), stateful | DRF token | query tool, custom tools, DRF tools |
| `/mcpunsecured` | the same global server | none | the same tools, for quick local tries |
| `/altmcp` | `altserver`, stateless | none | the bird-census skill and the `@confirm` tools |

For `/mcp`, create a token in Django Admin (`/admin/`, *Auth Token*) and send
`Authorization: Token <key>`.

### What it shows

All in [`bird_counter/mcp.py`](examples/mcpexample/bird_counter/mcp.py):

- **Query tool:** `ModelQueryToolset` collections for `Bird`, `Location` and `City`. `BirdQuery` narrows
  rows with `get_queryset()` and answers in CSV (`output_format = "csv"`).
- **Custom toolset:** `SpeciesCount.increment_species`, with its output serialized by a DRF serializer
  (`@drf_serialize_output`). Methods starting with `_` aren't published.
- **Low-level tools:** `get_species_count` (`@mcp.tool()`, async) on the global server, and
  `get_bird_news` on the secondary server.
- **DRF views as tools:** create, update, delete and list tools for `Location`, built from DRF views and
  viewsets with `drf_publish_*_mcp_tool`.
- **Secondary endpoint:** `second_mcp = DjangoMCP(name="altserver", stateless=True, skills=...)`, served
  at `/altmcp`. See [Secondary MCP endpoint](#secondary-mcp-endpoint).
- **Skills:** [`bird_counter/mcp_skills/bird-census/SKILL.md`](examples/mcpexample/bird_counter/mcp_skills/bird-census/SKILL.md)
  tells the client how to log sightings and reset counts. See [Skills](#skills).
- **Confirmations:** `BirdCensusTools.reset_species_count` always asks the user before it runs.
  `record_sighting` asks only for more than 100 birds. See
  [Asking the user before a tool runs](#asking-the-user-before-a-tool-runs).
- **Auth and output:** token authentication (`DJANGO_MCP_AUTHENTICATION_CLASSES`), JSON and CSV renderers
  (`DJANGO_MCP_OUTPUT_RENDERER_CLASSES`) and the `get_server_instructions` tool, all set in
  [`mcpexample/settings.py`](examples/mcpexample/mcpexample/settings.py).

Skills and confirmations need a client that speaks MCP 2026-07-28. A confirmation also needs form
elicitation. Other clients just don't see the skill, and get an error from a `@confirm` tool, which
doesn't run.

Run its tests with `pytest bird_counter/tests.py` (needs `pytest-django`) from `examples/mcpexample`.

## Skills

### What a skill is

A skill is a playbook for the AI client: a Markdown file (`SKILL.md`) that explains how to do one kind
of task with your server's tools and collections. For example, "how to build the monthly sales report":
which collection to query, which filters always apply, a worked pipeline, how to present the result.

The client sees only each skill's name and one-line description. It loads the full text when a task
calls for it, so a skill costs context only when it's used. Tool descriptions, `instructions` and
`extra_instructions` work the other way: they're sent to every session in full.

| Put it in… | When it is… |
|---|---|
| a tool description or `extra_instructions` | short, and needed for almost every call ("prices are in EUR") |
| server `instructions` | short, and true for the whole server |
| a skill | longer guidance for one kind of task: steps, rules, examples |

Skills are served through the MCP Skills extension (`io.modelcontextprotocol/skills`). In Claude Code
they show up as `/<server>:<skill>`. Clients without skills support ignore them.

### Add a skill

1. **Install with the `skills` extra**, which adds PyYAML to read the skill files:

   ```bash
   pip install "django-mcp-server[skills] @ git+https://github.com/frutik/django-mcp-server.git"
   ```

2. **Point the server at a skills directory.** Use a stateless server: clients discover skills over
   the 2026-07-28 protocol, which a stateful server can't answer (see
   [Stateful and stateless servers](#stateful-and-stateless-servers)).

   ```python
   # settings.py
   DJANGO_MCP_GLOBAL_SERVER_CONFIG = {
       "stateless": True,
       "skills": BASE_DIR / "mcp_skills",
   }
   ```

   For a [secondary server](#secondary-mcp-endpoint), pass it to the constructor:
   `DjangoMCP(name="reports", stateless=True, skills=BASE_DIR / "mcp_skills" / "reports")`.

3. **Create the skill:**

   ```bash
   python manage.py mcp_skill monthly-sales   # --dir <path> for another server's directory
   ```

   This writes `mcp_skills/monthly-sales/SKILL.md` and a `.gitignore` that keeps editor backups out.

4. **Write it.** The frontmatter between the `---` lines needs `name` (the directory name) and
   `description`. The description is all the client sees before it loads the skill, so say what the
   skill is for and when to use it. The body is free Markdown:

   ```markdown
   ---
   name: monthly-sales
   description: Build the monthly sales report (revenue and order count per status). Use when asked for sales figures for a month.
   ---

   # Monthly sales

   1. Query the `order` collection. Always `$match` on `placed_at` for the month and leave out
      `status: "cancelled"`.
   2. Group by status:
      `[{"$match": {...}}, {"$group": {"_id": "$status", "orders": {"$sum": 1}, "revenue": {"$sum": "$total"}}}]`
   3. Show a table: status, orders, revenue (EUR, two decimals), then the totals.

   For the layout, see [example.md](example.md).
   ```

5. **Add supporting files if you need them.** Every file in the skill's directory is published with
   it (example output, reference tables, scripts). Link to them from `SKILL.md` by relative path. A
   subdirectory with its own `SKILL.md` is a separate skill.

6. **Restart the server.** Skills are read at startup. `runserver` restarts by itself when a skill
   file changes.

Check that it's served: `python manage.py mcp_inspect` lists each skill's `SKILL.md` under
"Resources", with its description.

```
mcp_skills/
  .gitignore
  monthly-sales/
    SKILL.md
    example.md
  order-lookup/
    SKILL.md
```

### Rules and limits

- **Names:** `name` is lowercase letters, digits and single hyphens (at most 64 characters), and must
  equal the directory name. `description` is at most 1024 characters. File and directory names may use
  letters, digits and `- . _ ~`.
- **Frontmatter is strict YAML:** quote values that YAML libraries read differently: `'yes'`, `'no'`,
  `'on'`, dates (`'2024-01-01'`), `'017'`, `'1e3'`. Tags, anchors, aliases and duplicate keys are
  refused. Clients re-read `SKILL.md` and compare it with what the server sent, so it must read the
  same everywhere.
- **Everything is published:** every regular file in a skill directory, editor backups included, except
  dotfiles and symbolic links. Hard links are refused. Keep secrets out.
- **Size:** at most 512 files and 16 MiB per skill.
- **Startup checks:** a broken skill stops the server from starting with an `ImproperlyConfigured`
  error naming the server and the file. A file changed after startup is refused until a restart.
- **Stateful servers:** they can only speak the older 2025-11-25 protocol, which has no way to advertise
  extensions. Clients there see the `SKILL.md` files only as plain resources.
- **Every client of a server sees the same skills.** For skills only some users may see, use a
  separate server with its own authentication.

## Asking the user before a tool runs

`@confirm` makes the client ask the user before a tool runs. The client shows a form with the tool's
name and every argument, and the tool runs only if the user accepts. Use it for tools that change or
delete data.

```python
from mcp_server import MCPToolset, confirm

class RefundTools(MCPToolset):
    mcp_server = support_mcp          # a stateless server, see below

    @confirm
    def refund_order(self, order_id: int) -> str:
        """Refund an order in full."""
        ...

    @confirm(when=lambda args: args["amount"] > 100)   # ask only for larger refunds
    def refund(self, order_id: int, amount: float) -> str:
        ...
```

How it works: on the first call the server answers "input required" (MCP 2026-07-28, SEP-2322) with
a confirmation form instead of running the tool. The client asks the user and calls the tool again with
the answer. The tool's code runs only then, once, and only after "accept". On "decline" or "cancel" the
client gets a normal result, "The user declined refund_order.", so the model doesn't retry.

**Requirements and limits:**

- **A stateless server.** Clients confirm over MCP 2026-07-28, which only stateless servers accept (see
  [Stateful and stateless servers](#stateful-and-stateless-servers)). `@confirm` on a stateful server's
  toolset raises `ImproperlyConfigured` at startup.
- **A client that supports form elicitation** on MCP 2026-07-28. Other clients get an error and the tool
  doesn't run.
- **Arguments up to 2 KiB.** The user must see everything that will run, so longer arguments are refused,
  not cut.
- **Not authorization.** The client produces the answer: a client can send "accept" without asking anyone.
  Check permissions in your authentication and in the tool itself.
- **Safe to repeat.** The answer is sealed and bound to this server, this tool and these exact arguments,
  so it can't approve a different call. But for 10 minutes the same accepted call can be sent again, and
  runs again. A `@confirm` tool must be safe to run twice.
- **Sealed with a key from `SECRET_KEY`.** Every worker accepts what another one issued. Rotating `SECRET_KEY`
  cancels pending confirmations unless the old key is in `SECRET_KEY_FALLBACKS`.
- `@confirm` tools return plain text content, without `structuredContent` or an output schema.
- `@confirm` works on `MCPToolset` methods; DRF tools and the query tool don't use it.

## Advanced topics

### Publish Django Rest Framework APIs as MCP Tools

You can use `drf_publish_create_mcp_tool` / `drf_publish_update_mcp_tool` / `drf_publish_delete_mcp_tool` / 
`drf_publish_list_mcp_tool` as annotations or method calls to register DRF CreateModelMixin / UpdateModelMixin 
/ DestroyModelMixin / ListModelMixin based views  to MCP tools seamlessly. Django MCP Server will generate the schemas
to allow MCP Clients to use them.

**NOTE** in some *older DRF versions* schema generation is not supported out of the box, you should then provide to the registration
annotation the 

```python
from mcp_server import drf_publish_create_mcp_tool

@drf_publish_create_mcp_tool
class MyModelView(CreateAPIView):
    """
    A view to create MyModel instances
    """
    serializer_class=MySerializer

```
notice that the docstring of the view is used as instructions for the model.
You can better tune this like :

```python
@drf_publish_create_mcp_tool(instructions="Use this view to create instances of MyModel")
class MyModelView(CreateAPIView):
    """
    A view to create MyModel instances
    """
    serializer_class=MySerializer

```

Finally, you can register after hand in mcp.py for example with: 

```python
drf_publish_update_mcp_tool(MyDRFAPIView, instructions="Use this tool to update my model, but use it with care")
```


**IMPORTANT** 

Notice that **builti-in authentication classes are disabled** by default along with filter_backends, permission_classes and pagination_class, that's because
the MCP authentication is used.

Since the pagination_class is also disabled, you will need to account for that if you're using an existing paginated DRF view (`self.paginator` will be `None`).


### Django Rest Framework Serializer integration

You can annotate a tool with `drf_serialize_output(...)` to serialize its output using
django rest framework, like : 

```python
from mcp_server import drf_serialize_output
from .serializers import FooBarSerializer
from .models import FooBar

class MyTools(MCPToolset):
   @drf_serialize_output(FooBarSerializer)
   def get_foo_bar():
       return FooBar.objects.first()
```

### Use low level mcp server annotation

You can import the DjangoMCP server instance and use MCPServer annotations to declare
mcp tools and resources :

```python
from mcp_server import mcp_server as mcp
from .models import Bird


@mcp.tool()
async def get_species_count(name: str) -> int:
    '''Find the ID of a bird species by name (partial match). Returns the count.'''
    ret = await Bird.objects.filter(species__icontains=name).afirst()
    if ret is None:
        ret = await Bird.objects.acreate(species=name)
    return ret.count

@mcp.tool()
async def increment_species(name: str, amount: int = 1) -> int:
    '''
    Increment the count of a bird species by a specified amount.
    Returns the new count.
    '''
    ret = await Bird.objects.filter(species__icontains=name).afirst()
    if ret is None:
        ret = await Bird.objects.acreate(species=name)
    ret.count += amount
    await ret.asave()
    return ret.count
```

⚠️ **Important**:
1. Always use **Django's async ORM API** when you define async tools.
2. Be careful not to return a QuerySet as it will be evaluated asynchroniously which would create errors.

### Customize the default MCP server settings

In `settings.py` you can initialize the `DJANGO_MCP_GLOBAL_SERVER_CONFIG` parameter. These will be 
passed to the `MCPServer` server during initialization
```python
DJANGO_MCP_GLOBAL_SERVER_CONFIG = {
    "name":"mymcp",
    "instructions": "Some instructions to use this server",
    "stateless": False
}
```


### Stateful and stateless servers

A server is **stateful** by default. Set `"stateless": True` in `DJANGO_MCP_GLOBAL_SERVER_CONFIG`, or
pass `stateless=True` to a `DjangoMCP` you create, to make it **stateless**.

| | Stateful (default) | Stateless |
|---|---|---|
| Sessions | `initialize` opens a session and returns an `Mcp-Session-Id`, which every later request must send (400 without it, 404 once it's gone; `DELETE` ends it). | No sessions: every request stands alone. |
| State between calls | `self.request.session` in toolsets, a [Django session](https://docs.djangoproject.com/en/5.2/topics/http/sessions/) (the session backend must be set up; the session middleware isn't needed). | None: `self.request` has no `session`. |
| Protocol versions | 2025-xx only. A 2026-07-28 client (no `initialize`, no session id) gets 400 and must fall back to `initialize`. | 2025-xx and 2026-07-28. |
| [Skills](#skills) | Served, but not advertised: 2025-xx has no way to declare extensions. | Advertised and served. |
| Scaling | Any worker can serve a session, through the session backend. | Nothing to share. |

**Choose stateless** unless your tools keep state in `self.request.session`: it accepts the newer
protocol, which clients such as Claude Code use first, and it's the only mode where clients discover
skills.

Neither mode streams: every request gets one JSON response. The server can't send notifications,
progress updates or log messages during a call, nor make requests to the client (sampling,
elicitation, roots). That keeps it working on plain WSGI.

**IMPORTANT** State lives in Django sessions, not in the server object. If you use the low level
`@mcp_server.tool()` annotation, for example, Python state on the server instance isn't preserved
between calls: in a WSGI deployment requests can be served by different processes and threads.

### Authorization

The MCP endpoint supports [Django Rest Framework authorization classes](https://www.django-rest-framework.org/api-guide/authentication/)
You can set them using `DJANGO_MCP_AUTHENTICATION_CLASSES` in `settings.py` ex. :

```python
DJANGO_MCP_AUTHENTICATION_CLASSES=["rest_framework.authentication.TokenAuthentication"]
```

**IMPORTANT** Now the [MCP Specification version 2025-03-26](https://modelcontextprotocol.io/specification/2025-03-26/basic/authorization)
advices to use an OAuth2 workflow, so you should integrate 
[django-oauth-toolkit with djangorestframework integration](https://django-oauth-toolkit.readthedocs.io/en/latest/rest-framework/getting_started.html) 
setup, and use `'oauth2_provider.contrib.rest_framework.OAuth2Authentication'` in
`DJANGO_MCP_AUTHENTICATION_CLASSES`. Refer to [the official documentation of django-oauth-toolkit](https://django-oauth-toolkit.readthedocs.io/en/latest/rest-framework/getting_started.html) 

### Advanced / customized setup of the view

You can in your urls.py mount the MCPServerStreamableHttpView.as_view() view and customize it with any extra parameters.

### Custom output format (renderers) for ModelQueryToolset

You can define any [DRF rendrer](https://www.django-rest-framework.org/api-guide/renderers/) to produce output, for this 
it must be declared in your settings:

```python
DJANGO_MCP_OUTPUT_RENDERER_CLASSES = [
    "rest_framework.renderers.JSONRenderer",
    "rest_framework_csv.renderers.CSVRenderer"
]
```

Then in your `ModelQueryToolset` declaration you can add 

```python
    ...
    output_format="csv"
```

further you can instruct the tool to attach the result as an [MCP Embedded Resource] rather than direct return with

```python
    ...
    output_as_resource=True
```

*NOTE* some renderers like `drf-excel` are designed in a way that does not allow using them outside of DRF View, they will not 
work here..

### Secondary MCP endpoint
in `mcp.py`
```python
from mcp_server.djangomcp import DjangoMCP

second_mcp = DjangoMCP(name="altserver")

@second_mcp.tool()
async def my_tool():
    ...
```

in urls.py 
```python
...
from yourapp.mcp import second_mcp
...
path("altmcp", MCPServerStreamableHttpView.as_view(mcp_server=second_mcp))
...
```

**IMPORTANT** When you do this the DJANGO_MCP_AUTHENTICATION_CLASSES settings is **ignored** and 
your view is unsecure. You **SHOULD** [Setup DRF Authentication](https://www.django-rest-framework.org/api-guide/authentication/)
for your view, for exemple : 
```python
...
MCPServerStreamableHttpView.as_view(permission_classes=[IsAuthenticated], authentication_classes=[TokenAuthentication])
...
```

## Testing

### The server
You can set up your own app or use the [demo app](#demo-app).

### The client

By default, your MCP Server will be available as a 
[stateless streamable http transport](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#streamable-http) 
endpoint at <your_django_server>/mcp (ex. http://localhost:8000/mcp) (*without / at the end !).

There are many ways to test :

1. Using the test [MCP Client script : test/test_mcp_client.py](test/test_mcp_client.py)  
2. You can test using [MCP Inspector tool](https://github.com/modelcontextprotocol/inspector) 
3. or any compatible MCP Client like google agent developement kit.

---

## Integration with Agentic Frameworks and MCP Clients

### Google Agent Developement Kit Example

**NOTE** as of today the [official google adk does not support StreamableHTTP Transport](https://github.com/google/adk-python/issues/479) 
but you could use [this fork](https://github.com/omarbenhamid/google-adk-python)

Then you can use the [test agent in test/test_agent](test/test_agent/agent.py) with by 
starting `adk web` in the `test` folder. Make sure first : 

1. Install adk with streamablehttp support : `pip install git+https://github.com/omarbenhamid/google-adk-python.git`
2. Start a django app with an MCP endpoint : `python manage.py runserver` in the `examples/mcpexample` folder.
2. If you use TokenAuthorization create an access token, for example in Django Admin of your app.
3. Setup in `test/test_agent/agent.py` the right endpoint location and authentication header
4. Enter the `test` folder.
5. Run `adk web`
6. In the shell you can for example use this prompt : "I saw woody woodpecker, add it to my inventory"


### Other clients
You can easily plug your MCP server endpoint into any agentic framework supporting MCP streamable http servers.
Refer to this [list of clients](https://modelcontextprotocol.io/clients)

---

## Settings

- **DJANGO_MCP_GLOBAL_SERVER_CONFIG** a configuration dictionnary for the global MCP server default to empty. It can include the following parmaters
   - name: a  name for the server
   - instructions: global instructions
   - stateless : when set to 'True' the server will not manage sessions 
   - skills : a directory of skill directories to publish (see Skills)

- **DJANGO_MCP_AUTHENTICATION_CLASSES** (default to no authentication) a list of reference to Django Rest Framework authentication classes to enfors in the main MCP view.
- **DJANGO_MCP_GET_SERVER_INSTRUCTIONS_TOOL** (default=True) if true a tool will be offered to obtain global instruction and tools will instruct the agent to use it, as agents do not always have the MCP server global instructions included in their system prompt.
- **DJANGO_MCP_ENDPOINT** (default="mcp") a string indicating the url endpoint used by the server. If you want it to have a trailing slash, for example, set it to "mcp/"

## Roadmap

- ✅ **Stateless streamable HTTP transport** (implemented)
- 🔜 **STDIO transport integration for dev configuration (ex. Claude Desktop)**
- 🔜 ****
- 🔜 **Stateful streamable HTTP transport using Django sessions**
- 🔜 **SSE endpoint integration (requires ASGI)**
- 🔜 **Improved error management and logging**

---

## Issues

If you encounter bugs or have feature requests, please open an issue on [GitHub Issues](https://github.com/omarbenhamid/django-mcp-server/issues).

---

## License

MIT License.
