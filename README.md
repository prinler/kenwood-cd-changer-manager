# Kenwood CD Changer Manager

Put disc names back on the front panel of a Kenwood 200-disc changer.

These changers have an RS-232C jack on the back and a feature almost nobody ever
used: you can write a 25-character title into each of the 200 slots, and the
changer scrolls it across the display as the disc plays. Kenwood shipped a Windows
program for it called **NetNamer**. That program is long gone, it never ran past
Windows XP, and the protocol was never published.

So this is that feature, rebuilt — and taught to look discs up on its own.

```
          ┌───────────────┐        null-modem        ┌──────────────────┐
          │  Pi / Windows │◄───── DB9 serial ───────►│  Kenwood CD-425M │
          │  Changer Mgr  │       9600 8N2           │  200-disc changer│
          └───────┬───────┘                          └──────────────────┘
                  │ TOC lookup
                  ▼
            MusicBrainz
```

Point it at the changer and it reads which slots hold discs, loads each one, reads
its table of contents, identifies the album, and writes the artist and title back
into the changer's memory. No typing 200 album names by hand.

**New here, or wondering why the old Kenwood software no longer works?**
Start with the explainer: **[What happened to NetNamer, and what to do instead](https://prinler.github.io/kenwood-cd-changer-manager/)**

## Two ways to run it

### A Raspberry Pi box — [`pi/`](pi)

The one to build. A Pi, a USB-serial adapter and a cable become an appliance that
sits behind the stereo and serves a web page at **http://kenwood.local/**.

Nothing to configure. It finds the changer on whatever serial adapter you plugged
in, and if it has no WiFi it raises its own `Kenwood-Setup` network so you can
point it at yours from a phone. Set-up is: plug in, join a network, open a page.

See [`pi/README.md`](pi/README.md).

### A Windows program — [`app/`](app)

`KenwoodCdManager.exe` — one 36 KB file, no installer, no runtime to download, no
network except MusicBrainz. Close to what NetNamer would be if it had been written
this decade. Build it with [`app/build.cmd`](app/build.cmd) using the C# compiler
already in Windows; nothing else is needed.

There is also [`tool/kenwood-pclink.ps1`](tool/kenwood-pclink.ps1), a PowerShell
script that exposes the protocol command by command. That is the one to reach for
when something is not working and you want to see the bytes.

## Supported changers

CD-425M, CD-4700M, CD-4260M and DPF-J6030 — the 200-disc Mega-Changers with an
RS-232C jack. Only the CD-425M has been tested on real hardware; the others speak
the same protocol and are expected to work. If you have one, please open an issue
either way.

## The cable matters more than anything else

It must be a **null-modem** cable. A straight-through serial cable will not work,
and gives exactly the same symptom as a dead changer: silence.

On most setups the USB adapter and the changer jack are **both male**, so you want
a **female-to-female null-modem** cable. Wiring it yourself:

| | |
|---|---|
| 2 ↔ 3 | RX ↔ TX |
| 3 ↔ 2 | TX ↔ RX |
| 5 — 5 | ground |
| 4 ↔ 6, 6 ↔ 4, 7 ↔ 8, 8 ↔ 7 | handshake loops |

Pins 1 and 9 are unused. See [`docs/wiring.svg`](docs/wiring.svg).

## The protocol

[`docs/PROTOCOL.md`](docs/PROTOCOL.md) documents PC-Link in full: framing, the
checksum, session arbitration, every command and event, the enumerations, and how
to write names the way NetNamer did. It also records what was learned bringing a
real CD-425M back up in 2026, including a failure worth knowing about — a changer
whose serial side answers perfectly while the mechanism ignores every command,
which is what standby looks like from the other end of the wire.

Identification uses MusicBrainz's **fuzzy TOC lookup** rather than a CDDB disc ID.
The changer reports track times only to the whole second, so an exact disc ID
usually will not match, while a fuzzy TOC match is reliable.

## Credit

The protocol was decoded in 2000–2002 by the **JuKen** project
([sourceforge.net/projects/juken](https://sourceforge.net/projects/juken), GPLv2),
from Portmon captures of NetNamer talking to a real CD-425M. Everything here rests
on that work. This project is GPLv2 for the same reason.

## Trademarks and affiliation

This is an independent, unofficial project. It is **not affiliated with, endorsed by,
sponsored by, or supported by JVCKenwood Corporation** in any way.

"Kenwood", "NetNamer" and "PC-Link" are names used here only to identify the hardware
this software talks to, as are any other brand or model names mentioned. All
trademarks belong to their respective owners. No Kenwood code, firmware, binaries or
assets are included in this repository.

The software is provided as-is, with no warranty. It writes to your changer's memory,
which overwrites whatever titles were stored there.

## Licence

GPLv2 — see [LICENSE](LICENSE).
