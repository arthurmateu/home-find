"""ImmoScout24's messages, read through the Firefox helper.

A landlord who answers through ImmoScout24's messenger only gets you a mail saying so ("Herr X hat Ihnen
geantwortet": replies.py's unread). The helper (apply.user.js) reads what they wrote on an ImmoScout24 page
where you're logged in, through the API ImmoScout24's own messenger uses, read-only (nothing gets marked
read there), and hands it to homefind (receive). It does that when homefind says it's due (due): every
SYNC_MINUTES while you're on ImmoScout24, and as soon as such a mail is in. For the mail, homefind opens the
messenger in Firefox itself (open_if_waiting), in a tab the helper closes once it's done.

Each conversation goes to the flat whose ad it's about (its referenceId is the ad's number), and each of the
landlord's messages in it is read like a mail (replies.kind; ImmoScout24 says which it sent by itself:
autoReply). ImmoScout24's own word on how it went comes as replies too (_signals): a viewing they invited you
to (appointment INVITE) or one you've got (ACCEPT, or it asking how the viewing went), the landlord turning
you down (REALTOR_DECLINE).
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime

from . import replies
from .notify import Notifier
from .store import Store
from .util import stamp

log = logging.getLogger("homefind")
SYNC_MINUTES = 30        # while you're on ImmoScout24 anyway, it's read this often
LEASE_SECONDS = 180      # one tab reads them at a time: another one asking in the meantime is told it isn't due
OPEN_EVERY_MINUTES = 30  # homefind opens the messenger for a new message mail at most this often
PROBLEM_MINUTES = 180    # ... and this often while reading it doesn't work (logged out, say)
MESSENGER = "https://www.immobilienscout24.de/messenger/conversations#homefind=sync"
CONVERSATION = "https://www.immobilienscout24.de/nachrichten/unterhaltung/{}"  # as ImmoScout24's mails link it


def _when(value: str | None) -> datetime | None:
    """ImmoScout24's '2026-11-12T10:59:03.123Z' as local time."""
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def _text(value) -> str:
    """An address (or anything else) as it may come: a string, or its parts."""
    if isinstance(value, dict):
        return ", ".join(str(v) for v in value.values() if isinstance(v, (str, int)) and str(v).strip())
    return str(value or "")


def _signals(item: dict, detail: dict) -> list[tuple[str, str, str]]:
    """ImmoScout24's own word on how it went: (name, replies.KINDS' word, what to say on the card)."""
    out = []
    variant = detail.get("recommendedActionVariant")
    appointment = item.get("appointment") or detail.get("appointment") or (detail.get("conversation") or {}).get("appointment") or {}
    state = appointment.get("state")
    when = _when(appointment.get("start"))
    on = f" on {when:%a %d %b, %H:%M}" if when else ""
    if appointment.get("address"):  # the house, when the ad hid it (told.py)
        on += f" at {_text(appointment['address'])}"
    if isinstance(appointment.get("duration"), int):
        on += f" ({appointment['duration']} min)"
    if state == "ACCEPT":
        out.append(("appointment-accept", "booked", f"ImmoScout24: you've got a viewing{on} (you accepted their invitation)."))
    elif state in ("INVITE", "RESCHEDULE"):
        out.append((f"appointment-{state.lower()}", "viewing", f"ImmoScout24: they invite you to a viewing{on}."))
    if variant == "APPOINTMENT_VIEWING_FOLLOW_UP":
        out.append(("viewed", "booked", "ImmoScout24: you've had the viewing (it asks how it went)."))
    if variant == "REALTOR_DECLINE":
        out.append(("declined", "turned_down", "ImmoScout24: the landlord turned your application down."))
    return out


