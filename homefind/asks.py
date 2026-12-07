"""What an ad asks you to put in your first message ("Bitte schickt mit der ersten Nachricht: Anzahl
der Personen, Beruf …, Anfragen ohne diese Angaben beantworte ich nicht"), which Kleinanzeigen's
private landlords and outgoing tenants nearly always do.

An ad whose text looks like it does (CUE) goes to Claude (the `claude` command, Claude Code, run
with no tools): it reads the ad, apply.toml's message, form fields and `facts`, and writes a short
paragraph that answers what the ad asks, in the message's language. What apply.toml doesn't say
stays a [[placeholder]] for you to fill in. The helper puts the paragraph into the message, before
its closing lines, and never sends a message with one by itself: the form waits in Firefox for you
to read it and press send (the card and, with Full auto, your phone say so and show the paragraph).

When Claude can't be asked (not installed, not logged in, too slow), the ad's own words go in as the
placeholder instead, so the form can't go out without you writing the answer.

Drafts are kept in meta ("ask:<listing key>") for as long as the ad's text, the message, the facts
and the model stay the same: ✉ Apply on a Match or Good flat doesn't wait for one (prepare drafts it
as the flat comes in).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .store import Store
from .util import stamp

log = logging.getLogger("homefind")

# A sentence that asks for something in the message: a request word, and what it's about.
_PLEASE = r"(bitte|please|zwingend|unbedingt|ohne (diese|die|folgende|vollständige)|without)"
_WHAT = (r"(nachricht|anfrage|e-?mail|message|inquiry|enquiry|introduc|vorstell|stellt euch|stelle dich|stellen sie sich|"
         r"schreib|teilt mit|teil mir mit|teilen sie mit|nennt|nennen sie|betreff|stichwort|codewort|kennwort|"
         r"subject line|code ?word)")
CUE = re.compile(rf"[^.!?\n]*\b{_PLEASE}\b[^.!?\n]*{_WHAT}[^.!?\n]*[.!?:]?|[^.!?\n]*{_WHAT}[^.!?\n]*\b{_PLEASE}\b[^.!?\n]*[.!?:]?",
                 re.I)
# Not something to write: the documents to send later, or not to send.
_NOT_ASKED = re.compile(r"keine (vertraulichen|unterlagen|dokumente)|do not send|don't send|nicht (per|via) e-?mail", re.I)
TIMEOUT_SECONDS = 120  # the helper waits up to 150 s for apply.toml's details (apply.user.js)
PLACEHOLDER = re.compile(r"\[\[.*?\]\]", re.S)

SCHEMA = {
    "type": "object",
    "properties": {
        "asks": {"type": "string", "description": "What the ad asks to have in the first message, in a few English "
                                                  "words (\"people, job, net income, Schufa, deposit, Ablöse OK\"); "
                                                  "empty if it asks for nothing to be written in it."},
        "addition": {"type": "string", "description": "The paragraph to add to the message, or empty when it already "
                                                      "says all of it or the ad asks for nothing."},
    },
    "required": ["asks", "addition"],
    "additionalProperties": False,
}

SYSTEM = """You help someone apply for flats in Berlin. Their first message to the landlord is fixed; some ads \
ask for particular things in that first message ("Bitte schickt mit der ersten Nachricht: …", "stellt euch kurz \
vor und nennt Beruf und Nettoeinkommen", a code word for the subject or the text). You write the one short \
paragraph that goes into their message so it answers what this ad asks.

Rules:
- Only what the ad asks to be written in the message. Documents to send later (Schufa, payslips, \
Mietschuldenfreiheitsbescheinigung) aren't asked to be written: at most say whether they're there, if the ad asks that.
- Leave out what their message already says. If it already answers everything, or the ad asks for nothing to \
be written, the addition is empty.
- Never make anything up. Every fact comes from their message, their form details or their facts. What none of \
those say goes in as a placeholder in double square brackets, saying what's needed, e.g. [[Mietschuldenfreiheit?]].
- Their monthly net income is only written when the ad asks for it. Their phone number and e-mail address are \
never written: if the ad wants them in the text, put [[Telefonnummer]] or [[E-Mail]].
- If the ad wants a code word or phrase in the message, include it exactly.
- Write in the message's language and in its form of address (Sie), matching its tone. Short plain prose, one \
paragraph, two or three sentences, no bullet points, no greeting and no sign-off: it's slotted in before their \
closing lines. Numbers the German way (1.234 €).
- "asks" is for them, in English: what the ad wants in the message, in a few words."""


def cue(description: str) -> list[str]:
    """The ad's sentences that look like they ask for something in your message (CUE)."""
    text = description or ""
    found = []
    for m in CUE.finditer(text):
        said = m.group(0).strip(" -•*\t")
        if said.endswith(":"):  # a list follows: up to the next empty line
            said += " " + " ".join(re.split(r"\n\s*\n", text[m.end():m.end() + 400])[0].split())
        found.append(said)
    return [s for s in dict.fromkeys(found) if len(s) > 12 and not _NOT_ASKED.search(s)]


