"""Replies to your applications, read from your mailbox.

Landlords answer by e-mail, or through the portal, which tells you so by e-mail. With --loop,
homefind reads the mail that came in since it last looked, over IMAP ([replies] in config.local.toml:
Gmail, with an app password): as soon as the mailbox says one came in (IMAP IDLE: _Idle), and every
`every_minutes` anyway. Read-only: nothing gets marked
read, moved or deleted. The first look goes back to your first application (at most `days_back`
days); then it carries on from the last mail it saw.

A mail is about a flat you applied to (web.flats) when it names it (_evidence): the ad's number,
as in its link; its street and house number; or its title. Or the landlord's name is the sender's
and that's the only flat of theirs you applied to lately (of those still going, if there are more), or it's
in the thread of an earlier reply about the flat. Either way it came after you applied (on ImmoScout24: when
its messenger says you did, which can be before homefind's seen the ad). A mail naming several flats is a list
of ads, not a reply; a portal's mail only counts when it tells you of a message (not its search
alerts or its copy of yours: PORTAL_NEWS, PORTAL_OTHER).

What it says (KINDS, from its own words: not the ones it quotes, nor your message) is a viewing,
a no, something they want from you, or else a plain reply; or an automatic one ("Ihre Anfrage ist
eingegangen"), which is kept but doesn't count as an answer. It moves the flat's stage on
(STAGE_OF), never back and never to Got it: that one's yours to set. A reply you say isn't about
the flat (on its card) puts the stage back where it was.
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import html as html_lib
import imaplib
import json
import logging
import re
import socket
import ssl
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import quote, unquote

from . import apply, told
from .notify import Notifier, headline
from .rules import street_key
from .store import APPLIED, Row, Store
from .util import stamp, street_of, text as html_text

log = logging.getLogger("homefind")

# booked: a viewing you've got a time for; viewing: an invitation to one (a slot to pick, days to choose from, a
# time to confirm), which isn't one yet; unread: a portal saying there's a message, not what it says (ImmoScout24's
# "Herr X hat Ihnen geantwortet"): it has to be read on the portal.
KINDS = ("booked", "viewing", "turned_down", "asks", "reply", "unread", "auto")
STAGE_OF = {"booked": "viewing", "viewing": "invited", "turned_down": "turned_down", "asks": "replied",
            "reply": "replied"}  # unread, auto: none
CLOSED = ("turned_down", "withdrawn")  # stages after which a landlord's mail naming no flat is about another of theirs
# A stage only moves up this. withdrawn: you're not interested any more (on the Applied tab), and that's that.
RANK = {None: 0, "replied": 1, "invited": 2, "viewing": 3, "turned_down": 4, "got_it": 5, "withdrawn": 6}
PUSHED = {"booked": "📅 Viewing booked", "viewing": "📩 Invited to a viewing", "turned_down": "✗ Turned down",
          "asks": "✍ They want something", "reply": "↩ Reply", "unread": "✉ New message on ImmoScout24"}
RULES = 10             # the rules' version (SAYS, match, ...): a new one gets the mailbox read again with them (_again)
MATCH = 60             # points a mail needs to be about a flat (see _evidence)
LIST_OF_ADS = 3        # a mail naming this many flats is a list of ads, unless one of them by its ad number alone
BY_NUMBER = 100        # ... _evidence's points for the ad number
TITLE_START = 32       # a long title's start that names it: at least this many characters ("2 zimmer wohnung in berlin" doesn't)
EARLY = timedelta(minutes=10)     # a mail this long before you applied can still be about it (clocks differ)
LATE = timedelta(days=120)        # ... and this long after
LANDLORD = timedelta(days=45)     # "the only flat of theirs you applied to lately": in this long before the mail
COPY = timedelta(hours=1)         # a portal's mail with your message in it this soon after you applied: its copy
PUSH_HOURS = 2         # a reply already older than this when it's read (the PC was off) isn't pushed
AGAIN = timedelta(hours=1)  # a mail about no flat you'd applied to is read again for this long (see check): ImmoScout24's
# Bewerbungsassistent applies before homefind's seen the ad, and the landlord can answer before it's marked applied
AGAIN_SECONDS = 15     # ... and while there's one, Watcher looks this often for a flat just marked applied
START_SECONDS = 20     # after homefind starts, before the first look
SETTLE_SECONDS = 10    # once a mail's come in, before reading it: landlords' come in bunches (one per flat, seconds apart)
BATCH = 100            # mails whose headers are fetched in one go
MAX_SIZE = 15_000_000  # bigger mails (attachments) are read by their headers only
TEXT_CHARS = 4000      # of a reply's own words, kept for its card

PORTAL = re.compile(r"[@.]((immobilienscout24|is24|immowelt|immonet|kleinanzeigen|ebay-kleinanzeigen|wg-gesucht|"
                    r"inberlinwohnen)\.de|ohne-makler\.net)$", re.I)
# A portal's mail is news when its subject says it's a message (or about a viewing), and not one of its own.
PORTAL_NEWS = re.compile(r"nachricht|antwort|geantwortet|gemeldet|message|repl(y|ied)|besichtigung|termin|einladung|"
                         r"absage|zusage", re.I)
PORTAL_OTHER = re.compile(r"(wurde|wurden|ist) (erfolgreich )?(gesendet|versendet|verschickt|übermittelt|zugestellt)|"
                          r"\bkopie\b|bestätigung (deiner|ihrer|der)|(was|has been) sent|(deine|ihre|your) (nachricht|anfrage|message) (an|to)\b|"
                          r"neue (angebote|objekte|inserate|"
                          r"anzeigen|treffer|immobilien)|suchauftrag|suchagent|newsletter|gespeicherte suche", re.I)
# Gmail's search, for the first look: mail with one of these words (and the rest, as it comes in).
WORDS = ("wohnung", "wohnungen", "besichtigung", "besichtigungstermin", "anfrage", "mietanfrage", "interesse",
         "mietinteressent", "mietinteressenten", "objekt", "mietobjekt", "termin", "miete", "mietvertrag", "vermietung",
         "vermieter", "unterlagen", "selbstauskunft", "absage", "expose", "immobilienscout24", "immowelt", "kleinanzeigen",
         "wg-gesucht", "apartment", "flat", "viewing", "rental", "landlord")
NOREPLY = re.compile(r"^(no[-_]?reply|do[-_]?not[-_]?reply|donotreply|notifications?|mailer|system|automat)", re.I)
AUTOREPLY = re.compile(r"^auto[-_]?reply@", re.I)  # a portal passing on a landlord's auto-reply (ImmoScout24's autoreply@)
# Words in a landlord's name that say nothing about which landlord it is.
STOP = set("""gmbh mbh co kg ag se ohg gbr ek e k und the of immobilien immobilie immobiliengesellschaft immobilienmanagement
immobilienvertrieb hausverwaltung hausverwaltungsgesellschaft haeuserverwaltung verwaltung verwaltungsgesellschaft
management property properties group germany deutschland berlin herr frau dr dipl kfm c o nachf real estate service
kundenservice grundstuecksgesellschaft gesellschaft mit beschraenkter haftung wohnungsbau aktiengesellschaft inseriert
auf net de com ohne makler vermieter vermietung consulting company partner holding invest deutsche wohnen wohnungen gmail gmx web
outlook hotmail yahoo googlemail icloud mail email info noreply no reply kontakt team""".split())

DAY = r"\b\d{1,2}\.\s?\d{1,2}\.(\d{2,4})?|\b\d{1,2}\.\s?(januar|februar|märz|april|mai|juni|juli|august|september|" \
      r"oktober|november|dezember)\b|\b\d{1,2}[:.]\d{2}\s?uhr|\b\d{1,2}\s?uhr\b|\b(montag|dienstag|mittwoch|donnerstag|" \
      r"freitag|samstag|sonntag|morgen|übermorgen)\b|\b\d{1,2}(:\d{2})?\s?(am|pm)\b|\b(monday|tuesday|wednesday|" \
      r"thursday|friday|saturday|sunday|tomorrow)\b"
W = r"(?:\S+\s+)"  # a word, in "up to n words between"
SAYS = {
    # turned down: the flat's gone to someone else, or they won't take it further
    "turned_down": re.compile(
        rf"(anderweitig|bereits|schon|inzwischen|mittlerweile)\s+{W}{{0,2}}(vergeben|vermietet|reserviert)|"
        rf"nicht mehr (verfügbar|frei|zu vermieten|vakant|zur verfügung)|"
        rf"(für|zugunsten)\s+{W}{{0,3}}(bewerber|interessent|mieter|mietinteressent|kandidat)\w*\s+{W}{{0,2}}entschieden|"
        rf"(leider|müssen|muss)\s+{W}{{0,5}}(absage|absagen)|absage (für|zu|bezüglich|auf)\b|"
        rf"nicht (weiter )?berücksichtig|"
        rf"kein\w*\s+{W}{{0,2}}(besichtigungs)?termin\w*\s+{W}{{0,3}}(mehr\s+)?(anbieten|bieten|vergeben|geben|machen)|"
        rf"(ist|wurde)\s+{W}{{0,3}}(bereits\s+)?reserviert|"
        rf"(vermietung|vergabe|auswahl) (ist |wurde )?(bereits )?abgeschlossen|"
        rf"no longer available|already (been )?(rented|let|taken)|decided (to go )?(with|for) (another|other|a different)|"
        rf"(rent|let|give|offer)\s+{W}{{0,3}}to (another|a different|someone else)|"
        rf"(chose|chosen|selected|decided on|went with) (another|a different|other) (applicant|candidate|tenant)|"
        rf"unfortunately,? (we|i) (can ?not|cannot|won't|are unable|have to decline)", re.I),
    # a viewing: an invitation, a day for it, or a time to book
    "viewing": re.compile(
        rf"(lade|laden|möchte|möchten|dürfen)\s+{W}{{0,4}}(zu|zur|zu einer)\s+{W}{{0,2}}besichtigung|"
        rf"einladung\s+{W}{{0,2}}(zu|zur|zum)\s+{W}{{0,2}}besichtigung|besichtigungseinladung|"
        rf"besichtigung\w*:?\s+{W}{{0,6}}(am|um|findet|statt)\b|"
        rf"termin\w*\s+{W}{{0,3}}(zur|für die|für eine)\s+besichtigung|"
        rf"(wohnung|räume|objekt|ihnen|dir)\s+{W}{{0,3}}(gerne?\s+)?(zeigen|besichtigen|ansehen|anschauen)|"
        rf"\b(zeige|zeigen)\b[^.\n]{{0,40}}\b(wohnung|räume|objekt)|"
        rf"termin\w*\s+{W}{{0,3}}(buchen|auswählen|wählen|vereinbaren|aussuchen)|"
        rf"(invite|invitation)\s+{W}{{0,3}}viewing|viewing (appointment|on|at|slot)|(schedule|book|arrange) a (viewing|slot)",
        re.I),
    # they want something from you: papers, a form, to sign up somewhere
    "asks": re.compile(
        r"selbstauskunft|schufa|bonität|gehalts(nachweis|abrechnung|bescheinigung)|einkommensnachweis|lohnabrechnung|"
        r"verdienstbescheinigung|unterlagen|nachweise|ausweiskopie|mietschuldenfreiheit|vormieterbescheinigung|"
        r"(?<!kontakt)(?<!widerrufs)formular|fragebogen|interessentenbogen|bewerberbogen|registrier|vervollständig|"
        r"hochladen|ausfüllen|füllen sie|bestätigen sie|bitte bestätige|anfrage (abschließen|abzuschließen)|"
        r"fehlenden? (angaben|informationen|unterlagen)|weitere (angaben|informationen) (über|von|zu) (ihnen|sie|ihrer)|"
        r"angaben (zu )?(machen|ergänzen)|proof of income|payslips|complete your (\S+ ){0,2}(inquiry|application|profile)|"
        r"\b(send|upload|provide|submit)\s+(\S+\s+){0,3}documents|fill (in|out)|questionnaire|\bplease register|"
        r"\bregister (now|here|for|on|at|with)\b", re.I),
}
# ... except where it thanks you for what you've done already (Gewobag's and degewo's "Formularbestätigung":
# "wir danken Ihnen für das Ausfüllen des Formulars"; everreal's, for Adler, Core, BEB+: "Vielen Dank für Ihr Interesse
# an der Immobilie "…" und für die eingereichten Informationen", "… and for the information you provided"): that
# sentence asks for nothing.
DONE = re.compile(r"formularbestätigung|(für das|fürs|nach dem) ausfüllen|formular\w*\s+(\S+\s+){0,3}(ausgefüllt|"
                  r"abgeschickt|übermittelt|erhalten|eingegangen)|(ausgefüllt|abgeschickt|übermittelt) haben|"
                  r"thanks? (you )?for (completing|filling|submitting)|für\s+die\s+(eingereichten|übermittelten)\s+"
                  r"(informationen|angaben)|for\s+the\s+information\s+you\s+(have\s+)?(provided|submitted)", re.I)
# The form a landlord's mail asks you to fill in, where it says (or its button links to): the municipal landlords'
# (degewo's own, Gewobag's and berlinovo's on wohnungshelden), everreal's (Adler, Core, BEB+), immomio's (Gesobau),
# polyEstate's (Covivio's "Cockpit", where "Ihre Anfrage abzuschließen": its sign-in link, for your surname).
FORM = re.compile(r"https?://[^\s\"'<>\])]*(/property/application/form/|everreal\.co/(app|candidates)/public/apply/|"
                  r"polyestate\.de/[\w-]+\?optin=|"
                  r"immomio\.(com|de)/(?!(de/)?(kontakt|datenschutz|impressum|agb|privacy))\w)[^\s\"'<>\])]*", re.I)


# everreal's buttons (Adler, Core, BEB+, ...) go through its click counter (ct.everreal.co/CL0/...) to a one-time sign-in
# (magic-link?token=...), which the next mail of theirs undoes: they send one per flat, seconds apart, and reminders,
# so all but the newest say "invalid token". Where it would take you (redirect_uri) is the page itself, on the
# landlord's own everreal site: the form, or the viewing's times; it opens without the token.
EVERREAL = re.compile(r"https?://([\w-]+\.everreal\.co)/accounts/auth/magic-link\?[^\s\"'<>]*?\bredirect_uri=([^&\s\"'<>]+)", re.I)


def everreal_link(text: str | None) -> str | None:
    found = EVERREAL.search(text or "")
    path = found and unquote(found[2])
    if not path or not path.startswith("/") or path.startswith("//"):
        return None
    return f"https://{found[1].lower()}{path}"


MAGIC = re.compile(r"https://[\w-]+\.everreal\.co/accounts/auth/magic-link\?\S*\btoken=", re.I)


def sign_in_of(hrefs: list[str]) -> str | None:
    """An everreal mail's button, as it signs you in and takes you on (to the form it asks for, or the viewing's
    times): its one-time sign-in link, from inside the click counter's (ct.everreal.co/CL0/<that, quoted once>/...).
    Only the newest mail of theirs has one that still works (see EVERREAL), so it isn't kept."""
    for h in hrefs:
        inner = unquote(h.split("/CL0/", 1)[1].split("/", 1)[0]) if "/CL0/" in h else h
        if MAGIC.match(inner) and EVERREAL.match(unquote(inner)):
            return inner
    return None


