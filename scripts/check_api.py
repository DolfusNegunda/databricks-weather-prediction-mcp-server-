"""
Offline checks for the weather MCP server: open_meteo's normalize_*/
resolve_candidates functions, advisories' threshold logic, and
weather_mcp_server's @mcp.tool wrappers.

Fully offline -- no network call. Fixture JSON recorded from real Open-Meteo
responses lives in tests/fixtures/ so these checks run against real-shaped
data rather than invented dicts. weather_mcp_server's HTTP-touching
functions (open_meteo.geocode / open_meteo.fetch_forecast) are monkeypatched
with fakes that serve those fixtures before any tool is called.

Runnable as `python scripts/check_api.py` or pasted whole into a Databricks
notebook cell -- the project-root resolution below does not assume __file__
is defined.
"""

from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

try:
    _PROJECT_ROOT = Path(__file__).resolve().parent.parent
except NameError:
    _candidate = Path.cwd()
    while not (_candidate / "mcp_server").is_dir() and _candidate.parent != _candidate:
        _candidate = _candidate.parent
    _PROJECT_ROOT = _candidate

sys.path.insert(0, str(_PROJECT_ROOT / "mcp_server"))
_FIXTURES = _PROJECT_ROOT / "tests" / "fixtures"

PASSED = 0
FAILED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    global PASSED
    if condition:
        PASSED += 1
        print(f"PASS {name}")
    else:
        FAILED.append(name)
        print(f"FAIL {name} :: {detail}")
    return condition


def section(title: str) -> None:
    print(f"\n== {title} ==")


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


import open_meteo  # noqa: E402
import advisories  # noqa: E402
import weather_mcp_server as server  # noqa: E402

# ============================================================================
section("open_meteo: unit conversion")
# ============================================================================

check("c_to_f(0) == 32.0", open_meteo.c_to_f(0) == 32.0)
check("c_to_f(100) == 212.0", open_meteo.c_to_f(100) == 212.0)
check("c_to_f(-40) == -40.0", open_meteo.c_to_f(-40) == -40.0, str(open_meteo.c_to_f(-40)))
check("kmh_to_mph(0) == 0.0", open_meteo.kmh_to_mph(0) == 0.0)
check(
    "kmh_to_mph(100) rounds to 62.1",
    open_meteo.kmh_to_mph(100) == 62.1,
    str(open_meteo.kmh_to_mph(100)),
)

# ============================================================================
section("open_meteo: describe_code")
# ============================================================================

check("code 0 -> clear sky", open_meteo.describe_code(0) == "clear sky")
check("code 61 -> slight rain", open_meteo.describe_code(61) == "slight rain")
check("code 95 -> thunderstorm", open_meteo.describe_code(95) == "thunderstorm")
check("code None -> unknown", open_meteo.describe_code(None) == "unknown")
check(
    "unrecognized code degrades gracefully, does not raise",
    "unknown" in open_meteo.describe_code(9999),
)

# ============================================================================
section("open_meteo: normalize_current against real fixture")
# ============================================================================

_chicago_forecast = _fixture("forecast_chicago.json")
_current = open_meteo.normalize_current(_chicago_forecast)

check("normalize_current: temperature_c present", isinstance(_current["temperature_c"], (int, float)))
check(
    "normalize_current: temperature_f matches conversion",
    _current["temperature_f"] == open_meteo.c_to_f(_current["temperature_c"]),
)
check("normalize_current: conditions is a non-empty string", bool(_current["conditions"]))
check("normalize_current: timezone carried through", _current["timezone"] == _chicago_forecast["timezone"])
check("normalize_current: is_day is a bool", isinstance(_current["is_day"], bool))
check(
    "normalize_current: wind_speed_mph matches conversion",
    _current["wind_speed_mph"] == open_meteo.kmh_to_mph(_current["wind_speed_kmh"]),
)

# ============================================================================
section("open_meteo: normalize_daily against real fixture")
# ============================================================================

_daily = open_meteo.normalize_daily(_chicago_forecast)

