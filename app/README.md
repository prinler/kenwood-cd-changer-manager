# KenwoodCdManager — Windows

A single-file Windows program for naming the discs in a Kenwood 200-disc changer.
No installer, no .NET runtime to download, no services, no network except
MusicBrainz. It builds to one ~36 KB `.exe` you can copy anywhere and run.

## Building

Windows ships the C# compiler as part of the .NET Framework, so nothing needs
installing:

```
build.cmd
```

That produces `KenwoodCdManager.exe` next to it. The source targets C# 5 on purpose,
so the in-box compiler on a stock Windows install can handle it — which is why the
code avoids string interpolation and the `?.` operator.

## Using it

1. Plug a USB-serial adapter into the PC and a **null-modem** cable into the
   changer's RS-232C jack. (See the main README — the cable is the thing that
   catches people out.)
2. Run the exe, pick the COM port, press **Connect**. It should report the model,
   e.g. `I'm CD-425M`.
3. **Scan** finds which slots hold discs. **Identify** loads each one, reads its
   table of contents and looks it up. **Write** puts the names into the changer.

Titles are capped at 25 characters, which is what the changer stores. Edit any of
them before writing.

Writing replaces whatever names were in those slots. There is no undo on the
changer, so if the slots already hold names you care about, read and save them
first.