def form_link(text: str | None) -> str | None:
    if link := everreal_link(text):
        return link
    found = FORM.search(text or "")
    return found and found.group(0).rstrip(".,;:")


# An everreal invitation's own link to its times, where it has one ("TERMIN AUSWÄHLEN": .../schedule/<you>/book).
EVERREAL_TIMES = re.compile(r"https?://[\w-]+\.everreal\.co/(app|candidates)/public/apply/[\w-]+/schedule/[^\s\"'<>\])]*", re.I)


def action_of(k: str, text: str | None) -> str | None:
    """Where to do what a mail asks: the form one asks you to fill in, the times an invitation lets you pick from."""
    if k == "asks":
        return form_link(text)
    if k == "viewing":
        found = EVERREAL_TIMES.search(text or "")
        return everreal_link(text) or (found and found.group(0).rstrip(".,;:"))
    return None


# Immomio's mail about an application made on a portal (GESOBAU's, through ImmoScout24: "Bitte vervollständigen Sie
# Ihr Profil") links to signing up for an Immomio account (/auth/register/finish?token=...). Once you have one,
# Immomio files every later application of yours there by itself (by your e-mail address), and the link only says
# "Registration has already been completed". What a landlord still wants is its general questions, answered once per
# landlord, on its page in your account (the providers page says which have "unanswered follow-up questions").
IMMOMIO_SIGNUP = re.compile(r"immomio\.(com|de)/(\w\w/)?auth/register", re.I)
IMMOMIO_LANDLORDS = "https://tenant.immomio.com/de/landlords"