check("normalize_daily: returns 7 days for a 7-day fixture", len(_daily) == 7, str(len(_daily)))
check("normalize_daily: day 0 date matches fixture", _daily[0]["date"] == _chicago_forecast["daily"]["time"][0])
check(
    "normalize_daily: temperature_max_f matches conversion",
    _daily[0]["temperature_max_f"] == open_meteo.c_to_f(_daily[0]["temperature_max_c"]),
)
check(
    "normalize_daily: every day has a precipitation_probability_max_percent",
    all(d["precipitation_probability_max_percent"] is not None for d in _daily),
)
check(
    "normalize_daily: dates are in ascending order",
    _daily == sorted(_daily, key=lambda d: d["date"]),
)

_miami_forecast = _fixture("forecast_miami.json")
_miami_daily = open_meteo.normalize_daily(_miami_forecast)
check("normalize_daily: Miami fixture also parses to 7 days", len(_miami_daily) == 7)

# ============================================================================
section("open_meteo: resolve_candidates -- auto-resolve vs ambiguous")
# ============================================================================

_chicago_geocode = _fixture("geocode_chicago.json")["results"]
_chicago_resolved = open_meteo.resolve_candidates("Chicago", _chicago_geocode)
check(
    "Chicago (dominant population) auto-resolves",
    _chicago_resolved["status"] == "resolved",
    _chicago_resolved,
)
check(
    "Chicago resolves to the US city, not the Mexican village",
    _chicago_resolved.get("place", {}).get("country") == "United States",
)

_austin_geocode = _fixture("geocode_austin.json")["results"]
_austin_resolved = open_meteo.resolve_candidates("Austin", _austin_geocode)
check("Austin auto-resolves", _austin_resolved["status"] == "resolved", _austin_resolved)

_springfield_geocode = _fixture("geocode_springfield_ambiguous.json")["results"]
_springfield_resolved = open_meteo.resolve_candidates("Springfield", _springfield_geocode)
check(
    "Springfield (no dominant population) is reported ambiguous, not guessed",
    _springfield_resolved["status"] == "ambiguous",
    _springfield_resolved,
)
check(
    "Springfield ambiguous response includes multiple candidates",
    len(_springfield_resolved.get("candidates", [])) > 1,
)
check(
    "Springfield candidates are capped at max_results",
    len(open_meteo.resolve_candidates("Springfield", _springfield_geocode, max_results=2)["candidates"]) == 2,
)

try:
    open_meteo.resolve_candidates("Xyzzyplorftown", [])
    check("resolve_candidates raises LocationNotFound on empty results", False, "did not raise")
except open_meteo.LocationNotFound:
    check("resolve_candidates raises LocationNotFound on empty results", True)

# ============================================================================
section("advisories: threshold boundaries")
# ============================================================================


def _day(**overrides) -> dict:
    base = {
        "date": "2026-01-01",
        "conditions": "clear sky",
        "weather_code": 0,
        "temperature_max_c": 20.0,
        "temperature_min_c": 15.0,
        "precipitation_probability_max_percent": 0,
        "precipitation_sum_mm": 0.0,
        "wind_speed_max_kmh": 10.0,
    }
    base.update(overrides)
    return base


check(
    "umbrella: 39% does not trigger",
    not next(a for a in advisories.evaluate_day(_day(precipitation_probability_max_percent=39))
             if a["code"] == "umbrella")["triggered"],
)
check(
    "umbrella: exactly 40% triggers (threshold is inclusive)",
    next(a for a in advisories.evaluate_day(_day(precipitation_probability_max_percent=40))
         if a["code"] == "umbrella")["triggered"],
)
check(
    "umbrella: 41% triggers",
    next(a for a in advisories.evaluate_day(_day(precipitation_probability_max_percent=41))
        if a["code"] == "umbrella")["triggered"],
)
check(
    "jacket: exactly 12.0C does not trigger (op is strict <)",
    not next(a for a in advisories.evaluate_day(_day(temperature_min_c=12.0)) if a["code"] == "jacket")[
        "triggered"
    ],
)
check(
    "jacket: 11.9C triggers",
    next(a for a in advisories.evaluate_day(_day(temperature_min_c=11.9)) if a["code"] == "jacket")["triggered"],
)
check(
    "freeze: exactly 0.0C triggers (threshold is inclusive)",
    next(a for a in advisories.evaluate_day(_day(temperature_min_c=0.0)) if a["code"] == "freeze")["triggered"],
)
check(
    "freeze: 0.1C does not trigger",
    not next(a for a in advisories.evaluate_day(_day(temperature_min_c=0.1)) if a["code"] == "freeze")[
        "triggered"
    ],
)
check(
    "heat: exactly 32.0C triggers",
    next(a for a in advisories.evaluate_day(_day(temperature_max_c=32.0)) if a["code"] == "heat")["triggered"],
)
check(
    "wind: exactly 40.0 km/h triggers",
    next(a for a in advisories.evaluate_day(_day(wind_speed_max_kmh=40.0)) if a["code"] == "wind")["triggered"],
)
check(
    "evaluate_day always returns all 5 threshold codes, triggered or not",
    {a["code"] for a in advisories.evaluate_day(_day())} == set(advisories.THRESHOLDS),
)
check(
    "every advisory carries its observed value and threshold",
    all("observed" in a and "threshold" in a for a in advisories.evaluate_day(_day())),
)

