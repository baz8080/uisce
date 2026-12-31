import argparse
import csv
import json
import math
import os
import re
import sqlite3
import time
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import requests
from dotenv import load_dotenv
from pyproj import Transformer

from uisce.config import (
    CASES_MAPPED_PATH,
    CASES_RAW_PATH,
    DB_PATH,
    DEFAULT_TIMEOUT,
    LIFT_CATEGORIES,
    LIFT_OF,
    LIFTED_AT_PATH,
    make_session,
)

ARCGIS_QUERY_URL = (
    "https://services2.arcgis.com/OqejhVam51LdtxGa/arcgis/rest/services/"
    "WaterAdvisoryCR021_DeptView/FeatureServer/0/query"
)
ARCGIS_PAGE_SIZE = 1000
ARCGIS_PAGE_SLEEP = 0.3
# A download short of the feed's own count by more than this is refused: the
# paging loop stops on an empty page, so a truncated response would otherwise
# publish a release and, worse, stamp every missing case as vanished.
FEED_COUNT_TOLERANCE = 0.01

LOCATIONIQ_REVERSE_URL = "https://us1.locationiq.com/v1/reverse"
LOCATIONIQ_GEOCODE_SLEEP = 1
COORD_PRECISION = 4  # ~10 meter
COORD_COLUMNS = ("full_lat", "full_lon", "rounded_lat", "rounded_lon")

USABLE_CASE_THRESHOLD_FIELDS = ["TITLE", "DESCRIPTION"]

# Stamped into PRAGMA user_version. The `cases` schema is declared once, in
# create_db; bump this only when that declaration changes, and add the matching
# step to MIGRATIONS so DBs already in the wild can be carried forward.
SCHEMA_VERSION = 5

# The `cases` schema, declared once: every column in table order, with its SQL
# type. create_db renders this into the CREATE TABLE, the migration guard derives
# its required set from it, and the test fixtures build their throwaway tables
# from the same keys. Adding a column is one entry here (plus a MIGRATIONS step,
# below, so DBs already in the wild can reach it).
CASE_COLUMNS = {
    "id": "INTEGER PRIMARY KEY",
    "work_type": "TEXT",
    "title": "TEXT",
    "start_date": "TEXT",
    "end_date": "TEXT",
    "description": "TEXT",
    "status": "TEXT",
    "global_id": "TEXT",
    "approval_status": "TEXT",
    "location": "TEXT",
    "county": "TEXT",
    "reference_num": "TEXT",
    "boil_water_notice": "INTEGER",
    "traffic_disruptions": "INTEGER",
    "pollution": "INTEGER",
    "water_outage": "INTEGER",
    "do_not_drink": "INTEGER",
    "discolouration": "INTEGER",
    "reduced_pressure": "INTEGER",
    "water_restrictions": "INTEGER",
    "work_category": "TEXT",
    "first_seen": "TEXT",
    "last_seen": "TEXT",
    "closed_at": "TEXT",
    "first_start_date": "TEXT",
    "vanished_at": "TEXT",
    "lifted_at": "TEXT",
    "full_lat": "REAL NOT NULL",
    "full_lon": "REAL NOT NULL",
    "rounded_lat": "REAL NOT NULL",
    "rounded_lon": "REAL NOT NULL",
}

# Derived or stamped by this pipeline rather than fed by the ArcGIS response, so
# they carry no value in a mapped case and are never part of the INSERT's value
# tuple. store_cases sets first_seen / last_seen / closed_at / first_start_date
# explicitly; backfill fills work_category and lifted_at.
STAMPED_CASE_COLUMNS = frozenset(
    {"work_category", "first_seen", "last_seen", "closed_at", "first_start_date", "vanished_at", "lifted_at"}
)

# The columns fed straight from the feed, in table order. This is the INSERT's
# column list and the source of its placeholders, so its order is load-bearing.
DB_CASE_COLUMNS = [c for c in CASE_COLUMNS if c not in STAMPED_CASE_COLUMNS]

# v(n-1) -> v(n), as {version: {column: decl}}. Additive nullable columns only:
# SQLite adds those without rewriting a single row, which is what keeps the
# 20MB release DB migratable in place. Anything that would rewrite or drop data
# does not belong here — that is a rebuild, and rebuilds cost the accumulated
# archive (cases the feed no longer serves, and the geocode cache).
MIGRATIONS = {
    2: {"closed_at": "TEXT"},
    3: {"first_start_date": "TEXT"},
    4: {"vanished_at": "TEXT"},
    5: {"lifted_at": "TEXT"},
}

# V1 is the floor: a DB carrying these is structurally sound and can be migrated
# forward, whatever it is stamped. A DB missing any of them predates the archive
# and is a rebuild, not a migration. It is the declared schema minus everything
# MIGRATIONS knows how to add, so a new column lands on the right side of the
# floor by construction rather than by being remembered.
_MIGRATED_COLUMNS = {column for step in MIGRATIONS.values() for column in step}
V1_CASE_COLUMNS = set(CASE_COLUMNS) - _MIGRATED_COLUMNS
REQUIRED_CASE_COLUMNS = set(CASE_COLUMNS)