def _mails(c: dict):
    """A conversation's landlord messages and ImmoScout24's signals, as (replies.Mail, (kind, automatic), link)."""
    item, detail = c.get("item") or {}, c.get("detail") or {}
    cid = str(item.get("conversationId") or "")
    reference = detail.get("referenceData") or {}
    realtor = detail.get("realtorData") or {}
    ad = str(item.get("referenceId") or reference.get("id") or "")
    title = str(item.get("titleText") or reference.get("title") or item.get("shortDetails") or "")
    who = str(item.get("participantName") or " ".join(filter(None, (realtor.get("firstName"), realtor.get("lastName"))))
              or "ImmoScout24")
    company = realtor.get("companyName")
    sender = f"{who} ({company})" if company and company not in who else who
    hay = "\n".join(filter(None, (f"expose/{ad}" if ad else "", title, _text(item.get("address") or reference.get("address")))))
    link = CONVERSATION.format(cid)
    messages = sorted(detail.get("messages") or [], key=lambda m: str(m.get("creationDateTime") or ""))
    for m in messages:
        text = str(m.get("message") or "").strip()
        at = _when(m.get("creationDateTime"))
        if m.get("userType") != "REALTOR" or m.get("messageType") == "SYSTEM" or not text or not at:
            continue
        mail = replies.Mail(id=f"is24:{m.get('id')}", at=at, sender=sender, address="", subject=title or "ImmoScout24",
                            hay=hay, own=text, thread=f"is24:{cid}")
        k, automatic = replies.kind(mail)
        if k == "booked" and m.get("intent") == "INVITE":  # their invitation, a time to say yes or no to: not one you've got
            k = "viewing"
        if m.get("autoReply"):  # ImmoScout24 sent it for them
            k, automatic = ("auto" if k == "reply" else k), True
        yield mail, (k, automatic), link
    last = max((t for m in messages if (t := _when(m.get("creationDateTime")))), default=None) \
        or _when(item.get("lastUpdateDateTime"))
    if not last:
        return
    for name, k, said in _signals(item, detail):
        mail = replies.Mail(id=f"is24:{cid}:{name}", at=last, sender=sender, address="", subject=title or "ImmoScout24",
                            hay=hay, own=said, thread=f"is24:{cid}")
        yield mail, (k, False), link


def derive(cfg: dict, store: Store, ids: list[str] | None = None, first: bool = False,
           notifier: Notifier | None = None) -> list[dict]:
    """The replies in the stored conversations (`ids`, or all): kept, with their flats moved on (replies.take).
    `first`: nothing's pushed (the first read, or reading them again with new rules)."""
    todo = replies.flats(cfg, store)
    if not todo:
        return []
    threads = store.reply_threads()
    found = []
    for c in store.is24_conversations(ids):
        for mail, says, link in _mails(c):
            found += replies.take(cfg, store, mail, todo, threads, first, notifier=notifier, link=link, says=says)
    return found


def yours(store: Store) -> dict[str, dict]:
    """Per ad (its number), from the conversations read: when you first wrote there ("first": the application, which
    ImmoScout24's own Bewerbungsassistent can send before homefind's seen the ad, AUTO_CONTACT_AGENT), when you last
    did ("wrote": an answer to what they asked, or to an invitation, sees to that to-do), when the viewing they invited
    you to is ("viewing_on") and where that stands ("viewing_state": INVITE, ACCEPT, or RESCHEDULE when you've asked
    for another time)."""
    out: dict[str, dict] = {}
    for c in store.is24_conversations():
        item, detail = c.get("item") or {}, c.get("detail") or {}
        ad = str(item.get("referenceId") or (detail.get("referenceData") or {}).get("id") or "")
        if not ad:
            continue
        mine = [t for m in detail.get("messages") or []
                if m.get("userType") == "SEEKER" and m.get("messageType") != "SYSTEM" and (t := _when(m.get("creationDateTime")))]
        appointment = item.get("appointment") or detail.get("appointment") or (detail.get("conversation") or {}).get("appointment") or {}
        on = _when(appointment.get("start"))
        o = out.setdefault(ad, {"first": None, "wrote": None, "viewing_on": None, "viewing_state": None})
        if mine and (not o["wrote"] or stamp(max(mine)) > o["wrote"]):
            o["wrote"] = stamp(max(mine))
        if mine and (not o["first"] or stamp(min(mine)) < o["first"]):
            o["first"] = stamp(min(mine))
        if on and (not o["viewing_on"] or stamp(on) > o["viewing_on"]):
            o["viewing_on"], o["viewing_state"] = stamp(on), appointment.get("state")
    return out


