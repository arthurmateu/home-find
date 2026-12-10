# homefind

Polls Berlin rental portals every few minutes for flats with **2+ rooms** in
**west-central Berlin** (Charlottenburg, Wilmersdorf, Moabit, Tiergarten,
Wedding, and around them Mitte, Schöneberg, Kreuzberg, Tegel, ...; Potsdam next door can be picked too) **under 982 € warm**, drops the junk
(swaps, sublets, WG rooms, furnished short-term lets, WBS-only, scams) and
pushes the rest to your phone, can fill in (or send) the contact form for
you (on every site but Charlotte's), and reads the landlords' replies from your mailbox. Python 3.11+, standard library only (applying uses Tampermonkey in Firefox).

## Sources

| Source | Checked every | What it covers | How |
|---|---|---|---|
| `inberlinwohnen` | 60 min | All 6 municipal landlords (degewo, GESOBAU, Gewobag, HOWOGE, STADT UND LAND, WBM). Below-market rents, no scams. Many need a WBS. | Livewire JSON in the page; for candidates, the landlord's own ad for every photo and the text (inberlinwohnen has one photo and no text; HOWOGE and GESOBAU ads keep just that) |
| `berlinovo` | 60 min | berlinovo's own site: the state-owned landlord's ~130 flats, mostly in Marzahn-Hellersdorf, Neukölln and Spandau. Two in three are on inberlinwohnen too (one card for both), a few on ImmoScout24, the rest only here. Every check sees every flat: the search page's own list of them all | JSON (what the search page shows); the ad's page for the cold rent, every photo and the text |
| `immoscout` | 15 min | ImmoScout24, the largest portal and where most matches come from; all of Berlin, and Potsdam | The mobile app's API (the website blocks bots) |
| `kleinanzeigen` | 60 min | Private landlords and Nachmieter ads; also the most scams; all of Berlin, and Potsdam | HTML + detail page per candidate |
| `wggesucht` | 60 min | Whole flats only, open-ended leases only; all of Berlin | HTML + detail page per candidate |
| `immowelt` | 60 min | Partial: Charlottenburg, Westend, Halensee and Wilmersdorf up to 900 € cold, 30 listings per neighbourhood page, no paging (its search API is bot-protected, and other filters have no page). Its ad pages are bot-protected too, so ads taken offline are only noticed when a lookup gets through | LZ-compressed JSON in the page |
| `charlotte1907` | 60 min | Charlottenburger Baugenossenschaft, the big co-op in Charlottenburg. Weekly offers, mostly members-only. | HTML |
| `[[watch]]` | 60 min | 7 more co-ops with Charlottenburg-Wilmersdorf stock | Alerts when new text appears on their offers page |

Intervals are `every_minutes` in `config.toml` (hourly by default, to stay well
clear of rate limits; ImmoScout every 15 minutes, since that's where most
matches come from and each check is one request when nothing is new): roughly
37 requests an hour in total, spread over 7 sites, with ≥ 2 s between
requests to the same site, plus up to 20 an hour to find ads that were taken
offline (see below). A site that blocks a request is paused (2×, 4×, …
its interval, up to 6 hours) while the others carry on.

## Setup

1. Install the **ntfy** app ([Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy) / [iOS](https://apps.apple.com/app/ntfy/id1625396347), or <https://ntfy.sh/app> in a browser) and subscribe to a topic with a name nobody could guess: whoever knows it can read your pushes and send you their own. Set it as `ntfy_topic` under `[notify]` in `config.local.toml` (see 3), not in `config.toml`.
2. Send a test notification (see below). Listings that were already online when
   a source was first added were stored without a push; from then on new
   Matches and Good flats are pushed (see the tabs, below).
3. Settings you'd rather keep off GitHub (the ntfy topic, the places in
   `[bonus] daily`) go in `config.local.toml`, next to `config.toml`: it's in
   `.gitignore`, and what it sets goes over `config.toml`'s.

## Running it

From the Ubuntu terminal:

```bash
cd ~/projects/home-find
python3 -m homefind --loop --open
```

Ctrl+C stops it. After that, just open **<http://localhost:8765>** whenever
you like (bookmark it). The page is always current when opened, and while it
stays open it keeps itself current: new listings, ads taken offline, and an
Applied or Hide made in another tab (straight away) all show up without the page
jumping under you; if new Matches or Good flats arrive while you're scrolled down or on
another tab of the page, a "new match" banner offers them. If one comes in while you're in
another tab or window, the page's tab shows it: "(1) New flat · Flat hunt"
and a red dot on its icon, until you switch back. No sound, no pop-up.

Test notification: `python3 -m homefind --test-notify`

Only one instance runs at a time; after a reboot, start it again.

**Updates need no restart.** When homefind's Python code, `config.toml` or
`config.local.toml` change (they're only read at startup), it restarts by
itself, in the same terminal and with the same options: once the files have
stayed the same for 30 seconds (`SETTLE_SECONDS` in `homefind/update.py`),
between two checks, and not while an application is under way (opening,
filling in, sending, or waiting for you to send it, for up to half an hour) or
the family page is uploading. It first makes sure the new version starts; if
it doesn't (a mistake in the code or in a config file), the one running keeps
going, and the terminal and the page say what's wrong, until the files change
again.

Open pages reload themselves into a new version of the page (`ui.html`, read
on every page load, so that needs no restart), once it has stayed the same for
30 seconds and homefind runs the update too: straight away when the page is out
of sight (another tab, a minimized window, the phone's browser in the
background), else once you haven't touched it for 5 minutes (`AWAY_MS` in
`ui.html`). Until then, a banner offers a Reload. It comes back as you left it:
the same tab, search, filters, cards on screen, open descriptions, photos, the
photo viewer, and the new-flat count in the tab's title. A page that doesn't
start (saved halfway through an edit, say) tries again every half minute.

## The web page

- **Under the title:** when the last check was and when the next one is
  (hover for each site), or which site it's checking right now; a site that
  blocked us shows up there as paused until when. **↻ Check now** checks
  every site straight away (except paused ones, to let the block wear off)
  and says what it found; only with `--loop`.
- **Matches / Good / Applied / Hidden** tabs (bookmarkable: `/#applied`).
  A flat that passes the rules goes on one of the first two, by where it is
  and how many rooms it has (`tier` in `homefind/rules.py`): **Matches** have 2+
  rooms (`wanted_rooms`) in the red area; **Good** have fewer
  there (1.5, or the ad doesn't say), or 2+ in the orange area round it
  ("in the orange area" under Cons). Fewer rooms in the
  orange (or the ad doesn't say) is too little that far out: those aren't
  shown, pushed or applied to at all. A flat in the orange 20 minutes or less from a
  `[bonus] daily` place with `boost = true` (door to door, as on its card) goes
  a tier up, like one in the red, with "**orange, not red**" first among its Cons
  (and first in the push), since its tab no longer says so: for a
  new flat, homefind asks BVG's planner right away rather than leave it to the
  map thread, so the push and Full auto get the tier up too; when even its
  postcode isn't placed yet, it gets it later, on the page only. New Matches and Good flats are pushed to your phone
  (`PUSHED_TIERS` in `homefind/app.py`). A flat that
  fails a rule (over budget, outside the area, furnished, no rent stated, …,
  see [Filtering](#filtering)) isn't shown at all, except one you applied to:
  it stays on Applied, greyed out, with the rule it fails now on the card.
- **Photos:** arrows on each card flip through all photos; click a photo for
  the full-screen viewer (arrow keys, swipe, thumbnail strip, Esc to close).
  Every photo of a flat you've applied to is kept in `data/photos/` (a folder
  per ad), fetched right after you mark it applied or the Firefox helper sends
  your application, so they're still there when the ad is deleted, as ads
  often are within hours. Its card shows those copies. A photo the site no
  longer had gets the family page's smaller copy, if it has one
  (`homefind/keep.py`). Floor plans that ImmoScout24 shows as photos are among
  them; the PDFs an ImmoScout24 ad links to ("Weitere Dokumente": often a floor
  plan of the whole flat, the energy certificate) are kept in the same folder,
  named after their label, and linked on every card under 📄 (the site's copy
  until it's kept). Ads stored before PDFs were read get theirs when they're
  next looked up to see if they're still online.
- **Mini-map**: hover the 📍 neighbourhood line on a card (tap it on a phone)
  and a map pops up, with a pin at the address, or a dashed circle when only
  the postcode is known; click the map for Google Maps. Addresses are looked up
  once on OpenStreetMap's Nominatim (about one a second, as its usage policy
  asks) and kept in the database; while the UI runs, new listings are placed
  within a couple of minutes (`--geocode` does all of them at once). Map tiles
  are Stadia Maps' (light or dark, following the page), free without an API
  key for pages on localhost.
- **Search** box under the tabs, the same on every tab: each word has to be
  somewhere on the card (title, address, description, landlord, reasons, …),
  ignoring case and accents ("strasse" finds "Straße"). While it's in use, the
  tab counts show how many hits each tab has. Esc or "Clear" empties it.
- **Filters**, a dropdown each under the tabs: **Locality** on every tab
  (Ortsteil, from the address, else the portal's label; pick one or several),
  and on Hidden also **Show** (hidden by you, or taken offline). Each count
  in a menu is what you'd get by picking it, given the other filters; "Clear"
  resets the tab.
- **ImmoScout24 cards stand out** with a coloured outline and badge
  (`highlight_sources` in `config.toml`).
- **The same flat on several sites** gets one card, with its ImmoScout24 ad
  (or, once that's offline, one that's still online): the title and
  **Open ↗** go there, and **▾** next to Open lists its ad on each site. The
  line under the title names them all ("immoscout + immowelt"), as do the
  search. Mark applied and Hide go for every one of
  them, and the card only counts as offline once all of them are. Same flat
  = same warm rent, size and postcode, first seen within 30 days of each
  other (`SAME_FLAT_DAYS` in `homefind/store.py`), with no cold rent, street
  or house number that differs; when one
  site has two ads that could be it (identical flats in one building), they
  all keep their own cards, except that two ads of the same landlord page
  (inberlinwohnen's link to a berlinovo flat, and berlinovo's own ad) are the
  same flat. `FIRST_CHOICE` in `homefind/web.py` says which site's ad is
  opened first: berlinovo's own, then ImmoScout24's.
- **⚙ Settings** (`/#settings`), in place of the cards: **Where to look**, a
  map of Berlin's 96 neighbourhoods (Ortsteile), and Potsdam's 32 (Stadtteile, from
  opendata.potsdam.de, dl-zero-de/2.0) on its left, to paint red or orange (click
  one, or drag across several with a mouse; it starts zoomed in on what's
  painted, **All of the map** shows the rest). Pointing at one says which
  postcodes it has and what they come out as; **Save** keeps it in
  `data/settings.json` (over `[area]` in `config.toml`), puts it to work
  straight away, and re-checks every stored flat against it, as `--recheck`
  does (a few seconds). **Streets to avoid**: type a street and house number
  ("Musterstraße 12") and why, and it's looked up on OpenStreetMap at once;
  where its street runs follows in the background (OpenStreetMap's Overpass can
  take minutes when it's busy: till then, the stretch is a circle round the
  house; **Try again** if it never answers). Each gets a map with the avoided
  stretch in red: drag **How far** (300 m either side to start, up to 3 km, or
  **All of the street**), or click the map to move its middle along the street.
  A flat whose house is within 60 m of the stretch loses 20 points, with a bold
  "avoid: …" chip under Cons, and Full auto only fills its form in; one whose
  street is known but not the house, or whose ad hides the address but names
  the street in its text, is maybe on it ("avoid? …", 10 points). They're kept
  in `data/settings.json` too, and **Avoid street…** on a flat you applied to
  (after a viewing, say) starts one with its address. Then the **Full auto**,
  **Autofill** and **Autofill + send** switches (see [Applying](#applying)
  below) and the Firefox helper's state, and **Expand descriptions**, to have
  every card's description open (it's kept per browser). While Full auto is
  on, the header says so, linking there.
- **Descriptions:** per card, or Expand descriptions in Settings for all. They
  show in English, translated by Google Translate (its free web endpoint, no
  account; only the ad's text goes to it), with **Show original** beside them
  for the ad's own words. A flat is translated once it's on the page, an ad
  every couple of seconds, and again only when its text changes; until then
  the card shows the original. `[translate]` in config.toml: `enabled`, `to`
  (the language, `en`).
- **✉ Apply** on the cards (not Charlotte's): see [Applying](#applying) below.
- **The Applied tab** keeps every flat you've applied to, for good, whatever
  became of its ad: a row each (when you applied, on which sites, where it
  stands, the latest reply), in groups. Click a row for the flat's card.
  - **To do**: a form a landlord's mail asks you to fill in (degewo's, and
    Gewobag's and berlinovo's on wohnungshelden, everreal's for Adler and Core,
    immomio's for Gesobau), with a button to the form; something else a person
    asked you for, with a button to their message; or a viewing to pick a time
    for, once invited (**Booked** sets Viewing booked). everreal's buttons sign
    you in with a one-time link that their next mail cancels ("invalid token"),
    so homefind's buttons go straight to the form or the viewing times instead
    (signed out, everreal asks you to sign in there). With Autofill on, **Fill in
    form** on everreal's and Wohnungshelden's forms (degewo's own copy too) opens
    them for the Firefox helper, which fills them in from apply.toml for you to
    check and send; on everreal, sign in in that tab (the code they e-mail you)
    and it carries on. everreal's form asks two statements of you
    ("Truthfulness confirmation", "Obligation confirmation": true in
    apply.toml), and the helper sends it with "Submit a short inquiry instead",
    never everreal's "Apply now" (a rentcard profile). These forms don't wait
    for the button, though: as the mail asking for one comes in (read within
    2 hours), homefind opens it in Firefox for the helper by itself, once per
    form, for a flat that hasn't turned you down. With Autofill + send or Full
    auto on, the helper sends it (when apply.toml answers everything), and
    the to-do ticks itself off; with Autofill alone it's filled in for you to
    send; with neither, nothing opens. A fresh everreal mail's own button
    still signs you in, so homefind opens that one through it (other forms on
    the same everreal site follow a minute later, signed in by then). Your
    phone hears when it's sent, or when it needs you. A form's to-do goes by
    itself when their mail says it came through ("Formularbestätigung";
    everreal's "Thank you … for the information you provided") or the
    application moves on, or with **✓ Done** (Undo for a moment after).
    immomio's mail ("Bitte vervollständigen Sie Ihr Profil", for an
    application through ImmoScout24) links to signing up for an Immomio
    account: the first time, sign up there and answer the landlord's general
    questions, then **✓ Done**. From then on Immomio files your applications in
    your account by itself (by your e-mail address), so a later mail from a
    landlord you've ticked one off for goes by itself (no push), and one from a
    new landlord on Immomio links to your providers page, where its questions
    show as "unanswered follow-up questions" (`immomio` in
    `homefind/replies.py`).
  - **Viewings**: booked ones.
  - **Waiting**: no answer yet, replied, or invited.
  - **Closed** (folded away; click to open): turned down, got it, not interested
    any more, and ones that closed by themselves: no answer once the ad's been
    offline 3 days, or 3 weeks without news (`GONE_DAYS` and `QUIET_DAYS` in
    `homefind/ui.html`). A reply that comes later opens it again.
- **How far it got:** a dropdown next to ✓ Applied on the card of a flat you
  applied to: no answer yet, Replied, Invited to a viewing, Viewing booked,
  Turned down, Got it, or Not interested any more. It goes for the flat on every
  site it's on.
- **Mark applied / Hide** on every listing, stored in the database (both have
  Undo). Flats you applied for move to the Applied tab, so they don't take space
  under Matches, with the day you marked them on their badge (hover for the
  time). They have no Hide: Not interested any more closes them instead.
  Ones marked before dates were kept (when it was still called Saved) show no
  date.
- **Ads taken offline** are tagged **Deactivated** (switched off by the
  poster, may come back; mostly WG-Gesucht) or **Deleted**, with a grey photo
  and when it was noticed, and filed away by themselves: ones you applied for
  stay on Applied (see above); Matches and Good ones move to Hidden; ones you hid stay
  there; ones that fail the rules are deleted for good. The Hidden tab gets a chip per
  tag. If one comes back online, it moves back to where it was (a deleted one
  shows up as new).
  How it's found: each hourly check also looks up a few older ads
  (`check_per_run`: 5, WG-Gesucht 2; applied first, then the two tiers, then
  ones you hid; skipping any seen in the last 6 hours, and for a day any whose
  lookup couldn't tell, so the next ones get their turn).
  inberlinwohnen goes through all its ~50 pages every 12 hours
  (`sweep_every_hours`), berlinovo's list has every flat at every check, and
  charlotte1907's one page lists every offer, so anything missing there is gone. In between, inberlinwohnen's ads are looked
  up on the landlord's own page (not HOWOGE's or GESOBAU's): Gewobag's says
  when applications have closed, often within hours, and the lookup also
  brings in the photos and text of ads stored before those were loaded.
  `--check-offline` does all of it at once (inberlinwohnen by its sweep).
- **Score** (0–100, and bonuses can take it past 100) on every card, sorted best
  first (or newest / date applied / cheapest / largest). Hover the score (tap
  it on a phone) for its points:
  value for money (warm €/m²) 35 · budget fit 15 (negative when over) ·
  a good deal 10, a rent well below what a flat that size goes for in the area
  (about 550 € + 9.2 € a m², warm: fitted to the offers stored in Nov 2026), none
  up to 10 % below and all from 40 % below, unless the ad shows scam signs ·
  size 20 (25 m² none, 70 m² and up all) + rooms 10 (2 or more; 1.5
  rooms 4) · freshness 10 (the first hours after posting count most) ·
  photos / verified or municipal landlord / description 10 · balcony 5,
  kitchen, lift, garden up to 10 · not on the ground floor 3 (the
  floor the portal states, else the one the ad's text names; the points
  say which; "HP" or "Hochparterre" in the title beats the portal's floor) · on the quiet side, says the text (Hinterhaus, Seitenflügel,
  Gartenhaus, Quergebäude, or rooms facing the courtyard) 2 · where it is,
  from `[bonus]` in `config.toml`: in the old area (Charlottenburg, Westend, Halensee, Wilmersdorf, the matches until 7 Nov
  2026) 5, on one of the streets you like (Ku'damm, Kantstraße,
  Otto-Suhr-Allee, Savignyplatz, Schloßstraße, ...) 4 · a U-Bahn or S-Bahn
  station (or its entrance) within 5 minutes on foot 4, a bus or tram stop
  within 2 minutes 2 · a supermarket within 5 minutes 10 · a park, woods, a
  lake, the Spree or the Landwehrkanal within 5 minutes 3 · near a place you
  go every day (`[bonus] daily`, in `config.local.toml`) its own `points` (9 if it doesn't set them, none with
  `score = false`; one with `city = "Potsdam"` counts, and shows on the card, only for flats in Potsdam): all of them up to 15 minutes door to door, on foot or by public transport, whichever is
  quicker (as on the card), sliding to none from 40 minutes, so one place can count for more than another;
  until BVG's planner has answered for a flat, its walk counts; minus a street you avoid 20 (maybe on it 10, see
  ⚙ Settings above), scam signs, Ablöse, an estimated warm rent,
  no fitted kitchen 5 (on ImmoScout24 and Kleinanzeigen, an ad without the box ticked; elsewhere one that says so,
  "ohne Einbauküche"; not when the text names a stove and a sink, a Küchenzeile, ...), semi-basement, a rent that goes up by itself
  every year 3 (Staffelmiete, Indexmiete, "erhöht sich jährlich um 2,5 %"), a motorway
  (out of its tunnels) within 100 m 20, 200 m 10, 300 m 5, what the ad leaves out (a private landlord 3,
  not verified 3, no house number 4, only 2-5 photos 3, round figures 2; each on its own, not for municipal and
  co-op landlords), the company's ratings on ImmoScout24 hidden ("Ratings not published") 3 or under 3 stars 5
  (4 stars or more from 20 reviews or more: plus 2). ImmoScout Plus-only listings aren't
  marked down (you're a member). Tune it in `homefind/rating.py`. Push
  notifications start with the score.
  What's within walking distance needs the flat's house: ImmoScout24's pin
  when the ad shows the house number, else the address as looked up for the
  mini-map (so for other sites, it shows up a few minutes after the push).
  Minutes on foot are the straight line × 1.3 at 4.8 km/h. Stations,
  stops, supermarkets, parks, motorways and places to eat or drink come from OpenStreetMap (Overpass API), for all of Berlin and Potsdam, into
  `data/nearby.json`: fetched by the mini-map's background thread (or
  `--geocode`) and again once a month.
- **Notes** on a card, in three rows (hover a chip for the full text):
  **Pros**, a good deal (25 % or more below the going rate; hover for what that
  saves a month), and what the score gives points for besides price and size (balcony,
  kitchen, lift, garden, the floor, the quiet side, a park nearby, a verified or
  municipal landlord, and work, a supermarket or a station close enough for
  its points), ImmoScout Plus-only for now (fewer can apply) and fibre at
  1000 Mbit/s or more (see Internet, below); **Cons**, in red, the
  scam signs marked ⚠ (see Filtering), then what to know before going for it
  (fewer rooms than wanted, in the orange area, Nachmieter, Ablöse (also "a sum of 2000 € for the kitchen"), "warm estimated", with how on
  hover: "700 € cold + ~173 € Nebenkosten (55 € + 2.8 €/m² × 46 m², typically ±40 €)",
  furnished, no kitchen, semi-basement, a motorway close by ("A100 80 m"), a rent that goes up by itself, what the ad
  leaves out (no house number 4, only 2-5 photos 3, round figures 2, besides a private landlord 3 and not
  verified 3, each on its own; not for municipal and co-op landlords), too residential, Altbau, no fibre and nothing at 1000 Mbit/s, ...); **Info**, how long
  each `[bonus] daily` place (work) takes, on foot or by public transport,
  whichever is quicker, and how far ("20 min by transport (5.4 km)"; in the
  place's own colour, its `pill`; within 20 minutes the time is in bold, and under Pros when it's worth points), and the
  nearest supermarket, U-Bahn, S-Bahn and bus stop (up to 30 minutes on foot;
  hover for the name and metres), unless they're under Pros, the internet
  when it's neither a Pro nor a Con (fibre under 1000 Mbit/s; no fibre but
  cable at 1000 Mbit/s, in orange: a warning), then the rest
  (private landlord, a street's own budget, on another site first, ...).
  The walks need the house, like the score's; with only the street or
  postcode known, work is "~" kilometres and minutes by public transport from there.
- **Public transport to work** (on the card's work chip) comes from BVG's journey planner,
  through transport.rest (`v6.bvg.transport.rest`, free, no key): door to door,
  leaving at 08:30 on the next weekday, the fastest of the first few
  connections, by the timetable. It gets the two ends' coordinates (the flat's
  and your `[bonus] daily` place's), nothing else. Asked once per flat and
  kept in the database (table `trips`): the map's background thread asks about
  new ones after placing them, 30 at a time; `--geocode` does all of them.
- **Internet** (a chip under Pros, Cons or Info, worth no points): the best
  line at the flat, and on hover, the provider, the tariff and what it costs a
  month, after the first contract months and on average over them with the
  provider's offers. Fibre ("fibre 1000 Mbit/s") at 1000 Mbit/s or more is a
  Pro, slower fibre is Info; with no fibre, cable at 1000 Mbit/s is a warning
  (orange, under Info), and anything slower ("no fibre: DSL 250 Mbit/s") a Con.
  With the house number known, it's from Check24's internet comparison, every
  provider at that address (`internet.check24.de`'s own API, which gets the
  address and nothing else; unofficial, and its terms don't allow automated use,
  so it's a few requests a minute). Without one, or for an address Check24
  doesn't know, it's "~", from the Bundesnetzagentur's Breitbandatlas: whether
  most homes in the house's 100 m block, or in most blocks round the street or
  postcode, can get fibre or 1000 Mbit/s (no provider or price; it's updated
  twice a year, so it's a year or so behind on new fibre; it gets coordinates).
  Asked once per address or spot and kept in the database (table `broadband`):
  the map's background thread asks about new flats after placing them, 3 every
  2 minutes (`PER_ROUND` in `homefind/broadband.py`), not hidden or offline ones;
  `--geocode` does all of them. The
  internet isn't part of the warm rent (since July 2024 landlords can't put
  cable TV or internet in the Nebenkosten), so it doesn't count against
  `max_warm_rent`.
- **Too residential** (under Cons, worth no points) = 5 or fewer
  restaurants, takeaways, bars and the like within 300 m of the house, so a
  courier at 1am is one the neighbours notice. When only the postcode is
  known it's **too residential?**, from how many there are per km² across the
  postcode (fewer than 18, the same as 5 within 300 m), which is a good guess
  but doesn't know your street. Pushes say so too, when it's known by then.
- **Rooms:** fewer than `min_rooms` (1.5) are dropped, so no 1-room flats
  (the searches don't filter on rooms). Flats with fewer than `wanted_rooms` (2),
  so 1.5 rooms, go a tier down (Good in the red area; in the orange they
  aren't shown), with "only 1.5 rooms" under Cons on the card ("heads-up: only 1.5 rooms"
  in the push); the score gives them 4 points for rooms (2+ get 10).

## Applying

homefind can fill in the contact form on the ad's site for you, in Firefox,
with the message and details in `apply.toml`. A small Tampermonkey script, the
**Firefox helper**, does the filling in on the site's own page, where you're
logged in: ImmoScout24, Immowelt, Kleinanzeigen, WG-Gesucht, and the municipal
landlords' own pages (Gewobag, degewo, HOWOGE, STADT UND LAND, GESOBAU, WBM,
berlinovo). Where the form is on a page of its own (WG-Gesucht's message page,
HOWOGE's request form, the landlords' forms on Wohnungshelden or Immomio), it
goes there in the same tab and fills that in. The landlords' forms ask for
things like the number of people moving in: add those lines to `apply.toml`
(see `apply.example.toml`) and the helper fills them in from then on.

Charlotte's cards have no ✉ Apply (its offers share one page, so there's no
telling which one a form is for): apply there, and Mark applied.

- **✉ Apply** on a card opens the ad in a new tab,
  fills in the form and stops at its send button: check it (change anything you
  like) and press it. The card says what it's up to, and moves to Applied once
  the site says it's sent; **Cancel** next to it stops following that (closing
  the ad's tab is up to you), and a card Firefox has had no word on for 3
  minutes gives up by itself. Two switches in ⚙ Settings say how far it goes:
  - **Autofill** (on to start with): it fills in the form. Off, ✉ Apply only
    opens the ad.
  - **Autofill + send**: it presses the send button too (once ImmoScout24's
    "Send in … s" has run down) and closes the tab; the button says
    "✉ Apply + send". Not on an ad the site says you've been in touch about.
- On any ad on those sites, **✉ Fill in** in the corner does the same.
  And whenever you send the form on an ad (filled in by hand or not), the helper
  tells homefind, which moves it to Applied: no Mark applied needed.
- homefind's links to ImmoScout24 ads (Open ↗, notifications) go to its English
  pages, and the helper fills those in as they are. `apply.toml` names the
  fields the way ImmoScout24's German form does; the helper knows what they're
  called in English and on Immowelt (`SAME` in `homefind/apply.user.js`).
- **Full auto** in ⚙ Settings (with `--loop`) opens new flats in Firefox by
  itself, on every site with ✉ Apply, and not reposts. A flat that was on
  another site first counts as new once it's on ImmoScout24, so it's opened
  there too, unless it already got sent on the other site. By tier:
  - a **Match** gets your message sent: the helper sends it (once "Send in …
    s" has run down), closes the tab and your phone gets "✓ Applied"; its
    badge says "Auto-applied". At most `max_per_day` (10) a day, counting
    ✉ Apply + send's; one with ⚠ warning signs, a Con worth 10 points or more
    (a motorway within 200 m, a street you avoid; bold on the card, and in the push), or past that,
    only gets filled in.
  - a **Good** one gets its form filled in, for you to send.

  A form that asks for something `apply.toml` doesn't cover, or finds you logged
  out, isn't sent: it's left open in Firefox, with the field named on the page,
  on the card and (with Full auto) on your phone. `max_per_day` is under
  `[apply]` in `config.toml`.

  Landlords who answer with a form of their own to fill in (everreal's for
  Adler, core and others, Wohnungshelden's, Immomio's, polyEstate's, degewo's)
  go by that, not by your message: once one of their mails has carried such a
  form, their ImmoScout24 and Immowelt ads get the form's details only, with
  the message box left empty.

  An ad that asks for things in your first message ("Bitte schickt mit der
  ersten Nachricht: Anzahl der Personen, Beruf und Nettoeinkommen …", nearly
  every private one on Kleinanzeigen) gets a short paragraph that answers it,
  added to your message before its closing lines. Claude Code writes it (the
  `claude` command, logged in, run with no tools; `claude_model` under
  `[apply]`) from your message, the `[form]` details and the `facts` in
  `apply.toml`. It leaves out what your message already says, writes your
  income only when the ad asks for it, and never adds your phone number or
  e-mail. Anything none of those say stays a `[[placeholder]]`. A message
  with one of these paragraphs is **never sent by itself**: the form waits in
  Firefox with the message box outlined in orange, and the card (and your
  phone, with Full auto) shows the paragraph. Read it, change anything, and
  press send. New Match and Good flats get theirs written as they come in,
  so ✉ Apply needn't wait. If Claude can't be asked (logged out, say), the
  ad's own words go in as the placeholder, and the card says why.

  When ImmoScout24 asks for a **security check** after Send (characters from a
  picture to type in, then Bestätigen), the message isn't sent yet. The helper
  hands the picture to homefind: you get a push, and the flat's card shows the
  picture with a box (on the PC, and on your phone's page, scrolled to it when
  the push opens it). What you type there goes back to Firefox, where the helper
  types it in and confirms; a wrong answer brings ImmoScout24's next picture the
  same way. You can still type it in Firefox instead. It moves to Applied once
  ImmoScout24 says it's sent, and the tab closes by itself if homefind sent it
  (straight away, or with your answer from the card). homefind never answers a
  picture by itself: only what you type goes in.

Setting it up, once:

1. Copy `apply.example.toml` to `apply.toml` and fill it in: the message, and
   each field's label on the form with what to put there. `apply.toml` is in
   `.gitignore`, so your details stay on this machine. It's read each time a
   form is filled in, so changes need no restart.
2. **Install Firefox helper** in the header (while homefind runs), then Install
   in Tampermonkey. The link goes away once the helper has been on an ad; it's
   back as **Update Firefox helper** when homefind has a newer one (Tampermonkey
   also updates it by itself, once a day). An out-of-date helper doesn't fill in
   anything: on an ad, its corner box says so and has **⟳ Update helper**, which
   opens Tampermonkey's install page; back on the ad's tab, it reloads and
   carries on with the new one (filling in or sending, as it was asked to). Full
   auto's card and phone notification say so too. The version only goes up when
   `homefind/apply.user.js` itself changes.
3. Be logged in to ImmoScout24, Immowelt, Kleinanzeigen and WG-Gesucht in
   Firefox (Kleinanzeigen and WG-Gesucht only show their form then).

Full auto opens ads with Windows' Firefox (`firefox` under `[apply]` names
another). If a field doesn't get filled in, `data/apply-last.json` lists every
field the last form had, with its label as the helper read it: that's the label
to use in `apply.toml`.

ImmoScout24's "Ich bin kein Roboter" puzzle in place of an ad homefind opened
(AWS WAF's grid of pictures, "Die Taschen auswählen") comes to the flat's card
the same way: a push, then the pictures to tap, Confirm (or New puzzle); the
helper picks them in Firefox and confirms, and fills in the form once the ad is
there. Any bot check in place of an ad also leaves how it was built (elements,
frames, pictures, texts) in `data/botwall-last.json`, the last 8 of them.

## Replies

With `--loop`, homefind reads your mailbox as mail comes in (it keeps a connection
open for the mailbox to say so, IMAP IDLE, as mail apps do; `idle = false` under
`[replies]` turns that off), and every 5 minutes (`every_minutes`) anyway, for
answers to the flats you've applied to: a landlord's mail, or the portal telling
you of a message (ImmoScout24, Kleinanzeigen, ...). It only reads: nothing gets
marked read, moved or deleted. The first time, it goes back to your first
application (at most `days_back`, 90 days).

- **On the card** (on the Applied tab): each reply,
  newest first, with what it says: **📩 Viewing invite** (a slot to pick, days to
  choose from, a time to confirm), **📅 Viewing booked** (they confirmed your
  time), **✗ Turned down**, **✍ Wants something** (papers, a form, signing up
  somewhere), **↩ Reply**, **✉ On ImmoScout24** (its "Herr X hat Ihnen
  geantwortet" mails don't say what the message is, until the Firefox helper
  has read it there: see below), or **Automatic** ("Ihre Anfrage ist
  eingegangen"). Click one for its text (without what it quotes) and a link to
  the mail in Gmail, or to the conversation on ImmoScout24.
- **The stage** moves on by itself: Replied, Invited to a viewing, Viewing
  booked, Turned down; never back, and never to Got it (that one's yours). An
  invitation is only Viewing booked once they confirm a time (or you set it).
  An automatic reply doesn't count as an answer, nor does a machine asking for
  papers, nor a message on ImmoScout24 nobody's read yet. You can still set it
  yourself.
- **Your phone** gets a push for a new reply (not an automatic one), with the
  flat it's about (`push = false` under `[replies]` stops that).
- **Which flat** a mail is about comes from what it says: the ad's number (as in
  its link), the street and house number, or the ad's title; or the landlord's
  name as the sender, when that's the only flat of theirs you applied to lately;
  or it's in the thread of an earlier reply about the flat. It has to come after
  you applied. A mail naming three or more of your flats is a list of ads (unless
  it names just one by its ad number: a title like other ads' doesn't count), and a
  portal's own mail (search alerts, its copy of your message) isn't a reply.
  **Not this flat** on a reply takes it off the card and puts the stage back.
- **The house's address**, when the ad hid it: a reply that names an address in
  the flat's postcode ("Musterstraße 12, 10553 Berlin", as viewing invitations
  do, ImmoScout24's own too) puts it on the flat ("address from …'s message"
  under Info). The flat is placed on the map straight away, so the score sees
  the house's surroundings (a street you avoid, a motorway), and your phone gets
  "📍 Address known", with what's bad about it there.
- **A mass viewing:** an invitation that says so ("Sammelbesichtigung", "offene
  Besichtigung") or gives you a slot of 10 minutes or less puts "mass viewing"
  under the card's Cons, worth no points: worth knowing before you go.
- **What it says** is read from its own words, in German or English, by the
  patterns in `homefind/replies.py` (`SAYS`). A reply it got wrong: set the stage
  by hand. A phone call or WhatsApp message it can't see: likewise. When those
  patterns change (`RULES` goes up), homefind reads the mailbox again with them
  by itself: the stages its replies set go back first, unless you've set
  another since, and Not this flat stays said.
- **ImmoScout24's messages:** its "Neue Nachricht" mails don't carry the
  message, so the **Firefox helper** (see Applying) reads it on ImmoScout24,
  where you're logged in, through the API ImmoScout24's own messenger page
  uses. It only reads: the messages stay unread there. It does that on any
  ImmoScout24 page you have open, every 30 minutes; and when such a mail comes
  in, homefind opens the messenger in Firefox for it, in a tab that closes
  itself once it's read them (not more than every 30 minutes; if it couldn't,
  say you're logged out, the tab stays, and the header says so). Each
  conversation goes to its flat by the ad's number, its messages are read like
  mail (ImmoScout24 says which it sent by itself), and ImmoScout24's own word
  counts too: a viewing they invited you to or one you accepted, the landlord
  turning you down. That takes the helper from 13 Nov 2026 on: **Update
  Firefox helper** in the header, when it shows.

Setting it up, once (Gmail):

1. Turn on 2-Step Verification for your Google account, if it isn't.
2. Make an app password at https://myaccount.google.com/apppasswords (call it
   homefind). It only works for mail apps like this one, and you can delete it
   there any time.
3. Put it in `config.local.toml` (it stays off GitHub):

   ```
   [replies]
   user = "you@gmail.com"
   password = "abcd efgh ijkl mnop"
   ```

If your network blocks the mail port (993), as some VPNs, antivirus mail shields
and guest Wi-Fi do, add `via = "yourserver"` there: a server you can `ssh` to
without a password (as in `~/.ssh/config`). homefind tries Gmail straight away
first, and otherwise goes through it, with the connection still encrypted end
to end, so the server can't read it.

A running `--loop` picks that up by itself. `python3 -m homefind --replies
--dry-run -v` shows what it finds since your first application, and why each
mail was or wasn't taken, without keeping anything. The header says when
something's wrong with the mailbox. Another mail provider works too, with its
IMAP server as `imap_host` (no Gmail links on the cards then).

## The family page

A read-only page in Brazilian Portuguese, made for a phone, to follow the flats
you've applied to. Opened from a private link, it can be added to the home screen.
It's written for someone who knows how German flats work, so it keeps terms like
Zimmer and Warmmiete, and only explains what's particular to Berlin.

- **On it:** how many applications, per week; a map of roughly where the flats
  are; under "Como ler", a picture of your area if you put one at
  `data/casa/map.webp` (it stays out of git, so it can show where you work); and a card per flat with photos, neighbourhood, rooms, size, warm rent, the
  day you applied, how far it got (the dropdown next to ✓ Applied, which replies from
  your mailbox move on by themselves) and the day of the last reply, whether the ad
  is still up, its score with the points behind it, and its notes (heads-ups and
  extras). Those are translated by the table `SAID` in `homefind/casa.py`: a note
  that isn't in it stays off the page (and is logged once). It has every flat you've marked applied, also the ones no longer on
  your Applied tab. Booked viewings and invitations have their own section on top; the
  rest follow, latest application first, and the ones from before dates were kept sit behind a button.
- **Not on it:** addresses, street and station names, titles, ad text and links,
  landlords, flats you didn't apply to, anything from `apply.toml`, or who
  replied and what they said. `_entry` in `homefind/casa.py`
  is the whole list of what it gets.
- **How it stays up to date:** homefind builds it as plain files in `data/casa/`
  and uploads them with rsync, while `--loop` or `--serve` runs: every 15 minutes
  (`every_minutes`) and about 20 seconds after you change something on your page.
  The server only hands out files, so the page keeps working while your PC is off
  (it says when it was last updated), and nothing on the internet reaches homefind.
- **Setting up the server**, once (`host`, `remote_dir` and `url` are under `[casa]`
  in `config.toml`):

  ```
  scp casa-setup.sh alt: && ssh -t alt 'sudo bash casa-setup.sh'
  ```

- **The link:** `--casa` uploads now and prints it. Anyone who has it can see the
  page; `--casa-new-link` replaces it, and the old one stops working.

## On your phone

Your own web page, with everything it does, at a private link on your phone. It's
the live page, not a copy, so it works while your PC is on and `--loop` (or
`--serve`) runs.

- **How it gets there:** homefind listens for the phone on a second port (8766, on
  127.0.0.1 like the first), for something that passes it the phone's requests over
  HTTPS under one of the names in `[phone] hosts` (set in `config.local.toml`):
  - **nginx on your server:** homefind keeps an ssh tunnel open from the server back
    to that port (`tunnel = "alt"`), started again when it drops, and nginx passes
    `find.admou.se` into it. Set up the server once:

    ```
    scp phone-setup.sh alt: && ssh -t alt 'sudo bash phone-setup.sh'
    ```

  - **Tailscale:** `hosts = ["<pc>.<tailnet>.ts.net"]`, no tunnel, and
    `tailscale serve --bg 8766` on the PC; the phone needs Tailscale too.
- **Who gets in:** opening the private link leaves a cookie in the phone's browser,
  for 400 days; without it every address there answers 404, as does a request
  addressed to a name not in `hosts` or sent from another site. What only the
  Firefox helper on the PC asks for is never answered there (`HELPER_ONLY` in
  `homefind/web.py`): above all your details from `apply.toml`.
- **✉ Apply** on the phone opens the ad in Firefox on the PC, where the helper fills
  in the form (and sends it, with Autofill + send on); the card follows along as it
  does on the PC. Without Autofill + send it waits there for you to send it.
- **Pushes:** tapping one about a flat opens it on the phone page (the first name in
  `hosts`), and its button opens the ad (or the landlord's mail). The push never has
  the private link in it.
- **The link:** `--phone` prints it; open it once in the phone's browser, which
  remembers it from then on. `--phone-new-link` replaces it: the old link, and every
  browser that opened it, stop working.

## Commands

```
python3 -m homefind                  # check every source once
python3 -m homefind --loop           # keep going, each source on its own schedule, + web UI
python3 -m homefind --loop --open    # ... and open the web UI in your browser
python3 -m homefind --serve          # web UI only, no polling
python3 -m homefind --dry-run        # evaluate what's online now, print every verdict, store nothing
python3 -m homefind --only immoscout,kleinanzeigen
python3 -m homefind --rejected 50    # what got filtered out, and why
python3 -m homefind --recheck        # re-apply the rules after editing config.toml (Settings' map does it itself)
python3 -m homefind --check-offline  # look up every stored ad now and file away the offline ones
python3 -m homefind --geocode        # place every listing on the map now (and fetch data/nearby.json, the trips to work, the internet)
python3 -m homefind --no-push        # store + print, no notifications
python3 -m homefind --replies        # read your mailbox for replies now (--dry-run -v: all of them, kept nowhere)
python3 -m homefind --casa           # upload the family page now and print its private link
python3 -m homefind --casa-new-link  # replace that link (the old one stops working) and upload
python3 -m homefind --phone          # print the private link to the web page on your phone
python3 -m homefind --phone-new-link # replace that link (the old one, and browsers that opened it, stop working)
```

State (listings, verdicts, applied/hidden, replies) lives in `data/homefind.db`; delete
it to start over. The photos and PDFs of flats you've applied to are in `data/photos/`.

## Filtering

All in `homefind/rules.py`. A flat that fails one of these is stored, so it
isn't loaded again, but never shown (`--rejected` lists them, with why).
**Hard rejects:** over budget (over `max_warm_rent`, 982 € warm; the warm rent is
estimated from the cold rent at 55 € plus 2.8 €/m², `extra_costs_base` and `extra_costs_per_sqm`, if
that's all there is), outside the
area (by postcode: the neighbourhoods painted red or orange in ⚙ Settings, or `[area]`'s
`red` and `orange`, are turned into postcodes in `homefind/area.py`: one at least half in
the red is red, else one at least half in the red and orange together is orange, and every
other postcode is dropped outright; the portal's neighbourhood label only when there is no
postcode), a title naming
another district ("… Berlin Neukölln"), under
`min_size_sqm`, swap offers ("Tauschwohnung", ~85% of cheap IS24 results),
wanted ads, cellars/parking/offices, WG rooms, temporary/sublet/holiday flats,
furnished, WBS-only (unless `have_wbs`), co-op members-only (unless
`coop_member`), senior housing, and no photos.

Detail pages are only loaded for ads that pass on what the search shows, so
an ad rejected there (say "voll möbliert" in the title) keeps the search's
data. Its rent is still checked: ImmoScout shows only the cold rent, so the
warm rent is estimated from it ("~… € warm" up top on the card), at
`precheck_extra_costs_per_sqm`, 2.5 €/m²: on the low side, so that a flat isn't
dropped on a guess before its page, with the real warm rent, is loaded.
ImmoScout24's Gesamtmiete is the Kaltmiete plus the Nebenkosten and heating the
ad lists; when it's no more than the Kaltmiete, the ad left those out, so the
warm rent comes from the text ("Die Warmmiete beträgt 620 €"), or is the rent
asked when the text says it's all-in ("Pauschalmiete", "in der Miete sind alle
Kosten enthalten"), else it's estimated. When an ad says the heating isn't in
the Nebenkosten and gives no amount, `heating_per_sqm` (1.5 €/m²) is added to
its Gesamtmiete ("heating estimated" on the card).

**Streets worth paying more for** (`street_max_warm_rent`, none now): their own
budget, and the score goes as much easier on their price. The street comes from
the address, or from the title when there's none ("Wohnung am Ku'damm" counts,
"nahe Ku'damm" doesn't). The searches go up to the highest budget, and the rules
reject what that brings in elsewhere.

**Scam points** (rejected at `scam_threshold`, default 3; below it the match is
sent with ⚠ warnings): money before viewing, keys by post, "I'm abroad",
Airbnb as payment, viewing fees (3 or 2 points each); account < 30 days old,
suspiciously cheap (< 10 €/m² warm), implausible rooms/size (2 each);
WhatsApp/e-mail contact, only one photo, broker fee, "VB" rent, private
listing online > 180 days, private landlord based outside Berlin (1 each).
Municipal and co-op listings skip the scam checks.

Reposts, or the same flat on two portals (same warm rent, size and postcode
within 30 days), are recorded but not pushed a second time. Except on
ImmoScout24, where you apply: a flat's first ad there is pushed (and taken
by Full auto) even when another site had it first, saying so, unless you
applied to it or hid it on that site. On the web page, the same flat on two
portals shares one card (see above), which is flagged as new when its
ImmoScout24 ad turns up.

## Limitations

- Sites change their markup; a source that breaks logs an error and the others keep running. Most parsers are ~50 lines in `homefind/sources/`.
- The ImmoScout24 app API is unofficial. If it stops working, set up a saved search with e-mail alerts on immobilienscout24.de.
- Automated access is against most portals' terms (Check24's too, for the internet chip); the request rate above is kept low, keep it to personal use.
- The internet chip's Check24 lookups use the API behind its comparison page, which can change without notice; until it's fixed, cards fall back to the Breitbandatlas ("~").
- Full auto and Autofill + send send messages from your accounts (ImmoScout24, Kleinanzeigen, WG-Gesucht) under your name. The portals may not like automated contact requests: keep `max_per_day` low.
- The contact form is filled in by its labels, as they are on screen; if a site renames one, update `apply.toml` (or `SAME` in `homefind/apply.user.js`, for an English or Immowelt name). If the helper stops filling in or noticing sends altogether, the site changed the page: `homefind/apply.user.js` needs a look.
- Many good ImmoScout listings are "Plus members only" for their first days; the push says so.

## Tips for the search itself

- **Speed matters most**: cheap flats in Charlottenburg get hundreds of messages and go offline within hours. Keep a short German template message ready.
- Have a PDF ready: SCHUFA, last 3 payslips, Mietschuldenfreiheitsbescheinigung (from your current landlord), ID.
- **WBS:** check if you qualify with the [income check](https://ssl.stadtentwicklung.berlin.de/wohnen/wbs/index.shtml) and [apply online](https://service.berlin.de/dienstleistung/120671/). With one, set `have_wbs = true`; that opens up about a quarter of the municipal listings.
- **Co-ops** are the cheapest long-term option but need membership (shares, often a few hundred to a few thousand €) and many have waiting lists or closed membership. Joining one early is worth it even if it takes a while.
