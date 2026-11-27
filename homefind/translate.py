"""The ads' texts in English, next to their own German on the card (Google Translate's free web endpoint,
the one translate.google.com's widgets use: no account, and only the ad's own text goes to it).

A flat on the page whose text isn't translated yet is queued (want); one thread works through the queue,
an ad at a time, and keeps each translation in meta ("tr:<listing key>") with a hash of the text it's
of, so it's done again only when the ad's text changes. An ad that's already in English (or the bit of
English most of it is) is kept as one with nothing to show. When Google says no (HTTP 429) the queue
waits half an hour; an ad that failed otherwise is tried again after six hours.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import urllib.parse

from . import net
from .store import Store
from .util import stamp

log = logging.getLogger("homefind")

URL = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&dt=t&tl="
CHUNK = 4000            # characters per request: a longer ad goes in several
BLOCKED_PAUSE = 1800    # s to wait after a 429
RETRY_FAILED = 6 * 3600  # s before an ad that failed is tried again

_DE = re.compile(r"\b(und|die|der|das|mit|ist|eine?|für|nicht|wir|sie|ich|zu|im|auf|bitte|wohnung)\b", re.I)
_EN = re.compile(r"\b(the|and|with|is|for|not|we|you|this|to|in|on|please|apartment|flat)\b", re.I)

_queue: dict[str, tuple[str, str, str]] = {}  # key -> (db path, language, text), in the order wanted
_lock = threading.Lock()
_wake = threading.Event()
_worker: threading.Thread | None = None
_failed: dict[str, float] = {}  # key -> when it last failed (monotonic)


def _sig(text: str, to: str) -> str:
    return hashlib.sha256(f"{to}\n{text}".encode()).hexdigest()[:16]


def kept(store: Store) -> dict[str, dict]:
    """Every translation kept: {listing key: {sig, at, lang, text}}; text "" when there was nothing to do."""
    out = {}
    for k, v in store.db.execute("SELECT k, v FROM meta WHERE k LIKE 'tr:%'"):
        try:
            out[k[3:]] = json.loads(v)
        except ValueError:
            pass
    return out


def english(cfg: dict, kept_all: dict[str, dict], listing) -> dict | None:
    """`listing`'s text translated ({lang, text}), from kept(); None when it isn't (yet), and then it's
    queued, unless translating is off. text "" means it needs none (already in the language)."""
    opts = cfg.get("translate") or {}
    text = listing.description or ""
    if not opts.get("enabled") or not text.strip():
        return None
    to = opts.get("to") or "en"
    have = kept_all.get(listing.key)
    if have and have.get("sig") == _sig(text, to):
        return {"lang": have.get("lang") or "", "text": have.get("text") or ""}
    want(cfg["run"]["db_path"], listing.key, text, to)
    return None


def want(db_path: str, key: str, text: str, to: str) -> None:
    global _worker
    if time.monotonic() - _failed.get(key, -RETRY_FAILED) < RETRY_FAILED:
        return
    with _lock:
        if key in _queue:
            return
        _queue[key] = (db_path, to, text)
        if not _worker or not _worker.is_alive():
            _worker = threading.Thread(target=_work, name="translate", daemon=True)
            _worker.start()
    _wake.set()


def _work() -> None:
    fetcher = net.Fetcher(delay=1.5, timeout=30, retries=1)
    while True:
        with _lock:
            key, job = next(iter(_queue.items()), (None, None))
        if not key:
            _wake.wait(300)
            _wake.clear()
            continue
        db_path, to, text = job
        try:
            lang, out = translate(fetcher, text, to)
            with Store(db_path) as store:
                store.meta_set(f"tr:{key}", json.dumps({"sig": _sig(text, to), "at": stamp(), "lang": lang,
                                                        "text": out}, ensure_ascii=False))
            log.debug("translate %s: %s, %d characters", key, lang, len(out))
        except net.Blocked as e:
            log.warning("translate: %s; trying again in %d min", e, BLOCKED_PAUSE // 60)
            time.sleep(BLOCKED_PAUSE)
            continue  # the same ad, then
        except Exception as e:  # noqa: BLE001
            log.warning("translate %s: couldn't (%s)", key, e)
            _failed[key] = time.monotonic()
        with _lock:
            _queue.pop(key, None)


def _chunks(text: str) -> list[str]:
    """`text` in pieces of at most CHUNK characters, cut at line ends (a very long line on its own)."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if cur and len(cur) + len(line) > CHUNK:
            out.append(cur)
            cur = ""
        while len(line) > CHUNK:
            out.append(line[:CHUNK])
            line = line[CHUNK:]
        cur += line
    return [*out, cur] if cur else out


def translate(fetcher: net.Fetcher, text: str, to: str = "en") -> tuple[str, str]:
    """(the language `text` is in, `text` in `to`); the text is "" when it's in `to` already."""
    if len(_EN.findall(text)) >= max(5, 2 * len(_DE.findall(text))) and to == "en":
        return "en", ""
    lang, parts = "", []
    for piece in _chunks(text):
        body = urllib.parse.urlencode({"q": piece}).encode()
        raw = fetcher.request(URL + to, method="POST", data=body,
                              headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
        got = json.loads(raw)
        said = "".join(seg[0] for seg in got[0] or [] if seg and seg[0])
        parts.append(said.rstrip() + piece[len(piece.rstrip()):])  # it drops the line ends at a piece's end
        lang = lang or (got[2] if len(got) > 2 and isinstance(got[2], str) else "")
    out = "".join(parts)
    if lang == to or " ".join(out.split()) == " ".join(text.split()):
        return lang or to, ""
    return lang, out