def immomio(store: Store, action: str | None, sender: str) -> tuple[str | None, bool]:
    """A mail's action (action_of) once you're on Immomio, and whether there's nothing left to do: with a to-do of
    Immomio's ticked off before (you signed up), its sign-up link goes to your providers page instead; from a landlord
    whose Immomio to-do you ticked off before (its questions answered), it's done by itself."""
    if not action or not IMMOMIO_SIGNUP.search(action):
        return action, False
    answered = {email.utils.parseaddr(s)[1].lower() for s in store.ticked_senders("%immomio.%")}
    if not answered:
        return action, False  # no account yet: the sign-up is the to-do
    return IMMOMIO_LANDLORDS, email.utils.parseaddr(sender)[1].lower() in answered


# The forms a mail asks you to fill in that the Firefox helper fills in (apply.user.js): everreal's (Adler, Core, ...;
# the group is the listing in its address), Wohnungshelden's (Gewobag, berlinovo) and degewo's copy of that one.
HELPED = re.compile(r"https://(?:[\w-]+\.everreal\.co/(?:app|candidates)/public/apply/([\w-]+)/applications/|"
                    r"(?:app\.wohnungshelden|vermietung\.degewo)\.de/[^?#]*/property/application/form/)", re.I)
FOLLOWED_KEPT = 500  # the forms opened by follow_ups that it remembers (meta followed), the latest


def follow_ups(store: Store, found: list[dict]) -> list[dict]:
    """Of the replies check just kept, the forms to open in Firefox for the helper to fill in as the mail comes in
    (apply.Applier.follow_up): each one a new mail asks for, of those it fills in (HELPED), read within PUSH_HOURS of
    coming in, for a flat you applied to that's still on; each form once, ever (meta followed: a RULES re-read or
    a reminder doesn't open it again). [{key, url, ad, ids, sign_in}], `ids` the replies that asked for it and
    `sign_in` the newest everreal mail's own button (sign_in_of): newest of all just read from that everreal site."""
    followed = json.loads(store.meta_get("followed") or "[]")
    newest = {}  # everreal site -> the newest mail just read from it, whose sign-in still works
    for r in found:
        if r.get("sign_in"):
            host = r["sign_in"].split("/")[2].lower()
            if host not in newest or r["at"] >= newest[host]["at"]:
                newest[host] = r
    out: dict[str, dict] = {}
    for r in sorted(found, key=lambda r: r["at"]):
        url = r.get("action")
        helped = url and r["new"] and r["kind"] == "asks" and HELPED.match(url)
        if not helped or url in followed or datetime.now() - datetime.fromisoformat(r["at"]) > timedelta(hours=PUSH_HOURS):
            continue
        rows = [row for key in r["flat"].keys if (row := store.row(key))]
        if not any(row.status == "applied" or row.applied_at for row in rows) or \
                any(row.stage in ("turned_down", "got_it", "withdrawn") for row in rows):
            continue
        f = out.setdefault(url, {"key": r["key"], "url": url, "ad": helped[1] or "", "ids": [], "sign_in": None})
        f["ids"].append(r["id"])
        if r.get("sign_in") and newest.get(r["sign_in"].split("/")[2].lower()) is r:
            f["sign_in"] = r["sign_in"]
    if out:
        store.meta_set("followed", json.dumps([*followed, *out][-FOLLOWED_KEPT:]))
    return list(out.values())


def confirms(r: dict) -> bool:
    """A reply saying the form you were asked to fill in has come through (Gewobag's "Formularbestätigung")."""
    return bool(DONE.search(f"{r['subject'] or ''}\n{r['text'] or ''}"))
WHEN = rf"(?<!vom )(?<!from )(?<!seit )(?:{DAY})"  # not "Ihre Anfrage vom 12.11."
SEE = r"besichtigung\w*|besichtigen|\bzeigen?\b|ansehen|anschauen|anzusehen|anzuschauen|vorbeikommen|viewing"
BOOKED = re.compile(
    r"(ihr|der|den|ihren|dein|deinen) (besichtigungs)?termin\w*\s+(\S+\s+){0,4}(wurde |ist )?(erfolgreich |verbindlich )?"
    r"(bestätigt|gebucht)\b|terminbestätigung|buchungsbestätigung|bestätigung (ihres|des|deines) (besichtigungs)?termin|"
    r"(viewing|appointment) (is|has been) (confirmed|booked)|you('ve| have) booked|"
    r"\btreffen (uns|wir uns)\s+(\S+\s+){0,6}(am|um)\b|\bsie sind\s+(\S+\s+){0,4}(eingetragen|eingeplant|vorgemerkt)\b|"
    r"\b(we('ll| will)|let's) meet (on|at)\b|see you (on|at)\b", re.I)
RELAY = re.compile(r"hat ihnen eine neue nachricht geschickt|sie haben eine neue nachricht erhalten", re.I)
RELAY_SAYS = re.compile(r"nachricht geschickt\s*[\"„“]", re.I)  # ... with the message after it, in quotes (autoreply@'s)
NEAR_DAY = re.compile(rf"({SEE})[^\n]{{0,120}}?{WHEN}|{WHEN}[^\n]{{0,120}}?({SEE})", re.I)
# A sentence that only says what might happen ("sobald ein Termin feststeht, melden wir uns"; Immomio's "… und
# gegebenenfalls einen Besichtigungstermin auswählen") says nothing yet.
MAYBE = re.compile(r"\b(sobald|falls|wenn|ob|bevor|sofern) (wir|ein|eine|einer|der|die|das|sich|es)\b|"
                   r"\b(gegebenenfalls|ggf\.)|"
                   r"\bsollten? (wir|sie|es|sich)\b|\bmelden (wir|uns)\b|"
                   r"\bwerden (wir )?(uns|ihnen|dir)\b|in kürze|zeitnah|\b(if|once|as soon as) (we|a|the|it)\b|"
                   r"\bwill (contact|get back)|\bget back to you", re.I)
AUTOMATIC = re.compile(
    r"automatisch (generiert|erstellt|versendet|verschickt)|automatische (antwort|nachricht|e-?mail|benachrichtigung|"
    r"eingangsbestätigung)|auto-?reply|eingangsbestätigung|(anfrage|nachricht|bewerbung|e-?mail|interesse)\s+(ist |wurde )?"
    r"(bei uns |gut |erfolgreich )?(eingegangen|erhalten|angekommen)|(haben|habe) (ihre|deine) (\S+ )?(anfrage|nachricht|"
    r"bewerbung|e-?mail) (\S+ )?erhalten|automated (message|reply|e-?mail)|we (have )?received your|do not reply|"
    r"nicht auf diese (e-?mail|nachricht) antworten|antworten sie (bitte )?nicht auf diese (e-?mail|nachricht)|"
    r"(anfrage|bewerbung)\w*\s+(\S+\s+){0,3}(zu )?(prüfen|sichten|bearbeiten)|(prüfen|sichten|bearbeiten)\s+(\S+\s+){0,3}"
    r"(anfrage|bewerbung)|nicht (immer )?allen\s+(\S+\s+)?interessent|um (etwas |noch etwas )?geduld|"
    r"keine (\S+ )?rückmeldung erhalten|nach (kurzer |eingehender )?(sichtung|prüfung) (ihrer|der|deiner)", re.I)
QUOTE = re.compile(r"^\s*(am\s.{4,140}\sschrieb\b|on\s.{4,140}\swrote\b|-{2,}\s*(ursprüngliche nachricht|original message|"
                   r"weitergeleitete nachricht|forwarded message)|_{8,}\s*$)", re.I)
