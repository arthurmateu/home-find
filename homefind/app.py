"""Polling: each source (and the co-op page watch) on its own schedule."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
from dataclasses import replace
from datetime import datetime, timedelta

from . import asks, geo, transit
from .apply import AUTO_TIERS, FORMS, SOURCES, load_profile
from .net import Blocked, Fetcher
from .rating import boost, dailies, holds, rate, spot
from .notify import Notifier, print_match, print_reject
from .rules import ORANGE_NOTE, evaluate, placement, tier
from .sources import enabled_sources
from .store import APPLIED_OFFLINE_DAYS, SAME_FLAT_DAYS, Store
from .util import stamp, text

log = logging.getLogger("homefind")
MAX_BACKOFF_MINUTES = 6 * 60
_planner = Fetcher(delay=1)  # transport.rest, for a new flat in the orange (see _trips)
PUSHED_TIERS = ("match", "good")  # new flats in these tiers (rules.tier) are pushed to your phone
CHECK_AFTER_HOURS = 6  # an ad seen online more recently than this isn't looked up to see if it's gone
LOOKUP_RETRY_HOURS = 24  # an ad whose lookup couldn't tell waits this long, so the others get their turn


def _every(cfg: dict, name: str) -> float:
    return float(cfg["sources"].get(name, {}).get("every_minutes", 10)) * 60


def _paused_until(store: Store, name: str) -> float:
    return float(store.meta_get(f"pause:{name}") or 0)


def _due_at(cfg: dict, store: Store, name: str) -> float:
    last = float(store.meta_get(f"last:{name}") or 0)
    return max(last + _every(cfg, name) - 5, _paused_until(store, name))


def _names(cfg: dict, http, only: set[str] | None) -> list[str]:
    names = [s.name for s in enabled_sources(cfg, http)] + (["watch"] if cfg.get("watch") else [])
    return [n for n in names if not only or n in only]


def seconds_until_due(cfg: dict, store: Store, only: set[str] | None = None) -> float:
    soonest = min(_due_at(cfg, store, n) for n in _names(cfg, None, only))
    return min(max(soonest - time.time(), 15), 3600)


def _blocked(store: Store, name: str, every: float, err: Exception) -> None:
    """Back off from a site that blocked us: 2x, 4x, ... its interval, capped at 6 hours."""
    strikes = int(store.meta_get(f"strikes:{name}") or 0) + 1
    pause = min(every * 2**strikes, MAX_BACKOFF_MINUTES * 60)
    store.meta_set(f"strikes:{name}", str(strikes))
    store.meta_set(f"pause:{name}", str(time.time() + pause))
    log.warning("%s: blocked by the site (%s), pausing it for %.0f min", name, err, pause / 60)


class Loop:
    """What --loop is up to, shared with the web UI's thread: the check under way,
    how the last one went, and Check now (`ask`)."""

    def __init__(self, only: set[str] | None = None) -> None:
        self.only = only
        self.running = True                # a check is under way (the loop starts with one)
        self.forced = False                # ... and it's one asked for with Check now
        self.asked = False                 # Check now was pressed and that check hasn't started yet
        self.source: str | None = None     # the source being checked
        self.wakes_at: float | None = None  # when the next scheduled check starts
        self.result: dict | None = None    # how the last check that looked at anything went
        self._wake = threading.Event()

    def ask(self) -> None:
        """Check now: every source that isn't paused, right away (after the check under way, if any)."""
        self.asked = True
        self._wake.set()

    def wake(self) -> None:
        """Ends the wait between checks, without a check (see sleep): homefind was updated."""
        self._wake.set()

    def done(self, result: dict) -> None:
        if result["checked"] or self.forced:
            self.result = {**result, "forced": self.forced, "at": time.time()}
        self.source = None
        self.running = self.forced = False

    def sleep(self, seconds: float) -> bool:
        """Waits until the next check is due or Check now is pressed; True for Check now."""
        self.wakes_at = time.time() + seconds
        self._wake.wait(seconds)
        self._wake.clear()
        self.wakes_at = None
        self.running = True
        self.forced, self.asked = self.asked, False
        return self.forced


