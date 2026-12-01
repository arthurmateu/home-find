"""A score for which listing to look at first: 0-100 for the basics, and the
bonuses (floor, quiet side, [bonus] places, what's nearby) can take it past 100.

Computed whenever it's shown (freshness changes by the hour). Hard rejections
(swap, WBS, ...) don't lower the score: those flats aren't shown, except ones
you applied to before they'd be rejected.

Points:  value (warm €/m²) 35 · fits the budget 15 (negative when over; streets in
         street_max_warm_rent have their own budget, and their €/m² count for less to match) ·
         a good deal, well below what a flat this size goes for (going_rate), up to 10, under Pros from 25 % below ·
         size 20 + rooms 10 (2+; 1.5 gets 4) ·
         freshness 10 · photos / trusted landlord / description 10 ·
         features (balcony 5, kitchen, ...) up to 10 · not on the ground floor 3 ·
         quiet side (Hinterhaus, Seitenflügel, facing the courtyard) 2 ·
         where it is ([bonus] in config.toml): the old area 5 · a street you like 4 ·
         U/S-Bahn within 5 min on foot 4 · bus/tram stop within 2 min 2 ·
         supermarket within 5 min 10 · park or water within 5 min 3 (nearby.py) ·
         minus a motorway within 100 m 20, 200 m 10, 300 m 5 · on a street you avoid 20, maybe on it 10 (avoid.py) ·
         near a place you go daily (one with `city` only for flats in that city): its `points` (9 if not set) up to 15 min door to door, on foot or by
         public transport, whichever is quicker, down to none from 40 min ([bonus] daily, in config.local.toml;
         none for one with score = false; one with boost = true also takes a flat in the orange
         a tier up within 20 min, see boost),
         minus: scam signs (8 per point), Ablöse, estimated rent, no fitted kitchen 5, semi-basement,
         a rent that goes up by itself every year 3 (Staffelmiete, Indexmiete, "+2,5 % jährlich"),
         what the ad leaves out (sparse): a private landlord 3, not verified 3, no house number 4, 2-5 photos 3,
         round figures 2; the company's ImmoScout24 ratings hidden 3, under 3 stars 5 (plus 2 for 4+ from 20 reviews).
IS24 Plus-only listings aren't marked down: you're a Plus member.
Notes, worth no points: too residential (see residential), Altbau.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import NamedTuple

from . import area, avoid, broadband, nearby, transit
from .models import Listing
from .rules import ABLOESE, Verdict, on_street, street_budget
from .util import parse_published, street_of

FEATURES = [  # (points, label, pattern); "kein Balkon" / "ohne EBK" don't count
    (5, "balcony", r"balkon|loggia|terrasse"),
    (2, "fitted kitchen", r"einbauküche|\bebk\b"),
    (1, "lift", r"aufzug|fahrstuhl|\blift\b"),
    (1, "garden", r"\bgarten\b|gartenanteil|gartennutzung"),
]
MAX_FEATURES = 10
# No fitted kitchen: you'd have to buy and fit one. ImmoScout24 ads say yes or no (signals["features"], once
# the ad is loaded), so there no tick means none; on the other sites only an ad that says so ("ohne
# Einbauküche") counts. Kleinanzeigen's Einbauküche box is optional and a third of the ads with a kitchen
# in the text leave it unticked, so there the tick only counts when it's there. Either way, not when the text names a stove and a sink, a
# Küchenzeile, a kitchen that stays, ...: a basic kitchen, which is what matters.
NO_KITCHEN = 5
KITCHEN_FIELD = ("immoscout",)
KITCHEN_TEXT = (r"einbauküche|\bebk\b|küchenzeile|pantryküche|kochnische|fitted kitchen"
                r"|\w*herd\w*\W+(\w+\W+){0,4}\w*spüle|\w*spüle\w*\W+(\w+\W+){0,4}\w*herd"  # "Herd und eine Spüle"
                r"|küche (ist |wird )?(vorhanden|inklusive|inkl\b|übernommen)|küche bleibt"
                r"|küche mit (einem |einer )?\S*(herd|spüle|geräten|ceran|induktion)"
                r"|(neue|moderne|ausgestattete|vollständige|komplette|möblierte)\w* küche")
NO_KITCHEN_TEXT = re.compile(r"\b(ohne|keine?)\s+(einbau)?küche|\b(ohne|keine?)\s+ebk\b|küche (ist )?nicht vorhanden"
                             r"|küche (muss|ist) (vom mieter|selbst|ohne ausstattung|nicht bestandteil)"
                             r"|mieterseits einzubauen|\bno (fitted )?kitchen|without (a )?kitchen", re.I)
GOING_RATE = (550, 9.2)  # a flat in the area goes for about 550 € + 9.2 € a m², warm (see going_rate)
DEAL = 10                # a good deal: the rent well below that. You'd keep it for years, on a long lease
DEAL_BELOW = (0.10, 0.40)  # its points: none up to 10 % below, all from 40 % below
DEAL_CHIP = 0.25         # from this far below, "good deal" under Pros
ALTBAU = r"altbau|dielenboden|dielen\b"  # a heads-up, not a feature: a note under Cons, no points
# The rent goes up by itself every year: a Staffelmiete (steps set in the lease), an Indexmiete (with inflation),
# or "die Nettokaltmiete erhöht sich jährlich um 2,5 %". On a long lease that adds up: a Con, worth RENT_RISE.
RENT_RISE = 3
RENT_RISE_TEXT = re.compile(
    r"(?P<staffel>staffelmiet\w*|mietstaffel\w*)|(?P<index>indexmiet\w*|index-miet\w*|indexiert\w*)"
    r"|(miete|kaltmiete|nettokaltmiete|grundmiete)\s+(erhöht|steigt)\s+sich\s+(jährlich|jedes jahr|pro jahr|alle 12 monate)"
    r"\s+um\s+(?P<pct>\d+(?:[.,]\d+)?)\s*(%|prozent)"
    r"|jährliche\w*\s+(miet)?erhöhung\w*\s+(der (netto)?kaltmiete\s+)?(um|von)\s+(?P<pct2>\d+(?:[.,]\d+)?)\s*(%|prozent)", re.I)
# Not much to go on: each of these costs points on its own, with its note (see sparse). Not for municipal and co-op
# landlords. A private landlord's note is the web UI's own chip ("private landlord, not verified"), worded neutrally.
PRIVATE, UNVERIFIED = 3, 3  # a private person, not a company; and the site hasn't checked who they are
NO_ADDRESS = 4              # no house number
FEW_PHOTOS, FEW = 3, 5      # 2 to FEW photos (just one is a scam sign already)
ROUND = 2                   # the rents on whole 50 €, the size a whole number of m²
# The company's rating on ImmoScout24 (signals["agent_rating"]): hidden ("Ratings not published") or low is a Con,
# high from enough reviews a small Pro. Fewer reviews than RATED_REVIEWS say too little either way.
HIDDEN_RATINGS = 3
LOW_RATING, LOW_STARS = 5, 3.0      # below this many stars
GOOD_RATING, GOOD_STARS = 2, 4.0    # this many or more
RATED_REVIEWS = 5                   # ... from at least this many reviews (GOOD_RATING: 20)
UPPER_FLOOR = 3  # not on the ground floor
OLD_AREA = 5     # [bonus] old_area: a postcode you were after before
BIG_STREET = 4   # [bonus] streets
RAIL, RAIL_MINUTES = 4, 5  # a U-Bahn or S-Bahn station at most this many minutes' walk away
STOP, STOP_MINUTES = 2, 2  # a bus or tram stop
SHOP, SHOP_MINUTES = 10, 5  # a supermarket: worth a lot to you
GREEN, GREEN_MINUTES = 3, 5  # a park, woods, a lake or the river
QUIET = 2        # the quiet side: back buildings, rooms facing the courtyard
DAILY, DAILY_MINUTES = 9, (15, 40)  # [bonus] daily: a place's points if it doesn't set its own; all of them up
# to 15 min door to door (the quicker of on foot and public transport), none from 40 min
QUICK_MINUTES = 20  # ... and a place this close or closer is a Pro on the card
INFO_MINUTES = 30  # how far on foot the card looks for a supermarket or a station (see info)
WALKABLE = 30      # ... and the walk to work it gives before public transport is looked up: up to this, else the km
# A motorway this close (straight line, out of its tunnels): noise and fumes day and night. Busy streets are fine
# by you; this is the Stadtautobahn kind. (metres, points off), closest first; about 1 in 7 flats with a house
# number is within the last.
MOTORWAY = ((100, 20), (200, 10), (300, 5))
RESIDENTIAL_PER_KM2, RESIDENTIAL_M = 18, 300  # too residential: fewer places to eat or drink than this, in this radius (5 or fewer)
BANDS = [(95, "great"), (75, "good"), (55, "ok"), (0, "weak")]  # each as rare as 75 / 60 / 45 were before the bonuses

# The floor in the ad's text, when the portal doesn't say: "im 3. OG", "Etage: 2", "zweite Etage",
# "Dachgeschoss". Plain "im Erdgeschoss" is often about a shop downstairs, so a numbered floor
# wins over it; "Erdgeschosswohnung" / "EG-Wohnung" / "Hochparterre" describe the flat itself.
_ORDINALS = ["erste", "zweite", "dritte", "vierte", "fünfte", "sechste", "siebte"]
FLOOR_TEXT = re.compile(
    r"\b(?P<n>\d{1,2})\s*\.\s*(?:og\b|obergeschoss|etage\b|stock\b|stockwerk)"
    r"|\b(?:etage|stockwerk|geschoss)\s*:?\s*(?P<n2>\d{1,2})\b"
    rf"|\b(?P<w>{'|'.join(_ORDINALS)})[nrsm]?\s+(?:og\b|obergeschoss|etage\b|stock\b|stockwerk)"
    r"|\b(?P<en>\d{1,2})(?:st|nd|rd|th) floor"
    r"|\b(?P<top>dachgeschoss\w*|dg\b|penthouse|top floor|unterm dach)", re.I)
GROUND_FLAT = re.compile(r"erdgeschosswohnung|\beg-wohnung|hochparterre|ground[- ]floor (flat|apartment)", re.I)
# In the title, it's about the flat: "2 Zimmer HP-Wohnung" (Hochparterre), whatever the portal's floor says
GROUND_TITLE = re.compile(r"\bhp\b|hochparterre|erdgeschoss|\beg\b|ground floor", re.I)
GROUND_TEXT = re.compile(r"erdgeschoss|\bparterre\b|ground floor|\bim eg\b", re.I)
UPPER_TYPES = re.compile(r"roof|penthouse|dach", re.I)        # the portal's flat type
GROUND_TYPES = re.compile(r"ground|erdgeschoss|parterre", re.I)
BASEMENT_TYPES = re.compile(r"basement|souterrain", re.I)

# Away from the street: the first building the text names (not the Vorderhaus), or rooms that
# face the courtyard ("Balkon zum ruhigen Innenhof", "Schlafzimmer liegen nach hinten zum Hof").
BUILDING = re.compile(r"\b(vorderhaus|hinterhaus|seitenflügel|gartenhaus|quergebäude|quergebaeude)", re.I)
COURTYARD = re.compile(
    r"\b(fenster|balkon|loggia|terrasse|\w*zimmer|räume|zimmern|ausrichtung|ausgerichtet|orientiert|liegt|liegen"
    r"|gelegen|lage)\s+(\w+\s+){0,3}(zum|zur|in den|richtung)\s+(ruhigen\s+)?(innen|garten)?(hof|hofseite|gartenseite)\b"
    r"|hofseitig\w*|\bzur hofseite|ruhige[nr]? (innen)?hoflage|\b(hof|garten)seitige[nrs]?\b"
    r"|(facing|overlooks?|overlooking|towards?) the (inner |quiet )?(court)?yard|courtyard[- ]facing|rear building", re.I)


HOLD = 10  # a Con that costs this many points or more: in bold on the card (ui.html's BOLD_CON), in the push,
# and Full auto only fills the form in (see holds)


class Part(NamedTuple):
    """A line under a score. `chip`: how it reads on the card, under Pros (or under Cons, when it
    costs points or is only a note, 0 points); empty for the price, size, freshness and the like.
    `in_info`: info() says it already, with its own distance (under Pros, being this close), so
    the web UI leaves its chip out (the family page still shows it)."""
    points: int
    label: str
    chip: str = ""
    in_info: bool = False


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def going_rate(size: float) -> float:
    """What a flat of `size` m² goes for in the area, warm: GOING_RATE, fitted in Nov 2026 to the middle of
    ~500 ordinary offers in the red and orange area by size (not municipal or co-op; ones over the budget
    included): 25 m² ~780 €, 40 m² ~920 €, 50 m² ~1010 €, 70 m² ~1190 €. The searches stop near the
    budget, so for big flats it runs low: a deal it finds is a real one."""
    fixed, per_sqm = GOING_RATE
    return fixed + per_sqm * size


def _has(pattern: str, text: str) -> bool:
    for m in re.finditer(pattern, text, re.I):
        if not re.search(r"(kein\w*|ohne|nicht)\s+(\w+\s+)?$", text[max(0, m.start() - 20): m.start()], re.I):
            return True
    return False


def storey(listing: Listing) -> tuple[int | None, str]:
    """Which floor the flat is on (0 = ground floor or Hochparterre, below 0 = semi-basement),
    and how to put it; (None, "") when nothing says. From the portal's floor, else its flat
    type, else the title or text. A Dachgeschoss with no number counts as floor 1: above the
    ground floor, anyway."""
    sig = listing.signals
    floor, floors = sig.get("floor"), sig.get("floors")
    if GROUND_TITLE.search(listing.title or ""):  # the landlord's own words beat a form field filled in wrong
        return 0, "ground floor (says the title)"
    if isinstance(floor, int):
        if floor <= 0:
            return floor, "ground floor" if floor == 0 else "semi-basement"
        return floor, f"floor {floor}" + (f" of {floors}" if isinstance(floors, int) and floors >= floor else "")
    kind = sig.get("flat_type") or ""
    if UPPER_TYPES.search(kind):
        return 1, "top floor"
    if BASEMENT_TYPES.search(kind):
        return -1, "semi-basement"
    if GROUND_TYPES.search(kind):
        return 0, "ground floor"
    for text in (listing.title or "", listing.description or ""):
        if GROUND_FLAT.search(text):
            return 0, "ground floor"
        m = FLOOR_TEXT.search(text)
        if m:
            g = m.groupdict()
            n = g["n"] or g["n2"] or g["en"]
            n = int(n) if n else _ORDINALS.index(g["w"].lower()) + 1 if g["w"] else None
            if n is None:
                return 1, "top floor (says the ad)"
            if n == 0:
                return 0, "ground floor"
            if n <= 30:
                return n, f"floor {n} (says the ad)"
        if GROUND_TEXT.search(text):
            return 0, "ground floor"
    return None, ""


def quiet_side(listing: Listing) -> str | None:
    """Why the flat is on the quiet side of the house, if the ad says it is."""
    text = f"{listing.title}\n{listing.description}"
    building = BUILDING.search(text)
    if building and building.group(1).lower() != "vorderhaus":
        return f"{building.group(1).capitalize()}: the quiet side"
    return "faces the courtyard" if COURTYARD.search(text) else None


def rent_rise(text: str) -> Part | None:
    """A Con when the rent goes up by itself every year (see RENT_RISE_TEXT); not "keine Staffelmiete"."""
    for m in RENT_RISE_TEXT.finditer(text):
        if re.search(r"(kein\w*|ohne|nicht)\s+(\w+\s+)?$", text[max(0, m.start() - 20): m.start()], re.I):
            continue
        pct = m.group("pct") or m.group("pct2")
        if pct:
            pct = pct.replace(",", ".")
            return Part(-RENT_RISE, f"the rent goes up {pct} % every year, says the ad", f"rent +{pct} % a year")
        if m.group("staffel"):
            return Part(-RENT_RISE, "Staffelmiete: the rent goes up in steps set in the lease", "Staffelmiete")
        return Part(-RENT_RISE, "Indexmiete: the rent follows inflation, so it goes up most years", "Indexmiete")
    return None


def sparse(listing: Listing) -> list[Part]:
    """What the ad leaves you guessing about, each its own Con (see PRIVATE and the rest), whoever lets the flat
    but a municipal or co-op landlord."""
    if listing.trusted:
        return []
    out = []
    if listing.private:
        out.append(Part(-PRIVATE, "private landlord, not a company"))
        if not listing.signals.get("verified_landlord"):
            out.append(Part(-UNVERIFIED, "the site hasn't verified who the landlord is"))
    street = street_of(listing.address) or ""
    if not re.search(r"\d", street):
        out.append(Part(-NO_ADDRESS, "no house number in the ad" + (f": only {street}" if street else ""), "no address"))
    photos = len(listing.images) or listing.photos or 0
    if 1 < photos <= FEW:
        out.append(Part(-FEW_PHOTOS, f"only {photos} photos", f"only {photos} photos"))
    rents = [r for r in (listing.cold_rent, listing.warm_rent) if r]
    if rents and all(r % 50 == 0 for r in rents) and float(listing.size_sqm or 0.5).is_integer():
        figures = " / ".join(f"{r:.0f} €" for r in dict.fromkeys(rents))
        out.append(Part(-ROUND, f"round figures: {figures}, {listing.size_sqm:g} m²", "round figures"))
    return out


def agent_rating(listing: Listing) -> Part | None:
    """A line for what tenants rate the company letting the flat on ImmoScout24, if it's worth any points."""
    r = listing.signals.get("agent_rating")
    if r is None or listing.trusted or listing.private:
        return None
    if not r:
        return Part(-HIDDEN_RATINGS, "the company doesn't publish its ImmoScout24 ratings", "ratings hidden")
    stars, reviews = r["stars"], r["reviews"]
    said = f"{stars:g} stars from {reviews} review{'s' * (reviews != 1)} on ImmoScout24"
    if reviews >= RATED_REVIEWS and stars < LOW_STARS:
        return Part(-LOW_RATING, f"the company is rated {said}", f"rated {stars:g}★")
    if reviews >= 20 and stars >= GOOD_STARS:
        return Part(GOOD_RATING, f"the company is rated {said}", f"rated {stars:g}★")
    return None


