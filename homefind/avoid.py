"""Stretches of street you'd rather not live on, kept in ⚙ Settings (settings.json's "avoid", next to the
database, so off GitHub), each as you added it there: a street and house number, how far up and down the
street from it (or all of it), and why. A flat on one loses AVOID points, with a bold chip under Cons; Full
auto then only fills its form in (rating.holds).

What counts as on it: the flat's house (rating.spot) within SIDE metres of the stretch, which takes in
the corner houses on side streets. With only the flat's street known, a flat on that street is taken as
on it when the whole street is avoided, else as maybe on it (MAYBE points); so is one whose ad hides the
address but names the street in its text ("Die Musterstraße liegt im lebendigen ...").

Where a street runs comes from OpenStreetMap (Overpass), fetched once, in the background after it's added
(Overpass can take minutes when busy; till then, and if it never answers, the stretch is a circle round
the house), and kept with it; the house from Nominatim, at once. Data © OpenStreetMap contributors (ODbL).
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from datetime import date
from urllib.parse import urlencode

from . import area, nearby
from .net import OSM_UA, Fetcher
from .rules import on_street, street_key
from .util import street_of

log = logging.getLogger("homefind")
AVOID = 20    # points off for a flat on a stretch you avoid
MAYBE = 10    # ... maybe on it: only its street is known, or only the ad's text names the street
SIDE = 60     # metres either side of the street that count as on it: the corner houses
STEP = 20     # the stretch, as points this far apart
METRES = 300  # how far up and down the street from the house, when added
MOST = 3000   # ... at most; 0 is the whole street
NEAR = 4000   # a street's parts further than this from the house are a namesake elsewhere in Berlin
NOMINATIM = "https://nominatim.openstreetmap.org/search"
TRIES = (0, 60, 300)  # where the street runs: asked this many seconds after it's added, till Overpass answers


def entries(cfg: dict) -> list[dict]:
    return cfg.setdefault("avoid", [])


def load(cfg: dict) -> None:
    """The streets to avoid from ⚙ Settings into cfg["avoid"] (see config.load)."""
    saved = area._saved(cfg).get("avoid")
    cfg["avoid"] = [e for e in saved if _valid(e)] if isinstance(saved, list) else []


def _valid(e) -> bool:
    return (isinstance(e, dict) and isinstance(e.get("id"), str) and isinstance(e.get("street"), str)
            and all(isinstance(e.get(k), (int, float)) for k in ("lat", "lon", "metres"))
            and isinstance(e.get("lines", []), list))


_lock = threading.RLock()  # one change at a time: ⚙ Settings' and the background fetch's (see _fill)
_filling: set[str] = set()  # the ids whose street is being fetched


def _save(cfg: dict, avoid: list[dict]) -> None:
    saved = area._saved(cfg)
    saved["avoid"] = avoid
    area.write(cfg, saved)
    cfg["avoid"] = avoid  # in place for everything else running on this cfg: the score reads it each time


# ---- the stretch

def _dense(line: list[list[float]]) -> list[tuple[float, float]]:
    """A street's line as points STEP metres apart."""
    out = []
    for (lat0, lon0), (lat1, lon1) in zip(line, line[1:]):
        steps = max(1, round(nearby.distance((lat0, lon0), (lat1, lon1)) / STEP))
        out += [(lat0 + (lat1 - lat0) * k / steps, lon0 + (lon1 - lon0) * k / steps) for k in range(steps)]
    if line:
        out.append(tuple(line[-1]))
    return out


_stretches: dict = {}


def stretch(e: dict) -> list[tuple[float, float]]:
    """The points of the stretch avoided: along the street, within its `metres` of the house (straight
    line), or all of it with 0. Empty when where the street runs isn't known: then it's a circle."""
    k = (e["id"], e["lat"], e["lon"], e["metres"], len(e.get("lines", [])))
    if k not in _stretches:
        at = (e["lat"], e["lon"])
        _stretches[k] = [p for line in e.get("lines", []) for p in _dense(line)
                         if not e["metres"] or nearby.distance(at, p) <= e["metres"]]
    return _stretches[k]


def how_far(e: dict, at: tuple[float, float]) -> float:
    """Metres from `at` to the stretch."""
    points = stretch(e)
    if points:
        return min(nearby.distance(at, p) for p in points)
    return max(0.0, nearby.distance(at, (e["lat"], e["lon"])) - (e["metres"] or METRES))