def cases_ddl(sql_type=None):
    """The CREATE TABLE body for `cases`, from the single column declaration.

    `sql_type(name, declared)` may rewrite a column's SQL type — the test
    fixtures relax everything to TEXT so a throwaway record of Nones does not
    trip `REAL NOT NULL`. It cannot change the set of columns or their order,
    which always come from CASE_COLUMNS, and it is applied per column as the
    string is built so there is no snapshot to go stale.
    """
    sql_type = sql_type or (lambda name, declared: declared)
    return ",\n                ".join(f"{name} {sql_type(name, declared)}" for name, declared in CASE_COLUMNS.items())


FIELD_MAP = {
    "OBJECTID": "id",
    "WORKTYPE": "work_type",
    "TITLE": "title",
    "STARTDATE": "start_date",  # low trust - start / end often ~60s apart
    "ENDDATE": "end_date",  # low trust - start / end often ~60s apart
    "DESCRIPTION": "description",
    "STATUS": "status",
    "GLOBALID": "global_id",
    "APPROVALSTATUS": "approval_status",
    "LOCATION": "location",
    "COUNTY": "county",
    "REFERENCENUM": "reference_num",
    "BOILWATERNOTICE": "boil_water_notice",
    "TRAFFICDISRUPTIONS": "traffic_disruptions",
    "POLLUTION": "pollution",
    "WATEROUTAGE": "water_outage",
    "DONOTDRINK": "do_not_drink",
    "DISCOLOURATION": "discolouration",
    "REDUCEDPRESSURE": "reduced_pressure",
    "WATERRESTRICTIONS": "water_restrictions",
    # The ones below are used so seldomly that they aren't worth mapping
    # "CONTACTDETAILS": "contact_details",
    # "AFFECTEDPREMISES": "affected_premises",
    # "TRAFFICIMPLICATIONS": "traffic_implications",
    # "CREATEDBY": "created_by",
    # "CREATEDATE": "create_date",
    # "LASTEDITOR": "last_editor",
    # "LASTUPDATE": "last_update",
    # "PRIORITY": "priority",
    # "PROJECTNUMBER": "project_number",
    # "PROJECT": "project",
}


def require_api_key():
    load_dotenv(Path(".env"))
    api_key = os.getenv("LOCATIONIQ_API_KEY")
    if not api_key:
        raise RuntimeError("LOCATIONIQ_API_KEY not set, check your .env file")
    return api_key


