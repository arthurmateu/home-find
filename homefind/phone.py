"""Your own web UI on your phone, at a private link (see the README, "On your phone"). homefind listens
for it on a second port, on 127.0.0.1 like the first one, for whatever passes it the phone's requests over
HTTPS under one of [phone] hosts: nginx on a server of yours, through the ssh tunnel homefind keeps open to
it ([phone] tunnel), or Tailscale's `tailscale serve`. The private link's first visit leaves a cookie in
your phone's browser, and that port answers nothing without it.

What's served there is web.py's UI, minus what only the Firefox helper asks for (your profile from
apply.toml above all): see web.PhoneHandler. Off until [phone] hosts names one.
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

from .store import Store

log = logging.getLogger("homefind")
COOKIE = "homefind"
COOKIE_DAYS = 400  # the most a browser keeps one


def hosts(cfg: dict) -> list[str]:
    """The names the phone's requests may be addressed to (what passes them on keeps the name)."""
    return [str(h).strip().lower() for h in cfg["phone"]["hosts"] if str(h).strip()]


def enabled(cfg: dict) -> bool:
    return bool(cfg["run"].get("web_port") and hosts(cfg))


def home(cfg: dict) -> str | None:
    """The phone's page, without the private link (that never goes in a push): None while it's off."""
    return f"https://{hosts(cfg)[0]}" if enabled(cfg) else None


def _token(store: Store) -> str:
    token = store.meta_get("phone_token")
    if not token:
        token = secrets.token_urlsafe(32)
        store.meta_set("phone_token", token)
    return token


def links(cfg: dict, store: Store) -> list[str]:
    return [f"https://{h}/{_token(store)}" for h in hosts(cfg)]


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
        self.host, self.port = cfg["phone"]["tunnel"], int(cfg["phone"]["port"])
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
        """Ends the tunnel, and waits for ssh to be gone: then the server has let go of the port before homefind
        starts again (live reload), rather than refusing the new tunnel it ("remote port forwarding failed"),
        and no ended ssh is left behind unwaited for."""
        self.stopped.set()
        ssh = self.ssh
        if ssh and ssh.poll() is None:
            ssh.terminate()
            try:
                ssh.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ssh.kill()


def start(cfg: dict) -> Tunnel | None:
    """The tunnel, if [phone] tunnel names a server to keep it open to."""
    if not str(cfg["phone"]["tunnel"]).strip():
        return None
    tunnel = Tunnel(cfg)
    threading.Thread(target=tunnel._run, name="phone", daemon=True).start()
    return tunnel
