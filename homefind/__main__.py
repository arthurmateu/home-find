"""CLI entry point: python3 -m homefind --help"""

from __future__ import annotations

import argparse
import fcntl
import logging
import random
import sys
from pathlib import Path

from . import config
from .app import Loop, check_offline, recheck, run_once, seconds_until_due
from . import broadband, casa, geo, keep, nearby, phone, replies, transit, update, web
from .apply import Applier
from .net import Fetcher
from .notify import Notifier, headline, print_reject
from .sources import SOURCE_NAMES
from .store import Store

log = logging.getLogger("homefind")
PROJECT_CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="homefind", description="Poll Berlin rental portals for matching flats.")
    ap.add_argument("-c", "--config", help=f"config file (default: {PROJECT_CONFIG})")
    ap.add_argument("--loop", action="store_true",
                    help="keep running; each source on its own schedule (sources.*.every_minutes)")
    ap.add_argument("--only", help="comma-separated: " + ",".join(SOURCE_NAMES + ["watch"]))
    ap.add_argument("--serve", action="store_true", help="only run the web UI (no polling)")
    ap.add_argument("--open", action="store_true", help="open the web UI in your browser (with --loop or --serve)")
    ap.add_argument("--dry-run", action="store_true",
                    help="evaluate everything online now and print each verdict; store and push nothing")
    ap.add_argument("--no-push", action="store_true", help="store and print, but send no notifications")
    ap.add_argument("--rejected", type=int, metavar="N", help="show the last N rejected listings and why")
    ap.add_argument("--recheck", action="store_true",
                    help="re-apply the rules to all stored listings (after editing config.toml)")
    ap.add_argument("--check-offline", action="store_true",
                    help="look up every stored ad now and file away the ones taken offline "
                         "(--loop only does a few per check)")
    ap.add_argument("--geocode", action="store_true",
                    help="place every listing on the map now, and look up its trips to work and its internet "
                         "(--loop and --serve do it bit by bit)")
    ap.add_argument("--casa", action="store_true", help="upload the family page now and print its private link")
    ap.add_argument("--casa-new-link", action="store_true",
                    help="replace the family page's private link (the old one stops working), and upload it")
    ap.add_argument("--phone", action="store_true", help="print the private link to the web UI on your phone")
    ap.add_argument("--phone-new-link", action="store_true",
                    help="replace that link: the old one, and every browser that opened it, stop working")
    ap.add_argument("--replies", action="store_true",
                    help="read your mailbox now for replies to your applications and print the new ones (with "
                         "--dry-run: every one since your first application, keeping nothing; -v: every mail looked at)")
    ap.add_argument("--test-notify", action="store_true", help="send a test notification")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = config.load(args.config or PROJECT_CONFIG)
    store = Store(cfg["run"]["db_path"])
    http = Fetcher(delay=cfg["run"]["request_delay_seconds"])
    notifier = Notifier(cfg, http, enabled=not (args.no_push or args.dry_run))

    if args.test_notify:
        if not notifier.configured:
            print("No notification channel configured: set notify.ntfy_topic (or Telegram) in config.local.toml")
            return 1
        ok = notifier.push("homefind test", "Notifications work.", "https://www.inberlinwohnen.de/wohnungsfinder/")
        print("sent" if ok else "failed, see warnings above")
        return 0 if ok else 1
    if args.rejected:
        for listing, verdict in store.rejected(args.rejected):
            print_reject(listing, verdict)
        return 0
    if args.recheck:
        total, changed, forgotten = recheck(cfg, store)
        print(f"rechecked {total} listings: {changed} changed verdict, {forgotten} will be re-fetched next run")
        return 0
    if args.casa or args.casa_new_link:
        return publish_casa(cfg, store, args.casa_new_link)
    if args.phone or args.phone_new_link:
        if not phone.enabled(cfg):
            print("the phone page is off: set hosts under [phone] in config.local.toml (and run.web_port)")
            return 1
        if args.phone_new_link:
            phone.new_link(store)
        print("\n".join(phone.links(cfg, store)))
        return 0
    if args.replies:
        return check_replies(cfg, store, notifier, args.dry_run, args.verbose)

    if args.dry_run and (args.loop or args.serve):
        ap.error("--dry-run is a one-off check; drop --loop/--serve")
    if args.serve:
        return serve_only(cfg, args.open, Applier(cfg, notifier))
    only = {s.strip() for s in args.only.split(",")} if args.only else None
    unknown = (only or set()) - set(SOURCE_NAMES) - {"watch"}
    if unknown:
        ap.error(f"unknown source(s): {', '.join(sorted(unknown))}")

    lock_path = Path(cfg["run"]["db_path"]).with_suffix(".lock")
    lock = lock_path.open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another homefind run is in progress", file=sys.stderr)
        return 1

    if args.check_offline:
        check_offline(cfg, store, http, notifier)
        return 0
    if args.geocode:
        print("looking up places (about one a second, 1–2 per address not seen before)...")
        asked = geo.fill(cfg, store, geo.Geocoder())
        got = nearby.refresh(cfg)
        if got:
            print(f"fetched {', '.join(got)} from OpenStreetMap")
        placed, shown = geo.coverage(cfg, store)
        print(f"{asked} lookups; {placed} of {shown} listings are on the map")
        if (cfg.get("bonus") or {}).get("daily"):
            print("asking how long work takes by public transport from each (about one a second)...")
            print(f"{transit.fill(cfg, store, geo.homes(cfg, store), Fetcher(delay=1))} trips looked up")
        print("asking what internet each can get (Check24, else the Breitbandatlas; a few a minute)...")
        print(f"{broadband.fill(geo.spots(cfg, store), store, Fetcher(delay=3))} internet lookups")
        return 0
    if not notifier.configured and not (args.dry_run or args.no_push):
        log.warning("no notification channel configured; matches only show in the console and the web UI")
    if not args.loop:
        run_once(cfg, store, http, notifier, only=only, dry_run=args.dry_run)
        return 0

    loop = Loop(only)
    applier = Applier(cfg, notifier)
    publisher = casa.start(cfg)
    updater = update.Updater(cfg, applier, publisher, wake=loop.wake)
    keeper = keep.start(cfg)
    replies.start(cfg, notifier, publisher, applier)
    server = None
    try:
        server = web.serve(cfg, loop, applier, publisher, updater, keeper)
        if server:
            log.info("web UI: %s", web.url(cfg))
            geo.start(cfg)
            if args.open:
                web.open_browser(web.url(cfg))
    except OSError as e:
        log.warning("web UI not started (port %s: %s)", cfg["run"]["web_port"], e.strerror)
    updater.start()
    log.info("watching; each source is checked on its own schedule (sources.*.every_minutes). Ctrl+C stops.")
    while True:
        loop.done(run_once(cfg, store, http, notifier, only=only, scheduled=True, forced=loop.forced, loop=loop,
                           applier=applier))
        if not loop.sleep(seconds_until_due(cfg, store, only) * random.uniform(0.9, 1.15)):  # Check now goes first
            updater.restart_if_ready(server)  # homefind was updated (it woke the loop): between checks is the time