def feed_count(session):
    params = {"where": "1=1", "returnCountOnly": "true", "f": "json"}
    resp = session.get(ARCGIS_QUERY_URL, params=params, timeout=DEFAULT_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        raise RuntimeError(f"ArcGIS error on count: {data['error']}")
    return data["count"]


@contextmanager
def cases_table(db_path):
    """(read-only connection, cases columns), or (None, set()) while db_path holds
    no cases table (geocode_all can create the file before create_db has run)."""
    if not db_path.exists():
        yield None, set()
        return
    conn = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(cases)")}
        yield (conn if columns else None), columns
    finally:
        conn.close()


def unvanished_cases(db_path=DB_PATH):
    """Rows store_cases would stamp vanished if the download held none of them."""
    with cases_table(db_path) as (conn, columns):
        if conn is None:
            return 0
        live = " WHERE vanished_at IS NULL" if "vanished_at" in columns else ""
        return conn.execute(f"SELECT COUNT(*) FROM cases{live}").fetchone()[0]


def check_download_complete(features, expected, unvanished=0):
    if len(features) < expected * (1 - FEED_COUNT_TOLERANCE):
        raise RuntimeError(
            f"downloaded {len(features)} cases but the feed reports {expected}; "
            "refusing to build from a truncated download"
        )
    # the tolerance passes 0 of 0, and an empty download stamps every stored case vanished
    if unvanished and not features:
        raise RuntimeError(
            f"the download is empty (the feed reports {expected}) but the DB holds "
            f"{unvanished} cases not yet vanished; refusing to stamp them all"
        )


def download_cases(session):
    all_features = []
    # By key, not offset: a row deleted mid-download shifts every later offset,
    # and a server maxRecordCount below the page size drops rows at each page.
    last_id = -1

    while True:
        params = {
            "where": f"OBJECTID > {last_id}",
            "outFields": "*",
            "orderByFields": "OBJECTID",
            "resultRecordCount": ARCGIS_PAGE_SIZE,
            "f": "json",
        }

        resp = session.get(ARCGIS_QUERY_URL, params=params, timeout=DEFAULT_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()

        if "error" in data:
            raise RuntimeError(f"ArcGIS error after OBJECTID {last_id}: {data['error']}")

        features = data.get("features", [])
        if not features:
            break

        ids = [(f.get("attributes") or {}).get("OBJECTID") for f in features]
        # key paging is only sound on ids strictly above the last page's, in order
        if None in ids or not all(a < b for a, b in pairwise([last_id, *ids])):
            raise RuntimeError(
                f"ArcGIS page after OBJECTID {last_id} is not strictly ascending: "
                f"{ids[:5]}{'...' if len(ids) > 5 else ''}"
            )
        all_features.extend(features)
        print(f"Fetched {len(all_features)}")

        if not data.get("exceededTransferLimit", False):
            break

        last_id = ids[-1]
        time.sleep(ARCGIS_PAGE_SLEEP)

    print(f"Done: {len(all_features)} records")
    return all_features


def read_arcgis_cases():
    return json.loads(CASES_RAW_PATH.read_text())


def read_mapped_cases():
    return json.loads(CASES_MAPPED_PATH.read_text())


def map_cases(cases_to_map):
    """Map raw ArcGIS features to flat case dicts.

    Returns (mapped_cases, skipped_ids) and performs no I/O.
    """
    skipped = []

    transformer = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)

    all_cases = []
    for case in cases_to_map:
        attrs = case["attributes"]

        if not _is_usable_case(attrs):
            skipped.append(attrs.get("OBJECTID"))
            continue

        # attrs.get: a feature missing a field entirely maps to None rather
        # than producing a case dict with missing keys (which would KeyError
        # later in store_cases). The feed uses '' and null interchangeably;
        # normalise to None so DB queries only need one representation.
        mapped_case = {
            mapped: (None if attrs.get(source) == "" else attrs.get(source)) for source, mapped in FIELD_MAP.items()
        }

        mapped_case["start_date"] = _epoch_ms_to_iso(mapped_case["start_date"])
        mapped_case["end_date"] = _epoch_ms_to_iso(mapped_case["end_date"])

        # ArcGIS omits `geometry` for a null shape, or writes an empty point as
        # "NaN"; restore_pins settles both
        geometry = case.get("geometry") or {}
        x, y = _coordinate(geometry.get("x")), _coordinate(geometry.get("y"))
        if x is None or y is None:
            mapped_case.update(dict.fromkeys(COORD_COLUMNS))
        else:
            lon, lat = transformer.transform(x, y)
            mapped_case["full_lat"] = lat
            mapped_case["full_lon"] = lon
            mapped_case["rounded_lat"] = round(lat, COORD_PRECISION)
            mapped_case["rounded_lon"] = round(lon, COORD_PRECISION)

        if mapped_case["county"] == "Dnegal":
            mapped_case["county"] = "Donegal"

        # titles frequently carry leading/trailing whitespace in the feed;
        # trim so the stored value is clean and category matching is exact
        title = (mapped_case["title"] or "").strip()
        mapped_case["title"] = title or "unknown"

        all_cases.append(mapped_case)

    return all_cases, skipped


def _coordinate(value):
    try:
        value = float(value)
    except TypeError, ValueError:
        return None
    return value if math.isfinite(value) else None


def restore_pins(cases, db_path=DB_PATH):
    """(cases, unplaced ids): a pinless case gets its stored pin or is set aside.
    See notes/data-quality.md, "A feature with no pin" (2026-09-24)."""
    missing = [c["id"] for c in cases if c["full_lat"] is None]
    if not missing:
        return cases, []
    stored = {}
    with cases_table(db_path) as (conn, _):
        if conn is not None:
            marks = ", ".join("?" * len(missing))
            rows = conn.execute(
                f"SELECT id, {', '.join(COORD_COLUMNS)} FROM cases WHERE id IN ({marks})",
                missing,
            )
            stored = {row[0]: dict(zip(COORD_COLUMNS, row[1:], strict=True)) for row in rows}
    kept, unplaced = [], []
    for case in cases:
        if case["full_lat"] is not None:
            kept.append(case)
        elif case["id"] in stored:
            kept.append(case | stored[case["id"]])
        else:
            unplaced.append(case["id"])
    return kept, unplaced


def _epoch_ms_to_iso(epoch_ms):
    if epoch_ms is None:
        return None
    return datetime.fromtimestamp(epoch_ms / 1000, tz=UTC).isoformat()


# this many failures in a row means the service is down, not that a handful
# of individual coords are ungeocodable
GEOCODE_CIRCUIT_BREAKER = 10

_GEOCODE_INSERT = """
    INSERT OR REPLACE INTO geocode_cache (
        rounded_lat, rounded_lon, display_name,
        road, town, village, hamlet, suburb, city_district,
        county, postcode, city, municipality, region, raw_json
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def geocode_all(cases_to_geocode, api_key, db_path=DB_PATH, session=None):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    session = session or make_session()

    with sqlite3.connect(db_path) as conn:
        _create_geocode_cache_table(conn)

        # placeholder rows from earlier failures don't count as done, so
        # they get retried (and replaced, via INSERT OR REPLACE) each run
        rows = conn.execute("""
            SELECT rounded_lat, rounded_lon FROM geocode_cache
            WHERE json_extract(raw_json, '$.geocode_failed') IS NULL
        """)
        done = {(row[0], row[1]) for row in rows}
        print(f"{len(done)} coords already geocoded, resuming")

        unique_coords = {(c["rounded_lat"], c["rounded_lon"]) for c in cases_to_geocode}
        remaining = unique_coords - done
        print(f"{len(remaining)} coords left to geocode")

        failed = []
        consecutive_failures = 0
        for lat, lon in remaining:
            try:
                result = call_locationiq(session, lat, lon, api_key)
            except requests.RequestException as error:
                consecutive_failures += 1
                if consecutive_failures >= GEOCODE_CIRCUIT_BREAKER:
                    raise RuntimeError(
                        f"{consecutive_failures} geocode failures in a row — the "
                        f"geocoding service looks down, failing the build. Last error: {error}"
                    ) from error
                print(f"Failed at ({lat}, {lon}), storing a placeholder: {error}")
                failed.append((lat, lon))
                conn.execute(_GEOCODE_INSERT, geocode_failure_row(lat, lon, error))
            else:
                consecutive_failures = 0
                conn.execute(_GEOCODE_INSERT, geocode_cache_row(lat, lon, result))

            conn.commit()
            time.sleep(LOCATIONIQ_GEOCODE_SLEEP)

        if failed:
            print(
                f"{len(failed)} coord(s) have a placeholder geocode row (location "
                f"unknown) and will be retried on the next run: {failed}"
            )


def geocode_failure_row(lat, lon, error):
    """A row that satisfies the cases FK but is recognisably not a real
    geocode result, so the next run retries it."""
    return (lat, lon) + (None,) * 12 + (json.dumps({"geocode_failed": str(error)}),)


def geocode_cache_row(lat, lon, result):
    address = result.get("address", {})
    return (
        lat,
        lon,
        result.get("display_name"),
        address.get("road"),
        address.get("town"),
        address.get("village"),
        address.get("hamlet"),
        address.get("suburb"),
        address.get("city_district"),
        address.get("county"),
        address.get("postcode"),
        address.get("city"),
        address.get("municipality"),
        address.get("region"),
        json.dumps(result),
    )


def call_locationiq(session, lat, lon, api_key):
    # rate limiting and transient errors are retried by the session's
    # Retry adapter (see make_session), which honours Retry-After on 429
    params = {"key": api_key, "lat": lat, "lon": lon, "format": "json"}
    resp = session.get(LOCATIONIQ_REVERSE_URL, params=params, timeout=DEFAULT_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _create_geocode_cache_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS geocode_cache (
            rounded_lat REAL NOT NULL,
            rounded_lon REAL NOT NULL,
            display_name TEXT,
            road TEXT,
            town TEXT,
            village TEXT,
            hamlet TEXT,
            suburb TEXT,
            city_district TEXT,
            county TEXT,
            postcode TEXT,
            city TEXT,
            municipality TEXT,
            region TEXT,
            raw_json TEXT NOT NULL,
            PRIMARY KEY (rounded_lat, rounded_lon)
        )
    """)


