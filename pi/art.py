#!/usr/bin/env python3
"""
art.py - cover art for the shelf.

Every disc we identify comes back with a MusicBrainz release id, and the Cover
Art Archive is keyed on exactly that id, so the artwork is one fetch away. We
pull it once and keep it on the SD card: a 500px JPEG is around 60 KB, so a full
200-disc changer costs maybe 12 MB. After the first pass the shelf loads with no
network at all, which matters for a box that sits behind a stereo.

A disc with no artwork gets a marker file so we do not ask again every time, and
the page falls back to a drawn sleeve with the slot number on it.
"""

import os
import re
import time
import urllib.error
import urllib.request

CAA = "https://coverartarchive.org/release/%s/front-%d"
UA = ("KenwoodCDChangerManager/1.0 "
      "( https://github.com/prinler/kenwood-cd-changer-manager )")

# The Cover Art Archive redirects to archive.org, which is not fast. Be patient
# with each request and unhurried between them - nobody is waiting on this.
TIMEOUT = 30
POLITE_GAP = 1.0

_last_call = [0.0]


def art_dir():
    d = os.environ.get("KENWOOD_ART",
                       os.path.join(os.path.dirname(
                           os.environ.get("KENWOOD_DB", "/opt/kenwood/catalog.db")), "art"))
    os.makedirs(d, exist_ok=True)
    return d


def _safe(mbid):
    """MBIDs are UUIDs; refuse anything else rather than build a path from it."""
    return bool(re.fullmatch(r"[0-9a-fA-F-]{36}", mbid or ""))


def cached_path(mbid):
    if not _safe(mbid):
        return None
    p = os.path.join(art_dir(), mbid + ".jpg")
    return p if os.path.exists(p) and os.path.getsize(p) > 0 else None


def known_missing(mbid):
    if not _safe(mbid):
        return False
    return os.path.exists(os.path.join(art_dir(), mbid + ".none"))


def fetch(mbid, size=500, force=False):
    """Fetch and cache one cover. Returns (path_or_None, note)."""
    if not _safe(mbid):
        return None, "not a MusicBrainz id"
    if not force:
        p = cached_path(mbid)
        if p:
            return p, "already cached"
        if known_missing(mbid):
            return None, "no artwork (known)"

    gap = POLITE_GAP - (time.time() - _last_call[0])
    if gap > 0:
        time.sleep(gap)
    _last_call[0] = time.time()

    url = CAA % (mbid, size)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (404, 400):
            # Nothing in the archive for this release. Remember, so the next
            # sweep does not spend a second on it again.
            open(os.path.join(art_dir(), mbid + ".none"), "wb").close()
            return None, "no artwork in the archive"
        return None, "HTTP %s" % e.code
    except Exception as e:
        return None, str(e)[:120]

    if len(data) < 500 or not (data[:3] == b"\xff\xd8\xff" or data[:8].startswith(b"\x89PNG")):
        return None, "reply was not an image"

    p = os.path.join(art_dir(), mbid + ".jpg")
    tmp = p + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, p)
    return p, "fetched %d KB" % (len(data) // 1024)


def placeholder(slot, artist="", album=""):
    """A drawn sleeve for discs with no artwork, so the shelf never has holes."""
    def esc(t):
        return (str(t or "").replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))[:28]

    top, bottom = esc(artist), esc(album)
    label = str(slot)
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 300">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#23262b"/><stop offset="1" stop-color="#15171a"/>
</linearGradient></defs>
<rect width="300" height="300" fill="url(#g)"/>
<circle cx="150" cy="138" r="74" fill="none" stroke="#2f343a" stroke-width="2"/>
<circle cx="150" cy="138" r="46" fill="none" stroke="#2f343a" stroke-width="2"/>
<circle cx="150" cy="138" r="15" fill="#0f1114" stroke="#3a4046" stroke-width="2"/>
<text x="150" y="146" text-anchor="middle" font-family="Consolas,monospace"
      font-size="54" font-weight="bold" fill="#39ff9e" opacity="0.92">%s</text>
<text x="150" y="246" text-anchor="middle" font-family="Helvetica,Arial,sans-serif"
      font-size="15" fill="#aeb4bb">%s</text>
<text x="150" y="268" text-anchor="middle" font-family="Helvetica,Arial,sans-serif"
      font-size="13" fill="#6d757e">%s</text>
</svg>""" % (label, top, bottom)


def stats():
    d = art_dir()
    jpgs = [f for f in os.listdir(d) if f.endswith(".jpg")]
    nones = [f for f in os.listdir(d) if f.endswith(".none")]
    size = sum(os.path.getsize(os.path.join(d, f)) for f in jpgs)
    return {"cached": len(jpgs), "no_art": len(nones),
            "bytes": size, "dir": d}