def _waiting(store: Store) -> bool:
    """A mail saying there's a message on ImmoScout24 came after its messages were last read."""
    synced = float(store.meta_get("is24_synced") or 0)
    since = datetime.fromtimestamp(synced).isoformat(timespec="seconds") if synced else ""
    return any(r["kind"] == "unread" and not r["dismissed"] and r["at"] > since
               for rs in store.replies().values() for r in rs)


def due(store: Store, asked: bool = False) -> dict:
    """For the helper, on an ImmoScout24 page: whether to read the messages now (and so it gets to, not another
    tab too: the lease), and from when on ("since": the newest conversation it read last time; None: all)."""
    now = time.time()
    synced = float(store.meta_get("is24_synced") or 0)
    if now - float(store.meta_get("is24_lease") or 0) < LEASE_SECONDS:
        return {"due": False, "since": None}
    is_due = asked or _waiting(store) or now - synced >= SYNC_MINUTES * 60
    if is_due:
        store.meta_set("is24_lease", str(now))
    return {"due": is_due, "since": store.meta_get("is24_since") if synced else None}


_said: dict[str, str | None] = {"problem": None}  # the problem last logged, so it's logged once


def receive(cfg: dict, store: Store, body: dict, notifier: Notifier | None = None) -> dict:
    """What the helper read ({conversations: [{item, detail}]}, or {error}): kept, and its replies taken."""
    store.meta_set("is24_lease", "0")
    if body.get("error"):
        problem = str(body["error"])[:300]
        store.meta_set("is24_problem", problem)
        if _said["problem"] != problem:
            log.warning("replies: the Firefox helper couldn't read ImmoScout24's messages: %s", problem)
        _said["problem"] = problem
        return {"read": 0, "new": 0}
    first = not store.meta_get("is24_synced")
    newest = store.meta_get("is24_since") or ""
    ids = []
    for c in body.get("conversations") or []:
        item = c.get("item") or {}
        cid = str(item.get("conversationId") or "")
        if not cid:
            continue
        updated = str(item.get("lastUpdateDateTime") or "")
        newest = max(newest, updated)
        if c.get("detail") is None and store.is24_conversations([cid]):
            continue  # couldn't read it this time: what was read before stays
        store.save_is24_conversation(cid, str(item.get("referenceId") or ""), updated, json.dumps(c, ensure_ascii=False))
        ids.append(cid)
    store.meta_set("is24_since", newest)
    store.meta_set("is24_synced", str(time.time()))
    store.meta_set("is24_problem", "")
    if _said["problem"]:
        log.info("replies: reading ImmoScout24's messages works again")
    _said["problem"] = None
    found = derive(cfg, store, ids, first, notifier) if ids else []
    new = [r for r in found if r["new"]]
    if ids:
        log.info("replies: read %d ImmoScout24 conversation%s, %d new repl%s", len(ids), "s" * (len(ids) != 1), len(new),
                 "ies" if len(new) != 1 else "y")
    return {"read": len(ids), "new": len(new)}


def status(store: Store) -> dict:
    synced = float(store.meta_get("is24_synced") or 0)
    return {"read": synced or None, "problem": store.meta_get("is24_problem") or None}


def open_if_waiting(cfg: dict, store: Store) -> bool:
    """A mail says there's a new message on ImmoScout24: opens its messenger in Firefox, for the helper to read
    it there (and close the tab). Only with a helper that can, and not more often than OPEN_EVERY_MINUTES."""
    from . import apply, web
    if web.helper(store) != "current" or not _waiting(store):
        return False
    now = time.time()
    wait = PROBLEM_MINUTES if store.meta_get("is24_problem") else OPEN_EVERY_MINUTES
    if now - float(store.meta_get("is24_opened") or 0) < wait * 60 or now - float(store.meta_get("is24_lease") or 0) < LEASE_SECONDS:
        return False
    store.meta_set("is24_opened", str(now))
    apply.open_in_firefox(MESSENGER, cfg["apply"].get("firefox") or "")
    log.info("replies: opened ImmoScout24's messenger in Firefox, for the helper to read the new message")
    return True
