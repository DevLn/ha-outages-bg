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
- `research_notes/.../*.md` (git-ignored, on the owner's machine only, because they name the home surroundings): raw per-source notes (ERM Zapad, Sofiyska voda, Overgaz/other sources, existing projects, HA architecture). Read the relevant one before implementing a provider.
- `samples/<provider>/`: live responses recorded on 2026-11-21, used as test fixtures. The ERM Zapad `draw` files start with a UTF-8 BOM, as the live API does. Samples are trimmed of anything personal or secret (staff logins, editor names, a session id, a map key); keep it that way when re-recording.

Project docs are written in Bulgarian. Keep them that way.

## Architecture

A Home Assistant custom integration, domain `bg_outages` (working name), that alerts on outages (аварии) and planned works (ремонти) for power, water, gas and internet.

- **One config entry with subentries:** `location` (the first has `track_home` and reads HA's home coordinates at runtime; a moved home reloads the entry), `customer_number` (ERM Zapad, Overgas) and `a1_address`. Each subentry is one device. Subentry flows call `async_update_and_abort`; the entry's update listener does the reload.
- **One coordinator per provider** (`coordinator.py`). `ProviderCoordinator` fetches a snapshot; `Hub` matches all snapshots against all subentries and is what entities listen to. Entities re-evaluate every minute, because outages start and end between polls.
- **Every poll replaces state with the full fresh snapshot.** There is no "already seen" list. The event entity diffs consecutive snapshots into new, updated and cancelled; a provider's first snapshot (or the one restored from `Store`) is the baseline and fires nothing.
- **Common outage record** (`models.py`): provider, service, kind, start, end, description, area, source URL, source id, polygon rings, points. Three extras carry the non-geometric cases: `max_tier` caps the tier, `live` marks sources that list only what runs right now (the record then outlives its estimated end), and `subentry_id` plus `reason` bind a record to one subentry.
- **Two ways to match** (`Hub.matches`). A record without `subentry_id` is matched by geometry (`matching.py`): high within the small radius, low within the large one, distance to the nearest point or polygon edge in pure Python. A bound record matches only its subentry at `max_tier`. Providers do their own text matching and emit bound records: ERM Zapad schedule rows and sofia.bg feed titles by area name, client number hits, A1 alarms.
- **Area names** (`areas.py`): the districts and quarters around a location come from Sofiaplan polygons, downloaded whole and tested locally, cached in `Store` under a hash of the position. Districts found this way select only `SOF…` municipality codes at ERM Zapad.
- **Providers** (`providers/*.py`) are plain modules with `KEY`, `NAME`, `SERVICE`, `INTERVAL` and `async_fetch(session, hub)`, registered in `coordinator.PROVIDERS`. Optional attributes: `CUSTOMER_NUMBER_RE` (accepts customer numbers), `SUBENTRY_ONLY` (no entities on locations), `TIERS`, `interval(hub)`. Each has a pure `parse…` function that tests feed with recorded samples.
- **Polling cadence, by the owner's choice:** running outages about every 30 minutes; the planned side of a provider three times a day, through `providers.async_planned`, which keeps what it read in the coordinator's `cache`; nothing during the night pause. The pause is enforced in `ProviderCoordinator`, defaults to 00:00–06:00 Sofia time and is set per provider in the options flow (`entry.options["night"]`). No provider is known to be free of a rate limit, so new requests should follow the same split.
- **Refusals:** an HTTP 4xx, or ERM Zapad's `tomuch`, pauses the provider for `REFUSAL_PAUSE` (one hour).
- **No external dependencies** (`"requirements": []`): stdlib plus HA's shared aiohttp session. Minimum HA version is 2026.8.
- **Resilience:** the last good snapshot is kept in `Store` and stands in for up to 12 hours. A parser that does not recognise a response raises `ParseError`, which becomes a Repairs issue; it never returns an empty list.
- **Notifications** come from the blueprint in `blueprints/`, triggered by the event entities.

The live checks are not done; see PLAN.md. The repository is public at `DevLn/ha-outages-bg`. Every push to `master` that passes CI is released automatically as `YYYY.M.D.<HHMM>` (Sofia time, no leading zeros). The version is written only into the tagged commit; `manifest.json` on `master` stays at `0.0.0`, do not bump it.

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
- ERM Zapad has a rate limit of roughly 100 requests (the response is `tomuch`); the window is unknown. The provider assumes 100 a day and spreads them over the hours outside its night pause. `BUDGET`, `BUDGET_RESERVE` and `interval()` in `providers/erm_zapad.py` are the knobs. Every new ERM request must go through `_request`, which counts it. Never poll ERM in parallel with `ws-bg-power-outages` on the same network.
- A municipality name is not unique: община Искър near Pleven shares its name with Sofia's район Искър.
- Keep base URLs as constants and follow redirects. Hosts have moved before.

## HA 2026 platform rules

- Don't combine `add_update_listener` with `async_update_reload_and_abort`. This is deprecated since 2026.6 and an error from 2026.12.
- From 2026.11, entities that implement `async_added_to_hass` must also implement `async_entity_id_changed`.
- Tests use `pytest-homeassistant-custom-component` 0.13.375, which requires HA 2026.10.4 and Python 3.14 or newer. CI: `hassfest`, `hacs/action` and the tests.
- The test HTTP mock answers with the first registered matcher whose query string is a subset of the request, so register the most specific URL first.

## Privacy

- Never write the house number, exact home coordinates or customer numbers to repo files. Tests use a made-up point.
- Redact customer numbers and coordinates in diagnostics and logs. Don't persist Sofiyska voda staff names or other people's Overgaz subscriber numbers from the layers.
- `.playwright-mcp/` is git-ignored because browser captures may contain credentials. Keep it that way.

## Samples and licensing

- Record the first real outage near home for each service as a test sample. Until then these paths are untested against live data: a positive `viewitn_plan` answer, Overgas parcel points and subscriber numbers, A1 at building level.
- The ERM Zapad parsers and the PDF text extractor are ported from wildsystems (MIT); keep the notice in `providers/erm_zapad_LICENSE.txt` and in the module docstrings. Recipes from oboapp are Unlicense.
- The repository itself is MIT (`LICENSE`).
