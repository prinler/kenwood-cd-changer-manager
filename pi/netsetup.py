#!/usr/bin/env python3
"""
netsetup.py - WiFi onboarding for the Kenwood box.

Turnkey rule: the box must be usable by someone who has never opened a terminal.
On boot it tries to join a network it already knows. If it has none, or the
network is gone, it raises its own hotspot ("Kenwood-Setup") so the owner can
connect with a phone, pick their network and type the password. Nothing is
baked into the image.

Everything here goes through nmcli (NetworkManager), which is what Raspberry Pi
OS Bookworm and later use. Needs root; the web app already runs as root to hold
port 80.
"""

import re
import subprocess
import threading
import time

HOTSPOT_SSID = "Kenwood-Setup"
HOTSPOT_PASS = "kenwood425"      # 8 chars minimum, printed on the setup page
HOTSPOT_CONN = "Hotspot"
IFACE = "wlan0"

_lock = threading.RLock()
state = {
    "mode": "starting",      # starting | online | hotspot | joining | no-wifi-hardware
    "ssid": None,            # the network we are on, when online
    "ip": None,
    "message": "Starting up...",
    "hotspot_ssid": HOTSPOT_SSID,
    "hotspot_pass": HOTSPOT_PASS,
    "last_error": None,
    "networks": [],          # cached scan, newest first
    "scanned_at": None,
}


