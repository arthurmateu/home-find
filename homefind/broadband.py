"""The best internet at a flat, for a chip on its card (see note).

From Check24's internet comparison when the house number is known: every provider at that
address, by line (fibre, cable or DSL), with speed and price. That's internet.check24.de's own
API, the one its comparison page uses: unofficial, and its terms don't allow automated use, so
it's kept to a few requests a minute. It gets the flat's address, nothing else.

Otherwise (no house number, or an address Check24 doesn't know), from the Bundesnetzagentur's
Breitbandatlas: how many homes in each 100 m block can get fibre, and 1000 Mbit/s by any line.
No providers or prices, and it's updated twice a year, so it's a year or so behind on new fibre.
Its map service (WMS) draws the blocks as SVG shapes, each in its class's colour; asked for the
block the house is in, or with only the street or postcode known, for those around it. It gets
coordinates.

Kept in the database (table `broadband`), each address or spot asked once. While the web UI
runs, the map thread (geo.start) asks about a few flats a round, after placing them; `--geocode`
asks about all of them at once.
"""

from __future__ import annotations

import re
import urllib.error
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

from . import nearby
from .net import OSM_UA
from .util import city_of, street_of

CHECK24 = "https://internet.check24.de/api"
ATLAS = "https://breitbandatlas-wms.gigabit-grundbuch.online/WMS/Breitbandatlas"
GIGABIT = 1000      # Mbit/s: fibre this fast is a Pro; cable this fast only a warning
PER_ROUND = 3       # flats asked about per round of the map thread (Check24: 3-4 requests each)
CHECK_TRIES = 10    # Check24 checks an address it hasn't seen in a few seconds: asked up to this often
AREA_M, AREA_MAX_M = 300, 1500  # with only the street or postcode known: the blocks this far round it
LINES = {"fiberglass": "fibre", "cable": "cable", "dsl": "DSL"}  # Check24's connectionType; LTE and such aren't a line
# The atlas's layers for homes (not businesses), found by their titles; the names behind them change
# with the service's updates. Each block's colour is the share of its homes that can get it, at least.
TITLES = {"fibre": "Festnetz, 100m Gitter, Glasfaser (FTTB/H) ≥ 1000 Mbit/s",
          "giga": "Festnetz, 100m Gitter, Privathaushalte ≥ 1000 Mbit/s"}
SHARES = {"#336F91": 95, "#66B3B9": 75, "#CCE6E8": 50, "#FCE4B1": 10, "#FEF9D8": 0}
SHARE_TEXT = {95: "over 95 %", 75: "75–95 %", 50: "50–75 %", 10: "10–50 %", 0: "under 10 %"}


def address(listing) -> tuple[str, str, str] | None:
    """(postcode, street, house number) when the ad gives all three: "Kantstr. 7-9" -> ("...", "Kantstr.", "7")."""
    m = re.match(r"(.+?)\s*(\d+\s*[a-zA-Z]?)(?:\s*[-–/]\s*\d+\s*[a-zA-Z]?)?$", street_of(listing.address) or "")
    if not (m and listing.zip_code and re.search(r"[a-zäöüß]{3}", m.group(1), re.I)):
        return None
    return listing.zip_code, m.group(1).strip(" ,"), m.group(2).replace(" ", "")


def check24_key(at: tuple[str, str, str]) -> str:
    return "check24:" + "|".join(at).lower()


def atlas_key(lat: float, lon: float, metres: int) -> str:
    """A spot's key: to about 10 m, and how far round it (0: the block it's in)."""
    return f"atlas:{lat:.4f},{lon:.4f},{metres}"


def area(listing, place: dict | None, house: tuple[float, float] | None) -> tuple[float, float, int] | None:
    """Where to look in the atlas: (lat, lon, metres round it), 0 for the house's own block; with only the
    street or postcode known, the blocks round it. None if the flat isn't placed yet."""
    if house:
        return house[0], house[1], 0
    if not place:
        return None
    metres = AREA_M if place["precision"] != "area" else min(AREA_MAX_M, max(AREA_M, round(place.get("radius") or 0)))
    return place["lat"], place["lon"], metres