def create_db(cases, db_path=DB_PATH):
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")

        _create_geocode_cache_table(conn)

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS cases (
                {cases_ddl()},
                FOREIGN KEY (rounded_lat, rounded_lon)
                    REFERENCES geocode_cache (rounded_lat, rounded_lon)
            )
        """)

        check_schema_version(conn, db_path)
        vanished = store_cases(conn, cases)
        if vanished:
            # a purge is invisible otherwise: the 2026-08-10 one dropped 9,052
            # cases and was found a month later
            print(f"{vanished} cases stamped vanished: the feed no longer serves them")


def check_schema_version(conn, db_path=DB_PATH):
    """Runs every build, carrying an older DB forward through MIGRATIONS to the
    schema declared in CREATE TABLE above. Migration is deliberately narrow —
    additive nullable columns only — and a DB missing a V1 column predates the
    archive entirely, so it is rejected rather than migrated: keep a copy
    before rebuilding, since a rebuild costs every case the feed has dropped.

    DBs built before versioning began carry user_version 0 but are structurally
    v1, so they migrate from the v1 floor like any other."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"{db_path} is schema v{version}, newer than this code's v{SCHEMA_VERSION}. Update the package."
        )

    columns = {row[1] for row in conn.execute("PRAGMA table_info(cases)")}
    missing = V1_CASE_COLUMNS - columns
    if missing:
        raise RuntimeError(
            f"{db_path} is schema v{version} and is missing {sorted(missing)}. "
            f"This code declares v{SCHEMA_VERSION} and migrates only from v1. Move "
            "the old DB aside and rebuild from the feed with `uv run uisce-pipeline`."
        )

    # v0 is structurally v1, so it starts from the same rung. A freshly created
    # DB already declares every column, so each step no-ops on it — that is why
    # the guard is per-column rather than per-version.
    for target in range(max(version, 1) + 1, SCHEMA_VERSION + 1):
        for column, decl in MIGRATIONS[target].items():
            if column not in columns:
                conn.execute(f"ALTER TABLE cases ADD COLUMN {column} {decl}")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def store_cases(conn, cases, now=None):
    cur = conn.cursor()
    now = now or datetime.now(UTC).isoformat(timespec="seconds")

    placeholders = ", ".join("?" * len(DB_CASE_COLUMNS))
    columns = ", ".join(DB_CASE_COLUMNS)
    updates = ", ".join(f"{c} = excluded.{c}" for c in DB_CASE_COLUMNS if c != "id")

    rows = [tuple(record[col] for col in DB_CASE_COLUMNS) + (now, now, record["start_date"]) for record in cases]

    # upsert rather than INSERT OR REPLACE so an existing row's first_seen
    # survives; last_seen advances on every download that includes the case.
    #
    # closed_at stamps this build's first observation of the case leaving
    # Open — see notes/data-quality.md ("closed_at is a floor") for what that
    # means, why NULL is ambiguous, and its limits.
    #
    # SQLite evaluates every SET expression against the pre-update row, so
    # `cases.status` here is the previous status even though `{updates}` also
    # assigns it. `IS` / `IS NOT` are the null-safe comparisons: some rows carry
    # a NULL status, and `!= 'Open'` would silently yield NULL for those.
    closed_at = (
        "closed_at = CASE"
        "  WHEN excluded.status IS 'Open' THEN NULL"
        "  WHEN cases.status IS 'Open' THEN excluded.last_seen"
        "  ELSE cases.closed_at"
        " END"
    )
    # start_date is the feed's STARTDATE, and the feed re-stamps it in place when
    # a notice is edited — usually forwards, past the works it describes, which
    # is what produces the negative-span family (notes/data-quality.md,
    # 2026-07-20). `{updates}` overwrites start_date on every download, so the
    # original is lost unless it is kept here.
    #
    # COALESCE, not MIN: first observed, never earliest seen. A backward re-stamp
    # is as real as a forward one (case 238140 moved -30 days), and taking the
    # minimum would let one install a bogus early start and inflate the duration.
    # That rule was measured and rejected; see the same section.
    #
    # This is an instrument, not yet an input: nothing computes a duration from
    # it. build.py's first_start_date_per_case already pins the start seen at the
    # first *inference*, and can only witness a re-stamp when the description
    # changed too — stamping at download time is what closes that gap, and it
    # needs history behind it before it can say anything.
    first_start = "first_start_date = COALESCE(cases.first_start_date, excluded.start_date)"
    cur.executemany(
        f"INSERT INTO cases ({columns}, first_seen, last_seen, first_start_date) "
        f"VALUES ({placeholders}, ?, ?, ?) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}, "
        f"last_seen = excluded.last_seen, {closed_at}, {first_start}, vanished_at = NULL",
        rows,
    )
    # A case the feed has dropped can never send the status transition closed_at
    # waits for, so its disappearance is the only close it will ever have. Only
    # safe behind check_download_complete: a short download is not a purge.
    cur.execute("CREATE TEMP TABLE IF NOT EXISTS downloaded (id INTEGER PRIMARY KEY)")
    cur.execute("DELETE FROM downloaded")
    cur.executemany("INSERT INTO downloaded VALUES (?)", [(r["id"],) for r in cases])
    cur.execute(
        "UPDATE cases SET vanished_at = ? WHERE vanished_at IS NULL AND id NOT IN (SELECT id FROM downloaded)",
        (now,),
    )
    vanished = cur.rowcount
    cur.execute("DROP TABLE downloaded")
    return vanished


