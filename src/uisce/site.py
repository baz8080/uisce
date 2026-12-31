"""Build the static status site (out/site/) from out/uisce.db.

Per county and calendar month the generator computes:

- a daily worst-condition status for the statuspage-style day bars
- events, deduplicated by reference_num with pin intervals unioned
- supply notices per 100 km of water main (every event but quality notices,
  planned works included), and the A-F letter cut on that count
  (count_grade); an active boil-water / do-not-drink / do-not-consume notice is
  published beside the letter (health_n) rather than folded into it
- a median notice-to-completion time over events whose end was *observed*
  (an "works are now complete" update), excluding those whose only end signal
  was a schedule — see the notice_to_end_seconds docstring in build.py

Each county then breaks down into named Census areas, a pin placed in the area
of its nearest Small Area centroid, with the same per-class counts as the county
and no letter: a letter needs a length of main, which is published by supply
zone, not by town.

Each Water Supply Zone gets a page of the notices pinned inside it since
collection began, with no letter either: see zone_data.

Methodology and data findings are documented in notes/statuspage-methodology.md.
"""

import argparse
import calendar
import csv
import html
import json
import math
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

import statusui

from uisce.build import reported_end_utc
from uisce.config import (
    BASE_URL,
    DB_PATH,
    DUBLIN,
    LIFT_CATEGORIES,
    LIFT_OF,
    OBSERVED_END_SOURCES,
    RECURRING,
    SA_TOWNS_PATH,
    SITE_DIR,
    describes_recurrence,
    plausible_start,
)
from uisce.pipeline import check_schema_version
from uisce.privacy import PRIVACY_WORDS
from uisce.wsz import ZoneLookup, county_mains_km, read_zones

SITE_HTML = Path(__file__).parent / "site.html"
AREAS_HTML = Path(__file__).parent / "areas.html"
COUNTY_HTML = Path(__file__).parent / "county.html"
AREA_HTML = Path(__file__).parent / "area.html"
ZONE_HTML = Path(__file__).parent / "zone.html"
ZONES_HTML = Path(__file__).parent / "zones.html"
ZONEFIND_JS = Path(__file__).parent / "zonefind.js"
SITE_CSS = Path(__file__).parent / "site.css"
BAR_CSS = Path(__file__).parent / "bar.css"
AREAS_MARKER = "<!--AREAS-->"
CANONICAL_MARKER = "<!--CANONICAL-->"
BEACON_MARKER = "<!--BEACON-->"

# How many folders below index.html a template's pages are written.
TEMPLATE_DEPTH = {COUNTY_HTML: 1, ZONE_HTML: 1, AREA_HTML: 2}

# Public: it is in the source of every live page.
ANALYTICS_TOKEN = "38aafde3cd5b407fbeda43cd3fc4a66c"


def footer_line(depth=0):
    return statusui.footer_line("https://github.com/baz8080/uisce", "not affiliated with Uisce Éireann.", depth)


def page_html(template, markers):
    """A template with the shared statusui CSS/JS and site.css inlined, then its markers."""
    shared = {
        "SITE-CSS": SITE_CSS.read_text(),
        "BAR-CSS": BAR_CSS.read_text(),
        "FOOTER": footer_line(TEMPLATE_DEPTH.get(template, 0)),
    }
    return statusui.assemble(template.read_text(), markers | shared)


def privacy_html():
    return statusui.privacy_page(
        PRIVACY_WORDS
        | {
            "CANONICAL": f"{BASE_URL}/privacy.html",
            "SITE-CSS": SITE_CSS.read_text(),
            "BEACON": BEACON_MARKER,
            "FOOTER": footer_line(),
        }
    )


def add_visit_counter(site_dir):
    """Only the live build calls this, so a local or test build never counts a visit."""
    for page in site_dir.rglob("*.html"):
        page.write_text(page.read_text().replace(BEACON_MARKER, statusui.beacon(ANALYTICS_TOKEN)))


# The feed was first snapshotted on 2026-04-20; earlier days are unobserved
# (the ArcGIS source only retains recent notices).
COLLECTION_START = datetime(2026, 4, 20, tzinfo=DUBLIN).astimezone(UTC)

# Notice-to-end spans above this are capped; the genuinely long events
# (conservation restrictions) are classed degraded and never accrue anyway.
CAP_DAYS = 14

# A pin is placed in the area of the nearest Small Area centroid within this.
PLACE_KM = 8.0

# Key and label for the county drill-down bucket holding cases whose pin lies
# nearest a Small Area outside the county the notice names: a disagreement
# between the feed's `county` and its own coordinates, not a gap in the
# geography. See notes/data-quality.md ("county and the pin's own coordinates
# disagree") and notes/statuspage-methodology.md.
UNPLACED = "unplaced"
UNPLACED_LABEL = "Couldn't be placed in a town"

# Census 2022 county populations (approximate; city+county combined), printed
# beside each county and the list of counties a case must name.
COUNTY_POP = {
    "Carlow": 61968,
    "Cavan": 81704,
    "Clare": 127938,
    "Cork": 584156,
    "Donegal": 167084,
    "Dublin": 1458154,
    "Galway": 276451,
    "Kerry": 156458,
    "Kildare": 246977,
    "Kilkenny": 104160,
    "Laois": 91877,
    "Leitrim": 35199,
    "Limerick": 205444,
    "Longford": 46751,
    "Louth": 139703,
    "Mayo": 137970,
    "Meath": 220826,
    "Monaghan": 65288,
    "Offaly": 83150,
    "Roscommon": 70259,
    "Sligo": 70198,
    "Tipperary": 167895,
    "Waterford": 127363,
    "Westmeath": 96221,
    "Wexford": 163919,
    "Wicklow": 155851,
}

# Severity classes, worst first. The letter counts all but quality; the median, outages.
SEV_ORDER = ["outage", "quality", "degraded", "maintenance"]

QUALITY_CATS = {"boil_notice_issued", "consumption_notice_issued", "discolouration"}
DEGRADED_CATS = {"water_conservation", "low_pressure"}
IGNORE_CATS = LIFT_CATEGORIES  # a lift is good news, not an event
# A lift with no first_seen can be dated before its issue: Downings' was, by a day.
LIFT_DATE_MARGIN = timedelta(days=2)
ISSUE_OF = {lift: issue for issue, lift in LIFT_OF.items()}
# For one deploy the completed-untimed count also ships under its old key, for a page loaded before the rename.
OLD_COMPLETED_UNTIMED_KEY = "start_lost"

# True drops boil notices from the site entirely. Left False: they are live
# drinking-water warnings, and most now carry a real lift (notes/boil-notices.md).
IGNORE_BOIL_NOTICES = False

# Hard supply outages: the title itself announces lost supply.
HARD_CATS = {
    "burst_main",
    "reservoir_interruption",
    "water_treatment_plant_interruption",
    "pump_station_interruption",
    "pump_failure",
    "power_outage",
}
# Emergency repair works: supply is normally shut off while they run, so they
# accrue unless the feed says they were planned. NULL categories deliberately
# do NOT group here — see notes/data-quality.md ("A missing variant was
# silently inventing supply outages") for why; unmatched titles fall through
# to maintenance and are printed by every backfill (see backfill_work_category).
REPAIR_CATS = {"mains_repair", "valve_repair", "pump_repair"}
# "We are investigating reports of supply disruptions": a report of lost supply
# whose cause is not yet known, not exploratory works. An outage on the same
# terms as a repair (notes/data-quality.md, 2026-11-23).
REPORTED_CATS = {"investigation"}

# Only health-relevant quality notices knock a grade; discolouration shows
# but doesn't knock.
KNOCK_CATS = {"boil_notice_issued", "consumption_notice_issued"}

SCHEME_NOISE = {"public", "water", "supply", "scheme", "regional", "pws", "the"}


def is_open(row, now):
    """Open as far as the row alone can say: the feed says so, still serves the
    case, and nothing the notice itself has said has ended it yet. A paired lift
    can close it further; `Case.is_open` carries that, and every surface reads it.

    The feed's `status` is the weakest of the three signals. A case that dropped
    out of the feed while Open never gets the transition closed_at records, so
    vanished_at is its only close. And the feed closes a case a median 72h after
    the notice's own update reports the works complete (p90 111h, measured
    2026-09-05 on 3,783 closed cases), so 216 of that day's 562 Open cases were
    past a completion their own text had announced. The extracted end is what
    the accrual already stops charging at; reading `status` alone here put the
    "Open now" badge and the arithmetic in contradiction on the same case.

    Only an *observed* end closes a case here, the same line the published
    median draws: a scheduled end is a plan the works may have overrun, and the
    feed saying Open past one is the only evidence either way. A completion
    reported for a future instant (an update written ahead of the works) leaves
    the case open until then. See notes/statuspage-methodology.md ("The
    notice's own completion closes it").
    """
    if row["status"] != "Open" or row["vanished_at"]:
        return False
    if row["end_source"] == "lifted_immediate":
        return False
    if row["end_source"] in OBSERVED_END_SOURCES:
        end = observed_end_utc(row)
        return end is None or end > now
    return True


def observed_end_utc(row):
    """When the notice's own text reported the works complete, or None."""
    if row["end_source"] not in OBSERVED_END_SOURCES:
        return None
    return reported_end_utc(row["end_local_date"], row["end_local_time"])


def closed_on(row, now, start, closed_by=None):
    """The day a closed case closed: its own completion, else the lift
    that closed it (`closed_by`), else closed_at. A completion before `start`
    is not used: the history reads a close before the start as a withdrawal.
    See notes/statuspage-methodology.md, 2026-09-24."""
    end = observed_end_utc(row)
    if end is not None and start <= end <= now:
        return row["end_local_date"]
    if closed_by is not None:
        return local_date(closed_by)
    closed_at = row["closed_at"]
    # schema v2's first builds stamped a bare date
    if closed_at and len(closed_at) > 10:
        return local_date(parse_dt(closed_at))
    return closed_at


def classify(row, recurring=False):
    """Severity class for a case row, or None if it isn't an event.

    `recurring` says the *event* announced a window repeating over a date range —
    "nightly from 10pm until 7am, from 9 to 27 July". A scheduled, repeating,
    announced overnight window is demand management rather than a failure, and it
    is treated as a restriction whatever the title on it says.

    That rule exists because the title alone was deciding it, and Uisce uses two
    titles for one situation. The same Donegal supply zone — Lifford, Rossgier —
    was published as "Water Conservation" on 30 April, which accrued nothing, and
    as "Reservoir Interruption" on 23 June and 9 July, which accrued 949,824
    person-hours and became the largest single figure on the site. Same villages,
    same 10pm-7am window, near-identical wording. Whichever way that pair is
    resolved they have to be resolved alike; this takes the conservative side,
    consistent with restrictions never having counted here.

    It downgrades an outage and nothing else: a nightly leak-detection round is
    still maintenance, not a restriction.
    """
    cat = row["work_category"]
    if cat in IGNORE_CATS:
        return None
    if IGNORE_BOIL_NOTICES and cat == "boil_notice_issued":
        return None
    # Category only: the feed's do_not_drink / boil_water_notice flags were tested
    # here too, and measured 2026-08-18 to add nothing. boil_water_notice appears
    # on the two boil categories and nowhere else; do_not_drink adds only 9 cases
    # on unrelated categories (burst mains, mains repairs, a new connection) whose
    # descriptions say nothing about drinking water at all. Reading them promoted
    # ordinary outages to quality, where they accrued no downtime, and painted a
    # drinking-water marker no notice supported. See notes/data-quality.md.
    if cat in QUALITY_CATS:
        return "quality"
    if cat in DEGRADED_CATS or row["water_restrictions"] or row["reduced_pressure"]:
        return "degraded"
    unplanned = row["work_type"] != "Planned"
    if cat in HARD_CATS or (cat in REPAIR_CATS | REPORTED_CATS and unplanned):
        return "degraded" if recurring else "outage"
    # planned works, and non-disruptive activity regardless of work_type
    return "maintenance"


def knocks_grade(row):
    """Whether a case raises the health marker. Category only — see classify for
    why the feed's two health flags are not read."""
    return row["work_category"] in KNOCK_CATS


def ended_by_publication(row):
    """True when the notice's own text says the event was already over when the
    notice went up: a lift with immediate effect, or an extracted end whose span
    build.py nulled because the end precedes publication (532 cases on the
    2026-07-20 snapshot — mostly notices published just after the works window
    they announce; see notes/data-quality.md). Whatever the feed's status claims,
    these must not accrue "ongoing" time: 12 outage-class open cases were doing
    exactly that, fabricating downtime toward the 14-day cap."""
    if row["end_source"] == "lifted_immediate":
        return True
    return row["end_source"] not in (None, "not_found") and row["end_local_date"] is not None


def norm_scheme(location):
    """'Ardfinnan Regional Public Water Supply' -> 'ardfinnan' etc."""
    cleaned = "".join(ch if ch.isalnum() else " " for ch in (location or "").lower())
    return " ".join(w for w in cleaned.split() if w not in SCHEME_NOISE)


def boil_notice_fate(row, lifts, now):
    """What a boil-notice case contributes to the metrics: the whole policy, in one place.

    Boil notices cannot end themselves. The notice text never states its own end
    (`end_source` is `not_found` for every one of them): the feed retitles the notice as
    its own lift, or publishes the lift as a separate case. So the LLM extraction is
    structurally irrelevant here — the only real end signal is the lift.

    Returns (outcome, fate), where `fate` is None or an (in_force, end) pair —
    the intervals the health marker stands over and the end the notice may charge
    to, which stops at CAP_DAYS; `()` leaves the first to resolve_case. One shape
    for every outcome, so a caller never has to ask which one it got.
      "paired"  — a matching lift was found; `in_force` carries the real end and
                  `end` is that end capped (see charged_end).
      "accrue"  — no lift, and is_open: charged to now or the cap. A notice whose own
                  text says it was lifted (case 221165) is not is_open.
      "closed_no_signal" — closed with no lift; `fate` is None.

    See notes/boil-notices.md for the measurements behind this.
    """
    start = publication(row)
    # No ended_by_publication guard, unlike the do-not-consume pairing in
    # resolve_case, and the asymmetry is deliberate rather than missed: it can
    # only fire on a case carrying an extracted end, and this class never has
    # one — end_source was `not_found` for all 35 on file at 2026-08-18, and
    # structurally so, because the lift replaces this notice's text or is a
    # case of its own. Adding the guard would mean a fourth outcome
    # to protect against zero cases. If a prompt version ever starts extracting
    # ends here, add it then.
    pairing = lift_pairing(row, lifts, start)
    if pairing is not None:
        return "paired", pairing
    if not is_open(row, now):
        return "closed_no_signal", None
    # an advance-dated notice would otherwise run from its start back to now
    return "accrue", ((), charged_end(max(now, start), start))


def lift_pairing(row, lifts, start):
    """(in-force intervals, charged end) for a notice a lift closes, else None.

    The only place the pairing key is built and the two clamps applied, because
    the two classes that pair are published alike and have already drifted apart
    once here: the cap reached one branch and not the other, and a lift beyond it
    charged its whole span. What still differs between them is what happens when
    nothing pairs, and that stays with each caller.
    """
    cat = row["work_category"]
    if cat not in LIFT_OF:
        return None
    if row["lifted_at"]:
        lift = parse_dt(row["lifted_at"])
    else:
        lift = paired_lift(lifts, (row["county"], LIFT_OF[cat]), row["location"], start)
    if lift is None:
        return None
    end = paired_end(lift, start)
    return [(start, end)], charged_end(end, start)


def paired_end(lift, start):
    """When a paired lift says the notice actually stood until: never before the
    token second after `start` (a lift can be stamped before its issue), and not
    capped; `charged_end` caps what it charges. See statuspage-methodology.md."""
    return max(lift, start + timedelta(seconds=1))


def charged_end(end, start):
    """The furthest a notice may charge from `start`, whatever its end signal.

    CAP_DAYS is a ceiling on one notice's contribution, not a claim about how
    long it ran: an observed `completion_update` is capped, the open-and-accruing
    branch is capped. A paired lift is not stronger
    evidence than a completion update, so it gets no exemption either.

    Without this, pairing a notice *raised* what it accrued: an unpaired notice
    stops at the cap, so finding its
    lift — better evidence, and evidence that the thing ended — charged more
    rather than less. That inversion was the bug, not the length. The exposure is
    real and not only in the consumption class: on the 2026-08-18 snapshot Whiddy
    Island had been Open 1,460 days and Dursey Island 740, but so had the
    Carrignagower boil notice at 590 days and Poulnagunogue at 405.

    Capping costs nothing on the snapshot this was written against: one notice
    pairs, and it spans 0.00 days.
    """
    return min(end, start + timedelta(days=CAP_DAYS))


def as_issued(row):
    """The notice a retitled lift was before the feed edited it."""
    title = re.sub(r"^\s*lifting of (the )?", "", row["title"] or "", flags=re.I)
    return dict(row) | {
        "title": title,
        "work_category": ISSUE_OF[row["work_category"]],
    }


class Lift(NamedTuple):
    scheme: str
    dated_at: datetime
    # an issue may start this long after the lift and still be the one it lifts
    may_precede_issue_by: timedelta = timedelta(0)


