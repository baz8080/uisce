"""The zone pages: z/<slug>.html for every Water Supply Zone, and the zones.html
directory with the notices pinned outside every zone."""

import html
import json
import math
import re

import pytest
from conftest import site_case as _case
from test_site import AFTER_MAY, NOW, TOWNS, _open

from uisce.config import BASE_URL
from uisce.site import (
    SPOT_KM,
    ZONE_CELL_DEG,
    _counted_elsewhere_html,
    _mains_text,
    _zone_summary_html,
    build_site,
    counted_county,
    km_apart,
    repeat_spots,
    write_site,
    zone_path,
)
from uisce.wsz import ZoneLookup, read_zones


def _square(code, lat, lon, half=0.005):
    ring = [
        [lon - half, lat - half],
        [lon + half, lat - half],
        [lon + half, lat + half],
        [lon - half, lat + half],
        [lon - half, lat - half],
    ]
    return {
        "type": "Feature",
        "properties": {"code": code},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


# one zone around the default pin (52.836, -6.926), one beside it, one with no pins
ZONES = ZoneLookup([_square("SZT1", 52.836, -6.926), _square("SZT2", 52.836, -6.910)])
ZONE_ROWS = [
    {
        "code": "SZT1",
        "name": "Testzone",
        "local_authority": "Carlow",
        "county": "Carlow",
        "mains_m": "12000",
    },
    {
        "code": "SZT2",
        "name": "Nextzone",
        "local_authority": "Carlow",
        "county": "Carlow",
        "mains_m": "4300",
    },
    {
        "code": "SZT3",
        "name": "Quiet Zone ",
        "local_authority": "Carlow",
        "county": "Carlow",
        "mains_m": "0",
    },
]
NEXT = {"full_lat": 52.836, "full_lon": -6.910}
OUTSIDE = {"full_lat": 52.836, "full_lon": -6.880}


def _build(rows=None):
    site = build_site(rows or [_case()], NOW, TOWNS, zones=ZONES, zone_rows=ZONE_ROWS)
    site.pop("recurrence_report")
    return site


def _write_zoned(tmp_path, rows=None):
    return write_site(_build(rows), tmp_path, TOWNS)


def _text(page):
    body = re.sub(r"<(script|style).*?</\1>", "", page, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body)))


class TestThePath:
    def test_every_zone_in_the_mains_table_slugs_to_its_own_page(self):
        paths = [zone_path(r["name"]) for r in read_zones()]
        assert len(set(paths)) == len(paths) == 688
        assert all(re.fullmatch(r"z/[a-z0-9][a-z0-9-]*\.html", p) for p in paths)

    def test_a_trailing_space_in_the_layer_does_not_reach_the_path(self):
        assert zone_path("Pollan Dam ") == "z/pollan-dam.html"


class TestRepeatSpots:
    def test_two_notices_within_200_m_are_a_spot(self):
        here, nearby = (52.0, -7.0), (52.0015, -7.0)
        assert km_apart(here, nearby) < SPOT_KM
        [(_centre, _coords, keys)] = repeat_spots([(here, "R1"), (nearby, "R2")])
        assert keys == {"R1", "R2"}

    def test_one_notice_pinned_twice_is_not(self):
        assert repeat_spots([((52.0, -7.0), "R1"), ((52.0005, -7.0), "R1")]) == []

    def test_notices_further_apart_are_not(self):
        assert repeat_spots([((52.0, -7.0), "R1"), ((52.0025, -7.0), "R2")]) == []

    def test_a_street_of_notices_150_m_apart_is_not_chained_into_one_spot(self):
        street = [((52.0 + i * 0.00135, -7.0), f"R{i}") for i in range(4)]
        spots = repeat_spots(street)
        assert [len(keys) for _, _, keys in spots] == [3]