HEADER_LINE = re.compile(r"\s*(gesendet|sent|datum|date|an|to|betreff|subject|cc):", re.I)
HTML_QUOTE = re.compile(r'<div[^>]+class="[^"]*gmail_quote|<blockquote|<div[^>]+id="(appendonsend|divRplyFwdMsg)"|'
                        r'<hr[^>]+id="stopSpelling"', re.I)
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def enabled(cfg: dict) -> bool:
    c = cfg.get("replies") or {}
    return bool(str(c.get("user") or "").strip() and str(c.get("password") or "").strip())


def _fold(s: str) -> str:
    """Lower case, no accents or punctuation: "Schöne 2-Zi.-Wohnung!" -> "schoene 2 zi wohnung"."""
    s = s.lower().replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _words(s: str | None) -> set[str]:
    return {w for w in _fold(s or "").split() if len(w) >= 4 and w not in STOP and not w.isdigit()}


PERSON = re.compile(r"\s*(herr|frau)\b", re.I)  # a landlord who's a person, as the sites name them


def _landlord(name: str | None) -> set[str]:
    """The words a mail from them would have: a company's telling ones, a person's surname ("Herr Heinz-Dieter
    Scheid": scheid, not dieter)."""
    if PERSON.match(name or ""):
        return _words((name or "").split()[-1])
    return _words(name)


def _surnames(sender: str) -> set[str]:
    """The words of a mail's sender ("Name <address>") that can be a person's surname: not the first word of a
    name of several, which is their first name ("Peter vom Pizzaladen" is no landlord called Peter), but the
    rest of it, the part before the comma of "Surname, First name", and the address's."""
    name, _, address = sender.partition("<")
    if not address and "@" in name:
        name, address = "", name
    name = re.sub(r"^\s*(herr|frau)\s+", "", name.strip().strip('"'), flags=re.I)
    if "," in name:
        name = name.partition(",")[0]
    elif len(name.split()) > 1:
        name = name.split(None, 1)[1]
    return _words(name) | _words(address.replace("@", " ").replace(".", " "))


@dataclass
class Flat:
    """A flat you applied to (web.flats' group of ads), as replies.py looks for it in a mail."""
    rows: list[Row]
    since: datetime                  # when you applied (else when it was first seen)
    ids: list[str] = field(default_factory=list)       # its ads' numbers
    places: list[tuple[str, str | None]] = field(default_factory=list)  # (street, house number), spelling-proof
    titles: list[str] = field(default_factory=list)    # folded
    loose: list[re.Pattern] = field(default_factory=list)  # the long ones, give or take a short word (_loose)
    landlord: set[str] = field(default_factory=set)    # the telling words of the landlord's name (a company's)
    surnames: set[str] = field(default_factory=set)    # ... or the surname of a landlord who's a person

    @property
    def keys(self) -> list[str]:
        return [r.listing.key for r in self.rows]


def _loose(title: str) -> re.Pattern:
    """A long title, folded, as a landlord's own site may put it with a short word more between two of its words
    (everreal's "2-Zimmer Altbau-Traum im Arminiuskiez!" for ImmoScout24's "2-Zimmer Altbau-Traum Arminiuskiez!")."""
    return re.compile(r"\b" + r" (?:\S{1,3} )?".join(map(re.escape, title.split())) + r"\b")


def _flat(rows: list[Row], on_is24: dict[str, dict] | None = None) -> Flat:
    """`on_is24`: messenger.yours, whose "first" is when an ad's application really went out on ImmoScout24, which
    can be well before it's stamped: its own Bewerbungsassistent sends one before homefind's even seen the ad, and
    the landlord's first mail can come in between."""
    sent = [o["first"] for r in rows if r.listing.source == "immoscout"
            and (o := (on_is24 or {}).get(r.listing.key.partition(":")[2])) and o.get("first")]
    dates = [r.applied_at for r in rows if r.applied_at] or [min(r.first_seen for r in rows)]
    f = Flat(rows, datetime.fromisoformat(min(dates + sent)))
    for r in rows:
        listing = r.listing
        if len(listing.id) >= 6:
            f.ids.append(listing.id)
        street = street_of(listing.address)
        if street:
            m = re.match(r"(.+?)\s+0*([1-9]\d{0,3})\s*([a-z]\b)?", street_key(street))  # "...strasse 0": no number
            place = (m.group(1), m.group(2)) if m else (re.sub(r"\s+\d.*$", "", street_key(street)), None)
            if len(place[0]) >= 5 and place not in f.places:
                f.places.append(place)
        title = _fold(listing.title)
        if len(title) >= 20 and title not in f.titles:
            f.titles.append(title)
            if len(title) >= TITLE_START and len(title.split()) >= 4:
                f.loose.append(_loose(title))
        (f.surnames if PERSON.match(listing.landlord or "") else f.landlord).update(_landlord(listing.landlord))
    return f


def flats(cfg: dict, store: Store) -> list[Flat]:
    from . import messenger, web  # web's payload has the replies; messenger reads with these
    on_is24 = messenger.yours(store)
    return [_flat(rows, on_is24) for rows in web.flats(cfg, store) if any(r.applied for r in rows)]


@dataclass
class Mail:
    id: str
    at: datetime
    sender: str          # "Name <address>", or just one of them
    address: str
    subject: str
    hay: str             # everything it says, quotes and links included: where to look for the flat
    own: str             # its own words: no quotes, nor your message
    thread: str | None = None
    portal: bool = False
    sign_in: str | None = None  # an everreal mail's own button: its one-time sign-in, on to the page (see sign_in_of)