def _run(args, timeout=25):
    """Run a command, never raise. Returns (rc, stdout+stderr)."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except Exception as e:
        return 1, str(e)


def have_nmcli():
    return _run(["which", "nmcli"], 10)[0] == 0


def have_wifi():
    rc, out = _run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"])
    if rc != 0:
        return False
    return any(line.endswith(":wifi") for line in out.splitlines())


# ----------------------------------------------------------------- status
def current():
    """What network are we actually on right now?"""
    rc, out = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
    ssid = ip = None
    connected = False
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) >= 4 and parts[1] == "wifi" and parts[2] == "connected":
            connected = True
            ssid = parts[3]
            break
    if connected:
        rc, out = _run(["nmcli", "-t", "-f", "IP4.ADDRESS", "device", "show", IFACE])
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)/", out)
        ip = m.group(1) if m else None
    return connected, ssid, ip


def hotspot_is_up():
    rc, out = _run(["nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active"])
    return any(line.startswith(HOTSPOT_CONN + ":") for line in out.splitlines())


def known_networks():
    """WiFi profiles already saved on the box (not counting our own hotspot)."""
    rc, out = _run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    names = []
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[1] in ("802-11-wireless", "wifi"):
            if parts[0] != HOTSPOT_CONN:
                names.append(parts[0])
    return names


# ----------------------------------------------------------------- scanning
def scan(rescan=True):
    """List nearby networks. The Pi 3 A+ radio is 2.4 GHz only, so a 5 GHz-only
    network will not appear here - that trips people up, so say so in the UI."""
    args = ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
    if rescan:
        args += ["--rescan", "yes"]
    rc, out = _run(args, timeout=40)
    found = {}
    for line in out.splitlines():
        # SSID may contain escaped colons from nmcli -t
        parts = re.split(r"(?<!\\):", line)
        if len(parts) < 3:
            continue
        ssid = parts[0].replace("\\:", ":").strip()
        if not ssid:
            continue
        try:
            signal = int(parts[1])
        except ValueError:
            signal = 0
        sec = parts[2].strip()
        if ssid not in found or signal > found[ssid]["signal"]:
            found[ssid] = {"ssid": ssid, "signal": signal,
                           "secure": bool(sec and sec != "--")}
    nets = sorted(found.values(), key=lambda n: -n["signal"])
    if nets:
        with _lock:
            state["networks"] = nets
            state["scanned_at"] = time.time()
    return nets


# ----------------------------------------------------------------- hotspot
def start_hotspot():
    with _lock:
        if hotspot_is_up():
            state.update(mode="hotspot")
            return True
        # Scan before we take the radio, so the setup page has a list to show:
        # one radio cannot be an access point and look for networks at once.
        scan(rescan=True)
        rc, out = _run(["nmcli", "device", "wifi", "hotspot", "ifname", IFACE,
                        "con-name", HOTSPOT_CONN, "ssid", HOTSPOT_SSID,
                        "password", HOTSPOT_PASS], timeout=40)
        ok = (rc == 0)
        state.update(
            mode="hotspot" if ok else "no-wifi-hardware",
            ssid=None, ip="10.42.0.1" if ok else None,
            message=("Join the WiFi network “%s” (password %s), then open "
                     "http://10.42.0.1/ to choose your home network."
                     % (HOTSPOT_SSID, HOTSPOT_PASS)) if ok else
                    "Could not start the setup hotspot: %s" % out.strip()[:200],
        )
        return ok


def stop_hotspot():
    _run(["nmcli", "connection", "down", HOTSPOT_CONN], timeout=25)


# ----------------------------------------------------------------- joining
def join(ssid, password=None, timeout=45):
    """Join a network. Drops the hotspot first, and brings it back if we fail,
    so the owner is never locked out of the box."""
    with _lock:
        state.update(mode="joining", message="Joining “%s”..." % ssid,
                     last_error=None)
    was_hotspot = hotspot_is_up()
    if was_hotspot:
        stop_hotspot()
        time.sleep(2)

    args = ["nmcli", "device", "wifi", "connect", ssid, "ifname", IFACE]
    if password:
        args += ["password", password]
    rc, out = _run(args, timeout=timeout)

    if rc == 0:
        deadline = time.time() + 20
        while time.time() < deadline:
            connected, got_ssid, ip = current()
            if connected and ip:
                with _lock:
                    state.update(mode="online", ssid=got_ssid, ip=ip, last_error=None,
                                 message="Connected to “%s”. The box is at "
                                         "http://kenwood.local/" % got_ssid)
                return True, state["message"]
            time.sleep(2)

    err = out.strip().splitlines()[-1] if out.strip() else "could not connect"
    if "Secrets were required" in out or "802-1x" in out:
        err = "Wrong password, or this network needs a login page the box can't use."
    with _lock:
        state["last_error"] = err[:300]
    # Never strand the owner: put the setup network back.
    start_hotspot()
    with _lock:
        state["message"] = ("Could not join “%s”: %s — the %s network "
                            "is back, try again." % (ssid, err[:160], HOTSPOT_SSID))
        state["last_error"] = err[:300]
    return False, state["message"]


def forget(ssid):
    _run(["nmcli", "connection", "delete", ssid], timeout=20)


# ----------------------------------------------------------------- supervisor
def supervisor(grace=45, log=None):
    """Boot behaviour: give a known network time to come up; if nothing does,
    raise the setup hotspot. Keep watching, so a box that loses its network for
    good becomes reachable again instead of going dark."""
    def say(m):
        if log:
            try:
                log(m)
            except Exception:
                pass

    if not have_nmcli() or not have_wifi():
        with _lock:
            state.update(mode="no-wifi-hardware",
                         message="No WiFi interface found - using the wired/USB network.")
        return

    started = time.time()
    announced = False
    offline_since = None

    while True:
        try:
            connected, ssid, ip = current()
            if connected and ip:
                with _lock:
                    if state["mode"] != "online" or state["ssid"] != ssid:
                        say("On WiFi “%s” as %s" % (ssid, ip))
                    state.update(mode="online", ssid=ssid, ip=ip, last_error=None,
                                 message="Connected to “%s” (%s)" % (ssid, ip))
                offline_since = None
                announced = False
            elif hotspot_is_up():
                with _lock:
                    state["mode"] = "hotspot"
                if not announced:
                    say("Setup hotspot “%s” is up - password %s - open "
                        "http://10.42.0.1/" % (HOTSPOT_SSID, HOTSPOT_PASS))
                    announced = True
            elif state["mode"] == "joining":
                pass          # join() is mid-flight; leave it alone
            else:
                if offline_since is None:
                    offline_since = time.time()
                waited = time.time() - offline_since
                patience = grace if (time.time() - started) < grace * 2 else 25
                if waited > patience:
                    say("No network after %ds - starting the setup hotspot." % int(waited))
                    start_hotspot()
                    offline_since = None
        except Exception:
            pass
        time.sleep(5)