class TestTheFigures:
    def test_every_zone_in_the_table_is_built_notices_or_none(self):
        zones = _build()["zones"]
        assert set(zones) == {"SZT1", "SZT2", "SZT3"}
        assert zones["SZT3"]["name"] == "Quiet Zone"
        assert zones["SZT3"]["outage_n"] == 0 and zones["SZT3"]["events"] == []

    def test_the_zone_counts_outages_and_takes_the_median_of_observed_completions(self):
        rows = [
            _case(),
            _case(id=2, reference_num="CAR2", notice_to_end_seconds=3 * 3600.0),
            _case(id=3, reference_num="CAR3", end_source="scheduled_end_with_time"),
            _case(id=4, reference_num="CAR4", work_category="planned_works", work_type="Planned"),
        ]
        zone = _build(rows)["zones"]["SZT1"]
        assert zone["outage_n"] == 3
        assert (zone["median_h"], zone["completed_n"]) == (13.5, 2)
        assert len(zone["events"]) == 4

    def test_the_zone_counts_every_supply_notice_and_how_many_were_planned(self):
        rows = [
            _case(),
            _case(id=2, reference_num="CAR2", work_category="essential_works", work_type="Planned"),
            _case(id=3, reference_num="CAR3", work_category="water_conservation"),
            _case(id=4, reference_num="CAR4", work_category="discolouration"),
        ]
        zone = _build(rows)["zones"]["SZT1"]
        assert (zone["supply_n"], zone["planned_n"], zone["outage_n"]) == (3, 1, 1)
        assert len(zone["events"]) == 4

    def test_a_zone_with_works_and_no_outage_says_so(self, tmp_path):
        rows = [_case(work_category="essential_works", work_type="Planned")]
        _write_zoned(tmp_path, rows)
        text = _text((tmp_path / "z/testzone.html").read_text())
        assert ("Since 20 April 2026: 1 supply notice , 1 of them planned; no outage notice among them.") in text
        assert "1 supply notice" in _text((tmp_path / "zones.html").read_text())

    def test_a_notice_published_before_collection_began_is_not_counted(self):
        zone = _build([_case(start_date="2026-03-01T00:00:00+00:00")])["zones"]["SZT1"]
        assert zone["outage_n"] == 0 and zone["completed_n"] == 0

    def test_a_notice_pinned_in_two_zones_is_listed_in_each_and_says_so(self):
        rows = [_case(), _case(id=2, **NEXT)]
        zones = _build(rows)["zones"]
        for code in ("SZT1", "SZT2"):
            [event] = zones[code]["events"]
            assert event["zones"] == 2
        assert zones["SZT1"]["outage_n"] == zones["SZT2"]["outage_n"] == 1

    def test_a_pin_outside_every_zone_is_listed_under_its_area(self):
        site = _build([_case(), _case(id=2, reference_num="CAR2", **OUTSIDE)])
        assert site["unzoned"] == {"Carlow": {"T1": 1}}
        assert len(site["zones"]["SZT1"]["events"]) == 1

    def test_an_active_boil_notice_raises_the_marker(self):
        row = _case(
            work_category="boil_notice_issued",
            status="Open",
            end_source=None,
            notice_to_end_seconds=None,
            end_local_date=None,
            end_local_time=None,
        )
        zone = _build([row])["zones"]["SZT1"]
        assert zone["health_now"] == 1
        assert '<span class="health">1 active health notice</span>' in _zone_summary_html(zone)

    def test_repeat_spots_are_outage_pins_named_for_the_nearest_area(self):
        rows = [
            _case(),
            _case(id=2, reference_num="CAR2", full_lat=52.837),
            _case(
                id=3,
                reference_num="CAR3",
                full_lat=52.8365,
                work_category="planned_works",
                work_type="Planned",
            ),
        ]
        [spot] = _build(rows)["zones"]["SZT1"]["spots"]
        assert (spot["name"], spot["n"], spot["loc"]) == ("Testtown", 2, "Somewhere")

    def test_nothing_is_built_without_the_zones(self):
        site = build_site([_case()], NOW, TOWNS)
        assert "zones" not in site and "unzoned" not in site

    def test_zones_without_towns_are_refused(self):
        with pytest.raises(ValueError, match="need towns"):
            build_site([_case()], NOW, zones=ZONES, zone_rows=ZONE_ROWS)


