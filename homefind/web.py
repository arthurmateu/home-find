"""Local web UI at http://localhost:<web_port>: browse listings, flip through
photos, apply (apply.py), mark the ones you applied to or hide them. A flat on
several sites gets one card (see flats). Runs inside --loop (or --serve) on
127.0.0.1 only; with [phone] set up, on a second port too, for your phone (phone.py).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from collections import defaultdict
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import app, apply, area, asks, avoid, geo, keep, messenger, net, phone, replies, translate, update
from .notify import headline
from .rating import band, boost, info, rate
from .rules import street_key, tier
from .util import parse_published, stamp, street_of
from .store import SAME_FLAT_DAYS, Row, Store

log = logging.getLogger("homefind")
PAGE = Path(__file__).with_name("ui.html")
CSP = ("default-src 'self'; img-src * data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")
STATUSES = (None, "applied", "hidden")
STAGES = (None, "replied", "invited", "viewing", "turned_down", "got_it", "withdrawn")  # how far an application got
PHOTO_EXTENSIONS = {extension: kind for kind, extension in net.PHOTO_TYPES.items()}
APPLIED_SEEN = "applied_seen"  # meta: when you last looked at the Applied tab (/api/applied-seen), on any device
# Only for the Firefox helper, on this PC: never answered for the phone (your profile from apply.toml above all).
WAIT_SECONDS = 25  # /api/apply-wait's longest answer: well under nginx's 60 s, on the phone's way here
ANSWER_WAIT = 20   # how long the helper's report of a security check waits for your answer (see Handler._apply)
PAUSE_MS = 3000    # /api/apply-pause's longest
HELPER_ONLY = {"/homefind.user.js", "/api/apply-profile", "/api/is24-sync", "/api/apply-hello",
               "/api/apply-report", "/api/is24-messages", "/api/apply-pause"}
# A flat on several sites: its card shows and opens the first of these sites' ads that's online. berlinovo's own
# before ImmoScout24's: applying where the landlord put it up first may put you at the front of its queue.
FIRST_CHOICE = ("berlinovo", "immoscout")


def _address(listing) -> tuple[str | None, str | None, str | None]:
    """Street, house number and its letter, spelling-proof ("Schlangenbader Str. 20 C" ->
    "schlangenbader strasse", "20", "c"); None for what the address doesn't say."""
    street = street_of(listing.address)
    if not street:
        return None, None, None
    m = re.match(r"(.+?)\s+(\d+)\s*([a-z]\b)?", street_key(street))
    return (m.group(1), m.group(2), m.group(3)) if m else (street_key(street), None, None)


def _copies(a: Row, b: Row) -> bool:
    """Two ads with the same fingerprint (app.fingerprint), on two sites: the same flat, unless their
    cold rents, streets or house numbers differ, or they were first seen SAME_FLAT_DAYS or more apart. Two
    that are both the landlord's own page (inberlinwohnen's ad of a berlinovo flat, and berlinovo's) are
    the same flat if it's the same page: a block has a dozen flats alike, each with its own."""
    la, lb = a.listing, b.listing
    if la.source == lb.source or (la.cold_rent and lb.cold_rent and abs(la.cold_rent - lb.cold_rent) > 1):
        return False
    if urlsplit(la.url).hostname == urlsplit(lb.url).hostname:  # one landlord's site: inberlinwohnen's link, berlinovo's own ad
        return la.url.rstrip("/").lower() == lb.url.rstrip("/").lower()
    if any(x and y and x != y for x, y in zip(_address(la), _address(lb))):
        return False
    return abs(datetime.fromisoformat(a.first_seen) - datetime.fromisoformat(b.first_seen)) < timedelta(days=SAME_FLAT_DAYS)


def _lead(r: Row) -> tuple:
    """Of a flat's ads, the one its card shows and opens: online, then by FIRST_CHOICE, then the first seen."""
    choice = FIRST_CHOICE.index(r.listing.source) if r.listing.source in FIRST_CHOICE else len(FIRST_CHOICE)
    return r.gone is not None, choice, r.first_seen


