# How the site measures

**In short:** each county gets a letter, A to F, for how many supply notices Uisce Éireann
published per 100 km of its water main in the month. A means fewest. Beside it is the typical
time an outage took to fix, going by Uisce Éireann's own updates.

This page is for readers who want the detail behind the site. The measurements behind each
choice, and the alternatives tried and turned down, are in the project's
[notes](../notes/README.md).

## What the site can and cannot see

Uisce Éireann publishes each notice as one or more pins on a map. The site reads that map twice
a day and keeps every notice it has seen, including the ones later taken down. It sees what
Uisce Éireann **announces**, not what happens at your tap.

## What counts

- A **supply notice** is any notice warning that the water may go off or run low: an outage, a
  restriction or low pressure, or planned works. A planned shut-off is still a shut-off, and the
  Irish and British water regulators count planned and unplanned interruptions together too.
- An **outage notice** is the unplanned kind: a burst, an interruption at a reservoir, treatment
  plant or pump station, a pump or power failure, an unplanned repair, or a report of lost supply
  that Uisce Éireann is still investigating.
- Boil-water, do-not-drink, do-not-consume and discolouration notices are shown, but never
  counted.
- Works announced as a repeating window, such as "daily from 10pm until 7am, from 9 to 27
  July", count as one restriction, whatever the title says.
- A notice belongs to the month it starts in: the day it was published, or for planned works,
  the day they are due.

## The letters

Supply notices published per 100 km of water main in the month:

| Letter | Supply notices per 100 km |
|---|---|
| A | fewer than 2 |
| B | fewer than 3 |
| C | fewer than 4 |
| D | fewer than 6 |
| E | fewer than 8 |
| F | 8 or more |

The current month is graded on the last 30 days, so a letter does not reset to A on the first
of the month. It can change between updates with nothing new published, as older notices drop
out of the 30 days. The cut-offs are whole numbers, chosen to be easy to read, and reviewed once
a year. April 2026, which the site saw only from the 20th, has no letter.

A letter says how many notices there were, not how big or how long they were. A burst on a
village main counts the same as one on a city trunk main, and a three-hour planned shut-off the
same as a burst that leaves people without water for three days. It also depends on how Uisce
Éireann announces works: a week of works announced with a new notice each day counts as seven,
and the same week announced once, as a nightly window, counts as one.

## Which county a notice counts for

Water main lengths are Uisce Éireann's own, from its supply zones, added up by the council that
runs each zone. A few zones reach over a county line: Drogheda's, run from Louth, serves part of
Meath. So a notice counts for the county that runs its supply zone, where its water main is
counted, and a notice in east Meath on Drogheda's zone counts for Louth. A notice pinned outside
every zone counts for the county Uisce Éireann names. Each county page says how many of the
notices it lists count elsewhere.

## How long an outage took

The typical time is the middle value of the time from an outage notice going up to its own
update saying the works are complete. It is a **minimum**: it starts when the notice was
published, not when the water went off, and it counts only the notices that reported
completion. End times are read from each notice's text, and checked by hand against a sample
(see the [accuracy evaluation](../notes/end-time-eval.md)). No time on the site is measured in
the field.

- A notice that only gave a planned finish is left out, because a plan is not evidence the works
  ended then.
- About one outage notice in ten never reports an end. Those are left out too. Checked both ways,
  they run shorter than average, so leaving them out moves the typical time up, not down.
- One notice is counted at most 14 days.

**The ten longest** of each finished month are the outage notices first published that month
whose own update reported the works complete, ranked by the same hours. An event with a notice
cut at 14 days carries a +.

## When a notice closed

A notice counts as closed on the day its own update reports the works complete. One that never
says so counts as closed the first time a twice-daily check finds it gone, so those dates run
late and the lists of what closed in a month are minimums.

A boil-water or do-not-drink notice stays open until Uisce Éireann lifts it, closes it or stops
listing it.