def read_lift(row):
    """The Lift a row records, or None. A separate lift case often carries its
    issue's start_date, so it is dated by its first sighting where there is one."""
    scheme = norm_scheme(row["location"])
    if row["lifted_at"]:
        return Lift(scheme, parse_dt(row["lifted_at"]))
    published_at = publication(row)
    if row["work_category"] not in IGNORE_CATS or published_at is None:
        return None
    if row["first_seen"]:
        return Lift(scheme, max(published_at, parse_dt(row["first_seen"])))
    return Lift(scheme, published_at, LIFT_DATE_MARGIN)


def collect_lifts(rows):
    """{(county, lift category): [Lift]} — the pairing index.

    Built in one place because three callers need it identically (build_site and
    both eval commands); three copies of this loop is how the key shape drifts.
    """
    lifts = defaultdict(list)
    for row in rows:
        if (lift := read_lift(row)) is not None:
            # a retitled notice reads as issued, and still lifts its left-over pins
            category = LIFT_OF.get(row["work_category"], row["work_category"])
            lifts[(row["county"], category)].append(lift)
    return lifts


def paired_lift(lifts, key, location, start):
    """Earliest lift matching this notice's scheme, or None.

    Lift notices arrive as separate cases with fresh reference_nums, so the
    pairing key is (county, lift category) + normalised scheme name. The
    category half is what stops a boil notice pairing with a do-not-consume
    lift for the same scheme.
    """
    scheme = norm_scheme(location)
    if not scheme:
        return None
    candidates = [
        lift.dated_at
        for lift in lifts.get(key, [])
        if lift.scheme == scheme and lift.dated_at >= start - lift.may_precede_issue_by
    ]
    return min(candidates) if candidates else None


def parse_dt(value):
    return datetime.fromisoformat(value).astimezone(UTC)


def publication(row):
    """When the notice went up: start_date, or the first sighting where the feed
    typed a start that is not a date (case 241224, year 0206). None if neither."""
    if plausible_start(row["start_date"]):
        return parse_dt(row["start_date"])
    return parse_dt(row["first_seen"]) if row["first_seen"] else None


def measured_span(row):
    """notice_to_end_seconds, or None where it was measured from a start that is
    not a date: a release built before build.py refused those still carries it."""
    pinned = row["end_input_start_date"]
    if pinned and not plausible_start(pinned):
        return None
    return row["notice_to_end_seconds"]


def local_date(instant):
    """The Irish calendar date of an instant, as YYYY-MM-DD."""
    return instant.astimezone(DUBLIN).strftime("%Y-%m-%d")


def local_midnight(day):
    # held in UTC: two datetimes zoned Dublin subtract by wall clock and lose the clock-change hour
    return datetime.combine(day, time(), DUBLIN).astimezone(UTC)


def month_bounds(month_key):
    year, month = (int(p) for p in month_key.split("-"))
    start = local_midnight(date(year, month, 1))
    end = local_midnight(date(year + (month == 12), month % 12 + 1, 1))
    return start, end


def month_list(start, end):
    """['2026-04', ...] covering every Irish month from start to end inclusive."""
    start, end = start.astimezone(DUBLIN), end.astimezone(DUBLIN)
    months = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        months.append(f"{year:04d}-{month:02d}")
        year, month = year + (month == 12), month % 12 + 1
    return months


