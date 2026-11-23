"""berlinovo's own flat search (berlinovo.de/de/wohnungen): the state-owned landlord's
~140 flats, all in Berlin, cheap, mostly in Marzahn-Hellersdorf, Neukölln and Spandau.
Two in three are on inberlinwohnen too (Nov 2026: 91 of 136, every one in the area),
a few on ImmoScout24, the rest only here; and the site may well have them before
the portals do. Their Wohnungshelden form is linked from the ad page (apply.FORMS).

A Drupal search, 10 flats a page, sorted by when they're free, not by when they were
put up: a new one can be on any page, so every check goes through all of them (~14),
and that's how ads that were taken offline are found. The list has the warm rent,
rooms, address, floor, WBS and the house's coordinates; the ad's page has the size,
the cold rent, every photo and the text, and is loaded for flats that pass the
pre-check. Its id is berlinovo's (1814-2601-503), which is in inberlinwohnen's link
to the same ad (web._copies tells them apart by it).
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
SEARCH = f"{BASE}/de/wohnungen/suche"


def ad_url(ad: str) -> str:
    """The ad's page, as inberlinwohnen links to it."""
    return f"{BASE}/de/wohnung-id/{ad}"


class Berlinovo(Source):
    name = "berlinovo"
    needs_enrich = True  # the size is only on the ad's page

    def search(self, seen):
        keys, total = set(), None
        for page in range(self.opts.get("max_pages", 40)):
            body = self.http.get(SEARCH if page == 0 else f"{SEARCH}?page={page}")
            if total is None:
                total = _total(body)
            items = list(parse(body))
            keys.update(l.key for l in items)
            yield from items
            if not items or 'rel="next"' not in body:
                break
        # Paging moves under you when flats come and go, so it only counts if every one went past.
        self.complete = bool(keys) and total is not None and len(keys) >= total

    def enrich(self, listing: Listing) -> Listing:
        page = self.http.get(listing.url)
        facts = _facts(page)
        listing.size_sqm = num(facts.get("Wohnfläche")) or listing.size_sqm
        listing.cold_rent = num(facts.get("Kaltmiete")) or listing.cold_rent
        listing.warm_rent = num(facts.get("Warmmiete")) or listing.warm_rent
        fill_in(listing, page)  # every photo and the text: as for inberlinwohnen's ads on berlinovo's site
        return listing


def _total(page: str) -> int | None:
    """How many flats the search has: the sum of its region facet's counts (only "Berlin", Nov 2026)."""
    counts = re.findall(r'data-drupal-facet-item-id="wohungen-region-[^"]*"[^>]*data-drupal-facet-item-count="(\d+)"', page)
    return sum(map(int, counts)) if counts else None


def _field(art: str, name: str) -> str | None:
    """A teaser's field: its `content` attribute (the number, unformatted), else its text."""
    start = re.search(rf'<div[^>]*\bfield--name-field-{name}\b', art)
    m = start and re.compile(r'<div[^>]*class="[^"]*\bfield__item\b[^"]*"[^>]*>(.*?)</div>', re.S).search(art, start.start())
    if not m:
        return None
    value = re.search(r'content="([^"]*)"', m.group(0))
    return html.unescape(value.group(1)) if value else text(m.group(1)) or None


def _facts(page: str) -> dict[str, str]:
    """The ad page's "Objektinformationen": each label with the line after it (Wohnfläche: 32,60 m²)."""
    lines = text(page).split("\n")
    start = next((i for i, l in enumerate(lines) if l == "Objektinformationen"), len(lines))
    return {label: value for label, value in zip(lines[start:], lines[start + 1:])}


def parse(page: str):
    for art in re.findall(r'<article\b[^>]*node--type-apartment.*?</article>', page, re.S):
        ad = re.search(r'about="/(?:de/)?wohnung-id/([\w-]+)"', art)
        if not ad:
            continue
        title = re.search(r'field--name-title[^>]*>\s*<a[^>]*>(.*?)</a>', art, re.S)
        street = re.search(r'class="address-line1">(.*?)</span>', art, re.S)
        zip_code = re.search(r'class="postal-code">(\d{5})<', art)
        img = re.search(r'<img src="(/sites/default/files/styles/[^"]+)"', art)
        # Two WBS fields: an empty one by the photo, and the 0 or 1 by the flat type.
        wbs = re.findall(r'field--name-field-wbs[^>]*>(\d)<', art)
        listing = Listing(
            source="berlinovo",
            id=ad.group(1),
            url=ad_url(ad.group(1)),
            title=text(title.group(1)) if title else "Wohnung",
            warm_rent=num(_field(art, "total-rent")),
            rooms=num(_field(art, "rooms")),
            zip_code=berlin_zip(zip_code and zip_code.group(1)),
            address=text(street.group(1)) if street else None,
            wbs_required={"1": True, "0": False}.get(wbs[-1]) if wbs else None,
            landlord="berlinovo",
            image_url=BASE + html.unescape(img.group(1)) if img else None,
            trusted=True,
        )
        floor = _field(art, "floors")
        if floor and re.fullmatch(r"-?\d{1,2}", floor):  # 0 = ground floor
            listing.signals["floor"] = int(floor)
        kind = _field(art, "real-estate-category")  # Erdgeschoss, Etagenwohnung, Dachgeschoss, ...
        if kind and kind != "Etagenwohnung":
            listing.signals["flat_type"] = kind
        geo = re.search(r'field--name-field-location-geofield[^>]*>(\{.*?\})<', art)
        if geo:
            try:
                lon, lat = json.loads(html.unescape(geo.group(1)))["coordinates"]
                listing.signals["geo"] = [lat, lon]  # the house's: rating.spot measures from it
            except (ValueError, KeyError, TypeError):
                pass
        yield listing
