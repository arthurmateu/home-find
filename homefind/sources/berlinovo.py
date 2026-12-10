"""berlinovo's own flat search (berlinovo.de/de/wohnen/mieter/wohnungssuche): the state-owned landlord's
~130 flats, all in Berlin, cheap, mostly in Marzahn-Hellersdorf, Neukölln and Spandau.
Two in three are on inberlinwohnen too (Nov 2026: 91 of 136, every one in the area),
a few on ImmoScout24, the rest only here; and the site may well have them before
the portals do. Their Wohnungshelden form is linked from the ad page (apply.FORMS).

Since Dec 2026 the search page fills itself in from a JSON list of every flat (FEED), so one
request has them all: the warm rent, size, rooms, floor, address, WBS and the house's
coordinates. Every check sees every ad, and that's how ads that were taken offline are found.
(The old search, /de/wohnungen/suche, now sends you to the tenants' page, which shows one flat.)
The ad's page has the cold rent, the kind of flat (Erdgeschoss, Dachgeschoss, ...), every
photo and the text, and is loaded for flats that pass the pre-check. Its id is berlinovo's
(1814-2601-503), which is in inberlinwohnen's link to the same ad (web._copies tells them
apart by it).
"""

from __future__ import annotations

import html
import json
import re

from ..models import Listing
from ..util import berlin_zip, num, text
from . import Source
from .inberlinwohnen import fill_in

BASE = "https://www.berlinovo.de"
FEED = f"{BASE}/de/json/apartments"  # what the search page shows (its searchwrapper's data-json, on this host)


def ad_url(ad: str) -> str:
    """The ad's page, as inberlinwohnen links to it."""
    return f"{BASE}/de/wohnung-id/{ad}"


class Berlinovo(Source):
    name = "berlinovo"
    needs_enrich = True  # the cold rent, the photos and the text are only on the ad's page

    def search(self, seen):
        flats = json.loads(self.http.get(FEED, headers={"Accept": "application/json"}))
        if isinstance(flats, dict):
            flats = flats.get("items") or []
        listings = [listing for listing in map(parse_flat, flats) if listing]
        # Every flat, unless one of them couldn't be read: then its stored ad mustn't count as gone.
        self.complete = bool(listings) and len(listings) == len(flats)
        yield from listings

    def enrich(self, listing: Listing) -> Listing:
        page = self.http.get(listing.url)
        facts = _facts(page)
        listing.size_sqm = num(facts.get("Wohnfläche")) or listing.size_sqm
        listing.cold_rent = num(facts.get("Kaltmiete")) or listing.cold_rent
        listing.warm_rent = num(facts.get("Warmmiete")) or listing.warm_rent
        kind = facts.get("Immobilien-Kategorie")  # Erdgeschoss, Etagenwohnung, Dachgeschoss, ...
        if kind and kind != "Etagenwohnung":
            listing.signals["flat_type"] = kind
        fill_in(listing, page)  # every photo and the text: as for inberlinwohnen's ads on berlinovo's site
        return listing


def _facts(page: str) -> dict[str, str]:
    """The ad page's "Objektinformationen": each label with the line after it (Wohnfläche: 32,60 m²)."""
    lines = text(page).split("\n")
    start = next((i for i, l in enumerate(lines) if l == "Objektinformationen"), len(lines))
    return {label: value for label, value in zip(lines[start:], lines[start + 1:])}


def parse_flat(flat: dict) -> Listing | None:
    """One of FEED's flats: {"url": "/wohnung-id/3023-2114-12", "basic_total_rent": "1087.06",
    "location_address": "Musterstraße 12\\n12345 Berlin\\nDeutschland", "location_geofield": "POINT (lon lat)", ...}."""
    if not isinstance(flat, dict):
        return None
    ad = re.search(r"wohnung-id/([\w-]+)", str(flat.get("url") or ""))
    if not ad:
        return None
    lines = [l.strip() for l in str(flat.get("location_address") or "").split("\n") if l.strip()]
    zip_code = next((m.group(1) for l in lines[1:] if (m := re.match(r"(\d{5})\b", l))), None)
    image = str(flat.get("images") or "").strip()
    listing = Listing(
        source="berlinovo",
        id=ad.group(1),
        url=ad_url(ad.group(1)),
        title=text(str(flat.get("title") or "")) or "Wohnung",
        warm_rent=num(flat.get("basic_total_rent")),
        size_sqm=num(flat.get("basic_net_area")),
        rooms=num(flat.get("basic_rooms")),
        zip_code=berlin_zip(zip_code),
        address=lines[0] if lines else None,
        wbs_required={"1": True, "0": False}.get(str(flat.get("tag_wbs"))),
        landlord="berlinovo",
        image_url=BASE + html.unescape(image) if image.startswith("/") else image or None,
        trusted=True,
    )
    floor = str(flat.get("basic_floors") or "")
    if re.fullmatch(r"-?\d{1,2}", floor):  # 0 = ground floor
        listing.signals["floor"] = int(floor)
    geo = re.match(r"\s*POINT\s*\(\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\)", str(flat.get("location_geofield") or ""))
    if geo:
        listing.signals["geo"] = [float(geo.group(2)), float(geo.group(1))]  # the house's: rating.spot measures from it
    return listing