def merge(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def overlaps(intervals, lo, hi):
    """Whether any of `intervals` covers part of [lo, hi)."""
    return any(max(start, lo) < min(end, hi) for start, end in intervals)


# Fitted on May-Oct 2026 and re-fitted yearly; see "Every supply notice per 100 km of main".
SUPPLY_CUTS = (2.0, 3.0, 4.0, 6.0, 8.0)
# one letter more than cuts; statusui has a chip colour for each
GRADES = "ABCDEF"


def count_grade(per_100km, cuts=SUPPLY_CUTS):
    return GRADES[sum(per_100km >= cut for cut in cuts)]


class TownLookup:
    """Small Area -> named area, with each Small Area's centroid and population.

    Built by uisce-fetch-towns (see src/uisce/towns.py). A pin is placed in the
    area of its nearest Small Area centroid; an area's population is the sum of
    its Small Areas, so every settlement reproduces its published Census figure.
    """

    BIN = 0.05  # degrees: a few bins either way cover PLACE_KM

    def __init__(self, rows):
        self.name = {}  # code -> area name
        self.county = {}  # code -> county
        self.pop = defaultdict(int)  # code -> population
        self._bins = defaultdict(list)
        self._cache = {}
        for _guid, code, name, county, lat, lon, pop in rows:
            self.name.setdefault(code, name)
            self.county.setdefault(code, county)
            self.pop[code] += pop
            self._bins[self._bin(lat, lon)].append((lat, lon, code))

    @classmethod
    def from_csv(cls, path):
        with open(path, newline="") as csv_file:
            return cls(
                (
                    r["guid"],
                    r["town_code"],
                    r["town_name"],
                    r["town_county"],
                    float(r["lat"]),
                    float(r["lon"]),
                    int(r["pop"]),
                )
                for r in csv.DictReader(csv_file)
            )

    def _bin(self, lat, lon):
        return math.floor(lat / self.BIN), math.floor(lon / self.BIN)

    def _nearest(self, lat, lon, km):
        km_per_lon_degree = 111.0 * math.cos(math.radians(lat))
        (lo_i, lo_j), (hi_i, hi_j) = (
            self._bin(lat - km / 111.0, lon - km / km_per_lon_degree),
            self._bin(lat + km / 111.0, lon + km / km_per_lon_degree),
        )
        best = None
        for bin_i in range(lo_i, hi_i + 1):
            for bin_j in range(lo_j, hi_j + 1):
                for slat, slon, code in self._bins.get((bin_i, bin_j), ()):
                    dist = math.hypot((slat - lat) * 111.0, (slon - lon) * km_per_lon_degree)
                    if dist <= km and (best is None or dist < best[0]):
                        best = (dist, code)
        return None if best is None else best[1]

    def nearest(self, lat, lon):
        """The area of the nearest Small Area within PLACE_KM, in any county, or None."""
        key = (round(lat, 5), round(lon, 5))
        if key not in self._cache:
            # a near search first: a Dublin box of PLACE_KM holds thousands of centroids
            code = self._nearest(lat, lon, 1.0)
            self._cache[key] = self._nearest(lat, lon, PLACE_KM) if code is None else code
        return self._cache[key]

    def place(self, lat, lon, county):
        """The area a pin is placed in: its nearest Small Area's, or UNPLACED when
        that lies in another county than the notice names, or none is in range.

        Not re-homed to the best area that *is* in the county: a pin nearest a
        Wicklow Small Area on a Kildare notice is where the feed's own two fields
        disagree, and naming a Kildare town for it would hide that.
        """
        code = self.nearest(lat, lon)
        return code if code is not None and self.county[code] == county else UNPLACED

    def label(self, code):
        return UNPLACED_LABEL if code == UNPLACED else self.name[code]


def event_area(pins):
    """The one area an event is named after, from `pins` [(publication, id, code)]:
    the area most of its pins were placed in, the earliest pin breaking a tie, and
    UNPLACED only when every pin is."""
    placed = [pin for pin in pins if pin[2] != UNPLACED]
    if not placed:
        return UNPLACED
    pins_in = Counter(code for _, _, code in placed)
    return min(placed, key=lambda pin: (-pins_in[pin[2]], pin[0], pin[1]))[2]


def counted_county(feed, pins):
    """The county an event's supply count goes to, from `pins` [(publication, id,
    county)], each pin naming the county whose council runs its zone: the county
    most pins name, the feed's on a tie, else the earliest pin's."""
    pins_in = Counter(county for _, _, county in pins)
    return min(pins, key=lambda pin: (-pins_in[pin[2]], pin[2] != feed, pin[0], pin[1]))[2]


class EndFigures(NamedTuple):
    """How a set of outage events ended; what completion_spans returns."""

    observed: dict  # event key -> hours
    scheduled: list  # hours
    no_end_n: int
    completed_untimed_n: int


def span_stats(observed_h, scheduled_h, no_end_n, completed_untimed_n):
    """Published notice-to-end figures. `median_completion_h` is the headline and
    covers observed completions only; the scheduled figures are reported
    alongside so the split is visible rather than silently pooled, and
    `no_end_n` counts the events that never reported an end at all.
    """
    return {
        "median_completion_h": round(statistics.median(observed_h), 1) if observed_h else None,
        "completed_n": len(observed_h),
        "median_scheduled_h": round(statistics.median(scheduled_h), 1) if scheduled_h else None,
        "scheduled_n": len(scheduled_h),
        "no_end_n": no_end_n,
        "completed_untimed_n": completed_untimed_n,
        OLD_COMPLETED_UNTIMED_KEY + "_n": completed_untimed_n,
    }


def daily_windows(first_date, open_t, close_t, lo, hi):
    """Every window of a daily local-time series, as UTC pairs clipped to [lo, hi).

    Windows are wall clock: 22:00-07:00 is nine hours of Irish night whatever the
    UTC offset is that week, so each date is combined with Europe/Dublin and
    converted individually rather than offsetting the series once. That also makes
    the clocks-change nights come out right on their own — eight hours in spring,
    ten in autumn.

    Whether the window crosses midnight comes from the times (close < open), never
    from the notice's own wording: the feed writes "daily from 10pm until 7am".

    `hi` carries the end of the series, so nothing here re-derives the last date.
    resolve_case passes the capped end it would otherwise have used, and that
    instant *is* the last window's close by construction — build.py derives
    notice_to_end_seconds from local_date + local_time in the same timezone. The
    14-day cap and a completion update both truncate the series through that one
    clip rather than through a second code path.

    Returns [] for a degenerate or incoherent series; the caller keeps its single
    interval, because an empty expansion never means "no disruption".
    """
    if close_t == open_t:
        return []
    # the window may already be open at `lo` (a notice published mid-series), so
    # start a day early and let the clip truncate it rather than dropping it
    day = max(first_date, (lo - timedelta(days=1)).astimezone(DUBLIN).date())
    overnight = timedelta(days=1 if close_t < open_t else 0)

    windows = []
    while True:
        opens = datetime.combine(day, open_t, DUBLIN).astimezone(UTC)
        if opens >= hi:
            return windows
        closes = datetime.combine(day + overnight, close_t, DUBLIN).astimezone(UTC)
        opens, closes = max(opens, lo), min(closes, hi)
        if closes > opens:
            windows.append((opens, closes))
        day += timedelta(days=1)


def _parse_time(value):
    try:
        return time.fromisoformat(value)
    except TypeError, ValueError:
        return None


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except TypeError, ValueError:
        return None


def case_ref(row):
    """The key that groups a multi-pin publication into one event."""
    # the feed pads some references with a space or \xa0; unstripped, 15 events split in two
    return (row["reference_num"] or "").strip() or f"id:{row['id']}"


def notice_url(ref):
    """water.ie's page for a notice, or None: the HM-style codes, the `id:`
    fallbacks and a reference with a stray space are not pages there."""
    ref = (ref or "").strip()
    return f"https://wtr.ie/{ref}" if re.fullmatch(r"[A-Z]{3}\d{8}", ref) else None


def recurring_events(rows, windows):
    """Event keys whose notices describe a window repeating over a date range.

    Two signals, because neither alone is enough and they fail in opposite
    directions. The extraction misses a window whenever the notice also carries a
    completion update — it is told a completion takes priority over a scheduled
    end and applies that to the window fields too — which is 33 events, including
    every one of the eight a human review found charged as a continuous outage.
    The text misses the enumerated form, "from 10am until 6pm on 5 May, 6 May and
    7 May", which names its days instead of saying "daily", and which the model
    reads correctly.

    Detection is all the severity rule needs, and detection is the easy half: the
    window *values* are what needed a language model. So classification no longer
    waits on a corpus re-run to be right.

    Known residual: one notice reading "until 6pm on 9 May until 9pm 13 May" — two
    "until"s and no "from", garbled at source — is read as a repeating 18:00-21:00
    window by the model and is not recurring. Reviewed and recorded rather than
    parsed around; see data/eval/recurrence_review_2026-08-02.csv.
    """
    keys = set(windows)
    for row in rows:
        if describes_recurrence(row["description"]):
            keys.add((row["county"], case_ref(row)))
    return keys


def _read_window(window):
    """(open, close, first_date) as objects, or (None, why it cannot be honoured).

    One reading for both callers. A window `event_windows` elects has to be one
    `recurring_intervals` could honour, or the vote hands a sibling a window that
    is refused the moment it is read - and two separate lists of checks would
    drift apart the first time one of them grew a case.
    """
    open_t, close_t, first_date = (
        _parse_time(window[0]),
        _parse_time(window[1]),
        _parse_date(window[2]),
    )
    if open_t is None or close_t is None or first_date is None:
        return None, "window fields missing or unparseable"
    if open_t == close_t:
        # a window covering the whole day is a continuous event; say so rather
        # than inventing touching intervals that merge would rejoin anyway
        return None, "window covers the whole day"
    return (open_t, close_t, first_date), None


def event_windows(rows):
    """{(county, ref): (open, close, first_date) or None} per event a pin claimed.

    A repeating window is a property of the *works*, not of the notice that
    happens to describe them. Uisce publishes one event as many pins over several
    days, and the pin carrying the completion update reports no window at all —
    reasonably, since a finished job has no forward schedule left to state. But
    coverage is unioned per reference_num, so that one pin's continuous interval
    re-covers every gap its siblings carved out: on the first v3 run
    DON00115765 had 17 of 18 pins expanded and still kept 354h of its 385h.

    So a pin with no window of its own borrows one its siblings reported. It is
    still clipped to that pin's own start and end, which is what makes this safe
    rather than a guess — the completion pin inherits the schedule and then stops
    at the moment it says the works stopped.

    Where pins disagree the commonest window wins, ties broken by sorting so a
    rebuild is reproducible. Only a window `_read_window` can honour stands for
    election: one that is refused wherever it is read must not win the vote and
    deny a sibling the window another pin did report. The value is then None, but
    the *key* is kept either way, because the key set is also the recurrence
    signal recurring_events seeds from and a window the extraction half-reported
    is still a window the notice described.
    """
    claims = defaultdict(list)
    for row in rows:
        if row["end_recurrence"] == RECURRING:
            claims[(row["county"], case_ref(row))].append(
                (row["end_window_open"], row["end_window_close"], row["end_window_first_date"])
            )
    windows = {}
    for key, claimed in claims.items():
        usable = [w for w in claimed if _read_window(w)[0] is not None]
        windows[key] = max(sorted(set(usable)), key=usable.count) if usable else None
    return windows


def recurring_intervals(row, start, end, shared=None):
    """(windows, tag) for a notice claiming a window that repeats over a date range.

    `windows` is None whenever the claim is not honoured, so a refusal is a pure
    numeric no-op — the caller keeps the single [start, end] interval it would
    have used anyway. That is what lets the checks below be as suspicious as they
    are: the cost of disbelieving the model is zero, and the cost of believing a
    hallucinated recurrence is an outage's hours quietly falling by half.

    The sharpest check is the cross-check on a scheduled end. The prompt requires
    the reported end to be the last date *at the window's closing time*, so a
    notice whose window_close disagrees with its own local_time has contradicted
    itself, and the field that survives is the one the eval round validates.
    A completion update has no such check available — its local_time is the
    completion, not a window close — so those are honoured but reported
    individually on every build.
    """
    claimed = row["end_recurrence"] == RECURRING
    if claimed:
        window = (row["end_window_open"], row["end_window_close"], row["end_window_first_date"])
    elif shared is not None:
        # borrowed from a sibling pin of the same event — see event_windows
        window = shared
    else:
        return None, "none"

    read, unreadable = _read_window(window)
    if unreadable:
        return None, f"refused: {unreadable}"
    open_t, close_t, first_date = read

    # An inherited window faces the same cross-check as a claimed one: if a
    # sibling's closing time disagrees with this pin's own scheduled end, the two
    # notices are describing different things and the borrowed window is refused.
    observed = row["end_source"] in OBSERVED_END_SOURCES
    if not observed and _parse_time(row["end_local_time"]) != close_t:
        return None, (f"refused: close time {window[1]} != reported end time {row['end_local_time']}")

    windows = daily_windows(first_date, open_t, close_t, start, end)
    if len(windows) < 2:
        # nearly every notice contains something like "from 9am until 5pm", so a
        # one-window recurrence is the cheapest false positive to make and the
        # least valuable to honour — it is just an interval
        return None, "refused: single window in span"
    if not claimed:
        # every tag starts with "expanded" so the mixed-event check counts an
        # inherited pin as expanded, which it is
        return windows, "expanded_inherited"
    return windows, "expanded_observed" if observed else "expanded"


class Case(NamedTuple):
    """A case row with its severity class and disruption intervals resolved.

    Splitting this out of the accumulation loop is what lets a county and a town
    share one set of arithmetic: the intervals a case contributes are a property
    of the case alone, not of the geography it is being counted under.

    `intervals` is a list because a notice can describe a *recurring* window —
    "daily from 10pm until 7am, from 9 July to 27 July" is eighteen nights of nine
    hours, not sixteen days of continuous outage. Every other case carries exactly
    one interval and behaves as it always has. They are sorted and non-overlapping
    on arrival; nothing downstream re-sorts them.
    """

    row: object
    sev: str
    ref: str
    # publication: the start the span was measured from where build.py pinned
    # one, else start_date. The intervals open here.
    start: datetime
    intervals: list
    has_end: bool
    observed_end: bool
    rec: str = "none"  # recurrence outcome, for the build report
    # When the notice actually stood, as opposed to what it charges. They differ
    # only for a lift paired past CAP_DAYS: the charge is capped, but the lift is
    # evidence the notice was in force to the end of it, and the health marker
    # answers to the evidence rather than to the accrual ceiling. Empty means
    # "same as intervals", which is every other case.
    in_force: tuple = ()
    # Closed, or over by its own text, with no usable end: the interval is a
    # one-second token on its publication, counted in `no_end_n` or
    # `completed_untimed_n` and kept out of every duration. A boil notice closed with no lift
    # gets the token without the flag.
    untimed: bool = False
    # its text reports the works complete, but no length can be measured from its start
    completed_untimed: bool = False
    # is_open(row, now), less what only resolve_case knows (a paired lift);
    # decided once here so the open list, the
    # history's "still open", the county page's notice text and the Atom feed
    # cannot disagree about a case. Read this, not is_open().
    is_open: bool = False
    # closed_on(...): the day every "closed" surface prints; None while open
    closed: str | None = None
    # open and not yet started at the build: every surface says "from", not "since"
    ahead: bool = False
    # cut at CAP_DAYS, whatever its end signal: the hours are a floor, and the cut
    # is ours, not the notice's
    capped: bool = False
    # the end an open notice states and has not reported reached, in Irish wall
    # clock: "YYYY-MM-DD" or "YYYY-MM-DDTHH:MM"; None for a repeating window
    back: str | None = None

    @property
    def county(self):
        return self.row["county"]

    @property
    def marker_intervals(self):
        """The intervals the health marker stands over — see `in_force`."""
        return self.in_force or self.intervals


def resolve_case(row, lifts, now, shared_window=None, recurring=None):
    """A Case for one row, or None if it isn't an event at all.

    `shared_window` is the recurring window this row's *event* reported, used
    when this particular notice reported none of its own — see event_windows.
    `recurring` is whether the event announces a repeating window by either
    signal (see recurring_events); it decides severity, while shared_window
    decides the intervals. Left None, it falls back to this row's own fields plus
    shared_window, which is enough for a single-notice caller but is *not* the
    event-level signal: an event whose every claimed window is unreadable has no
    window to share, so a pin of it that claimed nothing would classify on its
    own title. Pass `key in recurring_events(...)`, as every corpus caller does.

    The interval rules and their rationale are in
    notes/statuspage-methodology.md; this is the code they describe.
    """
    # Recurrence is a property of the event, not the notice: the pin carrying the
    # completion update reports no window, and classifying it on its own field
    # would leave one outage pin inside a restriction event, whose interval the
    # per-reference union would then charge in full.
    if recurring is None:
        recurring = (
            shared_window is not None or row["end_recurrence"] == RECURRING or describes_recurrence(row["description"])
        )
    sev = classify(row, recurring)
    start = publication(row)
    if sev is None or start is None or row["county"] not in COUNTY_POP:
        return None
    cap = timedelta(days=CAP_DAYS)

    notice_to_end = measured_span(row)
    has_end = notice_to_end is not None
    # a paired boil-notice lift is an observed end too; set below
    observed_end = has_end and row["end_source"] in OBSERVED_END_SOURCES
    rec = "none"
    untimed = False
    in_force = ()  # empty: the charged intervals are the in-force ones
    back = None
    capped = False
    open_now = is_open(row, now)
    closed_by = None  # when a lift closed it, for closed_on

    if row["work_category"] == "boil_notice_issued":
        # This class never ends itself; boil_notice_fate owns the whole decision.
        outcome, fate = boil_notice_fate(row, lifts, now)
        # a lift is a real, observed event, not a schedule
        has_end = outcome == "paired"
        observed_end = has_end
        open_now = open_now and not has_end
        if fate is None:
            # closed with no lift: token footprint, as for any no-signal case
            end = start + timedelta(seconds=1)
        else:
            in_force, end = fate
            if has_end:
                closed_by = in_force[-1][1]
    elif not has_end:
        # A do-not-consume notice cannot state its own end either, so pairing a
        # lift is strictly more information than running to the cap.
        #
        # `already_over` gates the pairing and the accrual below it alike, which
        # is why it is read once here rather than inside the second branch only.
        # A notice whose own text reported an end before it was even published
        # did not then run on until some later lift, so pairing it to one would
        # fabricate precisely the downtime ended_by_publication exists to refuse.
        # The lift is still a real lift; it just ends a notice already over.
        already_over = ended_by_publication(row)
        pairing = None if already_over else lift_pairing(row, lifts, start)
        if pairing is not None:
            # a lift is a real, observed end, not a schedule
            in_force, end = pairing
            has_end = observed_end = True
            open_now = False
            closed_by = in_force[-1][1]
        elif open_now and start < now and not already_over:
            # ongoing with no inferred end: runs from start until now, capped
            end = charged_end(now, start)
            capped = now > end
        else:
            # Closed with no usable end signal, or already over per the notice's
            # own text: a token that keeps its publication day on the bars. The
            # typical span charged here until 2026-10-06 was a person-hours
            # instrument (notes/statuspage-methodology.md).
            untimed = True
            end = start + timedelta(seconds=1)
    else:
        # The span was measured from the start build.py pinned at first inference;
        # start_date may have been re-stamped since, and adding the span to the
        # new one charges hours past the notice's own end (21 cases, 2026-09-24).
        # The pinned start is the publication for everything that reads one.
        if row["end_input_start_date"]:
            start = parse_dt(row["end_input_start_date"])
        capped = timedelta(seconds=notice_to_end) > cap
        end = start + min(timedelta(seconds=notice_to_end), cap)
        # Recurrence lives strictly under has_end, which keeps it away from the
        # branches above: a boil notice's end is a paired lift and never its own
        # text, and the no-signal branches own the 532 cases whose span build.py
        # nulled because the notice was published after its own works window.
        windows, rec = recurring_intervals(row, start, end, shared_window)
        if windows:
            return Case(
                row=row,
                sev=sev,
                ref=case_ref(row),
                start=start,
                intervals=windows,
                has_end=has_end,
                observed_end=observed_end,
                rec=rec,
                is_open=open_now,
                closed=None if open_now else closed_on(row, now, start),
                ahead=open_now and windows[0][0] > now,
                capped=capped,
            )
        if open_now and not observed_end and row["end_local_date"]:
            back = row["end_local_date"] + (f"T{row['end_local_time']}" if row["end_local_time"] else "")

    # Owner's rule: a standing notice warns until the feed lifts it, however old
    if open_now and row["work_category"] in LIFT_OF:
        in_force = [(start, max(now, start))]

    return Case(
        row=row,
        sev=sev,
        ref=case_ref(row),
        start=start,
        intervals=[(start, end)],
        has_end=has_end,
        observed_end=observed_end,
        rec=rec,
        untimed=untimed,
        completed_untimed=untimed and not open_now and observed_end_utc(row) is not None,
        in_force=tuple(in_force),
        is_open=open_now,
        closed=None if open_now else closed_on(row, now, start, closed_by),
        ahead=open_now and start > now,
        back=back,
        capped=capped,
    )


class Region:
    """Interval accounting for one grouping of cases: a county, or an area in one,
    which holds the pins placed there."""

    def __init__(self):
        self.sev_iv = defaultdict(list)
        self.iv = defaultdict(lambda: defaultdict(list))
        # both are OR'd across an event's pins, which is what the monthly median
        # wants (does this event carry *an* end signal at all?) but not what a
        # per-event badge wants: DON00115765 has 18 pins of which 1 reported a
        # completion, and the OR would call the whole thing observed. The top ten
        # prints a pin count instead; see event_meta in build_site.
        self.has_end = defaultdict(lambda: defaultdict(bool))
        self.observed_end = defaultdict(lambda: defaultdict(bool))
        # OR'd the same way, and read only for the published `no_end_n` and `completed_untimed_n`
        self.untimed = defaultdict(lambda: defaultdict(bool))
        self.completed_untimed = defaultdict(lambda: defaultdict(bool))
        # ref -> the intervals its knocking pins were *in force* over, which is
        # the charged interval for all but a lift paired past the cap. Kept apart
        # from `iv` so the marker is not silently bounded by the cap, which says
        # how far a notice may run, not how long a warning stood.
        self.knock_iv = defaultdict(list)
        self.open_now = {}  # ref -> case (dedups multi-pin events)
        self.unstated = set()  # refs with an open pin that states no end
        self.resolved = {}  # ref -> case, for cases observed to close

    def add(self, case, key=None):
        # a zone keys by (county, ref): 15 refs are published in two counties
        sev, ref = case.sev, case.ref if key is None else key
        self.sev_iv[sev].extend(case.intervals)
        self.iv[sev][ref].extend(case.intervals)
        self.has_end[sev][ref] |= case.has_end
        self.observed_end[sev][ref] |= case.observed_end
        self.untimed[sev][ref] |= case.untimed
        self.completed_untimed[sev][ref] |= case.completed_untimed
        if knocks_grade(case.row):
            self.knock_iv[ref].extend(case.marker_intervals)
        row = case.row
        if case.is_open:
            entry = self.open_now.setdefault(
                ref,
                {
                    "ref": case.ref,
                    "sev": sev,
                    "title": row["title"],
                    "loc": row["location"] or "",
                    "since": local_date(case.start),
                }
                | ({"ahead": 1} if case.ahead else {})
                | ({"url": url} if (url := notice_url(case.ref)) else {}),
            )
            if not case.ahead:
                entry.pop("ahead", None)
            # the latest end its open pins state, and none if any open pin states none
            if not case.back or ref in self.unstated:
                self.unstated.add(ref)
                entry.pop("back", None)
            elif back_key(case.back) > back_key(entry.get("back", "")):
                entry["back"] = case.back
        elif case.closed:
            held = self.resolved.get(ref)
            # the earliest close across the event's pins, as event_meta takes it
            if held is None or case.closed < held["closed"]:
                self.resolved[ref] = {
                    "sev": sev,
                    "title": row["title"],
                    "loc": row["location"] or "",
                    "since": local_date(case.start),
                    "closed": case.closed,
                }

    def merged(self):
        return {sev: merge(self.sev_iv[sev]) for sev in SEV_ORDER}

    def events(self):
        return {sev: {ref: merge(iv) for ref, iv in self.iv[sev].items()} for sev in SEV_ORDER}

    def knock_events(self):
        return {ref: merge(iv) for ref, iv in self.knock_iv.items()}


def seen_span(lo, hi, seen):
    """The part of [lo, hi) the site has seen: not before collection began, and
    not after the feed was last read."""
    return max(lo, COLLECTION_START), min(hi, seen)


def seen_whole(lo, hi, seen):
    return seen_span(lo, hi, seen) == (lo, hi)


def count_notices(first_pubs, lo, hi, seen):
    eff_lo, eff_hi = seen_span(lo, hi, seen)
    return sum(1 for pub in first_pubs if eff_lo <= pub < eff_hi)


def supply_figures(pubs, km, lo, hi, seen, *, graded=True):
    """The supply notices in [lo, hi), how many were planned, their rate per
    100 km of main and the letter on the published figure; a span the site saw
    only in part carries its counts so far alone. `pubs` is [(first
    publication, planned)] of the events that are not quality notices."""
    whole = seen_whole(lo, hi, seen)
    eff_lo, eff_hi = seen_span(lo, hi, seen)
    inside = [planned for pub, planned in pubs if eff_lo <= pub < eff_hi]
    rate = round(100.0 * len(inside) / km, 2) if whole else None
    figures = {"supply_notices": len(inside), "planned": sum(inside), "supply_per_100km": rate}
    if graded:
        figures["supply_grade"] = count_grade(rate) if whole else None
    return figures


def completion_spans(region, outage, first_pubs, lo, hi):
    """Notice-to-end hours of a region's outage events first published in [lo, hi):
    observed and scheduled hours, how many never reported an end, and how many
    reported one but have no start to measure it from.

    Two tiers, never pooled into the headline: an observed completion says how
    long works took; a scheduled end only says what was announced. An event that
    never reported an end is counted, so the exclusion is visible rather than a
    silence. Events still open with no signal stay out of every figure here.
    `outage` is the region's merged outage events, keyed as `first_pubs` is.
    """
    observed, scheduled, no_end_n, completed_untimed_n = {}, [], 0, 0
    for key, intervals in outage.items():
        # an empty interval list would not raise here, it would quietly
        # contribute a 0.0 and drag the published median toward zero
        if not intervals:
            continue
        # publication, not iv[0][0]: the median is over events that started in
        # the span, wherever their intervals fall
        if not lo <= first_pubs[key] < hi:
            continue
        if not region.has_end["outage"][key]:
            if region.completed_untimed["outage"][key]:
                completed_untimed_n += 1
            else:
                no_end_n += region.untimed["outage"][key]
            continue
        # covered hours, not elapsed span: for a recurring event these differ,
        # and what the works took is the honest reading
        hours = sum((e - s).total_seconds() for s, e in intervals) / 3600
        if region.observed_end["outage"][key]:
            observed[key] = hours
        else:
            scheduled.append(hours)
    return EndFigures(observed, scheduled, no_end_n, completed_untimed_n)


def back_key(back):
    """A stated end as a sortable wall-clock string; a date alone means the end of that day."""
    return back if "T" in back or not back else back + "T24:00"


def region_month(region, month_key, now):
    """Counts for one region in one month: events active in it by class, and the
    health notices in force. Shared by counties and areas; the day bars, the
    outage count and the completion median are county only - see build_site.
    """
    lo, hi = month_bounds(month_key)
    # nothing is active beyond "now" (future scheduled works have not started)
    # nor before collection began
    eff_hi, eff_lo = min(hi, now), max(lo, COLLECTION_START)
    events = region.events()
    counts = {sev: sum(1 for iv in events[sev].values() if overlaps(iv, eff_lo, eff_hi)) for sev in SEV_ORDER}

    # Health-relevant quality notices — boil water, do not drink, do not consume
    # — published beside the grade rather than inside it. Counted over the months
    # each notice was *in force*, not the months it charged: a lift paired past
    # CAP_DAYS caps what its notice charges, and reading the marker off that
    # interval dropped the warning from months the lift itself proves the notice
    # was standing. See Region.knock_iv.
    knock = region.knock_events()
    health_n = sum(1 for iv in knock.values() if overlaps(iv, eff_lo, eff_hi))
    # How many of those are standing *right now*. A right-now snapshot on a
    # per-month figure, like `open_now` on the county: the same value on every
    # month, and only the month the snapshot belongs to may read it. It exists
    # because health_n alone cannot separate "a notice is in force" from "a
    # notice was in force at some point this month" — and the front end was
    # saying "the water may not be safe to drink" for the second.
    # inclusive of `e`: an ongoing notice accrues to exactly `now` (see
    # resolve_case), so a half-open test reports the live ones as not standing
    health_now = sum(1 for iv in knock.values() if any(s <= now <= e for s, e in iv))
    return {"events": counts, "health_n": health_n, "health_now": health_now}


RESOLVED_SHOWN = 20


def resolved_by_month(region, shown=None):
    """{ym: {"n": count, "cases": [...]}} of events that closed that month.

    Keyed on `closed_on`, so coverage is partial by construction: a case with no
    reported completion needs `closed_at`, which is NULL for every case that
    closed before schema v2 and for one opened and closed inside one build gap.
    The site says so rather than presenting these as a complete record.

    `shown` caps the listed cases (newest first) while `n` stays the true count —
    the full lists are a third of the page payload and a reader wants the recent
    handful, not 200 titles.
    """
    by_month = defaultdict(list)
    for ref, event in region.resolved.items():
        # an event with a pin still open is open, whatever its siblings say; a
        # close before collection began (a standing notice capped years ago) is
        # in no month the site shows
        if ref not in region.open_now and event["closed"] >= local_date(COLLECTION_START):
            by_month[event["closed"][:7]].append(event)
    out = {}
    for month_key, events in by_month.items():
        events.sort(key=lambda e: e["closed"], reverse=True)
        out[month_key] = {"n": len(events), "cases": events[:shown] if shown else events}
    return out


TOP_EVENTS_SHOWN = 10


def top_events(longest, event_meta, towns, area_of, shown=TOP_EVENTS_SHOWN):
    """The longest supply disruptions nationally among one month's outage notices.

    `longest` is [(hours, county, ref)], the events the month's published median
    is taken over: outage notices first published in the month whose end was
    observed, at the covered hours that median reads. So the ten are the tail of
    the distribution the headline summarises, and no figure here is one the
    median does not already rest on. Why this ranking and not another is in
    notes/statuspage-methodology.md ("The estimate is removed").

    Keyed by (county, ref), not ref: 15 reference numbers span two counties and
    each half is its own notice in its own county's count.
    """
    ranked = sorted(longest, key=lambda e: (-e[0], event_meta[e[1:]]["first_pub"], e[1:]))[:shown]
    rows = []
    for hours, county, ref in ranked:
        meta = event_meta[(county, ref)]
        row = {
            "ref": ref,
            "county": county,
            "title": meta["title"],
            "hours": round(hours, 1),
            "start": meta["start"],
            "pins": meta["pins"],
            "confirmed": meta["confirmed"],
            "scheduled": meta["scheduled"],
        }
        # the badge counts these as reported, as it does in the county's list
        if meta["completed_untimed"]:
            row["completed_untimed"] = row[OLD_COMPLETED_UNTIMED_KEY] = meta["completed_untimed"]
        # an outage pin was cut at the cap, so the hours are a floor
        if meta["capped"]:
            row["capped"] = 1
        if towns is not None and (county, ref) in area_of:
            # the same name the county's open list uses: one event, one area
            row["area"] = towns.label(area_of[(county, ref)])
        rows.append(row)
    return rows


def town_months(region, months, now):
    """Per-month counts for one area, only for the months it has activity in.

    Every field that is zero, absent or implied is left out, and the reader fills
    the gaps. These are the bulk of the page — a few thousand area-months against
    26 counties — and most of them are one disruption and three zeroes, so
    spelling out the zeroes cost a quarter of the whole payload.
    """
    resolved = resolved_by_month(region)
    out = {}
    for month_key in months:
        counts = {sev: n for sev, n in region_month(region, month_key, now)["events"].items() if n}
        if not counts:
            continue
        month = {"events": counts}
        if resolved.get(month_key):
            month["resolved_n"] = resolved[month_key]["n"]
        out[month_key] = month
    return out


def county_town_data(regions, towns, county, months, now):
    """The drill-down for one county: every named area with a case that month.

    No letter grade: a letter needs a length of main, which Uisce Éireann
    publishes by supply zone, not by town.
    """
    if towns is None:
        return {}
    out = {}
    for code, region in regions.items():
        by_month = town_months(region, months, now)
        if not by_month:
            continue
        # no open-case list here: each one is already in the county's, tagged with
        # its area, and holding both copies cost 80 KB to say the same thing twice
        area = {"name": towns.label(code), "months": by_month}
        # Present exactly when the area has a page, so it is the flag as well as
        # the value. ui.js's slug() is deliberately not this one - it would send
        # 17 of these places to a URL that does not exist - so the app is told
        # rather than left to work it out.
        if area_has_page(code):
            area["slug"] = statusui.slug(area["name"])
        if code != UNPLACED:
            area["pop"] = towns.pop[code]
        else:
            area["unplaced"] = True
        out[code] = area
    return out


def event_record(ref, meta, intervals, now):
    """One published event as the per-area history renders it.

    Every field that is zero, absent or implied is left out, the same discipline
    town_months applies and for the same reason — this is the bulk of what the
    history ships, and most events are one disruption and six defaults.

    Three of the omissions are not thrift but honesty:

    `hours` is dropped entirely for an event that is closed and never reported an
    end. Those carry resolve_case's token one-second footprint, so publishing the
    number would print "0.0h" for 801 events as a measurement. The page says no
    end was ever reported instead.

    `hours` is what has elapsed by `now` on the pins that measured something,
    never a token nor time still ahead. An open event with nothing
    elapsed yet carries `ahead` instead, which the pages read as "not started".

    `span_h` appears only when a recurring window makes it differ from `hours`.
    Covered time is what the works took; elapsed time is what the notice spanned,
    and 18 nights of nine hours is not 16 days of outage. Publishing only the
    span would restate the bug notes/statuspage-methodology.md records.

    `from` and `end` are the first and last charged days, present when they
    differ from `start`, so a day in the county's bar finds every event that
    coloured it, hours or none.
    """
    merged = merge(intervals)
    record = {
        "ref": ref,
        "title": meta["title"],
        "sev": meta["sev"],
        # earliest publication across the event's pins, not the first pin's own
        # date: rows arrive in id order, not start_date order
        "start": local_date(meta["first_pub"]),
        "pins": meta["pins"],
    }
    counted = [(s, min(e, now)) for s, e in merge(meta["measured"]) if s < now]
    if meta["open"] and not any(s < now for s, _ in merged):
        record["ahead"] = 1
    # a standing health notice says "open since"; years of it in hours say nothing
    standing = meta["open"] and meta["health"]
    if counted and not standing and (meta["open"] or meta["confirmed"] or meta["scheduled"]):
        hours = sum((e - s).total_seconds() for s, e in counted) / 3600
        record["hours"] = round(hours, 1)
        span = (counted[-1][1] - counted[0][0]).total_seconds() / 3600
        if span - hours > 0.1:
            record["span_h"] = round(span, 1)
    if merged:
        # a repeating window can first open after the notice went up
        first = local_date(merged[0][0])
        if first != record["start"]:
            record["from"] = first
        end = local_date(merged[-1][1] - timedelta(seconds=1))
        if end != record["start"]:
            record["end"] = end
    for field in ("confirmed", "scheduled", "completed_untimed"):
        if meta[field]:
            record[field] = meta[field]
    if meta["completed_untimed"]:
        record[OLD_COMPLETED_UNTIMED_KEY] = meta["completed_untimed"]
    if meta["open"]:
        record["open"] = 1
        # water.ie shows a notice only while it is live
        if url := notice_url(ref):
            record["url"] = url
    if meta["closed"] and not meta["open"]:
        record["closed"] = meta["closed"]
    if meta["loc"]:
        # the vernacular name the settlement it was homed to does not carry:
        # "Sefton Green" inside Dún Laoghaire. Too fragmented to group on (see
        # notes/statuspage-methodology.md), exactly right to print.
        record["loc"] = meta["loc"]
    if meta["health"]:
        record["health"] = 1
    return record


def area_history(event_meta, event_iv, event_codes, towns, now):
    """{county: {code: {"name": ..., "events": [...]}}}, newest event first.

    A regrouping of what build_site already holds rather than new geography.

    An event is listed under **every** area its pins were homed to, not only the
    one area_of names it after. The two answer different questions and the county
    breakdown already takes this position: it homes each pin individually, so a
    burst published as pins in Naas and in Sallins puts a count on both rows.
    Listing it only under the area it is named after left
    220 of the county tables' 1,830 areas with no history at all, and their pages
    said "no notice has ever been published here" directly underneath the row
    that had just counted one. 764 events are multi-area; the duplication costs
    6 KB gzipped across every shard and is what makes the two pages agree.

    So this is deliberately not a partition. `areas` on the record says how many
    histories an event appears in, because a reader who meets the same burst
    twice would otherwise reasonably conclude the site is double-counting.

    area_of is untouched and still names an event once, for the county's open
    list and the national top ten — what changed is where an event is *listed*,
    not what it is called.

    Keyed (county, ref) throughout, so the 16 reference numbers published in two
    counties appear in both, each its own notice in its own county's count.
    That is the same "two rows is the honest rendering" decision top_events
    documents, not a duplicate.

    `name` is carried per area even though the county payload already has one,
    because it does not always: an area whose every event is still in the future
    has no month rows, so county_town_data drops it and the page would have no
    name to print.
    """
    out = defaultdict(dict)
    for key, codes in event_codes.items():
        county, ref = key
        # built once and shared by reference across the areas it is listed in:
        # event_record merges intervals, and the record is
        # the same event whichever page it appears on
        record = event_record(ref, event_meta[key], event_iv[key], now)
        if len(codes) > 1:
            record["areas"] = len(codes)
        for code in codes:
            # name, pop and slug ride here because the area view has nothing
            # else to read them from: the county breakdown is its own shard
            area = out[county].setdefault(
                code,
                {
                    "name": towns.label(code),
                    "pop": towns.pop[code] or None,
                    "events": [],
                },
            )
            if area_has_page(code):
                area["slug"] = statusui.slug(area["name"])
            area["events"].append(record)
    for areas in out.values():
        for area in areas.values():
            # newest first, ref breaking ties so a rebuild is reproducible —
            # the rule event_windows uses for the same reason
            area["events"].sort(key=lambda e: (e["start"], e["ref"]), reverse=True)
    return dict(out)


def area_index(history, towns):
    """[(county, [(code, name, pop, n_notices), ...]), ...] for the directory page.

    Counties A-Z, areas A-Z within them. Reads the finished history, so the
    notice count is len(events) — true by construction rather than re-derived,
    and free, since the shards already exist by the time this runs.

    Deliberately not summed from the county payload's month rows: an event
    spanning a month boundary is counted in both months there, so adding them up
    would overstate every area that has ever had one.
    """
    out = []
    for county in sorted(history):
        areas = [
            (code, area["name"], towns.pop[code] if code != UNPLACED else None, len(area["events"]))
            for code, area in history[county].items()
        ]
        # by name, code breaking ties so a rebuild is reproducible
        out.append((county, sorted(areas, key=lambda a: (a[1], a[0]))))
    return out


def _area_items(county, areas, prefix=""):
    """The <li> rows for one county's areas, shared by the directory and c/*.html.

    `prefix` is prepended to the link target because the county pages sit one
    directory down; everything else about a row is identical on both pages, and
    the two drifting apart is exactly the bug a reader would report as "the
    directory says three notices and the county page says four".
    """
    items = []
    for code, name, pop, count in areas:
        href = _area_href(county, code, name, prefix)
        # The units ride on every row rather than in a column heading: the
        # heading scrolls away after the first county, and two bare
        # right-aligned integers are read in the wrong order by most people
        # (the bigger one looks like the count). ~15 KB for a page that
        # explains itself wherever you land in it, and in search results.
        items.append(
            f"<li{' class="unplaced"' if pop is None else ''}>"
            f'<a href="{href}">{html.escape(name)}</a>'
            f'<span class="fill"></span>'
            f'<span class="n">{count} notice{"" if count == 1 else "s"}</span>'
            f'<span class="p">{"" if pop is None else f"{pop:,} people"}</span></li>'
        )
    return "".join(items)


def _area_href(county, code, name, prefix=""):
    """The area's page when it has one, the hash route when it does not: an ED is
    only ever reachable inside the app."""
    if area_has_page(code):
        return f"{prefix}{area_path(county, name)}"
    return f"{prefix}index.html#area/{quote(county, safe='')}/{quote(code, safe='')}"


def _area_index_html(index):
    """The directory's body: a jump nav and one section per county."""
    nav = " · ".join(f'<a href="#c-{county_slug(c)}">{html.escape(c)}</a>' for c, _ in index)
    sections = []
    for county, areas in index:
        # The crawlable link into c/*.html. A sitemap alone is a weak discovery
        # signal — an internal link from an already-indexed page is the strong
        # one, and this page is where a county's name is already the heading.
        # data-county carries the bare name for the search: the heading itself
        # now also holds the count and the county-page link, and matching on all
        # of that would make "page" select every county in the country
        sections.append(
            f'<section id="c-{county_slug(county)}" data-county="{html.escape(county)}" '
            f'style="--n:{len(areas)};--r:{(len(areas) + 1) // 2}">'
            f"<h2>Co. {html.escape(county)} <span>· {len(areas)} areas · "
            f'<a href="c/{county_slug(county)}.html">county page</a></span></h2>'
            f'<ul class="areas">{_area_items(county, areas)}</ul></section>'
        )
    return f"<nav>{nav}</nav>\n{''.join(sections)}"


def area_has_page(code):
    """Whether an area names a place a reader could search for.

    Three kinds of code never do. An Electoral Division is the countryside
    around somewhere rather than a place - all 2,808 are named "Around ...", and
    1,193 of them have a notice; publishing that many near-identical pages is
    what a search engine demotes as scaled thin content, and nobody searches the
    name. A city's "-rest" code is the remainder of its Local Electoral Areas,
    named "Elsewhere in Cork city". UNPLACED is a pin that could not be homed at
    all. What is left is 697 CSO settlements and 42 city LEAs.

    Deliberately not gated on a notice count as well. A floor would make a URL
    appear the day an area's second notice arrives, and a permalink that comes
    and goes is worse than a short one - the 122 pages currently holding a
    single notice still answer "was the water off in Abbeydorney" for a real
    place with a real population.
    """
    return code != UNPLACED and not code.startswith("ed:") and not code.endswith("-rest")


def area_path(county, name):
    """`a/<county>/<area>.html` for an area with a page.

    Nested under the county because an area name is not unique nationally, and
    keyed on the name rather than the code because a code is not a filename - 31
    contain a slash and most contain colons, which is what kept the history
    shards per county. The county-and-name pair is unique over every area in the
    CSO file, asserted in the tests rather than assumed.

    `statusui.slug` rather than the `slug` in ui.js: the two are deliberately
    unpaired, and the JS one leaves a fada as a dash - it would send 17 of these
    places to a URL that does not exist. The app is given the slug in the
    payload for that reason.
    """
    return f"{AREA_DIR}/{county_slug(county)}/{statusui.slug(name)}.html"


def county_slug(county):
    """The history shard filename for a county.

    Every key of COUNTY_POP is one ASCII word, so lowercasing is total and
    injective — asserted in the tests rather than trusted, because a future
    county spelled with a space or a fada would silently collide or produce a
    filename the loader cannot request.
    """
    return county.lower()


def zone_path(name):
    """`z/<slug>.html`; the 688 names slug uniquely, asserted in the tests."""
    return f"{ZONE_DIR}/{statusui.slug(name)}.html"


SPOT_KM = 0.2


def km_apart(here, there):
    """Kilometres between two (lat, lon) pins, flat-earth: exact enough at 200 m."""
    km_per_lon_degree = 111.0 * math.cos(math.radians(here[0]))
    return math.hypot((here[0] - there[0]) * 111.0, (here[1] - there[1]) * km_per_lon_degree)


def repeat_spots(pins):
    """[(centre, coords, keys)] for every place with two or more notices within
    SPOT_KM of one of its pins, most notices first. `pins` is [((lat, lon), key)].

    Greedy on a centre rather than chained pin to pin, so a town with a notice
    every 150 m is not one spot.
    """
    at = defaultdict(set)
    for coord, key in pins:
        at[coord].add(key)
    coords = sorted(at)
    near = {coord: [d for d in coords if km_apart(coord, d) <= SPOT_KM] for coord in coords}
    left, spots = set(coords), []
    while True:
        centre, keys = None, set()
        for coord in coords:
            if coord in left:
                around = set().union(*(at[d] for d in near[coord] if d in left))
                if len(around) > len(keys):
                    centre, keys = coord, around
        if len(keys) < 2:
            return spots
        taken = [d for d in near[centre] if d in left]
        spots.append((centre, taken, keys))
        left -= set(taken)


def zone_data(zone_rows, regions, zone_keys, spot_pins, event_meta, event_iv, towns, now, seen):
    """{code: zone} for every zone in the mains table, with notices or none: what
    z/<slug>.html prints. Outage notices, the median and the spots read the span
    since collection began; the notice list is every event with a pin inside.
    """
    n_zones = Counter(key for keys in zone_keys.values() for key in keys)
    out = {}
    for row in zone_rows:
        code = row["code"]
        region = regions.get(code) or Region()
        by_class = region.events()
        outage = by_class["outage"]
        first_pubs = {key: event_meta[key]["first_pub"] for key in outage}
        # every event with a pin inside that is not a quality notice, as the county counts
        supply = [
            key
            for key in {key for sev in BAR_SEVS for key in by_class[sev]}
            if COLLECTION_START <= event_meta[key]["first_pub"] < seen
        ]
        observed = completion_spans(region, outage, first_pubs, COLLECTION_START, seen).observed
        knock = region.knock_events()
        pins = [pin for pin in spot_pins.get(code, ()) if COLLECTION_START <= event_meta[pin[1]]["first_pub"] < seen]
        locs_at = defaultdict(Counter)
        for coord, _key, loc in sorted(pins):
            if loc:
                locs_at[coord][loc] += 1
        spots = []
        for (lat, lon), coords, keys in repeat_spots([(c, key) for c, key, _ in pins]):
            pubs = sorted(event_meta[key]["first_pub"] for key in keys)
            area = towns.nearest(lat, lon)
            # the pins' own location text: a multi-pin event's first one can be miles off
            locs = sum((locs_at[c] for c in coords), Counter())
            spots.append(
                {
                    "area": area,
                    "name": towns.label(area) if area else None,
                    "loc": locs.most_common(1)[0][0] if locs else "",
                    "n": len(keys),
                    "first": f"{pubs[0]:%Y-%m-%d}",
                    "last": f"{pubs[-1]:%Y-%m-%d}",
                }
            )
        spots.sort(key=lambda sp: (sp["n"], sp["last"]), reverse=True)
        events = []
        for key in zone_keys.get(code, ()):
            record = event_record(key[1], event_meta[key], event_iv[key], now)
            if n_zones[key] > 1:
                record["zones"] = n_zones[key]
            events.append(record)
        events.sort(key=lambda e: (e["start"], e["ref"]), reverse=True)
        name = row["name"].strip()
        out[code] = {
            "code": code,
            "name": name,
            "county": row["county"],
            "local_authority": row["local_authority"],
            "mains_km": int(row["mains_m"]) / 1000,
            "supply_n": len(supply),
            "planned_n": sum(event_meta[key]["planned"] for key in supply),
            "outage_n": count_notices(first_pubs.values(), COLLECTION_START, seen, seen),
            "median_h": round(statistics.median(observed.values()), 1) if observed else None,
            "completed_n": len(observed),
            "health_n": sum(1 for iv in knock.values() if overlaps(iv, COLLECTION_START, now)),
            "health_now": sum(1 for iv in knock.values() if any(s <= now <= e for s, e in iv)),
            "spots": spots,
            "events": events,
        }
    return out


# Kept in step with SEVLABEL in site.html by hand — the same duplication, and
# for the same reason, as the :root token block areas.html repeats.
SEV_LABEL = {
    "outage": "Outage",
    "quality": "Water quality notice",
    "degraded": "Restrictions / low pressure",
    "maintenance": "Works",
}


def county_events(areas_history):
    """Every event in one county, newest first, each appearing once.

    area_history lists an event under every area its pins were homed to and
    shares one record by reference between them, so the county's own list has to
    de-duplicate or it would print the 764 multi-area events twice over. Keyed on
    `ref`, which is unique within a county — the (county, ref) pairing that
    area_history documents is already resolved by the time we are inside one.
    """
    seen = {}
    for area in areas_history.values():
        for event in area["events"]:
            seen.setdefault(event["ref"], event)
    return sorted(seen.values(), key=lambda e: (e["start"], e["ref"]), reverse=True)


def notice_paragraphs(description):
    """The feed's notice text as plain paragraphs, its markup gone.

    The feed writes notices as HTML with <br><br> between paragraphs and <b>
    around updates; none of that is trusted on a page, so tags are stripped and
    the breaks kept. The trailing "LA01"-style code is a feed artefact, not
    something the notice said.
    """
    text = re.sub(r"<br\s*/?>|</p>", "\n", description or "", flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text)).replace("\xa0", " ")
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text)]
    paragraphs = [p for p in paragraphs if p]
    if paragraphs and re.fullmatch(r"[A-Z]{2}\d{2}", paragraphs[-1]):
        paragraphs.pop()
    return paragraphs