def flats(cfg: dict, store: Store) -> list[list[Row]]:
    """The listings the web UI shows (Row.shown), newest first, grouped by flat: the
    same flat on several sites (see _copies) is one group, its lead first (see _lead). Where one
    site has two ads that could be it (identical flats in one building), all of them stay apart."""
    rows = [r for r in store.all_rows() if r.shown]
    alike = defaultdict(list)
    for r in rows:
        if r.verdict.warm and r.listing.size_sqm and (r.listing.zip_code or r.listing.district):
            alike[app.fingerprint(r.listing, r.verdict)].append(r)
    grouped = {}  # listing key -> its flat
    for left in alike.values():
        while left:
            flat, todo = [], [left.pop()]
            while todo:  # every ad that's a copy of one in the flat
                r = todo.pop()
                flat.append(r)
                rest = []
                for o in left:
                    (todo if _copies(r, o) else rest).append(o)
                left = rest
            if len(flat) > 1 and len({r.listing.source for r in flat}) == len(flat):
                flat.sort(key=_lead)
                grouped.update((r.listing.key, flat) for r in flat)
    out, done = [], set()
    for r in rows:
        flat = grouped.get(r.listing.key, [r])
        if flat[0].listing.key not in done:
            done.add(flat[0].listing.key)
            out.append(flat)
    return out


CHOICE_RANK = {"applied": 2, "hidden": 1}


def _state(flat: list[Row]) -> dict:
    """Where the flat's card goes: where you put any of its ads, Applied before Hidden (Mark
    applied and Hide go to all of them, but an ad that came later, or the one the Firefox helper
    marked applied, may be alone in it). Taken offline once every ad is."""
    s = max(flat, key=lambda r: (CHOICE_RANK.get(r.choice, 0), r.applied_at is not None))
    state = {k: getattr(s, k) for k in ("status", "gone", "gone_at", "status_if_back", "hide_at", "applied_at",
                                        "applied_by")}
    if s.gone and not flat[0].gone:  # still online on another site
        state.update(status=s.choice, status_if_back=s.choice, gone=None, gone_at=None, hide_at=None)
    staged = next((r for r in flat if r.stage), None)  # an ad that came later doesn't have it
    state["stage"], state["stage_at"] = (staged.stage, staged.stage_at) if staged else (None, None)
    return state


def _on_is24(on_is24: dict[str, dict], flat: list[Row]) -> dict:
    """When you last wrote to the landlord on ImmoScout24 about any of the flat's ads, and when the viewing there is
    and where it stands (messenger.yours): the latest, or None."""
    ours = [on_is24.get(r.listing.key.partition(":")[2]) or {} for r in flat if r.listing.source == "immoscout"]
    viewing = max((o for o in ours if o.get("viewing_on")), key=lambda o: o["viewing_on"], default={})
    return {"wrote": max((o["wrote"] for o in ours if o.get("wrote")), default=None),
            "viewing_on": viewing.get("viewing_on"), "viewing_state": viewing.get("viewing_state")}


_area_lock = threading.Lock()  # one pick from the map at a time: each re-checks every flat (see Handler._area);
# also one change to the streets to avoid at a time: both are kept in settings.json

_page = {"seen": "", "since": 0.0, "build": ""}  # see build
_page_lock = threading.Lock()


def build() -> str:
    """Changes when ui.html does, so an open page can tell it's out of date and reload itself into
    it. Only once ui.html has stayed the same for update.SETTLE_SECONDS: an edit is often a few saves."""
    now = hashlib.sha1(PAGE.read_bytes()).hexdigest()[:12]
    with _page_lock:
        if now != _page["seen"]:
            _page.update(seen=now, since=time.monotonic())
        if not _page["build"] or time.monotonic() - _page["since"] >= update.SETTLE_SECONDS:
            _page["build"] = now
        return _page["build"]