def _when(value: str | None) -> datetime:
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return datetime.now()
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def _parts(msg) -> tuple[str, str, list[str], list[str]]:
    """The mail's text, its HTML's, and its links (unquoted, so an ad's address inside a tracking link shows), and
    those links as they are."""
    plain, html = [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            content = part.get_content()
        except (LookupError, ValueError, AssertionError):
            content = (part.get_payload(decode=True) or b"").decode("latin-1", "replace")
        (plain if kind == "text/plain" else html).append(str(content))
    hrefs = [html_lib.unescape(u) for h in html for u in re.findall(r"""href\s*=\s*["']([^"']+)""", h, re.I)]
    return "\n".join(plain), "\n".join(html), [unquote(unquote(u)) for u in hrefs], hrefs


def _unquoted(text: str) -> str:
    """The text up to where it starts quoting ("Am ... schrieb ...:", "> ", an Outlook header block)."""
    lines, out = text.splitlines(), []
    for i, line in enumerate(lines):
        if QUOTE.match(line):
            break
        if re.match(r"\s*(von|from):\s", line, re.I) and sum(bool(HEADER_LINE.match(l)) for l in lines[i + 1:i + 5]) >= 2:
            break
        if not line.lstrip().startswith(">"):
            out.append(line)
    return "\n".join(out)


RUN = 6  # words of your message in a row: a mail that has them is quoting it


def _sentences(message: str) -> list[re.Pattern]:
    """Your message (apply.toml), RUN words at a time, to take out of a mail that quotes it, however it's wrapped
    or wherever it's cut off."""
    words = (message or "").split()
    return [re.compile(r"[\s>]+".join(map(re.escape, words[i:i + RUN])), re.I) for i in range(0, max(len(words) - RUN + 1, 0))]


def _without(text: str, mine: list[re.Pattern]) -> str:
    """`text` without your message: every stretch of it that's RUN words of yours in a row, overlaps included."""
    spans = sorted(m.span() for p in mine for m in p.finditer(text))
    out, end = [], 0
    for a, b in spans:
        if a > end:
            out.append(text[end:a])
        end = max(end, b)
    return " ".join(out + [text[end:]]) if spans else text


def parse(raw: bytes, mine: list[re.Pattern], thread: str | None = None) -> Mail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        name, address = email.utils.parseaddr(str(msg.get("from") or ""))
    except (TypeError, ValueError):
        name, address = "", ""
    try:
        subject = " ".join(str(msg.get("subject") or "").split())
    except (TypeError, ValueError):
        subject = ""
    mid = str(msg.get("message-id") or "").strip()
    if not mid:  # rare: one of its own, from what it is
        mid = "sha1:" + hashlib.sha1(raw[:20000]).hexdigest()
    plain, html, links, hrefs = _parts(msg)
    if len(plain.strip()) < 40 and html:  # a "view this mail in HTML" stub
        plain = ""
    text = plain or html_text(html)
    own = _unquoted(plain or html_text(HTML_QUOTE.split(html, 1)[0]))
    own = _without(own, mine)
    own = re.sub(r"\n\s*\n(\s*\n)+", "\n\n", re.sub(r"[ \t\xa0]+", " ", own)).strip()
    return Mail(id=mid, at=_when(msg.get("date")), sender=f"{name} <{address}>" if name and address else name or address,
                address=address.lower(), subject=subject, hay="\n".join([subject, text, *links]), own=own, thread=thread,
                portal=bool(PORTAL.search(address)), sign_in=sign_in_of(hrefs))


# ---- which flat

THEIRS = "sent by its landlord"


def _evidence(f: Flat, hay: str, streets: str, folded: str, sender: set[str],
              surnames: set[str] = frozenset()) -> tuple[int, int, list[str]]:
    """How sure it is that a mail is about `f` (MATCH or more: sure) by what it says, and by who sent it; and why,
    in words for its card."""
    for i in f.ids:
        if re.search(rf"(?<![0-9A-Za-z]){re.escape(i)}(?![0-9A-Za-z])", hay):
            return BY_NUMBER, 0, [f"ad number {i}"]
    points, why = 0, []
    for street, number in f.places:
        if number and re.search(rf"\b{re.escape(street)} ?{number}(?!\d)", streets):
            points, why = 60, [f"address ({street} {number})"]
            break
        if re.search(rf"\b{re.escape(street)}\b", streets) and not points:
            points, why = 20, [f"street ({street})"]
    for title in f.titles:
        if title in folded or (len(title) > 40 and title[:title.rfind(" ", 0, 40)] in folded
                               and title.rfind(" ", 0, 40) >= TITLE_START):
            points, why = points + 60, why + ["the ad's title"]
            break
    else:
        if any(t.search(folded) for t in f.loose):
            points, why = points + 60, why + ["the ad's title"]
    theirs = bool(f.landlord & sender or f.surnames & surnames)
    return points, 30 * theirs, why + [THEIRS] * theirs


def match(flats: list[Flat], mail: Mail, threads: dict[str, str], automatic: bool = False) -> tuple[Flat | None, list[str]]:
    """The flat a mail is about, and why it's that one; or None, and why not (empty: it names none). A machine's mail
    has to name it: its mails about different flats look alike, and Gmail puts those in one thread."""
    sender = _words(mail.sender.replace("@", " ").replace(".", " "))
    surnames = _surnames(mail.sender)
    streets, folded = street_key(mail.hay), _fold(mail.hay)
    scored = []  # [what it says, who sent it, why, flat]
    for f in flats:
        if f.since - EARLY <= mail.at <= f.since + LATE:
            said, by, why = _evidence(f, mail.hay, streets, folded, sender, surnames)
            if said or by:
                scored.append([said, by, why, f])
    # A title that's only the start of another one named here ("Gemütliche 2-Zimmer-Wohnung" in "Gemütliche
    # 2-Zimmer-Wohnung im Herzen der Stadt!") doesn't name its flat: the longer one does.
    titled = {id(s[3]): max((t for t in s[3].titles if t in folded), key=len, default="") for s in scored}
    scored = [s for s in scored if not (s[0] < BY_NUMBER and s[0] - 60 < MATCH and (t := titled[id(s[3])])
                                        and any(len(titled[id(o[3])]) > len(t) and t in titled[id(o[3])] for o in scored))]
    named = [s for s in scored if s[0] >= MATCH]
    by_number = [s for s in named if s[0] >= BY_NUMBER]
    if len(by_number) == 1:  # its ad number settles it: other flats with a title like it don't make it a list of ads
        return by_number[0][3], by_number[0][2]
    if len(named) >= LIST_OF_ADS:
        return None, [f"names {len(named)} flats: a list of ads"]
    theirs = [s for s in scored if s[1] and s[3].since >= mail.at - LANDLORD]
    if len(theirs) > 1:  # of those, the one still going: the others have had their answer (CLOSED)
        theirs = [s for s in theirs if not any(r.stage in CLOSED for r in s[3].rows)] or theirs
    if len(theirs) == 1:
        theirs[0][1] += 30
        theirs[0][2] = theirs[0][2] + ["the only one of theirs you applied to lately"]
    sure = [s for s in scored if s[0] + s[1] >= MATCH]
    if sure:  # a tie: the one applied to last
        said, by, why, f = max(sure, key=lambda s: (s[0] + s[1], s[3].since <= mail.at, s[3].since))
        return f, why
    # A reply in a thread that started with one about the flat. Not a portal's: theirs all look alike.
    key = None if mail.portal or automatic else threads.get(mail.thread)
    f = next((f for f in flats if key in f.keys), None)
    return (f, ["in the thread of an earlier reply about it"]) if f else (None, [])


# ---- what it says

def kind(mail: Mail) -> tuple[str, bool]:
    """KINDS' word for what a mail says, and whether it was sent by a machine (see STAGE_OF)."""
    automatic = bool(AUTOREPLY.match(mail.address)) or (
        not mail.portal and bool(AUTOMATIC.search(mail.own) or NOREPLY.match(mail.address)))
    if re.match(r"\s*(re:\s*)?absage\b", mail.subject, re.I):
        return "turned_down", automatic
    text = re.sub(r"[ \t]*\n[ \t]*(?!\n)", " ", mail.own)  # lines wrapped mid-sentence, joined
    said = [s for s in re.split(r"(?<=[!?])\s+|\n+|(?<=[^\d\s.]{2}\.)\s+", f"{mail.subject}\n{text}")
            if not MAYBE.search(s)]
    pairs = [" ".join(said[i:i + 2]) for i in range(len(said))]  # a day for it can be in the next sentence
    if any(SAYS["turned_down"].search(s) for s in said):
        return "turned_down", automatic
    if any(BOOKED.search(s) for s in said):
        return "booked", automatic
    if any(SAYS["viewing"].search(s) for s in said) or any(NEAR_DAY.search(s) for s in pairs):
        return "viewing", automatic
    if mail.portal and RELAY.search(mail.own) and not RELAY_SAYS.search(mail.own):
        return "unread", automatic
    sentences = re.split(r"(?<=[!?])\s+|\n+|(?<=[^\d\s.]{2}\.)\s+", f"{mail.subject}\n{text}")
    if any(SAYS["asks"].search(s) and not DONE.search(s) for s in sentences):
        return "asks", automatic
    return ("auto" if automatic else "reply"), automatic


def stage_for(k: str, automatic: bool) -> str | None:
    """The stage a mail of this kind moves a flat to: a machine asking for papers isn't an answer yet."""
    return None if automatic and k in ("asks", "reply") else STAGE_OF.get(k)


# ---- the mailbox

def _problem(e: Exception, host: str) -> str:
    said = str(e.args[0] if e.args else e)
    if isinstance(e, imaplib.IMAP4.error) and re.search(r"auth|credential|password|login", said, re.I):
        return ("the mailbox didn't take the user and password under [replies] in config.local.toml (Gmail needs an app "
                "password: myaccount.google.com/apppasswords)")
    if isinstance(e, (socket.gaierror, TimeoutError, ConnectionError)):
        return f"couldn't reach {host} ({e})"
    return f"{type(e).__name__}: {said}"[:300]


DIRECT_SECONDS = 15  # to reach the mailbox straight away, when there's a way round (`via`) to try next


def _ssh(via: str, host: str, port: int) -> list[str]:
    """ssh carrying one connection to host:port from `via`, over its stdin and stdout."""
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=60",
            "-W", f"{host}:{port}", via]


