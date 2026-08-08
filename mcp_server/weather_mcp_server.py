"""
Weather-forecast MCP server.

Exposes weather tools over MCP (Model Context Protocol) so a Databricks
Agent Bricks agent can call them like any other tool:
    - resolve_location(query, max_results)
    - get_current_weather(location)
    - get_forecast(location, days)
    - get_outing_advice(location, day_offset, day_offset_end)

Backed by Open-Meteo (see open_meteo.py) -- no API key, no Databricks
secret, no Lakebase. This mirrors the pattern of
mcp_server/alpaca_mcp_server.py in the Day 3 reference
(EcZachly/databricks-lakebase-app-day-3): a thin FastMCP layer whose tool
functions only validate input, delegate to an adapter module, and shape
errors -- every HTTP call and every bit of parsing lives in open_meteo.py,
never here.

Deploy this as its own Databricks App (app.yaml + FastMCP entrypoint,
streamable HTTP -- see
https://docs.databricks.com/aws/en/agents/mcp-tools/custom-mcp), so an
Agent Bricks agent (or any MCP client) can register its URL as an external
MCP server.

Run locally:
    python weather_mcp_server.py
"""

import logging
import os

from fastmcp import FastMCP

import advisories
import open_meteo

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("weather-mcp-server")

mcp = FastMCP("weather-forecast")

_MIN_FORECAST_DAYS = 1
_MAX_FORECAST_DAYS = 7
_MAX_DAY_OFFSET = _MAX_FORECAST_DAYS - 1


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class _Ambiguous(Exception):
    """Internal signal carrying an ambiguity report up to a @mcp.tool wrapper."""

    def __init__(self, payload: dict):
        super().__init__(payload["message"])
        self.payload = payload


def _resolve(location: str, max_results: int = 5) -> dict:
    """Resolve `location` to {"status": "resolved"/"ambiguous", ...}.

    `location` accepts either a free-text place name (geocoded via
    Open-Meteo) or a raw "lat,lon" pair, mirroring the Day 2 weather-RAG
    project's dual-form location handling. This is the single place every
    tool goes through -- resolve_location returns its result directly;
    the other tools go through _resolve_or_raise below.
    """
    raw = location.strip()
    lat_str, sep, lon_str = raw.partition(",")
    if sep:
        try:
            lat, lon = float(lat_str.strip()), float(lon_str.strip())
            return {"status": "resolved", "place": {"name": raw, "latitude": lat, "longitude": lon}}
        except ValueError:
            pass  # not a lat,lon pair -- fall through to geocoding

    results = open_meteo.geocode(raw)
    return open_meteo.resolve_candidates(raw, results, max_results=max_results)


def _resolve_or_raise(location: str, max_results: int = 5) -> dict:
    """Like _resolve(), but raises _Ambiguous instead of returning it.

    Used by every tool except resolve_location itself, so a nested
    try/except in each tool can catch _Ambiguous alongside
    open_meteo.LocationNotFound in one place.
    """
    resolved = _resolve(location, max_results=max_results)
    if resolved["status"] == "ambiguous":
        raise _Ambiguous(resolved)
    return resolved["place"]


@mcp.tool
def resolve_location(query: str, max_results: int = 5) -> dict:
    """
    Resolve a free-text place name to geographic coordinates, or report
    which candidate places it could mean.

    Call this first whenever the user names a place, before calling any
    other tool -- it is how the agent finds out whether a location is
    resolvable at all, per the "only answer for locations you can resolve"
    guardrail.

    Args:
        query: Place name, e.g. "Chicago" or "Springfield". Also accepts a
            raw "lat,lon" pair, which resolves immediately without a
            network call.
        max_results: Maximum number of candidates to return when the name
            is ambiguous (default 5).

    Returns:
        On success: {"status": "resolved", "place": {name, admin1, country,
        latitude, longitude, timezone, population}}.
        On ambiguity: {"status": "ambiguous", "message": ..., "candidates":
        [...]} -- do not guess; ask the user which candidate they mean.
        On failure: {"status": "error", "message": ...}.
    """
    try:
        return _resolve(query, max_results=max_results)
    except open_meteo.LocationNotFound as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 -- reported to the agent, not raised
        logger.exception("resolve_location failed for %r", query)
        return {"status": "error", "message": f"Failed to resolve location: {exc}"}


@mcp.tool
def get_current_weather(location: str) -> dict:
    """
    Get current conditions for a location: temperature, humidity, wind,
    and a human-readable description of conditions.

    Args:
        location: Place name (e.g. "Austin, TX") or a raw "lat,lon" pair.
            Ambiguous names return status "ambiguous" -- resolve_location
            first if unsure.

    Returns:
        A dict with status, location (resolved place), and current
        (as_of, timezone, conditions, temperature_c/_f, feels_like_c/_f,
        humidity_percent, precipitation_mm, wind_speed_kmh/_mph,
        wind_direction_deg, is_day). On failure: {"status": "error",
        "message": ...}.
    """
    try:
        place = _resolve_or_raise(location)
        payload = open_meteo.fetch_forecast(place["latitude"], place["longitude"], days=1)
        current = open_meteo.normalize_current(payload)
        return {"status": "success", "location": place, "current": current}
    except _Ambiguous as exc:
        return exc.payload
    except open_meteo.LocationNotFound as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("get_current_weather failed for %r", location)
        return {"status": "error", "message": f"Failed to get current weather: {exc}"}


