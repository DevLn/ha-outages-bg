# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Status

The integration lives in `custom_components/bg_outages/`; [PLAN.md](PLAN.md) shows which phases are done.

## Commands

```sh
python -m venv .venv                                    # Python 3.14
.venv/bin/pip install -r requirements_test.txt          # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest                              # all tests
.venv/bin/python -m pytest tests/test_matching.py -k polygon   # a subset
```

There is no build step and no linter config. `hassfest` and `hacs/action` run only in CI.

Home Assistant is POSIX-only. To run the tests on Windows, drop stub `fcntl.py` and `resource.py` modules into `.venv/Lib/site-packages` (`flock`, `getrlimit` and `setrlimit` as no-ops); `tests/conftest.py` already lifts the socket block that the Windows event loop trips over.

## Docs

- [PLAN.md](PLAN.md): decisions, requirements, phases with checkboxes and open questions. This is the source of truth. Tick boxes and close questions as work lands.
- [reports/HA интеграция за комунални спирания.md](reports/HA%20интеграция%20за%20комунални%20спирания.md): endpoints, evidence, time-format table, risks, 2026 HA platform notes.
- `research_notes/.../*.md`: raw per-source notes (ERM Zapad, Sofiyska voda, Overgaz/other sources, existing projects, HA architecture). Read the relevant one before implementing a provider.
- `samples/erm_zapad/`: live `action=draw` responses (dense points, events without points, empty). The files start with a UTF-8 BOM, as the live API does.

Project docs are written in Bulgarian. Keep them that way.

## Target architecture (from PLAN.md)

A Home Assistant custom integration, domain `bg_outages` (working name), that alerts on outages (аварии) and planned works (ремонти) for power, water, gas and internet.

- **One config entry with subentries:** `location` subentries (the first has `track_home` and follows HA's home location if it changes) and `customer_number` subentries.
- **One coordinator per provider.** It fetches the city-wide snapshot once and matches it locally against every location. Home coordinates are never sent to a provider.
- **Every poll replaces state with the full fresh snapshot.** Outage details change over time, so there is no "already seen" list. New, updated and cancelled outages come from diffing snapshots.
- **Common outage record:** provider, service, kind (outage/planned), start, end, description, geometry (polygons, points or none), area text, source URL, source ID.
- **Two-tier matching:** high ("affects us") and low ("nearby"), with per-location radii defaulting to 50 m and 500 m. Distance is to the nearest point or polygon edge, computed in pure Python. Reason and distance are exposed as attributes.
- **No external dependencies** (`"requirements": []`): stdlib plus HA's shared aiohttp session. Minimum HA version is 2026.8.
- **Resilience:** keep the last good data in `Store` to survive restarts. If a parser doesn't recognise a response, raise a Repairs issue and never return an empty list.
- **Entities:** per location × service, a binary sensor (high), a binary sensor "nearby" (low), and next-outage start/end sensors. Per location, a calendar and an event entity (new/updated/cancelled). Notifications come from a blueprint.

## Provider gotchas

Minimal requests (details in the report):

```http
# Water: 403 without this Referer
GET https://gispx.sofiyskavoda.bg/arcgis/rest/services/WSI_PUBLIC/InfoCenter_Public/MapServer/{2|3}/query?where=1%3D1&outFields=*&outSR=4326&f=json
Referer: https://gispx.sofiyskavoda.bg/WebApp.InfoCenter/?a=0&tab=0

# Gas: no token
GET https://gisportal.overgas.bg/arcgis/rest/services/OVERGAS_PUBLIC/PublicInterruption/MapServer/{0|1|2|3}/query?where=1%3D1&outFields=*&returnGeometry=true&outSR=4326&f=json

# Power: form-urlencoded POST; response starts with a BOM
POST https://info.ermzapad.bg/webint/vok/avplan.php
  action=draw&gm_obstina=SOF44&lat=0&lon=0
```

Time normalisation is where most bugs will be. Each source differs:

- **ERM Zapad:** `"DD.MM.YYYY HH:MM"` in local `Europe/Sofia` time.
- **Sofiyska voda:** `START_`/`ALERTEND` are epoch ms, but only the date is correct. The real time is in `START_H:START_M` (local time). This is inferred from two records and needs checking around midnight.
- **Overgaz:** epoch ms holding local time but labelled UTC.

Other gotchas:

- Records linger after they end: about 9 days at Sofiyska voda, up to 2 years at Overgaz. Filter by time, not by status.
- ERM Zapad has a rate limit of roughly 100 requests (the response is `tomuch`); the window is unknown. Budget requests, add ±10% jitter, and never poll ERM in parallel with `ws-bg-power-outages` on the same network.
- Keep base URLs as constants and follow redirects. Hosts have moved before.

## HA 2026 platform rules

- Don't combine `add_update_listener` with `async_update_reload_and_abort`. This is deprecated since 2026.6 and an error from 2026.12.
- From 2026.11, entities that implement `async_added_to_hass` must also implement `async_entity_id_changed`.
- Tests will use `pytest-homeassistant-custom-component` 0.13.375, which requires HA 2026.10.4 and Python 3.14 or newer. CI: `hassfest` and `hacs/action`.

## Privacy

- Never write the house number, exact home coordinates or customer numbers to repo files. Tests use a made-up point.
- Redact customer numbers and coordinates in diagnostics and logs. Don't persist Sofiyska voda staff names or other people's Overgaz subscriber numbers from the layers.
- `.playwright-mcp/` is git-ignored because browser captures may contain credentials. Keep it that way.

## Samples and licensing

- Record the first real outage near home for each service as a test sample.
- ERM Zapad parsers, request scheduling and `tomuch` handling are to be ported from wildsystems (MIT, so keep the licence notice). Recipes and samples from oboapp are Unlicense.