class _Through(imaplib.IMAP4_SSL):
    """IMAP over TLS, carried by ssh through another machine (`via`, as in ~/.ssh/config): for a network that
    doesn't let the mail port (993) through. The TLS is still homefind's own, checked against the mailbox's
    certificate: the machine in between only passes on what it can't read."""

    def __init__(self, via: str, *args, **kwargs):
        self.via, self.carrier = via, None
        super().__init__(*args, **kwargs)

    def _create_socket(self, timeout):
        here, there = socket.socketpair()
        self.carrier = subprocess.Popen(_ssh(self.via, self.host, self.port), stdin=there, stdout=there,
                                        stderr=subprocess.PIPE)
        there.close()
        here.settimeout(timeout)
        try:
            return self.ssl_context.wrap_socket(here, server_hostname=self.host)
        except OSError as e:
            here.close()
            said = self._stop()
            raise OSError(f"through {self.via}: {said or e}") from e

    def _stop(self) -> str:
        """Ends ssh; what it said went wrong, if anything."""
        if not self.carrier:
            return ""
        if self.carrier.poll() is None:
            self.carrier.terminate()
        try:
            err = self.carrier.communicate(timeout=10)[1]
        except subprocess.TimeoutExpired:
            self.carrier.kill()
            err = self.carrier.communicate()[1]
        lines = (err or b"").decode("utf-8", "replace").strip().splitlines()
        return lines[-1] if lines else ""

    def shutdown(self):
        try:
            super().shutdown()
        finally:
            self._stop()


_route: dict[str, str] = {}  # imap_host -> the way to it that worked last ("" straight away, else `via`)


def _connect(c: dict) -> imaplib.IMAP4_SSL:
    """Logged in to the mailbox: straight away, or through `via` when that doesn't get through (and from then
    on through it first, while homefind runs). A wrong password isn't tried again the other way."""
    host, port, via = c["imap_host"], int(c.get("imap_port", 993)), str(c.get("via") or "").strip()
    routes = ["", via] if via else [""]
    if _route.get(host) in routes:
        routes.sort(key=lambda r: r != _route[host])
    for i, route in enumerate(routes):
        last = i == len(routes) - 1
        try:
            if route:
                imap = _Through(route, host, port, ssl_context=ssl.create_default_context(), timeout=60)
            else:
                imap = imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(),
                                         timeout=60 if last else DIRECT_SECONDS)
        except OSError as e:
            if last:
                raise
            log.info("replies: couldn't reach %s %s (%s); trying %s", host, f"through {route}" if route else "directly",
                     e, f"through {routes[i + 1]}" if routes[i + 1] else "directly")
            continue
        if _route.get(host) != route:
            _route[host] = route
            if route:
                log.info("replies: reading %s through %s", host, route)
        imap.sock.settimeout(60)
        try:
            imap.login(str(c["user"]).strip(), re.sub(r"\s+", "", str(c["password"])))  # Google shows it in fours
        except BaseException:
            imap.shutdown()
            raise
        return imap
    raise AssertionError("unreachable")


def _all_mail(imap) -> str:
    """Where every mail is, archived ones included: Gmail's All Mail (by its flag: its name is in your language)."""
    typ, lines = imap.list()
    for raw in lines or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
        if m and "\\all" in m["flags"].lower().split():
            return m["name"]
    return "INBOX"


def _code(imap, name: str) -> int | None:
    typ, data = imap.response(name)
    try:
        return int(data[-1])
    except (TypeError, ValueError, IndexError):
        return None


def _search(imap, criteria: list[str], raw: str | None = None) -> list[int]:
    if raw is not None:  # Gmail's own search, in UTF-8: sent as a literal
        imap.literal = raw.encode()
        typ, data = imap.uid("SEARCH", "CHARSET", "UTF-8", *criteria, "X-GM-RAW")
    else:
        typ, data = imap.uid("SEARCH", *criteria)
    return sorted(int(u) for u in (data[0] or b"").split()) if typ == "OK" and data else []


@dataclass
class Head:
    uid: int
    size: int
    thread: str | None
    raw: bytes


def _heads(imap, uids: list[int], gmail: bool) -> list[Head]:
    items = "(UID RFC822.SIZE " + ("X-GM-THRID " if gmail else "") + "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])"
    typ, data = imap.uid("FETCH", ",".join(map(str, uids)), items)
    found = []  # [what the server said of it, its headers]: what it says after them is the end of the first
    for item in data or []:
        if isinstance(item, tuple):
            found.append([item[0], item[1]])
        elif isinstance(item, bytes) and found:
            found[-1][0] += b" " + item
    out = []
    for item in found:
        meta = item[0].decode("ascii", "replace")
        uid, size, thread = (re.search(rf"{k} (\d+)", meta) for k in (r"\bUID", r"RFC822\.SIZE", "X-GM-THRID"))
        if uid:
            out.append(Head(int(uid[1]), int(size[1]) if size else 0, thread and thread[1], item[1]))
    return sorted(out, key=lambda h: h.uid)


def _body(imap, uid: int) -> bytes | None:
    typ, data = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
    return next((item[1] for item in data or [] if isinstance(item, tuple)), None)


def _gmail_link(c: dict, mid: str) -> str | None:
    if "gmail" not in c["imap_host"] or mid.startswith("sha1:"):
        return None
    return (f"https://mail.google.com/mail/?authuser={quote(str(c['user']).strip())}"
            f"#search/rfc822msgid%3A{quote(mid.strip('<>'), safe='')}")


def _mine(cfg: dict) -> tuple[list[re.Pattern], set[str]]:
    """Your message's sentences, and your addresses (mail from them isn't a reply)."""
    profile, _ = apply.load_profile(cfg["apply"]["profile"])
    fields = (profile or {}).get("fields") or {}
    addresses = {str(cfg["replies"]["user"]).strip().lower(),
                 *(str(v).strip().lower() for k, v in fields.items() if "mail" in k.lower() and "@" in str(v))}
    return _sentences((profile or {}).get("message", "")), addresses


def _imap_day(d: datetime) -> str:
    return f"{d.day:02d}-{MONTHS[d.month - 1]}-{d.year}"


def check(cfg: dict, store: Store, notifier: Notifier | None = None, dry_run: bool = False,
          seen=None) -> list[dict]:
    """Reads the mail that came in since the last look (all of it since your first application, the first time,
    or with `dry_run`, which keeps nothing), keeps the replies and moves their flats' stages on. Returns them,
    each as Store.add_reply has it plus "flat" (its Flat) and "new" (kept just now). `seen(when, sender, subject,
    verdict)` hears of every mail looked at, for --replies -v. Raises when it can't read the mailbox."""
    c = cfg["replies"]
    todo = flats(cfg, store)
    if not todo:
        return []
    mine, addresses = _mine(cfg)
    imap = _connect(c)
    found = []
    try:
        folder = _all_mail(imap)
        typ, _ = imap.select(folder, readonly=True)  # EXAMINE: nothing gets marked read
        if typ != "OK":
            raise imaplib.IMAP4.error(f"couldn't open {folder}")
        validity, uidnext = _code(imap, "UIDVALIDITY"), _code(imap, "UIDNEXT")
        gmail = "X-GM-EXT-1" in imap.capabilities
        if not dry_run and store.meta_get("replies_rules") != str(RULES):
            _again(cfg, store)
        saved = json.loads(store.meta_get("replies_uid") or "null")
        first = dry_run or not saved or saved.get("validity") != validity or saved.get("folder") != folder
        if first:
            since = max(min(f.since for f in todo) - timedelta(days=1), datetime.now() - timedelta(days=int(c["days_back"])))
            if gmail:
                uids = _search(imap, [], f"after:{since:%Y/%m/%d} -from:me {{{' '.join(WORDS)}}}")
            else:
                uids = _search(imap, ["SINCE", _imap_day(since)])
            top = (uidnext - 1) if uidnext else max(uids, default=0)
        else:
            uids = [u for u in _search(imap, ["UID", f"{saved['uid'] + 1}:*"]) if u > saved["uid"]]
            top = max([saved["uid"], *uids])
        # A landlord's first mail can come in before the application's stamped (everreal's "Complete your inquiry"
        # and degewo's "Bestätigung" come as it's sent, the stamp up to a minute or two later): read then, it's
        # about no flat you applied to. So one like that is read again (replies_again) for AGAIN after it came in, each time.
        again = [] if first else [a for a in json.loads(store.meta_get("replies_again") or "[]")
                                  if datetime.now() - datetime.fromisoformat(a["at"]) < AGAIN and a["uid"] not in uids]
        uids = sorted({*uids, *(a["uid"] for a in again)})
        missed = []
        threads = {} if dry_run else store.reply_threads()
        earliest = min(f.since for f in todo) - EARLY
        for i in range(0, len(uids), BATCH):
            for head in _heads(imap, uids[i:i + BATCH], gmail):
                verdicts = []

                def heard(when, sender, subject, verdict):
                    verdicts.append((when, verdict))
                    if seen:
                        seen(when, sender, subject, verdict)

                found += _one(cfg, store, imap, head, todo, threads, mine, addresses, earliest, first, dry_run,
                              notifier, heard)
                if verdicts and verdicts[-1][1].startswith(ABOUT_NONE) and datetime.now() - verdicts[-1][0] < AGAIN:
                    missed.append({"uid": head.uid, "at": stamp(verdicts[-1][0])})
        if not dry_run:
            store.meta_set("replies_uid", json.dumps({"folder": folder, "validity": validity, "uid": top}))
            store.meta_set("replies_again", json.dumps(missed))
    finally:
        try:
            imap.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
    return found


