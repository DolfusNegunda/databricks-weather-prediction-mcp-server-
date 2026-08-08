"""
Open-Meteo client backing the weather-forecast MCP server.

Two layers, kept separate on purpose (same split as the Day 2 weather-RAG
project's weather_client.py, which this deliberately mirrors):
  - network functions (geocode, fetch_forecast) -- thin wrappers over
    requests.Session that return raw API JSON and raise requests.HTTPError
    on a non-2xx response. They never catch that error -- the caller
    (weather_mcp_server.py's @mcp.tool wrappers) decides how to turn a
    failure into the {"status": "error", ...} shape the agent expects.
  - normalize functions (normalize_current, normalize_daily) -- pure, no
    network call, take already-fetched JSON and return the dict shapes the
    MCP tools return. That purity is what makes them testable against
    recorded fixtures with zero network in scripts/check_api.py.

Open-Meteo (https://open-meteo.com/) is used for both endpoints:
  - geocoding-api.open-meteo.com/v1/search  -- place name -> candidates
  - api.open-meteo.com/v1/forecast          -- current conditions + daily
Neither needs an API key, so unlike the other three sibling apps in this
workspace, this one has no Databricks secret to configure at all.
"""

from __future__ import annotations

import os
import time

import requests

OPEN_METEO_BASE_URL = (os.environ.get("OPEN_METEO_BASE_URL") or "https://api.open-meteo.com").rstrip("/")
OPEN_METEO_GEOCODING_BASE_URL = (
    os.environ.get("OPEN_METEO_GEOCODING_BASE_URL") or "https://geocoding-api.open-meteo.com"
).rstrip("/")
OPEN_METEO_USER_AGENT = os.environ.get("OPEN_METEO_USER_AGENT") or (
    "lakebase-weather-mcp (bootcamp homework; contact via github.com/DolfusNegunda)"
)

_TIMEOUT_SECONDS = 15
_GEOCODE_FETCH_COUNT = 10  # over-fetch so the disambiguation heuristic below has enough to work with

# A single match's population must be at least this many times the runner-up's
# for auto-resolution to kick in (see resolve_candidates() docstring).
_DOMINANCE_RATIO = 5

_session = requests.Session()
_session.headers.update({"User-Agent": OPEN_METEO_USER_AGENT})

# Forecast responses don't change meaningfully within a few minutes and the
# agent re-asks the same city repeatedly during evaluation -- cache by the
# exact request shape rather than hit the API every time.
_CACHE_TTL_SECONDS = 900
_forecast_cache: dict[tuple, tuple[float, dict]] = {}
_geocode_cache: dict[str, tuple[float, dict]] = {}


class LocationNotFound(ValueError):
    """Raised when a geocode query returns zero results."""


# ----------------------------------------------------------------------------
# WMO weather code -> human-readable description
# https://open-meteo.com/en/docs -- "WMO Weather interpretation codes (WW)"
# ----------------------------------------------------------------------------
WMO_CODES: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snow fall",
    73: "moderate snow fall",
    75: "heavy snow fall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


def describe_code(code: int | None) -> str:
    """Human-readable description for an Open-Meteo WMO weather_code.

    Falls back to a generic label rather than raising, so an unrecognized
    or missing code degrades gracefully instead of failing the whole tool.
    """
    if code is None:
        return "unknown"
    return WMO_CODES.get(int(code), f"unknown conditions (WMO code {code})")


def c_to_f(celsius: float) -> float:
    """Celsius -> Fahrenheit, rounded to 1 decimal."""
    return round(celsius * 9 / 5 + 32, 1)


def kmh_to_mph(kmh: float) -> float:
    """km/h -> mph, rounded to 1 decimal."""
    return round(kmh * 0.621371, 1)


# ----------------------------------------------------------------------------
# network layer
# ----------------------------------------------------------------------------


