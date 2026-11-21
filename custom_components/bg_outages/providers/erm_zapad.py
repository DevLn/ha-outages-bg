"""ЕРМ Запад: power outages registered right now, with the affected customer points.

Undocumented endpoints of https://info.ermzapad.bg/webint/vok/avplan.php:
  GET                            -> HTML page listing the municipalities that have an outage
                                    right now: show_obstina('<code>','<oblast>') … община <name>
  POST action=draw&gm_obstina=<code>&lat=0&lon=0
                                 -> JSON {"1": {lat, lon, typedist, begin_event, end_event,
                                    city_name, cities, ceo, points: {"1": {lat, lon}, "cnt"}}}
  POST itn=<client number>&action=viewitn&user=&lat=0&lon=0
                                 -> HTML, the outage registered right now for the 12-digit
                                    client number (planned or unplanned)
  POST itn=<client number>&action=viewitn_plan&user=&lat=0&lon=0
                                 -> HTML, planned outages in the next 48 hours (a running
                                    one is not included)
  POST action=showpdf            -> HTML list of every daily schedule since 2021 (about
                                    730 KB): previewdoc(<id>) and a date badge per PDF
  POST action=showdocid&doc_id=<id>
                                 -> PDF "Планирани прекъсвания за DD.MM.YYYY": rows of
                                    област / община / "Част от <place>" / start / end
Answers are UTF-8 with a BOM and served as text/html even when they are JSON.
Above roughly 100 requests the server answers "tomuch"; neither the period nor whether
the limit is per IP address is known.
No endpoint tells an unknown client number from a valid one: a mistyped number answers
"no outage" forever. The per-point variants (viewpod, viewpod_plan with pod=32Z…) are
not used, because viewpod_plan ignores the point.

The endpoint inventory and the parsers are ported from wildsystems/ws-bg-power-outages
(MIT, Copyright (c) 2026 wildsystems; see erm_zapad_LICENSE.txt). Matching by the point
coordinates instead of the place text is new here.
"""

from __future__ import annotations

from collections import Counter, deque
from datetime import date, datetime, timedelta
import html
import json
import logging
import re
from typing import TYPE_CHECKING, Any
import zlib

from aiohttp import ClientError, ClientSession, ClientTimeout

from ..areas import Areas, name_in, norm
from ..const import (
    KIND_OUTAGE,
    KIND_PLANNED,
    REASON_AREA_NAME,
    REASON_CUSTOMER_NUMBER,
    SERVICE_POWER,
    TIER_HIGH,
    TIER_LOW,
    USER_AGENT,
)
from ..models import Outage, Point
from . import SOFIA, ParseError, RateLimited
from .erm_zapad_pdf import schedule_rows

if TYPE_CHECKING:
    from ..coordinator import Hub

_LOGGER = logging.getLogger(__name__)

KEY = "erm_zapad"
NAME = "ЕРМ Запад"
SERVICE = SERVICE_POWER
INTERVAL = timedelta(minutes=30)

# The host has moved before (info.cez.bg, info.electrohold.bg); redirects are followed.
URL = "https://info.ermzapad.bg/webint/vok/avplan.php"
CHECK_URL = f"{URL}?BBKING=FYI"
PLAN_URL = f"{URL}?PLAN=FYI"
_TIMEOUT = ClientTimeout(total=40)
# Request budget. The site asks callers to stay under "100" without naming a period,
# so the cautious reading is 100 a day. Every knob below follows from that guess; when
# the log shows refusals (or never any), tune BUDGET and BUDGET_WINDOW.
BUDGET = 90
BUDGET_WINDOW = timedelta(hours=24)
# Kept free for client number checks, which are exact, when maps and schedules run hot.
BUDGET_RESERVE = 10
# After a "tomuch" refusal nothing is sent for this long.
REFUSAL_PAUSE = timedelta(hours=1)
# Nothing is asked between midnight and this hour, Sofia time; the budget is spent
# on the hours when someone is awake to act on an alert.
NIGHT_END = 6
# Running outages are asked for on every poll. The planned side (the 48-hour plan of
# a client number, the schedules for today and the days ahead) is read again this
# often, which with the quiet night is three times a day: morning, midday, evening.
# A published schedule may change, so a document that was read once is not final.
PLAN_INTERVAL = timedelta(hours=6)

