#!/bin/bash
echo "=== clock ==="; date; timedatectl 2>/dev/null | head -4
echo "=== serial ==="; ls -l /dev/ttyUSB* 2>/dev/null
echo "=== MusicBrainz reachability from the Pi ==="
python3 - <<'EOF'
import urllib.request, json
url = ('https://musicbrainz.org/ws/2/discid/-?toc=1+7+356700+150+46725+100125+157500+218850'
       '+264225+285825&inc=artist-credits+recordings&fmt=json')
try:
    req = urllib.request.Request(url, headers={'User-Agent': 'KenwoodCDChangerManager/1.0 ( test )'})
    d = json.loads(urllib.request.urlopen(req, timeout=25).read().decode())
    rel = d.get('releases', [])
    print("MB OK, releases:", len(rel))
    if rel:
        print("  first:", rel[0].get('title'))
except Exception as e:
    print("MB FAILED:", type(e).__name__, e)
EOF
echo "=== kenwood-web journal (last 30) ==="
journalctl -u kenwood-web -n 30 --no-pager 2>/dev/null
