"""SQLite state: every listing ever seen (with its verdict) and watched pages."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from .models import Listing
from .rules import Verdict
from .util import stamp

# Set when a flat is marked applied (set_status): replies.Watcher reads again then the mail that just came in about
# nothing you'd applied to, as a landlord's first mail can come in before the application is stamped.
APPLIED = threading.Event()

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    key        TEXT PRIMARY KEY,
    source     TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen  TEXT NOT NULL,
    ok         INTEGER NOT NULL,
    notified   INTEGER NOT NULL DEFAULT 0,
    data       TEXT NOT NULL,
    verdict    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS listings_ok ON listings (ok, first_seen);
CREATE TABLE IF NOT EXISTS pages (url TEXT PRIMARY KEY, name TEXT, lines TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS fingerprints (fp TEXT PRIMARY KEY, key TEXT, url TEXT, first_seen TEXT);
-- Geocoder answers (see geo.py), misses included (lat NULL) so they aren't asked again.
CREATE TABLE IF NOT EXISTS places (q TEXT PRIMARY KEY, lat REAL, lon REAL, precision TEXT, locality TEXT,
                                   radius REAL, at TEXT);
-- Trips by public transport (see transit.py), misses included (minutes NULL) so they aren't asked again.
CREATE TABLE IF NOT EXISTS trips (q TEXT PRIMARY KEY, minutes INTEGER, how TEXT, at TEXT);
-- The best internet at an address or spot (see broadband.py), as JSON; 'null' for an address Check24 doesn't know.
CREATE TABLE IF NOT EXISTS broadband (q TEXT PRIMARY KEY, data TEXT, at TEXT);
-- Mail about a flat you applied to (see replies.py), by its Message-ID. `key` is the ad it was matched to
-- (any of the flat's), `why` how (JSON), stage_set what it moved the flat's stage to, from stage_before;
-- automatic: a machine sent it (an auto-reply, a no-reply address); action: the form it asks you to fill in, if any.
CREATE TABLE IF NOT EXISTS replies (
    id           TEXT PRIMARY KEY,
    key          TEXT NOT NULL,
    at           TEXT NOT NULL,
    read_at      TEXT NOT NULL,
    sender       TEXT,
    subject      TEXT,
    kind         TEXT NOT NULL,
    text         TEXT,
    link         TEXT,
    thread       TEXT,
    why          TEXT,
    stage_before TEXT,
    stage_set    TEXT,
    automatic    INTEGER NOT NULL DEFAULT 0,
    dismissed    INTEGER NOT NULL DEFAULT 0,
    action       TEXT
);
CREATE INDEX IF NOT EXISTS replies_key ON replies (key);
-- To-dos on the Applied tab you ticked off (a form a landlord asked you to fill in, say): the replies that asked,
-- by their id, so a tick outlives the mailbox being read again (see replies._again).
CREATE TABLE IF NOT EXISTS todo_done (id TEXT PRIMARY KEY, at TEXT NOT NULL);
-- ImmoScout24's conversations as the Firefox helper read them (see messenger.py): {item, detail} as JSON, the
-- conversation list's entry and the conversation itself, as its API has them.
CREATE TABLE IF NOT EXISTS is24_conversations (id TEXT PRIMARY KEY, reference_id TEXT, updated TEXT, data TEXT, read_at TEXT);
"""

REPLY = ("id", "key", "at", "read_at", "sender", "subject", "kind", "text", "link", "thread", "why", "stage_before",
         "stage_set", "automatic", "dismissed", "action")


APPLIED_OFFLINE_DAYS = 2  # an ad you applied to that's taken offline is marked hidden after this long (the Applied tab keeps it)
SAME_FLAT_DAYS = 30       # ads with the same rent, size and postcode are the same flat if first seen within this of each other


class Row(NamedTuple):
    listing: Listing
    verdict: Verdict
    first_seen: str
    last_seen: str        # last time it was seen online
    status: str | None    # None, 'applied' or 'hidden'
    gone: str | None      # the ad was taken offline: 'deactivated' or 'deleted'
    gone_at: str | None   # when that was noticed
    status_if_back: str | None  # where it goes if it comes back online
    hide_at: str | None   # applied and offline: when it moves to Hidden
    applied_at: str | None  # when you marked it applied (None if before that was kept)
    applied_by: str | None  # 'homefind': it sent the application by itself (Full auto or ✉ Apply + send, see apply.py)
    stage: str | None     # how far the application got: 'replied', 'invited', 'viewing', 'turned_down' or 'got_it'
    stage_at: str | None  # when that was set

    @property
    def choice(self) -> str | None:
        """Where you put it (None: nowhere). One taken offline keeps that in status_if_back."""
        return self.status_if_back if self.gone else self.status

    @property
    def applied(self) -> bool:
        """Marked applied, whether it's still on your Applied tab or not (ones that went offline
        before dates were kept only have status_if_back to say so)."""
        return self.status == "applied" or self.applied_at is not None or self.status_if_back == "applied"

    @property
    def shown(self) -> bool:
        """On the web page: it passes the rules (see rules.tier), or you applied to it (it stays on
        Applied, and on the family page, even when it wouldn't pass any more)."""
        return self.verdict.ok or self.applied

    @property
    def priority(self) -> int:
        """How soon you'd look at it, lowest first: applied, the ones that pass, rejected ones in
        the area, ones you hid, the rest."""
        if self.status == "applied":
            return 0
        if self.status == "hidden":
            return 3
        if self.verdict.ok:
            return 1
        return 4 if {"area", "avoid"} & set(self.verdict.codes) else 2


