"""Where to look, by neighbourhood (Ortsteil): the red ones and the orange ones, as picked on the
map in the web page's ⚙ Settings (kept in settings.json next to the database), else as [area] red /
orange in config.toml say.

Flats are placed by postcode (rules.placement), so the picks are turned into postcodes here
(place): one at least HALF in the red is red (zip_codes), else one at least HALF in the red and
the orange together is orange (edge_zip_codes); every other one is outside the area. Postcodes
don't follow neighbourhood borders exactly. A listing without a postcode goes by the
neighbourhood its portal names (names / edge_names: the picks themselves).

berlin.json holds Berlin's 96 Ortsteile and 12 boroughs as SVG paths for that map (from the
Geoportal Berlin's LOR Ortsteile, simplified to about 50 m, in a flat projection: `project` is
[lon, lat of the top left corner, x and y per degree]), and how much of each postcode's area lies
in which Ortsteil (as of Nov 2026; under 1 % left out). Made with shapely, outside homefind.
Since Dec 2026 it has Potsdam next door too: its Stadtteile (district "Potsdam", which is also
its outline among the boroughs, see city_at) and its postcodes, from OpenStreetMap.
Since 1 Dec 2026 the paths are simplified together, to about 25 m, so neighbours share their
borders exactly (no slivers between them when the map is zoomed in): from the Geoportal's ALKIS
Ortsteile (its Schlachtensee folded back into Zehlendorf) and opendata.potsdam.de's Stadtteile,
Potsdam giving way where the two overlap; the labels and postcode shares are as they were.
"""

from __future__ import annotations

import functools
import json
import os
import re
from pathlib import Path

MAP = Path(__file__).with_name("berlin.json")
BASE = Path(__file__).with_name("basemap.json")  # what's under the map: green, water, motorways (see basemap)
HALF = 0.5
COLOURS = ("red", "orange")


@functools.cache
def berlin() -> dict:
    return json.loads(MAP.read_text(encoding="utf-8"))


@functools.cache
def basemap() -> dict:
    """Parks, woods and the like, water, and the motorways and trunk roads, drawn under the map in ⚙ Settings so
    it's easier to find your way on it: SVG paths in berlin.json's map units, from OpenStreetMap (© its
    contributors, ODbL; Geofabrik's Brandenburg extract of 1 Dec 2026), merged and simplified to about 25 m, green
    under ~4 ha left out. Only for the eye: nothing is decided by it."""
    try:
        return json.loads(BASE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ortsteile() -> set[str]:
    return {o["name"] for o in berlin()["ortsteile"]}


@functools.cache
def _outline(name: str) -> list[list[tuple[float, float]]]:
    """A district's outline on the map (its `d`), as rings of points."""
    d = next((d["d"] for d in berlin()["districts"] if d["name"] == name), "")
    return [[tuple(map(float, p.split(","))) for p in re.findall(r"-?[\d.]+,-?[\d.]+", ring)]
            for ring in re.split(r"M", d) if ring.strip()]


def _inside(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def city_at(lat: float, lon: float) -> str:
    """"Potsdam" for a place in Potsdam (inside its outline on the map), else "Berlin"."""
    lon0, lat0, kx, ky = berlin()["project"]
    x, y = (lon - lon0) * kx, (lat0 - lat) * ky
    return "Potsdam" if sum(_inside(x, y, ring) for ring in _outline("Potsdam")) % 2 else "Berlin"


def postcodes(red, orange) -> tuple[list[str], list[str]]:
    """The red postcodes and the orange ones, for these neighbourhoods (see above)."""
    red, orange = set(red), set(orange)
    reds, oranges = [], []
    for code, shares in berlin()["postcodes"].items():
        in_red = sum(share for name, share in shares.items() if name in red)
        in_both = in_red + sum(share for name, share in shares.items() if name in orange)
        if in_red >= HALF - 1e-9:
            reds.append(code)
        elif in_both >= HALF - 1e-9:
            oranges.append(code)
    return reds, oranges


def place(area: dict) -> None:
    """[area] red and orange (neighbourhoods) as rules.py reads them: zip_codes, edge_zip_codes,
    names and edge_names. Leaves an [area] that names postcodes itself (no red or orange) as it is."""
    if "red" not in area and "orange" not in area:
        return
    red, orange = list(area.get("red", [])), list(area.get("orange", []))
    zips, edge_zips = postcodes(red, orange)
    area.update(red=red, orange=orange, zip_codes=zips, edge_zip_codes=edge_zips, names=red, edge_names=orange)


def settings_path(cfg: dict) -> Path:
    """What ⚙ Settings keeps: next to the database, so in data/, which stays off GitHub."""
    return Path(cfg["run"]["db_path"]).with_name("settings.json")


def _saved(cfg: dict) -> dict:
    try:
        saved = json.loads(settings_path(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def load(cfg: dict) -> None:
    """The neighbourhoods picked in ⚙ Settings, over config.toml's (see config.load); then place."""
    picked = _saved(cfg).get("area")
    if isinstance(picked, dict):
        known = ortsteile()
        for colour in COLOURS:
            if isinstance(picked.get(colour), list):
                cfg["area"][colour] = [n for n in picked[colour] if n in known]
    place(cfg["area"])


def problem(red, orange) -> str | None:
    """What's wrong with a pick from the map, if anything."""
    if not (isinstance(red, list) and isinstance(orange, list) and all(isinstance(n, str) for n in red + orange)):
        return "red and orange must be lists of neighbourhoods"
    unknown = sorted(set(red + orange) - ortsteile())
    if unknown:
        return "not a neighbourhood on the map: " + ", ".join(unknown)
    both = sorted(set(red) & set(orange))
    if both:
        return "both red and orange: " + ", ".join(both)
    return None


def write(cfg: dict, saved: dict) -> None:
    """Keeps all of ⚙ Settings (`saved`: what _saved read, changed)."""
    path = settings_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def save(cfg: dict, red: list[str], orange: list[str]) -> None:
    """Keeps a pick from the map (see problem) and puts it in `cfg` straight away, for everything
    running with it: the checks, the web page, Full auto."""
    saved = _saved(cfg)
    saved["area"] = {"red": sorted(red), "orange": sorted(orange)}
    write(cfg, saved)
    new = dict(cfg["area"], red=sorted(red), orange=sorted(orange))
    place(new)
    cfg["area"].update(new)  # in place: the dict is shared with whatever else runs on this cfg


def view(cfg: dict) -> dict:
    """For the map in ⚙ Settings: Berlin, the picks, and the [bonus] daily places as pins."""
    area = cfg["area"]
    return {"map": berlin(), "base": basemap(), "red": area.get("red", []), "orange": area.get("orange", []), "half": HALF,
            "pins": [{"name": d.get("name", ""), "lat": d["lat"], "lon": d["lon"], "pill": d.get("pill", "")}
                     for d in (cfg.get("bonus") or {}).get("daily", []) if "lat" in d and "lon" in d]}
