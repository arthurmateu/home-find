"""Decides whether a listing passes, and if not, why; and which tier one that passes is
(see tier): a Match or Good, by where it is and how many rooms it has.

Hard rules reject outright (price, area, swaps, sublets, WG rooms, ...); a rejected
listing is stored, so it isn't loaded again, but never shown. Scam
heuristics add points: at `scam_threshold` the listing is rejected, below it the
match is still sent, with the warnings attached, so you can judge for yourself.
Municipal and co-op listings (`trusted`) skip the scam heuristics.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date

from .models import Listing
from .util import days_since, street_of, to_date, warm_from_text


@dataclass
class Verdict:
    ok: bool = True
    reasons: list[str] = field(default_factory=list)  # why it was rejected
    codes: list[str] = field(default_factory=list)    # machine-readable reasons, see REASONS
    flags: list[str] = field(default_factory=list)    # scam warnings (scored)
    notes: list[str] = field(default_factory=list)    # neutral info worth knowing
    score: int = 0
    warm: float | None = None

    def reject(self, reason: str, code: str) -> None:
        self.reasons.append(reason)
        if code not in self.codes:
            self.codes.append(code)

    def flag(self, points: int, message: str) -> None:
        self.score += points
        self.flags.append(message)

    def to_dict(self) -> dict:
        return asdict(self)

    @property
    def warm_estimated(self) -> bool:
        """`warm` is worked out (from the cold rent, or with the heating added), not what the ad says."""
        return any(n.startswith("warm rent estimated") for n in self.notes)


# Reason codes (Verdict.codes), and what they stand for.
REASONS = {
    "budget": "Over budget",
    "no_rent": "No rent stated",
    "size": "Too small",
    "rooms": "Too few rooms",
    "swap": "Swap offer",
    "wanted": "Wanted ad",
    "not_flat": "Not a flat",
    "wg": "WG room",
    "temporary": "Temporary / sublet",
    "furnished": "Furnished",
    "wbs": "WBS required",
    "members": "Co-op members only",
    "senior": "Senior housing",
    "student": "Student housing",
    "scam": "Looks like a scam",
    "photos": "No photos",
    "district": "Title names another district",
    "area": "Location unclear",
    "avoid": "Outside the area",
}


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.I)


SWAP_TITLE = _rx(r"tausch|swap")
SWAP_TEXT = _rx(r"tauschangebot|tauschwohnung|wohnungstausch|tauschpartner|nur (im |gegen |zum )?tausch|zum tausch\b"
               r"|im tausch gegen|(wohnung|zimmer\w*) (zu |zum )?tauschen|tausche (meine|unsere)"
               r"|\bswap|(flat|apartment|home|house) ?exchange|exchange (my|our) (flat|apartment)")
WANTED_TITLE = _rx(r"^\W*(ich |wir )?(suche|suchen|gesucht|gesuch)\b")
# A single room offered in someone's flat, even when not called a WG: "Zimmer zu vermieten",
# "Helles Zimmer in ...", "vermiete ein Schlafzimmer", "Küche und Bad werden geteilt".
# "1-Zimmer-Wohnung", "Ein Zimmer Wohnung", "Zimmer, Küche, Bad" are flats and don't match.
_NOT_FLAT_AFTER = r"(?![- ]?(wohnung|whg|apartment|appartement|studio))"
WG_TITLE = _rx(
    r"\bwg\b|wg-?zimmer|mitbewohner|flat ?share|shared (flat|apartment)|\broom in (a|an|my|our)\b"
    r"|^\W*zimmer\b(?!\W*(wohnung|whg|apartment|appartement|studio|küche|kü\b))"
    rf"|\b\w+(es|ens) zimmer\b{_NOT_FLAT_AFTER}|studentenzimmer"
    r"|\b(single|private|furnished) room\b|\broom (for rent|to rent|available)\b"
)
WG_TEXT = _rx(
    r"wg-?zimmer|\b(in|für) (eine|unsere|meine)[nr]? \w{0,6} ?wg\b|mitbewohner(in)? gesucht|flat ?share"
    r"|\b(die|unsere|meine|der) wg\b(?!-)"
    r"|\b(küche|bad\w*|flur)\b[\w ,]{0,40} (werden|wird) (gemeinsam )?(geteilt|mitbenutzt|gemeinsam genutzt)"
    r"|küchenmitbenutzung|badmitbenutzung|shared (kitchen|bathroom)"
    rf"|\b(biete|vermiete)n? (hier )?(ein|mein|unser|das) (\w+ )?(schlaf)?zimmer\b{_NOT_FLAT_AFTER}"
)
TEMP_TITLE = _rx(
    r"zwischenmiete|untermiete|untervermiet|(?<!un)(?<!nicht )befristet|auf zeit\b|temporär|temporary|sublet"
    r"|short[- ]?term|kurzzeit|\bfür \d+ (monate|wochen)|\bbis (zum |ende )?\d{1,2}\.\d{1,2}\."
    r"|ferienwohnung|monteur|serviced|business[- ]?apartment|co-?living"
)
_DATE = r"\d{1,2}\.\d{1,2}\.(\d{4}|\d{2})?"
TEMP_TEXT = _rx(
    r"zwischenmiete|(?<!un)befristete[rn]? (mietvertrag|vermietung|mietverhältnis)"
    r"|(?<!un)(?<!nicht )befristet (bis|auf|für)"
    r"|\bfür (\d+|zwei|drei|vier|fünf|sechs|sieben|acht|neun|zehn|elf|zwölf) (monate|wochen)\b"
    r"|\btemporary\b|short[- ]?term|co-?living|mietdauer:? (max\.?|maximal|höchstens)"
    r"|(?<!not )time[- ]limited|fixed[- ]term|\blimited to \d+ (months|years)"
    # "Verfügbar vom 1.10.26 - 1.11.26", "Untermiete vom 01.11.2026 bis 27.06.2027"
    r"|(verfügbar|frei|zeitraum|miete|available)\W{1,3}(vom |von |ab |from )?" + _DATE
    + r" ?(-|–|bis|to|until) ?" + _DATE +
    r"|business[- ]?(apartment|suite)|serviced apartment|boardinghouse|€ ?/ ?nacht|pro nacht|per night"
    # Holiday-let wording: "Genießen Sie Ihren Aufenthalt … perfekt für Geschäftsreisende, Touristen und
    # Langzeitgäste" (and Kleinanzeigen's fake ads copy it). Not bare "Gäste": "Gäste-WC" is everywhere.
    r"|\b(ihren|ihres|deinen|deines) aufenthalt(s|es)?\b|geschäftsreisende|langzeitgäst|\burlauber\b"
    r"|(für|for) (\w+ ){0,3}(touristen|tourists)\b|\byour stay\b|business travell?ers|holiday (flat|apartment|rental)"
    r"|vacation rental|ferienwohnung|ferienapartment"
)
# Subletting, in the description; see mentions_sublet.
SUBLET = _rx(r"\bunter(ver)?miet\w*|\bunterzuvermieten\b|\bsub-?(let|leas)\w*")
# Next to it, the landlord's terms: "keine Untervermietung", "Untervermietung nicht gestattet / nur mit Zustimmung".
SUBLET_TERMS = _rx(r"\b(nicht|kein\w*|no|not)\b|ausgeschlossen|untersagt|verboten|unzulässig|gestattet|erlaubt"
                   r"|möglich|zustimmung|genehmigung|absprache|allowed|permitted|prohibited")
FURNISHED = _rx(
    r"(?<!un)(?<!teil)(?<!nicht )(?<!nicht voll )möbliert|(?<!un)furnished|all[- ]?inclusive"
    r"|(voll|komplett|hochwertig|stilvoll|modern|elegant) eingerichtete[n]? (apartment|wohnung|studio)"
    r"|(elegante|stilvolle|hochwertige|komplette|moderne|gemütliche) (einrichtung|möblierung)"
    r"|furniture (will be |is |are )?(provided|included)"
)
PART_FURNISHED = _rx(r"teil(weise )?möbliert|part(ly|ially)[- ]furnished")
# Title is about something other than a flat ("Großer Keller zu vermieten", "Stellplatz ...").
NOT_A_FLAT = _rx(r"^\W*(\w+ ){0,2}(keller(raum)?|lager(raum|fläche)?|abstellraum|stellplatz|tiefgarage\w*|garage"
                 r"|parkplatz|büro(raum|fläche)?|gewerbe\w*|praxis\w*|ladenfläche)\b")
BERLIN_DISTRICTS = [
    "Mitte", "Moabit", "Wedding", "Gesundbrunnen", "Tiergarten", "Kreuzberg", "Friedrichshain", "Neukölln",
    "Pankow", "Prenzlauer Berg", "Weißensee", "Lichtenberg", "Hohenschönhausen", "Marzahn", "Hellersdorf",
    "Treptow", "Köpenick", "Adlershof", "Spandau", "Siemensstadt", "Reinickendorf", "Tegel", "Steglitz",
    "Zehlendorf", "Lichterfelde", "Lankwitz", "Dahlem", "Tempelhof", "Schöneberg", "Friedenau",
    "Mariendorf", "Britz", "Rudow", "Buckow", "Grunewald", "Schmargendorf",
]
# Borough names that span wanted/avoided and other neighbourhoods: too broad to count.
BROAD_BOROUGHS = ["charlottenburg-wilmersdorf", "friedrichshain-kreuzberg", "steglitz-zehlendorf",
                  "tempelhof-schöneberg"]
# Every neighbourhood (Ortsteil) in Berlin, a few as portals also spell them. A listing without a
# postcode that names one of these, and none in the area or on its edge, is elsewhere in Berlin.
BERLIN_PLACES = [
    "Mitte", "Moabit", "Hansaviertel", "Tiergarten", "Wedding", "Gesundbrunnen", "Friedrichshain", "Kreuzberg",
    "Prenzlauer Berg", "Pankow", "Weißensee", "Weissensee", "Blankenburg", "Heinersdorf", "Karow", "Buch",
    "Französisch Buchholz", "Blankenfelde", "Niederschönhausen", "Rosenthal", "Wilhelmsruh",
    "Charlottenburg", "Charlottenburg-Nord", "Wilmersdorf", "Schmargendorf", "Grunewald", "Westend", "Halensee",
    "Spandau", "Haselhorst", "Siemensstadt", "Wilhelmstadt", "Staaken", "Gatow", "Kladow", "Hakenfelde",
    "Falkenhagener Feld", "Steglitz", "Lichterfelde", "Lankwitz", "Zehlendorf", "Dahlem", "Nikolassee", "Wannsee",
    "Schöneberg", "Friedenau", "Tempelhof", "Mariendorf", "Marienfelde", "Lichtenrade",
    "Neukölln", "Neukoelln", "Britz", "Buckow", "Gropiusstadt", "Rudow",
    "Treptow", "Plänterwald", "Baumschulenweg", "Johannisthal", "Oberschöneweide", "Niederschöneweide",
    "Schöneweide", "Adlershof", "Altglienicke", "Bohnsdorf", "Köpenick", "Friedrichshagen", "Rahnsdorf", "Grünau",
    "Müggelheim", "Schmöckwitz", "Marzahn", "Biesdorf", "Kaulsdorf", "Mahlsdorf", "Hellersdorf",
    "Lichtenberg", "Friedrichsfelde", "Karlshorst", "Rummelsburg", "Fennpfuhl", "Hohenschönhausen", "Falkenberg",
    "Malchow", "Wartenberg", "Reinickendorf", "Tegel", "Wittenau", "Märkisches Viertel", "Lübars", "Waidmannslust",
    "Hermsdorf", "Frohnau", "Heiligensee", "Konradshöhe", "Borsigwalde",
]
# Housing kept for seniors or students (only_for weeds out "ideal für Senioren", "auch für Studenten geeignet").
# "Senior" and "student" are prefixes, for Senior:innen, Seniorinnen, Student*innen, Studierende.
_ONLY = r"\b(nur|ausschließlich|exklusiv|speziell|vorbehalten) (für|an) (die |unsere )?"
SENIOR = _rx(r"\b(wohnen )?ab (50|55|60|65|70) jahren?\b|mindestalter|\b\d{2}\. lebensjahr (vollendet|erreicht)"
             r"|mindestens (50|55|60|65|70) jahre|senioren(wohnung|wohnen|wohnanlage|residenz|wohnhaus|haus|heim)"
             r"|betreutes wohnen|service-?wohnen|senior (living|housing|residence)|\bfür senior"
             rf"|{_ONLY}(senior|ältere)|auf (die bedürfnisse (von |der )?)?(senior|ältere)\S* (zugeschnitten|ausgerichtet)")
STUDENT = _rx(r"(student\w*|studierenden)(wohnheim|wohnanlage|apartment|appartement|wohnung|haus)|\bwohnheim(platz|zimmer)?\b"
              r"|immatrikulations?bescheinigung|studienbescheinigung|immatrikuliert|student (housing|residence|dorm)"
              r"|students only|(only|exclusively) (for|to) students|\bfür (student|studierende)"
              rf"|{_ONLY}(student|studierende)|auf (die bedürfnisse (von |der )?)?(student|studierende)\S* (zugeschnitten|ausgerichtet)")
_JUST_SUITS_BEFORE = re.compile(r"\b(ideal|geeignet|eignet|perfekt|optimal|bestens|empfehlenswert|interessant|attraktiv"
                                r"|vorrangig|bevorzugt|gerne?\b|lage\b|auch\b|ggf|gegebenenfalls|falls|davon \d+)[^.!?\n]*$")
_JUST_SUITS_AFTER = re.compile(r"^\S*\s+(\S+\s+){0,2}(geeignet|eignet|eignen|ideal|interessant|attraktiv|perfekt|optimal)"
                               r"|^\S*\s*\((bei|für|falls) ")  # "Immatrikulationsbescheinigung (bei Studenten)"


def only_for(rx: re.Pattern, s: str) -> bool:
    """The flat is kept for that group, not just said to suit it: "Seniorenwohnung", "nur für Studierende",
    "auf die Bedürfnisse von Senior:innen zugeschnitten"; not "ideal für Senioren", "für Studenten geeignet",
    "auch als Seniorenwohnung", "ein Quartier mit 1.000 Wohnungen, davon 78 speziell für Senior:innen"."""
    for m in rx.finditer(s):
        before, after = s[max(0, m.start() - 40): m.start()].lower(), s[m.end(): m.end() + 40].lower()
        if _JUST_SUITS_BEFORE.search(before) or _JUST_SUITS_AFTER.search(after):
            continue
        if m.group().lower().startswith("für") and re.match(r"\w*\s*:", after):  # "Für Studenten: ist möglich, wenn ..."
            continue
        return True
    return False


NACHMIETER = _rx(r"nachmieter")
ABLOESE = _rx(r"ablöse|abstandszahlung|\babstand\b|\d{3,5} ?(€|euro) für (die |das |den )?\(?"
              r"(möbel|küche|einbauküche|couch|coach|sofa|bett|einrichtung)"
              # "die Küche (Kühlschrank, Herd), TV-Wand ... für eine Summe von 2000€ bei der Schlüsselübergabe zu bezahlen"
              r"|(möbel|küche|einrichtung)[^.!?\n]{0,200}?\b(summe|betrag|pauschale) von (ca\.? |rund )?\d[\d.]{2,5} ?(€|euro)")
EMAIL = _rx(r"[\w.+-]+@[\w-]+\.[a-z]{2,}")
# The rent asked covers the Nebenkosten too: "in der Miete sind alle Kosten enthalten", "Pauschalmiete",
# "Miete inkl. Nebenkosten", "Nebenkosten sind in der Miete enthalten", "all bills included".
ALL_IN = _rx(r"pauschalmiete|inklusivmiete|all[- ]?inclusive|\ball[- ]in\b|alles inklusive"
             r"|in der (warm|kalt)?miete sind (alle|sämtliche) (neben|betriebs)?kosten"
             r"|\b(miete|mietpreis|preis) (ist |versteht sich )?(inkl\.?|inklusive) (aller |sämtlicher )?(neben|betriebs)kosten"
             r"|(neben|betriebs)kosten (sind )?(bereits )?(in der miete|im (miet)?preis) (enthalten|inbegriffen|inklusive)"
             r"|\b(ist|als) (eine )?(warm|pauschal)miete\b|\b(all )?(bills|utilities) (are )?included")

SCAM_PATTERNS = [
    (3, "asks for money up front", _rx(
        r"western union|moneygram|paysafe|bitcoin|krypto|crypto"
        r"|kaution (vorab|im voraus|vor (der )?besichtigung|vor (der )?schlüsselübergabe)"
        r"|deposit (first|before|in advance|up ?front)|vorab (überweisen|zahlen)|anzahlung")),
    (3, "keys by post / no viewing", _rx(
        r"schlüssel\w* (per|mit der|via) (post|dhl|kurier)|keys? (by|via|through) (post|mail|courier|dhl)"
        r"|keine besichtigung|no viewing|without (a )?viewing|besichtigung (ist )?(leider )?nicht möglich")),
    (3, "charges a viewing/reservation fee", _rx(
        r"besichtigungsgebühr|reservierungsgebühr|bearbeitungsgebühr|viewing fee|reservation fee")),
    (2, "landlord says they are abroad", _rx(
        r"(bin|lebe|wohne|arbeite|befinde mich) (\w+ )?(derzeit |zur ?zeit |momentan |gerade )?im ausland"
        r"|\babroad\b|\bout of (the )?country\b|missionar|missionary")),
    (2, "mentions Airbnb/Booking (common payment scam)", _rx(r"airbnb|booking\.com")),
    (1, "wants to move to WhatsApp/Telegram", _rx(r"whatsapp|telegram")),
]

WBS_RX = _rx(r"\bwbs\b|wohnberechtigungsschein")


def mentions_wbs_required(s: str) -> bool:
    for m in WBS_RX.finditer(s):
        before, after = s[max(0, m.start() - 30): m.start()].lower(), s[m.end(): m.end() + 30].lower()
        # "ohne WBS", "keine WBS-Wohnung", "WBS nicht erforderlich"; not "WBS erforderlich. Keine Haustiere"
        if (re.search(r"\b(ohne|kein\w*)\b[^.!?\n]*$", before)
                or re.search(r"^[^.!?\n]*nicht (erforderlich|notwendig|nötig|benötigt)", after)):
            continue
        ctx = before + s[m.start(): m.end()].lower() + after
        if re.search(r"erforderlich|notwendig|nötig|benötigt|vorausgesetzt|zwingend|pflicht|nur mit|mit (einem )?wbs"
                     r"|wbs[- ]?\d{2,3}|wbs bis (zu )?\d|wbs-?berechtig|wbs-?wohnung", ctx):
            return True
    return False


def mentions_sublet(s: str) -> bool:
    """The flat is offered as a sublet ("möchte meine Wohnung untervermieten", "zur
    Untermiete"), not just the landlord's terms ("Untervermietung nicht gestattet")."""
    for m in SUBLET.finditer(s):
        before = re.split(r"[.!?\n,;:]", s[max(0, m.start() - 40): m.start()])[-1]
        after = re.split(r"[.!?\n,;:]", s[m.end(): m.end() + 40])[0]
        if not SUBLET_TERMS.search(f"{before} {after}"):
            return True
    return False


def mentions_tenant_fee(s: str) -> bool:
    for m in re.finditer(r"provision|courtage|maklergebühr", s, re.I):
        ctx = s[max(0, m.start() - 30): m.end() + 20].lower()
        if not re.search(r"frei|kein|ohne|nicht|vermieter (zahlt|trägt)|bestellerprinzip", ctx):
            return True
    return False


def _place_in_title(title: str, places: list[str]) -> str | None:
    """The first of `places` named as a location in the title: "Berlin-Spandau",
    "in Spandau", or leading the title; not "ab Mitte Oktober" or "nahe Grunewald"."""
    t = title.lower()
    return next((p for p in places if re.search(rf"(berlin[- ]|\bin |^\W*){re.escape(p.lower())}\b", t)), None)


def _area_names(cfg: dict) -> list[str]:
    """Neighbourhoods in the area or on its edge."""
    return [*cfg["area"]["names"], *cfg["area"].get("edge_names", [])]


def _other_district_in_title(title: str, cfg: dict) -> str | None:
    """A Berlin district outside the area and its edge named in the title, unless
    the title also names one of those ("Wilmersdorf/Schöneberg border" is fine)."""
    t = title.lower()
    for excluded in cfg["area"].get("exclude_names", []):
        if re.search(rf"\b{re.escape(excluded.lower())}\b", t):
            return excluded
    if _named(t, _area_names(cfg)):
        return None
    wanted = {n.lower() for n in _area_names(cfg)}
    return _place_in_title(title, [d for d in BERLIN_DISTRICTS if d.lower() not in wanted])


def _label(listing: Listing, remove: list[str]) -> str:
    """The portal's neighbourhood label and address, minus names too broad to count."""
    label = f"{listing.district or ''} {listing.address or ''}".lower()
    for name in [*BROAD_BOROUGHS, *(n.lower() for n in remove)]:
        label = label.replace(name, "")
    return label


def _named(text: str, names: list[str]) -> str | None:
    """The first of `names` in `text` (lower case), as a word of its own."""
    return next((n for n in names if re.search(rf"\b{re.escape(n.lower())}\b", text)), None)


def _all_named(text: str, names) -> list[str]:
    """Each of `names` in `text` (lower case), as a word of its own and not only as part of a
    longer one of them: "Charlottenburg-Nord" names that, not Charlottenburg too. Longest first."""
    found = []
    for name in sorted(names, key=len, reverse=True):
        rx = rf"\b{re.escape(name.lower())}\b"
        if re.search(rx, text):
            found.append(name)
            text = re.sub(rx, " ", text)
    return found


# Boroughs named after one of their neighbourhoods: a label that names another place as well
# ("Pankow Prenzlauer Berg", "Mitte Wedding") is about that one.
BOROUGH_NAMES = ["Mitte", "Pankow", "Reinickendorf", "Spandau", "Lichtenberg", "Neukölln"]


def placement(listing: Listing, cfg: dict) -> tuple[str, str | None]:
    """Where the listing is: "in" the area, on its "edge", "out"side both, or
    "unknown"; and the postcode or place that says so. By postcode; without one,
    by the portal's neighbourhood label, else a Berlin place named in the title."""
    area = cfg["area"]
    z = listing.zip_code
    if z:
        return ("in" if z in area["zip_codes"] else "edge" if z in area.get("edge_zip_codes", []) else "out"), z
    known = {n.lower() for n in _area_names(cfg)}
    places = {**{p: "out" for p in BERLIN_PLACES if p.lower() not in known},
              **{n: "edge" for n in area.get("edge_names", [])}, **{n: "in" for n in area["names"]}}
    named = _all_named(_label(listing, area.get("exclude_names", [])), places)
    named = [n for n in named if n not in BOROUGH_NAMES] or named
    for kind in ("in", "edge", "out"):
        name = next((n for n in named if places[n] == kind), None)
        if name:
            return kind, name
    name = _place_in_title(listing.title or "", [p for p, kind in places.items() if kind == "out"])
    return ("out", name) if name else ("unknown", None)


STREET_ALIASES = {"kudamm": "kurfuerstendamm"}


def street_key(s: str) -> str:
    """Spelling-proof street name: "Kantstr." / "Kantstrasse" -> "kantstrasse", "Ku’damm" -> "kurfuerstendamm"."""
    s = s.lower().replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    s = re.sub(r"['‘’`´]", "", s)
    s = re.sub(r"str(asse\b|\.|\b)", "strasse", s)
    s = " ".join(re.sub(r"[-\s]+", " ", s).split())
    return re.sub(r"\b\w+\b", lambda m: STREET_ALIASES.get(m.group(0), m.group(0)), s)


def on_street(listing: Listing, streets) -> str | None:
    """Which of `streets` the listing is on. The street is taken from the address;
    without one, from the title, when it says the flat is there ("Wohnung am
    Ku'damm", not "nahe Kudamm"). "Neue Kantstraße" is not Kantstraße."""
    street = street_of(listing.address)
    where = street_key(street) if street else street_key(listing.title or "")
    for name in streets:
        n = re.escape(street_key(name))
        if re.search(rf"^{n}\b" if street else rf"\b(am|an der|in der|in|auf dem|on|at) {n}\b", where):
            return name
    return None


def bare_total(listing: Listing) -> bool:
    """ImmoScout24's Gesamtmiete is the Kaltmiete plus the Nebenkosten and heating the ad lists. When it's
    no more than the Kaltmiete, the ad left those out (or got them wrong), so it doesn't say the warm rent:
    unless the text does, or says the rent is all-in, it's estimated like a cold rent."""
    return (listing.source == "immoscout" and listing.warm_rent is not None and listing.cold_rent is not None
            and listing.warm_rent <= listing.cold_rent)


def street_budget(listing: Listing, cfg: dict) -> tuple[float, str | None]:
    """The warm-rent budget for the listing, and the street it's on if that's one
    of `street_max_warm_rent`."""
    s = cfg["search"]
    budgets = s.get("street_max_warm_rent") or {}
    street = on_street(listing, budgets)
    return (budgets[street], street) if street else (s["max_warm_rent"], None)


ORANGE_NOTE = "heads-up: in the orange area"  # edge_zip_codes / edge_names
ESTIMATE_WITHIN = 40  # € off, or less, for half the ads that list both rents, at extra_costs_base/_per_sqm (config.toml)


def _times_size(listing: Listing) -> str:
    """The size a rate a m² was multiplied by, for a note: the ad's, or the 50 m² taken when it gives none."""
    return f"{listing.size_sqm:.0f} m²" if listing.size_sqm else "an assumed 50 m²"


def tier(listing: Listing, verdict: Verdict, cfg: dict, near_work: bool = False) -> str | None:
    """Which tab a flat that passes the rules goes on: "match" in the red area (zip_codes) with
    wanted_rooms or more, "good" in the red with fewer (or an unknown number) or in the orange
    (edge_zip_codes) with enough. None if it doesn't pass, or it's in the orange with fewer rooms
    (or an unknown number): too little for too far out, so it isn't shown at all (web.payload),
    pushed or applied to, unless you applied to it. `near_work`: it's close to a [bonus] daily
    place with boost = true (rating.boost), so in the orange it goes a tier up, like one in the red."""
    if not verdict.ok:
        return None
    roomy = (listing.rooms or 0) >= cfg["search"].get("wanted_rooms", 0)
    kind = placement(listing, cfg)[0]
    if kind == "edge" and near_work:
        kind = "in"
    return {("in", True): "match", ("in", False): "good",
            ("edge", True): "good"}.get((kind, roomy))


def evaluate(listing: Listing, cfg: dict, final: bool = True) -> Verdict:
    """`final=False` is the cheap pre-check on search-result data, before
    fetching the detail page; unknown fields pass. A listing it rejects never
    gets its detail page loaded, so if the search showed a rent (ImmoScout the
    cold, WG-Gesucht the warm), that rent is then judged as it would be on the
    detail page: a furnished flat at 960 € cold is over budget too (warm
    estimated from the cold rent, at precheck_extra_costs_per_sqm: on the low
    side, so that a flat isn't dropped on a guess before its real warm rent is
    known). Kleinanzeigen's listed price can be either, so it isn't. Rejected
    listings are stored, so they aren't loaded again, but never shown
    (`--rejected` lists them)."""
    v = _evaluate(listing, cfg, final)
    if not final and not v.ok and (listing.warm_rent is not None or listing.cold_rent is not None):
        v = _evaluate(listing, cfg, final=True, precheck=True)
    return v


def _evaluate(listing: Listing, cfg: dict, final: bool, precheck: bool = False) -> Verdict:
    s, sig = cfg["search"], listing.signals
    v = Verdict()
    title, desc = listing.title or "", listing.description or ""
    blob = f"{title}\n{desc}"

    kind, place = placement(listing, cfg)
    where = f"{place} {listing.district or ''}".strip() if listing.zip_code else place
    if kind == "out":
        v.reject(f"outside the area ({where})", "avoid")
    elif kind == "edge":  # see tier
        v.notes.append(ORANGE_NOTE)
    elif kind == "unknown":
        v.reject(f"location unclear ({listing.district or 'none given'})", "area")

    # --- rent
    bare = bare_total(listing)
    warm = None if bare else listing.warm_rent
    if warm is not None and sig.get("heating_left_out"):  # see sources/immoscout.py
        heating = round((listing.size_sqm or 50) * s["heating_per_sqm"])
        v.notes.append(f"warm rent estimated: {warm:.0f} € Gesamtmiete + ~{heating} € heating "
                       f"({s['heating_per_sqm']:g} €/m² × {_times_size(listing)})")
        warm += heating
    if warm is None and final:
        stated = warm_from_text(desc)
        if stated and stated >= (listing.cold_rent or 0):
            warm = stated
            v.notes.append("warm rent taken from the description")
    if warm is None and bare and ALL_IN.search(blob):
        warm = listing.cold_rent
        v.notes.append("all-in rent, says the ad (its Gesamtmiete is the Kaltmiete, no Nebenkosten listed)")
    if warm is None and final and listing.cold_rent:
        base, rate = (0, s["precheck_extra_costs_per_sqm"]) if precheck else (s["extra_costs_base"], s["extra_costs_per_sqm"])
        warm = round(listing.cold_rent + base + (listing.size_sqm or 50) * rate)
        how = f"{base:g} € + " * bool(base) + f"{rate:g} €/m² × {_times_size(listing)}, " + (
            "low until the ad is loaded" if precheck else f"typically ±{ESTIMATE_WITHIN} €")
        v.notes.append(f"warm rent estimated: {listing.cold_rent:.0f} € cold + ~{warm - round(listing.cold_rent)} € "
                       f"Nebenkosten ({how})")
    v.warm = warm
    # Over budget is out: over a street's own budget on that street (street_max_warm_rent), else
    # over max_warm_rent. The sources search up to the highest of these (Source.fetch_cap), so
    # what that brings in elsewhere is rejected before its detail page is loaded.
    cap, street = street_budget(listing, cfg)
    if street:
        v.notes.append(f"on {street}: budget {cap:g} € warm")
    listed = listing.cold_rent if listing.cold_rent is not None else sig.get("list_price")
    if warm is not None and warm > cap:
        v.reject(f"{warm:.0f} € warm > {cap:g} €", "budget")
    elif warm is None and not final and (listed or 0) > cap:
        v.reject(f"{listed:.0f} € > {cap:g} €, before the Nebenkosten", "budget")
    elif warm is None and final:
        v.reject("no rent stated", "no_rent")

    if listing.size_sqm and listing.size_sqm < s["min_size_sqm"]:
        v.reject(f"{listing.size_sqm:g} m² < {s['min_size_sqm']} m²", "size")
    if listing.rooms and listing.rooms < s["min_rooms"]:
        v.reject(f"{listing.rooms:g} rooms < {s['min_rooms']}", "rooms")
    elif listing.rooms and listing.rooms < s.get("wanted_rooms", 0):  # see tier
        v.notes.append(f"heads-up: only {listing.rooms:g} room{'s' * (listing.rooms != 1)}")

    # --- not a normal long-term rental
    if sig.get("swap_only") or SWAP_TITLE.search(title) or SWAP_TEXT.search(desc):
        v.reject("swap offer (Wohnungstausch)", "swap")
    if NOT_A_FLAT.search(title):
        v.reject("not a flat (cellar / parking / commercial)", "not_flat")
    elsewhere = _other_district_in_title(title, cfg)
    if elsewhere:
        v.reject(f"title says it's in {elsewhere}", "district")
    if WANTED_TITLE.search(title):
        v.reject("wanted ad, not an offer", "wanted")
    if WG_TITLE.search(title) or WG_TEXT.search(desc):
        v.reject("room in a shared flat (WG)", "wg")
    if sig.get("temporary") or TEMP_TITLE.search(title) or TEMP_TEXT.search(desc):
        v.reject("temporary / sublet", "temporary")
    elif mentions_sublet(desc):
        v.reject("sublet: the lease would be with the tenant, not the landlord", "temporary")
    if not s["include_senior_housing"] and only_for(SENIOR, blob):
        v.reject("senior housing (age-restricted)", "senior")
    if not s["include_student_housing"] and only_for(STUDENT, blob):
        v.reject("student housing", "student")
    if sig.get("furnished") or FURNISHED.search(blob):
        if s["reject_furnished"]:
            v.reject("furnished (in Berlin nearly always short-term and overpriced)", "furnished")
        else:
            v.notes.append("furnished")
    elif sig.get("part_furnished") or PART_FURNISHED.search(blob):
        v.notes.append("partly furnished")

    # Either counts: inberlinwohnen's field says "nicht erforderlich" on flats titled "WBS 220 erforderlich".
    if listing.wbs_required or mentions_wbs_required(blob):
        if s["have_wbs"]:
            v.notes.append("WBS required")
        else:
            v.reject("WBS required", "wbs")
    if sig.get("members_only"):
        if s["coop_member"]:
            v.notes.append("co-op members only")
        else:
            v.reject("co-op members only", "members")

    # --- sketchiness
    if not listing.trusted:
        _scam_checks(listing, v, s, final)
        if v.score >= s["scam_threshold"]:
            v.reject("looks like a scam: " + "; ".join(v.flags), "scam")

    # --- neutral notes
    if NACHMIETER.search(blob):
        v.notes.append("Nachmieter ad: the landlord still has to accept you")
    if ABLOESE.search(blob) or sig.get("abloese"):
        amount = f" of {sig['abloese']:.0f} €" if sig.get("abloese") else ""
        v.notes.append(f"asks for Ablöse{amount} (paying the old tenant for furniture/kitchen)")
    if sig.get("is24_plus_until"):
        v.notes.append(f"ImmoScout Plus members only until {sig['is24_plus_until']}")
    if sig.get("verified_landlord"):
        v.notes.append("identity-verified landlord")
    told = sig.get("address_told")  # the ad hid it; a landlord's message said it (told.py)
    if told:
        v.notes.append(f"address from {told['by']}'s message: {street_of(listing.address)}")
    if sig.get("viewing"):  # ... and that the viewing is a crowd's
        v.notes.append(f"heads-up: {sig['viewing']}")
    if listing.private:  # no company behind the ad: on the card's Cons, in bold unless verified (see ui.html)
        v.notes.append("private landlord" + ("" if sig.get("verified_landlord") else ", identity not verified"))

    v.ok = not v.reasons
    return v


def _scam_checks(listing: Listing, v: Verdict, s: dict, final: bool) -> None:
    sig = listing.signals
    blob = f"{listing.title}\n{listing.description}"

    if final and listing.photos is not None:
        if listing.photos == 0:
            v.reject("no photos", "photos")
        elif listing.photos == 1:
            v.flag(1, "only one photo")
    for points, message, pattern in SCAM_PATTERNS:
        if pattern.search(blob):
            v.flag(points, message)
    if listing.private and EMAIL.search(listing.description or ""):
        v.flag(1, "e-mail address in the text (wants to move off-platform)")
    if mentions_tenant_fee(blob) or sig.get("broker_fee"):
        v.flag(1, "mentions a broker fee (tenants rarely owe one since 2015)")
    if v.warm and listing.size_sqm:
        per_sqm = v.warm / listing.size_sqm
        if per_sqm < s["suspicious_below_eur_sqm"]:
            v.flag(2, f"unusually cheap: {per_sqm:.1f} €/m² warm")
    if listing.rooms and listing.size_sqm and listing.size_sqm / listing.rooms < 8:
        v.flag(2, f"implausible: {listing.rooms:g} rooms in {listing.size_sqm:g} m²")
    if sig.get("negotiable"):
        v.flag(1, "rent marked as negotiable (VB)")
    if listing.private:
        # As old as it was when the ad went up, so a recheck weeks later still sees it as new
        made, posted = to_date(sig.get("account_since")), to_date(listing.published) or date.today()
        age = (posted - made).days if made else None
        if age is not None and age < s["new_account_days"]:  # made for this ad: dropped
            v.flag(s["scam_threshold"], f"seller account is {age} days old")
        elif age is not None and age < 30:
            v.flag(2, f"seller account is {age} days old")
        age = days_since(sig.get("created"))
        if age is not None and age > 180:
            v.flag(1, f"online for {age} days")
        city = (sig.get("provider_city") or "").strip()
        if city and city.lower() not in ("berlin", "potsdam"):
            v.flag(1, f"private landlord based in {city}")