def status(cfg: dict, store: Store, loop: Loop | None) -> dict:
    """For the web UI's header: when each source was last checked, and what --loop
    is up to (None: the UI runs on its own, with --serve)."""
    now = time.time()
    sources = [{"name": name, "last": float(store.meta_get(f"last:{name}") or 0) or None,
                "every": _every(cfg, name) / 60,
                "paused_until": _paused_until(store, name) if _paused_until(store, name) > now else None}
               for name in _names(cfg, None, loop.only if loop else None)]
    live = loop and {"running": loop.running, "forced": loop.forced, "asked": loop.asked,
                     "source": loop.source, "next": loop.wakes_at, "result": loop.result}
    return {"sources": sources, "loop": live}


def run_once(cfg: dict, store: Store, http, notifier: Notifier, only: set[str] | None = None,
             dry_run: bool = False, scheduled: bool = False, forced: bool = False,
             loop: Loop | None = None, applier=None) -> dict:
    """One pass. `scheduled` (the --loop mode) only runs sources that are due; `forced`
    (Check now) runs every one that isn't paused after the site blocked us. Tells `loop`
    which source it's on, and `applier` (apply.Applier) of new flats, for Full auto.
    Returns the names checked, the ones that failed, and the counts."""
    now = time.time()
    if not dry_run and store.hide_due():
        log.info("applied-to ads offline for %d days moved to Hidden", APPLIED_OFFLINE_DAYS)

    def skip(name: str) -> bool:
        if only and name not in only:
            return True
        if forced:
            return _paused_until(store, name) > now
        return scheduled and _due_at(cfg, store, name) > now

    results = []
    for src in enabled_sources(cfg, http):
        if skip(src.name):
            continue
        if loop:
            loop.source = src.name
        results.append(_run_source(src, cfg, store, notifier, dry_run, quiet=scheduled, applier=applier))
        if not dry_run:
            store.meta_set(f"last:{src.name}", str(time.time()))
    if cfg.get("watch") and not skip("watch"):
        if loop:
            loop.source = "watch"
        run_watches(cfg, store, http, notifier, dry_run)
        if not dry_run:
            store.meta_set("last:watch", str(time.time()))
        results.append({"name": "watch", "new": 0, "matches": 0})
    new = sum(r["new"] for r in results)
    matched = sum(r["matches"] for r in results)
    summary = {"checked": [r["name"] for r in results], "failed": [r["name"] for r in results if r.get("failed")],
               "new": new, "matches": matched}
    if scheduled and results and not dry_run:
        log.info("checked %s%s: %s", ", ".join(summary["checked"]), " (Check now)" if forced else "",
                 f"{new} new, {matched} matching" if new else "nothing new")
    return summary


def _sweep_due(cfg: dict, store: Store, name: str) -> bool:
    hours = cfg["sources"].get(name, {}).get("sweep_every_hours")
    return bool(hours) and time.time() - float(store.meta_get(f"sweep:{name}") or 0) >= hours * 3600