# ============================================================================
section("advisories: evaluate_range worst-case aggregation")
# ============================================================================

_mild_day = _day(date="2026-01-01")
_rainy_day = _day(date="2026-01-02", precipitation_probability_max_percent=80)
_range_result = advisories.evaluate_range([_mild_day, _rainy_day])
check(
    "a rainy day anywhere in the range triggers the umbrella advisory for the whole range",
    next(a for a in _range_result if a["code"] == "umbrella")["triggered"],
)
check(
    "evaluate_range on a single day matches evaluate_day",
    advisories.evaluate_range([_mild_day]) == advisories.evaluate_day(_mild_day),
)
check("evaluate_range on empty list returns empty list", advisories.evaluate_range([]) == [])

# ============================================================================
section("advisories: build_verdict")
# ============================================================================

check(
    "no triggered advisories -> mild-conditions verdict",
    "no special precautions" in advisories.build_verdict(advisories.evaluate_day(_day())).lower(),
)
_verdict_rain = advisories.build_verdict(
    advisories.evaluate_day(_day(precipitation_probability_max_percent=80))
)
check("umbrella verdict mentions umbrella", "umbrella" in _verdict_rain.lower(), _verdict_rain)

# ============================================================================
section("weather_mcp_server: tool docstrings")
# ============================================================================

_TOOLS = [server.resolve_location, server.get_current_weather, server.get_forecast, server.get_outing_advice]
for _tool in _TOOLS:
    _fn = _tool.fn if hasattr(_tool, "fn") else _tool
    _doc = _fn.__doc__ or ""
    check(f"{_fn.__name__} has a docstring", bool(_doc.strip()))
    check(f"{_fn.__name__} docstring has Args:", "Args:" in _doc, _fn.__name__)
    check(f"{_fn.__name__} docstring has Returns:", "Returns:" in _doc, _fn.__name__)

# ============================================================================
section("weather_mcp_server: no raw HTTP calls in the tool layer")
# ============================================================================

_server_source = (_PROJECT_ROOT / "mcp_server" / "weather_mcp_server.py").read_text(encoding="utf-8")
check(
    "weather_mcp_server.py does not import requests directly",
    "import requests" not in _server_source,
    "found a direct requests import -- HTTP calls belong in open_meteo.py",
)
_tree = ast.parse(_server_source)
_calls_requests = any(
    isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "requests"
    for node in ast.walk(_tree)
)
check("weather_mcp_server.py never references requests.* directly", not _calls_requests)

# ============================================================================
section("weather_mcp_server: tool behavior against monkeypatched network calls")
# ============================================================================

_real_geocode = open_meteo.geocode
_real_fetch_forecast = open_meteo.fetch_forecast


def _fake_geocode(query: str) -> list[dict]:
    fixtures_by_query = {
        "chicago": _chicago_geocode,
        "austin": _austin_geocode,
        "springfield": _springfield_geocode,
        "xyzzyplorftown": [],
    }
    return fixtures_by_query.get(query.strip().lower(), [])