def _is_usable_case(attrs):
    return any(attrs.get(f) for f in USABLE_CASE_THRESHOLD_FIELDS)


# Titles are structured "Category – County"; each rule normalises the category
# to a stable work_category slug and carries a work_type policy — Planned/
# Unplanned overrides the feed, None leaves it as reported. See
# notes/data-quality.md ("work_category and work_type derivation") for why.
# This is the single categorisation mechanism; there is no separate fill tier.
@dataclass(frozen=True)
class CategoryRule:
    slug: str
    work_type: str | None
    # normalised category strings (lowercase, single-spaced) that map here
    variants: tuple[str, ...]


CATEGORY_RULES = (
    CategoryRule(
        "burst_main",
        "Unplanned",
        ("burst water main", "burst water mains", "burst main"),
    ),
    CategoryRule(
        "essential_works",
        "Planned",
        (
            "essential works",
            "essential maintenance works",
            "essential maintrnance works",  # the feed's own typo, twice
            "maintenance works",
        ),
    ),
    CategoryRule(
        "leak_detection",
        "Planned",
        ("leak detection works", "leak detection/step testing", "step testing works"),
    ),
    CategoryRule(
        "mains_flushing",
        "Planned",
        ("mains flushing", "main flushing", "mains flushing works"),
    ),
    CategoryRule(
        "boil_notice_issued",
        "Unplanned",
        ("boil water notice",),
    ),
    CategoryRule(
        "boil_notice_lifted",
        "Unplanned",
        ("lifting of boil water notice", "lifting of the boil water notice"),
    ),
    CategoryRule(
        "valve_installation",
        "Planned",
        ("valve installation", "valve installation works"),
    ),
    CategoryRule(
        "valve_repair",
        "Unplanned",
        (
            "valve repair works",
            "valve repair",
            "valve replacement works",
            "valve replacement",
            # a failure is nearer pump_failure in spirit, but this rule already
            # forces Unplanned and is in REPAIR_CATS, so classify() agrees either
            # way — one fewer slug to maintain
            "valve failure",
        ),
    ),
    CategoryRule(
        "water_conservation",
        "Unplanned",  # supply-shortage restrictions, not deliberate works
        (
            "water conservation restrictions",
            "water conservation",
            "water conservation/restrictions",
            "water conservation works",
            # the singular spellings are the common ones in the feed and were
            # missing, so 19 restriction notices carried no slug and accrued as
            # hard outages — see notes/data-quality.md
            "water conservation/restriction",
            "water conservation restriction",
        ),
    ),
    CategoryRule(
        "hydrant_repair",
        "Unplanned",
        (
            "hydrant repair works",
            "hydrant repair",
            "hydrant replacement works",
            "fire hydrant replacement",
        ),
    ),
    CategoryRule(
        "hydrant_installation",
        "Planned",
        ("hydrant installation works",),
    ),
    CategoryRule(
        "meter_installation",
        "Planned",
        ("meter installation works", "meter installation", "meter exchange works"),
    ),
    CategoryRule(
        "new_connection",
        "Planned",
        ("new connection works", "new connections", "mains tie-in"),
    ),
    CategoryRule(
        "pump_station_interruption",
        "Unplanned",  # "interruption" family, like reservoir/WTP interruption
        ("pump station interruption",),
    ),
    CategoryRule(
        "pump_failure",
        "Unplanned",
        ("pump failure", "pump failure issue"),
    ),
    CategoryRule(
        "pump_repair",
        "Unplanned",
        ("pump repair works", "pump repair"),
    ),
    CategoryRule(
        "pump_installation",
        "Planned",
        ("pump installation works",),
    ),
    CategoryRule(
        "discolouration",
        "Unplanned",
        ("discolouration", "discoloration"),  # the feed uses both spellings
    ),
    CategoryRule(
        "low_pressure",
        "Unplanned",
        ("low pressure",),
    ),
    CategoryRule(
        "consumption_notice_issued",
        "Unplanned",
        ("do not consume", "do not consume notice"),
    ),
    CategoryRule(
        "investigation",
        "Unplanned",
        ("investigation works", "under investigation"),
    ),
    CategoryRule(
        "mains_rehabilitation",
        "Planned",
        ("mains rehabilitation works", "mains rehabilitation"),
    ),
    CategoryRule(
        "reservoir_interruption",
        "Unplanned",  # "interruption" family; 131/2 in the feed
        ("reservoir interruption",),
    ),
    CategoryRule(
        # deliberately not reservoir_interruption: the feed's title grammar
        # reserves "Interruption" for lost supply, so cleaning and upgrade works
        # on a reservoir are works, and must not accrue downtime
        "reservoir_works",
        None,
        ("reservoir works", "reservoir cleaning", "reservoir upgrade works"),
    ),
    CategoryRule(
        "water_treatment_plant_interruption",
        "Unplanned",  # "interruption" family; 58/1 in the feed
        ("water treatment plant interruption", "a water treatment plant interruption"),
    ),
    CategoryRule(
        # likewise: an upgrade is not an interruption, and must not land in
        # HARD_CATS by sharing a slug with one
        "water_treatment_plant_upgrade",
        "Planned",
        ("water treatment plant upgrade",),
    ),
    CategoryRule(
        # the lift is good news, like boil_notice_lifted; site.py ignores both.
        # The "notice" spelling must be listed before consumption_notice_issued
        # can claim it: one case was stored as an *issued* do-not-consume notice,
        # inverting its meaning and knocking a grade off Cork.
        "consumption_notice_lifted",
        "Unplanned",
        ("lifting of do not consume", "lifting of do not consume notice"),
    ),
    # slug-only: the category is clear but planned vs unplanned genuinely isn't,
    # so work_type is left as the feed reported it
    CategoryRule(
        "mains_repair",
        None,
        (
            "mains repair works",
            "mains repair",
            "mains repair work",
            "mains repairs works",
            "main repair works",
        ),
    ),
    CategoryRule(
        "power_outage",
        None,
        ("power outage",),
    ),
)

