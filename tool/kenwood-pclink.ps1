<#
  kenwood-pclink.ps1  -  talk to a Kenwood CD-425M (and related) 200-disc changer over PC-Link (RS-232C).
  No installs needed: uses Windows PowerShell's built-in serial port support.

  Usage (from a PowerShell window in this folder):
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 ports
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 hello   -Port COM1
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 titles  -Port COM1
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 info    -Port COM1 -Slot 5
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 scan    -Port COM1 -From 1 -To 200
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 toc     -Port COM1 -Slot 5
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 names   -Port COM1 -Slot 5
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 play    -Port COM1 -Slot 5 -Track 1
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 pause|stop|next|prev -Port COM1
    powershell -ExecutionPolicy Bypass -File .\kenwood-pclink.ps1 monitor -Port COM1 -Seconds 60

  Everything sent/received is logged in hex to pclink-log.txt next to this script.
  Cable must be NULL-MODEM. Link: 9600 baud, 8 data bits, no parity, 2 stop bits.
  Protocol credit: JuKen project (sourceforge.net/projects/juken, GPLv2).
#>
param(
  [Parameter(Position = 0)]
  [ValidateSet('ports', 'hello', 'titles', 'names', 'info', 'scan', 'toc', 'play', 'pause', 'stop', 'next', 'prev', 'monitor', 'raw', 'catalog', 'write', 'writetest')]
  [string]$Command = 'hello',
  [ValidateSet('artist-album', 'album')]
  [string]$TitleMode = 'artist-album',
  [int]$MaxTracks = 20,
  [int]$MaxLen = 25,
  [string]$Port,
  [int]$Slot = 0,
  [int]$Track = 1,
  [int]$From = 1,
  [int]$To = 200,
  [int]$Seconds = 30,
  [string]$Hex,                       # for 'raw': cmd and data bytes, e.g. "03 00 02 05 00 00 00 00"
  [string]$Log = ''
)

$ErrorActionPreference = 'Stop'
$Here = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
if (-not $Log) { $Log = Join-Path $Here 'pclink-log.txt' }
$STX = 0x02; $EOT = 0x04; $ENQ = 0x05; $ACK = 0x06; $NAK = 0x15

$Genres = @('unassigned', 'unknown', 'Adult Contemporary', 'Alternative Rock', 'Childrens', 'Classical', 'Christian',
  'Country', 'Dance', 'Easy Listening', 'Erotic', 'Folk', 'Gospel', 'Hip Hop', 'Jazz', 'Latin', 'Musical', 'New Age',
  'Opera', 'Operetta', 'Pop', 'Rap', 'Reggae', 'Rock', 'Rhythm & Blues', 'Sound Effects', 'Soundtrack', 'Spoken Word', 'World Music')
$States = @{ 0x40 = 'stopped'; 0x50 = 'stopping'; 0x60 = 'changing'; 0x70 = 'playing'; 0x80 = 'paused'; 0x90 = 'fast-forward'; 0xA0 = 'rewind' }

# ---------------------------------------------------------------- logging
function Say([string]$msg) {
  $line = '{0}  {1}' -f (Get-Date -Format 'HH:mm:ss.fff'), $msg
  Write-Host $line
  Add-Content -Path $Log -Value $line -Encoding UTF8
}
function HexOf($bytes) { ($bytes | ForEach-Object { '{0:X2}' -f [int]$_ }) -join ' ' }
function CtlName([int]$b) {
  switch ($b) { 2 { 'STX' } 4 { 'EOT' } 5 { 'ENQ' } 6 { 'ACK' } 0x15 { 'NAK' } default { '{0:X2}' -f $b } }
}

# ---------------------------------------------------------------- byte I/O
function Send-Bytes([byte[]]$bytes, [string]$what) {
  $script:sp.Write($bytes, 0, $bytes.Length)
  if ($what) { Say ("PC > {0}  {1}" -f $what, (HexOf $bytes)) } else { Say ("PC > {0}" -f (HexOf $bytes)) }
}
function Send-Ctl([int]$b) { Send-Bytes ([byte[]]@($b)) (CtlName $b) }

function Read-Byte([int]$timeoutMs) {
  $script:sp.ReadTimeout = $timeoutMs
  try { return [int]$script:sp.ReadByte() } catch { return -1 }
}

