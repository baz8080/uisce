"""The national open-now list.

The overview tile counted the open notices and nothing listed them: a reader
found them one county at a time. Source-level, like test_permalink_affordance:
the view is template strings assembled at runtime, and what needs guarding is
that the route, the way in and the shared grouping are still there.
"""

import re
from pathlib import Path

from test_site import NOW, TOWNS, _case, _open

from uisce.site import build_site

SITE_HTML = (Path(__file__).resolve().parent.parent / "src" / "uisce" / "site.html").read_text()


def _js_function(name):
    body = SITE_HTML[SITE_HTML.index(f"function {name}(") :]
    return body[: body.index("\n}\n")]


def test_the_route_and_the_container_exist():
    assert '<div id="openview" hidden></div>' in SITE_HTML
    assert 'open: "openview"' in re.search(r"VIEW_EL = \{(.*?)\}", SITE_HTML).group(1)
    assert 'location.hash === "#open" ? "open"' in SITE_HTML


def test_the_tile_is_the_way_in():
    tile = re.search(r'<a class="tile" href="#open"[^>]*>(.*?)</a>', _js_function("renderOverview"))
    assert tile and "open right now" in tile.group(1)


def test_both_lists_group_the_same_way():
    # one grouping for the county card and the national list, or the two drift
    assert "openGroups(countyData)" in _js_function("openSection")
    assert "openGroups(countyData)" in _js_function("renderOpen")
    assert "OPEN_NOTE" in _js_function("openSection") and "OPEN_NOTE" in _js_function("renderOpen")


def test_a_county_heading_is_a_real_link_that_stays_in_the_app():
    view = _js_function("renderOpen")
    assert 'href="c/${name.toLowerCase()}.html"' in view
    assert "if (newTab(event)) return true; goCounty(" in view


def test_an_open_notice_carries_its_page_on_water_ie_and_a_closed_one_does_not():
    rows = [_open(id=1, reference_num="CAR00000001"), _case(id=2, reference_num="CAR00000002")]
    site = build_site(rows, NOW, TOWNS)
    (entry,) = site["counties"]["Carlow"]["open"]
    assert entry["url"] == "https://wtr.ie/CAR00000001"
    history = {event["ref"]: event.get("url") for event in site["history"]["Carlow"]["T1"]["events"]}
    assert history == {"CAR00000001": "https://wtr.ie/CAR00000001", "CAR00000002": None}


def test_a_reference_water_ie_has_no_page_for_carries_no_link():
    site = build_site([_open(reference_num="HM-12")], NOW, TOWNS)
    assert "url" not in site["counties"]["Carlow"]["open"][0]


def test_a_row_links_the_reference_only_where_it_has_a_page():
    assert 'notice.url ? ` · <a href="${esc(notice.url)}">${esc(notice.ref)}</a>` : ""' in _js_function("incident")