def _again(cfg: dict, store: Store) -> None:
    """The rules changed (RULES): every reply is forgotten, to be read again with them (as the first time: nothing's
    pushed), and the stages they set go back to what they were, unless you set another since. Not this flat stays
    said: those replies are kept, and so not taken again."""
    from . import web
    mail = store.replies()
    undone = 0
    for rows in web.flats(cfg, store):
        keys = [r.listing.key for r in rows]
        moved = sorted((r for k in keys for r in mail.get(k, []) if r["stage_set"] and not r["dismissed"]), key=lambda r: r["at"])
        now = before = next((r.stage for r in rows if r.stage), None)
        for r in reversed(moved):  # unwound while it's still where they left it
            if before != r["stage_set"]:
                break
            before = r["stage_before"]
        if before != now:
            undone += 1
            for k in keys:
                store.set_stage(k, before)
    forgotten = store.forget_replies()
    store.meta_set("replies_uid", "null")
    store.meta_set("replies_rules", str(RULES))
    from . import messenger
    messenger.derive(cfg, store, first=True)  # what was read on ImmoScout24 is here already: taken again now
    if forgotten:
        log.info("replies: the rules changed; reading the mailbox again (%d replies forgotten, %d stages put back)",
                 forgotten, undone)


def _one(cfg, store, imap, head: Head, todo, threads, mine, addresses, earliest, first, dry_run, notifier, seen) -> list[dict]:
    """One mail: kept (and returned, in a list) if it's a reply to an application."""
    top = email.message_from_bytes(head.raw, policy=email.policy.default)
    try:
        sender, subject = str(top.get("from") or ""), " ".join(str(top.get("subject") or "").split())
    except (TypeError, ValueError):  # headers it can't make sense of
        sender, subject = "", ""
    address, sent = email.utils.parseaddr(sender)[1].lower(), _when(top.get("date"))

    def said(verdict: str) -> list:
        if seen:
            seen(sent, sender, subject, verdict)
        return []

    if address in addresses:
        return said("yours")
    if sent < earliest:
        return said("before your first application")
    if PORTAL.search(address) and not (PORTAL_NEWS.search(subject) and not (
            PORTAL_OTHER.search(subject) and not re.search(r"antwort|geantwortet|repl", subject, re.I))):
        return said("the portal's own mail, not a message")
    raw = _body(imap, head.uid) if head.size <= MAX_SIZE else head.raw
    if raw is None:
        return said("gone before it could be read")
    try:
        mail = parse(raw, mine, head.thread)
    except Exception as e:  # noqa: BLE001 - one odd mail mustn't stop the rest
        return said(f"couldn't read it ({type(e).__name__}: {e})")
    if mail.portal and sum(bool(s.search(mail.hay)) for s in mine) * 2 >= max(len(mine), 1):
        f, _ = match(todo, mail, threads, True)
        if f and mail.at - f.since < COPY:
            return said("the portal's copy of your message")
    return take(cfg, store, mail, todo, threads, first, dry_run, notifier, said, _gmail_link(cfg["replies"], mail.id))


ABOUT_NONE = "not about a flat you applied to"


def take(cfg, store, mail: Mail, todo, threads, first, dry_run=False, notifier=None, said=lambda verdict: [],
         link: str | None = None, says: tuple[str, bool] | None = None) -> list[dict]:
    """A message from a landlord (a mail, or one on ImmoScout24: see messenger.py): kept, with the flat it's about
    moved on (STAGE_OF), if it's about one you applied to; returned in a list. `says`: what it says, (kind, automatic),
    when that's known some other way than its words."""
    k, automatic = says or kind(mail)
    f, why = match(todo, mail, threads, automatic)
    if not f:
        return said(f"{ABOUT_NONE}{': ' + why[0] if why else ''}")
    rows = [store.row(key) or r for key, r in zip(f.keys, f.rows)]
    before = next((r.stage for r in rows if r.stage), None)
    stage = stage_for(k, automatic)
    if not stage or RANK[stage] <= RANK[before]:
        stage = None
    action, nothing_to_do = immomio(store, action_of(k, mail.hay), mail.sender)
    reply = {"id": mail.id, "key": f.keys[0], "at": stamp(mail.at), "read_at": stamp(), "sender": mail.sender,
             "subject": mail.subject, "kind": k, "text": mail.own[:TEXT_CHARS], "link": link,
             "thread": mail.thread, "why": why, "stage_before": stage and before, "stage_set": stage,
             "automatic": int(automatic), "action": action}
    new = not dry_run and store.add_reply(reply)
    if (new or dry_run) and mail.thread:
        threads.setdefault(mail.thread, f.keys[0])
    if new:
        if stage:
            for key in f.keys:
                store.set_stage(key, stage)
        if nothing_to_do:
            store.tick([mail.id], True)
        log.info("reply: %s about %s (%s), from %s%s", k, f.keys[0], "; ".join(why), mail.sender,
                 " (Immomio: filed in your account, nothing to do)" if nothing_to_do else "")
        fresh = datetime.now() - mail.at < timedelta(hours=PUSH_HOURS)
        if notifier and cfg["replies"].get("push", True) and not first and fresh and k in PUSHED and not nothing_to_do:
            row = rows[0]
            notifier.push(f"{PUSHED[k]} · {headline(row.listing, row.verdict)}", f"{mail.sender}\n{mail.subject}",
                          reply["link"] or row.listing.url, key=row.listing.key,
                          label="Open mail" if reply["link"] else "Open ad")
        if not automatic:  # the house's address, a mass viewing (told.py)
            told.learn(cfg, store, rows, f"{mail.hay}\n{mail.own}", k, mail.sender, mail.at, first or not fresh, notifier)
    said(f"{k} about {f.keys[0]}: {'; '.join(why)}")
    return [{**reply, "flat": f, "new": new, "sign_in": mail.sign_in}]


# ---- the payload's part, and ✕ on a card

def for_flat(replies: dict[str, list[dict]], keys: list[str], read_on_is24: str | None = None,
             ticked: set[str] = frozenset()) -> list[dict]:
    """A flat's replies (on any of its ads), newest first, as its card shows them. A mail saying there's a message
    on ImmoScout24 (unread) goes once its messages have been read there (`read_on_is24`: when, see messenger.py).
    For the Applied tab's to-dos: `action`, the form one asks you to fill in, or the times an invitation lets you
    pick from (action_of; one read before that was kept has it in its text, if anywhere); `confirms`, it says that form came through; `ticked`, you ticked its to-do off."""
    mine = [r for k in keys for r in replies.get(k, []) if not r["dismissed"]]
    if read_on_is24 and any(r["id"].startswith("is24:") for r in mine):
        mine = [r for r in mine if not (r["kind"] == "unread" and r["at"] <= read_on_is24)]
    mine.sort(key=lambda r: r["at"], reverse=True)
    return [{**{k: r[k] for k in ("id", "at", "read_at", "sender", "subject", "kind", "automatic", "text", "link", "why")},
             "on": "is24" if r["id"].startswith("is24:") else "mail",
             "action": r.get("action") or action_of(r["kind"], r["text"]),
             "confirms": confirms(r), "ticked": r["id"] in ticked} for r in mine]


