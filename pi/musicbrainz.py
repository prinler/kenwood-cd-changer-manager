"""MusicBrainz fuzzy TOC lookup - identifies a disc from its (whole-second) TOC."""

import json
import time
import urllib.parse
import urllib.request

USER_AGENT = ("KenwoodCDChangerManager/1.0 "
              "( https://github.com/prinler/kenwood-cd-changer-manager )")
_last = [0.0]


def _offsets(entries):
    return [(m * 60 + s) * 75 + f for (m, s, f) in entries]


def lookup(toc):
    """toc: dict from Kenwood.get_toc. Returns dict(artist, album, tracks, mbid, diff) or None."""
    entries = toc["entries"]
    off = _offsets(entries)
    n = len(entries) - 1
    if n < 1:
        return None
    parts = "+".join(str(x) for x in ([n, off[n]] + off[:n]))
    url = ("https://musicbrainz.org/ws/2/discid/-?toc=1+%s"
           "&inc=artist-credits+recordings&fmt=json" % parts)

    # be polite: <= 1 request / second
    dt = time.time() - _last[0]
    if dt < 1.1:
        time.sleep(1.1 - dt)
    _last[0] = time.time()

    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None

    best, best_score = None, 1e18
    for rel in data.get("releases", []):
        for m in rel.get("media", []):
            if m.get("track-count") != n or not m.get("tracks"):
                continue
            score = 0.0
            for i in range(n):
                length = (off[i + 1] - off[i]) / 75.0
                ml = m["tracks"][i].get("length") or 0
                score += abs(length - ml / 1000.0) if ml else 5
            if score < best_score:
                best_score = score
                artist = "".join((c.get("name", "") + c.get("joinphrase", ""))
                                 for c in rel.get("artist-credit", []))
                best = {
                    "artist": artist,
                    "album": rel.get("title", ""),
                    "tracks": [t.get("title", "") for t in m["tracks"]],
                    "mbid": rel.get("id", ""),
                    "diff": round(score / n, 2),
                }
    return best