_RULE_BY_VARIANT = {variant: rule for rule in CATEGORY_RULES for variant in rule.variants}

# titles use an en-dash or hyphen between category and county, inconsistently,
# and the space beside it lands on either side or both ("...Works– Roscommon",
# "...Works -Meath"). A dash with no whitespace at all must not split, or
# "mains tie-in" and "supply re-direction" lose their tails.
_TITLE_CATEGORY_SPLIT = re.compile(r"\s+[–-]\s*|\s*[–-]\s+")


def _normalise_category(category):
    return " ".join(category.lower().split())


def _title_category(title):
    if not title:
        return None
    return _normalise_category(_TITLE_CATEGORY_SPLIT.split(title, maxsplit=1)[0])


def classify_category(title):
    """Return the CategoryRule for a title, or None if no known rule matches."""
    return _RULE_BY_VARIANT.get(_title_category(title))


def normalise_legacy_empty_strings(conn):
    """map_cases normalises '' to NULL for cases still in the feed, but rows
    that dropped out of the feed before that normalisation existed are never
    remapped, so clean them up in the DB directly."""
    for column in ("work_type", "status"):
        conn.execute(f"UPDATE cases SET {column} = NULL WHERE {column} = ''")


def trim_titles(conn):
    """map_cases trims titles for rows still in the feed; rows that dropped out
    before trimming existed keep their untrimmed title, so clean them in the DB
    too. (Category matching normalises whitespace regardless; this is for the
    stored value.)"""
    conn.execute("UPDATE cases SET title = trim(title) WHERE title != trim(title)")


