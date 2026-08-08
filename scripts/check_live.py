"""
Live diagnostics for the weather MCP server.

Counterpart to check_api.py (fully offline, fixture-based) -- this script
makes real network calls. There is no database in this project (Open-Meteo
needs no key and this app touches no Lakebase instance), so unlike the
sibling projects' check_connection.py this is not a database check: it is
an Open-Meteo reachability check plus an MCP protocol handshake against a
locally running server.

    python mcp_server/weather_mcp_server.py &      # start the server first
    python scripts/check_live.py                   # then run this

Follows the same report convention as check_api.py: check(name, condition,
detail) prints "PASS name" or "FAIL name :: detail" and tallies a running
total; section(title) prints a banner; main() exits 1 if anything failed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT / "mcp_server"))

import requests  # noqa: E402

import open_meteo  # noqa: E402

_PASSED = 0
_FAILED = 0

_EXPECTED_TOOLS = {"resolve_location", "get_current_weather", "get_forecast", "get_outing_advice"}


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def check(name: str, condition: bool, detail: str = "") -> bool:
    global _PASSED, _FAILED
    if condition:
        _PASSED += 1
        print(f"PASS {name}")
    else:
        _FAILED += 1
        print(f"FAIL {name} :: {detail}")
    return condition


# ----------------------------------------------------------------------------
# 1. Open-Meteo reachability
# ----------------------------------------------------------------------------


def _check_open_meteo() -> None:
    section("1. Open-Meteo reachability")
    try:
        results = open_meteo.geocode("Chicago")
        check("geocoding API returns at least one result for 'Chicago'", len(results) > 0, str(results)[:200])
    except Exception as exc:  # noqa: BLE001
        check("geocoding API returns at least one result for 'Chicago'", False, f"{type(exc).__name__}: {exc}")
        return

    resolved = open_meteo.resolve_candidates("Chicago", results)
    if resolved["status"] != "resolved":
        check("Chicago resolves to a single place live", False, resolved)
        return
    check("Chicago resolves to a single place live", True)

    place = resolved["place"]
    try:
        payload = open_meteo.fetch_forecast(place["latitude"], place["longitude"], days=3)
        check("forecast API returns a current block", "current" in payload)
        check("forecast API returns a daily block with 3 days", len(payload.get("daily", {}).get("time", [])) == 3)
    except Exception as exc:  # noqa: BLE001
        check("forecast API call succeeds", False, f"{type(exc).__name__}: {exc}")


# ----------------------------------------------------------------------------
# 2. MCP handshake against a locally running server
# ----------------------------------------------------------------------------


def _check_mcp_server(base_url: str) -> None:
    section("2. MCP server handshake")
    mcp_url = base_url.rstrip("/") + "/mcp"
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

    try:
        init_response = requests.post(
            mcp_url,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "check_live.py", "version": "1.0"},
                },
            },
            headers=headers,
            timeout=15,
        )
    except requests.RequestException as exc:
        check(
            f"MCP server reachable at {mcp_url}",
            False,
            f"{type(exc).__name__}: {exc} -- is `python weather_mcp_server.py` running?",
        )
        return

    check(f"MCP server reachable at {mcp_url}", init_response.status_code == 200, init_response.status_code)
    session_id = init_response.headers.get("mcp-session-id")
    check("initialize response includes an mcp-session-id header", bool(session_id))

    if not session_id:
        return

    handshake_headers = {**headers, "mcp-session-id": session_id}
    try:
        requests.post(
            mcp_url,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=handshake_headers,
            timeout=15,
        )
        list_response = requests.post(
            mcp_url,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=handshake_headers,
            timeout=15,
        )
    except requests.RequestException as exc:
        check("tools/list call succeeds", False, f"{type(exc).__name__}: {exc}")
        return

    check("tools/list call returns 200", list_response.status_code == 200, list_response.status_code)

    body = list_response.text
    # The server may respond as plain JSON or as an SSE stream ("data: {...}");
    # handle both rather than assuming one.
    import json

    payload = None
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[len("data:") :].strip()
        if line.startswith("{"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue

    if payload is None:
        check("tools/list response parses as JSON", False, body[:300])
        return

    tools = {t["name"] for t in payload.get("result", {}).get("tools", [])}
    check(
        "all 4 expected tools are advertised",
        _EXPECTED_TOOLS.issubset(tools),
        f"expected {_EXPECTED_TOOLS}, got {tools}",
    )
    for tool in payload.get("result", {}).get("tools", []):
        check(f"tool '{tool['name']}' has a non-empty description", bool((tool.get("description") or "").strip()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--url", default="http://localhost:8000", help="Base URL of the locally running MCP server"
    )
    parser.add_argument("--skip-mcp", action="store_true", help="Only check Open-Meteo, skip the MCP handshake")
    args = parser.parse_args()

    _check_open_meteo()
    if not args.skip_mcp:
        _check_mcp_server(args.url)

    print(f"\n{_PASSED} passed, {_FAILED} failed")
    return 1 if _FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