def dismiss(store: Store, keys: list[str], id: str, dismissed: bool) -> bool:
    """Not about this flat (or, `dismissed` False, it is after all): the stage it set goes back (or comes back),
    unless you've set another since."""
    r = store.reply(id)
    if not r or r["key"] not in keys or not store.dismiss_reply(id, dismissed):
        return False
    now = next((row.stage for k in keys if (row := store.row(k)) and row.stage), None)
    old, new = (r["stage_set"], r["stage_before"]) if dismissed else (r["stage_before"], r["stage_set"])
    if r["stage_set"] and now == old:
        for k in keys:
            store.set_stage(k, new)
    return True


def status(store: Store, cfg: dict) -> dict | None:
    """For the web UI's header: when the mailbox was last read, and what's wrong with it, if anything; the same for
    ImmoScout24's messages ("is24", see messenger.py)."""
    if not enabled(cfg):
        return None
    from . import messenger
    return {**(json.loads(store.meta_get("replies_status") or "null") or {"checked": None, "problem": None}),
            "is24": messenger.status(store)}


class _Idle:
    """A connection to the mailbox kept open for it to say when a mail comes in (IMAP IDLE, as mail apps do), so it's
    read then, not up to `every_minutes` later. Read-only, as the rest: it only listens."""

    def __init__(self, c: dict):
        self.c, self.imap = c, None
        self.count = self.before = 0  # the mails there: as last heard, and when it last read them

    def close(self) -> None:
        if self.imap:
            try:
                self.imap.shutdown()
            except OSError:
                pass
        self.imap = None

    def _heard(self, line: bytes) -> bool:
        """What the mailbox said unasked: True once there's a mail that wasn't there when it was last read."""
        if line[:5].upper() == b"* BYE":
            raise imaplib.IMAP4.abort(line.decode("utf-8", "replace"))
        m = re.match(rb"\* (\d+) (EXISTS|EXPUNGE)\b", line, re.I)
        if m and m[2].upper() == b"EXPUNGE":  # one gone: the rest move down
            self.count, self.before = self.count - 1, self.before - 1
        elif m:
            self.count = int(m[1])
        return self.count > self.before

    def wait(self, until: float) -> bool:
        """True once a mail comes in (or came in while the mailbox was being read), False when `until` (a
        time.monotonic()) comes first. Raises when the mailbox can't be watched: the caller closes it, and waits."""
        imap = self.imap
        if imap is None:
            imap = self.imap = _connect(self.c)
            if "IDLE" not in imap.capabilities:
                raise imaplib.IMAP4.error("the mailbox can't say when mail comes in (no IDLE)")
            typ, data = imap.select(_all_mail(imap), readonly=True)
            if typ != "OK":
                raise imaplib.IMAP4.error("couldn't open the mailbox to watch it")
            self.count = int(data[0] or 0)
            for name in ("EXISTS", "RECENT", "EXPUNGE"):
                imap.response(name)  # heard: what's there now
        else:  # it's been read since: what came in meanwhile, if anything
            self.before = self.count
            imap.noop()
            for name in ("EXPUNGE", "EXISTS"):
                for n in imap.response(name)[1]:
                    if n is not None:
                        self._heard(b"* %s %s" % (n, name.encode()))
            if self.count > self.before:
                return True
        self.before = self.count
        tag = imap._new_tag()
        imap.send(tag + b" IDLE\r\n")
        came = False
        while not (line := imap._get_line()).startswith(b"+"):
            if line.startswith(tag):
                raise imaplib.IMAP4.error(f"IDLE: {line.decode('utf-8', 'replace')}")
            came = self._heard(line) or came
        while not came and (left := until - time.monotonic()) > 0:
            imap.sock.settimeout(left)
            try:
                line = imap._get_line()
            except TimeoutError:
                imap.file = imap.sock.makefile("rb")  # one that timed out doesn't read again
                break
            came = self._heard(line)
        imap.sock.settimeout(60)
        imap.send(b"DONE\r\n")
        while not (line := imap._get_line()).startswith(tag):
            came = self._heard(line) or came
        if line[len(tag):].split()[:1] != [b"OK"]:
            raise imaplib.IMAP4.error(f"IDLE: {line.decode('utf-8', 'replace')}")
        return came


class Watcher:
    """Reads the mailbox as mail comes in (_Idle), and every `every_minutes` anyway, while --loop runs."""

    def __init__(self, cfg: dict, notifier: Notifier | None = None, casa=None, applier=None):
        self.cfg, self.notifier, self.casa, self.applier = cfg, notifier, casa, applier
        self.said: str | None = None  # the problem last logged, so it's logged once
        self.idle = _Idle(cfg["replies"]) if cfg["replies"].get("idle", True) else None
        self.idle_said: str | None = ""  # the same for watching it ("": not watched yet)
        self.again = False  # there's a mail to read again once a flat's marked applied (check's replies_again)

    def once(self) -> None:
        APPLIED.clear()  # one marked applied from here on gets it read again
        with Store(self.cfg["run"]["db_path"]) as store:
            was = status(store, self.cfg) or {}
            try:
                found = check(self.cfg, store, self.notifier)
            except Exception as e:  # noqa: BLE001 - the flat hunt goes on without it
                problem = _problem(e, self.cfg["replies"]["imap_host"])
                if problem != self.said:
                    log.warning("replies: couldn't read the mailbox: %s", problem)
                self.said = problem
                store.meta_set("replies_status", json.dumps({**was, "problem": problem}))
                return
            if self.said:
                log.info("replies: reading the mailbox works again")
            self.said = None
            self.again = json.loads(store.meta_get("replies_again") or "[]") != []
            if self.applier:  # a form a landlord's mail asks for: the helper fills it in (and sends it) by itself
                try:
                    self.applier.follow_up(store, follow_ups(store, found))
                except Exception as e:  # noqa: BLE001
                    log.warning("replies: couldn't open a form a mail asks for in Firefox (%s)", e)
            store.meta_set("replies_status", json.dumps({"checked": time.time(), "problem": None,
                                                          "live": bool(self.idle and self.idle.imap)}))
            from . import messenger
            try:
                messenger.open_if_waiting(self.cfg, store)  # a message on ImmoScout24: the helper reads it there
            except Exception as e:  # noqa: BLE001
                log.warning("replies: couldn't open ImmoScout24's messenger in Firefox (%s)", e)
        new = [r for r in found if r["new"]]
        if new:
            log.info("replies: %d new", len(new))
            if self.casa:
                self.casa.poke()

    def _applied(self) -> bool:
        """A flat's just been marked applied while there's a mail to read again for it (check's replies_again)."""
        return self.again and APPLIED.is_set()

    def _nap(self, until: float) -> None:
        while (left := until - time.monotonic()) > 0 and not self._applied():
            time.sleep(min(left, AGAIN_SECONDS) if self.again else left)

    def wait(self) -> None:
        """Until a mail comes in, or `every_minutes` pass; just the latter when the mailbox can't be watched. Sooner
        when a flat's marked applied while there's a mail to read again (replies_again): it may be about that one."""
        until = time.monotonic() + float(self.cfg["replies"]["every_minutes"]) * 60
        if self.idle:
            try:
                came = False
                while not came and time.monotonic() < until and not self._applied():
                    came = self.idle.wait(min(until, time.monotonic() + AGAIN_SECONDS) if self.again else until)
            except Exception as e:  # noqa: BLE001 - it's read every `every_minutes` all the same
                self.idle.close()
                problem = _problem(e, self.cfg["replies"]["imap_host"])
                if problem != self.idle_said:
                    log.info("replies: can't watch the mailbox for new mail (%s); reading it every %s min", problem,
                             self.cfg["replies"]["every_minutes"])
                self.idle_said = problem
            else:
                if self.idle_said is not None:
                    log.info("replies: watching the mailbox: new mail is read as it comes in")
                    self.idle_said = None
                if came:
                    time.sleep(SETTLE_SECONDS)
                    return
        self._nap(until)

    def _run(self) -> None:
        time.sleep(START_SECONDS)
        while True:
            self.once()
            self.wait()


def start(cfg: dict, notifier: Notifier | None = None, casa=None, applier=None) -> Watcher | None:
    """Starts reading the mailbox in the background, if [replies] has a user and password. `applier`
    (apply.Applier): to open the forms new mails ask for, for the Firefox helper (follow_ups)."""
    if not enabled(cfg):
        return None
    watcher = Watcher(cfg, notifier, casa, applier)
    threading.Thread(target=watcher._run, name="replies", daemon=True).start()
    return watcher
