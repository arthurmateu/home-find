"""Kleinanzeigen (ex eBay Kleinanzeigen): many private landlords and Nachmieter
ads, and the most scams. Server-rendered HTML.

The listed price may be cold or warm, or a placeholder such as "1 €" with the
rent only in the text, so the detail page (Warmmiete, Nebenkosten, photos,
seller account age) is loaded for every candidate.
"""

from __future__ import annotations

import re

from ..models import Listing
from ..util import berlin_zip, num, text
from . import Source

BASE = "https://www.kleinanzeigen.de"


def _price(value) -> float | None:
    """A listed price, or None for a placeholder ("1 €"): the ad then states its rent elsewhere."""
    v = num(value)
    return v if v and v >= 100 else None


class Kleinanzeigen(Source):
    name = "kleinanzeigen"
    needs_enrich = True
    can_probe = True

    def search(self, seen):
        cap = int(self.fetch_cap)  # the listed price is usually the cold rent
        for loc in self.opts.get("locations", []):
            for page in range(1, self.opts.get("max_pages", 2) + 1):
                seite = f"seite:{page}/" if page > 1 else ""
                url = f"{BASE}/s-wohnung-mieten/{loc['slug']}/anzeige:angebote/preis::{cap}/{seite}c203l{loc['id']}"
                items = list(self._parse_list(self.http.get(url)))
                fresh = [l for l in items if not seen(l.key)]
                yield from items
                if not fresh or len(items) < 20:
                    break

    def _parse_list(self, page: str):
        for art in re.findall(r"<article\b.*?</article>", page, re.S):
            adid = re.search(r'data-adid="(\d+)"', art)
            href = re.search(r'data-href="([^"]+)"', art)
            if not (adid and href):
                continue
            h3 = re.search(r"<h3\b[^>]*>(.*?)</h3>", art, re.S)
            lines = text(art).split("\n")
            loc = next((x for x in lines if re.match(r"1[0-4]\d{3}\b", x)), "")
            facts = next((x for x in lines if "m²" in x or "Zi." in x), "")
            price = next((x for x in reversed(lines) if "€" in x), "")
            paras = [text(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", art, re.S)]
            size = re.search(r"([\d.,]+)\s*m²", facts)
            rooms = re.search(r"([\d.,]+)\s*Zi", facts)
            img = re.search(r'<img[^>]+src="(https://img\.kleinanzeigen\.de[^"]+)"', art)
            listing = Listing(
                source=self.name,
                id=adid.group(1),
                url=BASE + href.group(1),
                title=text(h3.group(1)) if h3 else "",
                size_sqm=num(size.group(1)) if size else None,
                rooms=num(rooms.group(1)) if rooms else None,
                zip_code=berlin_zip(loc),
                district=loc[5:].strip() or None,
                description=next((p for p in paras if len(p) > 25 and "€" not in p and "m²" not in p), ""),
                image_url=img.group(1) if img else None,
            )
            listing.signals["list_price"] = _price(price)
            if "VB" in price:
                listing.signals["negotiable"] = True
            if img:
                listing.signals["has_photo"] = True
            yield listing

    def enrich(self, listing: Listing) -> Listing:
        page = self.http.get(listing.url)
        attrs = {}  # "Warmmiete" -> "1.119 €"
        for m in re.finditer(r'<li class="addetailslist--detail">([^<]*)<span[^>]*>(.*?)</span>', page, re.S):
            attrs[text(m.group(1))] = text(m.group(2))

        def grab(element_id: str) -> str | None:
            m = re.search(rf'id="{element_id}"[^>]*>(.*?)</(?:p|h1|span|div)>', page, re.S)
            return text(m.group(1)) if m else None

        listing.title = grab("viewad-title") or listing.title
        listing.description = grab("viewad-description-text") or listing.description
        locality = grab("viewad-locality")
        if locality:
            # The street, when the seller gives it, is its own span before the locality: "Riehlstraße 8,"
            street = (grab("street-address") or "").replace("\xa0", " ").strip(" ,")
            listing.address = f"{street}, {locality}" if street else locality
            listing.zip_code = berlin_zip(locality) or listing.zip_code
        listed = _price(grab("viewad-price") or listing.signals.get("list_price"))

        listing.size_sqm = num(attrs.get("Wohnfläche")) or listing.size_sqm
        listing.rooms = num(attrs.get("Zimmer")) or listing.rooms
        warm = num(attrs.get("Warmmiete"))
        cold = num(attrs.get("Kaltmiete")) or listed
        extra, heating = num(attrs.get("Nebenkosten")), num(attrs.get("Heizkosten"))
        if warm is None and extra is not None and cold is not None:
            warm = cold + extra + (heating or 0)
        listing.warm_rent, listing.cold_rent = warm, cold
        if "nur tausch" in attrs.get("Tauschangebot", "").lower():
            listing.signals["swap_only"] = True
        floor = re.fullmatch(r"\s*(-?\d{1,2})\.?\s*", attrs.get("Etage") or "")  # "3", "0" = ground floor
        if floor:
            listing.signals["floor"] = int(floor.group(1))
        if attrs.get("Wohnungstyp"):  # Erdgeschosswohnung, Dachgeschosswohnung, Hochparterre, Souterrain, ...
            listing.signals["flat_type"] = attrs["Wohnungstyp"]

        # Gallery slides only: the page also shows other ads' thumbnails. Each
        # slide opens with JSON-LD repeating the whole description, which would
        # push the slide's own image past the window, so that goes first.
        ids = []
        gallery = re.sub(r'<script type="application/ld\+json">.*?</script>', "", page, flags=re.S)
        for slide in re.split(r'class="galleryimage-element(?=[\s"])', gallery)[1:]:
            m = re.search(r"prod-ads/images/(\w\w/[0-9a-f-]{36})", slide[:3000])
            if m and m.group(1) not in ids:
                ids.append(m.group(1))
        listing.images = [f"https://img.kleinanzeigen.de/api/v1/prod-ads/images/{i}?rule=$_59.AUTO" for i in ids]
        listing.photos = max(len(ids), 1 if listing.signals.get("has_photo") else 0)
        if "Privater Nutzer" in page:
            listing.private = True
        elif "Gewerblicher Nutzer" in page:
            listing.private = False
        listing.published = grab("viewad-extra-info") or listing.published  # posting date, dd.mm.yyyy
        tags = " ".join(text(t) for t in re.findall(r'<li class="checktag">(.*?)</li>', page, re.S)).lower()
        listing.signals["features"] = [label for word, label in
                                       (("balkon", "balcony"), ("einbauküche", "fitted kitchen"),
                                        ("aufzug", "lift"), ("garten", "garden")) if word in tags]
        since = re.search(r"Aktiv seit (\d{2}\.\d{2}\.\d{4})", page)
        if since:
            listing.signals["account_since"] = since.group(1)
        return listing

    def offline(self, listing: Listing) -> str | None:
        url, _ = self.http.fetch(listing.url)
        return None if listing.id in url else "deleted"  # a deleted ad redirects to its category's search