function Get-Checksum([int]$cmd, [byte[]]$data) {
  $len = $data.Length
  $sum = $cmd + ($len -band 0xFF) + (($len -shr 8) -band 0xFF)
  foreach ($d in $data) { $sum += [int]$d }
  return ((-bnot ($sum - 1)) -band 0xFF)
}

function New-Frame([int]$cmd, [byte[]]$data) {
  if ($null -eq $data) { $data = [byte[]]@() }
  $f = New-Object System.Collections.Generic.List[byte]
  $f.Add($STX); $f.Add([byte]$cmd); $f.Add([byte]($data.Length -band 0xFF)); $f.Add([byte](($data.Length -shr 8) -band 0xFF))
  foreach ($d in $data) { $f.Add([byte]$d) }
  $f.Add([byte](Get-Checksum $cmd $data))
  return , $f.ToArray()
}

# Called after an STX byte has been read. Returns @{cmd; data; ok} or $null on timeout.
function Read-FrameBody {
  $hdr = @()
  for ($i = 0; $i -lt 3; $i++) { $b = Read-Byte 1500; if ($b -lt 0) { Say "CH < (timeout inside frame header after $(HexOf $hdr))"; return $null }; $hdr += $b }
  $cmd = $hdr[0]; $len = $hdr[1] + 256 * $hdr[2]
  if ($len -gt 4096) { Say "CH < bad length $len  (header $(HexOf $hdr))"; return $null }
  $data = New-Object byte[] $len
  for ($i = 0; $i -lt $len; $i++) {
    $b = Read-Byte 1500
    if ($b -lt 0) { Say "CH < (timeout inside frame data, got $i of $len)  02 $(HexOf $hdr) $(HexOf $data[0..($i-1)])"; return $null }
    $data[$i] = [byte]$b
  }
  $ck = Read-Byte 1500
  $want = Get-Checksum $cmd $data
  $ok = ($ck -eq $want)
  $raw = @($STX) + $hdr + $data + @($ck)
  Say ("CH < frame cmd={0:X2} len={1}  {2}{3}" -f $cmd, $len, (HexOf $raw), $(if ($ok) { '' } else { "  CHECKSUM BAD (want {0:X2})" -f $want }))
  return @{ cmd = $cmd; data = $data; ok = $ok }
}

# ---------------------------------------------------------------- decoding
function Slot-Of($d, [int]$at = 0) { [int]$d[$at] + 256 * [int]$d[$at + 1] }
function Bcd([int]$b) { (($b -shr 4) * 10) + ($b -band 0x0F) }
function Text-Of($d, [int]$at) {
  if ($d.Length -le $at) { return '' }
  $t = $d[$at..($d.Length - 1)]
  if ($t.Length -eq 1 -and $t[0] -eq 1) { return '(no name stored)' }
  return ([System.Text.Encoding]::GetEncoding(28591).GetString([byte[]]$t)).TrimEnd([char]0)
}
function Genre-Of([int]$g) { if ($g -lt $Genres.Count) { $Genres[$g] } else { "genre $g" } }

