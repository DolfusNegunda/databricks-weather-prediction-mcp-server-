"""
Pure threshold/judgment logic for the get_outing_advice MCP tool.

No network, no imports beyond stdlib -- this is what makes get_outing_advice
more than a passthrough of the raw forecast: it applies a fixed, documented
set of thresholds to already-normalized daily forecast dicts (the output of
open_meteo.normalize_daily) and returns which advisories triggered, the
observed value and threshold for each (so the agent can explain *why*, not
just assert a verdict), and a short human verdict string.

Thresholds, each independently justified:
  - umbrella: precipitation_probability_max >= 40 (%)
      A coin-flip-or-worse chance of rain is where "bring an umbrella" stops
      being overcautious.
  - jacket: temperature_min_c < 12
      Below ~12C/54F is jacket weather for most people at rest outdoors.
  - freeze: temperature_min_c <= 0
      Actual freezing -- ice/frost risk, not just "cold."
  - heat: temperature_max_c >= 32
      Above ~32C/90F is when heat-related caution (hydration, sun exposure)
      becomes worth calling out.
  - wind: wind_speed_max_kmh >= 40
      ~25mph sustained is enough to make umbrellas impractical and outdoor
      plans uncomfortable.

When a day range is given (day_offset_end in the calling tool), the caller
passes multiple daily dicts through evaluate_range(), which aggregates by
taking the "worst case" reading per threshold across the range -- e.g. if
any day in the range has >=40% precipitation, the umbrella advisory
triggers for the whole range, since the question ("this weekend") is about
whether to prepare, not about a single day.
"""

from __future__ import annotations

THRESHOLDS: dict[str, dict] = {
    "umbrella": {"metric": "precipitation_probability_max_percent", "op": ">=", "value": 40},
    "jacket": {"metric": "temperature_min_c", "op": "<", "value": 12},
    "freeze": {"metric": "temperature_min_c", "op": "<=", "value": 0},
    "heat": {"metric": "temperature_max_c", "op": ">=", "value": 32},
    "wind": {"metric": "wind_speed_max_kmh", "op": ">=", "value": 40},
}

_METRIC_ALIASES = {
    "temperature_min_c": "temperature_min_c",
    "temperature_max_c": "temperature_max_c",
}

_VERDICT_PHRASES = {
    "umbrella": "bring an umbrella",
    "jacket": "wear a jacket",
    "freeze": "watch for ice or frost",
    "heat": "stay hydrated and limit sun exposure",
    "wind": "expect gusty conditions",
}

_OPS = {
    ">=": lambda observed, value: observed >= value,
    "<=": lambda observed, value: observed <= value,
    "<": lambda observed, value: observed < value,
    ">": lambda observed, value: observed > value,
}

# For each op, which direction of `observed` is "worse" (closer to or past
# triggering) -- used by evaluate_range() to rank candidate days within a
# multi-day range, not just take the first one.
_WORSE_DIRECTION = {">=": max, ">": max, "<=": min, "<": min}


def _metric_value(day: dict, metric: str) -> float | None:
    """Read a threshold's metric off one normalized daily-forecast dict.

    temperature_min_c/temperature_max_c aren't in normalize_daily()'s output
    directly -- it stores temperature_min_c/temperature_max_c under
    `temperature_min_c`/`temperature_max_c` keys already, so this is a
    direct lookup; the alias table exists so a future rename in
    open_meteo.py only needs to change one place.
    """
    key = _METRIC_ALIASES.get(metric, metric)
    return day.get(key)


def evaluate_day(day: dict) -> list[dict]:
    """Evaluate every threshold against a single normalized daily dict.

    Returns one dict per threshold code, always -- untriggered thresholds
    are included with "triggered": False so "no umbrella needed" is a
    positive, explainable answer rather than an absence.
    """
    results = []
    for code, spec in THRESHOLDS.items():
        observed = _metric_value(day, spec["metric"])
        if observed is None:
            results.append(
                {
                    "code": code,
                    "triggered": False,
                    "reason": f"{spec['metric']} unavailable for {day.get('date')}",
                    "observed": None,
                    "threshold": spec["value"],
                }
            )
            continue
        triggered = _OPS[spec["op"]](observed, spec["value"])
        results.append(
            {
                "code": code,
                "triggered": triggered,
                "reason": f"{spec['metric']} {observed} {spec['op']} {spec['value']} threshold",
                "observed": observed,
                "threshold": spec["value"],
            }
        )
    return results


def evaluate_range(days: list[dict]) -> list[dict]:
    """Worst-case-across-the-range version of evaluate_day for multi-day asks.

    For each threshold, picks whichever day in the range is closest to (or
    past) triggering, so a single bad day inside a "this weekend" question
    still surfaces the advisory instead of being averaged away.
    """
    if not days:
        return []
    if len(days) == 1:
        return evaluate_day(days[0])

    per_day = [evaluate_day(day) for day in days]
    results = []
    for i, code in enumerate(THRESHOLDS):
        candidates = [per_day[d][i] for d in range(len(days)) if per_day[d][i]["observed"] is not None]
        if not candidates:
            results.append(per_day[0][i])
            continue
        triggered = [c for c in candidates if c["triggered"]]
        if triggered:
            results.append(triggered[0])
            continue
        # Nothing triggered -- report whichever day came closest, not day 0.
        worse = _WORSE_DIRECTION[THRESHOLDS[code]["op"]]
        results.append(worse(candidates, key=lambda c: c["observed"]))
    return results


def build_verdict(advisories: list[dict]) -> str:
    """Turn a list of evaluate_day()/evaluate_range() results into one sentence."""
    triggered = [a for a in advisories if a["triggered"]]
    if not triggered:
        return "No special precautions needed -- conditions look mild."
    phrases = [_VERDICT_PHRASES.get(a["code"], a["code"]) for a in triggered]
    if len(phrases) == 1:
        return f"{phrases[0].capitalize()}."
    return f"{'; '.join(p.capitalize() for p in phrases[:-1])}; and {phrases[-1]}."
