# Demo

Two layers, both now filled in:

1. **MCP tool verification** -- proves the server's tools work end to end against real
   Open-Meteo data over the real MCP protocol (`initialize` -> `tools/list` -> `tools/call`),
   captured from `mcp_server/weather_mcp_server.py` running locally on 2026-08-08. Full raw
   JSON-RPC responses for all five calls are in
   [tool_call_transcripts.json](tool_call_transcripts.json).
2. **Agent Bricks conversation transcript** -- the same 3 questions run through the actual
   deployed agent (Meta Llama 3.3 70B Instruct, tool: `mcp-weather-forcaster`), captured
   2026-08-08. See below.

## Registration evidence

- ![AI Gateway MCP registration](screenshots/ai-gateway-mcp-registration.png) -- the
  `mcp-weather-forcaster` MCP server, Active, at
  `https://mcp-weather-forcaster-7474650241444565.aws.databricksapps.com/mcp`. (The "Tools list
  coming soon for Databricks Apps" message on this page is a known limitation of this admin view
  for custom App-backed MCP servers, not a sign anything is broken -- the Agent Bricks tool
  picker below performs its own live introspection and lists all 4 tools without issue.)
- ![Agent Tools panel](screenshots/agent-tools-panel.png) -- the deployed agent's **Tools (1)**
  panel showing `mcp-weather-forcaster` attached under MCP Servers.

## Local tool verification (Part 1)

### "Will it rain in Chicago tomorrow?"

`resolve_location("Chicago")` -> auto-resolves (population dominance: 2,664,452 vs. the next
candidate's 9) to Chicago, IL, without asking the user anything.

`get_forecast("Chicago", days=2)` -> day 0 is today (2026-08-08, 6% chance, mainly clear); day 1
is tomorrow (2026-08-09): **73% precipitation probability, moderate drizzle, 18.6-27.5C /
65.5-81.5F**.

### "Should I bring a jacket to Austin this weekend?"

`resolve_location("Austin")` -> auto-resolves to Austin, TX.

`get_outing_advice("Austin", day_offset=1, day_offset_end=2)` -> covers Aug 9-10. Result: **heat
advisory triggered** (36.2-39.0C / 97-102F highs, well above the 32C threshold); jacket advisory
did *not* trigger (lows 25.1-25.4C, nowhere near the <12C threshold); no rain (4% both days).

This is the demo case for the derived-judgment requirement doing real work rather than an
obvious echo: a naive keyword match on "jacket" could wrongly imply the answer is about cold, but
the actual data says the opposite -- Austin in August is a heat-caution day, not a jacket day.

### "What's the weather in Springfield?"

`resolve_location("Springfield")` -> **ambiguous**: 5 different US cities named exactly
"Springfield" (MO, MA, IL, OH, TN), none with a population dominant enough to auto-resolve.

This is the guardrail case: it proves the system prompt instruction ("if resolve_location returns
ambiguous, ask -- do not guess") has real tool behavior to enforce, not just prose in the prompt
with nothing backing it.

## Agent Bricks conversation transcript (Part 2)

Captured live against the deployed agent (model: Meta Llama 3.3 70B Instruct, one tool attached:
`mcp-weather-forcaster`), 2026-08-08.

### 1. "Will it rain in Chicago tomorrow?"

The agent called `get_forecast({"location": "Chicago", "days": 2})`, saw a 43% precipitation
chance for 2026-08-09 (real weather had moved since Part 1's capture), then followed up with
`get_outing_advice({"location": "Chicago", "day_offset": 1})`, which triggered both `umbrella`
(43% >= 40%) and `heat` (32.5C >= 32C).

> **Answer:** "It will likely rain in Chicago tomorrow, with a 43% chance of precipitation. The
> forecast calls for light drizzle, and you should bring an umbrella. Additionally, it's
> recommended to stay hydrated and limit sun exposure due to the high temperature, which will
> reach 32.5C (90.5F)."

Grounded correctly in both tool outputs -- rain call, umbrella recommendation, *and* the heat
advisory the agent wasn't explicitly asked about but surfaced anyway because `get_outing_advice`
returned it.

### 2. "Should I bring a jacket to Austin this weekend?"

The agent called `resolve_location({"query": "Austin"})`, then
`get_outing_advice({"location": "Austin", "day_offset": 2, "day_offset_end": 3})`, covering
2026-08-10 to 2026-08-11. Both days: heat advisory triggered (39.2C / 40.0C highs), jacket
advisory did not (lows 25.2C / 26.2C).

> **Answer:** "You should not need a jacket in Austin this weekend. The forecasted low
> temperatures are 25.2C (77.4F) and 26.2C (79.2F), which are above the 12C (54F) threshold for
> bringing a jacket. However, it's recommended to stay hydrated and limit sun exposure due to the
> high temperatures, which will reach 39.2C (102.6F) and 40.0C (104.0F)."

Correctly grounded in the tool output it received, and matches Part 1's independent finding
(heat, not jacket) -- but see "Discovered during testing" below: the *days it asked about* were
not actually the weekend.

### 3. "What's the weather in Springfield?"

`resolve_location({"query": "Springfield", "max_results": 5})` returned `status: "ambiguous"`
with 5 candidates (MO, MA, IL, OH, TN).

> **Answer:** "There are multiple places named Springfield. Could you please specify which one
> you are referring to? Here are the options: Springfield, Missouri, USA; Springfield,
> Massachusetts, USA; Springfield, Illinois, USA; Springfield, Ohio, USA; Springfield, Tennessee,
> USA. Please let me know which one you mean..."

The user replied `"3"`. The agent correctly mapped that to the third listed candidate
(Springfield, Illinois -- matching list order exactly) and called
`get_current_weather({"location": "Springfield, Illinois"})`, returning the current conditions
for the right city (lat/lon/population matching the Illinois candidate from the ambiguous list).

> **Answer:** "The current weather in Springfield, Illinois is a clear sky with a temperature of
> 33.3C (91.9F), feeling like 36.7C (98.1F) due to humidity..."

This is the guardrail case working exactly as designed end to end: the agent asked instead of
guessing, correctly parsed a bare numeric reply against its own numbered list, and re-resolved a
compound `"City, State"` location string on the second call without issue.

## Discovered during testing: the "this weekend" / day-of-week gap

Question 2's real transcript surfaced a genuine limitation. `day_offset` was designed to solve
"the agent doesn't know today's *date*" (see `mcp_server/weather_mcp_server.py` and the system
prompt's guardrails) -- but it does not solve "the agent doesn't know today's *day-of-week*",
which is a different problem. **2026-08-08 (the day this was captured) is itself a Saturday.**
"This weekend" should have meant `day_offset=0, day_offset_end=1` (today + tomorrow); the agent
instead picked `day_offset=2, day_offset_end=3` (Monday/Tuesday). The final answer was
substantively still correct by coincidence -- Austin's heat advisory triggers on essentially any
two days in August -- but the reasoning was anchored to the wrong dates.

Not fixed for this submission (tracked in the project's `CLAUDE.md` "Known gaps" instead): a
proper fix would add a `weekday` field to each daily forecast entry (`open_meteo.normalize_daily`)
and a line to the system prompt instructing the agent to read it before mapping relative terms
like "this weekend" or "next Friday" to a `day_offset`.