# The schedule list is about 730 KB and a schedule PDF a few hundred KB.
MAX_BYTES = 10 * 1024 * 1024
# Schedules appear about two days ahead; more than this many is not expected.
MAX_SCHEDULES = 5
SCHEDULE_NOTE = "Индикативен график на ниво квартал; засяга само част от адресите."
# Municipalities whose outage map is fetched in one poll; each costs a request.
MAX_MUNICIPALITIES = 3
# Oblast prefix of the municipality codes of Sofia-city, whose "общини" are its districts.
SOFIA_CITY = "SOF"

# The 12-digit number from the left side of the invoice.
CUSTOMER_NUMBER_RE = re.compile(r"\d{12}")
POINT_RE = re.compile(r"32Z[0-9A-Z]{13}")
NO_OUTAGE_RE = re.compile(r"\bняма\s+(?:регистрирано|планирани)", re.I)
LIST_RE = re.compile(r"previewdoc\((\d+)\);\">[^<]*</a>\s*<span[^>]*>(\d{2}\.\d{2}\.\d{4})<")
# What a malformed PDF surfaces as from the text extraction.
PDF_ERRORS = (
    ValueError,
    KeyError,
    IndexError,
    AttributeError,
    TypeError,
    RecursionError,
    zlib.error,
)

MUNICIPALITY_RE = re.compile(
    r"show_obstina\('([A-Z]{3}\d{2})','[A-Z]{3}'\)[^>]*>(?:\s*<[^>]*>)*\s*община\s+([^<]+?)\s*<"
)
TIME_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})")


def redact(text: str) -> str:
    """Hide client numbers and metering points in text bound for logs or issues."""
    return POINT_RE.sub("32Z…", re.sub(r"\b\d{12}\b", "<client number>", text))


def _time(text: str) -> datetime:
    """"DD.MM.YYYY HH:MM" in Sofia local time."""
    return datetime.strptime(text, "%d.%m.%Y %H:%M").replace(tzinfo=SOFIA)


