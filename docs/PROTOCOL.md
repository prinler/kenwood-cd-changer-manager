# Kenwood PC-Link serial protocol (CD changers)

This is the protocol the Kenwood 200-disc "Mega-Changers" (CD-425M, CD-4700M, CD-4260M,
DPF-J6030) use on their rear RS-232C jack. Kenwood's own Windows program for it was
**NetNamer**. It was never published by Kenwood.

Credit: the protocol was decoded in 2000–2002 by the **JuKen** project
(sourceforge.net/projects/juken, GPLv2, maintainers *deadsock* and *tomb9999*) from
Portmon captures of NetNamer talking to a real CD-425M. Those captures are in
[`captures/cd/`](captures/cd). This document is a cleaned-up restatement, and every
byte layout below was checked against them (`tests/test_protocol.py`).

## Serial link

| Setting | Value |
|---|---|
| Speed | 9600 baud |
| Format | 8 data bits, no parity, **2 stop bits** |
| Changer jack | D-sub 9-pin. The CD-4260M manual page says female, but the CD-425M this was built against has a **male** jack, so check yours. |
| Cable | **Null-modem**. Kenwood's manual calls it a "Reverse type" cable and states that PC-Link is *not available* if a straight-type cable is used. With a male USB-serial adapter and a male changer jack, use a **female-to-female** null-modem cable. |
| Full crossover wiring | 2↔3, 3↔2, 4↔6, 6↔4, 7↔8, 8↔7, 5–5 |
| Handshake lines | NetNamer raised DTR and RTS; no hardware flow control |

## Control bytes

| Byte | Name | Use |
|---|---|---|
| `0x02` | STX | start of a frame |
| `0x04` | EOT | end of a session |
| `0x05` | ENQ | "I want to talk" |
| `0x06` | ACK | ready / frame received OK |
| `0x15` | NAK | bad frame (checksum) |

## Sessions

Either side can start a session. The changer uses sessions to push events.

```
Request, no reply  PC: ENQ        CH: ACK
                   PC: STX frame  CH: ACK
                   PC: EOT        CH: ACK

Request + replies  PC: ENQ        CH: ACK
                   PC: STX frame  CH: ACK
                   CH: STX frame  PC: ACK     (repeated per reply frame)
                   CH: EOT        PC: ACK

Upload             PC: ENQ        CH: ACK
                   PC: STX frame  CH: ACK     (repeated)
                   PC: EOT        CH: ACK

Changer event      CH: ENQ        PC: ACK
                   CH: STX frame  PC: ACK     (repeated)
                   CH: EOT        PC: ACK
```

If both sides send ENQ at the same time, the changer gives way and ACKs the PC.

## Frame

```
STX | cmd (1) | length (2, little-endian) | data (length) | checksum (1)
checksum = ~(cmd + len_lo + len_hi + sum(data) - 1) & 0xFF
```

All multi-byte values are little-endian. A "slot" is always 2 bytes.

Example (handshake): `02 00 06 00 49 27 6D 20 50 43 6A` = cmd 0x00, 6 bytes "I'm PC", checksum 0x6A.

## Commands and events

| cmd | Name | Dir | Data |
|---|---|---|---|
| `00` | Handshake | both | ASCII id. PC sends `I'm PC`, a CD-425M answers `I'm CD-425M` |
| `03` | DataAccess | PC→ | `action, data_type, slot(2), 0x00, info_type, genre` |
| `04` | DiscInfo | CH→ | `slot(2), ?, track_count, format` |
| `06` | DiscTOC | CH→ | `slot(2), page, format, first_track, last_track`, then (n+1) × `min, sec, frame` **BCD**. Last entry is the lead-out. Frame is always 0. |
| `07` | DiscUserfiles | CH→ | `slot(2), userfile_bits` |
| `08` | DiscGenre | CH→ | `slot(2), genre` |
| `09` | ReadyForData | CH→ | 1 byte; reply to a write request |
| `0A` | DoAction | PC→ | `param, command` (see below) |
| `0B` | ChangeDisc | PC→ | `slot(2), track, play(0/1)` |
| `0C` | ChangeMode | PC→ | `mode, param` (param = genre or userfile) |
| `0D` | DiscListing | both | `count`, then count × `slot(2), track` (program / best lists; track `0xAA` = whole disc) |
| `12` | InfoEvent | CH→ | `slot(2), track, program, genre, userfiles, param, mode, repeat` |
| `13` | StateEvent | CH→ | `state` |
| `14` | DiscEvent | CH→ | `slot(2)` |
| `15` | DoorEvent | CH→ | `open(0/1)` |
| `FD` | LongTextData | CH→ | like TextData with one extra byte before the text (CD-TEXT discs) |
| `FE` | TextData | both | `slot(2), index, userfile_bits, info_type, genre, format`, then ASCII text |

