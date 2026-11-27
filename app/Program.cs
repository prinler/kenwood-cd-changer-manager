// Kenwood CD Changer Manager - standalone Windows app for the Kenwood CD-425M / CD-4700M / CD-4260M / DPF-J6030
// 200-disc changers' PC-Link (RS-232C) feature. Reads the loaded discs, identifies them on
// MusicBrainz, and writes disc/track titles back so they scroll on the changer's display.
//
// Builds with the C# compiler built into Windows (.NET Framework 4.x) - no SDK, no install.
//   build.cmd   ->   KenwoodCdManager.exe   (double-click to run)
//
// Protocol credit: the JuKen project (sourceforge.net/projects/juken), GPLv2. This program is
// an independent clean-room reimplementation in C#. No telemetry, no network except MusicBrainz.
//
// C# 5 compatible on purpose (in-box Framework csc): no string interpolation / null-conditional.

using System;
using System.Collections.Generic;
using System.Drawing;
using System.Globalization;
using System.IO.Ports;
using System.Linq;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace KenwoodCdManager
{
    // ---------------------------------------------------------------- data types
    public class Toc
    {
        public int Slot;
        public int FirstTrack;
        public int LastTrack;
        public List<int[]> Entries = new List<int[]>(); // each {min,sec,frame}; last entry = lead-out

        public int[] Offsets()
        {
            // offsets in 1/75 s sectors
            var o = new int[Entries.Count];
            for (int i = 0; i < Entries.Count; i++)
                o[i] = (Entries[i][0] * 60 + Entries[i][1]) * 75 + Entries[i][2];
            return o;
        }
    }

    public class MbMatch
    {
        public string Artist = "";
        public string Album = "";
        public List<string> Tracks = new List<string>();
        public string Mbid = "";
        public double Diff;
    }

    public class SlotRecord
    {
        public int Slot;
        public int TrackCount;       // from DiscInfo; 0 = empty, 0x63/99 = present-unscanned
        public bool Present;
        public string Detected = ""; // "Artist - Album"
        public string Title = "";    // what will be written
        public List<string> TrackNames = new List<string>();
        public string Status = "";
        public string Mbid = "";
    }

    public class Frame
    {
        public int Cmd;
        public byte[] Data;
    }

    // ---------------------------------------------------------------- protocol
    public class KenwoodLink : IDisposable
    {
        const int STX = 0x02, EOT = 0x04, ENQ = 0x05, ACK = 0x06, NAK = 0x15;

        SerialPort _sp;
        readonly object _io = new object();
        Thread _listener;
        volatile bool _run;

        public event Action<string> Log;
        public event Action<int, int, string> NowPlaying;   // slot, track, state
        public event Action<bool> Door;                     // open
        public string Model = "";

        static readonly string[] Genres = new string[] {
            "Unassigned","Unknown","Adult Contemporary","Alternative Rock","Childrens","Classical",
            "Christian","Country","Dance","Easy Listening","Erotic","Folk","Gospel","Hip Hop","Jazz",
            "Latin","Musical","New Age","Opera","Operetta","Pop","Rap","Reggae","Rock","Rhythm & Blues",
            "Sound Effects","Soundtrack","Spoken Word","World Music" };

        static readonly Dictionary<int, string> States = new Dictionary<int, string>() {
            {0x40,"stopped"},{0x50,"stopping"},{0x60,"changing"},{0x70,"playing"},
            {0x80,"paused"},{0x90,"fast fwd"},{0xA0,"rewind"} };

        void L(string m) { var h = Log; if (h != null) h(m); }

        public void Open(string port)
        {
            _sp = new SerialPort(port, 9600, Parity.None, 8, StopBits.Two);
            _sp.Handshake = System.IO.Ports.Handshake.None;
            _sp.DtrEnable = true;
            _sp.RtsEnable = true;
            _sp.ReadTimeout = 80;
            _sp.WriteTimeout = 2000;
            _sp.Open();
            Thread.Sleep(250);
            _run = true;
            _listener = new Thread(ListenLoop);
            _listener.IsBackground = true;
            _listener.Start();
        }

        public void Dispose()
        {
            _run = false;
            try { if (_listener != null) _listener.Join(500); } catch { }
            lock (_io) { try { if (_sp != null && _sp.IsOpen) _sp.Close(); } catch { } }
        }

        // ---- low level
        int ReadByte(int ms)
        {
            _sp.ReadTimeout = ms;
            try { return _sp.ReadByte(); } catch { return -1; }
        }
        void Write(byte[] b) { _sp.Write(b, 0, b.Length); }
        void WriteCtl(int c) { Write(new byte[] { (byte)c }); }

        static int Checksum(int cmd, byte[] data)
        {
            int sum = cmd + (data.Length & 0xFF) + ((data.Length >> 8) & 0xFF);
            for (int i = 0; i < data.Length; i++) sum += data[i];
            return (~(sum - 1)) & 0xFF;
        }
        static byte[] BuildFrame(int cmd, byte[] data)
        {
            if (data == null) data = new byte[0];
            var f = new List<byte>();
            f.Add(STX); f.Add((byte)cmd);
            f.Add((byte)(data.Length & 0xFF)); f.Add((byte)((data.Length >> 8) & 0xFF));
            f.AddRange(data);
            f.Add((byte)Checksum(cmd, data));
            return f.ToArray();
        }
        static byte[] Slot2(int s) { return new byte[] { (byte)(s & 0xFF), (byte)((s >> 8) & 0xFF) }; }

        // Called right after an STX was read.
        Frame ReadFrameBody()
        {
            var hdr = new int[3];
            for (int i = 0; i < 3; i++) { hdr[i] = ReadByte(1500); if (hdr[i] < 0) return null; }
            int cmd = hdr[0]; int len = hdr[1] + 256 * hdr[2];
            if (len > 4096) return null;
            var data = new byte[len];
            for (int i = 0; i < len; i++) { int b = ReadByte(1500); if (b < 0) return null; data[i] = (byte)b; }
            int ck = ReadByte(1500);
            int want = Checksum(cmd, data);
            if (ck != want) return null;
            return new Frame() { Cmd = cmd, Data = data };
        }

        // Decode changer-pushed event frames and raise events.
        void HandleEvent(Frame f)
        {
            try
            {
                if (f.Cmd == 0x12) // InfoEvent: slot(2), track, program, genre, userfiles, param, mode, repeat
                {
                    int slot = f.Data[0] + 256 * f.Data[1];
                    int track = f.Data[2];
                    var h = NowPlaying; if (h != null) h(slot, track, "");
                }
                else if (f.Cmd == 0x13) // StateEvent
                {
                    string st; if (!States.TryGetValue(f.Data[0], out st)) st = f.Data[0].ToString("X2");
                    var h = NowPlaying; if (h != null) h(-1, -1, st);
                }
                else if (f.Cmd == 0x14) // DiscEvent: slot(2)
                {
                    int slot = f.Data[0] + 256 * f.Data[1];
                    var h = NowPlaying; if (h != null) h(slot, -1, null);
                }
                else if (f.Cmd == 0x15) // DoorEvent
                {
                    var h = Door; if (h != null) h(f.Data[0] != 0);
                }
            }
            catch { }
        }

        // Receive a changer-initiated session (we already consumed its ENQ).
        void ReceiveSession()
        {
            WriteCtl(ACK);
            while (true)
            {
                int b = ReadByte(2500);
                if (b < 0) break;
                if (b == STX) { var f = ReadFrameBody(); if (f == null) break; WriteCtl(ACK); HandleEvent(f); }
                else if (b == EOT) { WriteCtl(ACK); break; }
            }
        }

        // Background listener: when the line is idle, catch changer events (now-playing, door...).
        void ListenLoop()
        {
            while (_run)
            {
                try
                {
                    lock (_io)
                    {
                        int b = ReadByte(60);
                        if (b == ENQ) ReceiveSession();
                    }
                }
                catch { }
                Thread.Sleep(15);
            }
        }

        // PC-initiated session that may get reply frames (collected until EOT).
        List<Frame> Request(int cmd, byte[] data, int replyMs)
        {
            lock (_io)
            {
                var got = new List<Frame>();
                try { _sp.DiscardInBuffer(); } catch { }

                bool acked = false;
                for (int t = 0; t < 4 && !acked; t++)
                {
                    WriteCtl(ENQ);
                    int b = ReadByte(1500);
                    if (b == ACK) acked = true;
                    else if (b == ENQ) ReceiveSession(); // changer wanted to talk first
                }
                if (!acked) { L("No ACK to ENQ."); return got; }

                var frame = BuildFrame(cmd, data);
                bool ok = false;
                for (int t = 0; t < 3 && !ok; t++)
                {
                    Write(frame);
                    int b = ReadByte(1500);
                    if (b == ACK) ok = true;
                    else if (b == NAK) { /* resend */ }
                }
                if (!ok) { L("Frame not accepted."); return got; }

                if (replyMs <= 0) { WriteCtl(EOT); ReadByte(1200); return got; }

                while (true)
                {
                    int b = ReadByte(replyMs);
                    if (b < 0) break;
                    if (b == STX) { var f = ReadFrameBody(); if (f == null) break; WriteCtl(ACK); got.Add(f); if (f.Cmd >= 0x12 && f.Cmd <= 0x15) HandleEvent(f); }
                    else if (b == EOT) { WriteCtl(ACK); break; }
                    else if (b == ENQ) { WriteCtl(ACK); }
                    replyMs = Math.Min(replyMs, 4000);
                }
                return got;
            }
        }

        void Upload(List<byte[]> frames)
        {
            lock (_io)
            {
                try { _sp.DiscardInBuffer(); } catch { }
                bool acked = false;
                for (int t = 0; t < 4 && !acked; t++) { WriteCtl(ENQ); int b = ReadByte(1500); if (b == ACK) acked = true; else if (b == ENQ) ReceiveSession(); }
                if (!acked) throw new Exception("Changer did not answer ENQ for upload.");
                foreach (var fr in frames)
                {
                    bool ok = false;
                    for (int t = 0; t < 3 && !ok; t++) { Write(fr); int b = ReadByte(2500); if (b == ACK) ok = true; }
                    if (!ok) { WriteCtl(EOT); throw new Exception("Changer rejected a text frame."); }
                }
                WriteCtl(EOT); ReadByte(2000);
            }
        }

        // ---- high level
        public bool DoHandshake()
        {
            var r = Request(0x00, Encoding.ASCII.GetBytes("I'm PC"), 2500);
            var hs = r.FirstOrDefault(f => f.Cmd == 0x00);
            if (hs != null) { Model = Encoding.ASCII.GetString(hs.Data); return true; }
            return false;
        }

        // retrieve DiscInfo: returns track count (byte3); 0 = empty
        public int DiscInfo(int slot)
        {
            var data = new byte[] { 0x00, 0x02 }.Concat(Slot2(slot)).Concat(new byte[] { 0, 0, 0 }).ToArray();
            var r = Request(0x03, data, 4000);
            var di = r.FirstOrDefault(f => f.Cmd == 0x04);
            if (di == null || di.Data.Length < 4) return -1;
            return di.Data[3];
        }

        public void LoadDisc(int slot)
        {
            // ChangeDisc slot, track 1, play=1  (only way to make the changer read this disc's TOC)
            Request(0x0B, Slot2(slot).Concat(new byte[] { 1, 1 }).ToArray(), 0);
        }

        public Toc GetToc(int slot)
        {
            var data = new byte[] { 0x00, 0x04 }.Concat(Slot2(slot)).Concat(new byte[] { 0, 0, 0 }).ToArray();
            var r = Request(0x03, data, 30000);
            var tf = r.FirstOrDefault(f => f.Cmd == 0x06);
            if (tf == null) return null;
            var d = tf.Data;
            var toc = new Toc();
            toc.Slot = d[0] + 256 * d[1];
            toc.FirstTrack = d[4]; toc.LastTrack = d[5];
            for (int i = 6; i + 2 < d.Length + 1 && i + 2 < d.Length; i += 3)
                toc.Entries.Add(new int[] { Bcd(d[i]), Bcd(d[i + 1]), Bcd(d[i + 2]) });
            // include a trailing triple if exactly aligned
            int rem = (d.Length - 6);
            if (rem % 3 == 0)
            {
                toc.Entries.Clear();
                for (int i = 6; i + 2 < d.Length; i += 3)
                    toc.Entries.Add(new int[] { Bcd(d[i]), Bcd(d[i + 1]), Bcd(d[i + 2]) });
            }
            return toc.Entries.Count >= 2 ? toc : null;
        }

        static int Bcd(int b) { return ((b >> 4) * 10) + (b & 0x0F); }

        // read the disc title stored for every slot (info_type 0, slot 0 streams all)
        public Dictionary<int, string> ReadAllTitles()
        {
            var data = new byte[] { 0x00, 0x01, 0, 0, 0, 0x00, 0 };
            var r = Request(0x03, data, 8000);
            var dict = new Dictionary<int, string>();
            foreach (var f in r.Where(x => x.Cmd == 0xFE))
            {
                int slot = f.Data[0] + 256 * f.Data[1];
                int index = f.Data[2];
                if (index != 0) continue;
                dict[slot] = TextOf(f.Data, 7);
            }
            return dict;
        }

        public List<string> ReadTrackNames(int slot)
        {
            var data = new byte[] { 0x00, 0x01 }.Concat(Slot2(slot)).Concat(new byte[] { 0, 0x01, 0 }).ToArray();
            var r = Request(0x03, data, 8000);
            var list = new List<string>();
            foreach (var f in r.Where(x => x.Cmd == 0xFE).OrderBy(x => x.Data[2]))
                list.Add(TextOf(f.Data, 7));
            return list;
        }

        static string TextOf(byte[] d, int at)
        {
            if (d.Length <= at) return "";
            int len = d.Length - at;
            if (len == 1 && d[at] == 1) return ""; // "no name stored"
            var s = Encoding.GetEncoding(28591).GetString(d, at, len);
            return s.TrimEnd('\0').TrimEnd();
        }

        public void WriteNames(int slot, string title, List<string> tracks, int genre, int maxLen)
        {
            // 1) announce the write; changer replies ReadyForData then EOT
            var pre = new byte[] { 0x80, 0x00 }.Concat(Slot2(slot)).Concat(new byte[] { 0, 0, (byte)genre }).ToArray();
            Request(0x03, pre, 6000);
            Thread.Sleep(200);
            // 2) upload TextData frames: index 0 = disc title (info_type 0), 1..N = track names (info_type 1)
            var frames = new List<byte[]>();
            frames.Add(BuildFrame(0xFE, Slot2(slot).Concat(new byte[] { 0, 0, 0, (byte)genre, 0 }).Concat(Ascii(title, maxLen)).ToArray()));
            if (tracks != null)
            {
                for (int i = 0; i < tracks.Count; i++)
                {
                    var t = Ascii(tracks[i], maxLen);
                    if (t.Length == 0) t = Encoding.ASCII.GetBytes("Track " + (i + 1));
                    frames.Add(BuildFrame(0xFE, Slot2(slot).Concat(new byte[] { (byte)(i + 1), 0, 1, (byte)genre, 0 }).Concat(t).ToArray()));
                }
            }
            Upload(frames);
        }

        public void DoAction(int param, int cmd) { Request(0x0A, new byte[] { (byte)param, (byte)cmd }, 0); PumpBriefly(); }
        void PumpBriefly() { lock (_io) { var end = DateTime.Now.AddMilliseconds(800); while (DateTime.Now < end) { int b = ReadByte(120); if (b == ENQ) ReceiveSession(); } } }

        public static byte[] Ascii(string s, int max)
        {
            if (s == null) return new byte[0];
            var n = s.Normalize(NormalizationForm.FormD);
            var sb = new StringBuilder();
            foreach (char ch in n)
            {
                var cat = CharUnicodeInfo.GetUnicodeCategory(ch);
                if (cat == UnicodeCategory.NonSpacingMark) continue;
                int c = ch;
                if (c == 0x2018 || c == 0x2019) sb.Append('\'');
                else if (c == 0x201C || c == 0x201D) sb.Append('"');
                else if (c >= 0x2010 && c <= 0x2014) sb.Append('-');
                else if (c >= 32 && c < 127) sb.Append(ch);
            }
            var t = sb.ToString().Trim();
            if (t.Length > max) t = t.Substring(0, max).TrimEnd();
            return Encoding.ASCII.GetBytes(t);
        }

        public static string GenreName(int g) { return (g >= 0 && g < Genres.Length) ? Genres[g] : ("Genre " + g); }
    }

    // ---------------------------------------------------------------- MusicBrainz
    public static class MusicBrainz
    {
        public static string UserAgent = "KenwoodCdManager/1.0 ( https://github.com/ )";

        public static MbMatch Lookup(Toc toc)
        {
            var off = toc.Offsets();
            int n = toc.Entries.Count - 1;
            if (n < 1) return null;
            var sb = new StringBuilder();
            sb.Append("https://musicbrainz.org/ws/2/discid/-?toc=1+").Append(n).Append("+").Append(off[n]);
            for (int i = 0; i < n; i++) sb.Append("+").Append(off[i]);
            sb.Append("&inc=artist-credits+recordings&fmt=json");

            try
            {
                ServicePointManager.SecurityProtocol = SecurityProtocolType.Tls12 | (SecurityProtocolType)3072;
            }
            catch { }

            string json;
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(sb.ToString());
                req.UserAgent = UserAgent;
                req.Timeout = 20000;
                using (var resp = (HttpWebResponse)req.GetResponse())
                using (var sr = new System.IO.StreamReader(resp.GetResponseStream()))
                    json = sr.ReadToEnd();
            }
            catch { return null; }

            var ser = new JavaScriptSerializer();
            ser.MaxJsonLength = 40 * 1024 * 1024;
            Dictionary<string, object> root;
            try { root = (Dictionary<string, object>)ser.DeserializeObject(json); }
            catch { return null; }
            if (root == null || !root.ContainsKey("releases")) return null;
            var releases = root["releases"] as object[];
            if (releases == null) return null;

            MbMatch best = null; double bestScore = double.MaxValue;
            foreach (var relObj in releases)
            {
                var rel = relObj as Dictionary<string, object>;
                if (rel == null) continue;
                var media = rel.ContainsKey("media") ? rel["media"] as object[] : null;
                if (media == null) continue;
                foreach (var mObj in media)
                {
                    var m = mObj as Dictionary<string, object>;
                    if (m == null) continue;
                    int tc = IntOf(m, "track-count");
                    var tracks = m.ContainsKey("tracks") ? m["tracks"] as object[] : null;
                    if (tc != n || tracks == null) continue;
                    double score = 0;
                    for (int i = 0; i < n; i++)
                    {
                        double len = (off[i + 1] - off[i]) / 75.0;
                        var tr = tracks[i] as Dictionary<string, object>;
                        double ml = tr != null ? IntOf(tr, "length") / 1000.0 : 0;
                        score += ml > 0 ? Math.Abs(len - ml) : 5;
                    }
                    if (score < bestScore)
                    {
                        bestScore = score;
                        var mm = new MbMatch();
                        mm.Album = StrOf(rel, "title");
                        mm.Mbid = StrOf(rel, "id");
                        mm.Artist = ArtistCredit(rel);
                        mm.Diff = score / n;
                        foreach (var tObj in tracks)
                        {
                            var tr = tObj as Dictionary<string, object>;
                            mm.Tracks.Add(tr != null ? StrOf(tr, "title") : "");
                        }
                        best = mm;
                    }
                }
            }
            return best;
        }

        static string ArtistCredit(Dictionary<string, object> rel)
        {
            var ac = rel.ContainsKey("artist-credit") ? rel["artist-credit"] as object[] : null;
            if (ac == null) return "";
            var sb = new StringBuilder();
            foreach (var cObj in ac)
            {
                var c = cObj as Dictionary<string, object>;
                if (c == null) continue;
                sb.Append(StrOf(c, "name"));
                if (c.ContainsKey("joinphrase")) sb.Append(StrOf(c, "joinphrase"));
            }
            return sb.ToString();
        }

        static int IntOf(Dictionary<string, object> d, string k)
        {
            if (!d.ContainsKey(k) || d[k] == null) return 0;
            try { return Convert.ToInt32(d[k]); } catch { return 0; }
        }
        static string StrOf(Dictionary<string, object> d, string k)
        {
            if (!d.ContainsKey(k) || d[k] == null) return "";
            return Convert.ToString(d[k]);
        }
    }

    // ---------------------------------------------------------------- UI
    public class MainForm : Form
    {
        KenwoodLink _link;
        readonly SlotRecord[] _slots = new SlotRecord[201]; // 1..200
        Thread _worker;
        volatile bool _cancel;

        ComboBox cboPort; Button btnRefresh, btnConnect, btnScan, btnIdentify, btnWriteAll, btnWriteSel, btnSave, btnLoad;
        Button btnPlay, btnStopT, btnPrev, btnNext;
        CheckBox chkTracks; ComboBox cboTitleMode; NumericUpDown numFrom, numTo;
        Label lblModel, lblNow; DataGridView grid; TextBox txtLog; ProgressBar prog; Button btnCancel;

        public MainForm()
        {
            Text = "Kenwood CD Changer Manager";
            Width = 1000; Height = 720; StartPosition = FormStartPosition.CenterScreen;
            Font = new Font("Segoe UI", 9f);
            for (int i = 1; i <= 200; i++) _slots[i] = new SlotRecord() { Slot = i };
            BuildUi();
            RefreshPorts();
        }

        void BuildUi()
        {
            var top = new FlowLayoutPanel() { Dock = DockStyle.Top, Height = 40, Padding = new Padding(6, 6, 6, 0) };
            cboPort = new ComboBox() { DropDownStyle = ComboBoxStyle.DropDownList, Width = 90 };
            btnRefresh = new Button() { Text = "Refresh", Width = 64 };
            btnConnect = new Button() { Text = "Connect", Width = 80 };
            lblModel = new Label() { Text = "Not connected", AutoSize = true, Padding = new Padding(8, 6, 8, 0), ForeColor = Color.DimGray };
            lblNow = new Label() { Text = "", AutoSize = true, Padding = new Padding(16, 6, 8, 0), ForeColor = Color.SteelBlue };
            btnRefresh.Click += (s, e) => RefreshPorts();
            btnConnect.Click += (s, e) => ToggleConnect();
            top.Controls.AddRange(new Control[] { cboPort, btnRefresh, btnConnect, lblModel, lblNow });

            var bar = new FlowLayoutPanel() { Dock = DockStyle.Top, Height = 40, Padding = new Padding(6, 4, 6, 0) };
            btnScan = NewBtn("Scan discs", 90, () => Run(ScanWork));
            btnIdentify = NewBtn("Identify (MusicBrainz)", 150, () => Run(IdentifyWork));
            numFrom = new NumericUpDown() { Minimum = 1, Maximum = 200, Value = 1, Width = 55 };
            numTo = new NumericUpDown() { Minimum = 1, Maximum = 200, Value = 200, Width = 55 };
            cboTitleMode = new ComboBox() { DropDownStyle = ComboBoxStyle.DropDownList, Width = 130 };
            cboTitleMode.Items.AddRange(new object[] { "Title: Artist - Album", "Title: Album only", "Title: Artist only" });
            cboTitleMode.SelectedIndex = 0;
            cboTitleMode.SelectedIndexChanged += (s, e) => ReproposeTitles();
            chkTracks = new CheckBox() { Text = "Write track names", Checked = true, AutoSize = true, Padding = new Padding(4, 6, 4, 0) };
            btnWriteSel = NewBtn("Write selected", 100, () => Run(() => WriteWork(true)));
            btnWriteAll = NewBtn("Write all", 80, () => Run(() => WriteWork(false)));
            btnSave = NewBtn("Save CSV", 80, SaveCsv);
            btnLoad = NewBtn("Load CSV", 80, LoadCsv);
            bar.Controls.AddRange(new Control[] { new Label(){Text="Slots",AutoSize=true,Padding=new Padding(2,6,0,0)}, numFrom, new Label(){Text="to",AutoSize=true,Padding=new Padding(2,6,2,0)}, numTo,
                btnScan, btnIdentify, cboTitleMode, chkTracks, btnWriteSel, btnWriteAll, btnSave, btnLoad });

            var bar2 = new FlowLayoutPanel() { Dock = DockStyle.Top, Height = 38, Padding = new Padding(6, 2, 6, 0) };
            btnPrev = NewBtn("|< Prev", 70, () => Transport(0xA0, 0xCE));
            btnPlay = NewBtn("> Play/Pause", 100, () => Transport(0xA0, 0xCB));
            btnStopT = NewBtn("[] Stop", 70, () => Transport(0xA0, 0xC9));
            btnNext = NewBtn("Next >|", 70, () => Transport(0xA0, 0xCF));
            bar2.Controls.AddRange(new Control[] { new Label(){Text="Transport:",AutoSize=true,Padding=new Padding(2,6,4,0)}, btnPrev, btnPlay, btnStopT, btnNext });

            grid = new DataGridView() { Dock = DockStyle.Fill, AllowUserToAddRows = false, AllowUserToDeleteRows = false,
                RowHeadersVisible = false, SelectionMode = DataGridViewSelectionMode.FullRowSelect, AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.None };
            grid.Columns.Add(Col("slot", "Slot", 50, true));
            grid.Columns.Add(Col("tracks", "Trk", 45, true));
            grid.Columns.Add(Col("detected", "Detected (MusicBrainz)", 300, true));
            grid.Columns.Add(Col("title", "Title to write (editable)", 230, false));
            grid.Columns.Add(Col("status", "Status", 110, true));
            for (int i = 1; i <= 200; i++) { int r = grid.Rows.Add(i, "", "", "", ""); grid.Rows[r].Tag = i; }
            grid.CellEndEdit += (s, e) => { if (e.ColumnIndex == 3) { int slot = (int)grid.Rows[e.RowIndex].Cells[0].Value; _slots[slot].Title = Convert.ToString(grid.Rows[e.RowIndex].Cells[3].Value); } };

            var bottom = new Panel() { Dock = DockStyle.Bottom, Height = 150 };
            txtLog = new TextBox() { Dock = DockStyle.Fill, Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, BackColor = Color.White, Font = new Font("Consolas", 8.5f) };
            var pl = new Panel() { Dock = DockStyle.Bottom, Height = 26 };
            prog = new ProgressBar() { Dock = DockStyle.Fill };
            btnCancel = new Button() { Text = "Cancel", Dock = DockStyle.Right, Width = 80, Enabled = false };
            btnCancel.Click += (s, e) => { _cancel = true; Log("Cancel requested..."); };
            pl.Controls.Add(prog); pl.Controls.Add(btnCancel);
            bottom.Controls.Add(txtLog); bottom.Controls.Add(pl);

            Controls.Add(grid);
            Controls.Add(bar2);
            Controls.Add(bar);
            Controls.Add(top);
            Controls.Add(bottom);
            EnableOps(false);
        }

        Button NewBtn(string text, int w, Action click) { var b = new Button() { Text = text, Width = w }; b.Click += (s, e) => click(); return b; }
        DataGridViewColumn Col(string name, string head, int w, bool ro)
        {
            var c = new DataGridViewTextBoxColumn() { Name = name, HeaderText = head, Width = w, ReadOnly = ro };
            if (name == "slot" || name == "tracks") c.DefaultCellStyle.Alignment = DataGridViewContentAlignment.MiddleCenter;
            return c;
        }

        void RefreshPorts()
        {
            cboPort.Items.Clear();
            var names = SerialPort.GetPortNames().Distinct().OrderBy(n => n).ToArray();
            cboPort.Items.AddRange(names);
            if (names.Length > 0) cboPort.SelectedIndex = names.Length - 1;
        }

        void ToggleConnect()
        {
            if (_link == null)
            {
                if (cboPort.SelectedItem == null) { MessageBox.Show("Pick a COM port."); return; }
                try
                {
                    _link = new KenwoodLink();
                    _link.Log += Log;
                    _link.NowPlaying += OnNowPlaying;
                    _link.Door += (open) => Log(open ? "Door opened" : "Door closed");
                    _link.Open(Convert.ToString(cboPort.SelectedItem));
                    bool ok = _link.DoHandshake();
                    if (ok) { lblModel.Text = "Connected: " + _link.Model; lblModel.ForeColor = Color.Green; btnConnect.Text = "Disconnect"; EnableOps(true); Log("Connected. " + _link.Model); }
                    else { Log("No handshake reply. Check cable (null-modem) and that the changer is on."); lblModel.Text = "No reply - check wiring"; lblModel.ForeColor = Color.Firebrick; _link.Dispose(); _link = null; }
                }
                catch (Exception ex) { Log("Connect failed: " + ex.Message); if (_link != null) { _link.Dispose(); _link = null; } }
            }
            else
            {
                try { _link.Dispose(); } catch { }
                _link = null; lblModel.Text = "Not connected"; lblModel.ForeColor = Color.DimGray; btnConnect.Text = "Connect"; EnableOps(false); lblNow.Text = "";
            }
        }

        void OnNowPlaying(int slot, int track, string state)
        {
            BeginInvoke((Action)(() =>
            {
                string cur = lblNow.Text;
                if (state != null && state.Length > 0) lblNow.Text = "Now: " + (CurSlot > 0 ? ("slot " + CurSlot + "  ") : "") + state;
                if (slot > 0) { CurSlot = slot; HighlightSlot(slot); }
                if (slot > 0 || track > 0)
                    lblNow.Text = "Now: slot " + CurSlot + (track > 0 ? ("  track " + track) : "") + (CurState != null ? ("  " + CurState) : "");
                if (state != null && state.Length > 0) CurState = state;
            }));
        }
        int CurSlot; string CurState;

        void HighlightSlot(int slot)
        {
            foreach (DataGridViewRow row in grid.Rows)
            {
                bool on = (int)row.Cells[0].Value == slot;
                row.DefaultCellStyle.BackColor = on ? Color.FromArgb(220, 240, 255) : Color.White;
                if (on && (row.Index < grid.FirstDisplayedScrollingRowIndex || row.Index > grid.FirstDisplayedScrollingRowIndex + grid.DisplayedRowCount(false) - 1))
                    grid.FirstDisplayedScrollingRowIndex = Math.Max(0, row.Index - 3);
            }
        }

        void EnableOps(bool on)
        {
            foreach (var b in new Button[] { btnScan, btnIdentify, btnWriteAll, btnWriteSel, btnPlay, btnStopT, btnPrev, btnNext }) b.Enabled = on;
        }

        // ---- background work plumbing
        void Run(Action work)
        {
            if (_link == null) { MessageBox.Show("Connect first."); return; }
            if (_worker != null && _worker.IsAlive) { Log("A job is already running — wait for it, or press Cancel."); return; }
            _cancel = false; btnCancel.Enabled = true;
            _worker = new Thread(() =>
            {
                try { work(); }
                catch (Exception ex) { Log("ERROR: " + ex.Message); }
                finally { BeginInvoke((Action)(() => { btnCancel.Enabled = false; prog.Value = 0; })); }
            });
            _worker.IsBackground = true; _worker.Start();
        }

        void SetProg(int v, int max) { BeginInvoke((Action)(() => { prog.Maximum = max; prog.Value = Math.Min(v, max); })); }
        void SetCell(int slot, int col, string val) { BeginInvoke((Action)(() => { foreach (DataGridViewRow r in grid.Rows) if ((int)r.Cells[0].Value == slot) { r.Cells[col].Value = val; break; } })); }

        void ScanWork()
        {
            int from = 1, to = 200; Invoke((Action)(() => { from = (int)numFrom.Value; to = (int)numTo.Value; }));
            Log("Scanning slots " + from + "-" + to + " for discs...");
            int found = 0;
            for (int s = from; s <= to; s++)
            {
                if (_cancel) { Log("Scan cancelled."); return; }
                int tc = _link.DiscInfo(s);
                var rec = _slots[s];
                rec.TrackCount = tc; rec.Present = tc > 0;
                SetCell(s, 1, tc > 0 ? (tc == 0x63 ? "?" : tc.ToString()) : "");
                SetCell(s, 4, tc < 0 ? "no reply" : (tc == 0 ? "empty" : "disc present"));
                if (tc > 0) found++;
                SetProg(s - from + 1, to - from + 1);
            }
            Log("Scan done. Discs present: " + found);
        }

        void IdentifyWork()
        {
            int from = 1, to = 200, mode = 0; Invoke((Action)(() => { from = (int)numFrom.Value; to = (int)numTo.Value; mode = cboTitleMode.SelectedIndex; }));
            Log("Identifying slots " + from + "-" + to + " (loads each disc, then MusicBrainz)...");
            int matched = 0;
            for (int s = from; s <= to; s++)
            {
                if (_cancel) { Log("Identify cancelled."); return; }
                SetProg(s - from + 1, to - from + 1);
                int tc = _link.DiscInfo(s);
                _slots[s].TrackCount = tc; _slots[s].Present = tc > 0;
                SetCell(s, 1, tc > 0 ? (tc == 0x63 ? "?" : tc.ToString()) : "");
                if (tc <= 0) { SetCell(s, 4, tc == 0 ? "empty" : "no reply"); continue; }
                SetCell(s, 4, "loading...");
                _link.LoadDisc(s);
                Toc toc = null;
                for (int w = 0; w < 14 && toc == null; w++) { Thread.Sleep(1500); if (_cancel) return; toc = _link.GetToc(s); }
                if (toc == null) { SetCell(s, 4, "no TOC"); continue; }
                SetCell(s, 4, "looking up...");
                Thread.Sleep(1100); // MusicBrainz: <= 1 req/sec
                var mb = MusicBrainz.Lookup(toc);
                if (mb == null) { SetCell(s, 4, "not in MusicBrainz"); SetCell(s, 2, toc.Entries.Count - 1 + " tracks, no match"); continue; }
                var rec = _slots[s];
                rec.Detected = mb.Artist + " - " + mb.Album; rec.Mbid = mb.Mbid; rec.TrackNames = mb.Tracks;
                rec.Title = ProposeTitle(mb, mode);
                SetCell(s, 2, rec.Detected);
                SetCell(s, 3, rec.Title);
                SetCell(s, 4, "identified");
                matched++;
                Log(string.Format("slot {0}: {1}  ({2:0.0}s/trk)", s, rec.Detected, mb.Diff));
            }
            Log("Identify done. Matched: " + matched);
        }

        string ProposeTitle(MbMatch mb, int mode)
        {
            string t = mode == 1 ? mb.Album : mode == 2 ? mb.Artist : (mb.Artist + " - " + mb.Album);
            if (t.Length > 25) t = t.Substring(0, 25).TrimEnd();
            return t;
        }
        void ReproposeTitles()
        {
            for (int s = 1; s <= 200; s++)
            {
                var r = _slots[s];
                if (string.IsNullOrEmpty(r.Detected)) continue;
                int mode = cboTitleMode.SelectedIndex;
                string artist = r.Detected.Contains(" - ") ? r.Detected.Substring(0, r.Detected.IndexOf(" - ")) : r.Detected;
                string album = r.Detected.Contains(" - ") ? r.Detected.Substring(r.Detected.IndexOf(" - ") + 3) : r.Detected;
                string t = mode == 1 ? album : mode == 2 ? artist : r.Detected;
                if (t.Length > 25) t = t.Substring(0, 25).TrimEnd();
                r.Title = t; SetCell(s, 3, t);
            }
        }

        void WriteWork(bool selectedOnly)
        {
            var targets = new List<int>();
            if (selectedOnly)
                Invoke((Action)(() => { foreach (DataGridViewRow r in grid.SelectedRows) targets.Add((int)r.Cells[0].Value); targets.Sort(); }));
            else for (int s = 1; s <= 200; s++) if (!string.IsNullOrEmpty(_slots[s].Title)) targets.Add(s);

            targets = targets.Where(s => !string.IsNullOrEmpty(_slots[s].Title)).ToList();
            if (targets.Count == 0) { Log("Nothing to write (no titles set)."); return; }

            var confirm = (DialogResult)Invoke((Func<DialogResult>)(() =>
                MessageBox.Show(this, "Write names to " + targets.Count + " disc(s) on the changer?\nThis overwrites any existing names on those slots.",
                    "Confirm write", MessageBoxButtons.OKCancel, MessageBoxIcon.Question)));
            if (confirm != DialogResult.OK) { Log("Write cancelled."); return; }

            bool wtracks = (bool)Invoke((Func<bool>)(() => chkTracks.Checked));
            int done = 0;
            for (int i = 0; i < targets.Count; i++)
            {
                if (_cancel) { Log("Write cancelled."); return; }
                int s = targets[i];
                SetProg(i + 1, targets.Count);
                try
                {
                    _link.WriteNames(s, _slots[s].Title, wtracks ? _slots[s].TrackNames : null, 0, 25);
                    SetCell(s, 4, "written");
                    done++;
                    Log("slot " + s + ": wrote \"" + _slots[s].Title + "\"");
                }
                catch (Exception ex) { SetCell(s, 4, "write failed"); Log("slot " + s + " write failed: " + ex.Message); }
                Thread.Sleep(150);
            }
            Log("Write done. Discs named: " + done);
        }

        void Transport(int param, int cmd)
        {
            if (_link == null) return;
            try { _link.DoAction(param, cmd); } catch (Exception ex) { Log("transport: " + ex.Message); }
        }

        void SaveCsv()
        {
            using (var dlg = new SaveFileDialog() { Filter = "CSV|*.csv", FileName = "kenwood-catalog.csv" })
            {
                if (dlg.ShowDialog() != DialogResult.OK) return;
                var sb = new StringBuilder();
                sb.AppendLine("slot,tracks,detected,title,mbid");
                for (int s = 1; s <= 200; s++)
                {
                    var r = _slots[s];
                    if (!r.Present && string.IsNullOrEmpty(r.Detected) && string.IsNullOrEmpty(r.Title)) continue;
                    sb.AppendLine(string.Join(",", new string[] { s.ToString(), Csv(r.TrackCount.ToString()), Csv(r.Detected), Csv(r.Title), Csv(r.Mbid) }));
                }
                System.IO.File.WriteAllText(dlg.FileName, sb.ToString(), Encoding.UTF8);
                Log("Saved " + dlg.FileName);
            }
        }
        void LoadCsv()
        {
            using (var dlg = new OpenFileDialog() { Filter = "CSV|*.csv" })
            {
                if (dlg.ShowDialog() != DialogResult.OK) return;
                var lines = System.IO.File.ReadAllLines(dlg.FileName);
                for (int i = 1; i < lines.Length; i++)
                {
                    var p = ParseCsv(lines[i]);
                    if (p.Count < 4) continue;
                    int s; if (!int.TryParse(p[0], out s) || s < 1 || s > 200) continue;
                    _slots[s].Detected = p[2]; _slots[s].Title = p[3];
                    SetCell(s, 2, p[2]); SetCell(s, 3, p[3]);
                }
                Log("Loaded " + dlg.FileName);
            }
        }
        static string Csv(string v) { if (v == null) v = ""; if (v.Contains(",") || v.Contains("\"")) return "\"" + v.Replace("\"", "\"\"") + "\""; return v; }
        static List<string> ParseCsv(string line)
        {
            var o = new List<string>(); var sb = new StringBuilder(); bool q = false;
            for (int i = 0; i < line.Length; i++)
            {
                char c = line[i];
                if (q) { if (c == '"') { if (i + 1 < line.Length && line[i + 1] == '"') { sb.Append('"'); i++; } else q = false; } else sb.Append(c); }
                else { if (c == ',') { o.Add(sb.ToString()); sb.Clear(); } else if (c == '"') q = true; else sb.Append(c); }
            }
            o.Add(sb.ToString()); return o;
        }

        void Log(string m)
        {
            if (txtLog.InvokeRequired) { txtLog.BeginInvoke((Action)(() => Log(m))); return; }
            txtLog.AppendText(DateTime.Now.ToString("HH:mm:ss") + "  " + m + "\r\n");
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            try { if (_link != null) _link.Dispose(); } catch { }
            base.OnFormClosing(e);
        }
    }

    static class Program
    {
        [STAThread]
        static void Main()
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }
}