class TestThePages:
    def test_a_page_per_zone_at_its_path(self, tmp_path):
        sizes = _write_zoned(tmp_path)
        assert sizes["n_zone_pages"] == 3
        page = (tmp_path / "z/testzone.html").read_text()
        assert f'<link rel="canonical" href="{BASE_URL}/z/testzone.html">' in page
        assert (tmp_path / "z/quiet-zone.html").exists()

    def test_the_page_says_the_record_since_collection_began(self, tmp_path):
        _write_zoned(tmp_path)
        text = _text((tmp_path / "z/testzone.html").read_text())
        assert "Water Supply Zone SZT1 · Co. Carlow · 12 km of water main" in text
        assert "4.3 km of water main" in _text((tmp_path / "z/nextzone.html").read_text())
        assert ("Since 20 April 2026: 1 supply notice , 0 of them planned; 1 outage notice , typical time to") in text
        assert "Every notice published here · 1 notice" in text
        quiet = _text((tmp_path / "z/quiet-zone.html").read_text())
        assert "No supply notice since 20 April 2026." in quiet
        assert "km of water main" not in quiet

    def test_it_needs_no_javascript_and_links_back_to_its_county(self, tmp_path):
        _write_zoned(tmp_path)
        page = (tmp_path / "z/testzone.html").read_text()
        assert "data.js" not in page and "UISCE_DATA" not in page
        assert 'href="../c/carlow.html"' in page and 'href="../zones.html#c-carlow"' in page

    def test_a_main_under_a_kilometre_is_given_in_metres(self):
        assert _mains_text(0.022) == "22&nbsp;m" and _mains_text(0.564) == "564&nbsp;m"

    def test_two_zones_that_would_share_a_page_are_refused(self, tmp_path):
        site = build_site(
            [_case()],
            NOW,
            TOWNS,
            zones=ZONES,
            zone_rows=ZONE_ROWS + [dict(ZONE_ROWS[0], code="SZT4")],
        )
        site.pop("recurrence_report")
        with pytest.raises(ValueError, match="share a page"):
            write_site(site, tmp_path, TOWNS)

    def test_no_outside_section_when_every_pin_is_in_a_zone(self, tmp_path):
        _write_zoned(tmp_path)
        assert 'id="outside"' not in (tmp_path / "zones.html").read_text()

    def test_a_repeat_spot_links_the_area_page(self, tmp_path):
        _write_zoned(tmp_path, [_case(), _case(id=2, reference_num="CAR2", full_lat=52.837)])
        spots = re.search(
            r'<section id="spots">.*?</section>',
            (tmp_path / "z/testzone.html").read_text(),
            re.S,
        ).group(0)
        assert '<a href="../a/carlow/testtown.html">Testtown</a>' in spots

    def test_the_directory_lists_every_zone_and_says_what_lies_outside(self, tmp_path):
        _write_zoned(tmp_path, [_case(), _case(id=2, reference_num="CAR2", **OUTSIDE)])
        page = (tmp_path / "zones.html").read_text()
        for path in ("z/testzone.html", "z/nextzone.html", "z/quiet-zone.html"):
            assert f'href="{path}"' in page
        outside = re.search(r'<section id="outside">.*?</section>', page, re.S).group(0)
        assert "About one person in five is on a group or private scheme" in outside
        assert '<a href="a/carlow/testtown.html">Testtown</a>' in outside

    def test_the_index_says_what_lies_outside_and_links_the_directory(self, tmp_path):
        _write_zoned(tmp_path)
        page = (tmp_path / "index.html").read_text()
        assert '<a href="zones.html" style="color:inherit">Every supply zone</a>' in page
        assert "About one person in five is on a group or private scheme" in page

    def test_the_sitemap_carries_the_zone_pages(self, tmp_path):
        sizes = _write_zoned(tmp_path)
        sitemap = (tmp_path / "sitemap.xml").read_text()
        assert f"{BASE_URL}/z/testzone.html" in sitemap and f"{BASE_URL}/zones.html" in sitemap
        assert sitemap.count("<loc>") == sizes["sitemap_urls"]

    def test_the_zones_never_reach_the_payload(self, tmp_path):
        _write_zoned(tmp_path)
        data = (tmp_path / "data.js").read_text()
        payload = json.loads(data.removeprefix("window.UISCE_DATA = ").removesuffix(";"))
        assert "zones" not in payload and "unzoned" not in payload
        assert "Testzone" not in data