def with_addition(message: str, addition: str) -> str:
    """`message` with `addition` as a paragraph of its own before its closing lines: the sign-off ("Mit
    freundlichen Grüßen …") and the paragraph before it, when that's the one hoping for a viewing."""
    addition = addition.strip()
    if not addition:
        return message
    paras = re.split(r"\n\s*\n", message.strip())
    at = next((i for i in range(len(paras) - 1, 0, -1)
               if re.match(r"(mit )?(freundlichen|herzlichen|besten|viele|liebe)n? gr[üu]ß|best( regards|,)|kind regards|cheers",
                           paras[i].strip(), re.I)), len(paras))
    if at > 1 and re.search(r"besichtigung|freuen|viewing|hear from you", paras[at - 1], re.I):
        at -= 1
    return "\n\n".join([*paras[:at], addition, *paras[at:]])


def _claude(cfg: dict) -> str | None:
    configured = cfg["apply"].get("claude") or ""
    found = configured or shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    return found if os.access(found, os.X_OK) else None


def _signature(listing, profile: dict, cfg: dict) -> str:
    said = json.dumps([listing.description, profile["message"], profile.get("facts", ""), profile["fields"],
                       cfg["apply"].get("claude_model")], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(said.encode()).hexdigest()[:16]


_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def draft(cfg: dict, store: Store, listing, profile: dict) -> dict | None:
    """What `listing`'s ad asks for in your message, answered from `profile` (apply.load_profile):
    {asks, addition, cue, error?}, or None when it asks for nothing (or its text doesn't look like it).
    Asks Claude unless it already did for this ad, message and facts (kept in meta)."""
    sentences = cue(listing.description)
    if not sentences:
        return None
    sig = _signature(listing, profile, cfg)
    with _locks_lock:
        lock = _locks.setdefault(listing.key, threading.Lock())
    with lock:  # prepare and the helper may ask at once
        try:
            kept = json.loads(store.meta_get(f"ask:{listing.key}") or "null")
        except ValueError:
            kept = None
        if kept and kept.get("sig") == sig:
            return kept["said"]
        said = _ask(cfg, listing, profile, sentences)
        if said.get("error"):  # not kept: Claude may be there next time
            return said
        said = said if said["asks"] or said["addition"] else None
        store.meta_set(f"ask:{listing.key}", json.dumps({"sig": sig, "at": stamp(), "said": said}, ensure_ascii=False))
        return said


def _ask(cfg: dict, listing, profile: dict, sentences: list[str]) -> dict:
    fallback = {"asks": "", "cue": sentences,
                "addition": "[[Die Anzeige bittet: " + " ".join(sentences)[:600] + "]]"}
    exe = _claude(cfg)
    if not exe:
        return {**fallback, "error": "Claude Code (the claude command) isn't installed"}
    fields = {k: v for k, v in profile["fields"].items()
              if not re.search(r"telefon|e-?mail|straße|plz|^ort$|nachname|vorname", k, re.I)}
    prompt = (f"The ad ({listing.source}, “{listing.title}”):\n<ad>\n{listing.description[:6000]}\n</ad>\n\n"
              f"Their first message, as it goes out:\n<message>\n{profile['message']}\n</message>\n\n"
              f"Their form details (label = answer):\n<form>\n"
              + "\n".join(f"{k} = {v}" for k, v in fields.items()) +
              f"\n</form>\n\nTheir other facts:\n<facts>\n{profile.get('facts') or '(none)'}\n</facts>\n\n"
              "Write the addition.")
    cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA), "--model",
           cfg["apply"].get("claude_model") or "sonnet", "--tools", "", "--no-session-persistence",
           "--strict-mcp-config", "--disable-slash-commands", "--system-prompt", SYSTEM]
    try:
        with tempfile.TemporaryDirectory(prefix="homefind-ask-") as cwd:  # no project of its own to read
            run = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, cwd=cwd)
        out = json.loads(run.stdout or "{}")
    except subprocess.TimeoutExpired:
        return {**fallback, "error": f"Claude took over {TIMEOUT_SECONDS} s"}
    except (OSError, ValueError) as e:
        return {**fallback, "error": f"couldn't run Claude ({e})"}
    said = out.get("structured_output")
    if out.get("is_error") or not isinstance(said, dict):
        why = str(out.get("result") or run.stderr or "no answer").strip().splitlines()[0][:200]
        if re.search(r"authenticat|log ?in|oauth", why, re.I):
            why += " (run claude in a terminal and /login)"
        return {**fallback, "error": f"Claude: {why}"}
    log.info("asks %s: %s", listing.key, said.get("asks") or "nothing to add")
    return {"asks": str(said.get("asks") or "").strip(), "addition": str(said.get("addition") or "").strip(),
            "cue": sentences}