def publish_casa(cfg: dict, store: Store, new_link: bool) -> int:
    if not casa.enabled(cfg):
        print("the family page is off: set host, remote_dir and url under [casa] in config.toml")
        return 1
    print("building and uploading (the first time takes a few minutes, for the photos)...")
    if new_link:
        casa.new_link(cfg, store)
    try:
        casa.publish(cfg, store)
    except Exception as e:  # noqa: BLE001
        print(f"couldn't upload it: {casa.problem(e)}")
        return 1
    print(casa.link(cfg, store))
    return 0


def check_replies(cfg: dict, store: Store, notifier: Notifier, dry_run: bool, verbose: bool) -> int:
    if not replies.enabled(cfg):
        print("reading replies is off: set user and password under [replies] in config.local.toml (see the README)")
        return 1
    print("reading the mailbox" + (" since your first application (keeping nothing)" if dry_run else "") + "...")

    def seen(when, sender, subject, verdict):
        print(f"  · {when:%d %b %H:%M}  {sender[:40]:40}  {subject[:60]:60}  -> {verdict}")
    try:
        found = replies.check(cfg, store, None if dry_run else notifier, dry_run=dry_run, seen=seen if verbose else None)
    except Exception as e:  # noqa: BLE001
        print(f"couldn't read it: {replies._problem(e, cfg['replies']['imap_host'])}")
        return 1
    shown = [r for r in found if dry_run or r["new"]]
    for r in shown:
        row = r["flat"].rows[0]
        stage = f"  -> stage {r['stage_set']}" if r["stage_set"] else ""
        print(f"\n{r['at'][:16].replace('T', ' ')}  {r['kind']}{' (automatic)' if r['automatic'] else ''}{stage}\n"
              f"  {headline(row.listing, row.verdict)}  [{r['key']}]\n  {r['sender']}: {r['subject']}\n"
              f"  why: {'; '.join(r['why'])}")
    print(f"\n{len(shown)} {'replies' if len(shown) != 1 else 'reply'}" + ("" if dry_run else " new"))
    return 0


def serve_only(cfg: dict, open_it: bool, applier: Applier) -> int:
    publisher = casa.start(cfg)
    updater = update.Updater(cfg, applier, publisher)
    keeper = keep.start(cfg)
    try:
        server = web.serve(cfg, applier=applier, casa=publisher, updater=updater, keeper=keeper)
    except OSError:
        print(f"port {cfg['run']['web_port']} is in use; if homefind --loop is running, the UI is already at {web.url(cfg)}")
        return 1
    if not server:
        print("web UI is off (run.web_port = 0)")
        return 1
    print(f"web UI: {web.url(cfg)}  (Ctrl+C stops)")
    geo.start(cfg)
    if open_it:
        web.open_browser(web.url(cfg))
    updater.start()
    while True:
        updater.nudged.wait()
        updater.restart_if_ready(server)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nstopped")
        sys.exit(130)