class TestSearchReachesTheZone:
    def _index(self, tmp_path, rows=None):
        _write_zoned(tmp_path, rows)
        body = (tmp_path / "search.js").read_text()
        return json.loads(body.split(" = ", 1)[1].rstrip(";"))["Carlow"]

    def test_every_zone_name_is_in_the_index_under_its_county(self, tmp_path):
        entries = self._index(tmp_path)
        assert ["Testzone", "z/testzone.html"] in entries
        assert ["Quiet Zone", "z/quiet-zone.html"] in entries

    def test_an_area_entry_lists_the_zones_its_pins_fall_in(self, tmp_path):
        rows = [_case(), _case(id=2, ref="R2", **NEXT)]
        entries = self._index(tmp_path, rows)
        assert ["Testtown", "testtown", ["Nextzone", "Testzone"]] in entries

    def test_an_area_pinned_in_no_zone_keeps_the_two_part_entry(self, tmp_path):
        entries = self._index(tmp_path, [_case(**OUTSIDE)])
        assert ["Testtown", "testtown"] in entries

    def test_the_area_page_links_its_zone(self, tmp_path):
        _write_zoned(tmp_path)
        page = (tmp_path / "a" / "carlow" / "testtown.html").read_text()
        assert '<a href="../../z/testzone.html">Testzone</a>' in page

    def test_the_area_page_says_nothing_of_zones_when_none_hold_its_pins(self, tmp_path):
        _write_zoned(tmp_path, [_case(**OUTSIDE)])
        page = (tmp_path / "a" / "carlow" / "testtown.html").read_text()
        assert "supply zone" not in _text(page)


class TestWhichZoneAmIIn:
    def test_the_cells_name_each_zone_and_its_page(self, tmp_path):
        _write_zoned(tmp_path)
        index = (tmp_path / "zs" / "index.js").read_text()
        cells = json.loads(index.split(" = ", 1)[1].rstrip(";"))
        assert cells["deg"] == ZONE_CELL_DEG
        key = f"{math.floor(-6.926 / ZONE_CELL_DEG)}_{math.floor(52.836 / ZONE_CELL_DEG)}"
        assert key in cells["cells"]
        body = (tmp_path / "zs" / f"{key}.js").read_text()
        entries = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert sorted(e[:2] for e in entries) == [
            ["Nextzone", "z/nextzone.html"],
            ["Testzone", "z/testzone.html"],
        ]

    @pytest.mark.parametrize("page", ["index.html", "zones.html"])
    def test_the_button_is_on_the_page_and_hidden_until_the_script_runs(self, tmp_path, page):
        write_site(site := _build(), tmp_path, TOWNS)
        text = (tmp_path / page).read_text()
        assert f'<button id="where" type="button" data-v="{site["generated"]}" hidden>' in text
        # inline, so a deploy can never pair a cached script with new cells
        assert "function winding(" in text and 'src="zonefind.js"' not in text

    def test_a_boundary_with_no_mains_row_stays_in_its_cell_nameless(self, tmp_path):
        site = _build()
        zones = site["zones"]
        del zones["SZT2"]
        written = write_site(site, tmp_path, TOWNS)["zone_cells"]
        key = f"{math.floor(-6.910 / ZONE_CELL_DEG)}_{math.floor(52.836 / ZONE_CELL_DEG)}"
        body = (tmp_path / "zs" / f"{key}.js").read_text()
        entries = json.loads(body.split(" = ", 1)[1].rstrip(";"))
        assert sorted((e[0] or "", e[1] or "") for e in entries) == [
            ("", ""),
            ("Testzone", "z/testzone.html"),
        ]
        cells, total, largest = written
        assert cells >= 1 and 0 < largest <= total


# the zone beside the default pin is run from Kilkenny
CROSS_ROWS = [ZONE_ROWS[0], dict(ZONE_ROWS[1], local_authority="Kilkenny", county="Kilkenny")]


def _crossing(rows, **kwargs):
    kwargs = {"zones": ZONES, "zone_rows": CROSS_ROWS} | kwargs
    site = build_site([dict(r, id=i + 1) for i, r in enumerate(rows)], AFTER_MAY, TOWNS, **kwargs)
    site.pop("recurrence_report")
    return site


def _may(site, county, key="supply_notices"):
    return site["counties"][county]["months"]["2026-05"][key]