def _notice_text_html(description):
    paragraphs = notice_paragraphs(description)
    if not paragraphs:
        return ""
    return (
        "<details><summary>What the notice says</summary>"
        + "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
        + "</details>"
    )


def _county_open_html(cdata, today, built, text=None):
    """Notices open right now — the one thing on the page a reader may have come
    for today rather than for the record. `text` is ref -> the notice's own
    words, carried here and nowhere in the app payload: the open notices are
    the ones a reader needs the wording of, to know whether their road is in it.
    """
    if not cdata["open"]:
        return ""
    text = text or {}
    rows = "".join(
        f'<li><span class="sev sev-{html.escape(o["sev"])}">'
        f"{html.escape(SEV_LABEL[o['sev']])}</span> "
        f"<strong>{html.escape(o['title'])}</strong>"
        + (f" - {html.escape(o['loc'])}" if o["loc"] else "")
        # "from" for one still ahead of the build, as the app's openGroups says it
        + f'<span class="when">{"from" if o.get("ahead") or o["since"] > today else "since"} '
        + statusui.fmt_date(o["since"], today)
        + (f' · <a href="{o["url"]}">{html.escape(o["ref"])}</a>' if o.get("url") else "")
        + (f" · {_back_text(o['back'], built)}" if o.get("back") else "")
        + "</span>"
        + _notice_text_html(text.get(o["ref"]))
        + "</li>"
        for o in cdata["open"]
    )
    return (
        f'<section id="open"><h2>Open now <span>'
        f"· {cdata['open_total']:,} notice{'' if cdata['open_total'] == 1 else 's'}"
        f'</span></h2><ul class="notices">{rows}</ul></section>'
    )