def keys(listing, place: dict | None, house: tuple[float, float] | None, known: dict) -> list[str]:
    """What the card needs, in order: Check24's answer for the address, and the atlas when there's
    no address, or Check24 didn't know it (`known`: Store.broadband)."""
    at = address(listing)
    out = [check24_key(at)] if at else []
    if not at or out[0] in known and known[out[0]] is None:
        spot = area(listing, place, house)
        if spot:
            out.append(atlas_key(*spot))
    return out


# ---- Check24

def _mbit(label: str) -> int | None:
    m = re.match(r"\s*([\d.]+)\s*([MG])Bit", label or "", re.I)
    return round(float(m.group(1)) * (1000 if m.group(2).upper() == "G" else 1)) if m else None


def _euros(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d{3})*,\d{2})\s*€", text or "")
    return float(m.group(1).replace(".", "").replace(",", ".")) if m else None


def _tariff(t: dict) -> dict | None:
    """One of Check24's tariffs, if it's a fixed line: {provider, name, line, mbit, month, later, months}.
    `month`: € a month on average over the contract, with its offers; `later`: € a month after it."""
    line, mbit = LINES.get(t.get("connectionType")), _mbit(t.get("speedLabel"))
    price = t.get("price") or {}
    if not line or not mbit or price.get("priceCents") is None or t.get("isRegional") and not t.get("isBookable"):
        return None  # "regional", not to be booked there: a small provider's offer for the area, not checked at the address
    return {"provider": t.get("providerName") or "", "name": " ".join((t.get("name") or "").split()), "line": line,
            "mbit": mbit, "month": price["priceCents"] / 100, "later": _euros((price.get("averagePerMonth") or {}).get("value")),
            "months": t.get("contractPeriod")}


def _best(tariffs: list[dict]) -> dict | None:
    """The fastest, fibre first at the same speed, then the cheapest."""
    return min(tariffs, key=lambda t: (-t["mbit"], t["line"] != "fibre", t["month"]), default=None)


def offers(http, at: tuple[str, str, str]) -> dict | None:
    """What Check24 has at the address: {"fibre": the best fibre tariff or None, "best": the best on
    any line or None}. None when it doesn't know the address. Raises what the fetch raises."""
    zip_code, street, number = at
    found = http.json(f"{CHECK24}/street-suggestions?{urlencode({'zip': zip_code, 'cityLong': city_of(zip_code), 'query': street})}")
    street = next((s.get("street") for s in found or [] if s.get("zip") == zip_code), None)  # its spelling: "...str."
    if not street:
        return None
    where = {"zip": zip_code, "city": city_of(zip_code), "street": street, "streetNumber": number}
    for _ in range(CHECK_TRIES):
        status = http.json(f"{CHECK24}/availability-check?{urlencode(where)}").get("status")
        if status == "completed":
            break
        if status == "unprocessable":  # an address it doesn't know; its tariffs would be anyone's
            return None
    else:  # still not done: as good as not known
        return None

    def ask(**also) -> tuple[list[dict], dict]:
        q = {**where, "tariffType": "internet", "customerType": "new", "sort": "speed", "page": 1, "limit": 40,
             "speed": 0, "speedDown": "all", "contractPeriod": "all", "connectionType": "", "providers": "",
             "options": "", "router": "false", "young": "false", "isLoggedIn": "false", "usePoints": "false",
             "waitForAC": "true", **also}
        found = http.json(f"{CHECK24}/vergleich?{urlencode(q)}")
        return [t for t in map(_tariff, found.get("tariffs") or []) if t], found.get("filters") or {}

    tariffs, filters = ask()
    fibre = [t for t in tariffs if t["line"] == "fibre"]
    if not fibre and any(f.get("id") == "FIBERGLASS" for f in filters.get("connectionTypes") or []):
        fibre = [t for t in ask(connectionType="fiberglass")[0] if t["line"] == "fibre"]  # slower than 40 others
    return {"fibre": _best(fibre), "best": _best(tariffs + fibre)}


