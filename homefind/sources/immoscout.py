"""ImmoScout24, via the endpoints its mobile app uses.

The website is behind a bot wall, but api.mobile.immobilienscout24.de answers
plain requests. Swap offers are excluded server-side; in Charlottenburg under
1000 € warm they are ~85% of all results.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from ..models import Listing
from ..util import berlin_zip, num, street_of
from . import Source

API = "https://api.mobile.immobilienscout24.de"
APP_UA = "ImmoScout_27.12_26.2_._"
HEADERS = {"Accept": "application/json"}


def documents(d: dict) -> list[dict]:
    """The PDFs an ad links to, under "Weitere Dokumente": a floor plan of the whole flat, the energy certificate, ..."""
    return [{"label": ref.get("label") or "", "url": ref["url"]}
            for sec in d.get("sections", []) if sec.get("type") == "REFERENCE_LIST"
            for ref in sec.get("references", []) if ref.get("type") == "PDF" and ref.get("url")]


def attributes(d: dict) -> dict[str, str]:
    """The ad's facts, label -> text ("Gesamtmiete" -> "1.300 €"); a ticked box is "ja"."""
    return {at.get("label", "").rstrip(":").strip(): at.get("text") or ("ja" if at.get("type") == "CHECK" else "")
            for sec in d.get("sections", []) if sec.get("type") == "ATTRIBUTE_LIST" for at in sec.get("attributes", [])}


def agent_rating(d: dict) -> dict | None:
    """What tenants rate the company letting the flat, on ImmoScout24: {"stars": 4.3, "reviews": 1258}; {} when
    it doesn't publish its ratings (the ad's \"Ratings not published\"); None when the ad doesn't say."""
    for c in [d.get("contact") or {}, *(s for s in d.get("sections", []) if s.get("type") == "CONTACT")]:
        agent = (c.get("contactData") or {}).get("agent")
        if isinstance(agent, dict) and isinstance(agent.get("rating"), dict):
            r = agent["rating"]
            return {"stars": float(r["value"]), "reviews": int(r.get("numberOfStars") or 0)} if r.get("value") else {}
    return None


def _rated(listing: Listing, d: dict) -> None:
    """The company's rating into the listing's signals (see agent_rating); private landlords have none."""
    r = agent_rating(d)
    if r is not None and not listing.private:
        listing.signals["agent_rating"] = r
    else:
        listing.signals.pop("agent_rating", None)


def total_rent(a: dict, attrs: dict, cold: float | None) -> float | None:
    """The Gesamtmiete: the Kaltmiete plus the Nebenkosten and heating the ad lists. The app's API leaves
    obj_totalRent out of some ads that show one under Kosten (13 of 352 by Nov 2026, whose warm rent was
    then estimated), so it's read from there, or else added up from the Nebenkosten and Heizkosten."""
    total = num(a.get("obj_totalRent")) or num(attrs.get("Gesamtmiete"))
    if total is None and cold is not None:
        extra = num(a.get("obj_serviceCharge")) or num(attrs.get("Nebenkosten"))
        heating_in = (attrs.get("Heizkosten in Nebenkosten enthalten") or "").strip().lower() == "ja"
        heating = None if heating_in else (num(a.get("obj_heatingCosts")) or num(attrs.get("Heizkosten")))
        if extra is not None or heating is not None:
            total = cold + (extra or 0) + (heating or 0)
    return total