def _run_source(src, cfg, store, notifier, dry_run, quiet=False, applier=None) -> dict:
    first_run = not dry_run and store.meta_get(f"init:{src.name}") is None
    handled: set[str] = set()
    online: set[str] = set()  # every ad the search came across
    seen = (lambda key: key in handled) if dry_run else store.seen
    # A sweep pages through everything (sources stop paging at ads they've seen before).
    sweep = not dry_run and _sweep_due(cfg, store, src.name)
    if sweep:
        store.meta_set(f"sweep:{src.name}", str(time.time()))
    matches: set[str] = set()
    scanned = new = 0
    details_blocked = False
    started = time.monotonic()
    try:
        for listing in src.search((lambda key: False) if sweep else seen):
            scanned += 1
            online.add(listing.key)
            if listing.key in handled or seen(listing.key):
                if not dry_run:
                    store.touch(listing.key)
                continue
            verdict = evaluate(listing, cfg, final=not src.needs_enrich)
            if verdict.ok and src.needs_enrich:
                if details_blocked:
                    continue  # not stored: retried next run
                try:
                    listing = src.enrich(listing)
                except Blocked as e:
                    log.warning("%s: detail pages blocked (%s); will retry next run", src.name, e)
                    details_blocked = True
                    continue
                except Exception as e:  # noqa: BLE001 - one broken listing must not stop the source
                    log.warning("%s: could not load %s (%s)", src.name, listing.url, e)
                    continue
                listing.signals["enriched"] = True
                verdict = evaluate(listing, cfg, final=True)
            handled.add(listing.key)
            new += 1
            if dry_run:
                (print_match if verdict.ok else print_reject)(listing, verdict)
                continue
            pushed = fresh = False
            level, parts = None, []
            if verdict.ok:
                matches.add(listing.key)
                earlier = store.repost_of(listing, fingerprint(listing, verdict))
                if earlier and _first_here(store, listing, verdict):
                    verdict.notes.append(f"new on {listing.source}, same rent/size/postcode as {earlier}")
                    earlier = None
                if earlier:
                    verdict.notes.append(f"same rent/size/postcode as {earlier}")
                place = geo.locate(listing, store.places())
                trips = _trips(cfg, store, listing, place)
                score, parts = rate(listing, verdict, stamp(), cfg, place=place, trips=trips)
                print_match(listing, verdict, score)
                near = boost(cfg, listing, place, trips)
                level = tier(listing, verdict, cfg, bool(near))
                fresh = not first_run and not earlier
                if fresh and level in PUSHED_TIERS:
                    said = replace(verdict, notes=boosted_notes(cfg, listing, verdict, near))
                    pushed = notifier.listing(listing, said, score,
                                              [p.label for p in parts if p.chip and not p.points] + holds(parts), level)
            store.add(listing, verdict, notified=pushed)
            if fresh and applier and level in AUTO_TIERS and listing.source in FORMS:
                # what its ad asks you to write, drafted now (asks.py): ✉ Apply needn't wait for Claude
                asks.prepare(cfg, cfg["run"]["db_path"], listing, load_profile(cfg["apply"]["profile"])[0])
            if fresh and applier:
                applier.auto(listing, verdict, level, store, holds(parts))
    except Blocked as e:
        if not dry_run:
            _blocked(store, src.name, _every(cfg, src.name), e)
        else:
            log.warning("%s: blocked by the site (%s)", src.name, e)
        return {"name": src.name, "new": new, "matches": len(matches), "failed": True}
    except Exception:  # noqa: BLE001
        log.exception("%s: failed (the site may have changed its layout)", src.name)
        return {"name": src.name, "new": new, "matches": len(matches), "failed": True}
    if not dry_run and store.meta_get(f"strikes:{src.name}") not in (None, "0"):
        store.meta_set(f"strikes:{src.name}", "0")
    if sweep and not src.complete:
        log.warning("%s: the sweep missed some ads (they shift pages as ads come and go); trying again in %s h",
                    src.name, cfg["sources"][src.name]["sweep_every_hours"])
    if not dry_run:
        offline = _find_offline(src, cfg, store, online)
        if offline:
            log.info("%-14s %d ad%s taken offline", src.name, len(offline), "s" * (len(offline) > 1))
    if first_run:
        store.meta_set(f"init:{src.name}", stamp())
    if not quiet or new or first_run:
        log.info("%-14s scanned %3d  new %3d  matches %d  (%.0fs)%s", src.name, scanned, new, len(matches),
                 time.monotonic() - started,
                 "  [first run: stored, not pushed]" if first_run and matches else "")
    return {"name": src.name, "new": new, "matches": len(matches)}


def _find_offline(src, cfg: dict, store: Store, online: set[str]) -> list[str]:
    """Finds ads that were taken offline, files them away (see Store.mark_gone)
    and returns their keys. After a search that saw every ad on the
    site, that's all the stored ones it didn't see. Otherwise a few older ads
    get looked up, `check_per_run` per run (see _to_check)."""
    if src.complete:
        gone = store.online_keys(src.name) - online
        store.mark_gone(gone, "deleted")
        return sorted(gone)
    if not src.can_probe:
        return []
    gone, failed = [], _failed_lookups(store, src.name)
    due = [r for r in _to_check(src, cfg, store) if r.listing.key not in failed]
    for r in due[: int(src.opts.get("check_per_run", 5))]:
        try:
            if _look_up(src, cfg, store, r):
                gone.append(r.listing.key)
        except Blocked:
            break
        except Exception as e:  # noqa: BLE001 - leave the rest for next run
            log.warning("%s: could not check %s (%s); the others go first, this one again in %d h",
                        src.name, r.listing.url, e, LOOKUP_RETRY_HOURS)
            failed[r.listing.key] = stamp()
            store.meta_set(f"lookup_failed:{src.name}", json.dumps(failed))
            break
    return gone