def _ago(hours: float) -> str:
    if hours < 1:
        return f"{max(1, round(hours * 60))} min ago"
    if hours < 48:
        return f"{round(hours)} h ago"
    days = hours / 24
    if days < 60:
        return f"{round(days)} days ago"
    return f"{round(days / 30)} months ago" if days < 730 else f"{days / 365:.0f} years ago"


def spot(listing: Listing, place: dict | None) -> tuple[float, float] | None:
    """Where the flat is, when that's known to the house: ImmoScout24's pin for an ad with
    a house number, else the address as looked up on OpenStreetMap (geo.locate's `place`)."""
    pin = listing.signals.get("geo")
    if pin:
        return pin[0], pin[1]
    if place and place.get("precision") == "address":
        return place["lat"], place["lon"]
    return None


def residential(cfg: dict, at: tuple[float, float] | None, place: dict | None) -> Part | None:
    """A note when there's next to nothing to eat or drink around: no one's out at night there,
    so a courier at 1am is one the neighbours notice. Counted around the house; or with only the
    postcode known, over all of it, which tells less ("too residential?"). None if it's lively,
    or not known."""
    rough = not at and bool(place and place.get("radius"))
    if not at and not rough:
        return None
    metres = max(RESIDENTIAL_M, place["radius"]) if rough else RESIDENTIAL_M
    n = nearby.count(cfg, *(at or (place["lat"], place["lon"])), ("food",), metres)
    per_km2 = None if n is None else n / (math.pi * (metres / 1000) ** 2)
    if per_km2 is None or per_km2 >= RESIDENTIAL_PER_KM2:
        return None
    if rough:
        return Part(0, f"maybe too residential: only the area is known, and it has about {per_km2:.0f} places "
                       "to eat or drink per km², so a courier at 1am may get noticed", "too residential?")
    return Part(0, f"too residential: {n or 'no'} place{'s' * (n != 1)} to eat or drink within {RESIDENTIAL_M} m, "
                   "so a courier at 1am may get noticed", "too residential")


