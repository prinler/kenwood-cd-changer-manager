#!/usr/bin/env python3
"""
Kenwood CD Changer Manager - Pi web edition.

A small Flask app that drives a Kenwood 200-disc changer over PC-Link and serves
a 1990s-Kenwood-styled web UI at http://kenwood.local/ to catalog and name discs.

Runs standalone on a Raspberry Pi. No cloud, no accounts; the only outbound calls
are to MusicBrainz to identify discs.
"""

import json
import os
import sqlite3
import threading
import time

from flask import Flask, g, jsonify, render_template, request, Response, send_file

import kenwood
import musicbrainz
import netsetup
import art

DB_PATH = os.environ.get("KENWOOD_DB", "/opt/kenwood/catalog.db")
MODELS = ["CD-425M", "CD-4700M", "CD-4260M", "DPF-J6030"]

app = Flask(__name__)

# ----------------------------------------------------------------- global link + job state
link = None                      # kenwood.Kenwood instance when connected
live = {"slot": None, "track": None, "state": None, "door": None,
        "events": 0, "last_event": None}
job = {"running": False, "name": "", "done": 0, "total": 0, "log": [], "cancel": False}
_joblock = threading.Lock()


def log(msg):
    job["log"].append("%s  %s" % (time.strftime("%H:%M:%S"), msg))
    job["log"][:] = job["log"][-400:]


def on_event(state):
    live.update(state)
    live["events"] = live.get("events", 0) + 1
    live["last_event"] = time.time()