def _point(lat: Any, lon: Any) -> Point | None:
    """A (lon, lat) inside Bulgaria, or None. The source sometimes swaps the two."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if 22 <= lat <= 29 and 41 <= lon <= 44.5:
        lat, lon = lon, lat
    return (lon, lat) if 41 <= lat <= 44.5 and 22 <= lon <= 29 else None


def parse_municipalities(page: str) -> dict[str, str]:
    """The outage page -> municipalities with an outage right now, code -> name."""
    if "show_obstina" not in page:
        raise ParseError("outage page without the municipality list")
    return {code: name.strip() for code, name in MUNICIPALITY_RE.findall(page)}


def parse_events(body: str) -> list[Outage]:
    """A draw answer -> the municipality's running outages, planned and unplanned.

    Each event is one transformer station (ceo) with the points of its affected
    customers. The distance to the nearest point decides the tier; single points lie
    kilometres from the event centre, so a hull would mislead. An event without points
    keeps only its centre and reaches the low tier at most.
    """
    if not body:
        return []
    try:
        data = json.loads(body)
    except ValueError as err:
        raise ParseError(f"unexpected outage map answer: {body[:200]!r}") from err
    if not isinstance(data, dict):
        raise ParseError(f"unexpected outage map answer: {body[:200]!r}")
    outages = {}
    for item in data.values():
        # An idle municipality answers {"1": {"cities": ""}}.
        if not isinstance(item, dict) or not (
            begin := TIME_RE.search(str(item.get("begin_event")))
        ):
            continue
        start = _time(begin.group(1))
        end_match = TIME_RE.search(str(item.get("end_event")))
        end = _time(end_match.group(1)) if end_match else None
        raw_points = item.get("points")
        points = tuple(
            point
            for value in (raw_points.values() if isinstance(raw_points, dict) else ())
            if isinstance(value, dict) and (point := _point(value.get("lat"), value.get("lon")))
        )
        centre = _point(item.get("lat"), item.get("lon"))
        ceo = str(item.get("ceo") or "")
        outage = Outage(
            provider=KEY,
            service=SERVICE,
            kind=KIND_PLANNED if item.get("typedist") == "планирано" else KIND_OUTAGE,
            source_id=ceo or f"{item.get('lat')},{item.get('lon')}@{begin.group(1)}",
            start=start,
            end=end if end and end > start else None,
            description=f"ТП {ceo}" if ceo else "",
            area=str(item.get("cities") or item.get("city_name") or ""),
            source_url=URL,
            points=points or ((centre,) if centre else ()),
            max_tier=TIER_HIGH if points else TIER_LOW,
            live=True,
        )
        outages[outage.source_id] = outage
    return list(outages.values())


def parse_client_outages(body: str, subentry_id: str, plan: bool) -> list[Outage]:
    """A viewitn or viewitn_plan answer -> outages bound to the subentry of the number.

    Seen with an outage (wildsystems, 2026-11-13):
      <strong>За клиентски номер N, на … има регистрирано прекъсване </strong><ul>
      <li>точка на измерване - 32Z…</li><ul><li>начало на прекъсването - 13.11.2026 09:15</li>
      <li>тип на прекъсването - планирано</li>
      <li>очаквано време за възстановяване - 13.11.2026 17:00</li></ul></ul>
    A 48-hour answer with outages has not been seen yet; it is read the same way, by its
    "<label> - <value>" items. An answer with neither items nor a "no outage" sentence
    raises ParseError with the text redacted. Metering points are not kept.
    """
    windows: list[tuple[datetime, datetime | None, str]] = []
    start: datetime | None = None
    end: datetime | None = None
    kind = KIND_PLANNED

    def flush() -> None:
        nonlocal start, end, kind
        if start is not None:
            windows.append((start, end if end and end > start else None, kind))
        start, end, kind = None, None, KIND_PLANNED

    text = html.unescape(re.sub(r"<[^>]+>", " ", body))
    try:
        for item in re.findall(r"<li>(.*?)</li>", body, re.S):
            label, _, value = html.unescape(re.sub(r"<[^>]+>", " ", item)).partition(" - ")
            label = label.strip().lower()
            if label.startswith("точка на измерване"):
                flush()
            elif label.startswith("начало"):
                flush()
                if found := TIME_RE.search(value):
                    start = _time(found.group(1))
            elif "възстановяване" in label or label.startswith("край"):
                if found := TIME_RE.search(value):
                    end = _time(found.group(1))
            elif label.startswith("тип"):
                kind = KIND_OUTAGE if "непланирано" in value.lower() else KIND_PLANNED
        flush()
    except ValueError as err:
        raise ParseError(f"unreadable time in client number answer: {err}") from err
    if not windows and not NO_OUTAGE_RE.search(text):
        raise ParseError(f"unrecognised client number answer: {redact(text[:300])}")
    return [
        Outage(
            provider=KEY,
            service=SERVICE,
            kind=kind,
            # Stable across polls, so a moved time reads as an update, not a new outage.
            source_id=f"{'plan' if plan else 'now'}-{subentry_id}-{index}",
            start=start,
            end=end,
            source_url=CHECK_URL,
            live=not plan,
            subentry_id=subentry_id,
            reason=REASON_CUSTOMER_NUMBER,
        )
        for index, (start, end, kind) in enumerate(windows)
    ]


def parse_schedule_list(listing: str, since: date) -> dict[date, int]:
    """The showpdf answer -> document id per day, from the given day on."""
    entries = LIST_RE.findall(listing)
    if not entries:
        raise ParseError("schedule list is empty or its format changed")
    documents: dict[date, int] = {}
    for doc_id, day_text in entries:
        day = datetime.strptime(day_text, "%d.%m.%Y").date()
        if day >= since:
            # Should a day be published twice, the newer document wins.
            documents[day] = max(int(doc_id), documents.get(day, 0))
    return documents


def schedule_outages(rows: list[dict[str, str]], areas: dict[str, Areas]) -> list[Outage]:
    """Schedule rows that name a quarter around a location -> low-tier outages bound to it.

    The schedules carry no streets, and the document itself calls them indicative, so
    a row never reaches the high tier. Only the client number check is exact.
    """
    outages = []
    for subentry_id, area in areas.items():
        names = (*area.quarters, *area.keywords)
        seen: Counter[str] = Counter()
        for row in rows:
            # Sofiaplan knows the location, so it is in Sofia; quarters elsewhere share names.
            if area.districts and norm(row["oblast"]) != "СОФИЯ ГРАД":
                continue
            if not any(name_in(name, row["place"]) for name in names):
                continue
            try:
                start, end = _time(row["start"]), _time(row["end"])
            except ValueError as err:
                raise ParseError(f"unreadable time in schedule row: {err}") from err
            ident = f"{start:%Y%m%d}-{norm(row['district'])}-{norm(row['place'])}"
            seen[ident] += 1
            outages.append(
                Outage(
                    provider=KEY,
                    service=SERVICE,
                    kind=KIND_PLANNED,
                    # Without the time of day: a moved window is an update of the same row.
                    source_id=f"pdf-{subentry_id}-{ident}-{seen[ident]}",
                    start=start,
                    end=end if end > start else None,
                    description=SCHEDULE_NOTE,
                    area=f"Част от {row['place']}, община {row['district']}",
                    source_url=PLAN_URL,
                    max_tier=TIER_LOW,
                    subentry_id=subentry_id,
                    reason=REASON_AREA_NAME,
                )
            )
    return outages


def interval(hub: Hub) -> timedelta:
    """Poll as often as the daily request budget allows, at most every 30 minutes.

    A poll costs the page plus one running check per client number. A reading of the
    planned side costs the 48-hour plan per number, the schedule list and about four
    PDFs. The reserve is left for the outage maps, which cost a request each only while
    an outage runs in the municipality.
    """
    numbers = len(hub.customer_numbers(KEY))
    awake = timedelta(hours=24 - NIGHT_END)
    planned = (awake / PLAN_INTERVAL) * (numbers + 5)
    polls = max(1.0, (BUDGET - BUDGET_RESERVE - planned) // (numbers + 1))
    return max(INTERVAL, awake / polls)


def _spend(hub: Hub, essential: bool) -> None:
    """Count one request against the budget, or raise RateLimited."""
    cache = hub.coordinators[KEY].cache
    now = datetime.now(SOFIA)
    if (paused_until := cache.get("paused_until")) and now < paused_until:
        raise RateLimited("paused after a refusal", (paused_until - now).total_seconds())
    log: deque[datetime] = cache.setdefault("requests", deque())
    while log and now - log[0] > BUDGET_WINDOW:
        log.popleft()
    if len(log) >= (BUDGET if essential else BUDGET - BUDGET_RESERVE):
        raise RateLimited(f"request budget of {BUDGET} per {BUDGET_WINDOW} is used up")
    log.append(now)


async def _request_bytes(
    session: ClientSession,
    hub: Hub,
    data: dict[str, str] | None = None,
    essential: bool = False,
) -> bytes:
    """GET the page, or POST a form-encoded action, within the request budget."""
    _spend(hub, essential)
    async with session.request(
        "POST" if data else "GET",
        URL,
        data=data,
        headers={"User-Agent": USER_AGENT},
        timeout=_TIMEOUT,
    ) as response:
        response.raise_for_status()
        # ponytail: trusts the declared length; a chunked answer is read whole.
        if int(response.headers.get("Content-Length", 0)) > MAX_BYTES:
            raise ParseError("answer is too large")
        body = await response.read()
    if body.strip(b"\xef\xbb\xbf \t\r\n") == b"tomuch":
        cache = hub.coordinators[KEY].cache
        now = datetime.now(SOFIA)
        cache["paused_until"] = now + REFUSAL_PAUSE
        log = cache.get("requests", ())
        # The counts help to learn the real limit and its period.
        _LOGGER.warning(
            "ERM Zapad refused a request (tomuch) after %d requests in the last hour"
            " and %d in the last 24 hours; pausing for %s",
            sum(now - sent <= timedelta(hours=1) for sent in log),
            len(log),
            REFUSAL_PAUSE,
        )
        raise RateLimited("refused with tomuch", REFUSAL_PAUSE.total_seconds())
    return body


async def _request(
    session: ClientSession,
    hub: Hub,
    data: dict[str, str] | None = None,
    essential: bool = False,
) -> str:
    """The answer as text, with the BOM stripped."""
    body = await _request_bytes(session, hub, data, essential)
    return body.decode("utf-8-sig", "replace").strip()


async def _schedule_outages(session: ClientSession, hub: Hub) -> list[Outage]:
    """Planned outages by quarter, from the daily schedules for today and the days ahead."""
    areas = {
        subentry_id: area
        for subentry_id, area in (await hub.async_areas()).items()
        if area.quarters or area.keywords
    }
    if not areas:
        return []
    cache = hub.coordinators[KEY].cache
    now = datetime.now(SOFIA)
    fetched, rows = cache.get("schedule", (None, []))
    if fetched is None or now - fetched >= PLAN_INTERVAL:
        listing = await _request(session, hub, {"action": "showpdf"})
        documents = parse_schedule_list(listing, now.date())
        rows = []
        for day in sorted(documents)[:MAX_SCHEDULES]:
            pdf = await _request_bytes(
                session, hub, {"action": "showdocid", "doc_id": str(documents[day])}
            )
            if not pdf.startswith(b"%PDF"):
                raise ParseError(f"schedule {documents[day]} for {day} is not a PDF")
            try:
                rows += await hub.hass.async_add_executor_job(schedule_rows, pdf)
            except PDF_ERRORS as err:
                raise ParseError(f"schedule {documents[day]} for {day}: {err!r}") from err
        cache["schedule"] = (now, rows)
    return schedule_outages(rows, areas)


async def _client_outages(session: ClientSession, hub: Hub) -> list[Outage]:
    """Running and planned outages of every configured client number."""
    cache = hub.coordinators[KEY].cache
    now = datetime.now(SOFIA)
    outages: list[Outage] = []
    for subentry_id, number in hub.customer_numbers(KEY).items():
        form = {"itn": number, "user": "", "lat": "0", "lon": "0"}
        running = parse_client_outages(
            await _request(session, hub, {**form, "action": "viewitn"}, essential=True),
            subentry_id,
            plan=False,
        )
        fetched, planned = cache.get(("plan", subentry_id), (None, []))
        if fetched is None or now - fetched >= PLAN_INTERVAL:
            planned = parse_client_outages(
                await _request(session, hub, {**form, "action": "viewitn_plan"}, essential=True),
                subentry_id,
                plan=True,
            )
            cache["plan", subentry_id] = (now, planned)
        # A planned outage that has started shows up as the running one.
        outages += running
        outages += [o for o in planned if not (running and o.start <= now)]
    return outages


async def async_fetch(session: ClientSession, hub: Hub) -> list[Outage]:
    """Client number checks, running outages around the locations, then the schedules.

    The client number checks come first and must succeed. When the budget runs out
    during the rest, or the page or the area lookup cannot be reached, the previous
    maps and schedules stand in, so an exact answer is never thrown away with them.
    """
    coordinator = hub.coordinators[KEY]
    # ponytail: at night the evening snapshot stands, so an outage that was running at
    # midnight reads as running until the first poll after NIGHT_END. Ask once when it
    # is due to end if that misleads.
    if datetime.now(SOFIA).hour < NIGHT_END and coordinator.data is not None:
        return coordinator.data
    cache = coordinator.cache
    outages = await _client_outages(session, hub)
    # ponytail: a stand-in has no age limit of its own; it lasts until the part is
    # fetched again. Timestamp the parts if stale maps ever linger.
    for part, fetch in (("map", _map_outages), ("schedule_outages", _schedule_outages)):
        try:
            cache[part] = await fetch(session, hub)
        except (RateLimited, ClientError, TimeoutError) as err:
            if not hub.customer_numbers(KEY) and part not in cache:
                raise
            _LOGGER.debug("Keeping the previous %s: %r", part, err)
        outages += cache.get(part, [])
    return outages


async def _map_outages(session: ClientSession, hub: Hub) -> list[Outage]:
    """Running outages in the municipalities around the configured locations."""
    areas = (await hub.async_areas()).values()
    districts = {name for area in areas for name in area.districts}
    keywords = {name for area in areas for name in area.keywords}
    if not districts and not keywords:
        # Outside Sofiaplan's polygons and no keywords: nothing says which map to ask for.
        return []
    municipalities = parse_municipalities(await _request(session, hub))
    codes = [
        code
        for code, municipality in municipalities.items()
        if any(name_in(name, municipality) for name in keywords)
        # Districts come from Sofiaplan, so they are Sofia's: община Искър near Pleven
        # (PVN23) is not район Искър (SOF15).
        or (
            code.startswith(SOFIA_CITY)
            and any(name_in(name, municipality) for name in districts)
        )
    ]
    if len(codes) > MAX_MUNICIPALITIES:
        _LOGGER.debug("Skipping outage maps of %s", codes[MAX_MUNICIPALITIES:])
    outages: dict[str, Outage] = {}
    for code in codes[:MAX_MUNICIPALITIES]:
        body = await _request(
            session, hub, {"action": "draw", "gm_obstina": code, "lat": "0", "lon": "0"}
        )
        outages.update((o.source_id, o) for o in parse_events(body))
    return list(outages.values())