def _back_text(back, built):
    """ "expected back by Wed 7 Oct, 18:00", the end an open notice states; one
    already past at `built` (Irish wall clock, as `back` is) was expected."""
    when = statusui.fmt_date(back[:10], built) + (f", {back[11:]}" if "T" in back else "")
    return f"{'was ' if back_key(back) < built else ''}expected back by {when}"


def _rate_text(per_100km):
    return "-" if per_100km is None else f"{per_100km:.2f}"


def _grade_cell(letter):
    """The month table's grade cell; a month the site did not see whole has none."""
    if letter is None:
        return '<td class="g g-none">-</td>'
    return f'<td class="g g-{letter}">{letter}</td>'


def _county_summary_html(county, cdata, n_areas, n_events, months):
    """The opening paragraph and the current-state line."""
    pop = cdata["pop"]
    latest = next((ym for ym in reversed(months) if cdata["months"][ym]["days_elapsed"]), None)
    parts = [
        f'<p class="sub">Every water supply notice Uisce Éireann has published for '
        f"Co. {html.escape(county)}: "
        f"{n_events:,} notice{'' if n_events == 1 else 's'} across "
        f"{n_areas:,} area{'' if n_areas == 1 else 's'}. "
        f"Population {pop:,}; {cdata['mains_km']:,} km of water main, "
        f"from Uisce Éireann's supply zones.</p>"
    ]
    if latest:
        month = cdata["months"][latest]
        last = cdata["last_30"]
        health = ""
        # health_now, not health_n: this line says "now", and a notice lifted
        # on the 3rd is not an active warning on the 25th
        if month["health_now"]:
            health = (
                f' <span class="health">{month["health_now"]} active health '
                f"notice{'' if month['health_now'] == 1 else 's'}</span>"
            )
        count = last["supply_notices"]
        counted = f"{count} supply notice{'' if count == 1 else 's'}, {last['planned']} of them planned"
        # inside collection's first 30 days the window carries its count alone
        rated = (
            f"grade <strong>{last['supply_grade']}</strong>, {counted}, "
            f"{_rate_text(last['supply_per_100km'])} per 100 km of main"
            if last["supply_grade"]
            else f"{counted}, too soon for a rate"
        )
        parts.append(
            f'<p class="now">Over the last 30 days: {rated}. This month, '
            f"{month['clear_days']} of {month['days_elapsed']} elapsed days clear of "
            f"supply disruption."
            f"{health}</p>"
        )
    return "".join(parts)


def _counted_elsewhere_html(county, elsewhere):
    """Why the month table's supply count is not the count of the notices listed:
    `elsewhere` is {"out": {county: n}, "in": {county: n}}, or nothing."""
    out, into = (elsewhere or {}).get("out"), (elsewhere or {}).get("in")
    if not out and not into:
        return ""

    def most(counts):
        name, count = max(counts.items(), key=lambda item: (item[1], item[0]))
        return html.escape(name), count

    parts = []
    if out:
        count, (name, top) = sum(out.values()), most(out)
        where = (
            f"Co. {name} and count{'s' if count == 1 else ''} toward its grade"
            if len(out) == 1
            else "another county and count toward that county's grade"
            + (f", {top} of them Co. {name}'s" if 2 * top > count else "")
        )
        parts.append(
            f"{count} of the supply notices listed on this page {'is' if count == 1 else 'are'} "
            f"pinned in a supply zone run from {where}"
        )
    if into:
        count, (name, top) = sum(into.values()), most(into)
        listed = (
            f"Co. {name}"
            if len(into) == 1
            else "other counties" + (f", {top} of them under Co. {name}," if 2 * top > count else "")
        )
        parts.append(
            f"{count} listed under {listed} count{'s' if count == 1 else ''} toward Co. {html.escape(county)}'s"
        )
    return (
        '<p class="sub">The grade counts a notice for the county its supply zone is run '
        f"from, where the zone's length of main is counted: {'; '.join(parts)}.</p>"
    )


def _county_months_html(cdata, months, note=""):
    """One row per month: the same figures the app's county view charts."""
    rows = []
    for month_key in reversed(months):
        month = cdata["months"][month_key]
        if not month["days_elapsed"]:
            continue  # a month collection never reached says nothing
        events = month["events"]
        rows.append(
            f'<tr><th scope="row">{month_key}</th>'
            f"{_grade_cell(month['supply_grade'])}"
            f"<td>{_rate_text(month['supply_per_100km'])}</td>"
            f"<td>{month['supply_notices']}</td><td>{month['planned']}</td>"
            f"<td>{month['outage_notices']}</td><td>{events['quality']}</td></tr>"
        )
    if not rows:
        return ""
    return (
        '<section id="months"><h2>Month by month</h2>'
        '<div class="scroll"><table><thead><tr>'
        '<th scope="col">Month</th><th scope="col">Grade</th>'
        '<th scope="col" title="Supply notices per 100 km of the county\'s water main; '
        'only for a month the site saw whole">Per 100 km</th>'
        '<th scope="col" title="Every notice warning of a supply disruption that starts this '
        'month, in the supply zones the county runs: outages, restrictions and works">'
        "Supply notices</th>"
        '<th scope="col" title="Supply notices announced as planned works">Planned</th>'
        '<th scope="col" title="Bursts, interruptions, unplanned repairs and reported losses '
        'under investigation listed on this page">Outages</th>'
        '<th scope="col" title="Boil water, do not drink, discolouration">Quality</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div>{note}</section>"
    )


def _area_months_html(area_months, months):
    """One row per month with a notice, from the same area-month rows the app's
    county breakdown charts. No grade: a letter needs the county's mains."""
    rows = []
    for month_key in reversed(months):
        month = area_months.get(month_key)
        if not month:
            continue
        events = month["events"]
        rows.append(
            f'<tr><th scope="row">{month_key}</th>'
            f"<td>{events.get('outage', 0)}</td><td>{events.get('quality', 0)}</td>"
            f"<td>{events.get('degraded', 0)}</td><td>{events.get('maintenance', 0)}</td></tr>"
        )
    if not rows:
        return ""
    return (
        '<section id="months"><h2>Month by month</h2>'
        '<div class="scroll"><table><thead><tr>'
        '<th scope="col">Month</th>'
        '<th scope="col" title="Bursts, interruptions, unplanned repairs and reported losses '
        'under investigation">Outages</th>'
        '<th scope="col" title="Boil water, do not drink, discolouration">Quality</th>'
        '<th scope="col" title="Restrictions and low pressure">Restricted</th>'
        '<th scope="col" title="Planned works">Works</th>'
        f"</tr></thead><tbody>{''.join(rows)}</tbody></table></div></section>"
    )


# worst first; quality never colours a bar, here as on the county's
BAR_SEVS = ("outage", "degraded", "maintenance")
# describeCell in site.html says the same words
BAR_CAPTIONS = {
    "": "no supply disruption announced",
    "outage": "outage notice",
    "degraded": "restrictions / low pressure",
    "maintenance": "works",
    "nd": "before this site started collecting",
    "future": "still to come",
}


def area_bars(events, months, today):
    """[(ym, [cell, ...])], newest first, for each month in which a notice listed
    in the area covered a day: a cell is a BAR_CAPTIONS key.

    Read off the history records by the test the county's day list applies
    (`from` to `end`), not off the area's own pins, so every coloured day is a
    notice in the list under the bar. areaBars in site.html mirrors it.
    """
    start = local_date(COLLECTION_START)
    worst = {}
    for event in events:
        if event["sev"] not in BAR_SEVS:
            continue
        day = date.fromisoformat(max(event.get("from", event["start"]), start))
        last = date.fromisoformat(min(event.get("end", event["start"]), today))
        while day <= last:
            held = worst.get(day.isoformat())
            if held is None or BAR_SEVS.index(event["sev"]) < BAR_SEVS.index(held):
                worst[day.isoformat()] = event["sev"]
            day += timedelta(days=1)
    bars = []
    for month_key in reversed(months):
        if not any(day.startswith(month_key) for day in worst):
            continue
        cells = []
        for day_index in range(calendar.monthrange(int(month_key[:4]), int(month_key[5:]))[1]):
            day = f"{month_key}-{day_index + 1:02d}"
            cells.append("future" if day > today else "nd" if day < start else worst.get(day, ""))
        bars.append((month_key, cells))
    return bars


def _area_bars_html(bars):
    if not bars:
        return ""
    rows = []
    for month_key, cells in bars:
        row = []
        for day_index, cell in enumerate(cells):
            cap = f"{statusui.fmt_day(f'{month_key}-{day_index + 1:02d}')}: {BAR_CAPTIONS[cell]}"
            cls = "future" if cell == "nd" else cell
            attr = f' class="{cls}"' if cls else ""
            row.append(f'<i{attr} data-cap="{html.escape(cap)}"></i>')
        rows.append(
            f'<div class="mbar"><span>{statusui.month_label(month_key)}</span>'
            f'<div class="bar">{"".join(row)}</div></div>'
        )
    return (
        '<section id="days"><h2>Day by day <span>· months with a notice</span></h2>'
        f'<div class="card">{"".join(rows)}'
        '<div class="daycap">A coloured day was covered by a notice listed below.</div>'
        "</div></section>"
    )


def _events_html(events, today, heading="Notice history", listed_in=None):
    """A list of notices, newest first. Shared by the county, area and zone pages.

    Uncapped on both. These pages exist to be the durable, indexable record, and
    a county's whole history costs a few hundred KB of text — cheaper than a
    document that presents itself as complete and is not.

    `listed_in` ("area" or "zone") adds the note the app's area view carries for
    the same reason: one event published as pins in several areas is listed under
    each, so meeting the same burst twice reads as double-counting unless the
    page says so. The county list de-duplicates and must not carry it.
    """
    if not events:
        return ""
    rows = []
    for event in events:
        bits = []
        started = not event.get("ahead")
        if event.get("hours") is not None:
            # "so far" on an open event: the figure is time accrued to this
            # build, not what the works took, and a bare "0h · still open" on
            # something published this morning reads as a completed nothing
            bits.append(f"{event['hours']:g}h so far" if event.get("open") else f"{event['hours']:g}h")
        if event.get("open"):
            bits.append("still open" if started else "not started yet")
        elif event.get("closed"):
            bits.append(f"closed {statusui.fmt_date(event['closed'], today)}")
        elif event.get("completed_untimed"):
            partly = event["completed_untimed"] < event["pins"]
            bits.append(
                f"{event['completed_untimed']} of {event['pins']} reported complete" if partly else "reported complete"
            )
        elif not event.get("confirmed") and not event.get("scheduled"):
            # the distinction event_record is careful about: no end was ever
            # reported, which is not the same as an end of zero hours
            bits.append("no end reported")
        meta = " · ".join(bits)
        rows.append(
            f'<li><span class="sev sev-{html.escape(event["sev"])}">'
            f"{html.escape(SEV_LABEL[event['sev']])}</span> "
            f"<strong>{html.escape(event['title'])}</strong>"
            + (f" - {html.escape(event['loc'])}" if event.get("loc") else "")
            + f'<span class="when">{statusui.fmt_date(event["start"], today)}'
            + (f" · {meta}" if meta else "")
            + "</span>"
            + (
                f'<span class="also">Also published in '
                f"{listed_count - 1} other {listed_in}"
                f"{'' if listed_count == 2 else 's'}, and listed in each"
                "</span>"
                if listed_in and (listed_count := event.get(f"{listed_in}s"))
                else ""
            )
            + "</li>"
        )
    return (
        f'<section id="notices"><h2>{html.escape(heading)} '
        f"<span>· {len(events):,} notice{'' if len(events) == 1 else 's'}</span></h2>"
        f'<ul class="notices">{"".join(rows)}</ul></section>'
    )


def _area_zones_html(zones):
    """Where a reader goes from the place to the Water Supply Zone its pins fall in."""
    if not zones:
        return ""
    links = ", ".join(f'<a href="../../{html.escape(path)}">{html.escape(name)}</a>' for name, path in zones)
    return (
        f'<p class="what">Notices here are pinned in the supply {"zone" if len(zones) == 1 else "zones"} {links}.</p>'
    )


def area_page_html(county, name, pop, events, today, area_months=None, months=(), zones=()):
    """The whole body of a/<county>/<area>.html.

    Server-rendered in full and carrying no data.js, for the same reason the
    county pages are: the hash route it replaces is not a URL a reader can keep
    or a search engine can index.

    The list is the same one the app's area view shows, uncapped, so the page
    and the view are the same content - which is why the app links to it as a
    permanent link rather than by naming what is on it.
    """
    # the county route, the same one county_page_html links to: the area route
    # needs the code as a second segment, and a bare `#area/<county>` matches
    # neither of the app's two patterns
    app = f"../../index.html#county/{quote(county, safe='')}"
    return (
        f'<a class="back" href="../../{COUNTY_DIR}/{county_slug(county)}.html">'
        f"← Co. {html.escape(county)}</a>"
        f'<div class="chead"><h1>{html.escape(name)}</h1></div>'
        f'<div class="sub">'
        f"{f'{pop:,} people · Census 2022 · ' if pop is not None else ''}"
        f"Co.&nbsp;{html.escape(county)}</div>"
        f"{_area_zones_html(zones)}"
        f"{_area_bars_html(area_bars(events, months, today))}"
        f"{_area_months_html(area_months or {}, months)}"
        f"{_events_html(events, today, 'Every notice published here', listed_in='area')}"
        f'<section id="more"><h2>Elsewhere</h2><p class="links">'
        f'<a href="../../{COUNTY_DIR}/{county_slug(county)}.html">'
        f"Co. {html.escape(county)}\u2019s whole record</a> · "
        f'<a href="{app}">Co.&nbsp;{html.escape(county)}\u2019s interactive view</a>'
        f"</p></section>"
    )


def county_page_html(
    county,
    cdata,
    areas,
    events,
    months,
    all_counties,
    today,
    built,
    text=None,
    elsewhere=None,
):
    """The whole body of c/<slug>.html.

    Server-rendered in full and carrying no data.js: the point of these pages is
    to be readable and indexable without executing anything, which the hash
    routes in site.html can never be. The interactive month chart stays one link
    away rather than being reproduced here.
    """
    nav = " · ".join(
        f'<a href="{county_slug(c)}.html">{html.escape(c)}</a>' if c != county else f"<strong>{html.escape(c)}</strong>"
        for c in all_counties
    )
    app = f"../index.html#county/{quote(county, safe='')}"
    return (
        f"<header><h1>Co. {html.escape(county)} water supply disruptions</h1>"
        f"{_county_summary_html(county, cdata, len(areas), len(events), months)}"
        f'<p class="app"><a href="{app}">Open the interactive view for '
        f"Co. {html.escape(county)}</a> - daily bars, month switching and the "
        f"area drill-down.</p></header>"
        f"<nav>{nav}</nav>"
        f"{_county_open_html(cdata, today, built, text)}"
        f"{_county_months_html(cdata, months, _counted_elsewhere_html(county, elsewhere))}"
        f"{_events_html(events, today)}"
        f'<section id="areas"><h2>Areas with a notice '
        f"<span>· {len(areas):,} area{'' if len(areas) == 1 else 's'}</span></h2>"
        f'<ul class="areas">{_area_items(county, areas, "../")}</ul></section>'
    )