class Store:
    def __init__(self, path: str):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=15)
        self.db.execute("PRAGMA journal_mode=WAL")  # the web UI reads while the poller writes
        self.db.executescript(SCHEMA)
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(listings)")}
        # Added later: status (the web UI: NULL, 'applied' or 'hidden'), then the offline check's columns,
        # then when you applied, then who sent the application, then how far it got.
        for column in ("status", "gone", "gone_at", "status_if_back", "hide_at", "applied_at", "applied_by", "stage",
                       "stage_at"):
            if column not in columns:
                self.db.execute(f"ALTER TABLE listings ADD COLUMN {column} TEXT")
        if "action" not in {row[1] for row in self.db.execute("PRAGMA table_info(replies)")}:  # added later
            self.db.execute("ALTER TABLE replies ADD COLUMN action TEXT")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "Store":
        """`with Store(path) as store:` closes it afterwards."""
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def seen(self, key: str) -> bool:
        return self.db.execute("SELECT 1 FROM listings WHERE key = ?", (key,)).fetchone() is not None

    def touch(self, key: str) -> None:
        """Seen online just now. If it had been taken offline, it's back: it returns
        to where it was (or wherever you moved it since)."""
        with self.db:
            self.db.execute("UPDATE listings SET last_seen = ?,"
                            " status = CASE WHEN gone IS NULL THEN status ELSE status_if_back END,"
                            " gone = NULL, gone_at = NULL, hide_at = NULL WHERE key = ?", (stamp(), key))

    def mark_gone(self, keys, why: str) -> None:
        """The ads were taken offline ('deactivated' or 'deleted'). Rejected ones
        are deleted for good; matches move to Hidden; ones you applied to stay on
        Applied for APPLIED_OFFLINE_DAYS (see hide_due); ones you hid stay hidden. All but the
        deleted ones are tagged with `why`."""
        now = datetime.now()
        hide_at = stamp(now + timedelta(days=APPLIED_OFFLINE_DAYS))
        with self.db:
            self.db.executemany("DELETE FROM listings WHERE key = ? AND ok = 0 AND status IS NULL",
                                [(key,) for key in keys])
            self.db.executemany(
                "UPDATE listings SET gone = ?, gone_at = ?, status_if_back = status,"
                " status = CASE WHEN status IS NULL THEN 'hidden' ELSE status END,"
                " hide_at = CASE WHEN status = 'applied' THEN ? END WHERE key = ? AND gone IS NULL",
                [(why, stamp(now), hide_at, key) for key in keys])

    def hide_due(self) -> int:
        """Ads you applied to that were taken offline APPLIED_OFFLINE_DAYS ago move to Hidden."""
        with self.db:
            return self.db.execute("UPDATE listings SET status = 'hidden', hide_at = NULL"
                                   " WHERE hide_at <= ? AND status = 'applied'", (stamp(),)).rowcount

    def online_keys(self, source: str) -> set[str]:
        """Keys of the source's ads not known to be offline."""
        return {k for (k,) in self.db.execute("SELECT key FROM listings WHERE source = ? AND gone IS NULL", (source,))}

    def add(self, listing: Listing, verdict: Verdict, notified: bool = False) -> None:
        now = stamp()
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO listings (key, source, first_seen, last_seen, ok, notified, data, verdict)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (listing.key, listing.source, now, now, int(verdict.ok), int(notified),
                 json.dumps(listing.to_dict(), ensure_ascii=False),
                 json.dumps(verdict.to_dict(), ensure_ascii=False)),
            )

    def rejected(self, limit: int = 100) -> list[tuple[Listing, Verdict]]:
        """The last `limit` rejected listings, newest first, each with its verdict."""
        rows = self.db.execute("SELECT data, verdict FROM listings WHERE ok = 0 ORDER BY first_seen DESC LIMIT ?",
                               (limit,))
        return [(Listing.from_dict(json.loads(data)), Verdict(**json.loads(verdict))) for data, verdict in rows]

    def set_status(self, key: str, status: str | None, applied_at: str | None = None,
                   applied_by: str | None = None) -> bool:
        """Marked applied: records `applied_at` (and `applied_by`, if given). Hidden:
        keeps what it had; back to its tier's tab: drops it."""
        with self.db:
            done = self.db.execute("UPDATE listings SET status = ?, status_if_back = ?, hide_at = NULL,"
                                   " applied_at = CASE ? WHEN 'applied' THEN ? WHEN 'hidden' THEN applied_at END,"
                                   " applied_by = CASE ? WHEN 'applied' THEN COALESCE(?, applied_by)"
                                   " WHEN 'hidden' THEN applied_by END WHERE key = ?",
                                   (status, status, status, applied_at, status, applied_by, key)).rowcount == 1
        if done and status == "applied":
            APPLIED.set()
        return done

    def todos_done(self) -> set[str]:
        """The replies whose to-do you ticked off (see tick)."""
        return {id for (id,) in self.db.execute("SELECT id FROM todo_done")}

    def ticked_senders(self, action_like: str) -> set[str]:
        """Who sent the replies whose to-do you ticked off, of those whose action is LIKE `action_like`."""
        return {s for (s,) in self.db.execute("SELECT DISTINCT r.sender FROM replies r JOIN todo_done t ON t.id = r.id"
                                              " WHERE r.action LIKE ? AND r.sender IS NOT NULL", (action_like,))}

    def key_for_action(self, action_like: str) -> str | None:
        """The listing of the latest reply whose action (where to do what it asks) is LIKE `action_like`."""
        found = self.db.execute("SELECT key FROM replies WHERE action LIKE ? ORDER BY at DESC LIMIT 1",
                                (action_like,)).fetchone()
        return found and found[0]

    def tick(self, ids: list[str], done: bool) -> None:
        """A to-do ticked off (or, `done` False, not after all): the replies that asked for it."""
        with self.db:
            if done:
                self.db.executemany("INSERT OR IGNORE INTO todo_done VALUES (?, ?)", [(id, stamp()) for id in ids])
            else:
                self.db.executemany("DELETE FROM todo_done WHERE id = ?", [(id,) for id in ids])

    def set_stage(self, key: str, stage: str | None) -> bool:
        """How far the application got (None: no answer yet)."""
        with self.db:
            return self.db.execute("UPDATE listings SET stage = ?, stage_at = ? WHERE key = ?",
                                   (stage, stage and stamp(), key)).rowcount == 1

    ROW = ("SELECT data, verdict, first_seen, last_seen, status, gone, gone_at, status_if_back, hide_at,"
           " applied_at, applied_by, stage, stage_at FROM listings")

    def all_rows(self, source: str | None = None):
        """Everything (or everything from one source), newest first."""
        rows = self.db.execute(self.ROW + " WHERE ? IS NULL OR source = ? ORDER BY first_seen DESC, rowid DESC",
                               (source, source))
        for data, verdict, *rest in rows:
            yield Row(Listing.from_dict(json.loads(data)), Verdict(**json.loads(verdict)), *rest)

    def row(self, key: str) -> Row | None:
        found = self.db.execute(self.ROW + " WHERE key = ?", (key,)).fetchone()
        return found and Row(Listing.from_dict(json.loads(found[0])), Verdict(**json.loads(found[1])), *found[2:])

    def update_verdict(self, key: str, verdict: Verdict) -> None:
        with self.db:
            self.db.execute("UPDATE listings SET ok = ?, verdict = ? WHERE key = ?",
                            (int(verdict.ok), json.dumps(verdict.to_dict(), ensure_ascii=False), key))

    def update_listing(self, listing: Listing, verdict: Verdict) -> None:
        with self.db:
            self.db.execute("UPDATE listings SET ok = ?, data = ?, verdict = ? WHERE key = ?",
                            (int(verdict.ok), json.dumps(listing.to_dict(), ensure_ascii=False),
                             json.dumps(verdict.to_dict(), ensure_ascii=False), listing.key))

    def forget(self, key: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM listings WHERE key = ?", (key,))

    def repost_of(self, listing: Listing, fingerprint: str) -> str | None:
        """URL of an earlier match with the same fingerprint in the last SAME_FLAT_DAYS
        days (a repost, or the same flat on another portal); else records this one."""
        row = self.db.execute("SELECT key, url, first_seen FROM fingerprints WHERE fp = ?", (fingerprint,)).fetchone()
        if row and row[0] != listing.key and (datetime.now() - datetime.fromisoformat(row[2])).days < SAME_FLAT_DAYS:
            return row[1]
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO fingerprints VALUES (?, ?, ?, ?)",
                            (fingerprint, listing.key, listing.url, stamp()))
        return None

    def places(self) -> dict[str, dict | None]:
        """Every geocoder answer: query -> {lat, lon, precision, locality, radius}, or None if it found nothing."""
        rows = self.db.execute("SELECT q, lat, lon, precision, locality, radius FROM places")
        return {q: (dict(lat=lat, lon=lon, precision=p, locality=loc, radius=r) if lat is not None else None)
                for q, lat, lon, p, loc, r in rows}

    def save_place(self, q: str, place: dict | None) -> None:
        p = place or {}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO places VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (q, p.get("lat"), p.get("lon"), p.get("precision"), p.get("locality"), p.get("radius"),
                             stamp()))

    def trips(self) -> dict[str, dict | None]:
        """Every trip by public transport asked about: transit.key -> {minutes, how}, or None if there's no connection."""
        rows = self.db.execute("SELECT q, minutes, how FROM trips")
        return {q: (dict(minutes=m, how=how) if m is not None else None) for q, m, how in rows}

    def save_trip(self, q: str, trip: dict | None) -> None:
        t = trip or {}
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO trips VALUES (?, ?, ?, ?)", (q, t.get("minutes"), t.get("how"), stamp()))

    def broadband(self) -> dict[str, dict | None]:
        """Every address or spot asked about: broadband key -> Check24's offers or the atlas's blocks, or None."""
        return {q: json.loads(data) for q, data in self.db.execute("SELECT q, data FROM broadband")}

    def save_broadband(self, q: str, data: dict | None) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO broadband VALUES (?, ?, ?)", (q, json.dumps(data, ensure_ascii=False), stamp()))

    def add_reply(self, reply: dict) -> bool:
        """Keeps a mail about a flat (REPLY's fields; `why` a list); False if it was kept before."""
        row = {**{k: None for k in REPLY}, "automatic": 0, "dismissed": 0, **reply}
        row["why"] = json.dumps(row["why"] or [], ensure_ascii=False)
        with self.db:
            return self.db.execute(f"INSERT OR IGNORE INTO replies ({', '.join(REPLY)}) VALUES ({', '.join('?' * len(REPLY))})",
                                   [row[k] for k in REPLY]).rowcount == 1

    def replies(self) -> dict[str, list[dict]]:
        """Every kept mail, dismissed ones included, by the ad it was matched to, oldest first."""
        out: dict[str, list[dict]] = {}
        for values in self.db.execute(f"SELECT {', '.join(REPLY)} FROM replies ORDER BY at, rowid"):
            r = dict(zip(REPLY, values))
            r["why"] = json.loads(r["why"] or "[]")
            out.setdefault(r["key"], []).append(r)
        return out

    def reply(self, id: str) -> dict | None:
        found = self.db.execute(f"SELECT {', '.join(REPLY)} FROM replies WHERE id = ?", (id,)).fetchone()
        return found and {**dict(zip(REPLY, found)), "why": json.loads(found[REPLY.index("why")] or "[]")}

    def dismiss_reply(self, id: str, dismissed: bool) -> bool:
        with self.db:
            return self.db.execute("UPDATE replies SET dismissed = ? WHERE id = ?", (int(dismissed), id)).rowcount == 1

    def forget_replies(self) -> int:
        """Every reply but the dismissed ones (see replies._again); how many."""
        with self.db:
            return self.db.execute("DELETE FROM replies WHERE dismissed = 0").rowcount

    def save_is24_conversation(self, id: str, reference_id: str, updated: str, data: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO is24_conversations VALUES (?, ?, ?, ?, ?)",
                            (id, reference_id, updated, data, stamp()))

    def is24_conversations(self, ids: list[str] | None = None) -> list[dict]:
        """The ImmoScout24 conversations read (those with `ids`, or all), oldest first."""
        rows = self.db.execute("SELECT id, data FROM is24_conversations ORDER BY updated").fetchall()
        return [json.loads(data) for id, data in rows if ids is None or id in ids]

    def reply_threads(self) -> dict[str, str]:
        """Mail thread -> the ad a mail in it was matched to (dismissed ones don't count)."""
        return {t: k for t, k in self.db.execute("SELECT thread, key FROM replies WHERE thread IS NOT NULL AND dismissed = 0"
                                                 " ORDER BY at")}

    def meta_get(self, k: str) -> str | None:
        row = self.db.execute("SELECT v FROM meta WHERE k = ?", (k,)).fetchone()
        return row[0] if row else None

    def meta_set(self, k: str, v: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (k, v))

    def page_lines(self, url: str) -> list[str] | None:
        row = self.db.execute("SELECT lines FROM pages WHERE url = ?", (url,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_page(self, url: str, name: str, lines: list[str]) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO pages VALUES (?, ?, ?, ?)",
                            (url, name, json.dumps(lines, ensure_ascii=False), stamp()))
