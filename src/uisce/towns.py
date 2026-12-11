"""Map every Census 2022 Small Area to the named area a notice pin there belongs to.

Writes data/sa_towns.csv (guid, town_code, town_name, town_county, lon, lat, pop) -
the lookup uisce-site uses to place a pin in a named area (by the nearest Small
Area centroid) and to print that area's Census population. Three kinds of area, in
priority order: a Census settlement, a Local Electoral Area for one too big to
read as one row (see split_large_settlements), or "Around <Electoral Division>"
for Small Areas in no settlement at all.

All of it comes from attributes the Small Area layer already carries, not
boundary polygons — see notes/population-data-sources.md for why that's both
cheaper and exact. The result is committed, so this only needs re-running if
the CSO revises the geography (next census).
"""

import csv
import io
from collections import Counter, defaultdict

from uisce.config import SA_TOWNS_PATH, make_session

SAPS_CSV_URL = (
    "https://www.cso.ie/en/media/csoie/census/census2022/SAPS_2022_Small_Area_UR_171024.csv"
)
BUA_CSV_URL = "https://www.cso.ie/en/media/csoie/census/census2022/SAPS_2022_BUA_270923.csv"
SMALL_AREAS_URL = (
    "https://services-eu1.arcgis.com/BuS9rtTsYEV5C0xh/arcgis/rest/services/"
    "SMALL_AREA_2022_Genralised_20m_view/FeatureServer/0/query"
)
URBAN_AREAS_URL = (
    "https://services-eu1.arcgis.com/BuS9rtTsYEV5C0xh/arcgis/rest/services/"
    "Urban_Areas_National_Statistical_Boundaries_2022_Generalised_20m/FeatureServer/5/query"
)
SA_FIELDS = "SA_GUID_2022,SA_URBAN_AREA_NAME,CSO_LEA,ED_ENGLISH,COUNTY_ENGLISH"
PAGE_SIZE = 2000
CENSUS_2022_STATE_POP = 5_149_139

# A settlement this large is an agglomeration rather than a town and reads
# uselessly as one row: "Dublin city and suburbs" is a single Census settlement of
# 1.26M holding 83% of the county's cases. Currently selects exactly the five
# "city and suburbs" areas — the next largest settlement is Drogheda at 44,135 —
# but it is expressed as a population rule rather than a name match so it cannot
# be broken by the CSO renaming them.
SPLIT_ABOVE_POP = 50_000

# Share of an LEA's population that must lie inside the settlement being split
# for the LEA to earn its own row — below that it's a sliver of an area that
# mostly lies elsewhere. See notes/statuspage-methodology.md ("Slivers are
# pooled...") for why this threshold, and not name-matching, is what avoids
# collisions with existing settlement rows.
MIN_PART_SHARE = 0.30

# The Small Area layer reports the 34 local-authority areas; the site works in the
# 26 traditional counties, which is what cases.county and COUNTY_POP use. Stripping
# a trailing " CITY" covers Cork, Galway, Limerick and Waterford; the Dublin four
# and the two Tipperaries need naming.
COUNTY_ALIASES = {
    "DUBLIN CITY": "Dublin",
    "DUN LAOGHAIRE/RATHDOWN": "Dublin",
    "FINGAL": "Dublin",
    "SOUTH DUBLIN": "Dublin",
    "NORTH TIPPERARY": "Tipperary",
    "SOUTH TIPPERARY": "Tipperary",
}


def county_name(value):
    """'CORK CITY' -> 'Cork', 'FINGAL' -> 'Dublin', 'CARLOW' -> 'Carlow'."""
    return COUNTY_ALIASES.get(value) or value.removesuffix(" CITY").title()


def elsewhere_label(settlement_name):
    """'Dublin city and suburbs' -> 'Elsewhere in Dublin city'."""
    return f"Elsewhere in {settlement_name.replace(' and suburbs', '')}"


def around_label(ed_name):
    """The countryside of an Electoral Division, named for the place at its centre.

    Not the bare ED name — see notes/statuspage-methodology.md ("The
    countryside: Around <Electoral Division>") for why the prefix is needed.
    """
    return f"Around {ed_name}"


def fetch_saps_populations(session):
    """Small Area GUID -> total population, from the SAPS small-area CSV."""
    response = session.get(SAPS_CSV_URL, timeout=120)
    response.raise_for_status()
    reader = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    return {row["GUID"]: int(row["T1_1AGETT"]) for row in reader}


def fetch_bua_populations(session):
    """Settlement code -> Census 2022 population, from the SAPS Built-Up Areas CSV.

    cp1252, not the utf-8-sig of the Small Area file — the fadas in Irish-language
    placenames ("Dumha Thuama") are single-byte here and utf-8 decoding dies on
    them. The file also carries an "Ireland" state-total row.
    """
    response = session.get(BUA_CSV_URL, timeout=120)
    response.raise_for_status()
    reader = csv.DictReader(io.StringIO(response.content.decode("cp1252")))
    return {row["GEOGID"]: int(row["T1_1AGETT"]) for row in reader}


