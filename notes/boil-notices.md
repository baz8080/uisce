# Boil notices

**In short:** a boil-water notice never says when it ended. When it is lifted, Uisce Éireann usually edits the original notice to say so, and leaves its date as it was. So the only way to know when it was lifted is to see when the change first appeared. The site checks twice a day, records the first check that saw the lift, and shows the notice from the day it was issued to that check.

The sections down to "The feed retitles the notice as its own lift" are the July and September readings, which took lifts for separate cases. That section corrects them.

Boil-water notices are the weakest class in the dataset. This note records why, what was measured, and the policy that follows — so the question doesn't get re-litigated from scratch. Measurements are from the 2026-07-18 snapshot (7,553 cases).

## The structural problem: a notice cannot end itself

Uisce publishes the lifting of a boil notice as a **separate case**, with a new `reference_num`, titled "Lifting of Boil Water Notice". The original notice's description is never updated to say it ended. Two consequences follow, and they drive everything below.

**The LLM extraction is irrelevant to this class.** Every `boil_notice_issued` case comes back `end_source = not_found`, and correctly so — there is no end-time signal in the text to find. No prompt version will change this, so boil notices are out of scope for the end-time eval work in [end-time-eval.md](end-time-eval.md). Don't read a bad boil-notice number as a prompt failure.

**The only real end signal is a paired lift**, which means cross-case logic: `paired_lift()` in `site.py` matches on county + normalised scheme name (`location`), tolerating a lift timestamped up to 2 days before the issue pin, because multi-pin publishing is not chronologically tidy.

## What that yields today

| | count |
|---|---|
| `boil_notice_issued` cases | 23 |
| …with a real end (paired lift) | **1** (Donegal / Downings) |
| …unpaired | 22 |
| `boil_notice_lifted` cases | 41 |
| …counted as events | 0 — dropped by `IGNORE_CATS` in `classify()`; a lift is good news, not an event |
| …used as pairing signals | fires for 1 issue case |

One in twenty-three. Every other lift in the DB refers to a notice issued **before collection began** (2026-04-20), so it has nothing to pair with. Coverage should improve as history accumulates — the currently-open notices are the natural test — but it is thin now and the policy has to be honest about that.

### Re-measured 2026-09-05: still one, and it will not improve by waiting

The paragraph above expected pairing to grow with history. Seven weeks on, measured on the
2026-09-04 release through `collect_lifts` and `boil_notice_fate` themselves:

| | count |
|---|---|
| `boil_notice_issued` pins / events | 37 / 17 |
| paired | **1** pin, 1 event (Donegal / Downings, still) |
| accrue (Open, younger than the cap, no lift) | 6 pins, 2 events |
| exclude (Open, older than the cap, no lift) | 29 pins, 13 events |
| closed_no_signal | 1 pin, 1 event |
| `boil_notice_lifted` pins / events | 52 / 27, of which 16 events since collection began |

The reason is not history, it is disjoint populations. The 10 issue events published since
collection began name Ardfinnan, Ballymacarbry Upper, Cashel, Golden, Emly, Galbally,
Inishturk, Carrick-on-Suir and Foxrock Park. The 16 lift events published in the same period
name Lissava, Downings, Carrigart, Newport, Ballyshoneen, Pettigo, Kiladysart, Skibbereen,
Glenary, Tullohea, Achill, Cappamore, Tully, Letterfrack and Pomeroy Park. Downings is the one
scheme on both lists. For every other lift, the archive holds no case of any category naming
that scheme in the 90 days before it, save ordinary works (a burst at Achill, a plant
interruption at Letterfrack the same day). The feed publishes the *issue* for some notices
and the *lift* for others, and almost never both; for the lifts, the issue date the text
states is the lift record's own `start_date` half the time (pattern 2 above), so the notice
was never a separate case. Nothing this pipeline can do makes a lift pair with an issue that
was never published.