def _named(listing, street: str) -> str | None:
    """How the flat is known to be on `street` without its house: "street" (its address names it), "text" (the ad's
    text does, its address hidden), else None."""
    if on_street(listing, [street]):
        return "street"
    if not street_of(listing.address) and re.search(rf"\b{re.escape(street_key(street))}\b",
                                                    street_key(f"{listing.title}\n{listing.description}")):
        return "text"
    return None


def check(cfg: dict, listing, at: tuple[float, float] | None) -> tuple[int, str, str] | None:
    """(points, label, chip) when the flat is on a stretch you avoid (see the top), else None. `at`: its
    house, if known (rating.spot)."""
    maybe = None
    for e in entries(cfg):
        what, why = f"{e['street']}{_span(e)}", f": {e['why']}" if e.get("why") else ""
        if at:
            if how_far(e, at) <= SIDE:
                return -AVOID, f"on {what}, which you avoid{why}", f"avoid: {e['street']}"
            continue
        named = _named(listing, e["street"])
        if named == "street" and not e["metres"]:
            return -AVOID, f"on {what}, which you avoid{why}", f"avoid: {e['street']}"
        if named and not maybe:
            how = "its address names the street, not the house" if named == "street" else "the ad's text names the street"
            maybe = (-MAYBE, f"maybe on {what}, which you avoid{why} ({how})", f"avoid? {e['street']}")
    return maybe


def _span(e: dict) -> str:
    """" (all of it)", " (300 m either side of no. 21)"."""
    if not e["metres"]:
        return " (all of it)"
    return f" ({e['metres']} m either side of no. {e['number']})" if e.get("number") else f" ({e['metres']} m either side)"


# ---- adding one, changing it

class Problem(Exception):
    """Something to tell whoever's adding the street: not found, the map service busy, ..."""


def _find(address: str, http: Fetcher) -> dict:
    """The house (or street) `address` names, in Berlin: {street, number, lat, lon}, as OpenStreetMap has it."""
    q = {"street": address, "city": "Berlin", "format": "jsonv2", "addressdetails": 1, "limit": 1, "countrycodes": "de"}
    found = http.json(f"{NOMINATIM}?{urlencode(q)}", ua=OSM_UA)
    if not found:
        raise Problem(f"OpenStreetMap doesn't know “{address}” in Berlin. Check the spelling, or leave the number out")
    item, a = found[0], found[0].get("address") or {}
    lat, lon = float(item["lat"]), float(item["lon"])
    street = a.get("road") or a.get("pedestrian") or a.get("footway")
    if not street or (a.get("city") or a.get("state")) != "Berlin":
        raise Problem(f"“{address}” isn't a street in Berlin, as far as OpenStreetMap knows")
    return {"street": street, "number": a.get("house_number") or "", "lat": round(lat, 6), "lon": round(lon, 6)}


def _lines(street: str, at: tuple[float, float], http: Fetcher) -> list[list[list[float]]]:
    """Where `street` runs near `at` (not its namesakes across town): its parts, as [[lat, lon], ...] each."""
    name = street.replace("\\", "\\\\").replace('"', '\\"')
    query = f'[out:json][timeout:40];\nway["highway"]["name"="{name}"](around:{NEAR},{at[0]},{at[1]}); out geom;'
    found = http.json(f"{nearby.API}?{urlencode({'data': query})}", ua=OSM_UA)
    lines = [[[round(g["lat"], 6), round(g["lon"], 6)] for g in e.get("geometry") or []] for e in found.get("elements", [])]
    return [line for line in lines if len(line) > 1]


def add(cfg: dict, address: str, why: str, http: Fetcher | None = None) -> dict:
    """Looks `address` up ("Musterstraße 12") and keeps it, METRES either side; where its street runs follows
    (see _fill). Raises Problem (for you), or what the fetch raises."""
    address = " ".join(address.split())[:120]
    if not re.search(r"[a-zäöüß]{3}", address, re.I):
        raise Problem("Type a street, and the house number if you know it: “Musterstraße 12”")
    house = _find(address, http or Fetcher(delay=1, timeout=30))
    with _lock:
        same = next((e for e in entries(cfg) if e["street"] == house["street"] and e.get("number") == house["number"]), None)
        if same:
            raise Problem(f"{house['street']} {house['number']} is on the list already: change it there".replace("  ", " "))
        e = {"id": secrets.token_hex(4), **house, "metres": METRES, "why": " ".join(why.split())[:200],
             "added": date.today().isoformat(), "lines": [], "pending": True}
        _save(cfg, [*entries(cfg), e])
    _start(cfg, e["id"])
    return e


