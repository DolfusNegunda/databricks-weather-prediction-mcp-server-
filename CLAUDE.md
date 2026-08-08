# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this
repository.

## What this is

A **weather-forecast MCP server** deployed as a Databricks App, exposing tools to a Databricks
Agent Bricks agent over [FastMCP](https://gofastmcp.com/)'s streamable-HTTP transport. Backed by
[Open-Meteo](https://open-meteo.com/) (keyless geocoding + forecast API) -- no Databricks secret,
no Lakebase, no database of any kind.

Built to mirror the shape of the bootcamp reference app
`EcZachly/databricks-lakebase-app-day-3` (an Alpaca Markets paper-trading MCP server) with a
different domain. Where this deliberately diverges from that reference or from this workspace's
other three sibling apps, the divergence is called out in "Hard-won constraints" below -- do not
"fix" it back.

## Commands

```bash
# setup
python -m venv .venv && .venv/Scripts/activate       # Windows; bin/activate elsewhere
pip install -r mcp_server/requirements.txt

# run locally -- no .env needed, Open-Meteo is keyless
cd mcp_server && python weather_mcp_server.py         # serves MCP on :8000

# verification -- see "Testing"
python scripts/check_api.py     # offline: 79 checks
python scripts/check_live.py    # live: real Open-Meteo calls + MCP initialize/tools-list handshake
```

## Testing

There is no pytest suite, following this workspace's convention. Two standalone scripts, each
printing `PASS`/`FAIL` per check, exiting non-zero on failure, ending with a count.

**`check_api.py` must pass before any commit: 79 checks.** No network, no real Open-Meteo call --
network functions (`open_meteo.geocode`, `open_meteo.fetch_forecast`) are monkeypatched with fakes
serving recorded fixture JSON (`tests/fixtures/*.json`, captured from the real API on 2026-08-08)
before any tool is exercised. Real-shaped fixtures over invented dicts is deliberate: it's what
caught the actual asymmetry between Chicago (auto-resolves) and Springfield (genuinely
ambiguous) during development.

**`check_live.py` is the live counterpart** -- not a database check like the sibling projects'
`check_connection.py` (there is no database here), but an Open-Meteo reachability check plus a
real MCP protocol handshake (`initialize` -> `notifications/initialized` -> `tools/list`) against
a locally running server, asserting all four tools are advertised with non-empty descriptions.

## Architecture

Request flow: `weather_mcp_server.py` (MCP tool surface, input validation, error shaping) ->
`open_meteo.py` (HTTP + normalization) -> Open-Meteo. `advisories.py` sits beside `open_meteo.py`
and is called by the `get_outing_advice` tool only -- pure functions, no network, no imports
beyond stdlib, so the threshold logic is testable independent of any API response shape.

- **`weather_mcp_server.py`** -- the only module with `@mcp.tool` decorators. Each tool validates/
  clamps its own input (day ranges, forecast length), calls into `open_meteo.py`/`advisories.py`,
  and catches everything into `{"status": "error", "message": ...}` or `{"status": "ambiguous",
  ...}` rather than letting an exception reach the agent as a stack trace. Never imports
  `requests` directly -- enforced by `check_api.py`'s AST check, not just a docstring promise.
- **`open_meteo.py`** -- the only module importing `requests`. Two layers on purpose (same split
  as the Day 2 weather-RAG project's `weather_client.py`): network functions
  (`geocode`/`fetch_forecast`) that return raw JSON and raise on a non-2xx response without
  catching it, and pure `normalize_*`/`resolve_candidates` functions that take already-fetched
  JSON and return the dict shapes the tools return. That split is what makes normalization and
  the disambiguation heuristic testable against static fixtures with zero network.
- **`advisories.py`** -- five independently-justified thresholds (see its module docstring),
  each returning `{code, triggered, reason, observed, threshold}` whether or not it triggered, so
  "no umbrella needed" is a positive, explainable answer rather than an absence. `evaluate_range`
  aggregates a multi-day window worst-case per threshold, not by averaging.

### Why day_offset, not a date string

`get_forecast` and `get_outing_advice` take `day_offset`/`day_offset_end` (0 = today, up to 6),
never an ISO date. The agent calling these tools has no reliable way to know today's date --
Agent Bricks does not guarantee injecting it into context -- so a `date` parameter would invite
the agent to silently guess, and "will it rain tomorrow?" could answer for the wrong day with no
error anywhere pointing at why. Every response carrying a date echoes the resolved ISO date back,
so the agent can quote the day it actually answered for instead of asserting one.

### The geocoding disambiguation heuristic

Open-Meteo's geocoder does fuzzy/typeahead matching, not exact lookup: searching "Chicago"
returns 5 results but only 2 are literally named "Chicago" (the US city, population ~2.66M, and a
Mexican village, population 9); searching "Springfield" returns 5+ US cities all literally named
"Springfield" with no dominant population. `resolve_candidates()` filters to exact-name matches,
then auto-resolves only if the top match's population is at least 5x the runner-up's -- otherwise
it reports `"status": "ambiguous"` with ranked candidates. Both cases are asserted in
`check_api.py` against real recorded fixtures, not invented ones, because this asymmetry is easy
to get wrong with synthetic test data that doesn't reproduce Open-Meteo's actual fuzziness.

## Hard-won constraints -- do not undo these

1. **No `import requests` anywhere in `weather_mcp_server.py`.** All HTTP goes through
   `open_meteo.py`. `check_api.py` asserts this both by string search and by walking the AST for
   any `requests.*` attribute access, because the homework's grading line is explicit: "no raw
   requests calls inside your `@mcp.tool` functions."
2. **`get_outing_advice` takes `day_offset`, never a `date` string.** See "Why day_offset, not a
   date string" above -- this was a design correction made *before* any code was written, not a
   bug found after the fact, because the failure mode (agent silently guesses today's date) has
   no error anywhere to catch it.
3. **`resolve_candidates()` does not treat ">1 result" as ambiguous.** A naive count check would
   make ordinary searches like "Chicago" ambiguous (5 raw results) even though only one is a
   real candidate. See the heuristic above.
4. **Every tool's error path returns `{"status": "error", "message": ...}` and every ambiguous
   path returns `{"status": "ambiguous", "candidates": [...]}` -- neither ever raises past the
   `@mcp.tool` boundary.** An MCP client seeing a Python traceback instead of a structured error
   is a worse failure mode than a slightly larger response shape.
5. **`advisories.py` has zero imports beyond stdlib and never touches `open_meteo.py` or the
   network.** This is what makes every threshold boundary (39/40/41%, exactly 0C, exactly 12.0C)
   testable as a pure function call in `check_api.py`.
6. **`app.yaml` has no `env` entry pointing at a secret scope.** Unlike every other app in this
   workspace, this one needs none -- adding one "for consistency" would be actively wrong, since
   there is nothing for it to hold.

## Conventions

- **Two verification scripts, not three.** No `check_sql.py` (this app executes no SQL --
  dropping it is deliberate, not an oversight) and `check_connection.py` is renamed
  `check_live.py` (no database to connect to; it's an API + MCP handshake).
- **Fixtures over invented JSON.** `tests/fixtures/*.json` are real, captured Open-Meteo
  responses, not hand-written dicts -- real API fuzziness (like the Chicago/Springfield
  asymmetry) doesn't show up in synthetic data.
- **Always return both unit systems.** Every temperature is `_c` and `_f`; every wind speed is
  `_kmh` and `_mph`. The agent doesn't know which system the end user prefers, so both are always
  present rather than configurable.
- **Untriggered advisories are data, not silence.** `get_outing_advice` always returns all 5
  threshold results, `triggered: true` or `false`, so a "no" answer is explainable too.

## Deploying

Git folder -> Apps, per `README.md`. Same trap as every app in this workspace: **a Git folder
does not auto-pull.** Push -> open the Git folder -> **Pull** -> **Deploy**.

`scripts/check_live.py --url <app-url>` will not work unmodified against the deployed app the
way it does against `localhost:8000` -- the deployed app sits behind Databricks OAuth, so a bare
`requests` call from outside the workspace won't authenticate. Verify the deployed app through
the **AI Gateway > MCPs** registration UI instead, which introspects the tool list through the
platform's own auth.

The MCP server deploys from the **`mcp_server/` subfolder** of this repo, not the repo root --
point the Databricks App's source at that subfolder so it picks up `mcp_server/app.yaml`.

## Known gaps

- No NWS severe-weather alerts, no historical lookup, no multi-city comparison tool, no dashboard
  app -- all explicitly out of scope for this submission (see README's "Out of scope").
- `check_live.py`'s MCP handshake has only been run against a local server; it has not been run
  against a deployed Databricks App, since that requires OAuth the script doesn't implement.
  Verify the deployed app through the AI Gateway registration UI instead (see "Deploying" above).
- **`day_offset` solves "the agent doesn't know today's date" but not "the agent doesn't know
  today's day-of-week."** Discovered via the real Agent Bricks transcript in `docs/demo/README.md`
  (see "Discovered during testing"): asked "should I bring a jacket to Austin this weekend?" on a
  Saturday, the agent picked `day_offset=2, day_offset_end=3` (Monday/Tuesday) instead of `0, 1`
  (today + tomorrow), because nothing in the tool responses tells it which day of the week
  `day_offset=0` actually is. The answer was still substantively correct by coincidence, not by
  correct reasoning. Not fixed for this submission -- the fix would be adding a `weekday` field
  to each entry in `open_meteo.normalize_daily()`'s output and a line in the system prompt telling
  the agent to read it before mapping relative terms ("this weekend," "next Friday") to an offset.
