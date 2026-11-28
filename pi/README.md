# Kenwood CD Changer Manager — Raspberry Pi edition

A small box that plugs into the back of a Kenwood 200-disc changer and gives it
the one thing it always wanted: **disc names on the front panel**. It reads what
is in the changer, works out what each disc actually is, and writes the titles
back so they scroll on the display the way the Kenwood software did in 1999.

Everything runs on the Pi. No account, no cloud, no phone app. The only thing it
reaches out to is MusicBrainz, to identify discs.

Open **http://kenwood.local/** on anything with a browser.

## What you need

| | |
|---|---|
| Changer | Kenwood CD-425M, CD-4700M, CD-4260M or DPF-J6030 (the RS-232C jack on the back) |
| Computer | Any Raspberry Pi. A Pi 3 A+ or Zero 2 W is plenty |
| Adapter | A USB-to-serial adapter (FTDI, CH340, CP2102 — any of them) |
| Cable | A **null-modem** DB9 cable. A straight serial cable will not work |

On most setups the adapter and the changer jack are **both male**, so the cable
you want is **female-to-female null-modem**. If you are wiring it yourself:
2↔3, 3↔2, 4↔6, 6↔4, 7↔8, 8↔7, 5–5.

## Setting it up

1. Flash the image to an SD card, put it in the Pi, plug the adapter into the Pi
   and the cable into the changer, and power everything on.
2. On your phone, join the WiFi network **`Kenwood-Setup`** (password
   `kenwood425`) and open **http://10.42.0.1/**.
3. Pick your home network, type its password, press **Join network**. The setup
   network disappears and the box joins yours.
4. Open **http://kenwood.local/**.

There is no port to choose and no Connect button to press. The box tries every
serial adapter it can see, keeps the one the changer answers on, and reconnects
by itself if you unplug it or switch the changer off. The first time it meets a
changer it also maps which slots hold discs, so you open the page to a filled-in
shelf.

> **The Pi 3 A+ and Zero 2 W radios are 2.4 GHz only.** A network broadcasting
> on 5 GHz alone will not appear in the list. Use your router's 2.4 GHz band, or
> type the network name by hand.

## Using it

- **Scan discs** — asks the changer which slots hold a disc. A few seconds, reads only.
- **Identify** — loads each disc, reads its table of contents, and looks it up on
  MusicBrainz. This is the slow part: the changer has to physically load every disc.
- **Write to changer** — writes the names into the changer's memory. This overwrites
  whatever names those slots had.

- **Get artwork** — fetches a cover for every identified disc from the Cover Art
  Archive and keeps it on the SD card. About 60 KB a disc, so a full 200-disc
  changer costs around 12 MB. After the first pass the shelf loads with no network
  at all. Releases with no artwork are remembered and not asked for again, and
  those discs get a drawn sleeve with the slot number on it instead.

The page has two views. **Shelf** is a wall of cover art — tap one to load that
disc. **List** is the detailed view for naming work, where tapping a disc's track
count opens its track list and tapping a track plays it.

You can edit any title before writing. The changer stores **25 characters** per
title, so longer names are cut.

## Installing by hand

On a Pi already running Raspberry Pi OS (Bookworm or newer, which uses NetworkManager):

```bash
git clone <this repo> && cd kenwood-cd-changer-manager/pi
sudo ./install.sh
```

It installs to `/opt/kenwood`, enables `kenwood-web.service`, sets the hostname to
`kenwood`, and starts everything. To use a different name:
`sudo KENWOOD_HOSTNAME=jukebox ./install.sh`.

## Making your own image to share

On a box set up the way you want it:

```bash
sudo ./factory-reset.sh --yes-wipe
sudo poweroff
```

That clears the catalog, every saved WiFi password, the SSH keys and the logs, so
the card can be imaged and handed to someone else. It is one-way — you lose remote
access to that Pi.

## How it works

`kenwood.py` speaks PC-Link, Kenwood's RS-232C protocol, documented in
[`docs/PROTOCOL.md`](../docs/PROTOCOL.md). `netsetup.py` handles WiFi onboarding
through NetworkManager. `app.py` is the Flask app and the SQLite catalog.
`musicbrainz.py` does the fuzzy TOC lookup — the changer only reports whole
seconds, so an exact CDDB disc ID rarely matches, but a fuzzy TOC match is reliable.

## Troubleshooting

**The page says it is looking for the changer.** Check the cable is null-modem, not
straight. Hover the status text to see which serial ports the Pi found — if the list
is empty the adapter is not being detected at all.

**It connects and reports the model, but nothing moves.** The link is fine; the deck
is not. Check the changer is actually switched on rather than in standby. Its serial
side stays awake in standby and will answer questions from memory while the mechanism
sleeps.

**Identify says "no TOC".** The changer has to load the disc to read its table of
contents, which takes a few seconds per disc, and a dirty or damaged disc may never
report one.

**Nothing at kenwood.local.** Some networks block mDNS. Find the Pi's address in your
router's client list and use that instead.

## Trademarks and affiliation

This is an independent, unofficial project. It is **not affiliated with, endorsed by,
sponsored by, or supported by JVCKenwood Corporation** in any way.

"Kenwood", "NetNamer" and "PC-Link" are names used here only to identify the hardware
this software talks to, as are any other brand or model names mentioned. All
trademarks belong to their respective owners. No Kenwood code, firmware, binaries or
assets are included in this repository.

The software is provided as-is, with no warranty. It writes to your changer's memory,
which overwrites whatever titles were stored there.

## Credit and licence

The protocol was decoded by the **JuKen** project (GPLv2) in 2000–2002 from captures
of Kenwood's own *NetNamer*. This project stands on that work and is GPLv2 too.