What that leaves: 13 of the 17 issue events are `Open` in the feed, older than the cap and
never lifted, and the site excludes them, which is right for the figures and
wrong for a reader if any of them is a boil notice genuinely still standing (Carrignagower
since January 2025, Tipperary Town since February). Whether they are standing cannot be told
from the feed, and that is the class's whole problem.

**Recommendation: leave `IGNORE_BOIL_NOTICES` off.** The class carries no duration and never
will, but the two accruing notices and the one paired one are the live drinking-water warnings
the health marker exists for, and flipping the switch removes those to tidy up a number the
site already refuses to publish for this class. The July hope that coverage would grow is
withdrawn; re-measure only if the feed starts publishing issues and lifts for the same
schemes. Do-not-consume: no case in the release carries either `consumption_notice_*`
category any more (the 2026-08-10 purge, see data-quality.md, took them), so the pairing
code for that class is currently exercised by tests alone.

## The feed retitles the notice as its own lift (2026-12-16)

**In short:** almost every lift is the original notice, edited. The site keeps a copy of its database from every build, 242 in all. In those copies, 43 notices show up as issued in one and as lifted in a later one, under the same id. The site had lost 40 of them, and had the wrong dates on 5 more.

The section above concluded that the lifts with no issue on file were notices the feed never published. It published them, then edited them, and a single release cannot show that. The half of lifts whose stated issue date equals their `start_date` (the "lag 0" group below) are these.

What it did to the site, on the 2026-12-16-1816 release:

- A notice whose every pin was retitled fell to the lift exclusion and left the history: **40 notices**, some in force for months (Courtbrack, 28 January to 13 November).
- Where the feed left one pin as issued, or added a separate lift case carrying the issue's date, that pin paired to the lift's `start_date` and closed the day it opened, at 0.0 hours: Galtee, Glenary, Inishturk and Dunmore Glenamaddy. Emly's left-over pin showed no end.

A standing notice was not touched by this, because the rewrite comes with the lift. But the replay shows how long they stand: **21 of the 37 boil notices ran past the 14 days** after which an unlifted one is dropped (median 15.5 days, longest 290), and 4 of the 6 do-not-consume notices. That is evidence against the staleness rule below, and it changed it the same day: see "An unlifted notice stands until the feed lifts it".

**Decision (Barry asked for the fix, 2026-12-16).** `cases.lifted_at` (schema v5) is stamped by `stamp_lifted_at` on the first build that finds a notice retitled as its lift, and cleared if it is issued again. `select_cases` reads a stamped case as the notice it was (`as_issued`), ending at the stamp. A lift case with no stamp is still no event, only a pairing signal, and `read_lift` dates it from `first_seen` where there is one.

- **The lifts before the column existed** are in `data/lifted_at.csv`, replayed from the releases by `uisce-replay-lifted-at` and applied by `backfill` where there is no stamp. Run it again if lifts happen between a replay and the first build that has the column.
- **The stamp is a floor on precision, not a lift time.** It is the first build after the edit. All five notices whose text states an "Effective Date of Lifting" are stamped that day (3) or early the next (2). Reading that line was left out: too few notices carry it, and a date with no time is no better than the build.
- **12 references stay unstamped**: 10 were already lifted in the first release, 30 June; Glenary's June notice was too; and Inishturk's lift is a genuinely separate case. The feed holds no date for them.
- **The two days' slack is gone for an observed lift.** It exists because Downings' lift is stamped a day before its issue. With lifts dated properly it would have closed a notice reissued within two days of the last lift, hiding a live warning. No such reissue is on file. It stays for the old cases with no `first_seen`.
- **The history prints the hours a notice stood**, past the 14-day cap. The cap still bounds the month counts, and the health marker still runs to the lift.

Effect: 40 notices added and 5 corrected; 34 county-month quality counts and 52 health-notice counts changed. Every letter, median, day bar, open count and `health_now` is identical.

**Reopen this if** the feed stops keeping the case id when it retitles a notice.

## An unlifted notice stands until the feed lifts it (2026-12-16)