class Commute(NamedTuple):
    """How long a [bonus] daily place takes from a flat: `minutes` the quicker way, which is public
    transport if `by_transport`, else on foot; `walk` the minutes on foot and `metres` the straight
    line; `trip` the planner's answer (transit.ask): False not asked yet, None no connection."""
    minutes: int
    by_transport: bool
    walk: int
    metres: float
    trip: dict | None | bool


def commute(frm: tuple[float, float], daily: dict, trips: dict | None) -> Commute:
    there = (daily["lat"], daily["lon"])
    metres = nearby.distance(frm, there)
    walk = nearby.on_foot(metres)
    trip = (trips or {}).get(transit.key(frm, there), False)
    if trip and trip["minutes"] < walk:  # the planner's way can be a walk too, on paths it knows
        return Commute(trip["minutes"], trip["how"] != "on foot", walk, metres, trip)
    return Commute(walk, False, walk, metres, trip)


def boost(cfg: dict, listing: Listing, place: dict | None, trips: dict | None) -> tuple[str, int] | None:
    """(name, minutes) of the [bonus] daily place with boost = true that the flat is QUICK_MINUTES or
    less from, door to door as on the card, if any: in the orange, that takes it a tier up (rules.tier).
    From the house, else the street or postcode's middle; a longer walk counts for nothing until
    public transport is looked up."""
    frm = spot(listing, place) or (place and (place["lat"], place["lon"]))
    for daily in dailies(cfg, frm):
        if daily.get("boost"):
            c = commute(frm, daily, trips)
            if c.minutes <= QUICK_MINUTES:
                return daily["name"], c.minutes
    return None


