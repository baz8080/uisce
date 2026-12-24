"""This site's own words for the shared privacy page, statusui's privacy.html."""

PRIVACY_WORDS = {
    "SITE-NAME": "Irish Water Supply Disruptions",
    "UPDATED": "16 December 2026",
    "SUMMARY": """The notices it shows come
  from Uisce Éireann's public map of water supply notices, and name places, not people.""",
    "VISIT": """  <li>Search runs in your browser. The list of places comes from this site, and what you type stays
  on your device.</li>
  <li>"Which supply zone am I in?" asks your browser for your location only when you press it, and
  tests it in your browser. Your location is never sent. To do the test, the page downloads the
  zone boundaries for the area around you, a square about 55 km north to south and 35 km east to
  west, so GitHub's request logs could place you within that square, and no closer.</li>
  <li>Everything else comes from this site too: the notice lists, the county, area and zone pages,
  and the feeds. Nothing loads from another site except the visit counter.</li>
  <li>Links out. The links to Uisce Éireann's notices and to the source code on GitHub are plain
  links. If you follow one, that site's own privacy policy applies.</li>""",
    "DATA": """<h2>The notice data</h2>
<p>Twice a day we copy Uisce Éireann's public map of water supply notices. It holds no names of
people, addresses of homes or account numbers: each notice has a point on the map, a county, the
places it affects, a start and an expected end, and the text Uisce Éireann published, which names
roads, estates and towns and gives its own helpline. The point is where the works or the fault are,
not whose supply is affected. We place each notice in its nearest Census small area to name its
area, and in the supply zone its point falls in.</p>""",
    "CHANGES": """  <li>16 December 2026. First version.</li>""",
}
