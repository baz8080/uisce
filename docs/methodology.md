# How the site measures

**In short:** each county gets a letter from A to F every month. The letter is based on how many supply notices Uisce Éireann published for every 100 km of water main in the county. A means fewest. Beside the letter is the typical time it took to fix an outage.

This page explains how the site works these out. The measurements behind each choice are in the project's [notes](../notes/README.md).

## Where the data comes from

Uisce Éireann publishes its notices as pins on a map. The site reads that map twice a day. It keeps every notice it has seen, even after Uisce Éireann takes it down.

The site only knows what Uisce Éireann announces. It can't see what happens at your tap.

## What counts

- A **supply notice** warns that your water may go off or run low. That covers outages, restrictions, low pressure and planned works.
- An **outage notice** is a supply notice for something unplanned, such as a burst main, a pump failure or a problem at a treatment plant. A report of lost supply that Uisce Éireann is still investigating is an outage notice too.
- Boil-water, do-not-drink and discolouration notices are shown on the site, but not counted.
- Planned works that repeat, such as "every night from 10pm to 7am for three weeks", count as one notice, and not as an outage.
- A notice counts in the month it starts.

Planned works count because a planned shut-off still leaves people without water. The water regulators in Ireland and Britain count them too.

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

The current month is graded on the last 30 days. That way a letter doesn't jump back to A on the first of the month. It can also change when nothing new is published, as older notices fall out of the 30 days.

The cut-offs are reviewed once a year. April 2026 has no letter, because the site only started collecting on 20 April.

A letter counts notices. It doesn't measure how big or how long they were. A burst in a village counts the same as one in a city, and a three-hour planned shut-off counts the same as a three-day outage.

It also depends on how Uisce Éireann writes things up. A week of works announced with a new notice every day counts as seven. The same week announced once counts as one.

## Which county a notice counts for

The length of water main in each county comes from Uisce Éireann. It is split into supply zones, and each zone is run by one county council.

A few zones cross a county line. The Drogheda zone, for example, is run from Louth but also serves part of Meath. A notice in that part of Meath counts for Louth. That way the notices and the length of main they are measured against are in the same county.

A notice that isn't in any zone counts for the county named on the notice.

Each county page says how many of its notices count for another county.

## How long an outage took

The typical time runs from an outage notice being published to the update saying the works are complete. Half of outages took longer than this, and half took less.

It is a minimum. The clock starts when the notice is published, which is usually after the water has already gone off.

Some outages are left out:

- Ones that only gave a planned finish time. A plan doesn't tell you when the works actually ended.
- Ones that say the works are complete, but are dated after that. This is about one in thirty. Uisce Éireann sometimes publishes a notice late, or changes its date afterwards.
- Ones that never report an end, about one in sixteen. They tend to be shorter than average, so leaving them out makes the typical time a little longer, not shorter.

Each notice counts for 14 days at most.

The site reads each end time from the text of the notice. Those readings were checked by hand against a sample, in the [accuracy evaluation](../notes/end-time-eval.md).

**The ten longest** are the longest outages of each finished month, timed the same way. A time marked + was cut off at 14 days.

## When a notice closed

A notice closes on the day its update says the works are complete. If it never says so, it closes when the site first finds it gone. The site checks twice a day, so these dates can be late.

A boil-water or do-not-drink notice stays open until Uisce Éireann lifts it, closes it or takes it down.

## The ! beside a letter

The ! means there is a boil-water, do-not-drink or do-not-consume notice in the county right now. It doesn't change the letter. Whether the water is safe to drink is a separate question from how often it goes off.

## Areas

Each notice is listed under the town it is in, using place names from the 2022 Census. A notice outside a town is listed under the rural area around it, shown as "Around …".

The five cities are split into smaller areas, because the Census treats each city and its suburbs as one place.

Areas don't get a letter. Uisce Éireann publishes the length of water main by supply zone, not by town.

## Supply zones

A supply zone is the area served by one Uisce Éireann water supply. About one person in five gets their water from a group or private scheme instead, and those aren't in any zone.

A notice is listed on a zone's page if it is inside that zone. A notice in two zones is listed on both.

## Changes to how the site measures

**24 December 2026.** The site had misread the end time on 41 notices, and they're now corrected. September's typical time went from 12.4 to 12.2 hours, and October's from 17.1 to 17.0. The biggest change was in Mayo, where September's went from 11.5 to 7.8 hours. No county's letter changed.

**24 December 2026.** Some notices say the works are complete, but are dated after that. The site used to say they never reported an end. That was wrong, so they now have their own count. There are 309 of them among the outage notices since April. No letters or typical times changed.

**16 December 2026.** Boil-water and do-not-consume notices now stay on the site until Uisce Éireann lifts them, closes them or takes them down. Before this, the site hid them after 14 days, assuming they had probably been lifted. But more than half of lifted notices had lasted longer than 14 days. Twelve warnings came back, the oldest from August 2022. No letters or typical times changed.

**16 December 2026.** When Uisce Éireann lifts a boil-water or do-not-consume notice, it usually edits the original notice instead of publishing a new one. The site wasn't handling this, so 40 notices had disappeared from its history and 5 more showed the wrong end. They are fixed. No letters or typical times changed.

**23 November 2026.** Notices titled "Under Investigation" now count as outages, not works, because they report that people have lost supply. This added 847 outage notices from May to October, and raised the typical time in each of those months by between 0.2 and 2.7 hours. About 200 of them are probably the same incident as another outage notice, so those are counted twice. The letters didn't change, because they already counted these notices.

**23 November 2026.** Letters used to count outage notices only. That left out about half the notices that warn of lost supply, including every planned shut-off. Letters now count every supply notice, and the cut-offs were raised to match. Of the 156 county-months from May to October, 59 got a worse letter, 8 got a better one and 89 stayed the same.

**6 October 2026.** Letters used to be based on an estimate of how many people each notice affected, counting everyone within a fixed distance of its pin. The notices never say how many people they affect, and the estimate counted about ten times more people for a city notice than a rural one. Letters switched to outage notices per 100 km of water main, which the data does support. Outages that never report an end no longer get an estimated length. The "ten largest" became the "ten longest", and the day bars now use one colour for a disruption.

**15 August 2026.** Outages that never reported an end used to count as one second long. They were given the typical length of finished works of the same kind instead. Four county-months went down one letter.

**2 August 2026.** An active boil-water or do-not-drink notice used to lower the county's letter by one. That meant a notice affecting 200 people counted the same as a county-wide outage. It no longer changes the letter, and shows as a ! beside it instead.
