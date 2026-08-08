# Tools registered with the Agent Bricks agent

All four tools from the `weather-forecast` MCP server should be registered -- there's no
"research-only" subset here (unlike the Day 3 reference's `place_trade` exclusion option), since
none of these tools mutate anything; they're all read-only lookups.

| Tool | Purpose | Called when |
| --- | --- | --- |
| `resolve_location` | Geocode a place name; report ambiguity instead of guessing | The user names a place, before any other tool |
| `get_current_weather` | Temperature, humidity, wind, conditions right now | "What's the weather in X right now?" |
| `get_forecast` | Daily high/low, precipitation chance, conditions for up to 7 days | "Will it rain tomorrow?", "next few days" |
| `get_outing_advice` | Derived umbrella/jacket/freeze/heat/wind recommendation with thresholds | "Should I bring...", "do I need...", "is it a good day to..." |

See [system_prompt.md](system_prompt.md) for the exact prompt and the `day_offset` convention
these tools share (no tool takes a date string -- the agent doesn't reliably know today's date).
