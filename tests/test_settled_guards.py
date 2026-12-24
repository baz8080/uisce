"""Guards for rows of CLAUDE.md's "Settled" table that no other test would
notice breaking. Each names the row it holds; the evidence is in notes/."""

import inspect
import json
import math
import posixpath
import re
import sqlite3
from pathlib import Path

import pytest
import statusui
from conftest import make_cases_table
from conftest import site_case as _case
from test_site import APP, NOW, TOWNS
from test_zone_pages import _write_zoned

from uisce import build, pipeline, site
from uisce.site import SUPPLY_CUTS, classify, count_grade, knocks_grade, resolve_case


class TestFirstInferenceStartIsPinned:
    """`start_date` is re-stamped in place by the feed; taking the minimum
    recorded start is explicitly rejected (data-quality.md, 2026-07-20)."""

    FIRST = "2026-06-01T09:00:00+00:00"
    BACKWARD_RESTAMP = "2026-05-01T09:00:00+00:00"

    def _inference(self, inferred_at, start_date):
        return {
            "case_id": 1,
            "description_hash": "h",
            "start_date": start_date,
            "model": "rules",
            "prompt_version": 3,
            "notes": None,
            "end_source": "completion_update",
            "local_date": "2026-06-02",
            "local_time": "10:00",
            "inferred_at": inferred_at,
        }

    def test_build_stores_and_measures_from_the_first_inference_start(self, tmp_path, monkeypatch):
        jsonl = tmp_path / "inferred.jsonl"
        jsonl.write_text(
            "".join(
                json.dumps(r) + "\n"
                for r in [
                    self._inference("2026-06-05T12:00:00+00:00", self.BACKWARD_RESTAMP),
                    self._inference("2026-06-01T12:00:00+00:00", self.FIRST),
                ]
            )
        )
        db = tmp_path / "uisce.db"
        with sqlite3.connect(db) as conn:
            make_cases_table(conn)
            conn.execute(
                "INSERT INTO cases (id, description, status, start_date) VALUES (1, 'x', 'Closed', ?)",
                (self.BACKWARD_RESTAMP,),
            )
        monkeypatch.setattr(build, "JSONL_PATH", jsonl)
        monkeypatch.setattr(build, "DB_PATH", db)

        build.run()

        with sqlite3.connect(db) as conn:
            start, seconds = conn.execute(
                "SELECT end_input_start_date, notice_to_end_seconds FROM inferred_cases"
            ).fetchone()
        assert start == self.FIRST
        # 10:00 IST on 2 June is 09:00 UTC, a day after the pinned start
        assert seconds == 24 * 3600

    def test_the_site_dates_the_event_from_the_pinned_start(self):
        # the feed later moved start_date a month back; the site must not follow
        row = _case(
            start_date=self.BACKWARD_RESTAMP,
            end_input_start_date=self.FIRST,
            notice_to_end_seconds=24 * 3600.0,
            end_local_date="2026-06-02",
            end_local_time="10:00",
        )
        case = resolve_case(row, {}, NOW)
        assert case.start == site.parse_dt(self.FIRST)
        assert case.intervals[0][0] == site.parse_dt(self.FIRST)


class TestShortDownloadNeverReachesTheDb:
    """The vanished_at stamp is safe only behind FEED_COUNT_TOLERANCE
    (data-quality.md, "Cases that vanish from the feed", 2026-09-05)."""

    def _run(self, tmp_path, monkeypatch, downloaded):
        created = []
        monkeypatch.setattr(pipeline, "make_session", lambda: None)
        monkeypatch.setattr(pipeline, "feed_count", lambda session: 1000)
        monkeypatch.setattr(pipeline, "download_cases", lambda session: [{}] * downloaded)
        monkeypatch.setattr(pipeline, "CASES_RAW_PATH", tmp_path / "raw.json")
        monkeypatch.setattr(pipeline, "CASES_MAPPED_PATH", tmp_path / "mapped.json")
        monkeypatch.setattr(pipeline, "map_cases", lambda features: ([], []))
        monkeypatch.setattr(pipeline, "skip_geocoding", lambda cases: None)
        monkeypatch.setattr(pipeline, "backfill_county", lambda cases: None)
        monkeypatch.setattr(pipeline, "create_db", lambda cases: created.append(cases))
        monkeypatch.setattr(pipeline, "backfill", lambda: None)
        return created

    FLOOR = math.ceil(1000 * (1 - pipeline.FEED_COUNT_TOLERANCE))

    def test_a_short_download_raises_before_create_db(self, tmp_path, monkeypatch):
        created = self._run(tmp_path, monkeypatch, downloaded=self.FLOOR - 1)
        with pytest.raises(RuntimeError, match="truncated download"):
            pipeline.run(skip_geocode=True)
        assert created == []
        assert not (tmp_path / "raw.json").exists()

    def test_a_download_within_tolerance_reaches_create_db(self, tmp_path, monkeypatch):
        created = self._run(tmp_path, monkeypatch, downloaded=self.FLOOR)
        pipeline.run(skip_geocode=True)
        assert created == [[]]