# ---- the Breitbandatlas

_layers: dict[str, str] = {}


def _layer_names(http) -> dict[str, str]:
    """TITLES' layers' names, among the ones for homes ("Privathaushalte"), from the service's capabilities."""
    if not _layers:
        caps = ET.fromstring(http.request(f"{ATLAS}?service=WMS&request=GetCapabilities", ua=OSM_UA).encode())
        ns = "{http://www.opengis.net/wms}"

        def walk(layer, homes: bool) -> None:
            title = (layer.findtext(f"{ns}Title") or "").strip()
            homes = homes or title == "Privathaushalte"
            for what, wanted in TITLES.items():
                if homes and title == wanted and layer.findtext(f"{ns}Name"):
                    _layers.setdefault(what, layer.findtext(f"{ns}Name"))
            for child in layer.findall(f"{ns}Layer"):
                walk(child, homes)

        for top in caps.iter(f"{ns}Capability"):
            for layer in top.findall(f"{ns}Layer"):
                walk(layer, False)
        if set(_layers) != set(TITLES):
            missing = set(TITLES) - set(_layers)
            _layers.clear()
            raise ValueError(f"the Breitbandatlas has no layer titled {', '.join(TITLES[m] for m in missing)} any more")
    return dict(_layers)


def blocks(http, lat: float, lon: float, metres: int) -> dict:
    """The atlas's 100 m blocks with homes in them at (lat, lon), or within `metres` of it:
    {"fibre": {share: blocks}, "giga": {share: blocks}}, share being the least share of their homes
    that can get it (SHARES). Raises what the fetch raises, and ValueError when the map looks different."""
    names = _layer_names(http)
    half = max(metres, 1) / nearby.M_PER_DEG  # 1 m: the block the spot is in
    box = f"{lat - half},{lon - half / nearby.LON_SCALE},{lat + half},{lon + half / nearby.LON_SCALE}"
    out = {}
    for what, name in names.items():
        q = {"service": "WMS", "version": "1.3.0", "request": "GetMap", "layers": name, "styles": "", "crs": "EPSG:4326",
             "bbox": box, "width": 400, "height": 400, "format": "image/svg+xml"}
        try:
            svg = http.request(f"{ATLAS}?{urlencode(q)}", ua=OSM_UA)
        except urllib.error.HTTPError:
            _layers.clear()  # renamed, maybe: look them up again next time
            raise
        if "<svg" not in svg:
            _layers.clear()
            raise ValueError(f"the Breitbandatlas answered with no map: {svg[:200]!r}")
        found: dict[int, int] = {}
        for colour in re.findall(r'<path\b[^>]*\bfill="(#[0-9A-Fa-f]{6})"', svg):  # a block cut by the edge has a
            share = SHARES.get(colour.upper())                                       # second path, fill="none"
            if share is not None:
                found[share] = found.get(share, 0) + 1
        out[what] = found
    return out


# ---- on the card

def _counts(found: dict) -> dict[int, int]:
    return {int(share): n for share, n in found.items()}  # the database has them as JSON, so "95"


def _share(found: dict, at_least: int = 50) -> float | None:
    """The part of the blocks where at least `at_least` % of homes can get it; None with no blocks."""
    total = sum(found.values())
    return sum(n for share, n in _counts(found).items() if share >= at_least) / total if total else None


def _price(t: dict) -> str:
    later = f"{t['later']:.2f} € a month, " if t["later"] else ""
    return (f"{later}{t['month']:.2f} € on average over {'the first ' * bool(later)}{t['months'] or '?'} months"
            f"{' with its offers' * bool(later)}")


def _tariff_text(t: dict) -> str:
    return f"{t['provider']} {t['name']} ({t['line']} {t['mbit']} Mbit/s): {_price(t)}"