function Decode($f) {
  $c = $f.cmd; $d = $f.data
  try {
    switch ($c) {
      0x00 { "HANDSHAKE  '$([System.Text.Encoding]::ASCII.GetString($d))'" }
      0x04 { "DISCINFO   slot {0}: {1} tracks, format {2:X2}, unknown byte {3:X2}" -f (Slot-Of $d), $d[3], $d[4], $d[2] }
      0x06 {
        $s = Slot-Of $d; $first = $d[4]; $last = $d[5]
        $entries = @()
        for ($i = 6; $i + 2 -lt $d.Length + 0; $i += 3) { $entries += , @((Bcd $d[$i]), (Bcd $d[$i + 1]), (Bcd $d[$i + 2])) }
        $script:lastToc = @{ slot = $s; first = $first; last = $last; entries = $entries }
        $times = ($entries | ForEach-Object { '{0}:{1:D2}' -f $_[0], $_[1] }) -join ' '
        "DISCTOC    slot {0} page {1} tracks {2}-{3}  starts: {4}" -f $s, $d[2], $first, $last, $times
      }
      0x07 { "USERFILES  slot {0}: bits {1:X2}" -f (Slot-Of $d), $d[2] }
      0x08 { "GENRE      slot {0}: {1}" -f (Slot-Of $d), (Genre-Of $d[2]) }
      0x09 { "READYFORDATA {0:X2}" -f $d[0] }
      0x0D { "LISTING    $(HexOf $d)" }
      0x12 { "INFO EVENT slot {0} track {1} program {2} genre {3} userfiles {4:X2} param {5} mode {6} repeat {7}" -f (Slot-Of $d), $d[2], $d[3], (Genre-Of $d[4]), $d[5], $d[6], $d[7], $d[8] }
      0x13 { $s = $States[[int]$d[0]]; if (-not $s) { $s = '{0:X2}' -f $d[0] }; "STATE      $s" }
      0x14 { "DISC EVENT slot {0}" -f (Slot-Of $d) }
      0x15 { "DOOR       $(if ($d[0]) {'open'} else {'closed'})" }
      0xFE {
        $s = Slot-Of $d; $t = Text-Of $d 7
        $script:texts += , @{ slot = $s; index = $d[2]; type = $d[4]; text = $t }
        "TEXT       slot {0} index {1} type {2} genre {3}: {4}" -f $s, $d[2], $d[4], (Genre-Of $d[5]), $t
      }
      0xFD {
        $s = Slot-Of $d; $t = Text-Of $d 8
        $script:texts += , @{ slot = $s; index = $d[2]; type = $d[4]; text = $t }
        "LONGTEXT   slot {0} index {1} type {2} extra {3:X2}: {4}" -f $s, $d[2], $d[4], $d[6], $t
      }
      default { "cmd {0:X2}: {1}" -f $c, (HexOf $d) }
    }
  } catch { "cmd {0:X2} (could not decode): {1}" -f $c, (HexOf $d) }
}

# ---------------------------------------------------------------- sessions
# The changer opened a session (we already read its ENQ).
function Receive-Session {
  Send-Ctl $ACK
  $got = @()
  while ($true) {
    $b = Read-Byte 3000
    if ($b -lt 0) { Say '   (changer went quiet without EOT)'; break }
    if ($b -eq $STX) {
      $f = Read-FrameBody
      if ($null -eq $f) { break }
      if ($f.ok) { Send-Ctl $ACK; Say ('   = ' + (Decode $f)); $got += , $f } else { Send-Ctl $NAK }
    } elseif ($b -eq $EOT) { Say 'CH < EOT'; Send-Ctl $ACK; break }
    else { Say ("CH < stray {0}" -f (CtlName $b)) }
  }
  return , $got
}

# Listen for changer-initiated sessions for a while.
function Listen([int]$ms) {
  $deadline = (Get-Date).AddMilliseconds($ms)
  $all = @()
  while ((Get-Date) -lt $deadline) {
    $b = Read-Byte 200
    if ($b -lt 0) { continue }
    if ($b -eq $ENQ) { Say 'CH < ENQ'; $all += Receive-Session; $deadline = (Get-Date).AddMilliseconds([Math]::Max($ms, 1500)) }
    else { Say ("CH < stray {0}" -f (CtlName $b)) }
  }
  return , $all
}

# PC opens a session and sends one frame. If $expectReply, collect the changer's reply frames until EOT.
function Invoke-Session([int]$cmd, [byte[]]$data, [bool]$expectReply, [int]$replyTimeoutMs = 4000) {
  $script:sp.DiscardInBuffer()
  $acked = $false
  for ($try = 1; $try -le 4 -and -not $acked; $try++) {
    Send-Ctl $ENQ
    $b = Read-Byte 2000
    if ($b -eq $ACK) { Say 'CH < ACK'; $acked = $true }
    elseif ($b -eq $ENQ) { Say 'CH < ENQ (changer wants to talk first)'; [void](Receive-Session) }
    elseif ($b -lt 0) { Say '   (no answer to ENQ)' }
    else { Say ("CH < unexpected {0}" -f (CtlName $b)) }
  }
  if (-not $acked) { throw 'The changer never answered ENQ. Check: power on, null-modem cable, correct COM port.' }

  $frame = New-Frame $cmd $data
  $ok = $false
  for ($try = 1; $try -le 3 -and -not $ok; $try++) {
    Send-Bytes $frame ('frame cmd={0:X2}' -f $cmd)
    $b = Read-Byte 2000
    if ($b -eq $ACK) { Say 'CH < ACK'; $ok = $true }
    elseif ($b -eq $NAK) { Say 'CH < NAK (checksum rejected), resending' }
    elseif ($b -lt 0) { Say '   (no ACK for frame)' }
    else { Say ("CH < unexpected {0}" -f (CtlName $b)) }
  }
  if (-not $ok) { throw 'The changer did not accept the frame.' }

  $got = @()
  if (-not $expectReply) {
    Send-Ctl $EOT
    $b = Read-Byte 2000
    Say ("CH < {0}" -f $(if ($b -lt 0) { '(nothing)' } else { CtlName $b }))
    return , $got
  }
  while ($true) {
    $b = Read-Byte $replyTimeoutMs
    if ($b -lt 0) { Say '   (no more replies - timed out)'; break }
    if ($b -eq $STX) {
      $f = Read-FrameBody
      if ($null -eq $f) { break }
      if ($f.ok) { Send-Ctl $ACK; Say ('   = ' + (Decode $f)); $got += , $f } else { Send-Ctl $NAK }
      $replyTimeoutMs = [Math]::Max(3000, [Math]::Min($replyTimeoutMs, 5000))
    } elseif ($b -eq $EOT) { Say 'CH < EOT'; Send-Ctl $ACK; break }
    elseif ($b -eq $ENQ) { Say 'CH < ENQ'; Send-Ctl $ACK }
    else { Say ("CH < stray {0}" -f (CtlName $b)) }
  }
  return , $got
}