def _failed_lookups(store: Store, name: str) -> dict[str, str]:
    """`name`'s ads whose lookup couldn't tell in the last LOOKUP_RETRY_HOURS ({key: when}). Without this, the
    one that's first in line (_to_check: applied, and least recently seen) would be the only one ever tried
    while its page can't be read (an Immowelt ad behind DataDome's bot check, every hour for weeks)."""
    try:
        tried = json.loads(store.meta_get(f"lookup_failed:{name}") or "{}")
    except ValueError:
        tried = {}
    since = stamp(datetime.now() - timedelta(hours=LOOKUP_RETRY_HOURS))
    return {k: at for k, at in tried.items() if isinstance(at, str) and at >= since} if isinstance(tried, dict) else {}


def _to_check(src, cfg: dict, store: Store) -> list:
    """Ads to look up, most useful first (Row.priority: applied, the ones that pass,
    ones you hid; of the ones that pass, those with no tier, which only show near work, last);
    least recently seen first. Leaves out ads seen online in the last
    CHECK_AFTER_HOURS and ones never shown (Row.shown)."""
    cutoff = stamp(datetime.now() - timedelta(hours=CHECK_AFTER_HOURS))
    due = [r for r in store.all_rows(src.name)
           if not r.gone and r.last_seen < cutoff and r.shown and src.can_look_up(r.listing)]
    return sorted(due, key=lambda r: (r.priority, r.priority == 1 and not tier(r.listing, r.verdict, cfg), r.last_seen))


def _look_up(src, cfg: dict, store: Store, row) -> bool:
    """Looks one ad up. Taken offline: files it away and returns True. Still up:
    keeps what the lookup filled in, if anything (with a new verdict to match).
    Raises when it can't tell; a site that blocks us is paused first."""
    before = row.listing.to_dict()
    try:
        why = src.offline(row.listing)
    except urllib.error.HTTPError as e:
        if e.code not in (404, 410):
            raise
        why = "deleted"
    except Blocked as e:
        _blocked(store, src.name, _every(cfg, src.name), e)
        raise
    if why:
        store.mark_gone([row.listing.key], why)
    else:
        store.touch(row.listing.key)
        if row.listing.to_dict() != before:
            store.update_listing(row.listing, evaluate(row.listing, cfg, final=True))
    return bool(why)


def check_offline(cfg: dict, store: Store, http, notifier: Notifier) -> None:
    """--check-offline: finds every ad taken offline now, instead of
    `check_per_run` per hourly check. Lookups take turns between the sites, so
    none gets many requests in a row; sources that can't look up a single ad,
    or that sweep (inberlinwohnen: fewer requests than an ad each), go through
    all their pages instead."""
    queues, sweepers = {}, set()
    for src in enabled_sources(cfg, http):
        if src.can_probe and not src.opts.get("sweep_every_hours"):
            queues[src] = _to_check(src, cfg, store)
        else:
            sweepers.add(src.name)
            store.meta_set(f"sweep:{src.name}", "0")  # due now
    if sweepers:
        run_once(cfg, store, http, notifier, only=sweepers)
    total = sum(len(q) for q in queues.values())
    log.info("looking up %d ads (%s)", total, ", ".join(f"{s.name} {len(q)}" for s, q in queues.items()))
    stats = {src.name: [0, 0] for src in queues}  # looked up, offline
    while queues:
        for src in list(queues):
            if not queues[src]:
                del queues[src]
                continue
            row = queues[src].pop(0)
            try:
                stats[src.name][1] += _look_up(src, cfg, store, row)
                stats[src.name][0] += 1
            except Blocked:
                del queues[src]
            except Exception as e:  # noqa: BLE001 - the hourly checks pick up the rest
                log.warning("%s: could not check %s (%s); skipping the rest of %s", src.name, row.listing.url, e, src.name)
                del queues[src]
    for name, (looked, gone) in stats.items():
        log.info("%-14s looked up %3d  taken offline %d", name, looked, gone)


def recheck(cfg: dict, store: Store) -> tuple[int, int, int]:
    """Re-apply the rules to every stored listing, offline. Listings that now
    pass but were rejected before their detail page was loaded are dropped, so
    the next run fetches them properly; unless you applied to or hid them, or
    they're offline (no next run would bring them back): those just get the new verdict."""
    needs_enrich = {s.name for s in enabled_sources(cfg, None) if s.needs_enrich}
    changed = forgotten = 0
    rows = list(store.all_rows())
    for row in rows:
        listing, old = row.listing, row.verdict
        # A match was loaded in full when it was stored, or stored before its source had detail
        # pages to load (inberlinwohnen's before Nov 2026): either way, there's nothing to fetch again.
        complete = listing.source not in needs_enrich or listing.signals.get("enriched") or old.ok
        verdict = evaluate(listing, cfg, final=bool(complete))
        if verdict.ok and not complete and not (row.status or row.gone):
            store.forget(listing.key)
            forgotten += 1
        elif verdict.to_dict() != old.to_dict():
            store.update_verdict(listing.key, verdict)
            changed += 1
    return len(rows), changed, forgotten