def _since():
    start = COLLECTION_START.astimezone(DUBLIN)
    return f"{start.day} {start:%B %Y}"


def _mains_text(km):
    """ "22 m", "4.3 km", "172 km": a zone's main can be a few metres long."""
    if km < 1:
        return f"{km * 1000:,.0f}&nbsp;m"
    return f"{km:,.1f}&nbsp;km" if km < 10 else f"{km:,.0f}&nbsp;km"


def _plural(count, word):
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _zone_summary_html(zone):
    """The zone's record since collection began, then its health marker."""
    outages, completed, supply = zone["outage_n"], zone["completed_n"], zone["supply_n"]
    if not supply:
        record = f"No supply notice since {_since()}."
    else:
        counted = (
            f"Since {_since()}: <strong>{_plural(supply, 'supply notice')}</strong>, "
            f"{zone['planned_n']:,} of them planned"
        )
        if not outages:
            record = f"{counted}; no outage notice among them."
        else:
            fix = (
                f", typical time to &ldquo;works complete&rdquo; "
                f"<strong>{zone['median_h']:g}h</strong> from the {completed:,} that reported it"
                if completed
                else ", none of which has reported its works complete yet"
            )
            record = f"{counted}; <strong>{_plural(outages, 'outage notice')}</strong>{fix}."
    health = ""
    if zone["health_now"]:
        active = _plural(zone["health_now"], "active health notice")
        health = f' <span class="health">{active}</span>'
    elif zone["health_n"]:
        health = f" {_plural(zone['health_n'], 'health notice')} since then, none in force now."
    return f'<p class="now">{record}{health}</p>'


def _zone_spots_html(spots, area_href, today):
    """Places in the zone with two or more outage notices within SPOT_KM."""
    if not spots:
        return ""
    rows = []
    for spot in spots:
        name = html.escape(spot["name"] or "Unnamed place")
        href = area_href(spot["area"]) if spot["area"] else None
        if href:
            name = f'<a href="{href}">{name}</a>'
        loc = f" - {html.escape(spot['loc'])}" if spot["loc"] and spot["loc"] != spot["name"] else ""
        rows.append(
            f"<li><strong>{name}</strong>{loc}"
            f'<span class="when">{_plural(spot["n"], "outage notice")}, '
            f"{statusui.fmt_date(spot['first'], today)} to {statusui.fmt_date(spot['last'], today)}</span></li>"
        )
    return (
        f'<section id="spots"><h2>Repeat spots <span>· {_plural(len(spots), "spot")}</span></h2>'
        f'<p class="what">Places with two or more outage notices pinned within '
        f"{SPOT_KM * 1000:.0f}&nbsp;m of each other since {_since()}, named for the "
        f'nearest Census area.</p><ul class="notices">{"".join(rows)}</ul></section>'
    )


def zone_page_html(zone, area_href, today):
    """The whole body of z/<slug>.html; `area_href` is a Census area's page, or None."""
    county = zone["county"]
    where = (
        f"{html.escape(zone['local_authority'])}, " if zone["local_authority"] != county else ""
    ) + f"Co.&nbsp;{html.escape(county)}"
    mains = f" · {_mains_text(zone['mains_km'])} of water main" if zone["mains_km"] else ""
    return (
        f'<a class="back" href="../zones.html#c-{county_slug(county)}">'
        f"← Every supply zone</a>"
        f'<div class="chead"><h1>{html.escape(zone["name"])}</h1></div>'
        f'<div class="sub">Water Supply Zone {html.escape(zone["code"])} · {where}{mains}</div>'
        f"{_zone_summary_html(zone)}"
        f'<p class="what">A supply zone is the area one Uisce Éireann supply serves. A notice '
        f"is listed here when one of its pins falls inside the zone&rsquo;s boundary, so a "
        f"notice pinned in two zones is listed in each.</p>"
        f"{_zone_spots_html(zone['spots'], area_href, today)}"
        f"{_events_html(zone['events'], today, 'Every notice published here', listed_in='zone')}"
        f'<section id="more"><h2>Elsewhere</h2><p class="links">'
        f'<a href="../{COUNTY_DIR}/{county_slug(county)}.html">'
        f"Co. {html.escape(county)}\u2019s whole record</a> · "
        f'<a href="../zones.html">Every supply zone</a></p></section>'
    )


UNZONED_TEXT = (
    "The supply zones cover Uisce Éireann&rsquo;s public supply. About one person in five "
    "is on a group or private scheme instead, which no zone covers."
)


def _zone_index_html(zones, unzoned, area_items):
    """The zone directory's body: a jump nav, the zones by county, and the areas
    whose notices were pinned outside every zone."""
    by_county = defaultdict(list)
    for zone in zones.values():
        by_county[zone["county"]].append(zone)
    nav = " · ".join(f'<a href="#c-{county_slug(c)}">{html.escape(c)}</a>' for c in sorted(by_county))
    sections = []
    for county in sorted(by_county):
        rows = "".join(
            f'<li><a href="{zone_path(z["name"])}">{html.escape(z["name"])}</a>'
            f'<span class="fill"></span>'
            f'<span class="n">{_plural(z["supply_n"], "supply notice")}</span>'
            f'<span class="p">{_mains_text(z["mains_km"]) if z["mains_km"] else ""}</span>'
            "</li>"
            for z in sorted(by_county[county], key=lambda z: (z["name"], z["code"]))
        )
        count = len(by_county[county])
        sections.append(
            f'<section id="c-{county_slug(county)}" data-county="{html.escape(county)}">'
            f"<h2>Co. {html.escape(county)} <span>· {_plural(count, 'zone')}</span></h2>"
            f'<ul class="areas">{rows}</ul></section>'
        )
    if unzoned:
        # areas, not notices: a notice placed in two areas is listed under each
        total = sum(len(areas) for areas in unzoned.values())
        outside = "".join(
            f'<h3>Co. {html.escape(county)}</h3><ul class="areas">{area_items(county)}</ul>'
            for county in sorted(unzoned)
        )
        sections.append(
            f'<section id="outside"><h2>Outside every zone '
            f"<span>· {_plural(total, 'area')}</span></h2>"
            f'<p class="what">{UNZONED_TEXT} A notice pinned outside every zone is still '
            f"listed under the area it was placed in:</p>{outside}</section>"
        )
    return f"<nav>{nav}</nav>\n{''.join(sections)}"


def _window_label(case):
    """ "22:00-07:00 from 2026-07-09" — the window a case actually expanded on.

    Read back off the intervals rather than the row, because an inherited window
    is not in the row's own columns. Safe for any series the guard let through:
    it requires two windows, so only the first interval's start and the last
    one's end can be clipped, leaving intervals[1][0] and intervals[0][1] as true
    window edges.
    """
    opens = case.intervals[1][0].astimezone(DUBLIN)
    closes = case.intervals[0][1].astimezone(DUBLIN)
    first = case.intervals[0][0].astimezone(DUBLIN).date()
    return f"{opens:%H:%M}-{closes:%H:%M} from {first}"


def recurrence_report(cases, pin_tags=None):
    """Lines describing what claimed a recurring window and what was believed.

    Printed on every build, matching backfill_work_category's unmatched-title
    report: a prompt that starts hallucinating recurrence would otherwise show up
    only as hours quietly falling, and the expanded count moving together
    with the hour delta is what makes that visible within one build.

    `pin_tags` maps (county, ref) to the outcome of *every* pin, including the
    ones that never claimed a window. It has to, because the event this report
    exists to catch is precisely one where a pin claimed nothing: DON00115765
    published 17 notices describing a nightly window and one completion update
    that described no window at all, and the completion pin's continuous interval
    re-covered every gap the other seventeen carved out. A check that looked only
    at pins with a claim could not see the pin doing the damage.

    Empty when nothing claimed recurrence, so the test suite stays silent.
    """
    if not cases:
        return []
    expanded = [case for case in cases if case.rec.startswith("expanded")]
    covered = sum((e - s).total_seconds() for case in expanded for s, e in case.intervals) / 3600
    # what the continuous rule would have charged: publication to the capped end,
    # which is the last window's close — the [(start, end)] the guard falls back to
    elapsed = sum((case.intervals[-1][1] - case.start).total_seconds() for case in expanded) / 3600

    inherited = sum(1 for case in cases if case.rec == "expanded_inherited")
    claimed = len(cases) - inherited
    lines = [
        f"{claimed} notice(s) claim a recurring window"
        + (f", {inherited} inherit one from a sibling pin:" if inherited else ":")
    ]
    if expanded:
        lines.append(
            f"  {len(expanded):>4} expanded  {covered:,.0f}h charged where the continuous rule charged {elapsed:,.0f}h"
        )
    # The two tiers with no cross-check behind them, listed case by case because
    # they are the least-evidenced expansions on the site and few enough to read:
    # a completion update states no window close to check against, and an
    # inherited window was never stated by the notice it is applied to.
    for tag, why in (
        ("expanded_observed", "from a completion update (no cross-check)"),
        ("expanded_inherited", "using a window inherited from a sibling pin"),
    ):
        tier = [case for case in expanded if case.rec == tag]
        if not tier:
            continue
        lines.append(f"  {len(tier):>4} {why} — listed:")
        for case in tier:
            hours = sum((e - s).total_seconds() for s, e in case.intervals) / 3600
            lines.append(
                f"       {case.row['id']} {case.ref}  {_window_label(case)}, "
                f"{len(case.intervals)} windows, {hours:.0f}h"
            )
    refusals = Counter(case.rec for case in cases if case.rec.startswith("refused"))
    for reason, count in refusals.most_common():
        lines.append(f"  {count:>4}x {reason}")

    # An event's coverage is unioned across its pins, so one pin falling back to
    # the continuous interval re-covers every gap the others carved out — the fix
    # can land on 17 pins and be undone by the 18th. This is the only place that
    # shows up, and it must count pins that made no claim at all.
    mixed = sorted(
        (key, tags)
        for key, tags in (pin_tags or {}).items()
        if any(t.startswith("expanded") for t in tags) and not all(t.startswith("expanded") for t in tags)
    )
    if mixed:
        lines.append(
            f"  ⚠ {len(mixed)} event(s) mix expanded and unexpanded pins — the union keeps the continuous block:"
        )
        for (county, ref), tags in mixed:
            expanded = sum(1 for t in tags if t.startswith("expanded"))
            others = Counter(t for t in tags if not t.startswith("expanded"))
            why = ", ".join(f"{v}x {k}" for k, v in others.most_common())
            lines.append(f"       {county} {ref}  {expanded}/{len(tags)} pins expanded ({why})")
    return lines


def build_site(rows, now, towns=None, data_as_of=None, mains_km=None, zones=None, zone_rows=None):
    # data_as_of is when the feed was last read; the site can be rebuilt without
    # a data build, so the freshness banner must not follow the build clock
    data_as_of = data_as_of or now
    mains_km = mains_km or county_mains_km(read_zones())
    months = month_list(COLLECTION_START, now)

    lifts = collect_lifts(rows)

    counties = defaultdict(Region)
    events = _Events()
    places = _Places(towns)
    shared = event_windows(rows)
    recurring = recurring_events(rows, shared)
    zoned = zones is not None
    if zoned and towns is None:
        raise ValueError("zone pages are built beside the area pages and need towns")
    zone_tally = _ZoneTally(zones, zone_rows)

    for row in rows:
        key = (row["county"], case_ref(row))
        case = resolve_case(row, lifts, now, shared.get(key), key in recurring)
        if case is None:
            continue
        counties[case.county].add(case)
        events.add(row, case)
        if towns is not None:
            code = places.add(row, case)
        if zoned:
            zone_tally.add(row, case, code)

    area_of = places.area_of()
    event_meta = events.meta

    site = {
        "generated": now.strftime("%Y-%m-%d %H:%M UTC"),
        # the same instant in a form Date.parse handles across engines, so the
        # banner can say "4 hours ago" rather than make the reader do timezone
        # arithmetic. The human-readable one above stays, in the footer.
        "generated_iso": now.strftime("%Y-%m-%dT%H:%M:00Z"),
        "data_as_of_iso": data_as_of.strftime("%Y-%m-%dT%H:%M:00Z"),
        "collected_from": local_date(COLLECTION_START),
        "months": months,
        "counties": {},
        "national": {},
    }
    national = _National()

    outage_pubs, supply_pubs, counted_out, counted_in = _supply_counts(event_meta, zone_tally.pins)
    national_pubs = [pub for pubs in supply_pubs.values() for pub in pubs]
    national_km = sum(mains_km.values())
    site["mains_km"] = round(national_km)
    # counted to the last feed read: a UI deploy on a stale release must not
    # read the days nobody fetched as quiet ones
    seen = min(now, data_as_of)
    # the month in progress is graded on this window, not on its own part-month
    rolling_lo = seen - timedelta(days=30)
    site["last_30"] = supply_figures(national_pubs, national_km, rolling_lo, seen, seen, graded=False)

    # a county can be counted for and list nothing of its own
    for county in sorted(set(counties) | set(supply_pubs)):
        region = counties[county]
        merged, region_events = region.merged(), region.events()
        first_pubs = {ref: event_meta[(county, ref)]["first_pub"] for ref in region_events["outage"]}
        cdata = {
            "pop": COUNTY_POP[county],
            "mains_km": round(mains_km[county]),
            "last_30": supply_figures(supply_pubs[county], mains_km[county], rolling_lo, seen, seen),
            "months": {},
            "open": sorted(
                (
                    {
                        **case,
                        "area": area_of[(county, ref)],
                        "name": towns.label(area_of[(county, ref)]),
                    }
                    if (county, ref) in area_of
                    else dict(case)
                    for ref, case in region.open_now.items()
                ),
                key=lambda o: o["since"],
                reverse=True,
            ),
            "open_total": len(region.open_now),
            "towns": county_town_data(places.county_towns[county], towns, county, months, now),
            "resolved": resolved_by_month(region, RESOLVED_SHOWN),
        }

        for month_key in months:
            lo, hi = month_bounds(month_key)
            first = date(*map(int, month_key.split("-")), 1)
            # not (hi - lo).days: a Dublin March is 23 hours short
            ndays = calendar.monthrange(first.year, first.month)[1]
            today = now.astimezone(DUBLIN).date()

            days, days_elapsed, clear_days = _day_cells(first, ndays, today, merged)

            stats = region_month(region, month_key, now)

            notices = count_notices(outage_pubs[county], lo, hi, seen)

            ends = completion_spans(region, region_events["outage"], first_pubs, lo, hi)
            national.add(month_key, county, ends)

            cdata["months"][month_key] = {
                "days": days,
                "clear_days": clear_days,
                "days_elapsed": days_elapsed,
                **stats,
                **span_stats(ends.observed.values(), ends.scheduled, ends.no_end_n, ends.completed_untimed_n),
                # what the median and the ten longest are taken over
                "outage_notices": notices,
                **supply_figures(supply_pubs[county], mains_km[county], lo, hi, seen),
            }
        site["counties"][county] = cdata

    for month_key in months:
        lo, hi = month_bounds(month_key)
        site["national"][month_key] = {
            **national.month(month_key),
            **supply_figures(national_pubs, national_km, lo, hi, seen, graded=False),
        }

    # Complete months only. The in-progress month gains completions as notices
    # report them, so a "longest of this month" list would reshuffle twice a day.
    current = local_date(now)[:7]
    site["top"] = {
        month_key: top_events(national.longest[month_key], event_meta, towns, area_of)
        for month_key in months
        if month_key < current
    }
    # Not part of the payload: write_site splits it into per-county shards the
    # page loads on demand. All of it together is twice the size of data.js.
    site["history"] = area_history(event_meta, events.intervals, places.event_codes, towns, now) if towns else {}
    # popped by write_site into the county pages; never part of the payload
    site["notice_text"] = dict(events.notice_text)
    site["feed"] = feed_entries(event_meta, area_of, towns)
    if zoned:
        site.update(zone_tally.payload(events, towns, now, seen, counted_out, counted_in))
    site["recurrence_report"] = recurrence_report(events.recurrence, events.pin_tags)

    return site


class _Events:
    """What the row pass gathers per event, keyed (county, ref)."""

    def __init__(self):
        # title, start, and how each of the event's pins signalled its end. Kept
        # out of Region, which is instantiated once per county *and* once per
        # county-area - a couple of thousand times - and none of the area regions
        # need any of this.
        #
        # Covers every severity, not just outages. An event is a reference_num, and
        # a per-area history that skipped the works and the quality notices would be
        # answering a narrower question than the one a reader asked. The consequence
        # is that the 36 events whose pins disagree on severity now report all their
        # pins to top_events rather than only the outage ones - see the build report.
        self.meta = {}
        # every disruption interval the event's pins contributed, unmerged.
        # area_history merges them; nothing else reads this.
        self.intervals = defaultdict(list)
        self.notice_text = defaultdict(dict)  # county -> ref -> the wording, open events only
        # every pin's outcome, claimed or not - the mixed-event check needs the ones
        # that made no claim, since those are what re-cover an expanded event's gaps
        self.pin_tags = defaultdict(list)
        self.recurrence = []  # every pin that claimed a window, for the report's detail lines

    def add(self, row, case):
        key = (case.county, case.ref)
        self.pin_tags[key].append(case.rec)
        if case.rec != "none":
            self.recurrence.append(case)
        # first pin wins, matching how the event's open entry is recorded
        meta = self.meta.setdefault(key, _new_event_meta(row, case))
        _add_pin_to_meta(meta, row, case)
        if case.is_open:
            meta["open"] = True
            self.notice_text[case.county].setdefault(case.ref, row["description"])
        elif case.closed and (meta["closed"] is None or case.closed < meta["closed"]):
            # the earliest close across the pins, which is how Region.resolved
            # takes it, so the history and the closed list agree on the day
            meta["closed"] = case.closed
        self.intervals[key].extend(case.intervals)
        if not case.untimed:
            # a lift paired past the cap: the hours printed are the ones it stood
            meta["measured"].extend(case.marker_intervals)
        meta["capped"] |= case.capped and case.sev == "outage"