# PC opens a session and sends several frames (upload), then EOT.
function Send-Frames($frames) {
  $script:sp.DiscardInBuffer()
  $acked = $false
  for ($try = 1; $try -le 4 -and -not $acked; $try++) {
    Send-Ctl $ENQ
    $b = Read-Byte 2000
    if ($b -eq $ACK) { Say 'CH < ACK'; $acked = $true }
    elseif ($b -eq $ENQ) { Say 'CH < ENQ (changer wants to talk first)'; [void](Receive-Session) }
    else { Say ("   (ENQ answer: {0})" -f $(if ($b -lt 0) { 'none' } else { CtlName $b })) }
  }
  if (-not $acked) { throw 'The changer never answered ENQ for the upload.' }
  foreach ($fr in $frames) {
    $frame = New-Frame $fr.cmd $fr.data
    $ok = $false
    for ($try = 1; $try -le 3 -and -not $ok; $try++) {
      Send-Bytes $frame ('frame cmd={0:X2}' -f $fr.cmd)
      $b = Read-Byte 3000
      if ($b -eq $ACK) { Say 'CH < ACK'; $ok = $true }
      else { Say ("   (frame answer: {0})" -f $(if ($b -lt 0) { 'none' } else { CtlName $b })) }
    }
    if (-not $ok) { Send-Ctl $EOT; throw 'The changer rejected a text frame.' }
  }
  Send-Ctl $EOT
  $b = Read-Byte 3000
  Say ("CH < {0}" -f $(if ($b -lt 0) { '(nothing)' } else { CtlName $b }))
}

function To-Ascii([string]$s, [int]$max) {
  if (-not $s) { return '' }
  $n = $s.Normalize([Text.NormalizationForm]::FormD)
  $sb = New-Object Text.StringBuilder
  foreach ($ch in $n.ToCharArray()) {
    $cat = [Globalization.CharUnicodeInfo]::GetUnicodeCategory($ch)
    if ($cat -eq [Globalization.UnicodeCategory]::NonSpacingMark) { continue }
    $code = [int]$ch
    if ($code -eq 0x2018 -or $code -eq 0x2019) { [void]$sb.Append("'") }
    elseif ($code -eq 0x201C -or $code -eq 0x201D) { [void]$sb.Append('"') }
    elseif ($code -ge 0x2010 -and $code -le 0x2014) { [void]$sb.Append('-') }
    elseif ($code -ge 32 -and $code -lt 127) { [void]$sb.Append($ch) }
  }
  $t = $sb.ToString().Trim()
  if ($t.Length -gt $max) { $t = $t.Substring(0, $max).TrimEnd() }
  return $t
}

