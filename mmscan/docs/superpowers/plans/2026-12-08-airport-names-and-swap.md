# Airport names next to codes, and a swap button Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show `City (CODE)` wherever the dashboard or a Slack alert shows an airport, and let users swap departure and arrival with one click.

**Architecture:** A small `mmscan/airports.py` wraps the `airportsdata` IATA table; a Jinja filter and the Slack formatters call it. The existing picker script (`base.html`) gets search over names and a swap button next to the two pickers. Links, URLs, the database and the Excel/CSV reports keep bare codes.

**Tech Stack:** Python 3.12, FastAPI + Jinja2 templates, vanilla JS in `base.html`, pytest (run from `mmscan/` with `uv run --frozen pytest`), `airportsdata`.

**Spec:** `mmscan/docs/superpowers/specs/2026-12-08-airport-names-and-swap-design.md`

## Global Constraints

- Format is `City (CODE)`, for example `Frankfurt (FRA)` (city plus code, not the full airport name).
- A code with no entry shows as the bare code; a name must never hide the code.
- URLs (`/route/FRA/SIN/economy`), stored data and the Excel/CSV reports keep bare codes.
- No new database table and no extra Railway service; the names are a static list in the app.
- Run `uv run --frozen ruff format src tests` and `uv run --frozen ruff check src tests` before each commit; line length 100.

## Review Focus

- Unknown or lower-case code (`xyz`, ` fra `): shows the bare upper-case code, never an error. Pinned in Task 1.
- Airport whose city is empty in the data: falls back to the airport name, then to the code. Task 1.
- City names containing `&`, `<` or `>` in Slack alerts: escaped like the rest of the text (`_esc`). Task 5.
- Swap with one side empty, or with a region such as `Europe`/`Asia`: the empty side stays empty and regions swap like airports. Task 3.
- Typing a bare code (`FRA`) in a picker still selects `FRA`; the watchlist form still posts a 3-letter code. Tasks 3 and 4.

---

### Task 1: Airport names module

**Files:**
- Create: `src/mmscan/airports.py`
- Modify: `pyproject.toml` (add `"airportsdata>=20240101"` to `dependencies`), `uv.lock` (run `uv lock`)
- Test: `tests/test_airports.py`

**Interfaces:**
- Produces: `place_name(code: str | None) -> str` returns `"Frankfurt (FRA)"`, or the bare upper-case code when unknown, or `""` for `None`/empty. `airport_search_text(code: str) -> str` returns lower-case `"frankfurt frankfurt am main airport germany fra"`-style text (city, airport name, country, code) for the pickers, `code.lower()` when unknown.

- [ ] **Step 1: Write the failing tests** in `tests/test_airports.py`: `place_name("FRA") == "Frankfurt (FRA)"` (read the city from the data: assert it starts with `"Frankfurt"` and ends with `"(FRA)"`); `place_name(" fra ") == place_name("FRA")`; `place_name("XYZ") == "XYZ"` and `place_name("xyz") == "XYZ"`; `place_name(None) == ""`; with `monkeypatch` replacing the table by `{"AAA": {"city": "", "name": "Alpha Field", "country": "ZZ"}}`, `place_name("AAA") == "Alpha Field (AAA)"`; `airport_search_text("SIN")` contains `"singapore"` and `"sin"`.
- [ ] **Step 2: Run** `uv run --frozen pytest tests/test_airports.py -q` and see it fail (module missing).
- [ ] **Step 3: Implement** both functions in `src/mmscan/airports.py`; load `airportsdata.load("IATA")` once, lazily, behind `functools.lru_cache`, in a module-level `_table() -> dict[str, dict]` that the test replaces. Normalise input with `strip().upper()`.
- [ ] **Step 4: Run** `uv lock` then the tests; all pass.
- [ ] **Step 5: Commit** `git add pyproject.toml uv.lock src/mmscan/airports.py tests/test_airports.py && git commit -m "mmscan: airport names for IATA codes"`.

### Task 2: Names in tables, titles and a reverse link

**Files:**
- Modify: `src/mmscan/web/app.py:73-75` (register filter `templates.env.filters["place"] = place_name`), `src/mmscan/web/templates/overview.html:29`, `watchlist.html:36` (and the `aria-label` on line 42), `watchlist_item.html:2,6`, `route.html:2,6`
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `place_name` from Task 1.
- Produces: Jinja filter `place`, usable as `{{ code|place }}` in every template.

- [ ] **Step 1: Write the failing tests** in `tests/test_web.py` following its existing logged-in `TestClient` helpers: seed one flight and assert the All flights page (`/overview`) contains `Frankfurt (FRA)` and `Singapore (SIN)` and still contains the link `/route/FRA/SIN/`; assert `/route/FRA/SIN/economy` has `<h1>` text with both names and a link `href="/route/SIN/FRA/economy"` whose text is `Reverse route`; assert a watchlist item page shows both names.
- [ ] **Step 2: Run** them and see them fail.
- [ ] **Step 3: Implement**: the filter registration; replace each `{{ s.origin }}→{{ s.destination }}` display (not hrefs) with `{{ s.origin|place }} → {{ s.destination|place }}`; titles and headings likewise; add `<a class="btn sm" href="/route/{{ destination }}/{{ origin }}/{{ cabin }}">⇄ Reverse route</a>` beside the heading in `route.html`.
- [ ] **Step 4: Run** `uv run --frozen pytest tests/test_web.py -q`; all pass.
- [ ] **Step 5: Commit** `git commit -am "mmscan: city and code in tables and titles, reverse route link"`.