## The ! beside a letter

It marks an active boil-water, do-not-drink or do-not-consume notice in the county. Whether the
water is safe to drink is a different question from how often supply is cut, and one letter
cannot answer both, so the marker sits beside the letter and never changes it.

## Areas

Each notice is listed under the town its pin is in, using the places of the 2022 Census. About
40% of the network runs between towns: a notice there is listed under the rural district around
it, shown as "Around …" with the district's name, to keep it apart from a town of the same name.
The Census counts a city and its suburbs as one place, so the five cities are split into their
local electoral areas instead.
Areas have no letter, because a letter needs a length of water main, and Uisce Éireann publishes
that by supply zone, not by town.

## Supply zones

A supply zone is the area one Uisce Éireann supply serves. About one person in five is on a group
or private scheme instead, which no zone covers. A notice is listed on a zone's page when one of
its pins falls inside the zone, so a notice pinned in two zones is listed on both.

## Changes to how the site measures

**16 December 2026.** A boil-water or do-not-consume notice now stays up until Uisce Éireann
lifts it, closes it or stops listing it. Until then the site stopped showing one 14 days after it
was issued, on the view that an older one had probably been lifted unsaid. More than half of the
lifted notices on record stood longer than that. Twelve warnings came back, the oldest from
August 2022. No letter or typical time moved.

**16 December 2026.** When a boil-water or do-not-consume notice is lifted, Uisce Éireann usually
rewrites the notice itself as the lift and leaves its date alone. The site read the rewritten
notice as a lift with nothing to lift, so 40 notices had dropped out of its history and 5 more
were shown ending the day they began, or with no end. They are back, each from its issue to the
first check that found it lifted. No letter or typical time moved.

**23 November 2026.** Notices titled "Under Investigation" used to be shown as works. Each says
Uisce Éireann is investigating reports of supply disruptions, which is a loss of supply whose
cause is not yet known, so they are now outage notices: red on the bars, in the outage count and
in the typical time. That added 847 notices to the 6,976 outage notices from May to October and
raised the typical time in every one of those months, by 0.2 to 2.7 hours. About 200 of them are
probably the same incident as an outage notice published beside them, and those are counted
twice. The letters did not move: they already counted these notices.

**23 November 2026.** The letters used to count outage notices alone: bursts, interruptions and
unplanned repairs. That left out about half of the notices that warn of a supply disruption,
every planned shut-off among them. The letters now count every supply notice per 100 km of water
main, and the cut-offs moved with the count, from 1 to 5 up to 2 to 8. Every month was
re-lettered: of the 156 county-months from May to October, 59 dropped a letter, 8 rose and 89
kept theirs.

**6 October 2026.** Counties used to be graded on an estimate: each notice was charged to
everyone living within a fixed distance of its pin, for as long as it stood, and the letter was
the share of people's time no notice covered. The feed never says how many people a notice
reaches, and the fixed distance charged a city notice about ten times the people of a rural one.
From then the letters counted outage notices per 100 km of water main, which the feed and Uisce
Éireann's own records do say. The population-weighted figures are gone. Disruptions that never
report an end are no longer given an estimated length: they count as notices and stay out of
every time. The ten largest disruptions, ranked on the estimate, are now the ten longest, ranked
on the time from notice to "works complete"; the day bars, once shaded by the share of a
county's people in range, take one shade; and a notice is placed in the area of the nearest
Census Small Area to its pin.

**15 August 2026.** Disruptions that never report an end used to count as one second long, which
recorded a real outage as having disrupted nobody. They were then charged the typical length of
completed works of the same kind. The national figure moved by hundredths of a point; four
county-months dropped one grade.

**2 August 2026.** An active boil-water or do-not-drink notice used to knock the grade down one
step. It no longer does: a notice affecting 200 people read the same as a county that lost supply
county-wide. It is now a marker beside the grade instead.