# Write disc title + track names the way NetNamer did.
function Write-Names([int]$s, [string]$title, [string[]]$tracks, [int]$genre = 0, [int]$maxLen = 25) {
  Say "Writing names for slot ${s}: '$title' + $($tracks.Count) track names"
  $d = [byte[]](@([byte]0x80, [byte]0x00) + (Slot-Bytes $s) + @([byte]0, [byte]0, [byte]$genre))
  $r = Invoke-Session 0x03 $d $true 6000
  $ready = $r | Where-Object { $_.cmd -eq 0x09 }
  if (-not $ready) { Say 'No ReadyForData reply - trying the upload anyway.' }
  Start-Sleep -Milliseconds 200
  $frames = @()
  $txt = To-Ascii $title $maxLen
  $frames += , @{ cmd = 0xFE; data = [byte[]]((Slot-Bytes $s) + @([byte]0, [byte]0, [byte]0, [byte]$genre, [byte]0) + [Text.Encoding]::ASCII.GetBytes($txt)) }
  for ($i = 0; $i -lt $tracks.Count; $i++) {
    $txt = To-Ascii $tracks[$i] $maxLen
    if (-not $txt) { $txt = "Track $($i+1)" }
    $frames += , @{ cmd = 0xFE; data = [byte[]]((Slot-Bytes $s) + @([byte]($i + 1), [byte]0, [byte]1, [byte]$genre, [byte]0) + [Text.Encoding]::ASCII.GetBytes($txt)) }
  }
  Send-Frames $frames
  [void](Listen 1500)
}

# MusicBrainz lookup from a TOC (entries = list of @(min,sec,frame), last = lead-out)
function Lookup-MusicBrainz($entries) {
  $offs = @($entries | ForEach-Object { ($_[0] * 60 + $_[1]) * 75 + $_[2] })
  $n = $entries.Count - 1
  $url = "https://musicbrainz.org/ws/2/discid/-?toc=1+$n+$($offs[$n])+$(($offs[0..($n-1)]) -join '+')&inc=artist-credits+recordings&fmt=json"
  Say "MusicBrainz: $url"
  Start-Sleep -Milliseconds 1100   # MusicBrainz asks for <= 1 request/second
  $ua = 'kenwood-pclink/0.1 ( prinler@gmail.com )'
  try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
  try { $res = Invoke-RestMethod -Uri $url -UserAgent $ua -TimeoutSec 20 } catch { Say "MusicBrainz error: $($_.Exception.Message)"; return $null }
  $best = $null; $bestScore = 1e9
  foreach ($rel in $res.releases) {
    foreach ($m in $rel.media) {
      if ($m.'track-count' -ne $n -or -not $m.tracks) { continue }
      $score = 0
      for ($i = 0; $i -lt $n; $i++) {
        $len = ($offs[$i + 1] - $offs[$i]) / 75.0
        if ($m.tracks[$i].length) { $score += [Math]::Abs($len - $m.tracks[$i].length / 1000.0) } else { $score += 5 }
      }
      if ($score -lt $bestScore) { $bestScore = $score; $best = @{ rel = $rel; medium = $m } }
    }
  }
  if (-not $best) { Say 'MusicBrainz: no matching release'; return $null }
  $artist = ($best.rel.'artist-credit' | ForEach-Object { $_.name + $_.joinphrase }) -join ''
  $tracks = @($best.medium.tracks | ForEach-Object { $_.title })
  Say ("MusicBrainz match: {0} - {1}  (avg diff {2:N1}s/track, id {3})" -f $artist, $best.rel.title, ($bestScore / $n), $best.rel.id)
  return @{ artist = $artist; album = $best.rel.title; tracks = $tracks; mbid = $best.rel.id; diff = $bestScore / $n }
}

function Get-Toc([int]$s) {
  $script:lastToc = $null
  [void](Data-Access 0x00 0x04 $s 0x00 30000)
  return $script:lastToc
}

function Slot-Bytes([int]$s) { @([byte]($s -band 0xFF), [byte](($s -shr 8) -band 0xFF)) }
# DataAccess: action, data_type, slot(2), 0x00, info_type, genre
function Data-Access([int]$action, [int]$type, [int]$s, [int]$infoType, [int]$timeout = 4000) {
  $d = [byte[]](@([byte]$action, [byte]$type) + (Slot-Bytes $s) + @([byte]0, [byte]$infoType, [byte]0))
  $r = Invoke-Session 0x03 $d $true $timeout
  $r += Listen 1500
  return , $r
}

# ---------------------------------------------------------------- main
if ($Command -eq 'ports') {
  $names = [System.IO.Ports.SerialPort]::GetPortNames()
  if (-not $names) { Write-Host 'No serial ports found. If you use a USB-serial adapter, check Device Manager > Ports (COM & LPT).' }
  else { Write-Host ("Serial ports: " + ($names -join ', ')) }
  try { Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match '\(COM\d+\)' } | ForEach-Object { Write-Host ('  ' + $_.Name) } } catch {}
  exit 0
}