### Task 3: Pickers search names, with a swap button

**Files:**
- Modify: `src/mmscan/overview.py` (`place_options`), `src/mmscan/web/templates/_filters.html`, `src/mmscan/web/templates/base.html` (the `.combo` script near line 231 and the `.combo` CSS near line 69)
- Test: `tests/test_web.py`, and the existing tests of `place_options` if any (`grep -rn place_options tests`)

**Interfaces:**
- Consumes: `place_name`, `airport_search_text` from Task 1.
- Produces: `place_options` airport entries `{"value": "FRA", "label": "Frankfurt (FRA)", "kind": "Airport", "hint": "Europe", "search": "<airport_search_text>"}`; region entries get `"search": ""`. The `place` macro in `_filters.html` gains a wrapper `<div class="swap-pair">` with a button `<button type="button" class="btn swap" aria-label="Swap origin and destination" data-swap>⇄</button>` between the two pickers; `fields(...)` renders it once.

- [ ] **Step 1: Write the failing tests**: `place_options` returns the `label`/`search` shape above for an airport result and keeps region entries unchanged apart from `search`; the Best deals page HTML contains `data-swap` exactly once per filter form and the places JSON contains `Frankfurt (FRA)`.
- [ ] **Step 2: Run** them and see them fail.
- [ ] **Step 3: Implement** `place_options` and the macro. In the script: matching uses `p.label + " " + p.search + " " + p.value + " " + p.hint`; the chosen value displays `p.label` (already how `choose` works); a typed bare code still resolves to the entry whose `value` equals it (existing `exact` rule, keep it). Add a click handler for `[data-swap]` that, inside its form, swaps the two hidden values and the two visible inputs' text, leaves an empty side empty, and works for region values; it must not submit the form.
- [ ] **Step 4: Run** `uv run --frozen pytest -q`; all pass. Then open the Best deals page in a browser (Playwright is installed) and check: typing `singapore` lists `Singapore (SIN)`, choosing it and pressing ⇄ moves it to Origin, and `Apply` filters on `origin=SIN`.
- [ ] **Step 5: Commit** `git commit -am "mmscan: pickers search city and airport names, swap button"`.

### Task 4: Watchlist "Add flight" form uses the picker

**Files:**
- Modify: `src/mmscan/web/templates/watchlist.html:13-18`, `src/mmscan/web/app.py` (`watchlist_ctx`/`watchlist_page`/`watchlist_add` so the form has `places`, airports only)
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: the `place` macro and swap button from Task 3, `place_options` from Task 3.
- The POST fields stay `origin` and `destination` (3-letter codes); server validation (`_airport`) is unchanged.

- [ ] **Step 1: Write the failing tests**: the watchlist page's add form contains a combo for `origin` and `destination` and a `data-swap` button; POSTing `origin=fra&destination=SIN&date_from=…` still adds the item; POSTing `origin=Frankfurt` is refused with the existing error text.
- [ ] **Step 2: Run** and see them fail.
- [ ] **Step 3: Implement**: replace the two `<input maxlength="3">` labels with the picker macro (value from `form.origin`/`form.destination`), passing only `kind == "Airport"` entries as its places, plus the swap button.
- [ ] **Step 4: Run** `uv run --frozen pytest tests/test_web.py -q`; all pass; check once in the browser that Add flight works by typing `Frankfurt` and choosing the entry.
- [ ] **Step 5: Commit** `git commit -am "mmscan: pick airports by name when adding a watchlist flight"`.

### Task 5: Names in Slack alerts

**Files:**
- Modify: `src/mmscan/notify.py:101,124,140-142`
- Test: `tests/test_notify.py`

**Interfaces:**
- Consumes: `place_name` from Task 1; `_esc` (existing Slack escaping in `notify.py`).

- [ ] **Step 1: Write the failing tests** in `tests/test_notify.py`: `_line` and `_deal_line` for a MUC→SIN flight contain `Munich (MUC) → Singapore (SIN)` (use the helper that builds `Scored` in that file); the trip line contains the names for both legs; with `monkeypatch` on `mmscan.airports._table` giving a city `"A&B <C>"`, the alert text contains `A&amp;B &lt;C&gt;` and no raw `<C>`.
- [ ] **Step 2: Run** and see them fail.
- [ ] **Step 3: Implement**: a helper `_route(origin: str, destination: str) -> str` in `notify.py` returning `_esc(place_name(origin)) + " → " + _esc(place_name(destination))`; use it at the three places.
- [ ] **Step 4: Run** `uv run --frozen pytest -q` and `ruff check`; all pass.
- [ ] **Step 5: Commit** `git commit -am "mmscan: city and code in Slack alerts"`.