JuKen's notes labelled InfoEvent byte 4 `num_tracks`, but in the captures it always
holds the disc's genre.

### DataAccess

| action | meaning |
|---|---|
| `00` | retrieve |
| `10` | set genre |
| `20` | write program |
| `40` | set userfiles |
| `80` | write names |

| data_type | reply |
|---|---|
| `01` | TextData (pick what with info_type) |
| `02` | DiscInfo |
| `04` | DiscTOC (the changer may have to load the disc: allow ~20 s) |
| `08` | DiscUserfiles |
| `10` | DiscGenre |
| `20` | DiscListing |

| info_type | text |
|---|---|
| `00` | disc titles. With slot 0, the changer streams the title of **every** slot |
| `01` | track names for one slot (index 0 = disc title, 1..N = tracks) |
| `02` | artist (DVD models) |
| `07` | userfile names (slot 0; the userfile is the bit in `userfile_bits`) |

A text of a single `0x01` byte means "no name stored". Titles on CD models hold 25 characters.

### Writing names (as NetNamer did it)

1. `DataAccess 80 00 <slot> 00 00 <genre>`. The changer replies `ReadyForData 01`, then EOT.
2. New session: `TextData` index 0, info_type 0 = disc title, then index 1..N, info_type 1 = track names,
   each carrying the genre and userfile bits. End with EOT.

JuKen wrote at most 20 track names per disc. This tool uses the same limit by default.

### DoAction codes (sent as `param, command`)

| bytes | action |
|---|---|
| `A0 CB` | play / pause |
| `A0 C9` | stop |
| `A0 CF` / `A0 CE` | next / previous track |
| `A0 CC` | repeat |
| `A1 D4` | random |
| `A0 07` / `A0 06` | fast forward / back (repeat while held, then `FF FF`) |

### Enumerations

**State:** `40` stopped, `50` stopping, `60` changing, `70` playing, `80` paused, `90` FF, `A0` rew.

**Mode:** 0 track, 1 random one, 2 random all, 3 program, 4 best, 5 music type,
6 music type random, 7 userfile, 8 userfile random one, 9 userfile random all.

**Genre:** 0 unassigned, 1 unknown, 2 Adult Contemporary, 3 Alternative Rock, 4 Childrens,
5 Classical, 6 Christian, 7 Country, 8 Dance, 9 Easy Listening, 10 Erotic, 11 Folk, 12 Gospel,
13 Hip Hop, 14 Jazz, 15 Latin, 16 Musical, 17 New Age, 18 Opera, 19 Operetta, 20 Pop, 21 Rap,
22 Reggae, 23 Rock, 24 Rhythm & Blues, 25 Sound Effects, 26 Soundtrack, 27 Spoken Word, 28 World Music.

**Format:** `00` plain CD, `13` disc has CD-TEXT.

## Identifying discs today

The TOC only has whole seconds, so an exact FreeDB/CDDB disc ID often won't match.
MusicBrainz's fuzzy TOC lookup works well instead:

```
GET https://musicbrainz.org/ws/2/discid/-?toc=1+N+<leadout>+<off1>+...+<offN>&fmt=json
    offsets in 1/75 s sectors = seconds × 75  (the changer's times already include the 2 s lead-in)
```

A TOC captured from a CD-425M in 2001 still finds *The Police: Every Breath You Take –
The Singles* this way, with track lengths matching to within 0.3 s.

## Bring-up log (CD-425M, 2026-10-31)

- PC side: Ugreen FTDI USB-serial adapter (male DB9) on COM3 (Windows, PowerShell 5.1). Changer jack is also male.
  Tool: `tool/kenwood-pclink.ps1`.
- First try, with jumper wires wired one-to-one (straight): no reply to ENQ at any speed or format, and no bytes heard passively. CTS read high even with RTS off.
- Next step: full null-modem crossover with jumpers, or a female-to-female null-modem cable.