if (-not $Port) {
  $names = @([System.IO.Ports.SerialPort]::GetPortNames())
  if ($names.Count -eq 1) { $Port = $names[0] } else { throw ("Pick a port with -Port. Found: " + ($names -join ', ')) }
}

Say "==== kenwood-pclink $Command on $Port (slot $Slot) ===="
$script:texts = @(); $script:lastToc = $null
$script:sp = New-Object System.IO.Ports.SerialPort $Port, 9600, ([System.IO.Ports.Parity]::None), 8, ([System.IO.Ports.StopBits]::Two)
$sp.Handshake = [System.IO.Ports.Handshake]::None
$sp.DtrEnable = $true
$sp.RtsEnable = $true
$sp.WriteTimeout = 2000
try {
  $sp.Open()
  Start-Sleep -Milliseconds 300

  if ($Command -ne 'monitor') {
    $hs = Invoke-Session 0x00 ([System.Text.Encoding]::ASCII.GetBytes("I'm PC")) $true 3000
    $hs += Listen 800
    $id = $hs | Where-Object { $_.cmd -eq 0 } | Select-Object -First 1
    if ($id) { Say ("Changer says: " + [System.Text.Encoding]::ASCII.GetString($id.data)) } else { Say 'No handshake reply frame (continuing anyway).' }
  }

  switch ($Command) {
    'hello' { }
    'titles' {
      [void](Data-Access 0x00 0x01 $Slot 0x00 8000)
      Say '---- disc titles ----'
      $script:texts | Where-Object { $_.type -eq 0 } | ForEach-Object { Say ('  slot {0,3}: {1}' -f $_.slot, $_.text) }
    }
    'names' {
      if ($Slot -lt 1) { throw 'names needs -Slot N' }
      [void](Data-Access 0x00 0x01 $Slot 0x01 8000)
      Say "---- slot $Slot names ----"
      $script:texts | ForEach-Object { Say ('  {0,2}: {1}' -f $_.index, $_.text) }
    }
    'info' {
      if ($Slot -lt 1) { throw 'info needs -Slot N' }
      [void](Data-Access 0x00 0x02 $Slot 0x00 6000)
    }
    'scan' {
      $found = @()
      for ($s = $From; $s -le $To; $s++) {
        $r = Data-Access 0x00 0x02 $s 0x00 6000
        $di = $r | Where-Object { $_.cmd -eq 0x04 } | Select-Object -First 1
        if ($di -and $di.data[3] -gt 0) { $found += ('slot {0,3}: {1} tracks' -f $s, $di.data[3]) }
      }
      Say '---- slots with discs ----'
      $found | ForEach-Object { Say "  $_" }
      if (-not $found) { Say '  (none reported a track count)' }
    }
    'toc' {
      if ($Slot -lt 1) { throw 'toc needs -Slot N' }
      Say 'Asking for the TOC - the changer may need to load the disc (up to ~25 s)...'
      [void](Data-Access 0x00 0x04 $Slot 0x00 30000)
      if ($script:lastToc -and $script:lastToc.entries.Count -ge 2) {
        $e = $script:lastToc.entries
        $offs = $e | ForEach-Object { ($_[0] * 60 + $_[1]) * 75 + $_[2] }
        $n = $e.Count - 1
        $lead = $offs[$n]
        $tracks = ($offs[0..($n - 1)] -join '+')
        $url = "https://musicbrainz.org/ws/2/discid/-?toc=1+$n+$lead+$tracks&fmt=json"
        Say "MusicBrainz lookup: $url"
      }
    }
    'play' {
      if ($Slot -lt 1) { throw 'play needs -Slot N' }
      [void](Invoke-Session 0x0B ([byte[]]((Slot-Bytes $Slot) + @([byte]$Track, [byte]1))) $false)
      [void](Listen 8000)
    }
    'pause' { [void](Invoke-Session 0x0A ([byte[]]@(0xA0, 0xCB)) $false); [void](Listen 3000) }
    'stop' { [void](Invoke-Session 0x0A ([byte[]]@(0xA0, 0xC9)) $false); [void](Listen 3000) }
    'next' { [void](Invoke-Session 0x0A ([byte[]]@(0xA0, 0xCF)) $false); [void](Listen 3000) }
    'prev' { [void](Invoke-Session 0x0A ([byte[]]@(0xA0, 0xCE)) $false); [void](Listen 3000) }
    'raw' {
      $bytes = [byte[]]($Hex -split '[\s,]+' | Where-Object { $_ } | ForEach-Object { [Convert]::ToByte($_, 16) })
      $cmdB = $bytes[0]; $dataB = if ($bytes.Length -gt 1) { [byte[]]$bytes[1..($bytes.Length - 1)] } else { [byte[]]@() }
      [void](Invoke-Session $cmdB $dataB $true 8000)
      [void](Listen 2000)
    }
    'catalog' {
      # For each slot: load the disc (TOC is only readable for the loaded disc) -> TOC -> MusicBrainz -> catalog.json.
      $cj = Join-Path $Here 'catalog.json'
      $cat = @{}
      if (Test-Path $cj) { (Get-Content $cj -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $cat[$_.Name] = $_.Value } }
      for ($s = $From; $s -le $To; $s++) {
        if ($cat.ContainsKey("$s") -and $cat["$s"].album) { Say "slot $s already identified, skipping"; continue }
        $r = Data-Access 0x00 0x02 $s 0x00 6000
        $di = $r | Where-Object { $_.cmd -eq 0x04 } | Select-Object -First 1
        if (-not $di) { Say "slot ${s}: no disc info"; continue }
        if ($di.data[3] -eq 0) { Say "slot ${s}: empty"; continue }
        Say "slot ${s}: loading disc..."
        [void](Invoke-Session 0x0B ([byte[]]((Slot-Bytes $s) + @([byte]1, [byte]1))) $false)
        $toc = $null
        for ($w = 0; $w -lt 14 -and -not $toc; $w++) {
          [void](Listen 1600)
          $t = Get-Toc $s
          if ($t -and $t.entries.Count -ge 2) { $toc = $t }
        }
        if (-not $toc) { Say "slot ${s}: no TOC after loading"; $cat["$s"] = @{ slot = $s; tracks_on_disc = $di.data[3] }; ($cat | ConvertTo-Json -Depth 6) | Set-Content -Path $cj -Encoding UTF8; continue }
        $mb = Lookup-MusicBrainz $toc.entries
        $entry = @{ slot = $s; tracks_on_disc = $toc.entries.Count - 1; toc = @($toc.entries | ForEach-Object { '{0}:{1:D2}' -f $_[0], $_[1] }) }
        if ($mb) { $entry.artist = $mb.artist; $entry.album = $mb.album; $entry.tracks = $mb.tracks; $entry.mbid = $mb.mbid; $entry.diff = $mb.diff }
        $cat["$s"] = $entry
        ($cat | ConvertTo-Json -Depth 6) | Set-Content -Path $cj -Encoding UTF8
        Say ("slot {0}: {1}" -f $s, $(if ($mb) { "$($mb.artist) - $($mb.album)" } else { "TOC read, no MusicBrainz match" }))
      }
      Say "Catalog saved to $cj"
    }
    'write' {
      # Write names for slots From..To from catalog.json
      $cat = Get-Content (Join-Path $Here 'catalog.json') -Raw | ConvertFrom-Json
      for ($s = $From; $s -le $To; $s++) {
        $e = $cat."$s"
        if (-not $e -or -not $e.album) { continue }
        $title = if ($TitleMode -eq 'album') { $e.album } else { "$($e.artist) - $($e.album)" }
        $tr = @($e.tracks)
        if ($tr.Count -gt $MaxTracks) { $tr = $tr[0..($MaxTracks - 1)] }
        Write-Names $s $title $tr 0 $MaxLen
      }
    }
    'writetest' {
      if ($Slot -lt 1) { throw 'writetest needs -Slot N' }
      Write-Names $Slot 'PC-LINK TEST' @('Track one test', 'Track two test') 0 25
      $script:texts = @()
      [void](Data-Access 0x00 0x01 $Slot 0x01 8000)
      $script:texts | ForEach-Object { Say ('  read back {0,2}: {1}' -f $_.index, $_.text) }
    }
    'monitor' {
      Say "Listening for $Seconds s - press buttons on the changer / open the door..."
      [void](Listen ($Seconds * 1000))
    }
  }
  Say '==== done ===='
}
catch { Say ("ERROR: " + $_.Exception.Message) ; exit 1 }
finally { if ($sp.IsOpen) { $sp.Close() } }
