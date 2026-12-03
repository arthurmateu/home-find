"""Loads config.toml on top of built-in defaults."""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path

from . import area, avoid

DEFAULTS: dict = {
    "search": {
        "max_warm_rent": 1000,
        "street_max_warm_rent": {},  # street -> its own budget, e.g. {"Kantstraße": 1200}
        "min_size_sqm": 25,
        "min_rooms": 1,
        "wanted_rooms": 0,  # fewer rooms: a tier down (see rules.tier), with a heads-up note
        "have_wbs": False,
        "coop_member": False,
        "reject_furnished": True,
        "include_senior_housing": False,
        "include_student_housing": False,
        "extra_costs_base": 55,               # Nebenkosten + Heizung: this plus extra_costs_per_sqm a m²,
        "extra_costs_per_sqm": 2.8,           # to estimate the warm rent from the cold
        "precheck_extra_costs_per_sqm": 2.5,  # the same before the ad's page is loaded (rules.evaluate)
        "heating_per_sqm": 1.5,               # added when the ad's warm rent leaves out the heating
        "suspicious_below_eur_sqm": 10.0,
        "scam_threshold": 3,
    },
    # Where to look is yours to say, on the map in the web page's ⚙ Settings or in config.toml: there's
    # no area by default, so nothing matches. red and orange are neighbourhoods (Ortsteile), turned into
    # the four lists after them by area.place; without them, those lists are read as they are.
    "area": {
        "zip_codes": [],       # the red area: Matches (with fewer than wanted_rooms: Good), see rules.tier
        # The orange area: Good (with fewer rooms: not shown). Every other postcode is outside the
        # area (reason "avoid": like every rejected flat, never shown).
        "edge_zip_codes": [],
        # Only used when a listing has no postcode: the portal's neighbourhood label.
        "names": [],
        "edge_names": [],
        "exclude_names": [],   # names to ignore in a label, if they'd match one of the above by mistake
    },
    # Extra points in the score (rating.py) for where a flat is.
    "bonus": {
        "old_area": [],  # postcodes
        "streets": [],   # matched like street_max_warm_rent's
        "daily": [],     # [{name, lat, lon, pill?, score?, points?, boost?, city?}]: places you go every day (in config.local.toml)
    },
    "run": {
        "request_delay_seconds": 2.0,
        "db_path": "data/homefind.db",
        "web_port": 8765,
        "highlight_sources": [],  # the web UI makes these sources' cards stand out
    },
    "notify": {
        "ntfy_server": "https://ntfy.sh",
        "ntfy_topic": "",  # set it in config.local.toml: whoever knows it can read your pushes
        "telegram_bot_token": "",  # that one too
        "telegram_chat_id": "",
    },
    # every_minutes: how often --loop checks each source. check_per_run: how many
    # older ads it also looks up per check, to find the ones taken offline.
    # sweep_every_hours: how often inberlinwohnen goes through all its pages, for the same reason.
    # The searches cover all of Berlin, and [area] sorts what they bring in (Immowelt only has
    # pages for some neighbourhoods and prices: see sources/immowelt.py).
    "sources": {
        # max_pages: room for growth (523 ads, 53 pages, in Nov 2026); a sweep that can't see them all finds nothing gone
        "inberlinwohnen": {"enabled": True, "every_minutes": 60, "max_pages": 100, "sweep_every_hours": 12},
        "immoscout": {"enabled": True, "every_minutes": 60, "max_pages": 3, "check_per_run": 5,
                      "geocodes": ["1276003001"]},
        "kleinanzeigen": {
            "enabled": True,
            "every_minutes": 60,
            "max_pages": 2,
            "check_per_run": 5,
            "locations": [{"slug": "berlin", "id": 3331}],
        },
        "wggesucht": {"enabled": True, "every_minutes": 60, "check_per_run": 2, "districts": []},
        "immowelt": {
            "enabled": True,
            "every_minutes": 60,
            "check_per_run": 5,
            "urls": [
                f"https://www.immowelt.de/suche/mieten/wohnung/preis--900/zimmer-1/berlin-10115/{n}"
                for n in ("charlottenburg-13627/nbh2de91302007", "westend-14055/nbh2de91302127",
                          "halensee-10709/nbh2de91302034", "wilmersdorf-14197/nbh2de91302130")
            ],
        },
        # max_pages: berlinovo has ~14 (136 flats, Nov 2026); a check that can't see them all finds nothing gone
        "berlinovo": {"enabled": True, "every_minutes": 60, "max_pages": 40},
        "charlotte1907": {"enabled": True, "every_minutes": 60},
        "watch": {"every_minutes": 60},
    },
    "watch": [],
    # Applying from the web UI (see apply.py). What goes in the form is in `profile`,
    # a file of its own so it stays off GitHub (it's in .gitignore).
    "apply": {
        "profile": "apply.toml",
        "max_per_day": 10,  # Full auto sends at most this many a day (counting ✉ Apply's sends)
        "space_minutes": 3,  # Full auto opens one site's ads at least this far apart (see apply.py)
        "firefox": "",      # Firefox to open ads in (Full auto); empty = Windows' one under WSL, else any
        # What an ad asks you to put in your message gets drafted by Claude Code (asks.py): the claude
        # command (empty = the one on PATH or in ~/.local/bin), and the model it uses.
        "claude": "",
        "claude_model": "sonnet",
    },
    # The ads' texts in English on the cards (see translate.py): by Google Translate, the ad's text only.
    "translate": {
        "enabled": True,
        "to": "en",           # the language to translate into
    },
    # Landlords' replies, read from your mailbox (see replies.py); off until user and password are set,
    # in config.local.toml: they're the keys to your mail.
    "replies": {
        "imap_host": "imap.gmail.com",
        "via": "",            # an ssh host (~/.ssh/config) to go through when the mail port is blocked here
        "user": "",           # the address
        "password": "",       # Gmail: an app password (myaccount.google.com/apppasswords)
        "idle": True,         # read new mail as it comes in (the mailbox says so: IMAP IDLE), not only every_minutes
        "every_minutes": 5,   # how often --loop looks for new mail, whatever the mailbox says
        "days_back": 90,      # the first look goes back to your first application, at most this far
        "push": True,         # a new reply (not an automatic one) is pushed to your phone, with the flat
    },
    # The read-only family page (see casa.py); off until host, remote_dir and url are all set.
    "casa": {
        "host": "",           # ssh host to upload to
        "remote_dir": "",     # folder nginx serves there
        "url": "",            # where that folder is on the web
        "every_minutes": 15,  # how often it's rebuilt and uploaded while homefind runs
        "max_photos": 6,      # per flat
    },
    # Your own UI on your phone (see phone.py); off until hosts names one.
    "phone": {
        "hosts": [],          # the names it's reached under, over HTTPS: the first one goes in pushes
        "tunnel": "",         # ssh host to keep an ssh -R tunnel open to, for its nginx; "" = none
        "port": 8766,         # homefind listens for it on 127.0.0.1 (and the tunnel's server end, too)
    },
}


def _merge(base: dict, over: dict) -> dict:
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def local_path(path: str | Path) -> Path:
    """config.local.toml next to config.toml: settings that stay on this machine (it's in
    .gitignore), such as the places in [bonus] daily. What it sets goes over config.toml's."""
    path = Path(path).resolve()
    return path.with_name(f"{path.stem}.local{path.suffix}")


def load(path: str | Path) -> dict:
    path = Path(path)
    cfg = copy.deepcopy(DEFAULTS)
    for p in (path, local_path(path)):
        if p.exists():
            with p.open("rb") as f:
                _merge(cfg, tomllib.load(f))
    cfg["path"] = str(path.resolve())  # read once, at startup: the web UI says when it changes
    root = path.resolve().parent
    for section, k in (("run", "db_path"), ("apply", "profile")):
        p = Path(cfg[section][k]).expanduser()
        cfg[section][k] = str(p if p.is_absolute() else root / p)
    area.load(cfg)  # the neighbourhoods picked in ⚙ Settings, next to the database
    avoid.load(cfg)  # ... and the streets to avoid
    return cfg