class TestTheLetterCountsByZone:
    """notes/statuspage-methodology.md, "A notice counted by its zone's county"."""

    def test_a_notice_counts_for_the_county_its_zone_is_run_from(self):
        site = _crossing([_case(**NEXT)])
        assert (_may(site, "Carlow"), _may(site, "Kilkenny")) == (0, 1)
        assert site["national"]["2026-05"]["supply_notices"] == 1
        assert _may(site, "Kilkenny", "supply_per_100km") > 0

    def test_the_outage_count_and_the_lists_stay_with_the_county_the_feed_names(self):
        site = _crossing([_case(**NEXT)])
        assert _may(site, "Carlow", "outage_notices") == 1
        assert _may(site, "Kilkenny", "outage_notices") == 0
        assert list(site["history"]) == ["Carlow"]

    def test_a_pin_in_no_zone_stays_with_the_county_the_feed_names(self):
        assert _may(_crossing([_case(**OUTSIDE)]), "Carlow") == 1

    def test_most_pins_decide_and_a_tie_stays_with_the_feed(self):
        tie = _crossing([_case(), _case(**NEXT)])
        assert _may(tie, "Carlow") == 1
        most = _crossing([_case(), _case(**NEXT), _case(**NEXT)])
        assert (_may(most, "Carlow"), _may(most, "Kilkenny")) == (0, 1)

    def test_a_tie_between_two_other_counties_goes_to_the_earliest_pin(self):
        pins = [("2026-05-02", 1, "Louth"), ("2026-05-01", 2, "Dublin")]
        assert counted_county("Meath", pins) == "Dublin"

    def test_without_the_zones_the_feed_names_the_county(self):
        site = _crossing([_case(**NEXT)], zones=None, zone_rows=None)
        assert _may(site, "Carlow") == 1 and "Kilkenny" not in site["counties"]

    def test_a_quality_notice_moves_nothing(self):
        site = _crossing([_case(work_category="discolouration", **NEXT)])
        assert site["counted_elsewhere"] == {}

    def test_the_county_page_says_what_counts_elsewhere(self, tmp_path):
        write_site(_crossing([_case(**NEXT)]), tmp_path, TOWNS)
        carlow = _text((tmp_path / "c" / "carlow.html").read_text())
        assert (
            "1 of the supply notices listed on this page is pinned in a supply zone "
            "run from Co. Kilkenny and counts toward its grade"
        ) in carlow
        kilkenny = _text((tmp_path / "c" / "kilkenny.html").read_text())
        assert "1 listed under Co. Carlow counts toward Co. Kilkenny's" in kilkenny

    def test_the_county_page_is_silent_when_nothing_counts_elsewhere(self, tmp_path):
        write_site(_crossing([_case()]), tmp_path, TOWNS)
        assert "The grade counts a notice" not in (tmp_path / "c" / "carlow.html").read_text()

    def test_the_tally_never_reaches_the_payload(self, tmp_path):
        write_site(_crossing([_case(**NEXT)]), tmp_path, TOWNS)
        assert "counted_elsewhere" not in (tmp_path / "data.js").read_text()

    def test_the_line_names_a_county_only_when_it_holds_most_of_them(self):
        line = _counted_elsewhere_html(
            "Meath", {"out": {"Louth": 80, "Dublin": 4}, "in": {"Westmeath": 1, "Dublin": 1}}
        )
        assert "grade, 80 of them Co. Louth's; 2 listed under other counties count" in line


class TestTheBuildsClock:
    # two years, so a render that read the wall clock fails one of them in any year
    @pytest.mark.parametrize(("build_year", "printed_year"), [(2026, ""), (2027, " 2026")])
    def test_a_date_prints_its_year_only_when_the_build_is_in_another(self, tmp_path, build_year, printed_year):
        rows = [
            _case(),
            _case(id=2, reference_num="CAR2"),
            _open(
                id=3,
                reference_num="CAR3",
                end_source="scheduled_end_with_time",
                notice_to_end_seconds=1011600.0,
                end_local_date="2026-05-12",
                end_local_time="18:00",
            ),
        ]
        site = build_site(rows, NOW.replace(year=build_year), TOWNS, zones=ZONES, zone_rows=ZONE_ROWS)
        site.pop("recurrence_report")
        write_site(site, tmp_path, TOWNS)
        for path, marker in (
            ("c/carlow.html", "expected back by"),
            ("a/carlow/testtown.html", "closed"),
            ("z/testzone.html", "outage notices,"),
        ):
            page = (tmp_path / path).read_text()
            when = " ".join(re.findall(r'<span class="when">(.*?)</span>', page))
            assert marker in when
            years = re.findall(r"[A-Z][a-z]{2} \d{1,2} [A-Z][a-z]{2}( \d{4})?", when)
            assert set(years) == {printed_year}, path