**In short:** the site used to stop showing a boil-water or do-not-consume notice 14 days after it was issued, in case it had been lifted without anyone saying so. Now that the site can see lifts, it found that more than half of these notices lasted longer than 14 days. So it was hiding warnings that were still in force. It no longer does.

**Decision (Barry, 2026-12-16, issue #171).** A notice the feed has `Open` warns and is listed as open until the feed retitles it, its own text says it was lifted, a lift case pairs to it, or the feed closes or drops it. Both kinds follow one rule in `resolve_case`. This replaces the `exclude` outcome of 2026-07-18 and the close at 14 days of 2026-09-24.

The evidence that answers the old numbers:

- The rule rested on 221165, `Open` while its text said it was lifted. The extraction now reads that text, and `is_open` closes such a case whatever its age (Bansha, 240598, is another).
- 21 of 37 lifted boil notices and 4 of 6 do-not-consume ones stood longer than 14 days.
- None of the 12 notices it was hiding says in its own text that it was lifted.

On release 2026-12-16-2106 those 12 return: Conna, Deelish/Ballinacourty, Galbally, Tipperary Town, Scrahan, Poulnagunogue, Carrignagower and Inisheer (boil); Knockeragh, Laragh Annamoe, Dursey Island and Whiddy Island (do not consume, the last open since August 2022). Open lists, `health_now` and `health_n` change in Cork, Galway, Tipperary, Waterford and Wicklow. Every letter, median and day bar is identical.

- **What a notice charges is still capped at 14 days**, so a notice from before the last fortnight adds no quality event to this month's count while its warning stands.
- **An open standing notice prints no hours**, only "open since": Whiddy Island's would read 37,942.
- **Turned down:** a longer limit such as 300 days. It would drop the oldest on age alone, and nothing on file says those are over.

**Reopen this if** a notice is found `Open` in the feed, with nothing in its text, after water.ie says it was lifted.

## Why unpaired notices can't simply accrue

*Replaced 2026-12-16 by the section above; kept for the evidence it was decided on.*

Before 2026-07-18 an unpaired open notice accrued from its start until now, capped at `CAP_DAYS`. That rests entirely on the feed's `status` field, which goes stale: 8 unpaired notices were older than the 14-day cap, and case **221165** had sat `Open` since 2025-11-13 while *its own description* said the notice had been lifted with immediate effect.

221165 is also the one case where `end_source = lifted_immediate` leaks past the lift exclusion, because that exclusion keys on `work_category` (derived from the **title**), and this record is titled "Boil Water Notice - Tipperary", not "Lifting of…". It is a notice record whose description was overwritten in place with lift text — a third publishing pattern, distinct from the two below.

Accruing those stale notices fabricated roughly 37 merged days of quality time across Cork, Donegal, Mayo, Tipperary and Waterford, landing on **grades, day colouring, `clear_days` and open counts**. Removing it moved Cork 2026-05 from F to D and Donegal 2026-04 from C to B - those grades were being knocked by notices resolved months earlier. (The grade knock was itself removed on 2026-08-02: a health notice is now published as a marker beside the grade rather than moving it. See [statuspage-methodology.md](statuspage-methodology.md). Stale notices still matter here - they colour days, inflate open counts and would raise the marker - so nothing in this note's policy changes.)

## The policy

It lives in `resolve_case` in `site.py`, in the branch for a notice with no end of its own, which do-not-consume notices share (see "Boil notices share the do-not-consume branch" below). Three outcomes:

- **paired** — a matching lift exists; use it as the real end.
- **accrue** — no lift, still `Open`, and its text does not say it was lifted. Warns to now, and charges to `CAP_DAYS` at most. (Until 2026-12-16 one older than `CAP_DAYS` was dropped.)
- **closed_no_signal** — closed with no lift, or its own text says it was already over; token 1-second footprint, as for any no-signal case, so its start day still colours.

### Boil notices share the do-not-consume branch (2027-01-01)

**Decision (Barry, 2027-01-01, issue #197).** `boil_notice_fate` is gone. Boil notices now go through the same branch as do-not-consume notices. If there's a lift, it ends the notice. If not, an open notice runs to now. Otherwise it gets a one-second token. As before, an end read from its own text is not used.

The two branches differed only in three rare cases, and none of them changes the site today. The site was built before and after the change from the 31 December 2026 database, with the clock and the hash seed fixed. All 1,688 files match byte for byte. In the three cases a boil notice is now treated like a do-not-consume notice:

- A notice that says it was already over when it was published gets the one-second token. It is no longer matched to a later lift, and an open one no longer runs to now.
- An open notice with a future start date gets the one-second token on that day, instead of no length at all.
- A notice closed with no lift is marked `untimed`, so its one second isn't shown as a length. If its text reports completion, the history says "reported complete". A do-not-consume notice would use that end.

Turned down: keeping both branches with a comment on how they differ. A reader had to compare them line by line to find that they barely do. Reopen this if boil and do-not-consume notices start being published differently.

`IGNORE_BOIL_NOTICES` (default `False`) drops the class from the metrics entirely. This is a **defensible position, not a panic switch** — with 1 of 23 notices carrying a real end, what survives is a handful of events resting on a status flag we know goes stale. It is left off so genuinely-live notices still surface to users, which is arguably the class's main value: a current boil notice matters to a reader even if its duration is unmeasurable. Flip it if the class stays this thin as history grows.

## `lifted_immediate` (the LLM class) is excluded — settled 2026-07-18

Distinct from the above: `lifted_immediate` is what the *extraction* assigns to lift records. Round 1 of the end-time eval spent 15 of its 32 misses here, so it was measured before being dismissed. 42 pins / 7,553 cases = 0.56%, deduping to **15 distinct lift events**.

The lift text always states the issue date of the notice being lifted ("Uisce Éireann issued a boil water notice … on the 03/05/26"). Comparing that against the record's own `start_date` splits the class:

- **lag > 0** (5 pins, 1 event — Newport, Tipperary): `start_date` is the lift, the text gives the issue, so the pair yields a real 17-day duration.
- **lag 0** (the rest): the stated issue date equals `start_date`, reading as a same-day issue-and-lift.

The lag-0 group is ambiguous, not merely low-value, and that's the blocking reason. **The feed uses `start_date` inconsistently across lift records.** Case 232518 has `start_date` = the issue date, yet carries "Effective Date of Lifting of Boil Water Notice: 07 May 2026" — the real lift is four days later. Case 233792 has the opposite: `start_date` = the lift date. Nothing in a lag-0 row distinguishes "genuinely resolved same-day" from "`start_date` is the issue date and the lift time is unrecorded". Admitting them would plant the shortest durations in the corpus into the median time-to-fix.

So extracting the issue date into the prompt, splitting the class, and adding a `build.py` branch would buy **one usable event out of fifteen**. Rejected on volume. `build.py` keeps `lifted_immediate` in `NO_END_SIGNAL_SOURCES` (NULL duration) and `site.py` drops the records as events. Revisit only if pairing coverage grows materially, in which case the description-derived issue date is the cheaper of the two routes, since it needs no cross-case logic.

The labelling consequence is recorded in [end-time-eval.md](end-time-eval.md): a lift row with the right class and a **null** `local_time` is `correct`. Don't expect the model to copy a time from `start_date` — that's a UTC→local conversion, which is Python's job.

## Three publishing patterns, for anyone extending this

1. **Separate lift case**, `start_date` = lift time, text gives the issue date (233792).
2. **Separate lift case**, `start_date` = issue date, real lift date only in an "Effective Date of Lifting" line (232518).
3. **Notice case updated in place**, title unchanged, description overwritten with lift text (221165).

Pattern 3 is the one that escapes title-based filtering, and it is why the notice's own text is checked (`ended_by_publication`) rather than trusting `work_category` alone to have caught every lift.