class _Places:
    """The area each pin is placed in, gathered per county and per event."""

    def __init__(self, towns):
        self.towns = towns
        self.county_towns = defaultdict(lambda: defaultdict(Region))
        # (county, ref) -> (publication, id, area) per pin, so the event can be named
        # once, after the loop, from all of them
        self.event_pins = defaultdict(list)
        self.event_codes = defaultdict(set)

    def add(self, row, case):
        # the breakdown homes each pin individually; the event is named once
        code = self.towns.place(row["full_lat"], row["full_lon"], case.county)
        self.county_towns[case.county][code].add(case)
        self.event_pins[(case.county, case.ref)].append((case.start, row["id"], code))
        self.event_codes[(case.county, case.ref)].add(code)
        return code

    def area_of(self):
        # One name per event, decided on all its pins rather than on whichever the
        # feed happened to publish first. A 6-pin burst spread across two settlements
        # was being labelled from one pin and ranked from another, so the same event
        # could read "Allenwood" in the open list and "Prosperous" in the top ten.
        return {key: event_area(pins) for key, pins in self.event_pins.items()}


class _ZoneTally:
    """The supply zone each pin falls in, and what the zone pages are built from."""

    def __init__(self, zones, zone_rows):
        self.zones = zones
        self.regions = defaultdict(Region)
        self.keys = defaultdict(set)
        self.spot_pins = defaultdict(list)  # zone -> ((lat, lon), key, location) of outage pins
        self.unzoned = defaultdict(lambda: defaultdict(set))  # county -> area -> keys
        self.area_zones = defaultdict(set)  # (county, area) -> zone codes its pins fall in
        # (county, ref) -> (publication, id, county) per pin: the county whose council
        # runs the pin's zone, which is where its length of main is counted
        self.pins = defaultdict(list)
        if zones is not None:
            self.rows = zone_rows or read_zones()
            self.county = {row["code"]: row["county"] for row in self.rows}

    def add(self, row, case, code):
        key = (case.county, case.ref)
        zone = self.zones.zone(row["full_lat"], row["full_lon"])
        # a pin in no zone is on main no county's total holds
        self.pins[key].append((case.start, row["id"], self.county.get(zone, case.county)))
        if zone is None:
            self.unzoned[case.county][code].add(key)
        else:
            self.area_zones[case.county, code].add(zone)
            self.regions[zone].add(case, key)
            self.keys[zone].add(key)
            if case.sev == "outage":
                self.spot_pins[zone].append(((row["full_lat"], row["full_lon"]), key, row["location"] or ""))

    def payload(self, events, towns, now, seen, counted_out, counted_in):
        return {
            # popped by write_site into the zone pages; never part of the payload
            "zones": zone_data(
                self.rows,
                self.regions,
                self.keys,
                self.spot_pins,
                events.meta,
                events.intervals,
                towns,
                now,
                seen,
            ),
            "area_zones": dict(self.area_zones),
            "counted_elsewhere": {
                county: {"out": dict(counted_out[county]), "in": dict(counted_in[county])}
                for county in set(counted_out) | set(counted_in)
            },
            "zone_cells": self.zones.cells(ZONE_CELL_DEG),
            "unzoned": {
                county: {code: len(keys) for code, keys in areas.items()} for county, areas in self.unzoned.items()
            },
        }


class _National:
    """Each month's notice-to-end spans across every county."""

    def __init__(self):
        # month -> notice-to-end hours, split by whether the end was observed or
        # merely scheduled. Only the observed list feeds the published headline.
        self.observed = defaultdict(list)
        self.scheduled = defaultdict(list)
        self.no_end = Counter()
        self.completed_untimed = Counter()
        # month -> (hours, county, ref) of every event the observed median reads
        self.longest = defaultdict(list)

    def add(self, month_key, county, ends):
        self.longest[month_key].extend((hours, county, ref) for ref, hours in ends.observed.items())
        self.observed[month_key].extend(ends.observed.values())
        self.scheduled[month_key].extend(ends.scheduled)
        self.no_end[month_key] += ends.no_end_n
        self.completed_untimed[month_key] += ends.completed_untimed_n

    def month(self, month_key):
        return span_stats(
            self.observed[month_key],
            self.scheduled[month_key],
            self.no_end[month_key],
            self.completed_untimed[month_key],
        )


def _new_event_meta(row, case):
    return {
        "title": row["title"],
        "start": local_date(case.start),
        "first_pub": case.start,
        "pins": 0,
        "confirmed": 0,
        "scheduled": 0,
        "completed_untimed": 0,
        "sev": case.sev,
        "loc": row["location"] or "",
        "open": False,
        "closed": None,
        "health": False,
        "measured": [],
        "capped": False,
        "planned": True,
        "seen": row["first_seen"] or row["start_date"],
    }


def _add_pin_to_meta(meta, row, case):
    meta["pins"] += 1
    meta["planned"] &= row["work_type"] == "Planned"
    # the build that first saw any pin; NULL on every case before the column
    meta["seen"] = min(meta["seen"], row["first_seen"] or row["start_date"])
    # the earliest publication across the event's pins, which is what
    # "started this month" means for the completion median. Not
    # setdefault: rows arrive in id order, not start_date order.
    meta["first_pub"] = min(meta["first_pub"], case.start)
    if case.observed_end:
        meta["confirmed"] += 1
    elif case.has_end:
        meta["scheduled"] += 1
    meta["completed_untimed"] += case.completed_untimed
    # the worst class any of the event's pins was put in. A burst published
    # alongside its own traffic-management notice is a burst.
    meta["sev"] = min(meta["sev"], case.sev, key=SEV_ORDER.index)
    meta["loc"] = meta["loc"] or (row["location"] or "")
    meta["health"] |= knocks_grade(row)


def _supply_counts(event_meta, zone_pins):
    """(outage_pubs, supply_pubs, counted_out, counted_in) by county."""
    # county -> first publication of each event whose worst pin is an outage
    outage_pubs = defaultdict(list)
    # county -> (first publication, planned) of every event that is not a quality
    # notice, under the county its main is counted in, not the one that lists it
    supply_pubs = defaultdict(list)
    # county -> where the supply notices it lists are counted, and where the ones
    # counted for it are listed, when that is another county
    counted_out = defaultdict(Counter)
    counted_in = defaultdict(Counter)
    for (county, ref), meta in event_meta.items():
        if meta["sev"] == "outage":
            outage_pubs[county].append(meta["first_pub"])
        if meta["sev"] != "quality":
            pins = zone_pins.get((county, ref))
            counted = counted_county(county, pins) if pins else county
            supply_pubs[counted].append((meta["first_pub"], meta["planned"]))
            if counted != county:
                counted_out[county][counted] += 1
                counted_in[counted][county] += 1
    return outage_pubs, supply_pubs, counted_out, counted_in


def _day_cells(first, ndays, today, merged):
    """(cells, days elapsed, clear days) of the month starting `first`."""
    days = []
    # Days the month has actually reached: neither before collection
    # began nor in the future. Counting "clear" over the whole month
    # counts days that have not happened yet as clear: on 6 August a
    # county with four bad days out of six read "27/31 clear days".
    days_elapsed = clear_days = 0
    for day_index in range(ndays):
        day = first + timedelta(days=day_index)
        dlo, dhi = local_midnight(day), local_midnight(day + timedelta(days=1))
        # one element, not a bare string: a cached page from before
        # 2026-10-06 destructures [severity, share] and still reads it
        if dhi <= COLLECTION_START:
            days.append(["nd"])
            continue
        # the same predicate dayCells applies client-side, on Dublin's date
        elapsed = day <= today
        days_elapsed += elapsed
        worst = ""
        for sev in SEV_ORDER:
            # Quality never colours a bar: drinking-water safety is the
            # healthmark's job, supply is the bar's - and skipping
            # it here lets a quality+restriction day fall through to the
            # restriction, which no client-side remap could recover.
            if sev == "quality":
                continue
            if overlaps(merged[sev], dlo, dhi):
                worst = sev
                break
        clear_days += elapsed and not worst
        days.append([worst])
    return days, days_elapsed, clear_days


FEED_SHOWN = 50


def feed_entries(event_meta, area_of, towns):
    """{county: [entry, ...]} of the newest FEED_SHOWN events by first sighting.

    Sighting, not publication: `start_date` is re-stamped in place upstream, and
    what a subscriber wants is the build that first saw the notice. Not part of
    the payload; write_site pops it into the Atom files.
    """
    by_county = defaultdict(list)
    for (county, ref), meta in event_meta.items():
        entry = {
            "ref": ref,
            "county": county,
            "title": meta["title"],
            "sev": meta["sev"],
            "seen": meta["seen"],
            "start": meta["start"],
            "loc": meta["loc"],
            "open": meta["open"],
            "closed": meta["closed"],
        }
        code = area_of.get((county, ref)) if towns is not None else None
        if code is not None:
            entry["area"] = towns.label(code)
            if area_has_page(code):
                entry["path"] = area_path(county, entry["area"])
        by_county[county].append(entry)
    return {
        county: sorted(entries, key=lambda e: (e["seen"], e["ref"]), reverse=True)[:FEED_SHOWN]
        for county, entries in by_county.items()
    }


# XML 1.0 forbids these in a document, escaped or not, so one anywhere makes a
# reader reject the whole feed. The feed has sent \x02 in a description.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _xml_text(value):
    return xml_escape(_NOT_XML.sub("", value))


def _atom_entry(event):
    where = event.get("area") or event["loc"]
    state = "still open" if event["open"] else f"closed {event['closed']}" if event["closed"] else "closed"
    summary = " · ".join(
        filter(
            None,
            [
                SEV_LABEL[event["sev"]],
                f"Co. {event['county']}",
                where,
                f"published {event['start']}",
                state,
            ],
        )
    )
    link = event.get("path") or f"{COUNTY_DIR}/{county_slug(event['county'])}.html"
    return (
        # keyed by county as well as reference: 15 references span two counties.
        # Percent-encoded so it is an IRI; a clean reference keeps its old id
        f"<entry><id>{BASE_URL}/n/{county_slug(event['county'])}/"
        f"{quote(event['ref'], safe=':@')}</id>"
        f"<title>{_xml_text(event['title'] + (f': {where}' if where else ''))}</title>"
        f"<updated>{_xml_text(event['seen'])}</updated>"
        f'<link href="{xml_escape(f"{BASE_URL}/{link}", {chr(34): "&quot;"})}"/>'
        f"<summary>{_xml_text(summary)}</summary></entry>"
    )


def atom_feed(title, path, entries, updated):
    """An Atom document of `entries` (feed_entries' shape), newest first."""
    if entries:
        updated = entries[0]["seen"]
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>{_xml_text(title)}</title>"
        f'<link href="{BASE_URL}/{path}" rel="self"/><link href="{BASE_URL}/"/>'
        f"<id>{BASE_URL}/{path}</id><updated>{_xml_text(updated)}</updated>"
        f"{''.join(_atom_entry(e) for e in entries)}</feed>"
    )


def data_horizon(conn):
    """The last instant the pipeline read the feed, or None on an empty DB."""
    (last_seen,) = conn.execute("SELECT MAX(last_seen) FROM cases").fetchone()
    return parse_dt(last_seen) if last_seen else None


def read_cases(db_path=DB_PATH):
    """The rows and horizon of the DB at `db_path`, carried to this code's schema
    first: a UI deploy builds from whichever release is current, and that
    release predates every column added since the last data build."""
    with sqlite3.connect(db_path) as conn:
        check_schema_version(conn, db_path)
        return select_cases(conn), data_horizon(conn)


