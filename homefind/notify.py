"""Console output and push notifications (ntfy.sh and/or Telegram)."""

from __future__ import annotations

import html
import logging
from urllib.parse import quote

from . import phone
from .models import Listing
from .rules import Verdict

log = logging.getLogger("homefind")
TIER_NAMES = {"match": "Match", "good": "Good"}  # rules.tier's, as the web UI's tabs say them


def headline(listing: Listing, verdict: Verdict | None = None) -> str:
    warm = verdict.warm if verdict and verdict.warm is not None else listing.warm_rent
    parts = []
    if warm:
        parts.append(f"{'~' * bool(verdict and verdict.warm_estimated)}{warm:.0f} € warm")
    if listing.size_sqm:
        parts.append(f"{listing.size_sqm:g} m²")
    if listing.rooms:
        parts.append(f"{listing.rooms:g} Zi")
    where = " ".join(x for x in (listing.zip_code, listing.district) if x)
    if where:
        parts.append(where)
    return " · ".join(parts) or listing.title


def print_match(listing: Listing, verdict: Verdict, score: int | None = None) -> None:
    lead = f"[{score}] " if score is not None else ""
    print(f"  ★ {lead}{headline(listing, verdict)}   [{listing.source}]")
    print(f"    {listing.title[:100]}")
    print(f"    {listing.url}")
    for f in verdict.flags:
        print(f"    ⚠ {f}")
    for n in verdict.notes:
        print(f"    · {n}")


def print_reject(listing: Listing, verdict: Verdict) -> None:
    print(f"  ✗ {headline(listing, verdict)}   [{listing.source}]  {listing.title[:60]}")
    print(f"      → {'; '.join(verdict.reasons)}")


class Notifier:
    def __init__(self, cfg: dict, http, enabled: bool = True):
        n = cfg["notify"]
        self.http, self.enabled = http, enabled
        self.ntfy_server = n["ntfy_server"].rstrip("/")
        self.ntfy_topic = str(n["ntfy_topic"]).strip()
        self.tg_token = str(n["telegram_bot_token"]).strip()
        self.tg_chat = str(n["telegram_chat_id"]).strip()
        self.phone = phone.home(cfg)  # a push about a flat opens it there (phone.py), when that's set up

    @property
    def configured(self) -> bool:
        return bool(self.ntfy_topic or (self.tg_token and self.tg_chat))

    def listing(self, listing: Listing, verdict: Verdict, score: int | None = None, notes=(), tier: str | None = None) -> bool:
        """`notes`: the score's notes (rating.residential), besides the verdict's own. `tier`: rules.tier's."""
        body = [listing.title]
        body += [f"⚠ {f}" for f in verdict.flags]
        body += [f"· {n}" for n in (*verdict.notes, *notes)]
        body.append(f"via {listing.source}")
        title = headline(listing, verdict) if score is None else f"{score} pts · {headline(listing, verdict)}"
        if tier:
            title = f"{TIER_NAMES.get(tier, tier)} · {title}"
        return self.push(title, "\n".join(body), listing.url,
                         image=listing.image_url, warn=bool(verdict.flags), key=listing.key)

    def page_changed(self, name: str, url: str, added: list[str]) -> bool:
        body = "\n".join(f"+ {line[:160]}" for line in added[:8])
        return self.push(f"New on {name}", body, url)

    def push(self, title: str, body: str, url: str, image: str | None = None, warn: bool = False,
             key: str | None = None, label: str = "Open ad") -> bool:
        """`key`: the flat it's about. With the phone page set up, tapping the push opens the flat there, and
        a button (`label`) opens `url`; otherwise tapping it opens `url`."""
        if not self.enabled or not self.configured:
            return False
        sent = False
        if self.ntfy_topic:
            payload = {"topic": self.ntfy_topic, "title": title, "message": body, "click": url,
                       "tags": ["warning" if warn else "house"], "priority": 3 if warn else 4}
            if self.phone and key:  # the topic isn't secret: the page's address is fine in it, the private link never
                payload["click"] = f"{self.phone}/#flat={quote(key, safe='')}"
                payload["actions"] = [{"action": "view", "label": label, "url": url}]
            if image and image.startswith("https://") and "%" not in image:
                payload["attach"] = image
            try:
                self.http.request(self.ntfy_server, method="POST", data=payload)
                sent = True
            except Exception as e:  # noqa: BLE001 - a failed push must not stop the run
                log.warning("ntfy push failed: %s", e)
        if self.tg_token and self.tg_chat:
            text = f"<b>{html.escape(title)}</b>\n{html.escape(body)}\n{html.escape(url)}"
            try:
                self.http.request(f"https://api.telegram.org/bot{self.tg_token}/sendMessage", method="POST",
                                  data={"chat_id": self.tg_chat, "text": text, "parse_mode": "HTML"})
                sent = True
            except Exception as e:  # noqa: BLE001
                log.warning("Telegram push failed: %s", e)
        return sent