METHOD_DOC = Path(__file__).resolve().parents[1] / "docs" / "methodology.md"


def test_the_method_page_states_the_cuts_count_grade_uses():
    """The method left the site for docs/methodology.md, where nothing else checks it."""
    rows = [f"| {letter} | fewer than {cut:g} |" for letter, cut in zip("ABCDE", SUPPLY_CUTS, strict=True)]
    rows.append(f"| F | {SUPPLY_CUTS[-1]:g} or more |")
    lines = METHOD_DOC.read_text().splitlines()
    assert [row for row in rows if row not in lines] == []


def test_the_site_links_the_method_page_and_its_headings():
    links = re.findall(r"github\.com/baz8080/uisce/blob/main/([\w/.-]+\.md)(?:#([\w-]+))?", APP)
    assert links and {path for path, _ in links} == {"docs/methodology.md"}
    headings = re.findall(r"^#+ (.+)$", METHOD_DOC.read_text(), re.M)
    anchors = {re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-") for heading in headings}
    assert [anchor for _, anchor in links if anchor and anchor not in anchors] == []


def test_the_printed_grade_legend_matches_count_grade():
    legend = re.search(r'<ul class="grades">(.*?)</ul>', site.SITE_HTML.read_text(), re.S)
    items = re.findall(
        r'<span class="gradechip g-([A-F])">\1</span>\s*(fewer than|)\s*([\d.]+)( or more|)',
        legend.group(1),
    )
    assert [letter for letter, *_ in items] == list("ABCDEF")
    for (letter, fewer, cut, more), bound in zip(items[:-1], SUPPLY_CUTS, strict=True):
        assert (fewer, more) == ("fewer than", "")
        assert float(cut) == bound
        assert count_grade(bound - 0.01) == letter
        assert count_grade(bound) != letter
    letter, fewer, cut, more = items[-1]
    assert (letter, fewer, more) == ("F", "", " or more")
    assert float(cut) == SUPPLY_CUTS[-1] and count_grade(float(cut)) == "F"


class TestInitialBudget:
    """frontend-notes.md, "The county's own data left data.js" (amended 2026-12-16)."""

    def _run(self, tmp_path, monkeypatch, initial, argv=()):
        monkeypatch.setattr(site.TownLookup, "from_csv", lambda *a: TOWNS)
        monkeypatch.setattr(site, "read_cases", lambda: ([_case()], NOW))
        monkeypatch.setattr(site, "SITE_DIR", tmp_path)
        monkeypatch.setattr(statusui, "size_report", lambda *a, **k: (initial, "report"))
        return site.run(list(argv))

    def test_an_over_budget_deploy_is_warned_and_the_build_completes(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, statusui.INITIAL_BUDGET + 1) == 0
        out = capsys.readouterr().out
        assert f"::warning::initial load {statusui.INITIAL_BUDGET + 1:,} bytes" in out
        assert (tmp_path / "index.html").exists()

    def test_an_over_budget_pr_check_fails(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, statusui.INITIAL_BUDGET + 1, ["--fail-over-budget"]) == 1
        assert f"::error::initial load {statusui.INITIAL_BUDGET + 1:,} bytes" in capsys.readouterr().out

    def test_an_initial_load_at_the_budget_passes_the_pr_check_unwarned(self, tmp_path, monkeypatch, capsys):
        assert self._run(tmp_path, monkeypatch, statusui.INITIAL_BUDGET, ["--fail-over-budget"]) == 0
        assert "initial load" not in capsys.readouterr().out


class TestVisitCounter:
    BEACON = "static.cloudflareinsights.com/beacon.min.js"

    @staticmethod
    def _build(tmp_path, monkeypatch, argv):
        monkeypatch.setattr(site.TownLookup, "from_csv", lambda *a: TOWNS)
        monkeypatch.setattr(site, "read_cases", lambda: ([_case()], NOW))
        monkeypatch.setattr(site, "SITE_DIR", tmp_path)
        site.run(argv)
        return {str(page.relative_to(tmp_path)): page.read_text() for page in tmp_path.rglob("*.html")}

    def test_every_page_of_the_live_build_is_counted(self, tmp_path, monkeypatch):
        pages = self._build(tmp_path, monkeypatch, ["--live"])
        assert {"index.html", "areas.html", "zones.html", "privacy.html", "c/carlow.html"} <= set(pages)
        assert [page for page, text in pages.items() if text.count(self.BEACON) != 1] == []

    def test_no_page_of_any_other_build_is(self, tmp_path, monkeypatch):
        pages = self._build(tmp_path, monkeypatch, [])
        assert [page for page, text in pages.items() if self.BEACON in text] == []

    def test_the_deploy_is_the_live_build(self):
        """Without the flag the site would publish and stop counting visits, with nothing to say so."""
        workflows = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        assert "run: uv run uisce-site --live\n" in (workflows / "pages.yml").read_text()


@pytest.fixture(scope="module")
def pages(tmp_path_factory):
    out = tmp_path_factory.mktemp("site")
    _write_zoned(out)
    return {str(p.relative_to(out)): p.read_text() for p in out.rglob("*.html")}


class TestOneNamePerThing:
    """frontend-notes.md, "One name per thing" (2026-08-27)."""

    FOOTER = (">Source code</a> · <a href=", ">Privacy</a> · not affiliated with Uisce Éireann.")

    @staticmethod
    def _markup(text):
        """The page without its inline script, whose links are built from variables."""
        return re.sub(r"<script\b.*?</script>", "", text, flags=re.S)

    def test_every_kind_of_page_is_checked(self, pages):
        assert {
            "index.html",
            "areas.html",
            "zones.html",
            "c/carlow.html",
            "a/carlow/testtown.html",
            "z/testzone.html",
        } <= set(pages)

    def test_every_footer_carries_the_credit(self, pages):
        assert [p for p, text in pages.items() if not all(part in text for part in self.FOOTER)] == []

    def test_every_page_links_the_privacy_page_once_and_the_link_resolves(self, pages):
        for page, text in pages.items():
            [href] = re.findall(r'href="([./]*privacy\.html)"', self._markup(text))
            assert posixpath.normpath(posixpath.join(posixpath.dirname(page), href)) == "privacy.html", page

    def test_no_page_opens_a_passage_with_a_summary_label(self, pages):
        """CLAUDE.md: a sentence that needs "In short" is too long for where it stands."""
        labelled = [p for p, text in pages.items() if re.search(r"Simply put|In short", text, re.I)]
        assert labelled == []

    def test_no_page_puts_the_directory_in_ireland(self, pages):
        assert [p for p, text in pages.items() if "in Ireland" in text] == []

    def test_every_link_to_the_directory_names_it_the_same_way(self, pages):
        linking = set()
        for path, text in pages.items():
            for label in re.findall(r'<a href="[^"]*areas\.html(?:#[^"]*)?"[^>]*>(.*?)</a>', text, re.S):
                linking.add(path)
                assert label.lower().endswith("every area with a notice"), (path, label)
        assert {"c/carlow.html", "a/carlow/testtown.html"} <= linking

    def test_every_link_to_the_zone_directory_names_it_the_same_way(self, pages):
        linking = set()
        for path, text in pages.items():
            for label in re.findall(r'<a href="[^"]*zones\.html(?:#[^"]*)?"[^>]*>(.*?)</a>', text):
                linking.add(path)
                assert label.lower().endswith("every supply zone"), (path, label)
        assert {"index.html", "areas.html", "c/carlow.html", "z/testzone.html"} <= linking

    def test_no_link_calls_the_app_a_map(self, pages):
        for path, text in pages.items():
            for label in re.findall(r"<a\b[^>]*>(.*?)</a>", self._markup(text), re.S):
                assert not re.search(r"\bmaps?\b", label, re.I), (path, label)

    def test_no_text_the_app_writes_calls_it_a_map(self):
        # text between tags in the app's templates, which the static check cannot see
        for text in re.findall(r">([^<>`$]*)<", APP):
            assert not re.search(r"\bmaps?\b", text, re.I), text

    def test_the_static_pages_call_the_app_the_interactive_view(self, pages):
        assert "Co.&nbsp;Carlow’s interactive view</a>" in pages["a/carlow/testtown.html"]
        assert "interactive view for Co. Carlow</a>" in pages["c/carlow.html"]


CATEGORIES = sorted({rule.slug for rule in pipeline.CATEGORY_RULES}) + [None]


def test_the_site_never_reads_the_water_outage_flag():
    assert "water_outage" not in inspect.getsource(site.select_cases)


@pytest.mark.parametrize("work_type", ["Planned", "Unplanned", None])
@pytest.mark.parametrize("category", CATEGORIES)
def test_the_water_outage_flag_changes_nothing(category, work_type):
    off, on = (_case(work_category=category, work_type=work_type, water_outage=flag) for flag in (0, 1))
    assert classify(off) == classify(on)
    assert classify(off, recurring=True) == classify(on, recurring=True)
    assert knocks_grade(off) == knocks_grade(on)