def payload(cfg: dict, store: Store, loop: app.Loop | None = None, applier: apply.Applier | None = None,
            updater: update.Updater | None = None) -> dict:
    now = datetime.now()
    places, trips, nets, mail, ticked = store.places(), store.trips(), store.broadband(), store.replies(), store.todos_done()
    synced = messenger.status(store)["read"]
    read_on_is24 = synced and stamp(datetime.fromtimestamp(synced))  # its message mails up to then are read there
    on_is24 = messenger.yours(store)
    translated = translate.kept(store)
    listings = []
    for flat in flats(cfg, store):
        row = flat[0]
        listing, verdict, first_seen = row.listing, row.verdict, row.first_seen
        place = geo.locate(listing, places)
        score, parts = rate(listing, verdict, first_seen, cfg, now, place, trips)
        near = boost(cfg, listing, place, trips)
        level = tier(listing, verdict, cfg, bool(near))
        if not level and verdict.ok and not any(r.applied for r in flat):  # too little in the orange (see tier)
            continue

        posted = parse_published(listing.published, first_seen)
        listings.append({
            "key": listing.key,
            "source": listing.source,
            "url": listing.url,
            "title": listing.title,
            "headline": headline(listing, verdict),
            "landlord": listing.landlord,
            "first_seen": first_seen,  # this ad's: one on ImmoScout24 after another site had the flat is news
            "last_seen": row.last_seen,
            "images": keep.urls(cfg, listing),  # the kept copies, once fetched
            "documents": keep.documents(cfg, listing),  # [{label, url}]: PDFs (floor plans, ...), kept likewise
            "description": listing.description,
            "english": translate.english(cfg, translated, listing),  # {lang, text}, None until translated
            "ok": verdict.ok,  # False: you applied to it, but it wouldn't pass any more (see Row.shown)
            "tier": level,  # its tab, if it passed: match or good
            **_state(flat),  # status, gone, gone_at, status_if_back, hide_at, applied_at, applied_by, stage, stage_at
            "replies": replies.for_flat(mail, [r.listing.key for r in flat], read_on_is24, ticked),  # newest first
            **_on_is24(on_is24, flat),  # wrote, viewing_on, viewing_state
            # On several sites: each one's ad, this card's first. Empty when it's only on one.
            "ads": [{"key": r.listing.key, "source": r.listing.source, "url": r.listing.url, "gone": r.gone,
                     "gone_at": r.gone_at, "ok": r.verdict.ok, "reasons": r.verdict.reasons}
                    for r in flat] if len(flat) > 1 else [],
            "applying": applier and applier.step(listing.key),
            "reasons": verdict.reasons,
            "codes": verdict.codes,
            "flags": verdict.flags,
            "notes": app.boosted_notes(cfg, listing, verdict, near),
            "score": score,
            "band": band(score),
            "why": [list(p) for p in parts],  # [points, label, chip, in_info]
            # [chip, full text, row, pill, quick]: work, the nearest supermarket and stations, the internet
            "info": info(cfg, listing, place, trips, nets),
            "warm": verdict.warm or listing.warm_rent,
            "size": listing.size_sqm,
            "posted": stamp(posted) if posted else first_seen,
            "geo": place and {k: place[k] for k in ("lat", "lon", "precision", "radius")},  # None until looked up
            "street": street_of(listing.address),  # with the number when the ad gives it: for "Avoid this street"
            "locality": geo.locality(listing, place),
        })
    return {"listings": listings, "highlight": cfg["run"].get("highlight_sources") or [],
            "checks": app.status(cfg, store, loop), "build": build(),
            "mail": replies.status(store, cfg),  # reading replies: when the mailbox was last read, any problem
            "applied_seen": store.meta_get(APPLIED_SEEN),  # the Applied tab last looked at: news since is marked new
            "apply": applier and {"switches": apply.switches(store), "problem": applier.problem(),
                                  "forms": list(apply.FORMS), "max_per_day": cfg["apply"]["max_per_day"],
                                  "waits": applier.waits(),  # the sites whose turn it isn't: ✉ Apply waits there
                                  "helper": helper(store), "version": apply.version(store)},
            "update": updater and updater.status()}  # homefind's code or config changed: see update.py


def helper(store: Store) -> str | None:
    """The Firefox helper (apply.user.js) as last heard from: None (never), "current" or "outdated"."""
    seen = json.loads(store.meta_get("apply_helper") or "null")
    return seen and ("current" if seen["version"] == apply.version(store) else "outdated")