def _fake_fetch_forecast(lat: float, lon: float, days: int) -> dict:
    """Mimic Open-Meteo's forecast_days truncation: the daily arrays are cut
    to `days` entries; `current` is unaffected (it's always "now")."""
    truncated = dict(_chicago_forecast)
    truncated["daily"] = {key: values[:days] for key, values in _chicago_forecast["daily"].items()}
    return truncated


open_meteo.geocode = _fake_geocode
open_meteo.fetch_forecast = _fake_fetch_forecast

_result = server.get_current_weather("Chicago")
check("get_current_weather('Chicago') succeeds against the fake", _result["status"] == "success", _result)
check("get_current_weather result has a current block", "current" in _result)

_result = server.get_forecast("Chicago", days=3)
check("get_forecast clamps and returns success", _result["status"] == "success", _result)
check("get_forecast('Chicago', days=3) returns 3 days", len(_result["daily"]) == 3, str(len(_result["daily"])))

_result = server.get_forecast("Chicago", days=999)
check(
    "get_forecast clamps an out-of-range days value to 7, not error",
    _result["status"] == "success" and _result["days_returned"] == 7,
    _result,
)

_result = server.get_outing_advice("Chicago", day_offset=1)
check("get_outing_advice succeeds for a single day", _result["status"] == "success", _result)
check("get_outing_advice returns a verdict string", isinstance(_result.get("verdict"), str) and _result["verdict"])
check(
    "get_outing_advice returns all 5 advisories",
    len(_result.get("advisories", [])) == len(advisories.THRESHOLDS),
)

_result = server.get_outing_advice("Chicago", day_offset=0, day_offset_end=2)
check(
    "get_outing_advice with a range returns the right date span",
    _result["date_range"]["start"] == _chicago_forecast["daily"]["time"][0]
    and _result["date_range"]["end"] == _chicago_forecast["daily"]["time"][2],
    _result.get("date_range"),
)

_result = server.get_outing_advice("Chicago", day_offset=-5, day_offset_end=999)
check(
    "get_outing_advice clamps out-of-range day_offset instead of erroring",
    _result["status"] == "success",
    _result,
)

_result = server.resolve_location("Springfield")
check(
    "resolve_location surfaces ambiguity rather than guessing",
    _result["status"] == "ambiguous",
    _result,
)

_result = server.get_current_weather("Springfield")
check(
    "get_current_weather propagates ambiguity instead of picking a city",
    _result["status"] == "ambiguous",
    _result,
)

_result = server.get_forecast("Xyzzyplorftown")
check(
    "an unresolvable location returns a clean error, not a crash",
    _result["status"] == "error" and isinstance(_result.get("message"), str),
    _result,
)

_result = server.resolve_location("41.85,-87.65")
check(
    "a raw lat,lon pair resolves without a geocoding call",
    _result["status"] == "resolved" and _result["place"]["latitude"] == 41.85,
    _result,
)


def _raising_fetch_forecast(lat, lon, days):
    raise Exception("simulated Open-Meteo outage")


open_meteo.fetch_forecast = _raising_fetch_forecast
_result = server.get_current_weather("Chicago")
check(
    "an adapter exception surfaces as a clean error dict, not a stack trace",
    _result["status"] == "error" and "message" in _result,
    _result,
)

open_meteo.geocode = _real_geocode
open_meteo.fetch_forecast = _real_fetch_forecast

# ============================================================================
section("no secrets, no key-shaped strings, no committed .env")
# ============================================================================

_app_yaml = (_PROJECT_ROOT / "mcp_server" / "app.yaml").read_text(encoding="utf-8")
check("app.yaml holds no connection string", "postgresql://" not in _app_yaml)
check("app.yaml holds no password field", "password" not in _app_yaml.lower())
check("app.yaml references no secret scope (none needed for Open-Meteo)", "secrets.get_secret" not in _app_yaml)
check(".env is not committed to the repo", not (_PROJECT_ROOT / ".env").exists())
_gitignore = (_PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
check(".gitignore excludes .env", ".env" in _gitignore)

# ============================================================================
section("Summary")
# ============================================================================

print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("Failed checks:")
    for name in FAILED:
        print(f"  - {name}")
    sys.exit(1)
else:
    print("ALL CHECKS PASSED")