# ----------------------------------------------------------------- db
def db():
    d = getattr(g, "_db", None)
    if d is None:
        d = g._db = sqlite3.connect(DB_PATH)
        d.row_factory = sqlite3.Row
    return d


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH)
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS discs(
            slot INTEGER PRIMARY KEY, tracks INTEGER, present INTEGER,
            artist TEXT, album TEXT, title TEXT, track_names TEXT, mbid TEXT, status TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        """
    )
    for s in range(1, 201):
        c.execute("INSERT OR IGNORE INTO discs(slot,status) VALUES(?, '')", (s,))
    c.commit()
    c.close()


def setting(key, default=None):
    c = sqlite3.connect(DB_PATH)
    row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    c.close()
    return row[0] if row else default


def set_setting(key, value):
    c = sqlite3.connect(DB_PATH)
    c.execute("INSERT INTO settings(key,value) VALUES(?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=?", (key, value, value))
    c.commit()
    c.close()


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


@app.teardown_appcontext
def _close(_):
    d = getattr(g, "_db", None)
    if d is not None:
        d.close()


# ----------------------------------------------------------------- connection
#
# The box finds the changer by itself. There is no port to pick and nothing to
# click: on boot it tries every serial port it can see, keeps the one that
# answers, and goes back to looking if the changer is unplugged or switched off.

_conn_lock = threading.Lock()
_manual_off = False
HEALTH_EVERY = 30.0          # seconds between "are you still there?" checks
_health = {"next": 0.0}

finder = {"state": "starting", "message": "Looking for the changer...",
          "port": None, "ports_seen": [], "since": time.time()}


def _set_finder(state, message, port=None):
    finder.update(state=state, message=message, port=port, since=time.time())


def _candidate_ports():
    """Every serial port the Pi can see, with the one that worked last time first."""
    try:
        seen = kenwood.list_ports()
    except Exception:
        seen = []
    finder["ports_seen"] = list(seen)
    remembered = setting("port")
    if remembered and remembered in seen:
        return [remembered] + [p for p in seen if p != remembered]
    return seen


def _probe(port):
    """Open a port and ask what is on the other end. Returns a live link or None."""
    k = kenwood.Kenwood(port, on_event=on_event, on_log=log)
    try:
        k.open()
        if k.handshake() and k.model:
            return k
        k.close()
    except Exception:
        try:
            k.close()
        except Exception:
            pass
    return None


def do_connect(port=None):
    global link
    with _conn_lock:
        if link:
            return True, link.model
        ports = [port] if port else _candidate_ports()
        if not ports:
            _set_finder("no-adapter",
                        "No USB-serial adapter found. Plug the adapter into the Pi.")
            return False, finder["message"]
        if finder["state"] != "searching":
            _set_finder("searching",
                        "Checking %d serial port%s for a changer..."
                        % (len(ports), "" if len(ports) == 1 else "s"))
        for p in ports:
            k = _probe(p)
            if k:
                link = k
                set_setting("port", p)
                _set_finder("connected", "Connected to %s" % k.model, p)
                log("Connected on %s: %s" % (p, k.model))
                _maybe_first_scan()
                return True, k.model
        _set_finder("no-answer",
                    "Adapter on %s, but nothing answered. Check the null-modem "
                    "cable and that the changer is switched on."
                    % ", ".join(ports))
        return False, finder["message"]


def do_disconnect():
    global link
    if link:
        try:
            link.close()
        except Exception:
            pass
        link = None
    _set_finder("off", "Disconnected.")


def _maybe_first_scan():
    """First time a changer is ever seen, map which slots hold a disc. Two seconds,
    and it means a new owner opens the page to a filled-in shelf instead of 200
    blank rows. It only reads presence; nothing is written to the changer."""
    try:
        if setting("first_scan_done"):
            return
        set_setting("first_scan_done", "1")
        run_job("First scan", lambda: scan_work(1, 200))
    except Exception:
        pass


def _supervisor():
    """Keeps the link healthy without anyone watching: finds the changer on boot,
    notices when it disappears, and picks it up again when it comes back."""
    while True:
        time.sleep(4)
        try:
            if _manual_off:
                continue
            if link is None:
                do_connect()
                continue
            if job["running"] or time.time() < _health["next"]:
                continue
            _health["next"] = time.time() + HEALTH_EVERY
            try:
                alive = bool(link.handshake())
            except Exception:
                alive = False
            if alive:
                if finder["state"] != "connected":
                    _set_finder("connected", "Connected to %s" % link.model,
                                link.port_name)
            else:
                log("Lost contact with the changer - looking for it again.")
                do_disconnect()
                _set_finder("searching", "Lost the changer. Looking again...")
        except Exception:
            pass


# ----------------------------------------------------------------- background jobs
def run_job(name, fn):
    if not _joblock.acquire(blocking=False):
        return False
    job.update(running=True, name=name, done=0, total=0, cancel=False)
    log("%s started" % name)

    def wrap():
        try:
            fn()
        except Exception as e:
            log("ERROR: %s" % e)
        finally:
            job["running"] = False
            log("%s finished" % name)
            _joblock.release()

    threading.Thread(target=wrap, daemon=True).start()
    return True


def _propose_title(artist, album, mode):
    t = album if mode == "album" else artist if mode == "artist" else ("%s - %s" % (artist, album))
    return t[:25].strip()


def scan_work(frm, to):
    job["total"] = to - frm + 1
    c = _conn()
    found = 0
    for s in range(frm, to + 1):
        if job["cancel"]:
            break
        tc = link.disc_info(s)
        present = 1 if tc > 0 else 0
        status = "disc present" if tc > 0 else ("empty" if tc == 0 else "no reply")
        c.execute("UPDATE discs SET tracks=?,present=?,status=? WHERE slot=?",
                  (tc, present, status, s))
        c.commit()
        if present:
            found += 1
        job["done"] = s - frm + 1
    c.close()
    log("Scan done. Discs present: %d" % found)


def identify_work(frm, to, mode):
    job["total"] = to - frm + 1
    c = _conn()
    matched = 0
    for s in range(frm, to + 1):
        if job["cancel"]:
            break
        job["done"] = s - frm + 1
        tc = link.disc_info(s)
        if tc <= 0:
            c.execute("UPDATE discs SET present=0,status=? WHERE slot=?",
                      ("empty" if tc == 0 else "no reply", s))
            c.commit()
            continue
        c.execute("UPDATE discs SET present=1,tracks=?,status='loading...' WHERE slot=?", (tc, s))
        c.commit()
        toc = link.load_and_toc(s)
        if not toc:
            c.execute("UPDATE discs SET status='no TOC' WHERE slot=?", (s,))
            c.commit()
            continue
        c.execute("UPDATE discs SET status='looking up...' WHERE slot=?", (s,))
        c.commit()
        mb = musicbrainz.lookup(toc)
        if not mb:
            c.execute("UPDATE discs SET status='not in MusicBrainz' WHERE slot=?", (s,))
            c.commit()
            continue
        title = _propose_title(mb["artist"], mb["album"], mode)
        c.execute("UPDATE discs SET artist=?,album=?,title=?,track_names=?,mbid=?,status='identified' WHERE slot=?",
                  (mb["artist"], mb["album"], title, json.dumps(mb["tracks"]), mb["mbid"], s))
        c.commit()
        matched += 1
        log("slot %d: %s - %s (%.1fs/trk)" % (s, mb["artist"], mb["album"], mb["diff"]))
    c.close()
    log("Identify done. Matched: %d" % matched)


def write_work(slots, write_tracks):
    job["total"] = len(slots)
    c = _conn()
    done = 0
    for i, s in enumerate(slots):
        if job["cancel"]:
            break
        job["done"] = i + 1
        row = c.execute("SELECT title,track_names FROM discs WHERE slot=?", (s,)).fetchone()
        if not row or not row["title"]:
            continue
        tracks = json.loads(row["track_names"]) if (write_tracks and row["track_names"]) else None
        try:
            link.write_names(s, row["title"], tracks, 0, 25)
            c.execute("UPDATE discs SET status='written' WHERE slot=?", (s,))
            c.commit()
            done += 1
            log('slot %d: wrote "%s"' % (s, row["title"]))
        except Exception as e:
            c.execute("UPDATE discs SET status='write failed' WHERE slot=?", (s,))
            c.commit()
            log("slot %d write failed: %s" % (s, e))
        time.sleep(0.15)
    c.close()
    log("Write done. Discs named: %d" % done)


# ----------------------------------------------------------------- routes
@app.route("/")
def index():
    return render_template("index.html", models=MODELS,
                           model=setting("model", "CD-425M"))


@app.route("/api/state")
def api_state():
    return jsonify({
        "connected": link is not None,
        "model": (link.model if link else ""),
        "chosen_model": setting("model", "CD-425M"),
        "live": live,
        "job": {k: job[k] for k in ("running", "name", "done", "total")},
        "finder": finder,
        "wifi": {k: netsetup.state[k] for k in
                 ("mode", "ssid", "ip", "message", "hotspot_ssid",
                  "hotspot_pass", "last_error")},
    })


@app.route("/api/ports")
def api_ports():
    return jsonify(kenwood.list_ports())


@app.route("/api/connect", methods=["POST"])
def api_connect():
    data = request.get_json(silent=True) or {}
    global _manual_off
    _manual_off = False
    if data.get("model"):
        set_setting("model", data["model"])
    ok, msg = do_connect(data.get("port"))
    return jsonify({"ok": ok, "message": msg})


@app.route("/api/disconnect", methods=["POST"])
def api_disconnect():
    global _manual_off
    _manual_off = True
    do_disconnect()
    return jsonify({"ok": True})


@app.route("/api/slots")
def api_slots():
    rows = db().execute(
        "SELECT slot,tracks,present,artist,album,title,mbid,status FROM discs ORDER BY slot").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/slot/<int:slot>", methods=["POST"])
def api_slot(slot):
    data = request.get_json(silent=True) or {}
    if "title" in data:
        db().execute("UPDATE discs SET title=? WHERE slot=?", (data["title"][:25], slot))
        db().commit()
    return jsonify({"ok": True})


@app.route("/api/scan", methods=["POST"])
def api_scan():
    if not link:
        return jsonify({"ok": False, "message": "Connect first"})
    d = request.get_json(silent=True) or {}
    frm, to = int(d.get("from", 1)), int(d.get("to", 200))
    ok = run_job("Scan %d-%d" % (frm, to), lambda: scan_work(frm, to))
    return jsonify({"ok": ok, "message": "" if ok else "A job is already running"})


@app.route("/api/identify", methods=["POST"])
def api_identify():
    if not link:
        return jsonify({"ok": False, "message": "Connect first"})
    d = request.get_json(silent=True) or {}
    frm, to = int(d.get("from", 1)), int(d.get("to", 200))
    mode = d.get("mode", "artist-album")
    ok = run_job("Identify %d-%d" % (frm, to), lambda: identify_work(frm, to, mode))
    return jsonify({"ok": ok, "message": "" if ok else "A job is already running"})


@app.route("/api/write", methods=["POST"])
def api_write():
    if not link:
        return jsonify({"ok": False, "message": "Connect first"})
    d = request.get_json(silent=True) or {}
    write_tracks = bool(d.get("tracks", True))
    if d.get("slots"):
        slots = [int(x) for x in d["slots"]]
    else:
        rows = _conn().execute("SELECT slot FROM discs WHERE title IS NOT NULL AND title<>'' ORDER BY slot").fetchall()
        slots = [r[0] for r in rows]
    if not slots:
        return jsonify({"ok": False, "message": "No titles to write"})
    ok = run_job("Write %d disc(s)" % len(slots), lambda: write_work(slots, write_tracks))
    return jsonify({"ok": ok, "message": "" if ok else "A job is already running"})


@app.route("/api/transport/<action>", methods=["POST"])
def api_transport(action):
    if not link:
        return jsonify({"ok": False, "message": "Connect first"})
    try:
        ok = link.do_action(action)
        return jsonify({"ok": bool(ok), "message": "" if ok else
                        "The changer did not answer - it may be locked up. Power-cycle the changer."})
    except Exception as e:
        return jsonify({"ok": False, "message": str(e)})


@app.route("/api/goto/<int:slot>", methods=["POST"])
def api_goto(slot):
    if not link:
        return jsonify({"ok": False, "message": "Connect first"})
    ok = link.change_disc(slot, 1, 1)
    return jsonify({"ok": bool(ok), "message": "" if ok else
                    "The changer did not answer - it may be locked up. Power-cycle the changer."})


@app.route("/api/disc/<int:slot>")
def api_disc(slot):
    """One disc's track list. Names come from MusicBrainz where the disc has been
    identified; otherwise we still know how many tracks there are, which is enough
    to play any of them."""
    r = db().execute(
        "SELECT slot,tracks,present,artist,album,title,track_names,mbid,status "
        "FROM discs WHERE slot=?", (slot,)).fetchone()
    if not r:
        return jsonify({"ok": False, "message": "No such slot"})
    d = dict(r)
    names = []
    if d.get("track_names"):
        try:
            names = json.loads(d["track_names"]) or []
        except Exception:
            names = []
    n = d.get("tracks") or 0
    # 99 is what the changer reports for "there is a disc here but I have not
    # looked at it yet", so it is a placeholder, not a track count.
    if n == 99:
        n = 0
    count = max(n, len(names))
    d["track_list"] = [{"n": i + 1, "name": names[i] if i < len(names) else ""}
                       for i in range(count)]
    d.pop("track_names", None)
    d["ok"] = True
    return jsonify(d)


@app.route("/api/play/<int:slot>/<int:track>", methods=["POST"])
def api_play_track(slot, track):
    """Load a disc and start it at a chosen track, which is one changer command."""
    if not link:
        return jsonify({"ok": False, "message": "Not connected to the changer"})
    if not (1 <= slot <= 200) or not (1 <= track <= 99):
        return jsonify({"ok": False, "message": "Slot or track out of range"})
    ok = link.change_disc(slot, track, 1)
    return jsonify({"ok": bool(ok), "message": "" if ok else
                    "The changer acknowledged nothing. Check it is switched on "
                    "rather than in standby - its serial side answers either way."})


# ---- cover art -----------------------------------------------------------


@app.route("/api/art/<int:slot>")
def api_art(slot):
    """The sleeve for one slot: the cached JPEG when we have it, a drawn one when
    we do not. Always answers with an image, so the shelf never shows a hole."""
    r = db().execute("SELECT slot,artist,album,title,mbid FROM discs WHERE slot=?",
                     (slot,)).fetchone()
    d = dict(r) if r else {}
    p = art.cached_path(d.get("mbid")) if d.get("mbid") else None
    if p:
        return send_file(p, mimetype="image/jpeg", max_age=86400)
    svg = art.placeholder(slot, d.get("artist") or "",
                          d.get("album") or d.get("title") or "")
    return Response(svg, mimetype="image/svg+xml",
                    headers={"Cache-Control": "no-cache"})


@app.route("/api/art/stats")
def api_art_stats():
    st = art.stats()
    st["identified"] = db().execute(
        "SELECT COUNT(*) n FROM discs WHERE mbid IS NOT NULL AND mbid<>''"
    ).fetchone()["n"]
    return jsonify(st)


def artwork_work():
    """Cache a cover for every identified disc. Safe to re-run: anything already
    on the card is skipped instantly, and discs with no art are remembered."""
    rows = _conn().execute(
        "SELECT slot,mbid,album FROM discs "
        "WHERE mbid IS NOT NULL AND mbid<>'' ORDER BY slot").fetchall()
    job["total"] = len(rows)
    if not rows:
        log("No identified discs yet - run Identify first, then artwork.")
        return
    for i, r in enumerate(rows, 1):
        if job["cancel"]:
            log("Artwork stopped at %d of %d." % (i, len(rows)))
            break
        job["done"] = i
        p, note = art.fetch(r["mbid"])
        if p and note.startswith("fetched"):
            log("Slot %d: %s (%s)" % (r["slot"], r["album"] or "cover", note))
    st = art.stats()
    log("Artwork done. %d covers on the card (%.1f MB); %d releases have none."
        % (st["cached"], st["bytes"] / 1048576.0, st["no_art"]))


@app.route("/api/artwork", methods=["POST"])
def api_artwork():
    return jsonify(run_job("Artwork", artwork_work))


# ---- installable web app -------------------------------------------------
# Added to a phone's home screen the page opens full-screen with its own icon,
# so the changer behaves like an appliance remote rather than a bookmark.

MANIFEST = {
    "name": "Kenwood CD Changer Manager",
    "short_name": "CD Manager",
    "description": "Name, browse and play the discs in a Kenwood 200-disc changer.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#15171a",
    "theme_color": "#15171a",
    "icons": [
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "maskable"},
    ],
}

# A changer faceplate: dark panel, amber KENWOOD bar, green LCD reading a slot.
ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
<rect width="512" height="512" rx="96" fill="#15171a"/>
<rect x="56" y="104" width="400" height="80" rx="16" fill="#2b2e33"/>
<text x="256" y="160" text-anchor="middle" font-family="Helvetica,Arial,sans-serif"
      font-size="46" font-weight="bold" letter-spacing="7" fill="#c9972b">KENWOOD</text>
<rect x="56" y="212" width="400" height="196" rx="20" fill="#07140d" stroke="#04291a" stroke-width="8"/>
<text x="92" y="318" font-family="Consolas,monospace" font-size="96" font-weight="bold"
      fill="#39ff9e">014</text>
<text x="300" y="318" font-family="Consolas,monospace" font-size="38" fill="#1f6b48">TRK 03</text>
<rect x="92" y="344" width="328" height="10" rx="5" fill="#1f6b48"/>
<rect x="92" y="344" width="150" height="10" rx="5" fill="#39ff9e"/>
</svg>"""

# Network-first: the changer's state must never be served stale from a cache.
# The cache exists only so the shell still opens when the Pi is briefly away.
SERVICE_WORKER = """
const SHELL = 'kenwood-shell-v1';
self.addEventListener('install', e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(['/', '/icon.svg'])).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks =>
    Promise.all(ks.filter(k => k !== SHELL).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.pathname.startsWith('/api/')) return;
  e.respondWith(
    fetch(e.request).then(r => {
      if (r && r.ok) { const copy = r.clone(); caches.open(SHELL).then(c => c.put(e.request, copy)); }
      return r;
    }).catch(() => caches.match(e.request))
  );
});
"""


@app.route("/manifest.webmanifest")
def api_manifest():
    return Response(json.dumps(MANIFEST), mimetype="application/manifest+json")


@app.route("/icon.svg")
def api_icon():
    return Response(ICON_SVG, mimetype="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.route("/sw.js")
def api_sw():
    return Response(SERVICE_WORKER, mimetype="application/javascript",
                    headers={"Cache-Control": "no-cache"})


@app.route("/api/cancel", methods=["POST"])
def api_cancel():
    job["cancel"] = True
    return jsonify({"ok": True})


@app.route("/api/wifi")
def api_wifi():
    s = dict(netsetup.state)
    s["known"] = netsetup.known_networks()
    return jsonify(s)


@app.route("/api/wifi/scan", methods=["POST"])
def api_wifi_scan():
    # One radio cannot host the setup network and hunt for others at the same
    # time, so while the hotspot is up we serve the list taken just before it
    # came up, and let the owner type an SSID by hand if theirs is missing.
    live_scan = not netsetup.hotspot_is_up()
    nets = netsetup.scan(rescan=True) if live_scan else netsetup.state["networks"]
    return jsonify({"networks": nets, "live": live_scan,
                    "scanned_at": netsetup.state["scanned_at"]})


@app.route("/api/wifi/join", methods=["POST"])
def api_wifi_join():
    d = request.get_json(silent=True) or {}
    ssid = (d.get("ssid") or "").strip()
    if not ssid:
        return jsonify({"ok": False, "message": "Pick a network first."})
    threading.Thread(target=netsetup.join,
                     args=(ssid, d.get("password") or None), daemon=True).start()
    return jsonify({"ok": True, "message":
                    "Joining \u201c%s\u201d. If this box is serving the setup "
                    "network you will drop off it now - reconnect to your home "
                    "WiFi and open http://kenwood.local/. If it fails, the setup "
                    "network comes back in about a minute." % ssid})


@app.route("/api/wifi/forget", methods=["POST"])
def api_wifi_forget():
    d = request.get_json(silent=True) or {}
    if d.get("ssid"):
        netsetup.forget(d["ssid"])
    return jsonify({"ok": True})


@app.route("/api/log")
def api_log():
    return jsonify(job["log"][-200:])


def main():
    init_db()
    threading.Thread(target=_supervisor, daemon=True).start()
    threading.Thread(target=netsetup.supervisor, kwargs={"log": log},
                     daemon=True).start()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "80")), threaded=True)


if __name__ == "__main__":
    main()