def unmatched_categories(conn):
    """Counter of title prefixes no CategoryRule claims, commonest first.

    An unmatched title gets work_category = NULL, which classify() reads as
    "not a disruption" and silently drops from the metrics — see
    notes/data-quality.md ("A missing variant was silently inventing supply
    outages") for why this must be printed on every backfill rather than
    handled as a one-off cleanup.
    """
    counts = Counter(
        prefix
        for (title,) in conn.execute("SELECT title FROM cases")
        if classify_category(title) is None and (prefix := _title_category(title))
    )
    return counts


UNMATCHED_SHOWN = 15


def stamp_lifted_at(conn):
    """Stamp the build that first saw a standing notice retitled as its own lift,
    and clear the stamp from one whose title is no longer a lift.

    The feed edits the notice in place and leaves start_date at the issue, so
    this is the only record of when it was lifted. Runs before
    backfill_work_category, while work_category still holds the last build's.
    """
    rows = conn.execute("SELECT id, title, work_category, last_seen, lifted_at FROM cases").fetchall()
    updates = []
    for case_id, title, previous, last_seen, lifted_at in rows:
        rule = classify_category(title)
        if rule is None:
            continue
        is_lift = rule.slug in LIFT_CATEGORIES
        if is_lift and previous in LIFT_OF:
            updates.append((last_seen, case_id))
        elif lifted_at and not is_lift:
            updates.append((None, case_id))
    conn.executemany("UPDATE cases SET lifted_at = ? WHERE id = ?", updates)
    return sum(1 for lifted_at, _ in updates if lifted_at)


def backfill_lifted_at(conn, path=LIFTED_AT_PATH):
    """Fill lifted_at for the lifts made before the column existed, replayed
    from the published releases by uisce-replay-lifted-at."""
    with open(path, newline="") as file:
        replayed = [(row["lifted_at"], int(row["id"]), *LIFT_CATEGORIES) for row in csv.DictReader(file)]
    cursor = conn.executemany(
        "UPDATE cases SET lifted_at = ? WHERE id = ? AND lifted_at IS NULL AND work_category IN (?, ?)", replayed
    )
    return cursor.rowcount


def backfill_work_category(conn):
    """Derive work_category from the title for every case matching a known
    CategoryRule. Pure normalisation of an existing column, so it lives in
    cases rather than inferred_cases.

    Only ever sets a slug, never clears one, so rule changes must be additive —
    the same discipline MIGRATIONS documents. Renaming a slug leaves stale
    values behind and needs its own migration."""
    rows = conn.execute("SELECT id, title FROM cases").fetchall()
    updates = [(rule.slug, case_id) for case_id, title in rows if (rule := classify_category(title))]
    conn.executemany("UPDATE cases SET work_category = ? WHERE id = ?", updates)

    unmatched = unmatched_categories(conn)
    if unmatched:
        print(f"{sum(unmatched.values())} cases with no category rule:")
        for prefix, count in unmatched.most_common(UNMATCHED_SHOWN):
            print(f"  {count:>4}x {prefix}")
    return len(updates)


def backfill_work_type(conn):
    """Override work_type from the title category: each CategoryRule with a
    definitive work_type sets it regardless of the feed value (a burst main is
    never planned). Rules with work_type=None give a slug but leave work_type
    untouched. Returns the number of rows changed."""
    rows = conn.execute("SELECT id, title, work_type FROM cases").fetchall()
    updates = [
        (rule.work_type, case_id)
        for case_id, title, work_type in rows
        if (rule := classify_category(title)) and rule.work_type and work_type != rule.work_type
    ]
    conn.executemany("UPDATE cases SET work_type = ? WHERE id = ?", updates)
    return len(updates)


# "may cause low pressure to Ballyduff and surrounding areas" — the notice
# describes reduced pressure and no loss of supply. The far commoner
# "...low pressure AND supply disruptions to..." (100 cases) is deliberately not
# matched: those announce both, and the supply loss is the part that accrues.
_PRESSURE_ONLY = re.compile(r"may cause (?:severe )?low pressure to\b", re.I)