def for_helper(cfg: dict, store: Store, listing, profile: dict) -> dict:
    """apply.load_profile's `profile`, for the helper to fill in `listing`'s form with: with what the ad asks
    for in its message (draft) added to it, and `ask` saying so ({note, addition}): the helper doesn't send
    it by itself then. As it was when the ad asks for nothing, or what it asks for is in the message already."""
    said = draft(cfg, store, listing, profile)
    if not said or not said["addition"]:
        return profile
    blanks = PLACEHOLDER.findall(said["addition"])
    if said.get("error"):
        note = (f"the ad may ask for something in your message, and {said['error']}: "
                f"write the answer in place of the [[…]] in the message")
    else:
        wants = f"the ad asks for {said['asks']} in your message" if said["asks"] else "the ad asks for things in your message"
        note = (f"{wants}; Claude added “{said['addition']}”"
                + (f", fill in {', '.join(blanks)}" if blanks else "") + ": check it")
    return {**profile, "message": with_addition(profile["message"], said["addition"]),
            "ask": {"note": note, "addition": said["addition"], "blanks": blanks}}


# Where landlords send their own form after you've written to them on the portal (the action of a reply:
# everreal for Adler, core and others; Wohnungshelden for degewo, berlinovo, Gewobag; Immomio for GESOBAU;
# polyEstate for Covivio).
FORM_HOSTS = re.compile(r"^https?://([^/]*\.)?(everreal\.co|wohnungshelden\.de|immomio\.(com|de)|polyestate\.de|degewo\.de)(/|$)", re.I)


PORTALS = ("immoscout", "immowelt")  # their ads' contact forms are the portal's own, with a message box to leave empty


def by_form(store: Store, listing) -> str | None:
    """The landlord's name, when they've mailed you their own form to fill in after an application before
    (replies.py): they go by that, not by what you write on the portal, so the message is left empty for them.
    Only on a portal's ad (PORTALS): a landlord's own form (Wohnungshelden's, Immomio's) keeps it."""
    from .replies import _landlord  # (replies imports apply, which uses this)
    words = _landlord(listing.landlord)
    if listing.source not in PORTALS or not words:
        return None
    for key, mail in store.replies().items():
        if any(r["action"] and FORM_HOSTS.match(r["action"]) and not r["dismissed"] for r in mail):
            row = store.row(key)
            if row and _landlord(row.listing.landlord) == words:
                return listing.landlord
    return None


def prepare(cfg: dict, db_path: str, listing, profile: dict | None) -> None:
    """Drafts it in the background as a flat comes in, so ✉ Apply needn't wait for Claude."""
    if not profile or not cue(listing.description):
        return

    def run():
        try:
            with Store(db_path) as store:
                if not by_form(store, listing):  # their message goes out empty: nothing to draft
                    draft(cfg, store, listing, profile)
        except Exception:  # noqa: BLE001
            log.exception("asks: couldn't draft %s", listing.key)

    threading.Thread(target=run, name=f"ask {listing.key}", daemon=True).start()