class ImmoScout(Source):
    name = "immoscout"
    needs_enrich = True
    can_probe = True

    def search(self, seen):
        s = self.cfg["search"]
        geocodes = ",".join(self.opts.get("geocodes", []))
        if geocodes:
            for page in range(1, self.opts.get("max_pages", 3) + 1):
                params = {
                    "searchType": "region",
                    "geocodes": geocodes,
                    "realestatetype": "apartmentrent",
                    "price": f"-{self.fetch_cap:.1f}",
                    "pricetype": "calculatedtotalrent",  # warm
                    "livingspace": f"{float(s['min_size_sqm']):.1f}-",
                    # No rooms filter: rules.py sorts them by rooms (min_rooms, wanted_rooms).
                    "exclusioncriteria": "swapflat",
                    "sorting": "-firstactivation",
                    "pagenumber": page,
                }
                data = self.http.json(f"{API}/search/list?{urlencode(params)}", method="POST",
                                      data={"supportedResultListType": [], "userData": {}},
                                      ua=APP_UA, headers=HEADERS)
                items = [self._item(r["item"]) for r in data.get("resultListItems", [])
                         if r.get("type") == "EXPOSE_RESULT"]
                fresh = [l for l in items if not seen(l.key)]
                yield from items
                if not fresh or page >= (data.get("numberOfPages") or 1):
                    break

    def _item(self, it: dict) -> Listing:
        attrs = [a.get("value", "") for a in it.get("attributes", [])]
        line = (it.get("address") or {}).get("line", "")
        district = re.sub(r"\s*\(.*?\)", "", line.rsplit(",", 1)[-1]).strip() if "," in line else None
        listing = Listing(
            source=self.name,
            id=str(it["id"]),
            url=f"https://www.immobilienscout24.de/en/expose/{it['id']}",  # the English page, which the Firefox helper fills in too
            title=it.get("title", ""),
            cold_rent=next((num(a) for a in attrs if "€" in a), None),  # the list shows cold rent
            size_sqm=next((num(a) for a in attrs if "m²" in a), None),
            rooms=next((num(a) for a in attrs if "Zi" in a), None),
            zip_code=berlin_zip(line),
            district=district,
            address=line,
            private=it.get("isPrivate"),
            published=it.get("published"),
            image_url=(it.get("titlePicture") or {}).get("full"),
        )
        paywall = it.get("paywallListing") or {}
        if paywall.get("active"):
            listing.signals["is24_plus_until"] = (paywall.get("earlyAccessExpiresAt") or "")[:10] or "soon"
        return listing

    def enrich(self, listing: Listing) -> Listing:
        d = self.http.json(f"{API}/expose/{listing.id}", ua=APP_UA, headers=HEADERS)
        a = d.get("adTargetingParameters") or {}
        attrs = attributes(d)
        listing.cold_rent = num(a.get("obj_baseRent")) or listing.cold_rent
        listing.warm_rent = total_rent(a, attrs, listing.cold_rent) or listing.warm_rent
        listing.size_sqm = num(a.get("obj_livingSpace")) or listing.size_sqm
        listing.rooms = num(a.get("obj_noRooms")) or listing.rooms
        listing.zip_code = a.get("obj_zipCode") or listing.zip_code
        if a.get("geo_ot"):
            listing.district = a["geo_ot"].replace("_", "-").title()
        if "obj_picturecount" in a:
            listing.photos = int(num(a["obj_picturecount"]) or 0)
        if "obj_privateOffer" in a:
            listing.private = a["obj_privateOffer"] == "true"
        listing.signals["features"] = [label for key, label in
                                       (("obj_balcony", "balcony"), ("obj_hasKitchen", "fitted kitchen"),
                                        ("obj_lift", "lift"), ("obj_garden", "garden")) if a.get(key) == "y"]
        for key, signal in (("obj_floor", "floor"), ("obj_numberOfFloors", "floors")):  # "0" = ground floor
            if re.fullmatch(r"-?\d{1,2}", a.get(key) or ""):
                listing.signals[signal] = int(a[key])
        if a.get("obj_typeOfFlat") not in (None, "", "no_information", "other", "apartment"):
            listing.signals["flat_type"] = a["obj_typeOfFlat"]  # ground_floor, roof_storey, half_basement, ...

        texts = []
        for sec in d.get("sections", []):
            kind = sec.get("type")
            if kind == "MEDIA":
                listing.images = [m["fullImageUrl"] for m in sec.get("media", [])
                                  if m.get("type") == "PICTURE" and m.get("fullImageUrl")]
            elif kind == "TEXT_AREA":
                texts.append(f"{sec.get('title', '')}: {sec.get('text', '')}")
            elif kind == "AGENTS_INFO":
                listing.landlord = sec.get("company") or sec.get("name") or listing.landlord
                if sec.get("verifiedBy"):
                    listing.signals["verified_landlord"] = True
            elif kind == "MAP":
                addr = ", ".join(x for x in (sec.get("addressLine1"), sec.get("addressLine2")) if x)
                listing.address = addr or listing.address
                pin = sec.get("location") or {}
                if pin.get("lat") and re.search(r"\d", street_of(addr) or ""):  # the house's, not the postcode's middle
                    listing.signals["geo"] = [pin["lat"], pin["lng"]]
        listing.description = "\n".join(texts)
        listing.documents = documents(d)
        _rated(listing, d)
        # "Heizkosten in Nebenkosten enthalten: Nein" and no Heizkosten given: the Gesamtmiete has no heating
        # in it, and nothing says how much it is (rules._evaluate adds an estimate)
        heating_apart = (attrs.get("Heizkosten in Nebenkosten enthalten") or "").strip().lower() == "nein"
        if heating_apart and not num(a.get("obj_heatingCosts")) and not num(attrs.get("Heizkosten")):
            listing.signals["heating_left_out"] = True
        else:
            listing.signals.pop("heating_left_out", None)
        wbs = next((v for k, v in attrs.items() if "WBS" in k or "Wohnberechtigungsschein" in k), None)
        if wbs is not None:
            listing.wbs_required = wbs.strip().lower() in ("ja", "erforderlich")
        return listing

    def offline(self, listing: Listing) -> str | None:
        d = self.http.json(f"{API}/expose/{listing.id}", ua=APP_UA, headers=HEADERS)  # 404 once deleted
        # The report link says "publicationState=live" on ads that are up.
        state = re.search(r"publicationState=(\w+)", (d.get("header") or {}).get("fraudReportUrl") or "")
        if state and state.group(1).lower() != "live":
            return "deactivated"
        listing.documents = documents(d) or listing.documents  # ads stored before these were kept get them now
        _rated(listing, d)  # ... and their company's rating
        if listing.warm_rent is None:  # and ones stored before total_rent read the Kosten section, the Gesamtmiete
            listing.warm_rent = total_rent(d.get("adTargetingParameters") or {}, attributes(d), listing.cold_rent)
        return None
