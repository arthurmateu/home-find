"""Your own web UI on your phone, at a private link on the family page's server (see the README, "On your
phone"). homefind listens for it on a second port, on 127.0.0.1 like the first one, and keeps an ssh tunnel
open from the server back to that port; the server's nginx passes https://<url> into the tunnel. The private
link's first visit leaves a cookie in your phone's browser, and that port answers nothing without it.

What's served there is web.py's UI, minus what only the Firefox helper asks for (your profile from
apply.toml above all): see web.PhoneHandler. Off until host and url are set under [phone].
"""

from __future__ import annotations

import ctypes
import hmac
import logging
import secrets
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit

from .store import Store

log = logging.getLogger("homefind")
COOKIE = "homefind"
COOKIE_DAYS = 400  # the most a browser keeps one


def enabled(cfg: dict) -> bool:
    return bool(cfg["run"].get("web_port") and cfg["phone"]["host"] and cfg["phone"]["url"])


def host_name(cfg: dict) -> str:
    """The name the phone's requests are addressed to (nginx passes it on)."""
    return urlsplit(cfg["phone"]["url"]).hostname or ""


def _token(store: Store) -> str:
    token = store.meta_get("phone_token")
    if not token:
        token = secrets.token_urlsafe(32)
        store.meta_set("phone_token", token)
    return token


def link(cfg: dict, store: Store) -> str:
    return f"{cfg['phone']['url'].rstrip('/')}/{_token(store)}"


def new_link(store: Store) -> None:
    """A new private link: the old one, and every browser that opened it, gets nothing from now on."""
    store.meta_set("phone_token", secrets.token_urlsafe(32))


def is_token(store: Store, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(given.encode(), _token(store).encode())


def cookie(store: Store) -> str:
    return (f"{COOKIE}={_token(store)}; Path=/; Max-Age={COOKIE_DAYS * 86400}; Secure; HttpOnly; "
            "SameSite=Lax")  # Lax: sent when a link (a push from ntfy, say) opens the page, never on another site's fetch


def _die_with_parent() -> None:
    """In the ssh child: end when homefind does, however it ends, so no old tunnel holds the server's port."""
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


class Tunnel:
    """ssh -R from the server's 127.0.0.1:<port> to this machine's, open for as long as homefind runs: started
    again when it drops (the PC slept, the network changed), a little later each time it fails in a row."""

    def __init__(self, cfg: dict):
        self.host, self.port = cfg["phone"]["host"], int(cfg["phone"]["port"])
        self.ssh: subprocess.Popen | None = None
        self.stopped = threading.Event()

    def command(self) -> list[str]:
        return ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                "-R", f"127.0.0.1:{self.port}:127.0.0.1:{self.port}", self.host]

    def _run(self) -> None:
        wait, said = 5, None
        while not self.stopped.is_set():
            began = time.monotonic()
            try:
                self.ssh = subprocess.Popen(self.command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE, text=True, preexec_fn=_die_with_parent)
                _, err = self.ssh.communicate()
                problem = (err.strip().splitlines() or [f"ssh ended ({self.ssh.returncode})"])[-1]
            except OSError as e:
                problem = f"couldn't start ssh: {e.strerror}"
            if self.stopped.is_set():
                return
            if time.monotonic() - began > 300:  # it held a while: just a drop
                wait, said = 5, None
            else:
                wait = min(wait * 2, 600)
            if problem != said:  # once, not every few minutes while the PC is offline
                log.warning("phone: the tunnel to %s is down (%s); trying again", self.host, problem)
                said = problem
            self.stopped.wait(wait)

    def stop(self) -> None:
        self.stopped.set()
        if self.ssh and self.ssh.poll() is None:
            self.ssh.terminate()


def start(cfg: dict) -> Tunnel:
    tunnel = Tunnel(cfg)
    threading.Thread(target=tunnel._run, name="phone", daemon=True).start()
    return tunnel
