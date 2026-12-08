# Airport names next to codes, and a swap button

Date: 2026-12-08. Status: approved by the owner in conversation (short design).

## Why
The dashboard shows bare IATA codes (`FRA→SIN`). Non-technical users should recognise a place
without knowing its code, and should be able to flip a route's direction in one click.

## Goals / non-goals / anti-goals
- Goal: wherever the dashboard or a Slack alert shows an airport, show `City (CODE)`, for example
  `Frankfurt (FRA)`. The owner chose city plus code (not the full airport name).
- Goal: a swap control for departure and arrival wherever both are chosen.
- Non-goal: Excel/CSV reports keep codes (they are for filtering and sorting).
- Anti-goal: a name that is wrong or missing must never hide the code; an unknown code shows bare.
- Anti-goal: no extra database or Railway cost; the names are a static list in the app.

## Approaches
Data source: (1) the `airportsdata` PyPI package, an IATA-keyed list with city, airport name and
country (chosen: nothing to maintain, tiny, already available); (2) a CSV of only the airports in
use, kept by hand (rejected: goes stale as new airports appear); (3) names from the seats.aero API
(rejected: the API returns codes only).
Swap: one JavaScript control in the shared picker macro, plus a "Reverse route" link on the route
page. A server-side swap (extra request and page load) was rejected as slower for no benefit.

## Design
- `mmscan/airports.py`: `place_name(code)` returns `City (CODE)`, or the bare code when unknown;
  `airport_search_text(code)` returns city, airport name, country and code for the pickers. It loads
  the IATA table once.
- Jinja filter `place` registered next to `money`/`when`; used for every route cell, the route page
  title and heading, the watchlist rows and item page. Links and stored data keep bare codes.
- `place_options` (pickers) labels airports `City (CODE)` and adds the search text; the picker
  script matches on it, and shows the label of the chosen value (the hidden field keeps the code or
  the region). Regions and subregions are unchanged.
- Watchlist "Add flight": the From/To boxes become the same picker, limited to airports; the server
  still validates a 3-letter code.
- Swap: a button between Origin and Destination in `_filters.html` and on the Add flight form that
  exchanges both the hidden value and the visible text; works for regions as well as airports. The
  route page gets a "Reverse route" link to `/route/<to>/<from>/<cabin>`.
- Slack alerts (`notify.py`): the route text uses `place_name` for both ends, including trip legs.

## Left to the builder
- Wording of tooltips, button label and accessibility attributes (`aria-label` on the swap button).
- Multi-airport cities show the same city with different codes (London (LHR), London (LGW)); that
  is intended, the code disambiguates.