def geocode(query: str) -> list[dict]:
    """GET /v1/search -> raw list of candidate place dicts (may be empty).

    Raises requests.HTTPError on a non-2xx response. Never raises
    LocationNotFound itself -- that judgment belongs to resolve_candidates(),
    which is pure and therefore independently testable.
    """
    key = query.strip().lower()
    cached = _geocode_cache.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]["results"]

    url = f"{OPEN_METEO_GEOCODING_BASE_URL}/v1/search"
    response = _session.get(
        url,
        params={"name": query.strip(), "count": _GEOCODE_FETCH_COUNT, "language": "en", "format": "json"},
        timeout=_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    _geocode_cache[key] = (now, payload)
    return payload.get("results") or []


def fetch_forecast(lat: float, lon: float, days: int) -> dict:
    """GET /v1/forecast -> raw JSON with both `current` and `daily` blocks.

    `days` is the caller's already-clamped forecast_days (1-7). timezone=auto
    makes Open-Meteo return dates in the location's own local time, which is
    what lets get_forecast/get_outing_advice report back an ISO date the
    agent can quote without knowing "today" itself.
    """
    lat_r, lon_r = round(lat, 4), round(lon, 4)
    key = (lat_r, lon_r, days)
    cached = _forecast_cache.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    url = f"{OPEN_METEO_BASE_URL}/v1/forecast"
    response = _session.get(
        url,
        params={
            "latitude": lat_r,
            "longitude": lon_r,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,"
            "weather_code,wind_speed_10m,wind_direction_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,precipitation_sum,wind_speed_10m_max",
            "timezone": "auto",
            "forecast_days": days,
            "temperature_unit": "celsius",
            "wind_speed_unit": "kmh",
            "precipitation_unit": "mm",
        },
        timeout=_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload = response.json()
    _forecast_cache[key] = (now, payload)
    return payload


# ----------------------------------------------------------------------------
# pure layer
# ----------------------------------------------------------------------------


def normalize_place(raw: dict) -> dict:
    """Raw geocoding result -> the candidate shape every tool returns."""
    return {
        "name": raw.get("name"),
        "admin1": raw.get("admin1"),
        "country": raw.get("country"),
        "country_code": raw.get("country_code"),
        "latitude": raw.get("latitude"),
        "longitude": raw.get("longitude"),
        "timezone": raw.get("timezone"),
        "population": raw.get("population"),
    }


def resolve_candidates(query: str, raw_results: list[dict], max_results: int = 5) -> dict:
    """Turn raw geocode results into a resolved place or an ambiguity report.

    A plain "did the API return exactly one result" check is too strict:
    Open-Meteo's geocoder does fuzzy/typeahead matching, so a search for
    "Chicago" returns 5 results but only 2 are actually named "Chicago" (the
    US city, population ~2.66M, and a tiny Mexican village, population 9) --
    the rest are unrelated same-region suggestions. Conversely a search for
    "Springfield" returns 6+ US cities all literally named "Springfield"
    with no single dominant population, which genuinely is ambiguous and
    must not be silently guessed.

    The heuristic, in order:
      1. Filter to results whose `name` matches the query case-insensitively
         (falls back to all raw results if nothing matches exactly).
      2. Sort by population descending (unknown population sorts last).
      3. If there's exactly one exact-name match, or the top match's
         population is at least `_DOMINANCE_RATIO`x the runner-up's, resolve
         to it automatically.
      4. Otherwise, return status "ambiguous" with the top `max_results`
         candidates so the caller (the agent) asks the user, rather than
         guessing which Springfield.

    Raises LocationNotFound if raw_results is empty.
    """
    if not raw_results:
        raise LocationNotFound(f"No location found matching {query!r}.")

    normalized_query = query.strip().lower()
    exact = [r for r in raw_results if (r.get("name") or "").strip().lower() == normalized_query]
    pool = exact if exact else raw_results

    def _population(r: dict) -> int:
        return r.get("population") or 0

    ranked = sorted(pool, key=_population, reverse=True)

    auto_resolve = len(ranked) == 1
    if not auto_resolve and len(ranked) >= 2:
        top, runner_up = _population(ranked[0]), _population(ranked[1])
        auto_resolve = runner_up == 0 or top >= _DOMINANCE_RATIO * runner_up

    if auto_resolve:
        place = normalize_place(ranked[0])
        return {"status": "resolved", "place": place}

    candidates = [normalize_place(r) for r in ranked[:max_results]]
    return {
        "status": "ambiguous",
        "message": (
            f"{len(candidates)} places named {query!r} found; ask the user which one they mean "
            "(disambiguate by admin1/state and country) rather than guessing."
        ),
        "candidates": candidates,
    }


def normalize_current(payload: dict) -> dict:
    """Raw /v1/forecast JSON -> the get_current_weather tool's dict shape."""
    current = payload.get("current") or {}
    temp_c = current.get("temperature_2m")
    feels_c = current.get("apparent_temperature")
    wind_kmh = current.get("wind_speed_10m")
    code = current.get("weather_code")
    return {
        "as_of": current.get("time"),
        "timezone": payload.get("timezone"),
        "conditions": describe_code(code),
        "weather_code": code,
        "temperature_c": temp_c,
        "temperature_f": c_to_f(temp_c) if temp_c is not None else None,
        "feels_like_c": feels_c,
        "feels_like_f": c_to_f(feels_c) if feels_c is not None else None,
        "humidity_percent": current.get("relative_humidity_2m"),
        "precipitation_mm": current.get("precipitation"),
        "wind_speed_kmh": wind_kmh,
        "wind_speed_mph": kmh_to_mph(wind_kmh) if wind_kmh is not None else None,
        "wind_direction_deg": current.get("wind_direction_10m"),
        "is_day": bool(current.get("is_day")),
    }


def normalize_daily(payload: dict) -> list[dict]:
    """Raw /v1/forecast JSON -> one dict per day, in forecast order (day 0 = today)."""
    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    out = []
    for i, date in enumerate(times):
        temp_max_c = daily.get("temperature_2m_max", [None] * len(times))[i]
        temp_min_c = daily.get("temperature_2m_min", [None] * len(times))[i]
        wind_max_kmh = daily.get("wind_speed_10m_max", [None] * len(times))[i]
        code = daily.get("weather_code", [None] * len(times))[i]
        out.append(
            {
                "date": date,
                "conditions": describe_code(code),
                "weather_code": code,
                "temperature_max_c": temp_max_c,
                "temperature_max_f": c_to_f(temp_max_c) if temp_max_c is not None else None,
                "temperature_min_c": temp_min_c,
                "temperature_min_f": c_to_f(temp_min_c) if temp_min_c is not None else None,
                "precipitation_probability_max_percent": daily.get(
                    "precipitation_probability_max", [None] * len(times)
                )[i],
                "precipitation_sum_mm": daily.get("precipitation_sum", [None] * len(times))[i],
                "wind_speed_max_kmh": wind_max_kmh,
                "wind_speed_max_mph": kmh_to_mph(wind_max_kmh) if wind_max_kmh is not None else None,
            }
        )
    return out