@mcp.tool
def get_forecast(location: str, days: int = 3) -> dict:
    """
    Get a multi-day forecast for a location: daily high/low, precipitation
    chance, and conditions.

    Args:
        location: Place name or a raw "lat,lon" pair.
        days: Number of days to forecast, including today (default 3).
            Clamped to 1-7 -- Open-Meteo's free daily forecast does not
            extend further, and the agent must not forecast beyond what
            this tool actually returns.

    Returns:
        A dict with status, location, timezone, and daily -- a list of
        per-day dicts (date, conditions, temperature_max_c/_f,
        temperature_min_c/_f, precipitation_probability_max_percent,
        precipitation_sum_mm, wind_speed_max_kmh/_mph), ordered starting
        from today (index 0). On failure: {"status": "error", "message": ...}.
    """
    try:
        clamped_days = _clamp(int(days), _MIN_FORECAST_DAYS, _MAX_FORECAST_DAYS)
        place = _resolve_or_raise(location)
        payload = open_meteo.fetch_forecast(place["latitude"], place["longitude"], days=clamped_days)
        daily = open_meteo.normalize_daily(payload)
        return {
            "status": "success",
            "location": place,
            "timezone": payload.get("timezone"),
            "days_requested": days,
            "days_returned": len(daily),
            "daily": daily,
        }
    except _Ambiguous as exc:
        return exc.payload
    except open_meteo.LocationNotFound as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("get_forecast failed for %r", location)
        return {"status": "error", "message": f"Failed to get forecast: {exc}"}


@mcp.tool
def get_outing_advice(location: str, day_offset: int = 0, day_offset_end: int | None = None) -> dict:
    """
    Derived recommendation for whether to bring an umbrella/jacket, watch
    for freezing or extreme heat, or expect strong wind -- built from the
    forecast, not a passthrough of it.

    Days are selected by offset from today, not by date string, because the
    agent calling this tool has no reliable way to know today's date:
    day_offset=0 is today, 1 is tomorrow, up to 6. Pass day_offset_end to
    cover a range (e.g. "this weekend"); the range is evaluated worst-case
    per threshold, so if any day in it would trigger an advisory, the whole
    range does.

    Thresholds applied (see advisories.py for the full rationale):
        umbrella: precipitation chance >= 40%
        jacket:   forecast low < 12 C (54 F)
        freeze:   forecast low <= 0 C (32 F)
        heat:     forecast high >= 32 C (90 F)
        wind:     forecast max wind >= 40 km/h (25 mph)

    Args:
        location: Place name or a raw "lat,lon" pair.
        day_offset: Days from today for the start of the window (default 0
            = today). Clamped to 0-6.
        day_offset_end: Days from today for the end of the window
            (inclusive). Omit for a single day. Clamped to day_offset-6.

    Returns:
        A dict with status, location, timezone, date_range (start/end ISO
        dates actually evaluated), verdict (one-sentence summary),
        advisories (list of {code, triggered, reason, observed, threshold}
        -- every threshold is included, not just triggered ones), and the
        underlying daily forecast dicts used. On failure: {"status":
        "error", "message": ...}.
    """
    try:
        start = _clamp(int(day_offset), 0, _MAX_DAY_OFFSET)
        end = _clamp(int(day_offset_end), start, _MAX_DAY_OFFSET) if day_offset_end is not None else start

        place = _resolve_or_raise(location)
        payload = open_meteo.fetch_forecast(place["latitude"], place["longitude"], days=_MAX_FORECAST_DAYS)
        daily = open_meteo.normalize_daily(payload)
        window = daily[start : end + 1]
        if not window:
            return {"status": "error", "message": f"No forecast data for day_offset {start}-{end}."}

        advisory_results = advisories.evaluate_range(window)
        verdict = advisories.build_verdict(advisory_results)

        return {
            "status": "success",
            "location": place,
            "timezone": payload.get("timezone"),
            "date_range": {"start": window[0]["date"], "end": window[-1]["date"]},
            "verdict": verdict,
            "advisories": advisory_results,
            "daily": window,
        }
    except _Ambiguous as exc:
        return exc.payload
    except open_meteo.LocationNotFound as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("get_outing_advice failed for %r", location)
        return {"status": "error", "message": f"Failed to build outing advice: {exc}"}


if __name__ == "__main__":
    # Databricks Apps route external HTTP traffic to this port via app.yaml;
    # streamable-http is the transport Databricks' MCP client/gateway expects
    # (see the "Host your own MCP" doc linked in the module docstring above).
    port = int(os.getenv("DATABRICKS_APP_PORT", os.getenv("PORT", 8000)))
    mcp.run(transport="http", host="0.0.0.0", port=port)
