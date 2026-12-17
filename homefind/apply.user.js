// ==UserScript==
// @name         homefind: ImmoScout24 contact form
// @namespace    homefind
// @version      __VERSION__
// @description  Fills in the ads' contact forms (ImmoScout24, Immowelt, Kleinanzeigen, WG-Gesucht, the municipal landlords) and the forms landlords' mails ask for (everreal's, Wohnungshelden's) with your details from homefind's apply.toml, tells homefind once one is sent, and hands it what landlords wrote you in ImmoScout24's messenger.
// @match        https://www.immobilienscout24.de/*
// @match        https://www.immowelt.de/*
// @match        https://www.kleinanzeigen.de/*
// @match        https://www.wg-gesucht.de/*
// @match        https://www.gewobag.de/*
// @match        https://www.degewo.de/*
// @match        https://www.howoge.de/*
// @match        https://stadtundland.de/*
// @match        https://www.gesobau.de/*
// @match        https://www.wbm.de/*
// @match        https://www.berlinovo.de/*
// @match        https://app.wohnungshelden.de/*
// @match        https://tenant.immomio.com/*
// @match        https://vermietung.degewo.de/*
// @match        https://*.everreal.co/*
// @include      http://localhost:__PORT__/*
// @connect      localhost
// @grant        GM_xmlhttpRequest
// @grant        GM_openInTab
// @grant        GM_setValue
// @grant        GM_addValueChangeListener
// @grant        window.close
// @grant        unsafeWindow
// @run-at       document-start
// @noframes
// @updateURL    http://localhost:__PORT__/homefind.user.js
// @downloadURL  http://localhost:__PORT__/homefind.user.js
// ==/UserScript==