def fingerprint(listing, verdict) -> str:
    """Same flat reposted, or listed on two portals: same rent, size and postcode."""
    return f"{round(verdict.warm or 0)}|{round(listing.size_sqm or 0)}|{listing.zip_code or listing.district}"


BOOSTED_NOTE = "heads-up: orange, not red"  # where it is, for a flat rating.boost takes a tier up


def boosted_notes(cfg: dict, listing, verdict, near: tuple[str, int] | None) -> list[str]:
    """The verdict's notes, for a flat in the orange that rating.boost takes a tier up (`near`) with a warning
    first in place of the plain orange one: its tab says Match or Good, but it isn't in the red you're after.
    For the card and the push; the verdict itself (in the database) keeps its own notes."""
    if not near or placement(listing, cfg)[0] != "edge":
        return verdict.notes
    name, minutes = near
    return [f"{BOOSTED_NOTE} (a tier up for being {minutes} min from {name})",
            *(n for n in verdict.notes if n != ORANGE_NOTE)]


def _trips(cfg: dict, store: Store, listing, place: dict | None) -> dict:
    """Store.trips, having asked BVG's planner first how long work takes from a new flat in the orange,
    when a [bonus] daily place with boost = true could take it a tier up (rating.boost): its push and
    Full auto go by its tier, and the map thread would only ask in a few minutes. From where the score
    measures (the house, else the street or postcode's middle); if that isn't known yet, no tier up."""
    frm = spot(listing, place) or (place and (place["lat"], place["lon"]))
    if frm and placement(listing, cfg)[0] == "edge" and any(d.get("boost") for d in dailies(cfg, frm)):
        try:
            transit.fill(cfg, store, [frm], _planner)
        except Exception as e:  # noqa: BLE001 - the flat still gets its tier, without the boost
            log.warning("couldn't ask how long work takes from %s (%s)", listing.key, e)
    return store.trips()


def _first_here(store: Store, listing, verdict) -> bool:
    """A match with the fingerprint of an earlier one (Store.repost_of): is it the flat's first
    on a site you apply on (apply.SOURCES), with you having neither applied to it nor hidden it
    on the other site? That's news: you wait for it to turn up there."""
    if listing.source not in SOURCES:
        return False
    fp = fingerprint(listing, verdict)
    since = stamp(datetime.now() - timedelta(days=SAME_FLAT_DAYS))
    before = [r for r in store.all_rows() if r.first_seen >= since and r.verdict.ok
              and fingerprint(r.listing, r.verdict) == fp]
    return not any(r.listing.source == listing.source or r.choice for r in before)


# A line the site's own PHP printed into the page ("Deprecated: ... in /var/www/....php on line 12"): it comes and
# goes with their updates, and is no new flat.
PHP_ERROR = re.compile(r"(Deprecated|Notice|Warning|Strict Standards|Fatal error|Parse error)\s*:\s")


def run_watches(cfg, store, http, notifier, dry_run=False) -> None:
    """Page-change watch for landlords without a parser: reports lines of text
    that weren't on the page last time."""
    checked = changed = 0
    for w in cfg["watch"]:
        name, url = w["name"], w["url"]
        try:
            page = http.get(url)
        except Exception as e:  # noqa: BLE001
            log.warning("watch %s: %s", name, e)
            continue
        lines = list(dict.fromkeys(l for l in text(page).split("\n") if len(l) >= 12 and not PHP_ERROR.match(l)))
        if dry_run:
            print(f"  ◆ watch {name}: {len(lines)} lines of text")
            continue
        checked += 1
        old = store.page_lines(url)
        store.save_page(url, name, lines)
        if old is None:
            log.info("watch %-26s baseline saved (%d lines)", name, len(lines))
            continue
        previous = set(old)
        added = [l for l in lines if l not in previous]
        if added:
            changed += 1
            print(f"  ◆ {name} changed: {url}")
            for line in added[:6]:
                print(f"      + {line[:110]}")
            notifier.page_changed(name, url, added)
    if not dry_run and changed:
        log.info("%-14s %d of %d co-op pages changed", "watch", changed, checked)