def goes(daily: dict, frm: tuple[float, float]) -> bool:
    """Whether a [bonus] daily place counts for a flat at `frm`: one with `city` ("Potsdam", "Berlin") only for
    flats there (area.city_at), so an office in Potsdam says nothing about a flat in Berlin, nor the shuttle
    from Westkreuz about one in Potsdam; the rest for all."""
    return not daily.get("city") or area.city_at(*frm) == daily["city"]


def dailies(cfg: dict, frm: tuple[float, float] | None) -> list[dict]:
    """The [bonus] daily places that count for a flat at `frm` (see goes); none if it's not placed."""
    return [d for d in (cfg.get("bonus") or {}).get("daily", []) if goes(d, frm)] if frm else []


def daily_points(daily: dict) -> int:
    """The most a [bonus] daily place is worth: its `points`, DAILY if it has none, 0 with score = false."""
    return daily.get("points", DAILY) if daily.get("score", True) else 0


def rate(listing: Listing, verdict: Verdict, first_seen: str, cfg: dict, now: datetime | None = None,
         place: dict | None = None, trips: dict | None = None) -> tuple[int, list[Part]]:
    """Returns (score, [Part(points, reason, chip, in_info), ...]). `place` is geo.locate's for the listing,
    `trips` Store.trips (how long work takes by public transport)."""
    now = now or datetime.now()
    s, sig = cfg["search"], listing.signals
    parts: list[tuple[int, str]] = []
    warm, size = verdict.warm or listing.warm_rent, listing.size_sqm

    # value for money and budget fit; on a street with its own budget, prices count
    # for less in the same proportion (1200 € there scores like 1000 € elsewhere)
    cap, street = street_budget(listing, cfg)
    leeway = cap / s["max_warm_rent"]
    if warm and size:
        per_sqm = warm / size
        parts.append((round(35 * _clamp((30 - per_sqm / leeway) / 17)),
                      f"{per_sqm:.1f} €/m² warm" + (f" (on {street}, counts as {per_sqm / leeway:.1f})" if street else "")))
    if warm:
        r = warm / cap
        if r <= 0.8:
            pts = 15
        elif r <= 1:
            pts = 15 - (r - 0.8) / 0.2 * 5
        else:
            pts = 10 - (r - 1) * 100  # 10 at the budget, 0 at 10 % over, -10 at 20 % over
        label = f"{(1 - r) * 100:.0f} % under budget" if r <= 1 else f"{(r - 1) * 100:.0f} % over budget"
        parts.append((round(pts), label + (f" ({cap:g} € on {street})" if street else "")))
    # a good deal: well below what flats this size go for. Not with scam signs: then it may be too good to be true
    if warm and size and not verdict.score:
        going = going_rate(size)
        below = 1 - warm / going
        pts = round(DEAL * _clamp((below - DEAL_BELOW[0]) / (DEAL_BELOW[1] - DEAL_BELOW[0])))
        if pts:
            guess = any("estimated" in n for n in verdict.notes)
            parts.append((pts, f"{below * 100:.0f} % below the going rate for {size:g} m² (~{going:.0f} € warm): "
                               f"about {going - warm:.0f} € a month less" + (", if the estimated rent holds" if guess else ""),
                          f"good deal: {below * 100:.0f} % below going rate" if below >= DEAL_CHIP else ""))

    # space
    if size:
        parts.append((round(20 * _clamp((size - 25) / 45)), f"{size:g} m²"))
    if listing.rooms and listing.rooms >= 1.5:
        parts.append((10 if listing.rooms >= 2 else 4, f"{listing.rooms:g} rooms"))  # 2+ is what you want

    # freshness: the first hours after posting are when you still get a viewing
    posted = parse_published(listing.published, first_seen)
    seen = posted or datetime.fromisoformat(first_seen)
    hours = max(0.0, (now - seen).total_seconds() / 3600)
    if hours < 3:
        pts = 10
    elif hours < 24:
        pts = 10 - 4 * (hours - 3) / 21
    elif hours < 72:
        pts = 6 - 3 * (hours - 24) / 48
    else:
        pts = max(0, 3 - 3 * (hours - 72) / 96)
    parts.append((round(pts), f"{'posted' if posted else 'first seen'} {_ago(hours)}"))

    # how much you can tell (and trust) before going there
    photos = len(listing.images) or listing.photos or 0
    if photos:
        parts.append((5 if photos >= 8 else 4 if photos >= 4 else 2 if photos >= 2 else 0, f"{photos} photo{'s' * (photos > 1)}"))
    if listing.trusted:
        parts.append((4, "municipal / co-op landlord", "municipal / co-op landlord"))
    elif sig.get("verified_landlord"):
        parts.append((3, "verified landlord"))  # its chip is the verdict's note
    if len(listing.description or "") > 300:
        parts.append((1, "detailed description"))

    # features, from structured data where the portal has it, else the text
    text = f"{listing.title}\n{listing.description}"
    found = [(p, label) for p, label, rx in FEATURES if label in sig.get("features", []) or _has(rx, text)]
    budget = MAX_FEATURES
    for p, label in found:
        if budget > 0:
            parts.append((min(p, budget), label, label))
            budget -= p
    if _has(ALTBAU, text):
        parts.append((0, "Altbau: an old building, says the ad", "Altbau"))
    floor, floor_label = storey(listing)
    if floor and floor > 0:
        parts.append((UPPER_FLOOR, floor_label, floor_label.split(" (")[0]))
    quiet = quiet_side(listing)
    if quiet:
        parts.append((QUIET, quiet, quiet.split(":")[0]))  # "Hinterhaus", "faces the courtyard"

    # where it is ([bonus] in the config)
    bonus = cfg.get("bonus") or {}
    if listing.zip_code and listing.zip_code in bonus.get("old_area", []):
        parts.append((OLD_AREA, f"in the old area ({listing.zip_code})"))
    street = on_street(listing, bonus.get("streets", []))
    if street:
        parts.append((BIG_STREET, f"on {street}"))
    at = spot(listing, place)  # what's in walking distance (nearby.py)
    if at:
        rail = nearby.walk(cfg, *at, ("U", "S"), RAIL_MINUTES)
        if rail:
            parts.append((RAIL, f"{rail[1]}, {rail[0]} min walk", f"{rail[1]} {rail[0]} min", True))
        stop = nearby.walk(cfg, *at, ("bus", "tram"), STOP_MINUTES)
        if stop:  # Info has the nearest bus stop, not tram stops
            parts.append((STOP, f"{stop[2]} stop {stop[1]}, {stop[0]} min walk".replace("  ", " "),
                          f"{stop[2]} stop {stop[0]} min", stop[2] == "bus"))
        shop = nearby.walk(cfg, *at, ("supermarket",), SHOP_MINUTES)
        if shop:
            parts.append((SHOP, f"supermarket {shop[1]}, {shop[0]} min walk".replace("  ", " "), f"supermarket {shop[0]} min", True))
        green = nearby.walk(cfg, *at, ("green",), GREEN_MINUTES)
        if green:
            parts.append((GREEN, f"{green[1]}, {green[0]} min walk", f"{green[1]} {green[0]} min"))
    road = at and nearby.within(cfg, *at, ("motorway",), MOTORWAY[-1][0])
    if road:
        metres, ref = road
        name = f"motorway {ref}".strip()
        parts.append((-next(points for upto, points in MOTORWAY if metres <= upto),
                      f"{name} {_far(metres)} away: noise and fumes, day and night", f"{ref or name} {_far(metres)}"))
    avoided = avoid.check(cfg, listing, at)  # a stretch of street you avoid, in ⚙ Settings
    if avoided:
        parts.append(avoided)
    quiet_area = residential(cfg, at, place)
    if quiet_area:
        parts.append(quiet_area)
    # door to door, from the street or the postcode's middle too, if that's all there is ("~")
    rough = None if at or not place else (place["lat"], place["lon"])
    for daily in [d for d in dailies(cfg, at or rough) if daily_points(d)]:
        c = commute(at or rough, daily, trips)
        near, far = DAILY_MINUTES
        points = round(daily_points(daily) * _clamp((far - c.minutes) / (far - near)))
        about = "~" * bool(rough)
        label = f"{daily['name']}: {about}{c.minutes} min {'by public transport' if c.by_transport else 'on foot'}"
        if c.trip is False and c.walk > WALKABLE:
            label += " (public transport not looked up yet)"
        chip = (f"{daily['name']} {about}{c.minutes} min {'by transport' if c.by_transport else 'walk'}"
                if points and c.minutes <= QUICK_MINUTES else "")
        parts.append((points, label, chip, bool(chip)))

    # minus
    if verdict.score:
        parts.append((-8 * verdict.score, "scam warning signs"))
    if ABLOESE.search(text) or sig.get("abloese"):
        parts.append((-6, "asks for Ablöse"))
    if verdict.warm_estimated:
        parts.append((-2, "warm rent is an estimate"))
    # a kitchen the Ablöse pays for is there: the Ablöse is what it costs, not "no kitchen" on top
    kitchen = (any(label == "fitted kitchen" for _, label in found) or _has(KITCHEN_TEXT, text)
               or any(re.search(r"küche|kitchen|\bebk\b", s, re.I) for s in re.split(r"[.!?\n]", text) if ABLOESE.search(s)))
    if not kitchen and (NO_KITCHEN_TEXT.search(text) or (listing.source in KITCHEN_FIELD and "features" in sig)):
        parts.append((-NO_KITCHEN, "no fitted kitchen: you'd have to buy and fit one", "no kitchen"))
    if _has(r"souterrain|tiefparterre|kellerwohnung", text) or (floor or 0) < 0:
        parts.append((-5, "semi-basement (Souterrain)", "semi-basement"))
    rise = rent_rise(text)
    if rise:
        parts.append(rise)
    parts += sparse(listing)
    rated = agent_rating(listing)
    if rated:
        parts.append(rated)

    score = max(0, round(sum(p[0] for p in parts)))  # no ceiling: the points under a score add up, and the best stay in order
    return score, [q for q in (Part(*p) for p in parts) if q.points or q.chip or q.label.startswith(("posted", "first seen"))]