def backfill_reduced_pressure(conn):
    """Set the reduced_pressure flag where the notice text says so and the feed
    did not. Returns the number of rows changed.

    Same principle as the work_type override above: the feed's own field is
    corrected from its own notice, where the notice is unambiguous — see
    notes/data-quality.md ("The notice title is not a reliable severity signal").

    Only ever sets the flag, never clears it, matching the additive discipline of
    every other backfill.
    """
    rows = conn.execute(
        "SELECT id, description FROM cases WHERE description IS NOT NULL AND COALESCE(reduced_pressure, 0) = 0"
    ).fetchall()
    updates = [(case_id,) for case_id, description in rows if _PRESSURE_ONLY.search(description)]
    conn.executemany("UPDATE cases SET reduced_pressure = 1 WHERE id = ?", updates)
    return len(updates)


def backfill_county(cases):
    with sqlite3.connect(DB_PATH) as conn:
        for case in cases:
            if not case.get("county"):
                row = conn.execute(
                    "SELECT county FROM geocode_cache WHERE rounded_lat = ? AND rounded_lon = ?",
                    (case["rounded_lat"], case["rounded_lon"]),
                ).fetchone()
                if row and row[0]:
                    case["county"] = row[0].removeprefix("County ")


def skip_geocoding(cases, db_path=DB_PATH):
    """Populate geocode_cache with placeholder rows instead of calling
    LocationIQ. Coords already cached are left untouched; any new coord gets
    the same placeholder a failed lookup would leave, which satisfies the cases
    FK and is retried on the next real run. Lets you rebuild the cases table
    against fresh source data (and re-apply the backfills) without spending
    geocoding calls."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        _create_geocode_cache_table(conn)
        cached = {(row[0], row[1]) for row in conn.execute("SELECT rounded_lat, rounded_lon FROM geocode_cache")}
        missing = {(c["rounded_lat"], c["rounded_lon"]) for c in cases} - cached
        conn.executemany(
            _GEOCODE_INSERT,
            [geocode_failure_row(lat, lon, "geocode skipped") for lat, lon in missing],
        )
    print(f"Skipped geocoding: {len(missing)} new coord(s) got placeholder rows")


def backfill(db_path=DB_PATH):
    """Re-derive the computed columns (trimmed title, lifted_at, work_category,
    work_type, reduced_pressure) on an existing DB. It reads only the DB and
    data/lifted_at.csv, with no download, mapping or geocoding, so it's safe to
    re-run after editing the category rules. The order matters:
    stamp_lifted_at reads the last build's category, and backfill_lifted_at
    the new one."""
    with sqlite3.connect(db_path) as conn:
        check_schema_version(conn, db_path)
        normalise_legacy_empty_strings(conn)
        trim_titles(conn)
        lifted = stamp_lifted_at(conn)
        categorised = backfill_work_category(conn)
        replayed = backfill_lifted_at(conn)
        overridden = backfill_work_type(conn)
        pressure = backfill_reduced_pressure(conn)
    print(f"Set work_category for {categorised} cases from title categories")
    print(f"Overrode work_type for {overridden} cases from title categories")
    if lifted or replayed:
        print(f"Stamped lifted_at for {lifted} notice(s) lifted since the last build, {replayed} from the replay")
    if pressure:
        print(f"Set reduced_pressure for {pressure} case(s) whose text describes pressure, not supply loss")


def run(skip_geocode=False):
    session = make_session()
    expected = feed_count(session)
    features = download_cases(session)
    check_download_complete(features, expected, unvanished_cases())
    CASES_RAW_PATH.parent.mkdir(parents=True, exist_ok=True)
    CASES_RAW_PATH.write_text(json.dumps(features, indent=2))

    mapped_cases, skipped = map_cases(read_arcgis_cases())
    if skipped:
        print(f"Skipped {len(skipped)} cases with no usable data: {skipped}")
    mapped_cases, unplaced = restore_pins(mapped_cases)
    if unplaced:
        # surfaced on the Actions run: these are live notices missing from the site
        print(f"::warning::{len(unplaced)} cases the feed has never pinned are left out until it does: {unplaced}")
    CASES_MAPPED_PATH.parent.mkdir(parents=True, exist_ok=True)
    CASES_MAPPED_PATH.write_text(json.dumps(mapped_cases, indent=2))

    if skip_geocode:
        skip_geocoding(mapped_cases)
    else:
        geocode_all(mapped_cases, require_api_key())
    backfill_county(mapped_cases)
    create_db(mapped_cases)

    backfill()


def main():
    parser = argparse.ArgumentParser(description="Build the uisce cases database.")
    parser.add_argument(
        "--skip-geocode",
        action="store_true",
        help="don't call LocationIQ; give new coordinates placeholder geocode rows "
        "(retried on the next real run). Rebuilds cases without spending calls.",
    )
    run(skip_geocode=parser.parse_args().skip_geocode)