def note(listing, place: dict | None, house: tuple[float, float] | None, known: dict) -> tuple[str, str, str, str] | None:
    """The chip for the flat's best internet: (chip, full text, row, pill). Under Pros ("pro") for fibre
    at GIGABIT or more; under Cons ("con") for no fibre and nothing that fast; no fibre but cable at
    GIGABIT only a warning, in orange ("warn") under Info; slower fibre under Info. From the atlas (no
    provider, no price), it's marked "~". None until it's been looked up (`known`: Store.broadband)."""
    asked = [known[k] for k in keys(listing, place, house, known) if k in known]
    if asked and asked[0] and "best" in asked[0]:
        fibre, best = asked[0]["fibre"], asked[0]["best"]
        if fibre:
            full = f"Fibre: {_tariff_text(fibre)}"
            if best["mbit"] > fibre["mbit"]:
                full += f". Faster by {best['line']}: {_tariff_text(best)}"
        elif best:
            full = f"No fibre. The fastest: {_tariff_text(best)}"
        else:
            full = "No internet by fibre, cable or DSL at this address"
        full += " (Check24, for the address)"
        if fibre and fibre["mbit"] >= GIGABIT:
            return f"fibre {fibre['mbit']} Mbit/s", full, "pro", ""
        if fibre:
            return f"fibre {fibre['mbit']} Mbit/s", full, "", ""
        if best and best["mbit"] >= GIGABIT:
            return f"no fibre: {best['line']} {best['mbit']} Mbit/s", full, "", "warn"
        return (f"no fibre: {best['line']} {best['mbit']} Mbit/s" if best else "no fixed-line internet"), full, "con", ""
    found = next((a for a in asked if a and "fibre" in a and "best" not in a), None)
    fibre, giga = (_share(found["fibre"]), _share(found["giga"])) if found else (None, None)
    if fibre is None or giga is None:
        return None
    spot = area(listing, place, house)
    if spot and spot[2] == 0:
        def top(f: dict) -> str:  # the block the house is in (or the likelier of two, on the edge)
            return SHARE_TEXT[max(_counts(f).items(), key=lambda kv: kv[1])[0]]

        full = (f"In this 100 m block, {top(found['fibre'])} of homes can get fibre at 1000 Mbit/s or more, and "
                f"{top(found['giga'])} 1000 Mbit/s by any line. Check24 didn't know the address, so there's no provider or price")
    else:
        what = "street" if place and place["precision"] == "street" else "area"
        full = (f"Only the {what} is known: in {fibre:.0%} of the 100 m blocks around it, most homes can get fibre at "
                f"1000 Mbit/s or more, and in {giga:.0%} 1000 Mbit/s by any line. No provider or price without the house number")
    full += " (the Bundesnetzagentur's Breitbandatlas, a year or so behind on new fibre)"
    if fibre >= 0.5:
        return "~fibre 1000 Mbit/s", full, "pro", ""
    if giga >= 0.5:
        return "~no fibre: cable 1000 Mbit/s", full, "", "warn"
    return "~no fibre, under 1000 Mbit/s", full, "con", ""


def fill(rows_places: list, store, http, known: dict | None = None, limit: int | None = None) -> int:
    """Asks about the flats not looked up yet, the first ones first: [(listing, place, house)], house
    being rating.spot. At most `limit` flats; returns how many lookups it made. An address Check24
    turns down (HTTP 4xx/5xx after retries) counts as one it doesn't know. Raises what the fetch
    raises otherwise (Blocked when a site turns us away)."""
    known = store.broadband() if known is None else known
    asked = flats = 0
    for listing, place, house in rows_places:
        todo = [k for k in keys(listing, place, house, known) if k not in known]
        if not todo:
            continue
        if limit is not None and flats >= limit:
            break
        flats += 1
        for k in todo:
            if k.startswith("check24:"):
                try:
                    known[k] = offers(http, address(listing))
                except urllib.error.HTTPError:
                    known[k] = None
            else:
                lat, lon, metres = (float(x) for x in k.split(":", 1)[1].split(","))
                known[k] = blocks(http, lat, lon, int(metres))
            store.save_broadband(k, known[k])
            asked += 1
            # Check24 not knowing the address puts the atlas on the list, and the loop gets to it
            todo += [k2 for k2 in keys(listing, place, house, known) if k2 not in known and k2 not in todo]
    return asked

