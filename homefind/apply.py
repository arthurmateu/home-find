"""Applying to ads through Firefox. A userscript for Tampermonkey (apply.user.js,
served by the web UI at /homefind.user.js) fills in the contact form on the ad's
page with what's in apply.toml, on the sites in FORMS (ImmoScout24, its German
and English pages, Immowelt, Kleinanzeigen, WG-Gesucht and the municipal
landlords' own pages, with their forms on Wohnungshelden or Immomio), and tells
homefind whenever a form is sent there, so the ad moves to Applied (also when you
apply without it). Charlotte (charlotte1907) has one page for all its offers, so
there's no telling which one a form is for: it has no ✉ Apply.

Three switches on the web page's Settings (SWITCHES) say what it does by itself:
- Autofill: ✉ Apply on a card opens the ad in a new tab with #homefind=fill: the
  form gets filled in, for you to check and send. Off, it only opens the ad.
- Autofill + send: ✉ Apply opens it with #homefind=send, which presses the send
  button too.
- Full auto: new flats that aren't reposts (a flat's first ad on ImmoScout24 isn't
  one, see app._first_here) are opened in Firefox by themselves, on every site in
  FORMS: a Match (rules.tier) gets sent (#homefind=send), at most
  apply.max_per_day a day and only without ⚠ warnings; a Good one, or a Match
  that can't be sent, gets the form filled in for you (#homefind=auto).
One site's applications go apply.space_minutes apart (and up to a minute more, at
random), Full auto's and ✉ Apply's alike, counted from the last one opened or sent
there, and only once none of its others is still on its way: many at once look like
a bot to the site (ImmoScout24 suspended the account over eight in a minute). The
others wait their turn on their cards (step "queued"; yours first, then the ones to
send) and open in Firefox by themselves then.
A form that asks for something apply.toml doesn't cover is never sent: it's left
waiting for you.

The forms a landlord's mail asks you to fill in once you've applied (everreal's for
Adler, Core and the like, Wohnungshelden's, degewo's) are opened in Firefox as the
mail comes in (replies.follow_ups, Applier.follow_up): sent by the helper with
Autofill + send or Full auto on, filled in for you to send with Autofill alone.

The userscript reports each step (POST /api/apply-report), which the cards show.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import shutil
import subprocess
import threading
import time
import tomllib
from datetime import date
from pathlib import Path
from urllib.parse import quote, unquote

from .notify import Notifier, headline
from .store import Store
from .util import stamp

log = logging.getLogger("homefind")
# The sources whose ads' contact form the userscript fills in (✉ Apply), with where their ad pages'
# address has the ad: the userscript reports it that way (Immowelt's isn't homefind's id for the ad).
# inberlinwohnen's ads are on the landlords' own sites; degewo's and GESOBAU's links redirect to an
# address without the ad, and WBM's ad pages come and go, so those are known only by the key homefind
# puts in the link it opens (#homefind=…&key=…, which the userscript reports back).
FORMS = {"immoscout": re.compile(r"immobilienscout24\.de/(?:en/)?expose/(\d+)"),
         "immowelt": re.compile(r"immowelt\.de/expose/([\w-]+)"),
         "kleinanzeigen": re.compile(r"kleinanzeigen\.de/s-anzeige/[^/]+/(\d+)"),
         "wggesucht": re.compile(r"wg-gesucht\.de/[^?#]*\.(\d+)\.html"),
         "inberlinwohnen": re.compile(r"gewobag\.de/.*?/mietangebote/([\w-]+)|howoge\.de/.*?/detail/([\d-]+)\.html|"
                                      r"stadtundland\.de/wohnungssuche/([^/?#]+)|berlinovo\.de/de/wohnung-id/([\w-]+)|"
                                      r"wbm\.de/.*?immobilie(?:\]|%5D)=([\w/%-]+)|degewo\.de/|gesobau\.de/"),
         "berlinovo": re.compile(r"berlinovo\.de/de/wohnung-id/([\w-]+)")}
# A site's ad pages that are another source's ads too: the userscript says inberlinwohnen on berlinovo's (as
# inberlinwohnen links there), and those are berlinovo's own ads as well.
ALSO = {"inberlinwohnen": ("berlinovo",)}
SOURCES = ["immoscout"]  # where you'd rather apply: a flat turning up there after another site is news (app._first_here)
SITE_NAMES = {"immoscout": "ImmoScout24", "immowelt": "Immowelt", "kleinanzeigen": "Kleinanzeigen", "wggesucht": "WG-Gesucht",
              "inberlinwohnen": "The landlord's site", "berlinovo": "berlinovo"}  # in what the cards say
SWITCHES = {"auto": False, "fill": True, "send": False}  # the Settings' switches (see above), and how they start
AUTO_TIERS = ("match", "good")  # what Full auto opens: Matches to send, Good ones to fill in
STEPS = ("opening", "filling", "ready", "sending", "captcha", "sent", "failed")
UNDER_WAY = ("opening", "filling", "sending", "captcha")  # an application on its way: its site's next waits for it
USERSCRIPT = Path(__file__).with_name("apply.user.js")
FIREFOX = "/mnt/c/Program Files/Mozilla Firefox/firefox.exe"  # Windows' Firefox, from WSL
REPORT_SECONDS = 120  # an ad opened for the userscript that hasn't reported back by then: it isn't there
QUIET_SECONDS = 180   # filling in or sending, with no word from the userscript since: its tab was closed
CAPTCHA_QUIET_SECONDS = 60  # a security check the userscript stopped asking about
ACTIVE_SECONDS = 1800  # an application that hasn't moved on since then isn't under way any more (see busy)
NO_HELPER = ("Firefox didn't fill it in: is the homefind helper installed in Tampermonkey? "
             "(Install Firefox helper, in the header)")
# A step the userscript has gone quiet on: how long that takes, and what the card says then (it failed).
GONE_QUIET = {
    "opening": (REPORT_SECONDS, NO_HELPER),
    "filling": (QUIET_SECONDS, "Firefox stopped saying how filling in the form went: was its tab closed? ✉ Apply tries again."),
    "sending": (QUIET_SECONDS, "Firefox stopped saying whether it was sent: check the ad in Firefox before applying again."),
    # It asks every few seconds while the security check is up (see Applier.captcha).
    "captcha": (CAPTCHA_QUIET_SECONDS, "Firefox stopped asking about the security check: was its tab closed? "
                                       "Check the ad in Firefox before applying again."),
}
JITTER_SECONDS = 60  # what's added at random to apply.space_minutes, each time
SIGNED_IN_SECONDS = 60  # follow_up: after opening an everreal form with the mail's sign-in, before opening others there
CAPTCHA_MAX_BYTES = 400_000  # the security check's picture, as a data: URL (ImmoScout24's are a few kB)


def load_profile(path: str) -> tuple[dict | None, str | None]:
    """apply.toml's message, form fields and facts (for what ads ask in your message, see asks.py), or why it
    can't be used."""
    p = Path(path)
    if not p.exists():
        return None, f"no {p.name} yet: copy apply.example.toml to {p.name} and fill it in"
    try:
        with p.open("rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        return None, f"{p.name} has a mistake in it: {e}"
    message = str(data.get("message") or "").strip()
    if not message:
        return None, f"{p.name} has no message"
    return {"message": message, "fields": data.get("form") or {}, "facts": str(data.get("facts") or "").strip()}, None


def switches(store: Store) -> dict[str, bool]:
    """The Settings' switches, as you last left them (see SWITCHES)."""
    try:
        saved = json.loads(store.meta_get("apply_switches") or "{}")
    except ValueError:
        saved = {}
    return {name: bool(saved.get(name, on)) for name, on in SWITCHES.items()}


def set_switches(store: Store, changes: dict[str, bool]) -> dict[str, bool]:
    now = {**switches(store), **{k: bool(v) for k, v in changes.items() if k in SWITCHES}}
    store.meta_set("apply_switches", json.dumps(now))
    return now


def version(store: Store) -> str:
    """The userscript's version. It goes up when apply.user.js's text changes (not just its file's time, as
    with a git checkout), and only up: Tampermonkey only takes a higher one. Kept in meta as helper_build."""
    digest = hashlib.sha256(USERSCRIPT.read_bytes()).hexdigest()[:16]
    seen = json.loads(store.meta_get("helper_build") or "null")
    if seen and seen["hash"] == digest:
        return seen["version"]
    n = int(USERSCRIPT.stat().st_mtime)  # the first time: as it went by before
    if seen:
        n = max(int(time.time()), int(seen["version"].split(".")[1]) + 1)
    store.meta_set("helper_build", json.dumps({"hash": digest, "version": f"1.{n}"}))
    return f"1.{n}"


# What an out-of-date helper is told when it asks for apply.toml's details (and shows in the ad's corner box).
OUTDATED = ("homefind has a newer Firefox helper: press Update helper in the ad's corner box (or Update in "
            "homefind's ⚙ Settings), then it carries on")


def userscript(cfg: dict, store: Store) -> str:
    return USERSCRIPT.read_text(encoding="utf-8").replace("__PORT__", str(cfg["run"]["web_port"])) \
                                                  .replace("__VERSION__", version(store))


def key_of(store: Store, site: str, ad: str, key: str | None = None) -> str | None:
    """The listing an ad page is for: the `key` homefind put in the link it opened, else from the site and
    the ad in the page's address (FORMS; the userscript decodes it, so %2F is / on both sides). An everreal
    form (one a landlord's mail asked you to fill in) is for the listing of theirs in its address, which is
    in the link that mail had (replies.action_of)."""
    if key and key.partition(":")[0] in FORMS and store.row(key):
        return key
    if site == "everreal" and re.fullmatch(r"[\w-]{8,}", ad or ""):
        return store.key_for_action(f"%everreal.co/%/public/apply/{ad}/%")
    pattern = FORMS.get(site)
    if not pattern or not ad:
        return None
    if store.row(f"{site}:{ad}"):  # ImmoScout24's, Kleinanzeigen's and WG-Gesucht's ads go by the same id here
        return f"{site}:{ad}"
    ad = unquote(ad).lower()
    return next((r.listing.key for source in (site, *ALSO.get(site, ())) for r in store.all_rows(source)
                 if (m := pattern.search(r.listing.url)) and unquote(next((g for g in m.groups() if g), "")).lower() == ad),
                None)


def open_in_firefox(url: str, configured: str = "") -> None:
    """In a new tab of Firefox (Windows' one under WSL), or else the default browser."""
    exe = configured or next((p for p in (FIREFOX, shutil.which("firefox")) if p and os.access(p, os.X_OK)), None)
    try:
        if exe:  # in a session of its own: Ctrl+C on homefind mustn't close a Firefox it started
            subprocess.Popen([exe, "-new-tab", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
    except OSError as e:
        log.warning("apply: couldn't start Firefox (%s); trying the default browser", e.strerror)
    from .web import open_browser
    open_browser(url)


def _grid(grid) -> dict | None:
    """A picture puzzle's tiles from the userscript, checked: {prompt, cells: [[left, top, width, height], ...]}
    as fractions of the picture, in the puzzle's own order. None if it isn't one."""
    if not isinstance(grid, dict) or not isinstance(grid.get("cells"), list) or not 1 <= len(grid["cells"]) <= 25:
        return None
    cells = []
    for c in grid["cells"]:
        if not (isinstance(c, list) and len(c) == 4 and all(isinstance(v, (int, float)) and -0.01 <= v <= 1.01 for v in c)):
            return None
        cells.append([round(float(v), 4) for v in c])
    return {"prompt": puzzle_word(str(grid.get("prompt") or "")[:200]), "cells": cells}


# What an AWS WAF puzzle asks for, in English: it comes in German ("Die Stühle"), whatever the page's language.
PUZZLE_WORDS = {
    "taschen": "bags", "handtaschen": "handbags", "rucksäcke": "backpacks", "koffer": "suitcases", "stühle": "chairs",
    "sessel": "armchairs", "sofas": "sofas", "betten": "beds", "tische": "tables", "lampen": "lamps",
    "kissen": "pillows", "vorhänge": "curtains", "spiegel": "mirrors", "uhren": "clocks", "hüte": "hats",
    "mützen": "caps", "schuhe": "shoes", "handschuhe": "gloves", "brillen": "glasses", "regenschirme": "umbrellas",
    "eimer": "buckets", "körbe": "baskets", "flaschen": "bottles", "tassen": "cups", "becher": "mugs",
    "teller": "plates", "vasen": "vases", "kerzen": "candles", "pflanzen": "plants", "blumen": "flowers",
    "bäume": "trees", "palmen": "palm trees", "berge": "mountains", "fahrräder": "bicycles", "motorräder": "motorcycles",
    "autos": "cars", "busse": "buses", "lastwagen": "trucks", "lkws": "trucks", "taxis": "taxis",
    "traktoren": "tractors", "züge": "trains", "boote": "boats", "schiffe": "ships", "flugzeuge": "airplanes",
    "brücken": "bridges", "ampeln": "traffic lights", "hydranten": "fire hydrants", "zebrastreifen": "crosswalks",
    "treppen": "stairs", "schornsteine": "chimneys", "türen": "doors", "fenster": "windows", "hunde": "dogs",
    "katzen": "cats", "vögel": "birds", "pferde": "horses", "kühe": "cows", "schafe": "sheep", "fische": "fish",
    "enten": "ducks", "bären": "bears", "gitarren": "guitars", "bälle": "balls", "fernseher": "TVs",
    "computer": "computers", "telefone": "phones",
}


def puzzle_word(prompt: str) -> str:
    """'Die Stühle' -> 'chairs'; one it doesn't know stays as it is."""
    noun = re.sub(r"^(die|alle)\s+", "", prompt.strip(), flags=re.I).lower()
    return PUZZLE_WORDS.get(noun, prompt)


def _said(prompt: str) -> str:
    """The puzzle's word in a sentence: as it is in English, in quotes if it's still the German."""
    return prompt if prompt in PUZZLE_WORDS.values() else f"„{prompt}“"


class Applier:
    """Where each application is at (for the cards), Full auto, and what the userscript reports."""

    def __init__(self, cfg: dict, notifier: Notifier):
        self.cfg, self.opts, self.notifier = cfg, cfg["apply"], notifier
        self.report_path = Path(cfg["run"]["db_path"]).parent / "apply-last.json"
        self.steps: dict[str, dict] = {}  # listing key -> {step, note, at, auto, send}; captcha, heard: see captcha
        self.answers: dict[str, dict] = {}  # listing key -> {src, answer, told}: typed in on a card, for the userscript
        self.queue: list[dict] = []  # Full auto's ads waiting their turn: {key, source, url, send}; see _enqueue
        self.next_open: dict[str, float] = {}  # site -> when homefind may open another of its ads in Firefox
        self._queue_lock = threading.Lock()
        self._queue_wake = threading.Event()
        self._queue_thread: threading.Thread | None = None
        self._load_spacing()
        self.held: str | None = None  # the listing whose helper's report waits at homefind for an answer (see hold)
        self._held_lock = threading.Lock()

    def problem(self) -> str | None:
        """Why it can't apply, or None."""
        return load_profile(self.opts["profile"])[1]

    def step(self, key: str) -> dict | None:
        """Where `key`'s application is at: {step, note, at}, or None."""
        s = self.steps.get(key)
        if s and s["step"] in GONE_QUIET and time.time() - s.get("heard", s["at"]) > GONE_QUIET[s["step"]][0]:
            s.update(step="failed", note=GONE_QUIET[s["step"]][1])
        if s and s["step"] == "captcha":
            c = s["captcha"]
            return {"step": "captcha", "note": s["note"], "at": s["at"],
                    "captcha": {"image": c["image"], "wrong": c["wrong"], "answered": bool(c["answered"]),
                                "grid": c.get("grid")}}
        return s and {k: s[k] for k in ("step", "note", "at")}

    def changes(self) -> str:
        """Where every application is at, in short: it changes whenever a card's would (see /api/apply-wait)."""
        now = [(k, s and (s["step"], s["at"], s["note"], (s.get("captcha") or {}).get("answered")))
               for k in sorted(self.steps) for s in [self.step(k)]]
        return hashlib.sha1(json.dumps([now, sorted(self.waits().items())], default=str).encode()).hexdigest()[:12]

    def busy(self) -> bool:
        """An application is under way: on its way (opening, filling in, sending; see GONE_QUIET) or waiting
        for you to send it, since less than ACTIVE_SECONDS. Restarting homefind now would lose track of it."""
        now = time.time()
        if self.queue:  # it'd forget them
            return True
        return any(now - s["at"] < (GONE_QUIET[s["step"]][0] if s["step"] in GONE_QUIET else ACTIVE_SECONDS)
                   for s in list(self.steps.values()) if s["step"] in ("opening", "filling", "ready", "sending", "captcha"))

    def cancel(self, key: str) -> None:
        """Cancel on the card: it stops following the application. A tab still open in Firefox carries on
        (it's for you to close): a form sent from it still moves the flat to Applied (see report). One waiting its
        turn stays shut."""
        self.steps.pop(key, None)
        with self._queue_lock:
            gone = [q for q in self.queue if q["key"] == key]
            self.queue = [q for q in self.queue if q["key"] != key]
        for source in {q["source"] for q in gone}:
            self._renote(source)

    def opened(self, key: str, auto: bool = False, send: bool = False) -> None:
        """The ad is opening in a new tab, for the userscript to fill in: ✉ Apply on a card
        did that, or Full auto (`auto`); either may be going to send it too (`send`). Its site's next waits."""
        self.steps[key] = {"step": "opening", "note": "Opening the ad in Firefox…", "at": time.time(),
                           "auto": auto, "send": send}
        self._spaced(key.partition(":")[0])

    def auto(self, listing, verdict, tier: str | None, store: Store, holds: list[str] = ()) -> None:
        """A new flat that isn't a repost, in `tier` (rules.tier): with Full auto on, it opens a Match in
        Firefox to send, a Good one to fill in, on any site the helper fills in (FORMS). The same flat on
        ImmoScout24 later is opened again only if this one didn't get sent (app._first_here). `holds`:
        what's bad about where it is (rating.holds), so a Match is only filled in too."""
        if not switches(store)["auto"] or listing.source not in FORMS or tier not in AUTO_TIERS:
            return
        problem = self.problem()
        if problem:
            log.warning("Full auto is on, but %s", problem)
            return
        send = tier == "match"
        if send and verdict.flags:
            log.info("Full auto: ⚠ %s, only filling it in", "; ".join(verdict.flags))
            send = False
        elif send and holds:
            log.info("Full auto: %s, only filling it in", "; ".join(holds))
            send = False
        elif send and self._sent_today(store) >= self.opts["max_per_day"]:
            log.info("Full auto: %d sent today already (apply.max_per_day), only filling it in", self.opts["max_per_day"])
            send = False
        log.info("Full auto (%s, %s): %s", tier, "send" if send else "fill in", listing.url)
        self._enqueue(listing.key, listing.source, listing.url, "send" if send else "auto")

    def apply(self, key: str, url: str, how: str, opened: bool) -> None:
        """✉ Apply on a card (`how`: fill, or send too). `opened`: the page opened the ad already (in a tab behind
        homefind's), as it does when it's the site's turn (see waits); else it waits its turn here, and homefind
        opens it in Firefox then (at once if it's the turn by now): from the phone, or a page that saw it had to wait."""
        if opened:
            self.opened(key, send=how == "send")
            return
        log.info("apply %s: ✉ Apply (%s)", key, how)
        self._enqueue(key, key.partition(":")[0], url, how, manual=True)

    # ---- One site's applications apply.space_minutes apart, and a little more at random (see the top): Full auto's,
    # ✉ Apply's (on the PC or the phone) and the forms a mail asks for all count, whether opened or sent, and one
    # waits too while another of its site's is still on its way (opening, filling in, sending, a security check:
    # several of those at once is the site pushing back). One that comes before its site's turn waits it here, and a
    # thread opens it then, if it's still worth it (not applied to, hidden, gone or cancelled by then; Full auto's
    # only while it's on, and sent only while max_per_day allows). When the next may open is kept in meta
    # (apply_next_open), so a restart doesn't forget it.
    def _gap(self) -> float:
        return float(self.opts.get("space_minutes", 3)) * 60 + random.uniform(0, JITTER_SECONDS)

    def _spaced(self, source: str) -> None:
        """One of `source`'s ads was just opened or sent: the next one waits."""
        with self._queue_lock:
            self.next_open[source] = max(self.next_open.get(source, 0), time.time() + self._gap())
            kept = {s: at for s, at in self.next_open.items() if at > time.time()}
        try:
            with Store(self.cfg["run"]["db_path"]) as store:
                store.meta_set("apply_next_open", json.dumps({s: round(at) for s, at in kept.items()}))
        except Exception:  # noqa: BLE001 - it's kept here all the same, until a restart
            log.exception("couldn't keep when the next application may open")
        self._queue_wake.set()

    def _load_spacing(self) -> None:
        try:
            with Store(self.cfg["run"]["db_path"]) as store:
                kept = json.loads(store.meta_get("apply_next_open") or "{}")
            self.next_open = {s: float(at) for s, at in kept.items() if float(at) > time.time()}
        except Exception:  # noqa: BLE001 - a new database, or a broken value: nothing to wait for then
            self.next_open = {}

    def _under_way(self, source: str) -> bool:
        """One of `source`'s applications is opening, being filled in or sent, or at a security check (and the
        helper hasn't gone quiet on it: see step)."""
        return any(k.partition(":")[0] == source and (self.step(k) or {}).get("step") in UNDER_WAY for k in list(self.steps))

    def waits(self) -> dict[str, int | None]:
        """The sites whose turn it isn't, for the page: when an ad there may open, about (None: after the one on its
        way, or any moment now for those waiting already). ✉ Apply there doesn't open the ad but has it wait its turn;
        the page hears when a site drops out of here (see changes)."""
        now, out = time.time(), {}
        with self._queue_lock:
            nxt, queued = dict(self.next_open), {q["source"] for q in self.queue}
        for source in {*FORMS, *nxt, *queued, *(k.partition(":")[0] for k in list(self.steps))}:
            if self._under_way(source):
                out[source] = None
            elif nxt.get(source, 0) > now or source in queued:
                out[source] = round(nxt[source]) if nxt.get(source, 0) > now else None
        return out

    def _enqueue(self, key: str, source: str, url: str, how: str, manual: bool = False) -> None:
        """`how`: send, auto (Full auto filling in) or fill (✉ Apply filling in). `manual`: ✉ Apply's."""
        send = how == "send"
        with self._queue_lock:
            now_ok = time.time() >= self.next_open.get(source, 0) and not any(q["source"] == source for q in self.queue)
        now_ok = now_ok and not self._under_way(source)
        if now_ok:
            self._open(key, url, how, auto=not manual)
            return
        # A queued ✉ Apply opens when you may not be looking: it tells your phone how it went, like Full auto's.
        self.steps[key] = {"step": "queued", "note": "", "at": time.time(), "auto": True, "send": send}
        with self._queue_lock:
            self.queue = [q for q in self.queue if q["key"] != key]  # ✉ Apply on one Full auto has waiting: once
            self.queue.append({"key": key, "source": source, "url": url, "how": how, "send": send, "manual": manual})
            self.queue.sort(key=lambda q: (not q["manual"], not q["send"]))  # yours, then the ones to send, else as they came
            if not self._queue_thread:
                self._queue_thread = threading.Thread(target=self._run_queue, name="apply-queue", daemon=True)
                self._queue_thread.start()
        self._renote(source)
        self._queue_wake.set()

    def _open(self, key: str, url: str, how: str, auto: bool = True) -> None:
        self.opened(key, auto=auto, send=how == "send")
        open_in_firefox(f"{url}#homefind={how}&key={quote(key, safe='')}", self.opts.get("firefox") or "")

    def _renote(self, source: str) -> None:
        """The cards of `source`'s ads waiting their turn: when each opens, about."""
        gap = float(self.opts.get("space_minutes", 3)) * 60 + JITTER_SECONDS / 2
        with self._queue_lock:
            waiting = [q for q in self.queue if q["source"] == source]
            at = self.next_open.get(source, 0)
        busy = self._under_way(source)
        site = SITE_NAMES.get(source, source)
        why = f"{site} gets one application every few minutes, so it doesn't look like a bot."
        for i, q in enumerate(waiting):
            s = self.steps.get(q["key"])
            if not s or s["step"] != "queued":
                continue
            if busy:
                ahead = f" and {i} more waiting" if i else ""
                s["note"] = f"Waiting its turn: opens in Firefox a few minutes after the {site} application on its way now{ahead}. {why}"
            else:
                when = time.strftime("%H:%M", time.localtime(max(at, time.time()) + i * gap))
                s["note"] = f"Waiting its turn: opens in Firefox at about {when}. {why}"

    def _run_queue(self) -> None:
        while True:
            with self._queue_lock:
                heads = {}  # each site's first one waiting: only it can go next
                for q in self.queue:
                    heads.setdefault(q["source"], q)
                due = [(None if self._under_way(s) else self.next_open.get(s, 0), q) for s, q in heads.items()]
            for source in heads:
                self._renote(source)  # the one on its way may have just finished
            ready = [d for d in due if d[0] is not None]
            first = min(ready, key=lambda d: d[0], default=None)
            wait = 60 if not first else first[0] - time.time()
            if wait > 0:
                self._queue_wake.wait(min(wait, 60))
                self._queue_wake.clear()
                continue
            q = first[1]
            with self._queue_lock:
                if q not in self.queue:
                    continue
                self.queue.remove(q)
            try:
                self._turn(q)
            except Exception:  # noqa: BLE001 - the others still get their turn
                log.exception("apply: couldn't open %s", q["key"])
            self._renote(q["source"])

    def _turn(self, q: dict) -> None:
        s = self.steps.get(q["key"])
        if not s or s["step"] != "queued":
            return  # cancelled on its card, or something else took its place
        who = "✉ Apply" if q["manual"] else "Full auto"
        with Store(self.cfg["run"]["db_path"]) as store:
            row = store.row(q["key"])
            why = ("it's not there any more" if not row else "the ad was taken down" if row.gone else
                   "you applied already" if row.applied else "you hid it" if row.status == "hidden" else None)
            how = q["how"]
            if not why and not q["manual"] and how == "send" and self._sent_today(store) >= self.opts["max_per_day"]:
                log.info("Full auto: %d sent today already (apply.max_per_day), only filling it in", self.opts["max_per_day"])
                how = "auto"
            if not why and not q["manual"] and not switches(store)["auto"]:
                why = "Full auto was switched off"
        if why:
            log.info("%s: not opening %s after all: %s", who, q["key"], why)
            self.steps.pop(q["key"], None)
            return
        log.info("%s: its turn, %s (%s)", who, q["key"], "send" if how == "send" else "fill in")
        self._open(q["key"], q["url"], how, auto=True)

    def follow_up(self, store: Store, forms: list[dict]) -> None:
        """The forms landlords' mails just asked you to fill in, that the helper fills in (replies.follow_ups):
        opened in Firefox for it, to send with Autofill + send or Full auto on (only once apply.toml answers
        everything), to fill in for you to check and send with Autofill alone; not at all with neither. An everreal
        form whose mail's button still signs you in (`sign_in`) opens through that, and the others on that everreal
        site a minute later, signed in by then (each of its mails undoes the one before's sign-in)."""
        sw = switches(store)
        how = "send" if sw["send"] or sw["auto"] else "auto" if sw["fill"] else None
        if not forms or not how:
            return
        if problem := self.problem():
            log.warning("a mail asks for a form, but %s", problem)
            return
        hosts = {f["sign_in"].split("/")[2] for f in forms if f["sign_in"]}
        now = [f for f in forms if f["sign_in"] or f["url"].split("/")[2] not in hosts]
        later = [f for f in forms if f not in now]
        for f in now:
            self._follow(f, how)
        if later:
            threading.Timer(SIGNED_IN_SECONDS, lambda: [self._follow(f, how) for f in later]).start()

    def _follow(self, form: dict, how: str) -> None:
        key = form["key"]
        log.info("a mail asks for a form: %s it (%s), %s", "sending" if how == "send" else "filling in", key, form["url"])
        self.opened(key, auto=True, send=how == "send")
        self.steps[key].update(note="Opening the form their mail asks for in Firefox…", follow=form["ids"])
        where = f"&site=everreal&ad={quote(form['ad'], safe='')}" if form["ad"] else ""
        open_in_firefox(f"{(form['sign_in'] or form['url']).split('#')[0]}#homefind={how}&key={quote(key, safe='')}{where}",
                        self.opts.get("firefox") or "")

    def report(self, site: str, ad: str, body: dict, store: Store) -> str | None:
        """What the userscript says about an ad on `site` (`ad` as in the page's address, and the `key`
        homefind opened it with, if it did; see key_of): a step with a note (and `by` for sent: homefind
        or you), a security check (step "captcha", see captcha), or the form it filled in (step "form",
        kept in data/apply-last.json). The ad's key; None for an ad homefind doesn't know."""
        key = key_of(store, site, ad, body.get("key") if isinstance(body.get("key"), str) else None)
        if body["step"] == "form":
            self._keep(key or f"{site}:{ad}", body)
            return key
        if body["step"] == "wall":
            self._keep_wall(key or f"{site}:{ad}", body)
            return key
        if not key:
            return None
        row = store.row(key)
        if body["step"] == "captcha":
            self._captcha(key, row.listing, body)
            return key
        if body["step"] == "gone":  # the site says the ad was taken down: so it's gone, and nothing to send
            store.mark_gone([key], "deactivated")
            body = {**body, "step": "failed"}
        before = self.steps.get(key, {"auto": False, "send": False})
        if before.get("step") == "sent" and body["step"] == "sent":
            return key  # told twice
        before = {k: v for k, v in before.items() if k not in ("captcha", "heard")}
        self.answers.pop(key, None)
        s = self.steps[key] = {**before, "step": body["step"], "note": str(body.get("note") or ""), "at": time.time()}
        log.info("apply %s: %s", key, s["note"])
        if s["step"] == "sent":  # by homefind or by you: the site's next waits from now
            self._spaced(key.partition(":")[0])
        self._queue_wake.set()  # one on its way may be done: the site's next can have its turn
        listing = row.listing
        if s.get("follow"):  # a form a landlord's mail asked for (follow_up): the flat's been applied to already
            self._followed(s, key, listing, store)
        elif s["step"] == "sent":
            by_homefind = body.get("by") == "homefind"
            if row.status != "applied" or by_homefind:
                store.set_status(key, "applied", stamp(), "homefind" if by_homefind else None)
            if by_homefind:
                store.meta_set("apply_sent", f"{date.today().isoformat()} {self._sent_today(store) + 1}")
                self.notifier.push(f"✓ Applied · {headline(listing)}", f"homefind sent your message: {listing.title}",
                                   listing.url, key=listing.key)
        elif s["step"] == "ready" and s["send"] and s["auto"]:
            self.notifier.push("Couldn't apply by itself", f"{headline(listing)}: {s['note']}", listing.url, warn=True,
                               key=listing.key)
        elif s["step"] == "failed" and s["auto"]:
            self.notifier.push("Couldn't apply", f"{headline(listing)}: {s['note']}", listing.url, warn=True,
                               key=listing.key)
        return key

    def _followed(self, s: dict, key: str, listing, store: Store) -> None:
        if s["step"] == "sent":
            store.tick(s["follow"], True)  # its to-do on the Applied tab
            if s.get("pushed") != "sent":
                self.notifier.push(f"✓ Form sent · {headline(listing)}",
                                   f"homefind filled in and sent the form their mail asked for: {listing.title}",
                                   listing.url, key=listing.key)
        elif s["step"] in ("ready", "failed") and s.get("pushed") != s["step"]:
            title = "✍ Over to you in Firefox" if s["step"] == "ready" else "Couldn't fill in the form"
            self.notifier.push(f"{title} · {headline(listing)}", f"The form their mail asked for: {s['note']}",
                               listing.url, warn=s["step"] == "failed", key=listing.key)
        else:
            return
        s["pushed"] = s["step"]

    # ---- a security check (ImmoScout24's: characters from a picture) in place of the form once it's sent. The
    # userscript sends the picture, and then asks every few seconds whether it's been answered (answer_for); you
    # answer on the flat's card (answer), on the PC or the phone, and it types that in. A wrong answer brings a
    # new picture, which comes the same way. A bot check in place of the ad (ImmoScout24's AWS WAF puzzle, "Die
    # Taschen auswählen") comes the same way with a `grid`: where its tiles are on the picture (fractions of it),
    # and the answer is the tiles you tapped ("1,5,9"), "none", or "new" for another puzzle.
    def _captcha(self, key: str, listing, body: dict) -> None:
        now, src, image = time.time(), str(body.get("src") or "")[:500], body.get("image")
        before = self.steps.get(key, {"auto": False, "send": False})
        c = before.get("captcha") if before.get("step") == "captcha" else None
        if c and c["src"] == src:  # the same picture, still up
            before["heard"] = now
            return
        if not (isinstance(image, str) and image.startswith("data:image/") and len(image) <= CAPTCHA_MAX_BYTES):
            return  # a new picture comes with its image
        grid = _grid(body.get("grid"))
        wrong = bool(c and c["answered"] and c["answered"] != "new")
        asked = str((body.get("grid") or {}).get("prompt") or "") if grid else ""
        note = ((f"That wasn't it. A new puzzle: tap the pictures of {_said(grid['prompt'])}." if grid and grid["prompt"] else
                 "That wasn't it: here's a new puzzle." if grid else "That wasn't it: here's a new picture.") if wrong
                else str(body.get("note") or "A security check before it's sent: type in the characters from the picture."))
        if asked and grid["prompt"] != asked:  # the helper's note has the German
            note = note.replace(f"„{asked}“", _said(grid["prompt"]))
        self.steps[key] = {**before, "step": "captcha", "note": note, "at": now, "heard": now,
                           "captcha": {"src": src, "image": image, "wrong": wrong, "answered": False, "grid": grid}}
        self.answers.pop(key, None)
        log.info("apply %s: %s", key, "security check: a new picture, the answer was wrong" if wrong else "security check")
        if not c:
            self.notifier.push(f"🔒 Security check · {headline(listing)}", f"{note} Tap to answer it in homefind.",
                               listing.url, key=listing.key)

    def answer(self, key: str, text: str) -> bool:
        """Your answer to `key`'s security check, from its card; False if there's none up."""
        s = self.steps.get(key)
        if not s or s["step"] != "captcha":
            return False
        grid = s["captcha"].get("grid")
        if grid and not (text in ("none", "new") or re.fullmatch(r"\d+(,\d+)*", text)
                         and all(1 <= int(n) <= len(grid["cells"]) for n in text.split(","))):
            return False
        s["captcha"]["answered"] = text if grid else True
        s.update(note=("Getting a new puzzle in Firefox…" if text == "new" else "Picking them in Firefox…") if grid
                 else "Typing it in, in Firefox…", at=time.time())
        self.answers[key] = {"src": s["captcha"]["src"], "answer": text}
        log.info("apply %s: security check answered", key)
        return True

    def has_picture(self, key: str, src: str) -> bool:
        """`key`'s security check at `src` is on its card (not after a restart, or a step that took its place)."""
        s = self.steps.get(key)
        return bool(s and s["step"] == "captcha" and s["captcha"]["src"] == src)

    def answer_for(self, key: str, src: str) -> dict | None:
        """The answer to the picture at `src`, once: for the userscript to type in."""
        a = self.answers.get(key)
        if not (a and a["src"] == src):
            return None
        del self.answers[key]
        return {"src": a["src"], "answer": a["answer"]}

    # Firefox lets the helper's tabs have only 6 connections to homefind between them (and filling in a form needs
    # some too), so with several security checks up at once only one tab's report waits here for an answer: it gets
    # the answer for whichever check you answer first, and hands it to that ad's tab (apply.user.js, `heard`). The
    # others ask again every couple of seconds, and get theirs then if it hasn't reached them already.
    def hold(self, key: str) -> bool:
        """`key`'s report may wait here: no other one is."""
        with self._held_lock:
            if self.held is not None:
                return False
            self.held = key
            return True

    def release(self) -> None:
        with self._held_lock:
            self.held = None

    def answer_elsewhere(self, key: str) -> dict | None:
        """An answer to another ad's security check than `key`'s, not handed on yet: {key, src, answer}."""
        for k, a in list(self.answers.items()):
            if k != key and not a.get("told") and self.has_picture(k, a["src"]):
                a["told"] = True
                return {"key": k, "src": a["src"], "answer": a["answer"]}
        return None

    def _sent_today(self, store: Store) -> int:
        day, _, n = (store.meta_get("apply_sent") or "").partition(" ")
        return int(n) if day == date.today().isoformat() else 0

    def _keep(self, key: str, body: dict) -> None:
        """What the last form asked for and how it went, for when a field doesn't get filled in."""
        try:
            self.report_path.write_text(json.dumps({"key": key, "url": body.get("url"), "at": stamp(),
                                                    **(body.get("form") or {})}, ensure_ascii=False, indent=1),
                                        encoding="utf-8")
        except OSError:
            pass

    def _keep_wall(self, key: str, body: dict) -> None:
        """How a site's bot check in place of an ad was built (its picture puzzles: which elements, frames and
        pictures), the last few times one came up, in data/botwall-last.json: to relay them to your card later."""
        path = self.report_path.with_name("botwall-last.json")
        try:
            kept = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        except (OSError, ValueError):
            kept = []
        wall = body.get("wall")
        if not isinstance(wall, dict) or len(json.dumps(wall)) > 400_000:
            return
        kept = [*(kept if isinstance(kept, list) else [])[-7:], {"key": key, "url": body.get("url"), "at": stamp(), **wall}]
        try:
            path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
        log.info("apply %s: kept how its bot check is built (data/botwall-last.json)", key)