def select_cases(conn):
    """Every case the site reads, a notice retitled as its own lift read as the
    notice it was."""
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT c.id, c.county, c.work_category, c.work_type, c.status, c.title,
               c.reference_num, c.start_date, c.location, c.closed_at, c.first_seen,
               c.vanished_at, c.lifted_at,
               -- read only by describes_recurrence, which is why the severity
               -- rule no longer depends on the model having extracted a window
               c.description,
               c.full_lat, c.full_lon,
               c.boil_water_notice, c.do_not_drink, c.water_restrictions,
               c.reduced_pressure,
               i.notice_to_end_seconds, i.end_input_start_date, i.end_source,
               i.end_local_date, i.end_local_time,
               i.end_recurrence, i.end_window_open, i.end_window_close, i.end_window_first_date
        FROM cases c
        -- on a retitled notice the extraction read the lift's text, not the notice's
        LEFT JOIN inferred_cases i ON i.case_id = c.id AND c.lifted_at IS NULL
        WHERE c.county IS NOT NULL AND c.start_date IS NOT NULL
        """
    ).fetchall()
    return [as_issued(row) if row["lifted_at"] else row for row in rows]


HISTORY_DIR = "h"
COUNTY_SHARD_DIR = "t"
COUNTY_DIR = "c"
AREA_DIR = "a"
ZONE_DIR = "z"
ZONE_CELL_DIR = "zs"
ZONE_CELL_DEG = 0.5
FEED_DIR = "feed"


def first_render_payload(site):
    """What the first overview render reads, for index.html to inline; data.js stays whole."""
    newest = set(site["months"][-1:])
    # named, not "all but": a key added to the payload must not ride into the HTML
    keys = (
        "generated",
        "generated_iso",
        "data_as_of_iso",
        "collected_from",
        "months",
        "last_30",
        "mains_km",
    )
    first = {k: site[k] for k in keys if k in site}
    first["top_months"] = list(site["top"])
    first["national"] = {m: v for m, v in site["national"].items() if m in newest}
    first["counties"] = {
        name: {
            **{k: v for k, v in county.items() if k not in ("months", "open")},
            "months": {m: v for m, v in county["months"].items() if m in newest},
        }
        for name, county in site["counties"].items()
    }
    return first


def inline_json(payload):
    """JSON for a <script> element: a `<` never reaches the page, so no string in
    it can close the element or open a comment."""
    return json.dumps(payload, separators=(",", ":")).replace("<", "\\u003c")


def write_site(site, site_dir, towns=None):
    """data.js, index.html, areas.html, c/<county>.html, and two shards per county.

    The c/ pages, sitemap.xml and robots.txt are the site's indexable surface.
    Before them the whole site was two URLs: everything a reader might search
    for — a county, a town — lived behind a hash route, which is not a URL a
    crawler can index. The county pages carry the same figures server-rendered
    and link into the app rather than embedding it.

    Owning the split here is what keeps it from failing open: the history is
    popped before data.js is serialised, so a future field added to it cannot
    leak into the payload by omission. All the shards together are twice the
    size of data.js, which is the whole reason they are separate files.

    A shard is written for every county, empty ones included, so the loader
    never has to tell a 404 apart from a county with nothing to show.

    Per county rather than per area, on two counts. Area codes are not
    filenames — 31 of them contain a slash, most contain a colon, several are
    non-ASCII — so per-area files would need a slug scheme and a collision map,
    the same string-munging this project refused when it declined to key the
    drill-down on `location`. And a county shard is one request for every area
    a reader is likely to open in a sitting, at a median 5 KB gzipped.
    """
    history = site.pop("history", {})
    # the county view's own data, out of the payload the overview loads: the
    # area breakdown alone was 61% of data.js and the overview never read it
    county_data = {
        county: {"towns": cdata.pop("towns", {}), "resolved": cdata.pop("resolved", {})}
        for county, cdata in site["counties"].items()
    }
    notice_text = site.pop("notice_text", {})
    counted_elsewhere = site.pop("counted_elsewhere", {})
    feed = site.pop("feed", {})
    zones = site.pop("zones", {})
    unzoned = site.pop("unzoned", {})
    area_zones = site.pop("area_zones", {})
    zone_cells = site.pop("zone_cells", {})
    data = "window.UISCE_DATA = " + json.dumps(site) + ";"
    first = inline_json(first_render_payload(site))
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "data.js").write_text(data)
    _write_index(site_dir, site, first, zones)
    sizes = _write_feeds(site_dir, site, feed)
    shard_bytes, county_shard_bytes = _write_shards(site_dir, site, history, county_data)
    (site_dir / "privacy.html").write_text(privacy_html())

    # The directory. Substituted rather than copied, unlike index.html: the rows
    # are the page, and generating them into a template keeps the markup and CSS
    # in an HTML file instead of in Python string literals.
    index_bytes = county_bytes = n_county_pages = search_bytes = 0
    n_area_pages = area_bytes = n_zone_pages = zone_bytes = 0
    zone_cells_written = (0, 0, 0)
    pages = ["", "areas.html", "privacy.html"]
    if towns is not None:
        search_bytes = _write_search(site_dir, site, towns, history, zones, area_zones)
        index, index_bytes = _write_area_index(site_dir, history, towns)
        built = datetime.fromisoformat(site["generated_iso"]).astimezone(DUBLIN).strftime("%Y-%m-%dT%H:%M")
        n_county_pages, county_bytes = _write_county_pages(
            site_dir,
            site,
            index,
            history,
            county_data,
            notice_text,
            counted_elsewhere,
            built,
            pages,
        )
        n_area_pages, area_bytes = _write_area_pages(
            site_dir, site, index, history, county_data, zones, area_zones, built, pages
        )

        if zones:
            n_zone_pages, zone_bytes = _write_zone_pages(
                site_dir, zones, unzoned, history, towns, built, pages, site.get("generated", "")
            )
            zone_cells_written = _write_zone_cells(site_dir, zone_cells, zones)

    # a sitemap over the pages, not the payload: data.js and the shards are
    # fetched by the app, never landed on
    (site_dir / "sitemap.xml").write_text(statusui.sitemap(BASE_URL, pages, site["generated_iso"]))
    (site_dir / "robots.txt").write_text(statusui.robots(BASE_URL))
    return sizes | {
        "data.js": len(data.encode()),
        "first_render": len(first.encode()),
        "shards": shard_bytes + county_shard_bytes,
        "n_areas": sum(len(a) for a in history.values()),
        "areas.html": index_bytes,
        "n_county_pages": n_county_pages,
        "county_pages": county_bytes,
        "search.js": search_bytes,
        "n_area_pages": n_area_pages,
        "area_pages": area_bytes,
        "n_zone_pages": n_zone_pages,
        "zone_pages": zone_bytes,
        "zone_cells": zone_cells_written,
        "sitemap_urls": len(pages),
    }


def _write_index(site_dir, site, first, zones):
    # the noscript fallback: the county pages carry the same figures statically
    county_links = " · ".join(
        f'<a href="{COUNTY_DIR}/{county_slug(c)}.html">{html.escape(c)}</a>' for c in sorted(site["counties"])
    )
    (site_dir / "index.html").write_text(
        page_html(
            SITE_HTML,
            {
                "CANONICAL": f"{BASE_URL}/",
                "COUNTY-LINKS": county_links,
                "FIRST-RENDER": first,
                "ZONE-V": html.escape(site.get("generated", "")),
                "ZONEFIND": ZONEFIND_JS.read_text() if zones else "",
            },
        )
    )


def _write_feeds(site_dir, site, feed):
    """Atom feeds, national and one per county; returns {"feeds": their bytes}."""
    sizes = {"feeds": 0}
    feed_dir = site_dir / FEED_DIR
    feed_dir.mkdir(exist_ok=True)
    # the national feed is the newest of every county's, so a county's own can
    # never carry a notice the national one skipped
    national = sorted(
        (e for entries in feed.values() for e in entries),
        key=lambda e: (e["seen"], e["ref"]),
        reverse=True,
    )[:FEED_SHOWN]
    feeds = [("feed.xml", "Irish water supply disruptions", national)] + [
        (f"{FEED_DIR}/{county_slug(c)}.xml", f"Co. {c} water supply disruptions", feed.get(c, []))
        for c in site["counties"]
    ]
    for path, title, entries in feeds:
        doc = atom_feed(title, path, entries, site["generated_iso"])
        (site_dir / path).write_text(doc)
        sizes["feeds"] += len(doc.encode())
    return sizes


def _write_shards(site_dir, site, history, county_data):
    """Two shards per county; returns (history shard bytes, county shard bytes)."""
    shard_bytes = county_shard_bytes = 0
    for name, sub, payload in (
        ("UISCE_HISTORY", HISTORY_DIR, history),
        ("UISCE_COUNTY", COUNTY_SHARD_DIR, county_data),
    ):
        shard_dir = site_dir / sub
        shard_dir.mkdir(exist_ok=True)
        for county in site["counties"]:
            # keyed by the county's real name, so the page never has to invert
            # the slug; the ||= guard makes a shard self-sufficient and
            # order-independent
            body = (
                f"window.{name} = window.{name} || {{}};\n"
                f"window.{name}[{json.dumps(county)}] = "
                f"{json.dumps(payload.get(county, {}))};"
            )
            (shard_dir / f"{county_slug(county)}.js").write_text(body)
            if sub == HISTORY_DIR:
                shard_bytes += len(body.encode())
            else:
                county_shard_bytes += len(body.encode())
    return shard_bytes, county_shard_bytes


def _write_search(site_dir, site, towns, history, zones, area_zones):
    # The search index: every Census settlement, noticed or not, so a
    # reader finds their town even when it has never had a notice. Fetched
    # by bindSearch on the first keystroke, never in the initial payload.
    #
    # An entry is `[name, slug]` where the area has a page and a bare name
    # where it does not, which is what lets a hit be a link straight to it.
    # The gate is the payload's own slug rather than area_has_page: 904
    # names are eligible but only the ones with notices get a page built,
    # and the difference would be a search result that 404s.
    names = defaultdict(set)
    for code, name in towns.name.items():
        county = towns.county[code]
        if county not in site["counties"]:
            continue
        # the history, not the breakdown: an area whose every notice is still
        # ahead has no month row, but its page is built all the same
        area = history.get(county, {}).get(code) or {}
        if "slug" in area:
            in_zones = sorted(zones[z]["name"] for z in area_zones.get((county, code), ()) if z in zones)
            names[county].add((name, area["slug"], *([tuple(in_zones)] if in_zones else [])))
        else:
            names[county].add(name)
    for zone in zones.values():
        if zone["county"] in site["counties"]:
            names[zone["county"]].add((zone["name"], zone_path(zone["name"])))

    def entry(item):
        return item if isinstance(item, str) else [*item[:2], *map(list, item[2:])]

    def by_name(item):
        return item if isinstance(item, str) else item[0]

    # UISCE_PLACES, not UISCE_SEARCH: search.js is fetched lazily, so a tab
    # opened before a deploy pairs its own inlined ui.js with the current
    # file. The entries carry a slug now, and the old searchHits calls
    # toLowerCase on them - renaming with the shape means that reader gets
    # the box's own "unavailable, try reloading" rather than a dropdown
    # stuck on "Searching".
    search = (
        "window.UISCE_PLACES = "
        + statusui.dumps({c: [entry(e) for e in sorted(v, key=by_name)] for c, v in sorted(names.items())})
        + ";"
    )
    (site_dir / "search.js").write_text(search)
    search_bytes = len(search.encode())
    return search_bytes


def _write_area_index(site_dir, history, towns):
    index = area_index(history, towns)
    page = page_html(
        AREAS_HTML,
        {"AREAS": _area_index_html(index), "CANONICAL": f"{BASE_URL}/areas.html"},
    )
    (site_dir / "areas.html").write_text(page)
    index_bytes = len(page.encode())
    return index, index_bytes


def _write_county_pages(site_dir, site, index, history, county_data, notice_text, counted_elsewhere, built, pages):
    """c/<county>.html for every county; appends their paths to `pages` and returns
    (county pages written, their bytes)."""
    county_bytes = 0
    # The indexable surface, one page per county in the payload: the same
    # set the shards cover, so a county the app can route to is always a
    # county a search result can land on. A county with no notice at all is
    # absent from both, and has no page rather than an empty one; every one
    # of the 26 has had notices since collection began.
    county_dir = site_dir / COUNTY_DIR
    county_dir.mkdir(exist_ok=True)
    by_county = dict(index)
    all_counties = sorted(site["counties"])
    for county in all_counties:
        slug = county_slug(county)
        areas = by_county.get(county, [])
        events = county_events(history.get(county, {}))
        body = county_page_html(
            county,
            site["counties"][county] | county_data[county],
            areas,
            events,
            site["months"],
            all_counties,
            built[:10],
            built,
            notice_text.get(county),
            counted_elsewhere.get(county),
        )
        page = page_html(
            COUNTY_HTML,
            {
                "FEED": f"../{FEED_DIR}/{slug}.xml",
                "TITLE": html.escape(f"Co. {county} water supply disruptions - Uisce Éireann notices"),
                # The counts and the listing now agree, but the order still
                # matters: the record first, what the page holds after it, so
                # a snippet truncated by width leaves a true sentence.
                "DESC": html.escape(
                    f"Co. {county}: {len(events):,} Uisce Éireann "
                    f"notice{'' if len(events) == 1 else 's'} across {len(areas):,} "
                    f"area{'' if len(areas) == 1 else 's'} - water outages, boil "
                    f"notices, restrictions and works. Month-by-month totals and "
                    f"every notice published."
                ),
                "CANONICAL": f"{BASE_URL}/{COUNTY_DIR}/{slug}.html",
                "BODY": body,
            },
        )
        (county_dir / f"{slug}.html").write_text(page)
        county_bytes += len(page.encode())
        pages.append(f"{COUNTY_DIR}/{slug}.html")
    n_county_pages = len(all_counties)
    return n_county_pages, county_bytes


def _write_area_pages(site_dir, site, index, history, county_data, zones, area_zones, built, pages):
    n_area_pages = area_bytes = 0
    # One page per area that names a place - see area_has_page. Written from
    # the history that is already in hand, so this costs a render and no new
    # arithmetic; the app's area view reads the same events out of the shard.
    for county, areas in index:
        for code, name, pop, _count in areas:
            if not area_has_page(code):
                continue
            events = history.get(county, {}).get(code, {}).get("events", [])
            rel = area_path(county, name)
            path = site_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            page = page_html(
                AREA_HTML,
                {
                    "FEED": f"../../{FEED_DIR}/{county_slug(county)}.xml",
                    "TITLE": html.escape(f"{name}, Co. {county} - water outages and notices"),
                    "DESC": html.escape(
                        f"{name}, Co. {county}"
                        + (f" - {pop:,} people" if pop is not None else "")
                        + f". {len(events):,} Uisce Éireann "
                        f"notice{'' if len(events) == 1 else 's'} published here: "
                        f"water outages, boil notices, restrictions and works, "
                        f"every one of them, newest first."
                    ),
                    "CANONICAL": f"{BASE_URL}/{rel}",
                    "BODY": area_page_html(
                        county,
                        name,
                        pop,
                        events,
                        built[:10],
                        county_data[county]["towns"].get(code, {}).get("months"),
                        site["months"],
                        sorted(
                            (zones[z]["name"], zone_path(zones[z]["name"]))
                            for z in area_zones.get((county, code), ())
                            if z in zones
                        ),
                    ),
                },
            )
            path.write_text(page)
            area_bytes += len(page.encode())
            pages.append(rel)
            n_area_pages += 1
    return n_area_pages, area_bytes


def _write_zone_pages(site_dir, zones, unzoned, history, towns, built, pages, version):
    """z/<slug>.html for every zone and the zones.html directory; appends their
    paths to `pages` and returns (zone pages written, their bytes)."""

    def area_href(code):
        # only an area with a page built: the nearest one to a spot may have no notice
        county = towns.county[code]
        area = history.get(county, {}).get(code)
        return f"../{area_path(county, area['name'])}" if area and "slug" in area else None

    paths = [zone_path(zone["name"]) for zone in zones.values()]
    if len(set(paths)) != len(paths) or f"{ZONE_DIR}/.html" in paths:
        raise ValueError("two zones share a page, or one has no name to make it from")
    zone_dir = site_dir / ZONE_DIR
    zone_dir.mkdir(exist_ok=True)
    total = 0
    for zone in zones.values():
        rel = zone_path(zone["name"])
        outages = zone["outage_n"]
        fix = f", typically {zone['median_h']:g}h to works complete" if zone["completed_n"] else ""
        page = page_html(
            ZONE_HTML,
            {
                "FEED": f"../{FEED_DIR}/{county_slug(zone['county'])}.xml",
                "TITLE": html.escape(f"{zone['name']} water supply zone - outages and notices"),
                # the record first, what the page holds after it, as the county pages do
                "DESC": html.escape(
                    f"{zone['name']}, Co. {zone['county']}: "
                    f"{_plural(zone['supply_n'], 'supply notice')} since {_since()}, "
                    f"{_plural(outages, 'outage notice')} among them{fix}. "
                    f"Every Uisce Éireann notice pinned inside "
                    f"this water supply zone, newest first."
                ),
                "CANONICAL": f"{BASE_URL}/{rel}",
                "BODY": zone_page_html(zone, area_href, built[:10]),
            },
        )
        (site_dir / rel).write_text(page)
        total += len(page.encode())
        pages.append(rel)

    def area_items(county):
        return "".join(
            f'<li><a href="{_area_href(county, code, towns.label(code))}">'
            f'{html.escape(towns.label(code))}</a><span class="fill"></span>'
            f'<span class="n">{_plural(outages, "notice")}</span></li>'
            for code, outages in sorted(unzoned[county].items(), key=lambda a: (towns.label(a[0]), a[0]))
        )

    (site_dir / "zones.html").write_text(
        page_html(
            ZONES_HTML,
            {
                "ZONES": _zone_index_html(zones, unzoned, area_items),
                "ZONE-V": html.escape(version),
                "ZONEFIND": ZONEFIND_JS.read_text(),
                "CANONICAL": f"{BASE_URL}/zones.html",
            },
        )
    )
    pages.append("zones.html")
    return len(zones), total


def _write_zone_cells(site_dir, cells, zones):
    """zs/<i>_<j>.js, the boundaries zonefind.js tests a reader's position against,
    one grid cell per file, and zs/index.js naming the cells that exist. Returns
    (cells written, their bytes, the largest)."""
    cell_dir = site_dir / ZONE_CELL_DIR
    cell_dir.mkdir(exist_ok=True)
    names, sizes = [], []
    for (i, j), entries in sorted(cells.items()):
        name = f"{i}_{j}"
        # a boundary with no mains row stays, nameless: dropping it would hand its
        # ground to the zone around it, which the build never does
        body = [
            [zones[code]["name"].strip(), zone_path(zones[code]["name"]), rings]
            if code in zones
            else [None, None, rings]
            for code, rings in entries
        ]
        text = f"window.UISCE_ZONES[{json.dumps(name)}] = " + json.dumps(body, separators=(",", ":")) + ";"
        (cell_dir / f"{name}.js").write_text(text)
        names.append(name)
        sizes.append(len(text.encode()))
    (cell_dir / "index.js").write_text(
        "window.UISCE_ZONE_CELLS = " + json.dumps({"deg": ZONE_CELL_DEG, "cells": names}, separators=(",", ":")) + ";"
    )
    return len(names), sum(sizes), max(sizes, default=0)


def zone_report(rows, zones):
    pins = {(r["full_lat"], r["full_lon"]) for r in rows}
    zoned = sum(1 for lat, lon in pins if zones.zone(lat, lon))
    share = zoned / max(len(pins), 1)
    return f"Supply zones: {zoned:,} of {len(pins):,} distinct pins in a zone ({share:.1%})"


def run(argv=None):
    parser = argparse.ArgumentParser(description="Build out/site/ from the DB.")
    parser.add_argument(
        "--fail-over-budget",
        action="store_true",
        help="exit 1 when the initial load is over 500 KB",
    )
    parser.add_argument("--live", action="store_true", help="add the visit counter, for the published site only")
    args = parser.parse_args(argv)
    towns = TownLookup.from_csv(SA_TOWNS_PATH)
    zones = ZoneLookup.from_geojson()
    rows, data_as_of = read_cases()
    site = build_site(rows, datetime.now(UTC), towns, data_as_of, zones=zones)

    # a diagnostic for the build log, not for the page
    for line in site.pop("recurrence_report"):
        print(line)
    print(zone_report(rows, zones))
    moved = sum(sum(c["out"].values()) for c in site["counted_elsewhere"].values())
    print(f"Supply notices counted for another county than the feed names: {moved:,}")

    n_counties, n_months = len(site["counties"]), len(site["months"])
    n_towns = sum(len(c["towns"]) for c in site["counties"].values())
    written = write_site(site, SITE_DIR, towns)
    if args.live:
        add_visit_counter(SITE_DIR)
    print(f"Wrote {SITE_DIR}/ ({n_counties} counties, {n_towns} town breakdowns, {n_months} months)")
    # the payload is the thing this site keeps having to defend; print it every
    # build so a regression is visible in the log rather than in the field
    initial, report = statusui.size_report(
        SITE_DIR,
        statusui.INITIAL_BUDGET,
        COUNTY_DIR,
        "county pages",
        extra=[("search.js", "loaded on demand"), ("areas.html", "the directory")],
    )
    print(report)
    print(f"  {'first render':<16}{written['first_render'] / 1024:8.1f} KB   (inline in index.html)")
    print(
        f"  {2 * n_counties} shards {written['shards']:,} bytes over {written['n_areas']} areas "
        f"(one county's breakdown and one county's history, each loaded on demand)"
    )
    exit_code = statusui.budget_exit(initial, statusui.INITIAL_BUDGET, args.fail_over_budget)
    # the indexable surface, printed for the same reason: these pages exist to
    # be crawled, and one silently rendering empty is invisible from the field
    print(
        f"  {written['n_county_pages']} county pages {written['county_pages']:,} bytes  ·  "
        f"{written['n_area_pages']} area pages {written['area_pages']:,} bytes  ·  "
        f"{written['n_zone_pages']} zone pages {written['zone_pages']:,} bytes  ·  "
        f"sitemap {written['sitemap_urls']} URLs  ·  "
        f"{n_counties + 1} feeds {written['feeds']:,} bytes"
    )
    n_cells, cell_bytes, largest = written["zone_cells"]
    print(
        f"  {n_cells} zone cells {cell_bytes:,} bytes, largest {largest:,} "
        f"(one loaded when a reader asks for their zone)"
    )
    return exit_code