def holds(parts: list[Part]) -> list[str]:
    """What's bad enough about where a flat is (a Con of HOLD points or more) that Full auto shouldn't send for it
    without you: its labels, for the push and the log."""
    return [p.label for p in parts if p.chip and p.points <= -HOLD]


def _duration(minutes: int) -> str:
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")


def _far(metres: float) -> str:
    return f"{round(metres, -1):.0f} m" if metres < 950 else f"{metres / 1000:.1f} km"


def info(cfg: dict, listing: Listing, place: dict | None, trips: dict | None = None,
         nets: dict | None = None) -> list[tuple[str, str, str, str, bool]]:
    """How long each [bonus] daily place (work) takes, on foot or by public transport (`trips`:
    Store.trips), whichever is quicker; the nearest supermarket, U-Bahn, S-Bahn and bus stop
    on foot, whatever the score makes of it; and the best internet there (`nets`: Store.broadband,
    see broadband.note). As (chip, full text, row, pill, quick): `row`, "pro" when it's close enough
    to be a plus (work: QUICK_MINUTES or less, and worth points), so the card has it under Pros, "con"
    for under Cons, else "" for Info; `pill`, the daily place's colour on the card, or "warn" for
    orange; `quick`, work QUICK_MINUTES or less away, which the card puts in bold. The supermarket and
    stations need the house (see spot); with only the street or postcode known, work is measured from
    there, marked "~"."""
    at = spot(listing, place)
    rough = None if at or not place else (place["lat"], place["lon"])
    out = []
    for daily in dailies(cfg, at or rough):
        about, near = "about " * bool(rough), "~" * bool(rough)
        c = commute(at or rough, daily, trips)
        metres, walk, trip, km = c.metres, c.walk, c.trip, f"{near}{_far(c.metres)}"
        known = not (trip is False and walk > WALKABLE)  # else a long walk, and public transport not looked up yet
        chip = f"{near}{_duration(c.minutes)} by {'transport' if c.by_transport else 'foot'} ({km})" if known else km
        by = (f"{about}{_duration(trip['minutes'])} by public transport "
              f"({trip['how']}, leaving {transit.LEAVE:%H:%M} on a weekday)" if trip
              else "BVG's journey planner found no connection" if trip is None else "by public transport: not looked up yet")
        full = f"{daily['name']}: {about}{_far(metres)} in a straight line, about {_duration(walk)} on foot; {by}"
        if rough:
            full += (" (only the street is known, so from somewhere along it)" if place["precision"] == "street"
                     else " (only the area is known, so from its middle)")
        quick = known and c.minutes <= QUICK_MINUTES
        out.append((chip, full, "pro" if quick and daily_points(daily) > 0 else "", daily.get("pill", ""), quick))
    for kinds, what, close in ((("supermarket",), "supermarket", SHOP_MINUTES), (("U",), "U-Bahn", RAIL_MINUTES),
                               (("S",), "S-Bahn", RAIL_MINUTES), (("bus",), "bus stop", STOP_MINUTES)):
        if not at or not nearby.known(cfg, kinds):
            continue
        found = nearby.walk(cfg, *at, kinds, INFO_MINUTES)
        if not found:
            out.append((f"no {what} within {INFO_MINUTES} min", f"no {what} within {INFO_MINUTES} min on foot", "", "", False))
            continue
        minutes, name, _, metres = found
        chip = name if what in ("U-Bahn", "S-Bahn") else what.split()[0]  # "U Wilmersdorfer Straße", "bus"
        full = f"{what} {name}" if what in ("supermarket", "bus stop") and name else name or f"a {what}"
        out.append((f"{chip} {minutes} min", f"{full}: about {minutes} min on foot ({_far(metres)} in a straight line)",
                    "pro" if minutes <= close else "", "", False))
    net = broadband.note(listing, place, at, nets or {})
    if net:
        out.append((*net, False))
    return out


def band(score: int) -> str:
    return next(label for threshold, label in BANDS if score >= threshold)