def _start(cfg: dict, id: str) -> None:
    with _lock:
        if id in _filling:
            return
        _filling.add(id)
    threading.Thread(target=_fill, args=(cfg, id), name=f"avoid-{id}", daemon=True).start()


def _fill(cfg: dict, id: str, http: Fetcher | None = None, tries=None) -> None:
    """Where the street of the one with `id` runs, from Overpass, tried at each of `tries` (seconds after now);
    kept with it. If Overpass never answers, it's marked unmapped: a circle, with Try again in ⚙ Settings."""
    lines, start = None, time.monotonic()
    try:
        for wait in tries or TRIES:
            time.sleep(max(0.0, start + wait - time.monotonic()))
            e = next((e for e in entries(cfg) if e["id"] == id), None)
            if not e:
                return
            try:
                lines = _lines(e["street"], (e["lat"], e["lon"]), http or Fetcher(delay=1, timeout=180))
                break
            except Exception as ex:  # noqa: BLE001 - Overpass busy: again later
                log.warning("streets to avoid: where %s runs, not yet (%s)", e["street"], ex)
        with _lock:
            avoid = [dict(e) for e in entries(cfg)]
            e = next((e for e in avoid if e["id"] == id), None)
            if not e:
                return
            e.pop("pending", None)
            if lines:
                e["lines"] = lines
                e.pop("unmapped", None)
            else:
                e["unmapped"] = True
            _save(cfg, avoid)
        log.info("streets to avoid: %s %s", e["street"], f"runs in {len(lines)} parts" if lines else "unmapped: a circle")
    finally:
        with _lock:
            _filling.discard(id)


def refetch(cfg: dict, id: str) -> dict | None:
    """Try again: where the street runs, asked once more."""
    with _lock:
        avoid = [dict(e) for e in entries(cfg)]
        e = next((e for e in avoid if e["id"] == id), None)
        if not e:
            return None
        e.pop("unmapped", None)
        e["pending"] = True
        _save(cfg, avoid)
    _start(cfg, id)
    return e


def change(cfg: dict, id: str, edits: dict) -> dict | None:
    """Changes what can be changed from ⚙ Settings ({metres, why, lat, lon}, any of them); None if there's no such one.
    Raises Problem for a value that won't do."""
    with _lock:
        return _change(cfg, id, edits)


def _change(cfg: dict, id: str, edits: dict) -> dict | None:
    avoid = [dict(e) for e in entries(cfg)]
    e = next((e for e in avoid if e["id"] == id), None)
    if not e:
        return None
    if "metres" in edits:
        m = edits["metres"]
        if not isinstance(m, int) or isinstance(m, bool) or not 0 <= m <= MOST:
            raise Problem(f"metres: 0 (all of the street) to {MOST}")
        e["metres"] = m
    if "why" in edits:
        if not isinstance(edits["why"], str):
            raise Problem("why: text")
        e["why"] = " ".join(edits["why"].split())[:200]
    if "lat" in edits or "lon" in edits:
        lat, lon = edits.get("lat"), edits.get("lon")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, lon)):
            raise Problem("lat and lon: numbers")
        if nearby.distance((lat, lon), (e["lat"], e["lon"])) > NEAR:
            raise Problem("that's not on this street")
        e.update(lat=round(lat, 6), lon=round(lon, 6), number="")  # the middle moved: no longer at that house
    _save(cfg, avoid)
    return e


def remove(cfg: dict, id: str) -> bool:
    with _lock:
        avoid = entries(cfg)
        kept = [e for e in avoid if e["id"] != id]
        if len(kept) == len(avoid):
            return False
        _save(cfg, kept)
        return True


def view(cfg: dict) -> dict:
    """For ⚙ Settings: each street avoided, with where it runs (for its map), and SIDE. One whose street was still
    being fetched when homefind stopped gets fetched again."""
    for e in entries(cfg):
        if e.get("pending") and e["id"] not in _filling:
            _start(cfg, e["id"])
    return {"avoid": entries(cfg), "side": SIDE, "most": MOST}

