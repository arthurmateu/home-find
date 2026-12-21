"""The family page (casa.admou.se): a read-only page in Brazilian Portuguese to follow the flats
you've applied to, on a phone.

homefind builds it here as plain files and uploads them to the web server with rsync, so the
page keeps working while this PC is off, and nothing on the internet can reach the real app.
Only what _entry picks out goes on the page. It lives under a long random path: the private
link. See casa.html for the page, and casa-setup.sh for the server's side.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import date, datetime
from pathlib import Path

from . import geo, messenger, net, rating, replies, web
from .store import Row, Store
from .util import stamp

log = logging.getLogger("homefind")
HERE = Path(__file__).parent
PHOTO_GAP_SECONDS = 0.5   # between two photos fetched from the portals
POKE_DELAY_SECONDS = 20   # after a change on your page, in case more follow
MAP_PICTURE = "map.webp"  # in data/casa/: a picture of the area, under Como ler (see build)
PIN_GRID = (0.003, 0.005)  # map pins are rounded to this, in degrees of latitude and longitude: about 330 m
# Booked viewings, ones gone to, invitations, then ones you asked to move: their own section, on top of the page (casa.html)
UP_TOP = {"viewing": 0, "went": 1, "invited": 2, "again": 3}
QUIET_DAYS, GONE_DAYS, VIEWING_DAYS = 5, 1, 7  # as ui.html's: when an application closes by itself (see where)

# What rating.py and rules.py write (the start of it), in the page's words; None: known, but not for the page.
# Whatever isn't here stays off the page, so a street, a station or a link in the English can't get onto it.
# In Portuguese, keeping the German terms for what its reader knows from renting in Germany.
SAID = [
    # the points under a score
    (r"([\d.]+) €/m² warm", r"\1 €/m² warm"),
    (r"(\d+) % under budget", r"\1% abaixo do orçamento"),
    (r"(\d+) % over budget", r"\1% acima do orçamento"),
    (r"(\d+) % below the going rate", r"\1% abaixo do preço de mercado"),
    (r"good deal: (\d+) % below", r"Bom negócio: \1% abaixo do preço de mercado"),
    (r"([\d.]+) m²", r"Tamanho de \1 m²"),
    (r"([\d.]+) rooms", r"\1 Zimmer"),
    (r"posted |first seen ", "Anúncio recente"),
    (r"(\d+) photo", r"\1 fotos"),
    (r"municipal / co-op landlord", "Dono municipal ou Genossenschaft"),
    (r"verified landlord", "Dono verificado"),
    (r"detailed description", "Descrição detalhada"),
    (r"in the old area", "Na região preferida"),
    (r"on [^:]+$", "Numa rua de que gosto"),
    (r"work:? ~?(\d+) min (walk|on foot)", r"Trabalho a \1 min a pé"),
    (r"work:? ~?(\d+) min by (public )?transport", r"Trabalho a \1 min de transporte público"),
    (r".+ ~?(\d+) min (walk|on foot)", r"Lugar frequente a \1 min a pé"),
    (r".+ ~?(\d+) min by (public )?transport", r"Lugar frequente a \1 min de transporte público"),
    (r"scam warning signs", "Sinais de alerta"),
    (r"warm rent is an estimate", "Warmmiete estimada"),
    # the chips that go with them
    (r"balcony", "Varanda"),
    (r"fitted kitchen", "Einbauküche"),
    (r"lift", "Elevador"),
    (r"Altbau", "Altbau"),
    (r"garden", "Jardim"),
    (r"floor (\d+) of (\d+)", r"\1º andar de \2"),
    (r"floor (\d+)", r"\1º andar"),
    (r"top floor", "Último andar"),
    (r"(Hinterhaus|Seitenflügel|Quergebäude|Gartenhaus)", r"\1"),  # the page explains these: they're very Berlin
    (r"faces the courtyard", "Virado para o pátio"),
    (r"semi-basement", "Souterrain"),
    (r"no kitchen", "Sem Einbauküche"),
    (r"(A\d+|motorway) (\d+) m$", r"Autobahn a \2 m"),
    (r"avoid\? ", "Talvez numa rua que prefiro evitar"),  # the street's name stays off the page
    (r"avoid: ", "Numa rua que prefiro evitar"),
    (r"rent \+([\d.]+) % a year", r"Aluguel sobe \1% por ano"),
    (r"Staffelmiete", "Staffelmiete: o aluguel sobe todo ano"),
    (r"Indexmiete", "Indexmiete: o aluguel sobe com a inflação"),
    (r"no address", "Sem endereço no anúncio"),
    (r"only (\d+) photos", r"Só \1 fotos"),
    (r"round figures", "Valores redondos no anúncio"),
    (r"the site hasn't verified who the landlord is", "O site não verificou quem é o dono"),
    (r"ratings hidden", "Imobiliária esconde as avaliações"),
    (r"rated ([\d.]+)★", r"Imobiliária com \1★ no ImmoScout24"),
    (r"too residential\?", "Talvez bem residencial"),
    (r"too residential", "Região bem residencial"),
    # the notes
    (r"heads-up: only ([\d.]+) room", r"Só \1 Zimmer"),
    (r"heads-up: in the orange area", "Na região de segunda escolha"),
    (r"heads-up: mass viewing", "Visita coletiva"),
    (r"address from", None),
    (r"Nachmieter", "Nachmieter: o dono ainda precisa aceitar"),
    (r"asks for Ablöse", "Pede Ablöse"),
    (r"warm rent estimated", "Warmmiete estimada"),
    (r"all-in rent", "Aluguel com tudo incluído"),
    (r"partly furnished", "Parcialmente mobiliado"),
    (r"furnished", "Mobiliado"),
    (r"WBS", "Precisa de WBS"),
    (r"co-op members", "Só para sócios da Genossenschaft"),
    (r"ImmoScout Plus members", "Só para assinantes Plus, por enquanto"),
    (r"identity-verified landlord", "Dono verificado"),
    (r"warm rent taken from|on [^:]+: budget|same rent/size/postcode|new on \w+, same", None),
    # the scam signs
    (r"only one photo", "Só uma foto"),
    (r"e-mail address in the text", "E-mail no texto do anúncio"),
    (r"mentions a broker fee", "Menciona Provision"),
    (r"unusually cheap", "Preço baixo demais"),
    (r"implausible", "Cômodos e tamanho não batem"),
    (r"rent marked as negotiable", "Aluguel negociável"),
    (r"seller account is", "Conta nova do anunciante"),
    (r"online for", "No ar há muito tempo"),
    (r"private landlord based in", "Dono mora em outra cidade"),
    (r"asks for money up front", "Pede dinheiro adiantado"),
    (r"keys by post", "Chaves pelo correio ou sem visita"),
    (r"charges a viewing", "Cobra taxa de visita ou reserva"),
    (r"landlord says they are abroad", "Dono diz que está no exterior"),
    (r"mentions Airbnb", "Menciona Airbnb ou Booking"),
    (r"wants to move to WhatsApp", "Quer ir para WhatsApp ou Telegram"),
    (r"private landlord", "Dono particular"),
]
WALK = {rating.RAIL: "U/S-Bahn", rating.STOP: "Ônibus ou Tram", rating.SHOP: "Supermercado", rating.GREEN: "Parque ou lago"}
HEADS_UP = re.compile(r"heads-up|Nachmieter|asks for Ablöse|warm rent estimated|furnished|partly furnished|WBS|co-op")  # as in ui.html
NICE = re.compile(r"ImmoScout Plus|identity-verified")
_unsaid: set[str] = set()  # told about once each


def enabled(cfg: dict) -> bool:
    return all(cfg["casa"][k] for k in ("host", "remote_dir", "url"))


def _token(store: Store) -> str:
    token = store.meta_get("casa_token")
    if not token:
        token = secrets.token_urlsafe(24)
        store.meta_set("casa_token", token)
    return token


def link(cfg: dict, store: Store) -> str:
    return f"{cfg['casa']['url'].rstrip('/')}/{_token(store)}/"


def _root(cfg: dict) -> Path:
    return Path(cfg["run"]["db_path"]).parent / "casa"


def new_link(cfg: dict, store: Store) -> None:
    """Replaces the private link; the next upload takes the old one off the server."""
    old, site = _token(store), _root(cfg) / "site"
    store.meta_set("casa_token", secrets.token_urlsafe(24))
    if (site / old).exists():
        (site / old).rename(site / _token(store))


def _phone_sized(url: str) -> str:
    """ImmoScout24's photo addresses say the size; the others' are fine as they are."""
    return re.sub(r"/resize/\d+x\d+>?/", "/resize/800x600/", url)


def _photo(url: str, folder: Path, known: dict) -> str | None:
    """The file name of the page's copy of a photo, fetched the first time, so that it outlives
    the ad. `known` remembers them by address (None: the site doesn't have it any more)."""
    if url in known and (known[url] is None or (folder / known[url]).exists()):
        return known[url]
    try:
        got = net.photo(url)
    except OSError:  # tried again at the next build
        return None
    finally:
        time.sleep(PHOTO_GAP_SECONDS)
    if not got:
        known[url] = None
        return None
    body, extension = got
    known[url] = hashlib.sha1(body).hexdigest()[:16] + extension
    (folder / known[url]).write_bytes(body)
    return known[url]


def _photos(listing, folder: Path, known: dict, most: int) -> list[str]:
    names: list[str] = []
    for url in listing.photo_urls():
        if len(names) == most:
            break
        name = _photo(_phone_sized(url), folder, known)
        if name and name not in names:
            names.append(name)
    return names


def _said(text: str) -> str | None:
    """`text` in the page's words; None if it isn't for the page (see SAID)."""
    for pattern, words in SAID:
        m = re.match(pattern, text)
        if m:
            return words and re.sub(r"(\d)\.(\d)", r"\1,\2", m.expand(words))
    shape = re.sub(r"\d+", "#", text)
    if shape not in _unsaid:
        _unsaid.add(shape)
        log.info("family page: left out, no Portuguese for it in casa.SAID: %s", shape)
    return None


def _part(p: rating.Part) -> str | None:
    """A line under the score. What's within walking distance is said by its kind, not its name."""
    walk = re.search(r", (\d+) min walk$", p.label)
    if walk and p.points in WALK:
        return f"{WALK[p.points]} a {walk.group(1)} min a pé"
    return _said(p.chip or p.label)


def _chips(verdict, parts: list[rating.Part]) -> dict[str, list[str]]:
    """The notes on the card, in the web UI's rows: Atenção its Cons (scam signs first), Tem its Pros, Bom saber its Info."""
    heads = [_said(flag) or "Sinal de alerta" for flag in verdict.flags]
    nice, info = [], []
    for p in parts:
        if p.chip:
            (nice if p.points > 0 else heads).append(_part(p))
    for note in verdict.notes:
        plus = re.match(r"ImmoScout Plus members only until (\S+)", note)
        if not (plus and plus.group(1) < date.today().isoformat()):  # that's over
            (heads if HEADS_UP.match(note) else nice if NICE.match(note) else info).append(_said(note))
    return {name: list(dict.fromkeys(filter(None, group))) for name, group in (("heads", heads), ("nice", nice), ("info", info))}


def _sent(flat: list[Row]) -> str:
    """When you first applied for the flat ("" if that wasn't kept)."""
    return min((r.applied_at for r in flat if r.applied_at), default="")


def _answers(r: dict) -> bool:
    """An answer from a person (or a no or an invitation from a machine), as ui.html's answers()."""
    return r["kind"] in ("booked", "viewing", "turned_down") or (r["kind"] in ("asks", "reply") and not r["automatic"])


SET_BY = {"replied": lambda r: _answers(r) and r["kind"] in ("asks", "reply"), "invited": lambda r: r["kind"] == "viewing",
          "viewing": lambda r: r["kind"] == "booked", "turned_down": lambda r: r["kind"] == "turned_down"}


def _days(iso: str | None) -> float:
    return (datetime.now() - datetime.fromisoformat(iso)).total_seconds() / 86400 if iso else 0


def where(flat: list[Row], state: dict, said: list[dict], on: dict) -> str | None:
    """Where the application stands, as your Applied tab works it out (ui.html's track(): keep the two alike).
    Its stage, or: "went" (its viewing's time is past), "again" (you asked for another time), or closed by itself:
    "no_answer" (none in QUIET_DAYS, or GONE_DAYS after the ad went), "quiet" (no news in QUIET_DAYS since the
    last, or GONE_DAYS after the ad went with none since it did; before an invitation), "after_viewing", "after_invite" or "no_new_time" (VIEWING_DAYS on with no news). `state` is
    web._state's, `said` replies.for_flat's, `on` web._on_is24's."""
    s = state["stage"]
    if s in ("got_it", "turned_down", "withdrawn"):
        return s
    applied = state["applied_at"] or flat[0].first_seen
    news = [r for r in said if _answers(r) or r["kind"] == "unread"]
    set_by = next((r for r in said if s in SET_BY and SET_BY[s](r)), None)  # newest first
    stage_at = set_by["at"] if set_by else state["stage_at"]
    last = max(filter(None, [applied, stage_at, *(r["at"] for r in news)]), default=None)
    quiet = _days(last) >= QUIET_DAYS
    gone = state["gone"] and _days(state["gone_at"]) >= GONE_DAYS and not (last and last > state["gone_at"])
    if s in (None, "", "replied") and (gone or quiet):  # an invitation or a viewing goes by VIEWING_DAYS below
        return "quiet" if s or news else "no_answer"
    again = on["viewing_state"] == "RESCHEDULE" and s in ("invited", "viewing")
    seen = max(filter(None, [last, on["viewing_on"], again and on["wrote"]]), default=None)
    if s in ("viewing", "invited") and _days(seen) >= VIEWING_DAYS:
        return "no_new_time" if again else "after_viewing" if s == "viewing" else "after_invite"
    if again:
        return "again"
    if s == "viewing" and on["viewing_on"] and on["viewing_on"] < stamp():
        return "went"
    return s


def _entry(flat: list[Row], cfg: dict, places: dict, trips: dict, folder: Path, known: dict, mail: dict,
           read_on_is24: str | None, on_is24: dict) -> dict:
    """Everything the page gets to know about a flat. No address, title, landlord, link or text from the
    ad, and nothing about your application but its date, how far it got and the day of the last answer
    (not who from, nor what it said): the page is public to whoever has the link."""
    row, listing = flat[0], flat[0].listing
    place = geo.locate(listing, places)
    # The ones that are an answer (they'd move the stage on): a no from a no-reply address is one, "we got your
    # request" isn't, nor a message on ImmoScout24 nobody's read yet.
    answers = [r["at"] for r in replies.for_flat(mail, [r.listing.key for r in flat])
               if replies.stage_for(r["kind"], bool(r["automatic"]))]
    said = replies.for_flat(mail, [r.listing.key for r in flat], read_on_is24)
    rent = row.verdict.warm or listing.warm_rent
    score, parts = rating.rate(listing, row.verdict, row.first_seen, cfg, place=place, trips=trips)
    return {
        "score": score,
        "band": rating.band(score),
        "why": sorted(([p.points, t] for p in parts if p.points and (t := _part(p))), key=lambda w: -w[0]),
        **_chips(row.verdict, parts),
        "id": hashlib.sha1(listing.key.encode()).hexdigest()[:10],
        "area": geo.locality(listing, place) or "Berlim",
        "rooms": listing.rooms,
        "size": round(listing.size_sqm) if listing.size_sqm else None,
        "rent": round(rent) if rent else None,
        "approx": row.verdict.warm_estimated,  # worked out from the cold rent, or with the heating added
        "applied": _sent(flat)[:10] or None,
        "stage": where(flat, web._state(flat), said, web._on_is24(on_is24, flat)),  # as on your Applied tab
        "replied": max(answers)[:10] if answers else None,  # the day of the last answer (replies.py), a known one
        "online": row.gone is None,  # flat[0] is one that's online, if any is (see web.flats)
        "pin": place and [round(round(place[k] / g) * g, 4) for k, g in zip(("lat", "lon"), PIN_GRID)],
        "photos": _photos(listing, folder, known, int(cfg["casa"]["max_photos"])),
    }


def snapshot(cfg: dict, store: Store, folder: Path, known: dict) -> dict:
    """What the page shows: viewings and invitations first (UP_TOP), then the rest, each latest application first."""
    places = store.places()
    flats = sorted((f for f in web.flats(cfg, store) if any(r.applied for r in f)), key=_sent, reverse=True)
    trips, mail, on_is24 = store.trips(), store.replies(), messenger.yours(store)
    synced = messenger.status(store)["read"]
    read_on_is24 = synced and stamp(datetime.fromtimestamp(synced))  # as web.payload's
    entries = [_entry(f, cfg, places, trips, folder, known, mail, read_on_is24, on_is24) for f in flats]
    entries.sort(key=lambda e: UP_TOP.get(e["stage"], len(UP_TOP)))  # keeps the date order within each
    return {"built": int(time.time() * 1000), "flats": entries}


def copies(cfg: dict, store: Store):
    """The page's copy of an ad's photo, as copy(url) -> (body, file extension) or None. It has
    the first max_photos of each flat on it, phone-sized; keep.py takes them for a deleted ad."""
    token = store.meta_get("casa_token")
    try:
        known = json.loads((_root(cfg) / "photos.json").read_text()) if token else {}
    except (OSError, ValueError):  # none yet, or being written just now
        known = {}

    def copy(url: str) -> tuple[bytes, str] | None:
        name = known.get(_phone_sized(url))
        try:
            return name and ((_root(cfg) / "site" / token / "photos" / name).read_bytes(), Path(name).suffix)
        except OSError:  # came off the page
            return None
    return copy


def build(cfg: dict, store: Store) -> Path:
    """Writes the page under data/casa/site/<private link>/ and returns data/casa/site."""
    root = _root(cfg)
    site = root / "site"
    folder = site / _token(store)
    (folder / "photos").mkdir(parents=True, exist_ok=True)
    index = root / "photos.json"
    known = json.loads(index.read_text()) if index.exists() else {}
    data = snapshot(cfg, store, folder / "photos", known)
    part = index.with_name(index.name + ".part")  # in one go: keep.py reads it while homefind runs
    part.write_text(json.dumps(known))
    part.replace(index)
    used = {name for f in data["flats"] for name in f["photos"]}
    for p in (folder / "photos").iterdir():
        if p.name not in used:  # a flat that came off the page
            p.unlink()
    picture = root / MAP_PICTURE  # yours, kept out of git: it may show where you work
    if picture.exists():
        shutil.copyfile(picture, folder / MAP_PICTURE)
        data["map"] = f"{MAP_PICTURE}?v={int(picture.stat().st_mtime)}"  # a new picture isn't served from the phone's cache
    else:
        (folder / MAP_PICTURE).unlink(missing_ok=True)
    page = (HERE / "casa.html").read_text(encoding="utf-8")
    (folder / "index.html").write_text(page.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/")),
                                       encoding="utf-8")
    for size in (180, 512):
        shutil.copyfile(HERE / f"casa-icon-{size}.png", folder / f"icon-{size}.png")
    (folder / "manifest.webmanifest").write_text(json.dumps({
        "name": "A busca pelo apê", "short_name": "Apê em Berlim", "lang": "pt-BR", "start_url": "./", "scope": "./",
        "display": "standalone", "background_color": "#f6f2ea", "theme_color": "#f6f2ea",
        "icons": [{"src": f"icon-{s}.png", "sizes": f"{s}x{s}", "type": "image/png", "purpose": "any maskable"}
                  for s in (180, 512)],
    }, ensure_ascii=False), encoding="utf-8")
    return site


def publish(cfg: dict, store: Store) -> None:
    """Builds the page and uploads it. Raises if the upload fails."""
    c = cfg["casa"]
    _root(cfg).mkdir(parents=True, exist_ok=True)
    with (_root(cfg) / "lock").open("w") as lock:  # one upload at a time: --loop's and --casa's
        fcntl.flock(lock, fcntl.LOCK_EX)
        site = build(cfg, store)
        subprocess.run(["rsync", "-rltp", "--chmod=D755,F644", "--delete-delay", "--delay-updates",
                        "-e", "ssh -o BatchMode=yes -o ConnectTimeout=15", f"{site}/", f"{c['host']}:{c['remote_dir'].rstrip('/')}/"],
                       check=True, capture_output=True, text=True, timeout=600)


def problem(e: Exception) -> str:
    """What went wrong with an upload, in a line."""
    if isinstance(e, subprocess.CalledProcessError) and e.stderr.strip():
        return e.stderr.strip().splitlines()[0]  # ssh's or rsync's own explanation; the last line is just its exit code
    return str(e)


class Publisher:
    """Keeps the page up to date while homefind runs: every `every_minutes`, so "updated x
    minutes ago" says the PC is on, and soon after you change something on your own page."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.failing = False
        self.uploading = False  # homefind waits for it to be done before restarting into an update
        self._poke = threading.Event()

    def poke(self) -> None:
        self._poke.set()

    def _once(self) -> None:
        with Store(self.cfg["run"]["db_path"]) as store:
            try:
                self.uploading = True
                publish(self.cfg, store)
                if self.failing:
                    log.info("family page: uploading works again")
                self.failing = False
            except Exception as e:  # noqa: BLE001 - the flat hunt goes on without it
                if not self.failing:  # said once, not at every try
                    log.warning("family page: couldn't upload it (%s); will keep trying", problem(e))
                self.failing = True
            finally:
                self.uploading = False

    def _run(self) -> None:
        while True:
            self._once()
            if self._poke.wait(float(self.cfg["casa"]["every_minutes"]) * 60):
                time.sleep(POKE_DELAY_SECONDS)
                self._poke.clear()


def start(cfg: dict) -> Publisher | None:
    """Starts keeping the page up to date in the background, if it's set up in [casa]."""
    if not enabled(cfg):
        return None
    publisher = Publisher(cfg)
    threading.Thread(target=publisher._run, name="casa", daemon=True).start()
    return publisher
