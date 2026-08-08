# Demo

Two layers, deliberately not conflated:

1. **MCP tool verification** (below) -- proves the server's tools actually work end to end
   against real Open-Meteo data over the real MCP protocol (`initialize` -> `tools/list` ->
   `tools/call`), captured from `mcp_server/weather_mcp_server.py` running locally on
   2026-08-08. This is what I can produce and verify without workspace access.
2. **Agent Bricks conversation transcript** -- the homework asks for 3 natural-language
   questions and *the agent's* tool-calling + final answer, which requires the MCP server to be
   deployed as a Databricks App and registered with a live Agent Bricks agent (see the README's
   "Deployment and registration" section). That step needs a browser signed into the workspace,
   which this environment doesn't have. Once the agent is deployed, paste its chat transcripts
   for the same 3 questions below to complete this section -- the tool calls it makes should
   match what's captured here, since it's calling the identical tools.

Full raw JSON-RPC responses for all five calls below are in
[tool_call_transcripts.json](tool_call_transcripts.json).

## 1. "Will it rain in Chicago tomorrow?"

`resolve_location("Chicago")` -> auto-resolves (population dominance: 2,664,452 vs. the next
candidate's 9) to Chicago, IL, without asking the user anything.

`get_forecast("Chicago", days=2)` -> day 0 is today (2026-08-08, 6% chance, mainly clear); day 1
is tomorrow (2026-08-09): **73% precipitation probability, moderate drizzle, 18.6-27.5C /
65.5-81.5F**.

A grounded answer: *"Tomorrow (Aug 9) in Chicago, IL: moderate drizzle with a 73% chance of
precipitation, high 27.5C/81.5F, low 18.6C/65.5F. Yes, plan for rain."*

## 2. "Should I bring a jacket to Austin this weekend?"

`resolve_location("Austin")` -> auto-resolves to Austin, TX.

`get_outing_advice("Austin", day_offset=1, day_offset_end=2)` -> covers Aug 9-10. Result: **heat
advisory triggered** (36.2-39.0C / 97-102F highs, well above the 32C threshold); jacket advisory
did *not* trigger (lows 25.1-25.4C, nowhere near the <12C threshold); no rain (4% both days).

This is the demo case for the derived-judgment requirement doing real work rather than an
obvious echo: a naive keyword match on "jacket" could wrongly imply the answer is about cold, but
the actual data says the opposite -- Austin in August is a heat-caution day, not a jacket day.

A grounded answer: *"No jacket needed -- Austin will be 97-102F this weekend, well above the
90F/32C heat threshold. Stay hydrated and limit sun exposure instead."*

## 3. "What's the weather in Springfield?"

`resolve_location("Springfield")` -> **ambiguous**: 5 different US cities named exactly
"Springfield" (MO, MA, IL, OH, TN), none with a population dominant enough to auto-resolve
(170,188 vs. 154,341 -- nowhere near the 5x margin `get_current_weather`/`get_forecast` require
before guessing).

A grounded answer does not guess: *"There are several cities named Springfield -- did you mean
Springfield, MO; Springfield, MA; Springfield, IL; Springfield, OH; or Springfield, TN?"*

This is the guardrail case: it proves the agent's system prompt instruction ("if resolve_location
returns ambiguous, ask -- do not guess") has real tool behavior to enforce, not just prose in the
prompt with nothing backing it.
