"""Shared paths and constants. Paths are relative to the working directory,
matching how the scripts have always been run (from the repo root)."""

import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Notices state wall-clock Irish local times. Both build.py (turning a reported
# end into a UTC instant) and site.py (expanding a recurring window) need it, and
# site.py importing it from build.py would invert the pipeline's direction.
DUBLIN = ZoneInfo("Europe/Dublin")

# The only recurrence value the extraction may claim. Shared vocabulary between
# build.py (which projects and lints it) and site.py (which expands it).
RECURRING = "daily"

# The wording the feed uses for a window repeating over a range of dates.
# Shared between site.py (severity classification) and rules.py (which
# abstains on it — the window *values* are what needed a language model, see
# site.py:recurring_events); rules.py importing it from site.py would invert
# the pipeline's direction, same as DUBLIN and RECURRING above.
RECURRENCE_TEXT = re.compile(r"\b(daily|nightly|each night|every night|each day|overnight (?:from|between))\b", re.I)


def describes_recurrence(description):
    """Whether a notice's own text announces a repeating window."""
    return bool(RECURRENCE_TEXT.search(re.sub(r"<[^>]+>", " ", description or "")))


# end_source values whose end is *observed* (works reported done) rather than
# *scheduled* (a plan that may or may not have been met). Only an observed end
# supports a claim about how long works actually took: scheduled ends still
# accrue disruption time, since a stated plan is the best interval available,
# but they stay out of the published median, which would otherwise mix a plan
# with an observation. Shared here for the same reason as RECURRING and DUBLIN:
# site.py importing it from build.py would invert the pipeline's direction.
# See notes/statuspage-methodology.md.
OBSERVED_END_SOURCES = {"completion_update"}

# The lift category that ends each kind of standing notice. Both kinds are
# published the same way: the issue cannot state its own end, and the lift
# arrives as a separate case with a fresh reference_num. Pairing consults only
# the matching kind, so a boil notice can never be closed by a do-not-consume
# lift that happens to name the same scheme.
LIFT_OF = {
    "boil_notice_issued": "boil_notice_lifted",
    "consumption_notice_issued": "consumption_notice_lifted",
}

# The site ignores a lift by its category and pairs it by its publication, so
# nothing reads an end extracted from one and inference.py never selects it.
LIFT_CATEGORIES = frozenset(LIFT_OF.values())

# The feed's start is hand-editable and one arrived as year 0206 (case 241224).
# Every reader of a start refuses one before this; notes/data-quality.md.
EARLIEST_START_YEAR = 2000


def plausible_start(start_date):
    return datetime.fromisoformat(start_date).year >= EARLIEST_START_YEAR


DB_PATH = Path("out/uisce.db")
CASES_RAW_PATH = Path("out/cases.json")
CASES_MAPPED_PATH = Path("out/cases_mapped.json")
JSONL_PATH = Path("data/inferred_end_times.jsonl")
SA_TOWNS_PATH = Path("data/sa_towns.csv")
WSZ_MAINS_PATH = Path("data/wsz_mains.csv")
WSZ_SHAPES_PATH = Path("data/wsz.geojson")
SITE_DIR = Path("out/site")

# Where the built site is published. Read by site.py for canonical URLs and the
# sitemap, both of which have to be absolute. Kept here as the single point of
# change: `github.io` is on the Public Suffix List, so the current host carries
# no ranking penalty, but every accrued link points at it and GitHub Pages
# cannot issue a 301 off it — so if the site ever does move to its own domain,
# this constant is the whole edit.
BASE_URL = "https://baz8080.github.io/uisce"

DEFAULT_TIMEOUT = 15


def make_session():
    session = requests.Session()
    session.headers.update({"User-Agent": "uisce/1.0 https://github.com/baz8080/uisce"})

    # transparent backoff-and-retry for transient failures; honours
    # Retry-After on 429/503, so no manual rate-limit handling needed
    retry = Retry(
        total=4,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session
