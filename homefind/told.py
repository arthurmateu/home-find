"""What a landlord's message tells you about the flat besides how your application stands (replies.take):

- its address, when the ad hid the house number: a viewing invitation names it ("Besichtigungstermin ...
  Musterstraße 12, 10553 Berlin"; ImmoScout24's own appointment, see messenger._signals). It goes on the flat,
  which is then placed on the map at once, so the score sees what's around the house (a street you avoid, a
  motorway); you get a push saying where it is, with what's bad about it. Only an address in the flat's own
  postcode counts, so the landlord's office in their signature doesn't.
- a mass viewing: the invitation says so ("Sammelbesichtigung", "offene Besichtigung"), or gives you a slot of
  SHORT_SLOT minutes or less. A heads-up on the card (rules.py), worth no points.

Both are kept in the listing's signals ("address_told", "viewing"), so --recheck keeps them.
"""

from __future__ import annotations

import logging
import re

from .util import stamp, street_of

log = logging.getLogger("homefind")
SHORT_SLOT = 10  # minutes: a viewing this short is a crowd's

_SUFFIX = (r"straße|strasse|str\.|allee|platz|weg|damm|ufer|ring|chaussee|gasse|steig|pfad|zeile|markt|promenade"
           r"|brücke|graben|wall|bogen|steg|hof|park")
ADDRESS = re.compile(
    r"(?P<street>[A-ZÄÖÜ][\wäöüß'’-]*\s(?:Straße|Strasse|Str\.|Allee|Platz|Weg|Damm|Ufer|Ring|Chaussee|Promenade)"
    rf"|[A-ZÄÖÜ][\wäöüß'’-]*?(?:{_SUFFIX})|Alt-[A-ZÄÖÜ][\wäöüß-]+|Am [A-ZÄÖÜ][\wäöüß-]+)"
    r"\s+(?P<no>\d{1,4}(?:\s?[a-zA-Z])?)\b\s*,?\s*(?:in\s+)?(?P<zip>1[0-4]\d{3})\s+Berlin")
CROWD = re.compile(r"sammelbesichtigung|massenbesichtigung|gruppenbesichtigung|offene[nr]? besichtigung"
                   r"|besichtigung (für|mit) (allen|mehreren|weiteren) interessent|open (house|viewing)|group viewing", re.I)
SLOT = re.compile(r"\|\s*(\d{1,3})\s*min\b|\((\d{1,3}) min(?:utes)?\)|(\d{1,3})\s*minuten\b", re.I)


def address(text: str, zip_code: str | None) -> str | None:
    """"Musterstraße 12": the first address in `text` in the postcode `zip_code`."""
    for m in ADDRESS.finditer(text or ""):
        if m.group("zip") == zip_code:
            return f"{m.group('street')} {m.group('no').replace(' ', '')}"
    return None


def crowd(text: str) -> str | None:
    """Why a viewing looks like a mass viewing, if it does."""
    m = CROWD.search(text or "")
    if m:
        return f"mass viewing (\"{m.group(0)}\")"
    slots = [int(next(g for g in m.groups() if g)) for m in SLOT.finditer(text or "")]
    short = [s for s in slots if 0 < s <= SHORT_SLOT]
    return f"mass viewing? a {short[0]}-minute slot" if short else None


def _has_house(listing) -> bool:
    return bool(re.search(r"\d", street_of(listing.address) or ""))


def learn(cfg: dict, store, rows, text: str, kind: str, by: str, at, quiet: bool, notifier=None) -> None:
    """What `text` (a reply about the flat whose ads are `rows`, of replies.KINDS' `kind`, from `by`) tells about it,
    kept on its ads. `quiet`: nothing's pushed (the mailbox read again, say)."""
    from . import geo, rating, rules  # geo and rating are heavier than replies needs otherwise
    learnt = None
    if kind in ("viewing", "booked", "reply", "asks") and rows and not any(_has_house(r.listing) for r in rows):
        zips = {r.listing.zip_code for r in rows if r.listing.zip_code}
        learnt = next(filter(None, (address(text, z) for z in zips)), None)
    viewing = crowd(text) if kind in ("viewing", "booked") else None
    if not learnt and not viewing:
        return
    for r in rows:
        listing = r.listing
        changed = False
        if learnt and not _has_house(listing):
            listing.address = f"{learnt}, {listing.zip_code or ''} {listing.district or ''}, Berlin".replace("  ", " ")
            listing.signals.pop("geo", None)  # the postcode's middle, if anything: the house is known now
            listing.signals["address_told"] = {"by": by, "at": stamp(at)}
            changed = True
        if viewing and listing.signals.get("viewing") != viewing:
            listing.signals["viewing"] = viewing
            changed = True
        if changed:
            store.update_listing(listing, rules.evaluate(listing, cfg, final=True))
    if not learnt:
        return
    log.info("reply: the address of %s is %s (from %s)", rows[0].listing.key, learnt, by)
    row = store.row(rows[0].listing.key)
    place = None
    try:  # placed now, not by the map thread in a few minutes: the push says what's around it
        params = geo.lookups(row.listing)[0]
        k = geo.key(params)
        place = store.places().get(k)
        if place is None:
            place = geo.Geocoder().ask(params)
            store.save_place(k, place)
    except Exception as e:  # noqa: BLE001 - the map thread tries again
        log.warning("reply: couldn't place %s yet (%s)", learnt, e)
    if quiet or not notifier or not cfg["replies"].get("push", True):
        return
    _, parts = rating.rate(row.listing, row.verdict, row.first_seen, cfg, place=place, trips=store.trips())
    where = [p.label for p in parts if p.points < 0 and p.chip and (p.points <= -rating.HOLD or p.label.startswith("motorway"))]
    notifier.push(f"📍 Address known · {learnt}", "\n".join([f"From {by}", *(f"⚠ {w}" for w in where)]),
                  row.listing.url, key=row.listing.key, warn=bool(where))
