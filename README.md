# Lakebase Weather MCP

Day 3 homework: a weather-prediction **MCP server** exposing forecast tools to a **Databricks
Agent Bricks** agent, built to mirror the structure of the bootcamp reference
[`EcZachly/databricks-lakebase-app-day-3`](https://github.com/EcZachly/databricks-lakebase-app-day-3)
(an Alpaca Markets paper-trading MCP server) with a different domain and a different data source.

## Weather API and auth

**[Open-Meteo](https://open-meteo.com/)** -- geocoding + forecast, both keyless, no signup,
~10,000 calls/day on the free tier. This is the one auth decision worth calling out: the
homework's secret-storage requirement ("store it as a Databricks secret, never hardcode it") is
conditional on the chosen API needing a key at all. Open-Meteo doesn't, so **this app has no
Databricks secret, no `setup_secrets.py`, and no Lakebase connection whatsoever** -- unlike the
other three apps in this workspace, which all share one Lakebase instance and a `database`/
`lakebase-url` secret. There is nothing here to keep out of git except the trivial `env.example`
overrides (base URL, User-Agent), which is why `.env` is still gitignored on principle.

## Architecture

```
Agent Bricks agent  --(MCP tool calls)-->  mcp_server/weather_mcp_server.py  --(REST)-->  Open-Meteo
                                                      |
                                            mcp_server/advisories.py
                                            (pure threshold logic,
                                             no network)
```

- `mcp_server/weather_mcp_server.py` -- [FastMCP](https://gofastmcp.com/) server, `@mcp.tool`
  wrappers only. Validates input, delegates to the adapter, shapes errors as
  `{"status": "error", "message": ...}` so the agent can react instead of seeing a stack trace.
  No `import requests` here -- enforced by `scripts/check_api.py`.
- `mcp_server/open_meteo.py` -- the adapter. Every HTTP call and every bit of JSON parsing lives
  here, split into a network layer (raises on failure, never catches) and a pure `normalize_*`
  layer (testable with zero network against recorded fixtures).
- `mcp_server/advisories.py` -- pure threshold logic behind `get_outing_advice`. No network, no
  imports beyond stdlib.
- Served over streamable HTTP, the transport Databricks' MCP client/gateway expects when you
  [host your own MCP server as a Databricks App](https://docs.databricks.com/aws/en/agents/mcp-tools/custom-mcp).

## Tools

| Tool | Signature | What it does |
| --- | --- | --- |
| `resolve_location` | `(query, max_results=5)` | Geocodes a place name; reports ambiguity instead of guessing |
| `get_current_weather` | `(location)` | Temperature, humidity, wind, conditions right now |
| `get_forecast` | `(location, days=3)` | Daily high/low, precipitation chance, conditions, up to 7 days |
| `get_outing_advice` | `(location, day_offset=0, day_offset_end=None)` | Derived umbrella/jacket/freeze/heat/wind recommendation |

`location` accepts a place name (e.g. `"Austin, TX"`) or a raw `"lat,lon"` pair. Days are
selected by **offset from today** (`day_offset=0` today, `1` tomorrow, up to 6), never a date
string -- the calling agent has no reliable way to know today's date, so a date parameter would
invite it to guess. Every response that includes a date echoes back the resolved ISO date and
IANA timezone, so the agent can name the day it actually answered for.

### `get_outing_advice`: the derived-judgment tool

It doesn't just echo the forecast. It applies five documented, independently-justified
thresholds (`mcp_server/advisories.py`) and returns the observed value and threshold **alongside**
each verdict, so the agent can explain its reasoning instead of asserting it:

| Advisory | Threshold |
| --- | --- |
| umbrella | precipitation probability >= 40% |
| jacket | forecast low < 12C (54F) |
| freeze | forecast low <= 0C (32F) |
| heat | forecast high >= 32C (90F) |
| wind | forecast max wind >= 40 km/h (25 mph) |

Untriggered advisories are returned too (`"triggered": false`), so "no umbrella needed" is a
positive, explainable answer, not an absence. See [docs/demo/](docs/demo/) for a real example
where this matters: Austin in August triggers the *heat* advisory, not *jacket* -- a naive
keyword match on "jacket" would get that backwards.

### Ambiguity, not guessing

Open-Meteo's geocoder does fuzzy matching, so a search for "Chicago" returns 5 results (only 2
literally named "Chicago") while a search for "Springfield" returns 5+ US cities all literally
named "Springfield." `resolve_candidates()` in `open_meteo.py` auto-resolves when one exact-name
match has at least 5x the population of the runner-up (Chicago, IL vs. a village of 9 people in
Mexico) and reports `"status": "ambiguous"` with ranked candidates otherwise (no Springfield has
a dominant population) -- see its docstring for the full heuristic and [docs/demo/](docs/demo/)
for both cases captured against the real API.

## Local setup

```bash
cd mcp_server
python -m venv ../.venv && ../.venv/Scripts/activate      # Windows; bin/activate elsewhere
pip install -r requirements.txt
python weather_mcp_server.py                                # serves MCP on :8000
```

No `.env` is required -- Open-Meteo needs no key. `env.example` documents the optional overrides
(base URLs, User-Agent, port) if you want them.

The transport string `mcp.run(transport="http", ...)` is correct for `fastmcp>=3.2.0` (pinned in
`requirements.txt`, confirmed against 3.4.6 locally). If a different fastmcp major version
rejects that string, it's a version mismatch, not a typo -- check `pip show fastmcp` and use
`"streamable-http"` on a 2.x line instead.

Sanity-check the running server with an [MCP Inspector](https://docs.databricks.com/aws/en/agents/mcp-tools/connect-clients)
or by running `scripts/check_live.py` (see below) before deploying.

## Verification

Two scripts, following this workspace's `PASS`/`FAIL`, exit-non-zero-on-failure convention:

```bash
python scripts/check_api.py     # offline: 79 checks, no network, fixture-based
python scripts/check_live.py    # live: real Open-Meteo calls + an MCP initialize/tools-list handshake
```

`check_api.py` must pass before any commit. It uses real Open-Meteo response fixtures recorded
in `tests/fixtures/` (captured 2026-08-08) rather than invented JSON, so the offline checks are
real-shaped: unit conversion, WMO code descriptions, `normalize_current`/`normalize_daily` against
the fixtures, the auto-resolve-vs-ambiguous geocoding heuristic (Chicago vs. Springfield), every
threshold boundary in `advisories.py` (39/40/41%, exactly 12.0C, exactly 0C, etc.), every tool's
docstring has `Args:`/`Returns:`, no raw `requests` calls in the tool layer, every error path
returns a clean dict instead of propagating a stack trace, and `app.yaml`/`.gitignore` hold no
secrets.

`check_live.py` needs a running server (`python mcp_server/weather_mcp_server.py`) plus network
access; it hits Open-Meteo for real and performs a real MCP `initialize` -> `tools/list` handshake
against `http://localhost:8000/mcp`, asserting all four tools are advertised.

**Two deliberate deviations from this workspace's usual three-script convention** (all three
sibling apps have `check_api.py` + `check_sql.py` + `check_connection.py`): there is no
`check_sql.py` because this app executes no SQL, and `check_connection.py` is renamed
`check_live.py` because there is no database to connect to -- the live check is an API + MCP
protocol handshake instead.

## Deployment

Same Git-folder-to-Databricks-Apps pattern as every app in this workspace, and the same trap:
**a Git folder does not auto-pull.**

1. Push to this repo's remote.
2. In the workspace, open the Git folder -> **Pull**.
3. **Compute > Apps > Create app > Custom**, point the source at this repo's **`mcp_server/`
   subfolder** (so it picks up that folder's `app.yaml`). Deploy, copy the app URL.
4. **AI Gateway > MCPs > Add MCP**, paste the app URL as a streamable-HTTP endpoint (try
   appending `/mcp` if the bare URL is rejected -- that's where FastMCP's HTTP transport serves).
   Name it `weather-forecast`. Confirm Databricks introspects and lists all four tools.
5. **Agents > Agent Bricks > Create agent > Custom LLM**; under **Tools** add the
   `weather-forecast` MCP server (all four -- none of them mutate anything, so there's no
   "research-only" subset to carve out); paste the system prompt from
   [agent/system_prompt.md](agent/system_prompt.md); deploy.
6. Grant the agent access to the MCP server via Unity Catalog permissions if prompted -- the App
   sits behind OAuth and may need an explicit grant.

## Agent

- [agent/system_prompt.md](agent/system_prompt.md) -- the exact system prompt, including the
  `day_offset`-not-a-date-string convention and the guardrails (never state weather data that
  didn't come from a tool call; ask on ambiguity, don't guess; no severe-weather-alert source;
  report both C/F and km/h/mph).
- [agent/tools.md](agent/tools.md) -- which tools are registered and when each is called.

## Demo

[docs/demo/](docs/demo/) -- three natural-language questions, in two forms: direct MCP tool-call
traces against the running server, and the real Agent Bricks conversation transcript against the
deployed agent (`mcp-weather-forcaster`, Meta Llama 3.3 70B Instruct). Covers a straightforward
forecast question, the derived-judgment tool giving a non-obvious answer (heat, not jacket, for
Austin in August), and the ambiguity guardrail (Springfield, including a correct multi-turn
follow-up once the user picks a candidate). The transcript also surfaced a real limitation --
see [CLAUDE.md](CLAUDE.md)'s "Known gaps" for the day-of-week issue found in the Austin question.

## Out of scope

NWS severe-weather alerts, historical weather lookup, multi-city comparison, an optional
dashboard app, any Lakebase table, and any Databricks secret -- all deliberately left out to keep
this app fully keyless and stateless. `get_outing_advice`'s docstring says as much: "You have no
severe-weather-alert source" is baked into the agent's guardrails, not just this README.