class Handler(BaseHTTPRequestHandler):
    server_version = "homefind"
    cfg: dict = {}
    loop: app.Loop | None = None  # the --loop run this UI belongs to; None with --serve
    applier: apply.Applier | None = None
    casa = None                   # casa.Publisher: told when something the family page shows changes
    keeper = None                 # keep.Keeper: told when you may have applied to a flat
    updater: update.Updater | None = None
    phone = False                 # PhoneHandler: the phone's requests, through the tunnel

    def log_message(self, fmt, *args):
        log.debug("web: " + fmt, *args)

    def _store(self) -> Store:
        """A connection of this request's own (they're handled on threads)."""
        return Store(self.cfg["run"]["db_path"])

    def _local(self) -> bool:
        # Rejects requests addressed to any other host name (DNS rebinding).
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ("localhost", "127.0.0.1", "::1")

    def _allowed(self, path: str) -> bool:
        return self._local()

    def _send(self, code: int, body: bytes = b"", ctype: str = "text/plain; charset=utf-8", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self):
        self._send(403, b"forbidden")

    def _read(self, listings: bool = True) -> dict:
        """The payload, or (listings=False) just the status for the header."""
        with self._store() as store:
            if not listings:
                return app.status(self.cfg, store, self.loop)
            data = payload(self.cfg, store, self.loop, self.applier, self.updater)
        data["phone"] = self.phone
        return data

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self._allowed(path):
            return self._refuse()
        if path == "/":
            data = json.dumps(self._read(), ensure_ascii=False).replace("</", "<\\/")
            page = PAGE.read_text(encoding="utf-8").replace("__DATA__", data)
            return self._send(200, page.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})
        photo = re.fullmatch(r"/photos/(\w[\w.-]*)/(\d+(\.\w+))", path)  # one kept by keep.py
        if photo and photo[3] in PHOTO_EXTENSIONS:
            try:
                body = (keep.root(self.cfg) / photo[1] / photo[2]).read_bytes()
            except OSError:
                return self._send(404, b"not found")
            return self._send(200, body, PHOTO_EXTENSIONS[photo[3]])
        document = re.fullmatch(r"/photos/(\w[\w.-]*)/([A-Za-z0-9][\w.-]*\.pdf)", path)  # a PDF kept by keep.py
        if document:
            try:
                body = (keep.root(self.cfg) / document[1] / document[2]).read_bytes()
            except OSError:
                return self._send(404, b"not found")
            return self._send(200, body, "application/pdf")
        if path == "/api/area":  # the map in ⚙ Settings, with what's under it (~0.7 MB, a fifth of it gzipped: the phone)
            body, headers = json.dumps(area.view(self.cfg), ensure_ascii=False).encode(), {}
            if "gzip" in self.headers.get("Accept-Encoding", ""):
                body, headers = gzip.compress(body, 6), {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
            return self._send(200, body, "application/json; charset=utf-8", headers)
        if path == "/api/avoid":  # the streets to avoid, in ⚙ Settings
            return self._send(200, json.dumps(avoid.view(self.cfg), ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if path in ("/api/listings", "/api/checks"):  # /api/checks: polled every few seconds while a check runs
            data = self._read(listings=path == "/api/listings")
            return self._send(200, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if self.applier and path == "/api/apply-wait":
            # The page, waiting to hear of an application that moved on (one Full auto started, a security check
            # that came up): answers as soon as one does, else after WAIT_SECONDS, with where they're all at now.
            since = parse_qs(urlsplit(self.path).query).get("since", [""])[0]
            end = time.monotonic() + WAIT_SECONDS
            while (now := self.applier.changes()) == since and time.monotonic() < end:
                time.sleep(0.3)
            return self._send(200, json.dumps({"since": now}).encode(), "application/json; charset=utf-8")
        if self.applier and path == "/api/apply-pause":
            # The helper's pause between two clicks in a tab out of sight, where Firefox lets its own timers
            # wait a second or more: an answer from here comes in on time.
            try:
                ms = float(parse_qs(urlsplit(self.path).query).get("ms", ["0"])[0])
            except ValueError:
                ms = 0
            time.sleep(min(max(ms, 0), PAUSE_MS) / 1000)
            return self._send(204)
        if self.applier and path == "/homefind.user.js":  # the Firefox helper, for Tampermonkey to install
            with self._store() as store:
                script = apply.userscript(self.cfg, store)
            return self._send(200, script.encode(), "text/javascript; charset=utf-8")
        if self.applier and path == "/api/apply-profile":  # the helper, about to fill in a form
            # Not for an old helper (one from before it said its version here, too): it might fill
            # apply.toml's details in wrong. 426 Upgrade Required, with what to do.
            version = parse_qs(urlsplit(self.path).query).get("version", [""])[0]
            with self._store() as store:
                if version:
                    store.meta_set("apply_helper", json.dumps({"version": version, "at": datetime.now().isoformat()}))
                current = apply.version(store)
            if version != current:
                return self._send(426, apply.OUTDATED.encode())
            profile, problem = apply.load_profile(self.cfg["apply"]["profile"])
            if problem:
                return self._send(409, problem.encode())
            # The ad it's for (as for /api/apply-report): what it asks you to write gets added (asks.py).
            q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            with self._store() as store:
                key = apply.key_of(store, q.get("site", ""), q.get("ad", ""), q.get("key"))
                row = key and store.row(key)
                follow_up = q.get("site") == "everreal" or (self.applier.steps.get(key) or {}).get("follow")
                if row and not follow_up and asks.by_form(store, row.listing):  # they mail you a form of their own
                    profile = {**profile, "message": ""}
                elif row and not follow_up:  # not a form a landlord's mail asked for: you've written to them already
                    profile = asks.for_helper(self.cfg, store, row.listing, profile)
            return self._send(200, json.dumps(profile, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        if self.applier and path == "/api/is24-sync":  # the helper, on an ImmoScout24 page: read its messages now?
            q = parse_qs(urlsplit(self.path).query)
            with self._store() as store:
                if q.get("version"):
                    store.meta_set("apply_helper", json.dumps({"version": q["version"][0], "at": datetime.now().isoformat()}))
                said = messenger.due(store, asked=q.get("asked") == ["1"])
            return self._send(200, json.dumps(said).encode(), "application/json; charset=utf-8")
        if self.applier and path == "/api/apply-hello":  # the helper, on an ad: it's installed, and which version
            version = parse_qs(urlsplit(self.path).query).get("version", [""])[0]
            with self._store() as store:
                store.meta_set("apply_helper", json.dumps({"version": version, "at": datetime.now().isoformat()}))
                outdated = version != apply.version(store)
            return self._send(200, json.dumps({"outdated": outdated, "note": apply.OUTDATED if outdated else ""}).encode(),
                              "application/json; charset=utf-8")
        self._send(404, b"not found")

    def do_POST(self):
        # JSON only: a cross-site form can't send that without a CORS preflight, which we never answer.
        path = urlsplit(self.path).path
        if not self._allowed(path) or not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._refuse()
        if path == "/api/check":
            if not self.loop:
                return self._send(409, b"not checking for ads: homefind runs with --serve")
            self.loop.ask()
            return self._send(202)
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._send(400, b"bad request")
        if path in ("/api/apply", "/api/apply-cancel", "/api/apply-switches", "/api/apply-report", "/api/apply-captcha"):
            return self._apply(path, body)
        if path == "/api/stage":
            return self._stage(body)
        if path == "/api/reply":
            return self._reply(body)
        if path == "/api/todo":
            return self._todo(body)
        if path == "/api/applied-seen":  # the Applied tab looked at, on the PC or the phone
            with self._store() as store:
                store.meta_set(APPLIED_SEEN, now := stamp())  # this clock's: the replies' read_at are on it
            return self._send(200, json.dumps({"applied_seen": now}).encode(), "application/json; charset=utf-8")
        if path == "/api/is24-messages" and self.applier:  # the helper read ImmoScout24's messages
            with self._store() as store:
                said = messenger.receive(self.cfg, store, body, self.applier.notifier)
            self._changed()
            return self._send(200, json.dumps(said).encode(), "application/json; charset=utf-8")
        if path == "/api/status":
            return self._status(body)
        if path == "/api/area":
            return self._area(body)
        if path == "/api/avoid":
            return self._avoid(body)
        self._send(404, b"not found")

    def _changed(self) -> None:
        for listener in (self.casa, self.keeper):
            if listener:
                listener.poke()

    def _ads(self, store: Store, key: str) -> list[str]:
        """The flat's ad on every site it's on."""
        flat = next((f for f in flats(self.cfg, store) if any(r.listing.key == key for r in f)), [])
        return [r.listing.key for r in flat] or [key]

    def _for_flat(self, key: str, change) -> None:
        """Makes `change(store, key)` to the flat's ad on every site it's on; 404 if homefind has none."""
        with self._store() as store:
            found = sum(change(store, k) for k in self._ads(store, key))
        self._changed()
        self._send(204 if found else 404)

    def _status(self, body: dict):
        """Mark applied, Hide and their Undo ({key, status, applied_at}, see STATUSES)."""
        try:
            key, status, applied_at = body["key"], body.get("status"), body.get("applied_at")
            if applied_at is not None:
                datetime.fromisoformat(applied_at)
        except (ValueError, KeyError, TypeError):
            return self._send(400, b"bad request")
        if status not in STATUSES:
            return self._send(400, b"bad status")
        self._for_flat(key, lambda store, k: store.set_status(k, status, applied_at))

    def _stage(self, body: dict):
        """How far an application got ({key, stage}, see STAGES)."""
        key, stage = body.get("key"), body.get("stage")
        if not isinstance(key, str) or stage not in STAGES:
            return self._send(400, b"bad stage")
        self._for_flat(key, lambda store, k: store.set_stage(k, stage))

    def _area(self, body: dict):
        """The neighbourhoods picked on the map in ⚙ Settings ({red, orange}): kept, in use straight away,
        and every flat re-checked against them, as --recheck does. Says {total, changed, forgotten} (see
        app.recheck) and how many postcodes are red and orange now."""
        red, orange = body.get("red"), body.get("orange")
        why = area.problem(red, orange)
        if why:
            return self._send(400, why.encode())
        with _area_lock:
            area.save(self.cfg, red, orange)
            with self._store() as store:
                total, changed, forgotten = app.recheck(self.cfg, store)
        log.info("area: %d red and %d orange neighbourhoods (%d and %d postcodes); %d of %d listings changed verdict",
                 len(red), len(orange), len(self.cfg["area"]["zip_codes"]), len(self.cfg["area"]["edge_zip_codes"]),
                 changed, total)
        self._changed()
        said = {"total": total, "changed": changed, "forgotten": forgotten,
                "red": len(self.cfg["area"]["zip_codes"]), "orange": len(self.cfg["area"]["edge_zip_codes"])}
        self._send(200, json.dumps(said).encode(), "application/json; charset=utf-8")

    def _avoid(self, body: dict):
        """A street to avoid added in ⚙ Settings ({add: {address, why}}), changed ({id, metres, why, lat, lon}, any of
        them), where it runs fetched again ({id, refetch: true}) or taken off ({id, remove: true}). Says the street as kept; the scores follow by themselves."""
        try:
            with _area_lock:
                if isinstance(body.get("add"), dict):
                    address, why = body["add"].get("address"), body["add"].get("why", "")
                    if not isinstance(address, str) or not isinstance(why, str):
                        return self._send(400, b"bad request")
                    said = avoid.add(self.cfg, address, why)
                elif not isinstance(body.get("id"), str):
                    return self._send(400, b"bad request")
                elif body.get("remove") is True:
                    said = {"removed": avoid.remove(self.cfg, body["id"])}
                elif body.get("refetch") is True:
                    said = avoid.refetch(self.cfg, body["id"])
                else:
                    said = avoid.change(self.cfg, body["id"], {k: body[k] for k in ("metres", "why", "lat", "lon") if k in body})
        except avoid.Problem as e:
            return self._send(400, str(e).encode())
        except Exception as e:  # noqa: BLE001 - Nominatim busy, no network, ...
            log.warning("streets to avoid: %s", e)
            return self._send(502, f"Couldn't look it up on OpenStreetMap ({e}). Try again in a minute".encode())
        if said is None:
            return self._send(404, b"no such street to avoid")
        log.info("streets to avoid: %s", body)
        self._changed()
        self._send(200, json.dumps(said, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _reply(self, body: dict):
        """A reply that isn't about the flat whose card it's on ({key, id, dismissed: true}), or is after all (false)."""
        key, id, dismissed = body.get("key"), body.get("id"), body.get("dismissed")
        if not (isinstance(key, str) and isinstance(id, str) and isinstance(dismissed, bool)):
            return self._send(400, b"bad request")
        with self._store() as store:
            found = replies.dismiss(store, self._ads(store, key), id, dismissed)
        self._changed()
        self._send(204 if found else 404)

    def _todo(self, body: dict):
        """A to-do on the Applied tab ticked off ({key, ids, done: true}), or not after all (false): `ids` are the
        flat's replies that asked for it."""
        key, ids, done = body.get("key"), body.get("ids"), body.get("done")
        if not (isinstance(key, str) and isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids)
                and isinstance(done, bool)):
            return self._send(400, b"bad request")
        with self._store() as store:
            mail = store.replies()
            theirs = {r["id"] for k in self._ads(store, key) for r in mail.get(k, [])}
            if not set(ids) <= theirs:
                return self._send(404)
            store.tick(ids, done)
        self._send(204)

    def _apply(self, path: str, body: dict):
        """✉ Apply on a card ({key, how, opened}: it opened the ad for the Firefox helper to fill in, or send; or, not
        `opened` (the site's turn hadn't come, or from the phone), homefind opens it in Firefox when it has: Applier.apply), its
        Cancel ({key}: stop following that application, on every site the flat is on), the Settings'
        switches ({auto, fill, send}, any of them, see apply.SWITCHES), and what the helper reports
        ({site, ad, step, ...}, see Applier.report)."""
        if not self.applier:
            return self._send(409, b"applying is off")
        if path == "/api/apply-switches" and not (body and all(k in apply.SWITCHES and isinstance(v, bool)
                                                               for k, v in body.items())):
            return self._send(400, b"bad switches")
        if path == "/api/apply" and body.get("how", "fill") not in ("fill", "send"):
            return self._send(400, b"bad how")
        names = {"/api/apply": ("key",), "/api/apply-cancel": ("key",), "/api/apply-report": ("site", "ad"),
                 "/api/apply-captcha": ("key", "answer")}.get(path, ())
        if not all(isinstance(body.get(n), str) for n in names):
            return self._send(400, b"bad request")
        if path == "/api/apply-report" and body.get("step") not in (*apply.STEPS, "form", "wall", "gone"):
            return self._send(400, b"bad step")
        waiting = None
        with self._store() as store:
            if path == "/api/apply-switches":
                now = apply.set_switches(store, body)
                log.info("applying: Full auto %s, Autofill %s, Autofill + send %s",
                         *("on" if now[k] else "off" for k in ("auto", "fill", "send")))
            elif path == "/api/apply-cancel":
                for key in self._ads(store, body["key"]):
                    self.applier.cancel(key)
                log.info("apply %s: cancelled", body["key"])
            elif path == "/api/apply-report":
                found = self.applier.report(body["site"], body["ad"], body, store)
                if body["step"] == "captcha":  # the helper, at a security check: has it been answered?
                    src = str(body.get("src") or "")
                    said = (found and self.applier.answer_for(found, src)) or {}
                    if found and not said and not self.applier.has_picture(found, src):
                        said = {"again": True}  # homefind restarted (or moved on): the picture once more
                    wait = body.get("wait")
                    if found:
                        said = {**said, "key": found}  # which flat it is: answers handed on between tabs say so
                    if not (found and len(said) == 1 and isinstance(wait, (int, float)) and wait > 0):
                        return self._send(200 if found else 404, json.dumps(said).encode(), "application/json; charset=utf-8")
                    waiting = found, src, min(wait, ANSWER_WAIT)
                else:
                    self._changed()  # it may have just been sent
                    return self._send(204 if found else 404)
            elif path == "/api/apply-captcha":  # your answer to a security check, from the flat's card
                answer = body["answer"].strip()
                if not 0 < len(answer) <= 40:
                    return self._send(400, b"bad answer")
                if not any(self.applier.answer(k, answer) for k in self._ads(store, body["key"])):
                    return self._send(409, b"there's no security check waiting for an answer any more")
            else:  # ✉ Apply: opened on the PC's page already, or to open in Firefox here when it's the site's turn
                how, opened = body.get("how") or "fill", body.get("opened", True) is True and not self.phone
                ad = None if opened else next((r.listing for f in flats(self.cfg, store) for r in f
                                               if r.listing.key == body["key"]), None)
                if not ad and not opened:
                    return self._send(404)
                self.applier.apply(body["key"], ad.url if ad else "", how, opened)
        if waiting:
            # A helper that asked to wait (`wait`: seconds) hears your answer the moment you give it, rather than
            # when it next asks: Firefox runs a tab out of sight (behind homefind's own) on a slow clock. Only one
            # waits at a time, and hears of the other ads' answers too, to hand on to their tabs (Applier.hold).
            found, src, wait = waiting
            if not self.applier.hold(found):  # another ad's report is waiting: this one asks again in a bit
                return self._send(200, json.dumps({"key": found}).encode(), "application/json; charset=utf-8")
            said = {}
            try:
                end = time.monotonic() + wait
                while self.applier.has_picture(found, src) and time.monotonic() < end:
                    if mine := self.applier.answer_for(found, src):
                        said = mine
                        break
                    if other := self.applier.answer_elsewhere(found):
                        said = {"other": other}
                        break
                    time.sleep(0.1)
            finally:
                self.applier.release()
            return self._send(200, json.dumps({**said, "key": found}).encode(), "application/json; charset=utf-8")
        self._send(204)


class PhoneHandler(Handler):
    """The same UI for your phone (phone.py), on its own port: only for requests addressed to one of [phone]
    hosts, from a browser that opened the private link; never what's in HELPER_ONLY."""
    phone = True

    def _host(self) -> str | None:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return host if host in phone.hosts(self.cfg) else None

    def _allowed(self, path: str) -> bool:
        host = self._host()
        if not host or path in HELPER_ONLY:
            return False
        origin = self.headers.get("Origin")
        if origin and origin != f"https://{host}":  # a fetch from some other page
            return False
        given = SimpleCookie(self.headers.get("Cookie") or "").get(phone.COOKIE)
        with self._store() as store:
            return phone.is_token(store, given and given.value)

    def _refuse(self):
        self._send(404, b"not found")  # says nothing of what's here

    def do_GET(self):
        # The private link (/<token>): leaves the cookie, and goes on to the page.
        token = urlsplit(self.path).path[1:]
        with self._store() as store:
            if "/" not in token and self._host() and phone.is_token(store, token):
                return self._send(303, headers={"Location": "/", "Set-Cookie": phone.cookie(store),
                                                "Referrer-Policy": "no-referrer"})
        super().do_GET()


class Server(ThreadingHTTPServer):
    """The UI's server, and the phone's (its listener and its tunnel) with it: they stop together."""
    daemon_threads = True
    also: list = []

    def handle_error(self, request, client_address):
        """A page that went before its answer (reloaded, closed, or a long wait for news given up on) is no error."""
        if isinstance(sys.exc_info()[1], ConnectionError):
            return
        super().handle_error(request, client_address)

    def shutdown(self):
        for other in self.also:
            if isinstance(other, ThreadingHTTPServer):
                other.shutdown()
        super().shutdown()

    def server_close(self):
        for other in self.also:
            if isinstance(other, phone.Tunnel):
                other.stop()
            elif isinstance(other, ThreadingHTTPServer):
                other.server_close()
        super().server_close()


def url(cfg: dict) -> str:
    return f"http://localhost:{cfg['run']['web_port']}"


def serve(cfg: dict, loop: app.Loop | None = None, applier: apply.Applier | None = None,
          casa=None, updater: update.Updater | None = None, keeper=None) -> ThreadingHTTPServer | None:
    """Start the UI in a background thread. Raises OSError if the port is taken."""
    if not cfg["run"].get("web_port"):
        return None
    Handler.cfg, Handler.loop, Handler.applier, Handler.casa, Handler.updater = cfg, loop, applier, casa, updater
    Handler.keeper = keeper
    server = Server(("127.0.0.1", int(cfg["run"]["web_port"])), Handler)
    server.also = []
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    if phone.enabled(cfg):
        try:
            mobile = Server(("127.0.0.1", int(cfg["phone"]["port"])), PhoneHandler)
        except OSError as e:
            log.warning("phone: not started (port %s: %s)", cfg["phone"]["port"], e.strerror)
            return server
        threading.Thread(target=mobile.serve_forever, name="web-phone", daemon=True).start()
        server.also = [mobile, *filter(None, [phone.start(cfg)])]
        log.info("phone: %s (--phone prints the private link)", phone.home(cfg))
    return server


def open_browser(target: str) -> None:
    # Best effort: failing here must not look like the server failing (e.g. WSL with a broken /mnt/c).
    try:
        if os.environ.get("WSL_DISTRO_NAME") and shutil.which("powershell.exe"):  # WSL: use the Windows browser
            subprocess.Popen(["powershell.exe", "-NoProfile", "-Command", f"Start-Process '{target}'"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            webbrowser.open(target)
    except OSError as e:
        log.warning("could not open a browser (%s); go to %s yourself", e.strerror, target)