## Bring-up log (CD-425M, 2026-11-26) — commercial null-modem cable

A proper DB9 female-to-female null-modem cable replaced the jumper-wire rig. Verified
by a raw wire capture on the Pi with the web app stopped, so nothing was cached:

```
>> ENQ                -> ACK            bus granted first try
>> cmd 00 "I'm PC"    -> cmd 00 "I'm CD-425M"      checksum valid
>> cmd 03 disc info   -> cmd 04  19 00 01 63 00    slot 25, present, unscanned
>> cmd 0A / 0B        -> every command frame ACKed
TOTALS: 0 bad checksums, 0 dropped bytes
```

The jumper rig never managed a clean run; the cable is not a variable any more.

### Memory responds, mechanism does not

With a verified-good cable, the changer answers everything that reads or writes its
**memory**, and ignores everything that should move the **mechanism**:

| works | does not |
|---|---|
| `00` handshake | `0A` DoAction (stop / play / next) |
| `03`/`04` DiscInfo — swept all 200 slots, 53 discs found | `0B` ChangeDisc |
| `03`/`FE` read titles — 49 stored names read back | `03`/`04` DiscTOC (needs the disc loaded, so it needs the mechanism) |
| `80`/`FE` write names — written, read back verbatim, restored | |

DoAction and ChangeDisc are ACKed at both the ENQ and the frame stage, then nothing
happens: no `12`/`13`/`14` event, no movement, and the changer's own reported state
stays frozen (`slot 6, track 5, paused`) across minutes of commands.

The only events observed arrive as the four status frames a changer volunteers at the
end of a handshake, which is how to tell a real event apart from a handshake echo:
a status poll every 30 s makes the event counter climb by exactly 4 each time while
nothing has actually changed.

**Working theory: the deck is in standby.** The PC-Link microcontroller stays powered
and will serve anything out of NVRAM — titles, the disc map, genre — while the
transport sleeps. That fits every observation, including why writing names works.
Unconfirmed; awaiting a look at the front panel.

Worth knowing either way: **naming does not need the mechanism.** Titles live in NVRAM
and can be written to a changer that never spins a disc. Only `DiscTOC` — and therefore
MusicBrainz identification — needs the deck to load the disc.

## Finding the changer automatically

Nothing about the port is worth asking a user. Walk every `/dev/ttyUSB*`, `/dev/ttyACM*`
and `/dev/ttyS*`, open each at 9600 8N2, send the `00` handshake, and keep whichever
answers `I'm CD-…`. A wrong port costs about a second. Re-run the handshake every 30 s
as a health check: it is a few bytes, it doubles as a liveness probe, and it is how you
notice an unplugged adapter or a changer that was switched off.

On this Pi the sweep saw `/dev/ttyUSB0` and `/dev/ttyS0` and picked the right one
unaided.
## Still unknown / help wanted

- **Why a healthy link will not move the mechanism.** See the 2026-11-26 log above:
  `DoAction` and `ChangeDisc` are ACKed and then ignored. If this turns out not to be
  standby, the next suspects are a mode byte we never set (`0C` ChangeMode) or a
  model-specific DoAction encoding.
- What the unknown DiscInfo byte and the LongTextData extra byte mean.
- The exact payloads for set-genre (`10`), set-userfiles (`40`) and write-program (`20`) on the CD models.
- Whether the CD-4700M and CD-4260M answer with ids other than `I'm CD-4700M` / `I'm CD-4260M`.
  Kenwood shipped one manual for the DPF-J6030, CD-4700M, CD-4260M and CD-425M, so they are
  the same machine with different badges for different markets, and a CD-425M id is expected
  from all four. Confirmed so far on the CD-425M and DPF-J6030 only.
- Whether the DVD mega-changers **DV-5900M** and **DV-5050M** speak this protocol. JuKen's own
  project description said they should be supported, but Kenwood shipped them a separate
  program (NetNamer DV) and nobody appears to have confirmed it since.
- Whether the **CD-424M** has PC-Link. It is not in the four-model manual, but there is at
  least one owner report of running NetNamer against one.
- Whether the changer needs DTR/RTS (its DSR/CTS) asserted before it will talk.

If you have one of these changers, run `kenwood-pclink -vv ...` and open an issue with the log.