// homefind's Firefox helper (homefind serves it at /homefind.user.js, for Tampermonkey; apply.py
// has the whole story). Its @name stays as it was: Tampermonkey tells scripts apart by it.
// On an ad (on the sites in SITES) it fills in the contact form with what's in apply.toml when
// homefind opened the ad for that (#homefind=fill from ✉ Apply, =auto or =send from auto-apply;
// send also presses the form's send button; &key= says which of homefind's flats it is), or when
// you press "✉ Fill in" in the corner. Where the form is on a page of its own (WG-Gesucht's message
// page, a landlord's Wohnungshelden or Immomio form) it goes there in the same tab and carries on.
// The forms a landlord's mail asks you to fill in after you applied (everreal's for Adler, Core and the like;
// Wohnungshelden's for Gewobag, degewo, berlinovo) it fills in the same way, opened from the to-do on homefind's
// Applied tab (#homefind=fill&key=…) or with "✉ Fill in".
// Whenever a form is sent on an ad, it tells homefind, which moves the ad to Applied. apply.toml names
// the fields the way ImmoScout24's German form does; SAME finds them on its English pages (filled in
// as they are) and on the other sites too.
// On any ImmoScout24 page, when homefind says it's due, it reads your conversations in ImmoScout24's messenger
// (read-only: they stay unread there) and hands them to homefind, which has the replies on the cards (messenger.py).
(() => {
  "use strict";
  const HOMEFIND = "http://localhost:__PORT__";
  const VERSION = "__VERSION__";
  // On homefind's own page: ✉ Apply opens the ad in a tab behind this one (a page can't, the helper can), so you stay
  // on the card and see how it goes there: the robot puzzle too. Not when the page itself said no (can't apply),
  // nor for a plain open (Autofill off) or a click that asked for something else (Ctrl, middle button).
  if (location.origin === HOMEFIND) {
    // Which helper is on the page: Tampermonkey puts a newer one only into pages loaded after it came, and
    // homefind's page reloads itself for it (see helperStale in ui.html).
    const mark = () => document.documentElement && (document.documentElement.dataset.homefindHelper = VERSION);
    if (!mark()) addEventListener("DOMContentLoaded", mark, { once: true });
    addEventListener("click", (e) => {
      const a = e.target.closest?.('a[data-act="fill"]');
      if (!a || e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey ||
          !/#homefind=/.test(a.href)) return;
      e.preventDefault();
      GM_openInTab(a.href, { active: false, insert: true, setParent: true });
    });
    return;
  }
  // The site it's on (see @match): homefind's source for it (the municipal landlords' ads come from
  // inberlinwohnen), the ad in an ad page's address (its path and query, as homefind's apply.FORMS
  // finds it in the ad's link), whether you have to be logged in to write (on ImmoScout24 your Plus
  // profile only goes along then; on Immowelt the e-mail can come from apply.toml), and `form`: a
  // link to the ad's contact form on a page of its own. On the newer sites (`strict`) it only presses
  // buttons that stay on the page: their links elsewhere are the site's menus. Wohnungshelden and
  // Immomio host landlords' forms: those know the ad from the link homefind or the helper opened.
  // Wohnungshelden's (and degewo's own copy of it) and everreal's also have the forms a landlord's mail
  // asks you to fill in once you've applied (`form`); everreal's say which of the landlord's listings in
  // their address (`ad`, which homefind finds in the mail that asked: apply.key_of), on each landlord's
  // own site (adler-ag.everreal.co, core-berlin.everreal.co, …), where you sign in with a link they e-mail you.
  const EVERREAL = { source: "everreal", name: "everreal", ad: /^\/(?:candidates|app)\/public\/apply\/([\w-]+)\//, login: true, strict: true,
                     form: /\/public\/apply\/[\w-]+\/applications\// };
  const SITE = {
    "www.immobilienscout24.de": { source: "immoscout", name: "ImmoScout24", ad: /^\/(?:en\/)?expose\/(\d+)/, login: true },
    "www.immowelt.de": { source: "immowelt", name: "Immowelt", ad: /^\/expose\/([\w-]+)/, login: false },
    "www.kleinanzeigen.de": { source: "kleinanzeigen", name: "Kleinanzeigen", ad: /^\/s-anzeige\/[^/]+\/(\d+)/, login: true, strict: true },
    "www.wg-gesucht.de": { source: "wggesucht", name: "WG-Gesucht", ad: /^\/[^?]*\.(\d+)\.html/, login: true, strict: true,
                           form: /\/nachricht-senden\// },
    "www.gewobag.de": { source: "inberlinwohnen", name: "Gewobag", ad: /\/mietangebote\/([\w-]+)/, strict: true },
    "www.degewo.de": { source: "inberlinwohnen", name: "degewo", ad: /^\/de\/properties\/([\w-]+)\.html/, strict: true },
    "www.howoge.de": { source: "inberlinwohnen", name: "HOWOGE", ad: /(?:\/detail\/|\[obid\]=)([\d-]+)/, strict: true,
                       form: /\/bewerbungsprozess\.html/ },
    "stadtundland.de": { source: "inberlinwohnen", name: "STADT UND LAND", ad: /^\/wohnungssuche\/([^?]+)/, strict: true },  // 1001%2F5246%2F00268
    "www.gesobau.de": { source: "inberlinwohnen", name: "GESOBAU", strict: true },
    "www.wbm.de": { source: "inberlinwohnen", name: "WBM", ad: /\[immobilie\]=([\w/-]+)/, strict: true },
    "www.berlinovo.de": { source: "inberlinwohnen", name: "berlinovo", ad: /^\/de\/wohnung-id\/([\w-]+)/, strict: true },
    "app.wohnungshelden.de": { source: "", name: "Wohnungshelden", strict: true, form: /\/property\/application\/form\// },
    "vermietung.degewo.de": { source: "", name: "degewo", strict: true, form: /\/property\/application\/form\// },
    "tenant.immomio.com": { source: "", name: "Immomio", login: true, strict: true },
  }[location.hostname] || (/\.everreal\.co$/.test(location.hostname) ? EVERREAL : null);
  if (!SITE) return;
  const address = () => { try { return decodeURIComponent(location.pathname + location.search); } catch { return location.pathname + location.search; } };
  const adId = () => SITE.ad && address().match(SITE.ad)?.[1];
  // The landlords' forms elsewhere (Wohnungshelden's, Immomio's), linked from their ads.
  const ELSEWHERE = /^https:\/\/(app\.wohnungshelden\.de\/public|tenant\.immomio\.com\/(?:[\w-]+\/)?apply)/;

  // What homefind opened this tab for, from the address it opened (#homefind=fill&key=…) and kept for
  // the tab's site (sessionStorage) as it goes on to the form: how (fill, auto or send, until it's
  // started), homefind's flat (key) and the ad (site, ad) it started from.
  const asked = new URLSearchParams(location.hash.match(/homefind=(?:fill|auto|send)\b.*$/)?.[0] ?? "");
  let job = null;
  try { job = JSON.parse(sessionStorage.getItem("homefind:job") || "null"); } catch {}
  if (asked.get("homefind")) {
    job = { how: asked.get("homefind"), key: asked.get("key") || undefined,
            site: asked.get("site") || SITE.source, ad: asked.get("ad") || adId() || "" };
  }
  const keepJob = () => { try { sessionStorage.setItem("homefind:job", JSON.stringify(job)); } catch {} };
  if (job) keepJob();
  // The ad this page is for: {site, ad, key}, the key only when homefind's job is for this very ad (a site
  // can move to another ad without loading). On a form page of its own, the ad the job came from.
  const ref = () => {
    const ad = adId();
    if (ad) return { site: SITE.source, ad, key: job && job.site === SITE.source && job.ad === ad ? job.key : undefined };
    return job && (job.ad || job.key) ? { site: job.site, ad: job.ad || "", key: job.key } : null;
  };
  // A bot check in place of the ad (Immowelt's DataDome slider, ImmoScout24's own): the ad comes after it.
  const botCheck = () => !!document.querySelector('iframe[src*="captcha"], script[src*="captcha"], img[src*="captcha"], [id*="captcha" i]');
  // ImmoScout24's security check, which can take the form's place once you press send: characters from a
  // picture to type in ("Sicherheitsabfrage" / "Security check", then "Bestätigen"). The message isn't sent until then.
  const securityCheck = () => [...document.querySelectorAll('img[src*="captcha"]')].some(shown) ||
    [...document.querySelectorAll("h1, h2, h3, h4, h5")].some((h) => shown(h) && /^(sicherheitsabfrage|security check)$/i.test(textOf(h)));
  // The ad was taken down: ImmoScout24's "Listing was deactivated" / "Inserat wurde deaktiviert" in its place (in
  // either language: a translating extension may have been at it), with its Message button greyed out.
  const TAKEN_DOWN = /^(das |dieses |the |this )?(inserat|angebot|exposé|expose|objekt|anzeige|listing|ad|offer|property)( wurde| ist| was| has been| is)? (deaktiviert|gelöscht|nicht mehr (verfügbar|aktiv|online)|deactivated|deleted|no longer (available|active|online))\b/i;
  const takenDown = () => [...document.querySelectorAll("h1, h2, h3, h4, h5, h6, [role=alert], [role=status], strong, b, p, span, div")]
    .map((el) => textOf(el)).find((t) => t.length < 120 && TAKEN_DOWN.test(t));
  const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
  const norm = (s) => String(s ?? "").replace(/[*\s]+/g, " ").trim().toLowerCase();
  const digits = (s) => String(s ?? "").replace(/\D/g, "");
  const shown = (el) => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== "hidden";
  // (without the zero-width space MUI's dropdowns show when nothing's picked, on everreal)
  const textOf = (el) => (el?.innerText ?? el?.textContent ?? "").replace(/[\u200b-\u200d\ufeff]/g, "").replace(/\s+/g, " ").trim();
  // (a row of buttons where one stays pressed is one field too: everreal's "Do you have pets?" No | Yes)
  const CONTROLS = "input, select, textarea, [role=switch], [role=checkbox], [role=combobox], button[aria-haspopup=listbox], " +
                   "[role=group]:has(> button[aria-pressed])";
  // The form's send button ("Abschicken in 5 s" while ImmoScout24 makes you wait), and its name.
  const SUBMIT = /^(abschicken|absenden|senden|nachricht senden|(kontakt)?anfrage (senden|versenden|absenden)|bewerbung (senden|versenden|absenden)|kontaktieren|send|send (message|request|enquiry|inquiry|application)|submit|(kurze )?anfrage (senden|absenden|abschicken)( stattdessen)?|(submit|send) (a |an )?(short )?(inquiry|enquiry)( instead)?)( in \d+ s)?$/i;
  const sendName = (b) => (textOf(b) || b?.value || "Abschicken").replace(/ in \d+ s$/i, "");
  // What the sites say once a message is sent (in German, then in English).
  const sentTexts = () => textOf(document.body).match(new RegExp(
    "(nachricht|anfrage|kontaktfrage|bewerbung)[^.]{0,60}(gesendet|versendet|verschickt|übermittelt|eingegangen)|erfolgreich (gesendet|versendet|verschickt|übermittelt)|" +
    "vielen dank für (ihre|deine) (anfrage|bewerbung|nachricht|interesse)|vielen dank für das übermitteln|thank you for (submitting|sending) your|" +
    "\\b(message|request|enquiry|inquiry)\\b[^.]{0,60}\\b(sent|delivered|submitted)\\b|\\b(successfully (sent|delivered|submitted)|(sent|delivered|submitted) successfully)\\b",
    "gi")) || [];
  // Words that mean the same on these forms, labels and options alike: ImmoScout24's German ones (as
  // apply.toml has them), Immowelt's and ImmoScout24's English ones, as the sites' own texts have them.
  const SAME = [
    ["Anrede", "Salutation"], ["Herr", "Mr."], ["Frau", "Ms."], ["Divers", "Neutral", "Diverse"],
    ["Vorname", "First name"], ["Nachname", "Last name"], ["E-Mail", "E-Mail-Adresse", "Email"],
    ["Telefonnummer", "Telefon", "Phone number", "Cell phone number", "Mobile phone number"],
    ["Mobilfunknummer", "Mobile phone number", "Mobile number", "Cell phone number"],
    ["Straße", "Street"], ["Hausnummer", "Nr.", "House number"], ["Postleitzahl", "PLZ", "Postal code"], ["Ort", "City"],
    ["Einzugstermin", "Gewünschtes Einzugsdatum", "Move-in date", "Desired move-in date"],
    ["ab sofort", "So bald wie möglich", "From now on"], ["flexibel", "Ich bin flexibel", "Flexible"],
    ["Haushaltsgröße", "Haushaltstyp", "Household size"], ["Einpersonenhaushalt", "Single-person household"],
    ["Zwei Erwachsene", "Two adults"], ["Familie", "Family"], ["Wohngemeinschaft", "Shared flat"],
    ["Erwachsene", "Adults"], ["Kinder", "Davon Kinder", "davon Anzahl Kinder", "Children"], ["Haustiere", "Pets", "Do you have pets?"],
    ["Anzahl der einziehenden Personen", "Anzahl einziehende Personen", "Gesamtzahl der einziehenden Personen",
     "Number of people in household", "Total number of people moving in"],
    ["Beschäftigungsart", "Beschäftigungsstatus", "Employment type"],
    ["Angestellte:r", "Angestellte(r)", "Employee"], ["Arbeiter:in", "Arbeite(r)", "Worker"],
    ["Selbstständige:r", "Selbstständige(r)", "Self-employed"], ["Beamter:Beamtin", "Beamte(r)", "Civil servant"],
    ["Auszubildende:r", "Auszubildende(r)", "Trainee"], ["Student:in", "Studierende(r)", "Student"],
    ["Arbeitssuchende:r", "Arbeitssuchende(r)", "Job seeker"], ["Rentner:in", "Rentner(in)", "Retired"],
    ["Befristet", "Fixed-term"], ["Unbefristet", "Permanent"],
    ["Monatliches netto Haushaltseinkommen", "Haushalts-Nettoeinkommen", "Monatliches Haushaltsnettoeinkommen", "Monthly net household income", "Net monthly household income", "Net monthly income"],
    ["Bewerbungsunterlagen", "Application documents"], ["Vorhanden", "Available"], ["Nicht vorhanden", "Not available"],
    ["Nutzung für gewerbliche Zwecke", "Use for commercial purposes"],
    ["Mietrückstände in den letzten 5 Jahren", "Rent arrears in the last 5 years"],
    ["Insolvenzverfahren in den letzten 5 Jahren", "Insolvency proceedings in the last 5 years"],
    ["Raucher:in", "Smoker", "Does anyone in the household smoke?"],
    // Gewobag's on Wohnungshelden, as a translating extension has them
    ["Stellen Sie diese Wohnungsanfrage für sich selbst", "Are you submitting this housing request for yourself",
     "Are you making this housing request for yourself"],
    ["für mich selbst", "For myself"],
    ["Hiermit bestätigen Sie, dass die von Ihnen gemachten Angaben den Tatsachen entsprechen",
     "You hereby confirm that the information you have provided is true", "You hereby confirm that the information you have provided is correct"],
    ["Geburtsdatum", "Date of birth"], ["Beruf", "Occupation"], ["Arbeitgeber", "Employer name"], ["Ja", "Yes"], ["Nein", "No"],
    ["Anbieter:in darf dein Profil sehen", "Agent may view your profile", "Mein Profil mitsenden"],
    ["Anbieter:in folgen für Inserate & Profi-Tipps", "Follow agent for listings & pro tips"],
    ["Erhalte Angebote von Umzugsfirmen", "Receive offers from moving companies"],
    ["Stich hervor: Ja zur Kautionsbürgschaft+", "Stand out: Choose Kautionsbürgschaft+"],
  ];
  const alike = (word) => {
    const w = norm(word);
    return (SAME.find((group) => group.some((s) => norm(s) === w)) || [word]).map(norm);
  };

  // ---- talking to homefind
  const call = (method, path, body, timeout = 10000) => new Promise((done, fail) => GM_xmlhttpRequest({
    method, url: HOMEFIND + path, timeout,
    headers: { "Content-Type": "application/json" }, data: body ? JSON.stringify(body) : undefined,
    onload: (r) => r.status < 300 ? done(r.responseText ? JSON.parse(r.responseText) : null)
                                  : fail(Object.assign(new Error(r.responseText || `homefind answered HTTP ${r.status}`),
                                                       { status: r.status })),
    onerror: () => fail(new Error(`homefind isn't running (${HOMEFIND})`)),
    ontimeout: () => fail(new Error("homefind didn't answer")),
  }));
  // How the application is going, for the ad's card in homefind (it ignores ads it doesn't know). Settles once
  // homefind has it (or couldn't be reached).
  const report = (step, body) => {
    const r = ref();
    return r ? call("POST", "/api/apply-report", { ...r, step, ...body }).catch(() => {}) : Promise.resolve();
  };
  const tell = (step, note, by) => report(step, { note, by });
  // A pause between two clicks. In a tab out of sight (behind homefind's own, or the window down while you answer on
  // the phone) Firefox makes a timer wait a second or more, so there homefind keeps the time.
  const pause = (ms) => document.hidden ? call("GET", `/api/apply-pause?ms=${Math.round(ms)}`, null, ms + 5000).catch(() => sleep(ms))
                                        : sleep(ms);
  // `tick` every `ms` until it says it's done (true), timed like `pause` and not by setInterval: in the ad's tab
  // behind homefind's, while you answer a security check there, Firefox held the interval back for many seconds, so
  // your answer waited at homefind for the helper to ask again, and then for it to see the message sent. A wait
  // that started in sight ends as the tab goes out of sight.
  async function every(ms, tick) {
    for (;;) {
      try {
        if (await tick()) return;
      } catch { /* the next one, as with setInterval */ }
      await (document.hidden ? pause(ms) : new Promise((done) => {
        const go = () => { clearTimeout(timer); document.removeEventListener("visibilitychange", go); done(); };
        const timer = setTimeout(go, ms);
        document.addEventListener("visibilitychange", go);
      }));
    }
  }
  // How long a security check's report waits at homefind for your answer, which comes back the moment you give it.
  const ANSWER_WAIT = 20;
  // Only one tab's report waits there at a time (Firefox gives all the tabs 6 connections to homefind between them):
  // it hears of every ad's answer, and hands the others' to their tabs here (the others ask again every couple of
  // seconds too). homefind says which flat this tab's ad is (`key`) when it answers a security check's report.
  const ANSWER_SHARED = "homefind:answer";
  let checkKey = null;
  const heard = (said) => {
    if (said?.key) checkKey = said.key;
    if (said?.other) try { GM_setValue(ANSWER_SHARED, { ...said.other, at: Date.now() }); } catch { /* asked again */ }
    return said;
  };
  try {
    GM_addValueChangeListener(ANSWER_SHARED, (name, before, a) => {
      if (!a?.answer || !checkKey || a.key !== checkKey) return;
      typeCheck(a).catch(() => {});
      pickWall(a).catch(() => {});
    });
  } catch { /* an older Tampermonkey: this tab hears its answer when it asks */ }

  // ---- the box in the corner: what it did, and "✉ Fill in" (or "⟳ Update helper", see offerUpdate)
  let box;
  function panel() {
    if (box) return box;
    const host = document.createElement("div");
    host.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647";
    const root = host.attachShadow({ mode: "closed" });
    root.innerHTML = `<style>
      .box { font: 14px/1.4 system-ui, sans-serif; background: #fff; color: #1d1d1b; border: 1px solid #d5d5cf;
             border-radius: 12px; box-shadow: 0 6px 24px rgba(0,0,0,.18); padding: 10px 12px; max-width: 340px;
             display: grid; gap: 8px; }
      .head { display: flex; gap: 10px; align-items: center; justify-content: space-between; }
      b { color: #1f6f5c; } p { margin: 0; } p.wait { color: #a2560c; } p.bad { color: #a3322a; } p.ok { color: #1b7a4c; }
      button { font: inherit; font-weight: 600; border: 0; border-radius: 8px; padding: 6px 12px; cursor: pointer;
               background: #1f6f5c; color: #fff; }
      button:disabled { opacity: .6; cursor: default; }
    </style><div class="box"><div class="head"><b>homefind</b><button id="go">✉ Fill in</button>` +
      `<button id="up" hidden>⟳ Update helper</button></div><p id="say" hidden></p></div>`;
    document.documentElement.append(host);
    box = { host, say: root.getElementById("say"), go: root.getElementById("go"), up: root.getElementById("up") };
    box.go.addEventListener("click", () => run("fill"));
    box.up.addEventListener("click", () => {
      updating = true;
      window.open(HOMEFIND + "/homefind.user.js", "_blank");  // Tampermonkey's install page, in a tab of its own
    });
    return box;
  }
  // homefind has a newer helper than this one (it says so on an ad, or won't hand this one apply.toml's
  // details): the corner box offers it instead of ✉ Fill in. Back on this tab after Update helper, the page
  // reloads with the new one, which carries on with what this one was asked to do (`how`, see run).
  let updating = false, resume = null;
  function offerUpdate(note, how) {
    const b = panel();
    if (how) resume = how;
    b.go.hidden = true;
    b.up.hidden = false;
    say(note.replace(/\.?$/, "."), "wait");
  }
  document.addEventListener("visibilitychange", () => {
    if (!updating || document.visibilityState !== "visible") return;
    if (resume && ref()) {
      job = { ...(job || { site: SITE.source, ad: adId() || "" }), how: resume };
      keepJob();
    }
    location.reload();
  });
  function say(text, kind = "") {
    const b = panel();
    b.say.textContent = text;
    b.say.className = kind;
    b.say.hidden = !text;
  }

  // ---- filling in the form. Fields are found by their labels, as on screen, so apply.toml can name
  // them the way the form does ("Haustiere" for "Haustiere (außer Kleintiere, z. B. Hamster)").

  // The field's label: its <label>, aria-labelledby (but not the value a dropdown's button shows in
  // itself) or aria-label, else the text next to it in the smallest box around it that holds no other field.
  const labelOf = (el) => {
    const ids = el.getAttribute("aria-labelledby");
    const own = el.labels?.length ? textOf(el.labels[0])
      : ids ? [...new Set(ids.split(/\s+/).map((id) => document.getElementById(id)).filter((n) => n && !el.contains(n))
                           .map((n) => textOf(n).replace(/\s*\*$/, "")))].join(" ")  // (Wohnungshelden names it twice)
      : el.getAttribute("aria-label");
    if (own) return own;
    for (let p = el.parentElement, i = 0; p && i < 5; p = p.parentElement, i++) {
      if ([...p.querySelectorAll(CONTROLS)].some((c) => !c.contains(el) && !el.contains(c))) break;
      const text = [...p.childNodes].filter((n) => !n.contains(el) && !(n.matches?.(CONTROLS) || n.querySelector?.(CONTROLS)))
        .map(textOf).join(" ").trim();
      if (text) return text;
    }
    return el.getAttribute("placeholder") || "";
  };
  // The ad's button for writing to the landlord (`skip`: ones pressed already). On Immowelt the
  // message box can be one more press away, behind "Nachricht hinzufügen" (ADD).
  const ADD = /^(nachricht hinzufügen|add (a )?message)$/i;
  const leaves = (b) => {  // a link to another page
    const href = b.matches("a[href]") && b.getAttribute("href");
    return !!href && !/^(#|javascript:)/i.test(href) && new URL(b.href).pathname !== location.pathname;
  };
  const buttonsBut = (skip) => [...document.querySelectorAll("button, a, [role=button]")]
    .filter((b) => shown(b) && !skip.has(b) && !(SITE.strict && leaves(b)));
  const opener = (skip = new Set()) => {
    const buttons = buttonsBut(skip);
    return buttons.find((b) => ADD.test(textOf(b))) ||
           buttons.find((b) => /^(nachricht( schreiben| senden)?|anbieter:?(in)? kontaktieren|kontaktieren|kontakt aufnehmen|anfrage (senden|stellen)|e-mail senden|(jetzt )?bewerben|besichtigung anfragen)$/i.test(textOf(b))) ||
           buttons.find((b) => /^(((send|write)( a)? )?message|contact( the)?( provider| landlord| agent| owner)?|send (an )?(e-?mail|request|enquiry|inquiry))$/i.test(textOf(b))) ||
           buttons.find((b) => /nachricht|kontaktieren|message|contact/i.test(textOf(b)) &&
                               !/hilfe|melden|teilen|help|report|share|contact us|^messages$/i.test(textOf(b)));
  };
  const messageBox = () => {  // (not WG-Gesucht's notes on an ad, for yourself)
    const boxes = [...document.querySelectorAll("textarea")].filter((t) => shown(t) && !t.disabled &&
                                                                      !/note|notiz/i.test(t.id + " " + t.name + " " + t.className));
    return boxes.find((t) => /nachricht|message|anmerkung|mitteilung/i.test(labelOf(t) + " " + t.name + " " + t.id)) ||
           boxes.find((t) => t.closest("form"));
  };
  // The ad's contact form on a page of its own: its link (SITE.form, or a landlord's form on Wohnungshelden
  // or Immomio, linked or in a frame), which the helper follows in this tab (see goTo).
  // Never this very page (logged out, WG-Gesucht's message page can link to itself).
  const formPage = () => [...document.querySelectorAll("a[href], iframe[src]")].map((el) => el.href || el.src || "")
    .find((h) => /^https:/.test(h) && new URL(h).pathname !== location.pathname &&
                 (ELSEWHERE.test(h) || (SITE.form?.test(h) && new URL(h).origin === location.origin)));
  // On a form page of its own (SITE.form, Wohnungshelden's, Immomio's), a form with no message box: HOWOGE's
  // asks for your name and e-mail only, Gewobag's follow-up form on Wohnungshelden for how many move in, for
  // whom and a mobile number (with no e-mail field, and nothing marked required but by a star in its label).
  const typedIn = (form) => [...form.querySelectorAll("input, select, textarea")].filter((el) => shown(el) && !el.disabled &&
    !el.closest("[aria-hidden=true]") && !(el.matches("input") && /^(hidden|submit|button|file|image|reset|checkbox|radio)$/.test(el.type)));
  const bareForm = () => {
    if (!SITE.form?.test(location.href) && !ELSEWHERE.test(location.href)) return null;
    const forms = [...document.querySelectorAll("form")];
    return forms.find((f) => f.querySelector("input[type=email], input[required]")) || forms.find((f) => typedIn(f).length);
  };
  // A form that comes after steps of its own (HOWOGE's: notes to tick, each in a panel with Weiter, outside the
  // <form>): the box that holds them all.
  const withSteps = (form) => {
    for (let p = form.parentElement; p && p !== document.body; p = p.parentElement) {
      if ([...p.querySelectorAll("button, [role=button]")].some((b) => !form.contains(b) && /^(weiter|next)$/i.test(textOf(b)))) return p;
    }
    return form;
  };
  // "ab sofort" in a field that wants a date (Wohnungshelden's "Ab wann können Sie die Wohnung anmieten?",
  // TT.MM.JJJJ; everreal's "Desired move-in date", MM/DD/YYYY): today's.
  const DATE_MASK = /^((tt|dd)\.mm\.(jjjj|yyyy)|mm\/dd\/yyyy|dd\/mm\/yyyy)$/i;
  // A date apply.toml gives as TT.MM.JJJJ (Geburtsdatum) goes in the field's order too.
  const asDate = (el, want) => {
    const given = String(want).match(/^(\d{1,2})\.(\d{1,2})\.(\d{4})$/);
    if (!given && !/^(ab )?sofort$/i.test(String(want))) return want;
    const d = new Date(), two = (n) => String(n).padStart(2, "0");
    const [day, month, year] = given ? [two(given[1]), two(given[2]), given[3]]
                                     : [two(d.getDate()), two(d.getMonth() + 1), d.getFullYear()];
    if (el.type === "date") return `${year}-${month}-${day}`;
    const mask = (el.placeholder || "").toLowerCase();
    return mask === "mm/dd/yyyy" ? `${month}/${day}/${year}` : mask === "dd/mm/yyyy" ? `${day}/${month}/${year}`
         : DATE_MASK.test(mask) ? `${day}.${month}.${year}` : want;
  };
  // A date field that keeps day, month and year apart as you type (MUI's, on everreal) takes a whole date only
  // pasted in, over all of it.
  const paste = async (el, text) => {
    el.focus();
    await sleep(50);
    el.select();
    const data = new DataTransfer();
    data.setData("text/plain", text);
    const event = new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true });
    try { event.clipboardData?.setData("text/plain", text); } catch {}  // Firefox gives the event an empty one of its own
    el.dispatchEvent(event);
    await sleep(100);
    el.blur();
  };
  // Goes there, telling the page there what to do (the same as here) and which ad it's for.
  const goTo = (href, how) => {
    const r = ref() || {};
    const tell = new URLSearchParams({ homefind: how, ...(r.key ? { key: r.key } : {}), site: r.site || SITE.source, ad: r.ad || "" });
    location.assign(href.replace(/#.*$/, "") + "#" + tell);
  };
  // How React (and the like) take a value: through the element's own setter, then an input event.
  const put = (el, value) => {
    const proto = { SELECT: HTMLSelectElement, TEXTAREA: HTMLTextAreaElement }[el.tagName] || HTMLInputElement;
    el.focus();
    Object.getOwnPropertyDescriptor(proto.prototype, "value").set.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    el.blur();
  };
  const isOn = (el) => el.matches("input") ? el.checked : el.getAttribute("aria-checked") === "true" ||
                                                          !!el.querySelector("input:checked");
  const toggles = (el) => el.matches("[role=group]");  // (CONTROLS' row of buttons)
  // A dropdown that's a text box to search its options in (ng-select's, on Wohnungshelden's Gewobag forms: Anrede),
  // its pick shown next to it: the box around both, else null. Typing in it only searches; an option has to be picked.
  const searchBox = (el) => el.matches("input[role=combobox]") && el.closest("ng-select") || null;
  const valueOf = (el) => toggles(el) ? textOf(el.querySelector(":scope > button[aria-pressed=true]"))
    : searchBox(el) ? textOf(searchBox(el))
    : el.matches("input[type=checkbox], input[type=radio], [role=switch], [role=checkbox]") ? isOn(el)
    : el.tagName === "SELECT" ? (el.value === "" ? "" : el.selectedOptions[0]?.text.trim() ?? "")
    : el.matches("input, textarea") ? el.value : textOf(el);
  // Whether the field shows what it was given. Phone numbers and amounts go by their digits: a phone
  // field may write the number its own way, leave the country code to a picker next to it, or put the
  // country code in for the 0 in front (Immowelt's: 0155 … shows as +49 155 …).
  const same = (have, want) => {
    if (typeof want === "boolean") return have === want;
    if (norm(have) === norm(want)) return true;
    if (!/^[+\d\s()\/.-]+$/.test(String(want))) return false;
    const h = digits(have).replace(/^0+/, ""), w = digits(want).replace(/^0+/, "");
    if (h === w) return true;
    const [short, long] = h.length < w.length ? [h, w] : [w, h];
    return short.length >= Math.min(6, w.length) && long.endsWith(short);
  };
  // Whether an amount falls in an option that names a range ("2.000 - 3.000 €", "2.000 € - 3.000 €",
  // "< 500 €", "> 5.000 €"): first going by from-up-to (500 in "500 - 1.000"), then taking either end
  // (5000 in "4.000 - 5.000").
  const holds = (text, n, ends) => {
    const t = text.replace(/(\d)[.,](?=\d{3}(?!\d))/g, "$1");  // 2.000 → 2000
    const nums = (t.match(/\d+/g) || []).map(Number);
    if (nums.length === 2 && /\d\s*€?\s*([-–]|bis|to)\s*€?\s*\d/.test(t)) return nums[0] <= n && (ends ? n <= nums[1] : n < nums[1]);
    if (nums.length !== 1) return false;
    if (/^\s*(<|≤|unter|bis|weniger als|under|up to|less than)/i.test(t)) return ends ? n <= nums[0] : n < nums[0];
    if (/^\s*(>|≥|über|ab|mehr als|over|from|more than)/i.test(t)) return ends ? n >= nums[0] : n > nums[0];
    return false;
  };
  // The option to pick for `want`: by its text (or value) or a word that means the same (SAME), else,
  // for an amount, the range it's in.
  const pick = (opts, want, text) => {
    const words = alike(want);
    return opts.find((o) => words.includes(norm(text(o))) || (o.value !== undefined && words.includes(norm(o.value)))) ||
           opts.find((o) => words.some((w) => w && norm(text(o)).startsWith(w))) ||
           (typeof want === "number" ? opts.find((o) => holds(text(o), want, false)) ||
                                       opts.find((o) => holds(text(o), want, true)) : undefined);
  };

  // Fills in the form (opening it first if need be) and returns what it did, with the send button.
  // With `auto`, an ad the site says you've contacted before is left alone.
  async function fill({ message, fields, ask }, auto, how) {
    const already = textOf(document.body).match(/(bereits|schon) (kontaktiert|angefragt|eine nachricht)[^.]{0,40}|du hast [^.]{0,40}(kontaktiert|angefragt|eine nachricht gesendet)|nachricht (gesendet|verschickt) am [\d.]+/i)?.[0] ||
                    textOf(document.body).match(/already (contacted|enquired|inquired|messaged)[^.]{0,40}|(you've|you have) (contacted|messaged)[^.]{0,40}|message sent on [\d./]+/i)?.[0];
    if (already && auto) return { already };
    let msg = messageBox();
    const bare = !msg && bareForm();
    const elsewhere = !msg && !bare && formPage();
    if (elsewhere) {
      goTo(elsewhere, how);
      return { moved: new URL(elsewhere).hostname };
    }
    const pressed = new Set();
    for (let round = 0; !msg && !bare && round < 3; round++) {
      const button = opener(pressed);
      if (!button) break;
      pressed.add(button);
      button.click();
      for (let i = 0; i < 40 && !(msg = messageBox()) && !buttonsBut(pressed).some((b) => ADD.test(textOf(b))); i++) await sleep(250);
    }
    if (!msg && !bare) {
      const why = pressed.size ? "the contact form didn't open" : "found no button to contact the landlord";
      return { error: SITE.login ? `${why} (are you logged in to ${SITE.name}?)` : why };
    }
    if (pressed.size) await sleep(500);  // let it finish appearing (and fill in what the site knows of you)
    const root = (bare && withSteps(bare)) || msg.closest("form") || msg.closest("[role=dialog], dialog") || document.body;
    const filled = [], unset = [];
    let wrote = false;
    if (msg) {
      wrote = true;
      put(msg, message);
      if (ask) msg.style.outline = "3px solid #f5a524";  // with what the ad asks for: read it before sending
      if (msg.value.trim() !== message.trim()) unset.push(["Nachricht", "didn't take the text"]);
    }

    // Not the stand-ins a dropdown of the site's own making keeps for screen readers (aria-hidden).
    const controls = [...root.querySelectorAll(CONTROLS)].filter((el) => el !== msg && !el.disabled && !el.readOnly &&
      !el.closest("[aria-hidden=true]") && !(el.matches("input") && /^(hidden|submit|button|file|image|reset)$/.test(el.type)));
    // Radio buttons are one field, by their group's label (or else their name); each one is an option,
    // by its own label (Immowelt's Anrede: Herr, Frau, Neutral).
    const radio = (el) => el.matches("input[type=radio]");
    const groupOf = (el) => el.closest("fieldset, [role=radiogroup]");
    const groupLabel = (el) => {
      const g = groupOf(el), ids = g?.getAttribute("aria-labelledby");
      return (g && (g.matches("fieldset") ? textOf(g.querySelector("legend"))
                    : ids ? ids.split(/\s+/).map((id) => textOf(document.getElementById(id))).join(" ") : g.getAttribute("aria-label"))) ||
             el.name || "";
    };
    const optionsOf = (el) => controls.filter((c) => radio(c) && c.name === el.name && groupOf(c) === groupOf(el));
    const labels = new Map(controls.map((el) => [el, (radio(el) ? groupLabel(el) : labelOf(el)).replace(/\s*\*\s*$/, "")]));
    const used = new Set();
    // Logged in: the site filled in your e-mail (or doesn't ask for it), before apply.toml could.
    const email = [...root.querySelectorAll("input")].find((el) => el.type === "email" || /^e-?mail/i.test(norm(labelOf(el))));
    const loggedIn = !email || email.disabled || email.readOnly || !!email.value;
    const native = (el) => el.matches("input, select, textarea") && !searchBox(el);
    // A label can be given a list: it's for forms that ask two things under one label (ImmoScout24's
    // "Beschäftigungsart" is Angestellte:r … or, on some ads, Befristet/Unbefristet). Each field with
    // that label gets the first of them it has an option for.
    for (const [name, given] of Object.entries(fields)) {
      const words = alike(name), exact = (c) => words.includes(norm(labels.get(c)));
      const starts = (c) => words.some((w) => w && norm(labels.get(c)).startsWith(w));
      // The browser's own field before one of the site's making with the same label (Immowelt's phone
      // number has its country picker).
      const order = [(c) => exact(c) && native(c), exact, (c) => starts(c) && native(c), starts];
      const has = (c, w) => c.tagName !== "SELECT" || !!pick([...c.options], w, (o) => o.text);
      for (const left = [].concat(given); left.length;) {
        const free = controls.filter((c) => !used.has(c) && ![...used].some((u) => u.contains(c) || c.contains(u)));
        const fits = (c) => left.some((w) => has(c, w));  // among fields with one label, the one with the option
        const el = order.map((t) => free.find((c) => t(c) && fits(c))).find(Boolean) || order.map((t) => free.find(t)).find(Boolean);
        if (!el) break;  // this ad's form doesn't ask for it (or not again)
        const want = left.find((w) => has(el, w)) ?? left[0];
        left.splice(left.indexOf(want), 1);
        used.add(el);
        if (radio(el)) {  // the one whose label is the option
          const options = optionsOf(el), opt = pick(options, want, labelOf);
          options.forEach((o) => used.add(o));
          if (opt && !opt.checked) opt.click();
          await sleep(60);
          const why = !opt ? `no option “${want}” (it has ${options.map(labelOf).join(", ")})`
                    : opt.checked ? "" : `“${labelOf(opt)}” didn't get picked`;
          if (why) unset.push([labels.get(el), why]); else filled.push(labels.get(el));
          continue;
        }
        let why = "", expect = want;  // what the field should show then: for a dropdown, the option picked
        if (toggles(el)) {
          const opts = [...el.querySelectorAll(":scope > button")];
          const opt = pick(opts, want, textOf);
          if (opt) { expect = textOf(opt); if (opt.getAttribute("aria-pressed") !== "true") opt.click(); }
          else why = `no option “${want}” (it has ${opts.map(textOf).join(", ")})`;
        } else if (el.matches("input[type=checkbox], [role=switch], [role=checkbox]")) {
          if (isOn(el) !== !!want) el.click();
        } else if (el.tagName === "SELECT") {
          const opts = [...el.options];
          const opt = pick(opts, want, (o) => o.text);
          if (opt) { put(el, opt.value); expect = opt.text.trim(); }
          else why = `no option “${want}” (it has ${opts.map((o) => o.text.trim()).filter(Boolean).join(", ")})`;
        } else if (!native(el)) {  // a dropdown of its own making: open it, pick the option
          // (unless it shows that one already: everreal's Salutation, from your last inquiry)
          if (alike(want).some((w) => w && norm(valueOf(el)) === w)) { filled.push(labels.get(el)); continue; }
          // Its innermost part opens it, some on the press of the mouse button (MUI's, on everreal).
          const target = [...el.querySelectorAll("[role=combobox], [aria-haspopup=listbox]")].pop() || el;
          const open = () => {
            target.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, button: 0 }));
            target.click();
          };
          open();
          await sleep(400);
          const opts = [...document.querySelectorAll("[role=option]")].filter(shown);
          const opt = pick(opts, want, textOf);
          if (opt) { expect = textOf(opt); opt.click(); }
          else { why = `no option “${want}” (it has ${opts.map(textOf).filter(Boolean).join(", ")})`; open(); }
        } else {
          expect = asDate(el, want);
          put(el, String(expect));
          if (DATE_MASK.test(el.placeholder || "") && !same(valueOf(el), expect)) await paste(el, String(expect));
        }
        await sleep(60);
        // (a dropdown's button can show an arrow or the like next to the option)
        const ownDropdown = !native(el) && !el.matches("[role=switch], [role=checkbox]");
        const shows = ownDropdown ? norm(valueOf(el)).includes(norm(expect)) : same(valueOf(el), expect);
        if (!why && !shows) why = `shows “${valueOf(el)}” instead`;
        if (why) unset.push([labels.get(el), why]); else filled.push(labels.get(el));
      }
    }

    // A form in steps (HOWOGE's: three notes to tick, each with Weiter): on to the one with the send button.
    const sendShown = () => [...root.querySelectorAll("button, input[type=submit]")].some((b) => shown(b) && SUBMIT.test(textOf(b) || b.value));
    for (let i = 0; i < 6 && !sendShown(); i++) {
      const next = [...root.querySelectorAll("button, [role=button]")].find((b) => shown(b) && /^(weiter|next)$/i.test(textOf(b)));
      if (!next) break;
      next.click();
      await sleep(500);
    }

    // Asked for, but neither the site nor apply.toml filled it in. Wohnungshelden's Gewobag form says so only with a
    // star its stylesheet puts after the label, or (a box to tick) with Angular's mark on it while it's left empty.
    const starred = (el) => [...(el.labels || [])].some((l) => ["::before", "::after"].some((p) => /\*/.test(getComputedStyle(l, p).content)));
    const invalid = (el) => !!el.closest(".ng-untouched, .ng-touched")?.matches(".ng-invalid");
    const required = (el) => el.required || el.getAttribute("aria-required") === "true" || /\*\s*$/.test(labelOf(el)) ||
      starred(el) || invalid(el) ||
      el.getAttribute("data-input-required") === "true" ||  // Kleinanzeigen's
      (radio(el) && (groupOf(el)?.getAttribute("aria-required") === "true" || /\*\s*$/.test(groupLabel(el))));
    const empty = (el) => radio(el) ? !optionsOf(el).some((o) => o.checked) : valueOf(el) === "" || valueOf(el) === false;
    // A dropdown of the site's own making shows its placeholder when nothing's picked (Wohnungshelden's
    // "Bitte wählen"); React Aria's (Immowelt's) keeps a hidden native select next to it, empty then.
    const dropdown = (el) => !radio(el) && (el.tagName === "SELECT" || !native(el) && !el.matches("[role=switch], [role=checkbox]"));
    const picked = (el) => {
      if (native(el)) return !empty(el);
      const hidden = el.parentElement?.querySelector("[aria-hidden=true] select");
      if (hidden) return hidden.value !== "";
      return !empty(el) && !/^(bitte\b|auswählen|wählen|please\b|select\b|choose\b|-+$|–$|—$)/i.test(textOf(el)) &&
             !el.querySelector("[data-placeholder]");
    };
    // (a field inside one that's answered, or around it, is that one: everreal's Salutation is two, one in the other)
    const answered = (el) => [...used].some((u) => u === el || u.contains(el) || el.contains(u));
    const missing = [...new Set(controls.filter((el) => required(el) && !answered(el) && shown(el) &&
                                                      (dropdown(el) ? !picked(el) : empty(el)))
                                        .map((el) => labels.get(el)))];
    // Dropdowns the site set by itself that apply.toml doesn't mention: its pick would go out unseen (as
    // ImmoScout24's "Bewerbungsunterlagen: Nicht vorhanden" did), so they hold up sending too.
    const preset = [...new Map(controls.filter((el) => dropdown(el) && !answered(el) && shown(el) && picked(el))
                                       .map((el) => [labels.get(el), String(valueOf(el))])).entries()]
      .filter(([label]) => !missing.includes(label));
    const loggedOut = !loggedIn && (SITE.login || !email.value);
    for (const el of controls) {  // mark what's left to do
      const label = labels.get(el);
      if (missing.includes(label) || unset.some(([l]) => l === label) || preset.some(([l]) => l === label)) {
        el.style.outline = "3px solid #e5484d";
      }
    }
    const buttons = [...root.querySelectorAll("button, input[type=submit]")].filter(shown);
    const submit = buttons.find((b) => SUBMIT.test(textOf(b) || b.value)) || buttons.find((b) => b.type === "submit");
    const done = { filled, unset, missing, preset, loggedOut, submit, wrote,
                   fields: controls.map((el) => [labels.get(el) + (radio(el) ? ` › ${labelOf(el)}` : ""),
                                                 el.tagName.toLowerCase() + (el.type ? ":" + el.type : ""),
                                                 String(valueOf(el)).slice(0, 40),
                                                 el.name || el.getAttribute("data-testid") || el.id || ""]) };
    if (!submit) return { ...done, error: "found no button to send the form" };
    submit.scrollIntoView({ block: "center" });  // the last step, for you to take
    submit.style.outline = "3px solid #00d9b1";
    submit.style.outlineOffset = "3px";
    await sleep(800);  // let the form check what it was given
    return done;
  }

  // ---- fill in (and maybe send): `how` is fill (you send; ✉ Apply or the corner button), auto (the
  // same, from auto-apply) or send (auto-apply presses the send button too).
  let busy = false;
  async function run(how) {
    if (busy) return;
    busy = true;
    panel().go.disabled = true;
    say("Filling in the form…");
    tell("filling", "Filling in the form in Firefox…");
    try {
      // For this ad: what it asks you to write gets added, which can take Claude a minute or two (asks.py).
      const r0 = ref() || {};
      const asking = new URLSearchParams({ version: VERSION, site: r0.site || "", ad: r0.ad || "", ...(r0.key ? { key: r0.key } : {}) });
      const profile = await call("GET", `/api/apply-profile?${asking}`, undefined, 150000);
      const gone = takenDown();
      if (gone) {
        const note = `Not applied: ${SITE.name} took the ad down (“${gone}”).`;
        say(note, "wait");
        return report("gone", { note });
      }
      const r = await fill(profile, how !== "fill", how);
      if (r.moved) {
        say(`Going to the contact form (${r.moved})…`);
        return tell("filling", `Going to the contact form on ${r.moved}…`);
      }
      report("form", { url: location.href, form: { ...r, submit: !!r.submit } });
      if (r.already) {
        const note = `Not applied: ${SITE.name} says you've been in touch already (“${r.already}”).`;
        say(note, "wait");
        return tell("failed", note);
      }
      const press = sendName(r.submit);
      // A message with a paragraph homefind wrote for what the ad asks: never sent without you reading it.
      const problems = [...(r.error ? [r.error] : []), ...(r.loggedOut ? [`you're not logged in to ${SITE.name}`] : []),
                        ...(profile.ask && r.wrote ? [profile.ask.note] : []),
                        ...(r.unset || []).map(([label, why]) => `${label}: ${why}`),
                        ...(r.missing || []).map((label) => `${label}: apply.toml doesn't say`),
                        ...(r.preset || []).map(([label, value]) => `${label}: left at ${SITE.name}'s “${value}”, apply.toml doesn't say`)];
      if (how === "send" && !problems.length) {
        say("Sending…");
        for (let i = 0; i < 120 && r.submit.disabled; i++) await sleep(500);  // "Abschicken in 30 s"
        if (!r.submit.disabled) {
          tell("sending", `Pressed ${press}, waiting for ${SITE.name} to confirm…`);
          watch("homefind", r.submit);
          r.submit.click();
          return;
        }
        problems.push(`${press} stayed greyed out`);
      }
      const note = problems.length ? `Fill in the rest, then press ${press}: ${problems.join("; ")}.`
                                   : `Check the form and press ${press}.`;
      say(note, problems.length ? "wait" : "");
      tell("ready", (how === "send" ? "Not sent by itself. " : "") + note.replace("Check the form", "Check the form in Firefox"));
    } catch (e) {
      if (e.status === 426) {  // this helper is out of date
        offerUpdate(e.message, how);
        return tell("failed", `Not filled in: ${e.message}.`);
      }
      say(`Couldn't fill it in: ${e.message}`, "bad");
      tell("failed", `Couldn't fill it in: ${e.message}`);
    } finally {
      busy = false;
      panel().go.disabled = false;
    }
  }

  // ---- a security check (securityCheck) on an ad homefind knows: its picture goes to homefind, for you to answer
  // on the flat's card (on the PC or your phone), and the answer comes back here to be typed in and confirmed. A
  // wrong one brings a new picture, which goes the same way. You can still type it in here yourself.
  const checkPicture = () => document.querySelector(".captcha-image-container img") ||
    [...document.querySelectorAll('img[src*="captcha"]')].find(shown);
  function snapshot(img) {  // ImmoScout24's own picture (its site, so not off limits to a canvas): as a data: URL
    try {
      const c = document.createElement("canvas");
      c.width = img.naturalWidth;
      c.height = img.naturalHeight;
      c.getContext("2d").drawImage(img, 0, 0);
      return c.toDataURL("image/png");
    } catch {
      return null;
    }
  }
  const relay = { busy: false, at: 0, sent: null, answered: null, used: false };
  async function relayCheck() {
    if (relay.busy || Date.now() - relay.at < 2000 || !ref()) return;
    relay.busy = true;
    relay.at = Date.now();
    try {
      const img = checkPicture();
      if (!img || !img.complete || !img.naturalWidth) return;
      const src = img.getAttribute("src") || "";
      const body = { ...ref(), step: "captcha", src,
                     note: `${SITE.name} wants a security check before it sends this: type in the characters from the picture.` };
      if (src !== relay.sent) {
        body.image = snapshot(img);
        if (!body.image) return;
      }
      body.wait = ANSWER_WAIT;
      const said = heard(await call("POST", "/api/apply-report", body, (ANSWER_WAIT + 10) * 1000));
      relay.sent = said?.again ? null : src;
      if (said?.answer && said.src === src) await typeCheck(said);
    } catch { /* homefind away for a moment: asked again in a bit */ } finally {
      relay.busy = false;
    }
  }
  // Your answer ({src, answer}), typed in and confirmed: if it's for the picture up now (it may have waited for you).
  async function typeCheck(said) {
    const src = said.src;
    if (relay.answered === src) return;
    const now = checkPicture();
    if (!now || now.getAttribute("src") !== src) return;
    const form = now.closest("form");
    const box = form?.querySelector('input[name="userAnswer"], input:not([type=hidden])');
    const ok = form?.querySelector("button[type=submit], input[type=submit]");
    if (!box || !ok) return;
    relay.answered = src;
    relay.used = true;
    put(box, said.answer);
    await pause(300);
    say("Typing in the answer from homefind…");
    ok.click();
  }

  // ---- a bot check in place of the ad (botCheck), e.g. a grid of pictures ("select all hats"): how it's built goes
  // to homefind (data/botwall-last.json), each time it changes while it's up, so it can be relayed to the flat's card
  // like the security check. Only its structure: elements, frames, pictures' addresses (data: ones cut short), texts.
  function describeWall() {
    const items = [], hosts = [];
    const cut = (s, n) => (s = String(s ?? "")).length > n ? s.slice(0, n) + "…" : s;
    const walk = (root, depth, where) => {
      for (const el of root.children || []) {
        if (items.length >= 700) return;
        const tag = el.tagName.toLowerCase();
        if (tag === "style" || tag === "noscript" || el === box?.host) continue;
        const r = el.getBoundingClientRect();
        const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(" ").replace(/\s+/g, " ").trim();
        const it = { d: depth, tag };
        if (where) it.in = where;
        for (const a of ["id", "class", "role", "aria-label", "title", "alt", "type", "name", "src", "href", "style"]) {
          const v = el.getAttribute(a);
          if (v) it[a] = cut(v, a === "style" ? 160 : 120);
        }
        if (r.width || r.height) it.box = [r.x, r.y, r.width, r.height].map(Math.round);
        else if (tag !== "script" && tag !== "link" && tag !== "meta") continue;  // out of sight (and its insides)
        if (own) it.text = cut(own, 160);
        if (tag === "img") it.natural = [el.naturalWidth, el.naturalHeight];
        if (tag === "canvas") it.natural = [el.width, el.height];
        if (tag === "iframe") { try { it.reach = !!el.contentDocument; } catch { it.reach = false; } }
        const bg = r.width && getComputedStyle(el).backgroundImage;
        if (bg && bg !== "none") it.bg = cut(bg, 120);
        const shadow = el.shadowRoot || el.openOrClosedShadowRoot;  // the latter: Firefox, for extensions only
        if (shadow) it.shadow = el.shadowRoot ? "open" : "closed";
        items.push(it);
        if (shadow) { hosts.push(tag); walk(shadow, depth + 1, `${tag}#shadow`); }
        walk(el, depth + 1, where);
      }
    };
    walk(document.documentElement, 0, "");
    return { title: document.title, lang: document.documentElement.lang, size: [innerWidth, innerHeight],
             text: cut(textOf(document.body), 1500), shadowHosts: hosts, items };
  }
  function watchWall(there) {
    let last = "", sent = 0, looked = 0;
    const started = Date.now();
    // A new puzzle goes to homefind within a second (your picks come back at once).
    every(1000, () => {
      if (there() || !botCheck() || Date.now() - started > 30 * 60 * 1000) return true;
      relayWall();
      // Going through the whole page is slow: every few seconds is enough (and leaves a tab out of sight its time).
      if (sent >= 8 || Date.now() - looked < 5000) return;
      looked = Date.now();
      let wall;
      try { wall = describeWall(); } catch (e) { wall = { error: String(e) }; }
      const sig = JSON.stringify(wall.items?.map((it) => [it.tag, it.class, it.src, it.text, it.bg]) ?? wall);
      if (sig === last) return;
      last = sig;
      sent++;
      report("wall", { url: location.href, wall });
    });
  }
  // ImmoScout24's AWS WAF puzzle ("Die Taschen auswählen"): its 3×3 pictures are one canvas in <awswaf-captcha>'s
  // shadow root, with a checkbox button ("Bild 1"…) over each tile and "Bestätigen" under them. The canvas goes to
  // homefind with where the tiles are on it, like the security check's picture (relayCheck); the tiles you tap on
  // the flat's card come back, and get picked here and confirmed. A wrong pick brings a new puzzle, sent the same way.
  const fnv = (str) => { let h = 0x811c9dc5; for (let i = 0; i < str.length; i++) h = Math.imul(h ^ str.charCodeAt(i), 16777619); return (h >>> 0).toString(36); };
  const wallRelay = { busy: false, sent: null, answered: null, stuck: false };
  function wallPuzzle() {
    const root = document.querySelector("awswaf-captcha")?.shadowRoot;
    const canvas = root?.querySelector(".amzn-captcha-problem canvas");
    const cells = root ? [...root.querySelectorAll(".amzn-grid-cell")] : [];
    if (!canvas || !cells.length || !shown(canvas) || !canvas.width) return null;
    // What to pick: the word it underlines ("Die Taschen", "the bags"), else the whole line.
    const ask = root.querySelector("#amzn-grid-instructions");
    return { root, canvas, cells, prompt: textOf(ask?.querySelector("em")) || textOf(ask),
             verify: root.querySelector("#amzn-btn-verify-internal"), refresh: root.querySelector("#amzn-btn-refresh-internal") };
  }
  const ticked = (cell) => cell.getAttribute("aria-checked") === "true";
  async function relayWall() {
    if (wallRelay.busy || wallRelay.stuck || !ref()) return;
    wallRelay.busy = true;
    try {
      const p = wallPuzzle();
      if (!p || p.cells.some(ticked)) return;  // not a picture grid, or being picked (the ticks are drawn on the canvas)
      let image;
      try { image = p.canvas.toDataURL("image/jpeg", 0.9); } catch { return; }  // a canvas it may not read
      const src = `awswaf:${fnv(image)}`;
      const at = p.canvas.getBoundingClientRect();
      const body = { ...ref(), step: "captcha", src,
                     note: `${SITE.name} wants to know you're not a robot first. Tap ${p.prompt ? `the pictures of „${p.prompt}“` : "the right pictures"}, then Confirm.`,
                     grid: { prompt: p.prompt, cells: p.cells.map((c) => {
                       const r = c.getBoundingClientRect();
                       return [(r.left - at.left) / at.width, (r.top - at.top) / at.height, r.width / at.width, r.height / at.height];
                     }) } };
      if (src !== wallRelay.sent) body.image = image;
      body.wait = ANSWER_WAIT;
      const said = heard(await call("POST", "/api/apply-report", body, (ANSWER_WAIT + 10) * 1000));
      wallRelay.sent = said?.again ? null : src;
      if (said?.answer && said.src === src) await pickWall(said);
    } catch { /* homefind away for a moment: asked again in a bit */ } finally {
      wallRelay.busy = false;
    }
  }
  // The tiles you tapped ({src, answer}), picked and confirmed: if it's for the puzzle up now.
  async function pickWall(said) {
    const src = said.src;
    if (wallRelay.answered === src || wallRelay.stuck) return;
    // It may have waited for you: still the same puzzle, with nothing picked in Firefox meanwhile (ticks change the picture)?
    const now = wallPuzzle();
    let again = null;
    try { again = now && `awswaf:${fnv(now.canvas.toDataURL("image/jpeg", 0.9))}`; } catch { /* can't tell: leave it */ }
    if (again !== src) return;
    wallRelay.answered = src;
    if (said.answer === "new") {
      say("Getting a new puzzle for homefind…");
      now.refresh?.click();
      return;
    }
    say("Picking the pictures from homefind…");
    const want = said.answer === "none" ? [] : said.answer.split(",").map((n) => now.cells[Number(n) - 1]).filter(Boolean);
    for (const cell of want) {
      if (!ticked(cell)) cell.click();
      await pause(250 + Math.random() * 250);
    }
    if (want.some((cell) => !ticked(cell))) {  // it didn't take the clicks: it's yours to pass in Firefox
      wallRelay.stuck = true;
      const note = `Couldn't pick the pictures in Firefox: pass ${SITE.name}'s check there, and the form gets filled in then.`;
      say(note, "wait");
      return tell("ready", note);
    }
    await pause(300);
    now.verify?.click();
  }

  // ---- the form was sent (by you, or by `run`): it went through once the site says so, or the form
  // closes without complaining (and stays closed). A security check in its place (securityCheck) waits for an
  // answer, for as long as it's up (see relayCheck). Ads homefind sent by itself close their tab as soon as the
  // site said it's sent and homefind has heard, unless you had to pass a security check there in Firefox.
  let watching = false;
  function watch(by, button) {
    if (watching || !ref()) return;
    watching = true;
    const press = sendName(button);
    const before = new Set(sentTexts());
    let start = Date.now(), checked = false, goneSince = null;
    every(500, () => {
      const confirmed = sentTexts().some((t) => !before.has(t));
      if (!confirmed && securityCheck()) {
        if (!checked) {
          checked = true;
          say(`${SITE.name} wants a security check before it sends this: type in the characters from the picture here, ` +
              `or on the flat's card in homefind (on your phone too).`, "wait");
        }
        relayCheck();
        start = Date.now();  // the time to say it's sent counts from when the check is gone
        return;
      }
      const complaints = [...document.querySelectorAll("[role=alert], [aria-invalid=true]")]
        .some((el) => shown(el) && (el.matches("[aria-invalid=true]") || textOf(el)));
      // Gone without a word for a few seconds, not just between the form and a security check coming up.
      goneSince = !formUp() && !complaints ? goneSince ?? Date.now() : null;
      const sent = confirmed || (goneSince !== null && Date.now() - goneSince >= 3000);
      if (!sent && Date.now() - start < (complaints ? 3000 : 20000)) return;
      watching = false;
      if (sent) {
        say(by === "homefind" ? "✓ Sent by homefind." : "✓ Sent. homefind has it on Applied now.", "ok");
        const told = tell("sent", by === "homefind" ? "Sent by homefind." : "Sent.", by);
        // Closed as soon as homefind has heard (ImmoScout24's spinner under "Message sent" leads nowhere you need).
        if (by === "homefind" && confirmed && (!checked || relay.used)) Promise.race([told, sleep(3000)]).then(() => window.close());
      } else {
        const note = complaints ? `${SITE.name} didn't take the form: see what it says there.`
                                : `Pressed ${press}, but ${SITE.name} didn't say it was sent: check the ad in Firefox.`;
        say(note, "wait");
        tell("ready", note);
      }
      return true;
    });
  }
  // The form is still there: its message box, or (without one) its fields.
  const formUp = () => {
    if (messageBox()) return true;
    const form = bareForm();
    return !!form && ([...form.querySelectorAll("input[type=email], input[required]")].some(shown) || typedIn(form).length > 0);
  };
  const isSend = (b) => SUBMIT.test(textOf(b) || b.value || "") &&
    (!!b.closest("form, [role=dialog], dialog")?.querySelector("textarea") || (!!bareForm() && b.closest("form") === bareForm()));
  document.addEventListener("click", (e) => {
    const b = e.target.closest?.("button, input[type=submit]");
    if (b && isSend(b)) watch("you", b);
  }, true);
  document.addEventListener("submit", (e) => {
    if (e.target.querySelector?.("textarea") || (bareForm() && e.target === bareForm())) watch("you", e.submitter);
  }, true);

  // ---- ImmoScout24's messages (homefind's messenger.py): read through the API its own messenger page uses, as
  // the page itself would (its fetch: same site, your login), and handed to homefind. Only when homefind says it's
  // due, and only reading: the read/unread marks stay as they are. A tab homefind opened just for this
  // (#homefind=sync) closes once it's done; one that couldn't (logged out) stays, for you to log in.
  const syncAsked = /homefind=sync/.test(location.hash);
  const CONVERSATIONS = "/nachrichten-manager/api/seeker/conversations";
  async function is24(path) {
    const page = typeof unsafeWindow !== "undefined" && unsafeWindow.fetch ? unsafeWindow : window;
    const r = await page.fetch(path, { credentials: "include", headers: { Accept: "application/json" } });
    if (!r.ok) throw new Error(`ImmoScout24's messenger answered HTTP ${r.status}` +
                               (r.status === 401 || r.status === 403 ? ": logged out of ImmoScout24 in Firefox?" : ""));
    return JSON.parse(await r.text());
  }
  const newer = (a, b) => Date.parse(a) >= Date.parse(b);  // timestamps as ImmoScout24 writes them
  async function readMessages(since) {
    const list = [];
    for (let after = null, i = 0; i < 30; i++) {  // 20 a page, newest first
      const got = (await is24(CONVERSATIONS + (after ? `?timestampOfLastConversationPaginated=${encodeURIComponent(after)}` : "")))
        ?.conversations || [];
      list.push(...got);
      const last = got[got.length - 1];
      if (got.length < 20 || !last?.lastUpdateDateTime || (since && !newer(last.lastUpdateDateTime, since))) break;
      after = last.lastUpdateDateTime;
      await sleep(400);
    }
    const out = [];
    for (const item of list.filter((c) => c.conversationId && (!since || newer(c.lastUpdateDateTime, since)))) {
      let detail = null;
      try {
        detail = await is24(`${CONVERSATIONS}/${encodeURIComponent(item.conversationId)}?type=${item.communicationType || "CONVERSATION"}`);
      } catch {}  // homefind keeps what it read before
      out.push({ item, detail });
      await sleep(400);
    }
    return out;
  }
  async function syncMessages() {
    if (SITE.source !== "immoscout") return;
    let due;
    try {
      due = await call("GET", `/api/is24-sync?version=${VERSION}${syncAsked ? "&asked=1" : ""}`);
    } catch {
      return;  // homefind isn't running
    }
    let body, done = !due?.due;
    if (due?.due) {
      try {
        body = { conversations: await readMessages(due.since) };
        done = true;
      } catch (e) {
        body = { error: e.message };
      }
      await call("POST", "/api/is24-messages", body).catch(() => {});
    }
    if (syncAsked && done) setTimeout(() => window.close(), 1500);
  }
  addEventListener("load", () => setTimeout(syncMessages, syncAsked ? 1500 : 6000));  // after the page (and any form) is up

  // ---- on an ad (or the form it led to): what homefind opened it for (read at the top, before the
  // page's own scripts can change the address; see job), then the corner box once the page is up.
  addEventListener("load", async () => {
    let shownFor = null;
    const update = () => {  // the page can move to another ad without loading (and away from ads)
      const r = ref(), now = r && `${r.site}:${r.ad}:${r.key || ""}`;
      if (now === shownFor) return;
      shownFor = now;
      panel().host.hidden = !shownFor;
      say("");
      if (shownFor) call("GET", `/api/apply-hello?version=${VERSION}`).then((r) => r?.outdated && offerUpdate(r.note)).catch(() => {});
    };
    update();
    setInterval(update, 1000);
    // Only for the ad it was asked for: on a page of its own ad, that one.
    const how = job?.how && (!adId() || job.site !== SITE.source || job.ad === adId()) && job.how;
    if (!how) return;
    history.replaceState(history.state, "", location.href.replace(/#homefind=.*$/, ""));
    if (SITE === EVERREAL && !SITE.form.test(location.pathname)) {  // its sign-in, on the way to the form
      const note = "Sign in to everreal here (with the code they e-mail you, in this tab), and the form gets filled in then.";
      // homefind opened their mail's own button, which signs you in (once) and goes on to the form by itself
      const linked = /\/accounts\/auth\/magic-link/.test(location.pathname);
      if (linked) {
        say("Signing in with the button in everreal's mail…");
        tell("filling", "Signing in to everreal with the button in their mail…");
      } else {
        say(note, "wait");
        tell("ready", note);
      }
      // Their link stops first on a page of one button ("Continue your inquiry … This keeps the link in your
      // email safe": a mail scanner opening it doesn't use it up), which it presses: a page with nothing to type in.
      // (It has a text field for bots to fill in, hidden from people: aria-hidden, out of the tab order.)
      let pressed = 0;
      const forPeople = (el) => shown(el) && el.tabIndex >= 0 && !el.closest("[aria-hidden=true]");
      const onward = () => {
        if ([...document.querySelectorAll("input:not([type=hidden]), textarea")].some(forPeople)) return null;  // the sign-in itself
        const buttons = [...document.querySelectorAll("button, [role=button], input[type=submit]")]
          .filter((b) => shown(b) && !b.disabled);
        return buttons.length === 1 && /^(continue|weiter|fortfahren)$/i.test(textOf(buttons[0]) || buttons[0].value) ? buttons[0] : null;
      };
      // `how` stays for the form, which this tab goes on to (kept in sessionStorage, should the page reload)
      for (let i = 0; i < 1200 && !SITE.form.test(location.pathname); i++) {
        const button = pressed < 3 && i % 4 === 1 && onward();
        if (button) {
          pressed++;
          say("Going on from everreal's \"Continue your inquiry\"…");
          tell("filling", "Signing in to everreal with the button in their mail…");
          button.click();
        }
        if (linked && i === 30) {  // still not there: the link didn't sign you in (a newer mail of theirs undid it)
          say(note, "wait");
          tell("ready", note);
        }
        await sleep(500);
      }
      if (!SITE.form.test(location.pathname)) return;
      say("");
    }
    const there = () => messageBox() || bareForm() || opener() || formPage();
    // The page may still be drawing it. By the clock: in a tab behind others, timers fire once a second at most.
    // A picture puzzle in its place goes to homefind straight away (no ad comes before it's passed).
    for (const end = Date.now() + 10000; Date.now() < end && !there() && !takenDown() && !wallPuzzle();) await sleep(250);
    if (!there() && botCheck()) {  // `how` stays for the ad, which comes once you've passed it
      const note = `${SITE.name} wants to know you're not a robot: pass its check in Firefox, and the form gets filled in then.`;
      say(note, "wait");
      watchWall(there);
      return tell("ready", note);
    }
    job.how = null;  // once: a reload doesn't send it again
    keepJob();
    run(how);
  });
})();