def fetch_settlements(session):
    """Yield (code, name, county) for every Census 2022 settlement.

    Attributes only — the geometry this layer also holds is what the previous
    implementation needed and this one does not. All 867 fit in one page.
    """
    response = session.get(
        URBAN_AREAS_URL,
        params={
            "where": "1=1",
            "outFields": "URBAN_AREA_CODE,URBAN_AREA_NAME,COUNTY",
            "returnGeometry": "false",
            "f": "json",
        },
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("exceededTransferLimit"):
        raise RuntimeError("settlement query was paginated; add resultOffset handling")
    for feature in data["features"]:
        attrs = feature["attributes"]
        yield attrs["URBAN_AREA_CODE"], attrs["URBAN_AREA_NAME"], attrs["COUNTY"]


def fetch_small_areas(session):
    """Yield one attribute dict per Census 2022 Small Area, paginated, with its
    centroid as `centroid` (lon, lat), or None where the layer gives none."""
    offset = 0
    while True:
        response = session.get(
            SMALL_AREAS_URL,
            params={
                "where": "1=1",
                "outFields": SA_FIELDS,
                "returnGeometry": "false",
                "returnCentroid": "true",
                "outSR": "4326",
                "resultOffset": offset,
                "resultRecordCount": PAGE_SIZE,
                "f": "json",
            },
            timeout=120,
        )
        response.raise_for_status()
        data = response.json()
        features = data.get("features", [])
        for feature in features:
            centroid = feature.get("centroid")
            yield feature["attributes"] | {
                "centroid": (round(centroid["x"], 6), round(centroid["y"], 6)) if centroid else None
            }
        offset += len(features)
        if not features or (not data.get("exceededTransferLimit") and len(features) < PAGE_SIZE):
            return


def resolve_settlements(small_areas, settlements):
    """{guid: settlement code} for the Small Areas the CSO places in a settlement.

    Joined on (name, county), since settlement names collide across counties;
    falls back to name alone for a settlement that straddles a county line, since
    that name is unambiguous for every straddler on file. See
    notes/population-data-sources.md for the collision/straddler counts.
    """
    by_pair, by_name = {}, defaultdict(list)
    for code, name, county in settlements:
        by_pair[(name, county)] = code
        by_name[name].append(code)

    resolved = {}
    for area in small_areas:
        name = area["SA_URBAN_AREA_NAME"]
        if not name:
            continue
        county = county_name(area["COUNTY_ENGLISH"])
        code = by_pair.get((name, county))
        if code is None and len(by_name.get(name, ())) == 1:
            code = by_name[name][0]
        if code is not None:
            resolved[area["SA_GUID_2022"]] = code
    return resolved


def split_large_settlements(resolved, small_areas, sa_pop, names):
    """Re-home the Small Areas of any settlement too large to read as one row.

    Parts are Local Electoral Areas (`CSO_LEA`), kept only when MIN_PART_SHARE of
    the LEA's population lies inside; the remainder pools into an "Elsewhere in
    ..." row. See notes/statuspage-methodology.md for why that threshold.

    Returns (assignment, parts, report): `parts` names each part code it created,
    `report` is one row per settlement split.
    """
    settlement_pop = Counter()
    for guid, code in resolved.items():
        settlement_pop[code] += sa_pop.get(guid, 0)
    big = {code for code, pop in settlement_pop.items() if pop >= SPLIT_ABOVE_POP}
    if not big:
        return dict(resolved), {}, []

    lea_pop, lea_of = Counter(), {}
    for area in small_areas:
        guid = area["SA_GUID_2022"]
        lea = area["CSO_LEA"].title()
        lea_pop[lea] += sa_pop.get(guid, 0)
        lea_of[guid] = lea

    inside = Counter()
    for guid, code in resolved.items():
        if code in big:
            inside[(code, lea_of[guid])] += sa_pop.get(guid, 0)
    kept = {key for key, pop in inside.items() if pop >= lea_pop[key[1]] * MIN_PART_SHARE}

    out, folded, parts = {}, Counter(), {}
    for guid, code in resolved.items():
        if code not in big:
            out[guid] = code
            continue
        lea = lea_of[guid]
        if (code, lea) in kept:
            part = f"{code}-{lea}"
            parts[part] = lea
        else:
            part = f"{code}-rest"
            parts[part] = elsewhere_label(names[code])
            folded[code] += sa_pop.get(guid, 0)
        out[guid] = part

    report = [
        (
            code,
            sum(1 for key in kept if key[0] == code),
            sum(1 for key in inside if key[0] == code and key not in kept),
            folded[code],
            settlement_pop[code],
        )
        for code in sorted(big, key=lambda c: -settlement_pop[c])
    ]
    return out, parts, report


def area_rows(small_areas, assignment, names, counties):
    """[(guid, code, name, county)] for every Small Area, settled or not.

    A Small Area in no settlement is grouped with the rest of its Electoral
    Division's countryside. EDs are keyed by (county, name): 50 of 3,368 such pairs
    cover more than one ED record, some of them parts of a single ED split by a
    boundary, and merging them beats emitting two rows a reader cannot tell apart.
    """
    rows = []
    for area in small_areas:
        guid = area["SA_GUID_2022"]
        county = county_name(area["COUNTY_ENGLISH"])
        code = assignment.get(guid)
        if code is not None:
            rows.append((guid, code, names[code], counties.get(code, county)))
        else:
            electoral_division = area["ED_ENGLISH"].title()
            rows.append(
                (
                    guid,
                    f"ed:{county}:{electoral_division}",
                    around_label(electoral_division),
                    county,
                )
            )
    return rows


def geography_rows(rows, small_areas, sa_pop):
    """area_rows with each Small Area's centroid and population, sorted; one with
    neither cannot place a pin or count toward an area, so it is left out."""
    centroid = {a["SA_GUID_2022"]: a["centroid"] for a in small_areas}
    return sorted(
        (*row, *centroid[row[0]], sa_pop[row[0]])
        for row in rows
        if centroid.get(row[0]) and row[0] in sa_pop
    )


def check_populations(assignment, sa_pop, census_pop, codes):
    """Every settlement's Small Areas must sum to its published Census population.

    Exact equality, not a tolerance: the CSO assigns each Small Area to a
    settlement itself, so the only way this drifts is if the two datasets stop
    describing the same geography. Skipped for settlements that were split, whose
    Small Areas now carry a part code.
    """
    summed = Counter()
    for guid, code in assignment.items():
        summed[code] += sa_pop.get(guid, 0)
    wrong = [
        (code, summed.get(code, 0), census_pop[code])
        for code in codes
        if code in census_pop and code in summed and summed[code] != census_pop[code]
    ]
    return summed, wrong


def run():
    session = make_session()
    census_pop = fetch_bua_populations(session)
    settlements = list(fetch_settlements(session))
    names = {code: name for code, name, _ in settlements}
    counties = {code: county for code, _, county in settlements}
    print(f"Settlements: {len(settlements)} (SAPS rows {len(census_pop)})")

    small_areas = list(fetch_small_areas(session))
    print(f"Small Areas: {len(small_areas)}")
    sa_pop = fetch_saps_populations(session)
    missing = [a for a in small_areas if a["SA_GUID_2022"] not in sa_pop]
    if missing:
        print(f"WARNING: {len(missing)} Small Areas have no SAPS population")
    total = sum(sa_pop.get(a["SA_GUID_2022"], 0) for a in small_areas)
    if total != CENSUS_2022_STATE_POP:
        print(f"WARNING: populations sum to {total:,}, not {CENSUS_2022_STATE_POP:,}")

    resolved = resolve_settlements(small_areas, settlements)
    urban = sum(sa_pop.get(guid, 0) for guid in resolved)
    share = 100 * len(resolved) / len(small_areas)
    print(f"In a settlement: {len(resolved)} ({share:.1f}%), {urban:,} people")

    _, wrong = check_populations(resolved, sa_pop, census_pop, set(names))
    if wrong:
        print(f"WARNING: {len(wrong)} settlements do not match their Census population")
        for code, got, expected in wrong[:5]:
            print(f"  {names[code]}: summed {got:,}, Census {expected:,}")
    else:
        print(f"Verified: all {len(names)} settlements match their published population")

    assignment, parts, report = split_large_settlements(resolved, small_areas, sa_pop, names)
    for code, n_kept, n_folded, folded_pop, total in report:
        pct = 100 * folded_pop / total
        print(
            f"  split {names[code]} ({total:,}) into {n_kept} areas"
            f" + {n_folded} sliver{'' if n_folded == 1 else 's'}"
            f" pooled as '{elsewhere_label(names[code])}' ({folded_pop:,}, {pct:.1f}%)"
        )
    # a part inherits the settlement's county: two agglomerations cross a county
    # line, and a part filed under the neighbour would be refused by the
    # cross-county guard in site.py and vanish from both pages
    for part, name in parts.items():
        names[part] = name
        counties[part] = counties[part.split("-", 1)[0]]

    rows = area_rows(small_areas, assignment, names, counties)
    areas = {(code, name) for _, code, name, _ in rows}
    rural = sum(1 for _, code, _, _ in rows if code.startswith("ed:"))
    print(f"Named areas: {len(areas)} ({rural} Small Areas grouped by Electoral Division)")

    written = geography_rows(rows, small_areas, sa_pop)
    if len(written) < len(rows):
        print(f"WARNING: {len(rows) - len(written)} Small Areas lack a centroid or population")
    with open(SA_TOWNS_PATH, "w", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["guid", "town_code", "town_name", "town_county", "lon", "lat", "pop"])
        writer.writerows(written)
    print(f"Wrote {SA_TOWNS_PATH}")
