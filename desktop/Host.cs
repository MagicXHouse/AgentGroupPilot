using System.Diagnostics;
using System.Text;
using System.Collections.Concurrent;
using System;
using System.Collections.Generic;
using System.Linq;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;
using Timer = System.Windows.Forms.Timer;

partial class Stage
{
    const string UiOrigin = "https://agp.localhost/";
    static readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = Int32.MaxValue };
    static string folder, profile, python, data;
    static Process engine;
    static BlockingCollection<string> requests = new BlockingCollection<string>();
    static void StartEngine()
    {
        var options = new ProcessStartInfo(python, "-B -X utf8 -m pilot \"" + data +
                                                       "\"") { UseShellExecute = false,
                                                                 CreateNoWindow = true,
                                                                 WorkingDirectory = Path.GetDirectoryName(folder),
                                                                 RedirectStandardInput = true,
                                                                 RedirectStandardOutput = true,
                                                                 StandardOutputEncoding = Encoding.UTF8 };
        engine = Process.Start(options);
        Task.Run(() =>
                 {
                     try
                     {
                         using (var writer = new StreamWriter(engine.StandardInput.BaseStream, new UTF8Encoding(false)))
                         {
                             writer.AutoFlush = true;
                             foreach (var line in requests.GetConsumingEnumerable())
                                 writer.WriteLine(line);
                         }
                     }
                     catch (IOException)
                     {
                     }
                 });
        Task.Run(() =>
                 {
                     try
                     {
                         string line;
                         while ((line = engine.StandardOutput.ReadLine()) != null)
                         {
                             if (closing)
                                 return;
                             var packet = line;
                             main.BeginInvoke(
                                 new Action(() =>
                                            {
                                                foreach (var p in panes.Values.Where(p => p.ready).ToArray())
                                                    p.web.CoreWebView2.PostWebMessageAsJson(packet);
                                            }));
                         }
                         if (!closing)
                             main.BeginInvoke(new Action(() =>
                                                         {
                                                             MessageBox.Show("协作服务已退出，请关闭应用后重新运行。",
                                                                             "AgentGroupPilot");
                                                             main.Close();
                                                         }));
                     }
                     catch (InvalidOperationException)
                     {
                     }
                 });
    }
    static CoreWebView2Environment env;
    static Dictionary<string, Pane> panes = new Dictionary<string, Pane>();
    static Pane main;
    static Timer update = new Timer { Interval = 140 };
    static volatile bool closing;
    static bool activeJobs;
    [StructLayout(LayoutKind.Sequential)]
    struct Rect
    {
        public int l, t, r, b;
        public Rectangle R
        {
            get {
                return Rectangle.FromLTRB(l, t, r, b);
            }
        }
    }
    [DllImport("user32.dll")]
    static extern bool SetProcessDpiAwarenessContext(IntPtr x);
    [DllImport("user32.dll")]
    static extern bool GetWindowRect(IntPtr h, out Rect r);
    [DllImport("user32.dll")]
    static extern bool SetWindowPos(IntPtr h, IntPtr z, int x, int y, int w, int t, uint flags);
    [DllImport("dwmapi.dll")]
    static extern int DwmGetWindowAttribute(IntPtr h, int k, out Rect r, int size);
    [DllImport("user32.dll")]
    static extern bool DestroyIcon(IntPtr handle);
    static Icon Badge(string id)
    {
        Color c = ColorTranslator.FromHtml(id == "qa"      ? "#2771d7"
                                           : id == "lean"  ? "#d4862c"
                                           : id == "dev"   ? "#089279"
                                           : id == "check" ? "#bd518f"
                                                           : "#5954df");
        using (var bmp = new Bitmap(32, 32))
        {
            using (var g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
                using (var brush = new SolidBrush(c)) g.FillEllipse(brush, 0, 0, 32, 32);
                using (var p = new Pen(Color.White, 2.3f))
                    g.DrawPolygon(p, new Point[] { new Point(16, 7), new Point(7, 23), new Point(25, 23) });
                foreach (var pt in new[] { new Point(16, 8), new Point(8, 22), new Point(24, 22) })
                    g.FillEllipse(Brushes.White, pt.X - 3, pt.Y - 3, 6, 6);
            }
            var h = bmp.GetHicon();
            var ic = (Icon)Icon.FromHandle(h).Clone();
            DestroyIcon(h);
            return ic;
        }
    }
    static Screen[] Screens
    {
        get {
            return Screen.AllScreens.OrderByDescending(m => m.Primary).ThenBy(m => m.Bounds.Left).ToArray();
        }
    }
    static void Dirty()
    {
        if (closing)
            return;
        update.Stop();
        update.Start();
    }
    public class Slot
    {
        public string id { get; set; }
        public int screen { get; set; }
        public double[] r { get; set; }
    }
    public class Cmd
    {
        public string op { get; set; }
        public string id { get; set; }
        public string caption { get; set; }
        public string contents { get; set; }
        public string[] paths { get; set; }
        public string folder { get; set; }
        public string token { get; set; }
        public bool busy { get; set; }
        public Slot[] slots { get; set; }
    }
    class Pane : Form
    {
        public string key;
        public WebView2 web = new WebView2();
        public bool ready;
        public Slot normal;

        public Pane(string k)
        {
            key = k;
            Text = k == "main" ? "AgentGroupPilot  ·  协作画布" : "AgentGroupPilot  ·  AI 窗口";
            Icon = Badge(k);
            StartPosition = FormStartPosition.Manual;
            AutoScaleMode = AutoScaleMode.None;
            BackColor = Color.FromArgb(247, 248, 252);
            var work = Screens[0].WorkingArea;
            var w = Math.Min(k == "main" ? 1460 : 800, work.Width - 24);
            var h = Math.Min(k == "main" ? 948 : 890, work.Height - 24);
            Bounds = new Rectangle(work.Left + (work.Width - w) / 2, work.Top + (work.Height - h) / 2, w, h);
            MinimumSize = new Size(k == "main" ? 690 : 398, 420);
            web.Dock = DockStyle.Fill;
            Controls.Add(web);
            FormClosing += (o, e) =>
            {
                if (this == main && activeJobs && e.CloseReason == CloseReason.UserClosing)
                    e.Cancel = MessageBox.Show(this, "还有成员正在工作。关闭画布会停止所有协作，确定退出吗？",
                                               "AgentGroupPilot", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                                               MessageBoxDefaultButton.Button2) != DialogResult.Yes;
            };
            FormClosed += (o, e) =>
            {
                panes.Remove(k);
                if (this == main)
                {
                    closing = true;
                    update.Stop();
                    foreach (var p in panes.Values.ToArray())
                        p.Close();
                }
                else
                    Dirty();
            };
            Move += (o, e) => Dirty();
            Resize += (o, e) => Dirty();
            Shown += async (o, e) =>
            {
                try
                {

                    await web.EnsureCoreWebView2Async(env);
                    if (IsDisposed)
                        return;
                    var core = web.CoreWebView2;
                    core.SetVirtualHostNameToFolderMapping("agp.localhost", folder,
                                                           CoreWebView2HostResourceAccessKind.DenyCors);
                    core.Settings.AreDevToolsEnabled = false;
                    core.Settings.AreBrowserAcceleratorKeysEnabled = false;
                    core.Settings.AreDefaultContextMenusEnabled = false;
                    core.Settings.IsZoomControlEnabled = false;
                    core.NewWindowRequested += (sender, a) => a.Handled = true;
                    core.NavigationStarting += (sender, a) => a.Cancel = !a.Uri.StartsWith(UiOrigin + ("desktop." +
                                                                                                       "html?"));
                    core.WebMessageReceived += (sender, a) =>
                    {
                        if (IsDisposed || !a.Source.StartsWith(UiOrigin))
                            return;
                        try
                        {
                            string raw = a.WebMessageAsJson;
                            var cmd = json.Deserialize<Cmd>(raw);
                            if (cmd.op == "pilot")
                            {
                                requests.Add("{\"window\":" + json.Serialize(key) + "," + raw.Substring(1));
                            }
                            else
                                HandleCmd(this, cmd);
                        }
                        catch (Exception err)
                        {
                            Fail(err);
                        }
                    };
                    core.Navigate(UiOrigin + "desktop.html?window=" + Uri.EscapeDataString(k));
                }
                catch (Exception err)
                {
                    if (!IsDisposed)
                        Fail(err);
                }
            };
        }
        public Rectangle Frame()
        {
            Rect rc;
            if (DwmGetWindowAttribute(Handle, 9, out rc, 16) == 0 && rc.r > rc.l)
                return rc.R;
            return Bounds;
        }
        public Slot Current()
        {
            if (WindowState == FormWindowState.Minimized && normal != null)
                return normal;
            var mon = Screen.FromHandle(Handle);
            var a = mon.WorkingArea;
            var v = Frame();
            var slot =
                new Slot { id = key, screen = Array.FindIndex(Screens, m => m.DeviceName == mon.DeviceName),
                           r = new[] { (v.Left - a.Left) / (double)a.Width, (v.Top - a.Top) / (double)a.Height,
                                       (v.Right - a.Left) / (double)a.Width, (v.Bottom - a.Top) / (double)a.Height } };
            if (WindowState != FormWindowState.Minimized)
                normal = slot;
            return slot;
        }
        public void Position(Slot slot)
        {
            if (IsDisposed || slot.r == null || slot.r.Length != 4)
                return;
            var screens = Screens;
            var area = screens[slot.screen >= 0 && slot.screen < screens.Length ? slot.screen : 0].WorkingArea;
            var e = slot.r;
            int x = (int)Math.Round(e[0] * area.Width), y = (int)Math.Round(e[1] * area.Height);
            int w = Math.Min(area.Width, Math.Max(MinimumSize.Width - 14, (int)Math.Round(e[2] * area.Width) - x));
            int h = Math.Min(area.Height, Math.Max(MinimumSize.Height - 7, (int)Math.Round(e[3] * area.Height) - y));
            x = area.X + Math.Max(0, Math.Min(area.Width - w, x));
            y = area.Y + Math.Max(0, Math.Min(area.Height - h, y));
            if (WindowState != FormWindowState.Normal)
                WindowState = FormWindowState.Normal;
            for (int pass = 0; pass < 2; pass++)
            {
                Rect o;
                GetWindowRect(Handle, out o);
                var a = o.R;
                var v = Frame();
                SetWindowPos(Handle, IntPtr.Zero, x + a.Left - v.Left, y + a.Top - v.Top, w + a.Width - v.Width,
                             h + a.Height - v.Height, 0x14);
            }
        }
    }
    static Pane Get(string id)
    {
        if (!panes.ContainsKey(id))
        {
            var p = new Pane(id);
            panes[id] = p;
            if (id != "main")
                p.Show();
        }
        return panes[id];
    }
    static void Bring(Pane w)
    {
        if (w.WindowState == FormWindowState.Minimized)
            w.WindowState = FormWindowState.Normal;
        w.BringToFront();
        w.Activate();
    }
    static void Announce()
    {
        if (closing)
            return;
        var info = json.Serialize(
            new { workflowFiles = true,
                  screens = Screens.Select((m, i) => new { index = i, device = m.DeviceName, w = m.WorkingArea.Width,
                                                           h = m.WorkingArea.Height }),
                  slots = panes.Values.Select(v => v.Current()).ToArray() });
        foreach (var p in panes.Values.Where(p => p.ready).ToArray())
            p.web.CoreWebView2.PostWebMessageAsJson(info);
    }
    static string ReferencePath(Cmd cmd, string path)
    {
        if (String.IsNullOrWhiteSpace(path) || path.IndexOfAny(Path.GetInvalidPathChars()) >= 0)
            return null;
        if (Path.IsPathRooted(path)) return path;
        if (String.IsNullOrEmpty(cmd.folder)) return null;
        return Path.Combine(cmd.folder, path);
    }
    static void PickDocuments(Pane src, Cmd cmd)
    {
        if (src.IsDisposed) return;
        var paths = (cmd.paths ?? new string[0]).Select(p => ReferencePath(cmd, p));
        var last = paths.LastOrDefault(p => Directory.Exists(p) || File.Exists(p));
        var initial = last == null ? cmd.folder :
                      Directory.Exists(last) && cmd.op == "documents" ? last : Path.GetDirectoryName(last);
        initial = Directory.Exists(initial) ? Path.GetFullPath(initial) : null;
        if (cmd.op == "documentFolders")
        {
            var folders = FolderPicker.Select(src.Handle, initial);
            if (folders.Length > 0 && !src.IsDisposed)
                src.web.CoreWebView2.PostWebMessageAsJson(json.Serialize(
                    new { kind = "documents", token = cmd.token, paths = folders }));
            return;
        }
        using (var picker = new OpenFileDialog())
        {
            picker.Title = "选择必读文件（按 Ctrl 或 Shift 可多选）";
            picker.Multiselect = true;
            picker.CheckFileExists = true;
            picker.RestoreDirectory = true;
            picker.Filter = "所有文件 (*.*)|*.*|常用文本文件|*.md;*.txt;*.rst;*.json;*.yaml;*.yml;*.csv;*.log";
            if (initial != null) picker.InitialDirectory = initial;
            if (picker.ShowDialog(src) == DialogResult.OK && !src.IsDisposed)
                src.web.CoreWebView2.PostWebMessageAsJson(json.Serialize(
                    new { kind = "documents", token = cmd.token, paths = picker.FileNames }));
        }
    }
    const int WorkflowFileLimit = 4 * 1024 * 1024;
    static readonly Encoding WorkflowEncoding = new UTF8Encoding(false, true);

    static string ReadWorkflowFile(string path)
    {
        using (var stream = File.OpenRead(path))
        {
            if (stream.Length > WorkflowFileLimit)
                throw new InvalidDataException("文件超过 4 MB，请单独导出团队模板。");
            using (var reader = new StreamReader(stream, WorkflowEncoding, false))
                return reader.ReadToEnd();
        }
    }

    static void WriteWorkflowFile(string path, string contents)
    {
        if (!String.Equals(Path.GetExtension(path), ".json", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("请保存为 .json 文件。");
        if (WorkflowEncoding.GetByteCount(contents) > WorkflowFileLimit)
            throw new InvalidDataException("文件超过 4 MB，请单独导出团队模板。");
        var temp = Path.Combine(Path.GetDirectoryName(path), Path.GetRandomFileName());
        using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write))
        {
            try
            {
                using (var writer = new StreamWriter(stream, WorkflowEncoding))
                    writer.Write(contents);
                if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            }
            finally { File.Delete(temp); }
        }
    }

    static void PickWorkflowFile(Pane src, Cmd cmd)
    {
        const string filter = "AgentGroupPilot 工作流或团队模板 (*.json)|*.json";
        string contents = null, error = null;
        try
        {
            if (cmd.op == "exportWorkflow")
            {
                var name = new string((cmd.caption ?? "").Take(64)
                    .Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c).ToArray());
                using (var save = new SaveFileDialog { Filter = filter, DefaultExt = "json", RestoreDirectory = true,
                           OverwritePrompt = true, FileName = "AgentGroupPilot-" + name + ".agp.json" })
                {
                    if (save.ShowDialog(src) != DialogResult.OK) return;
                    WriteWorkflowFile(save.FileName, cmd.contents);
                }
            }
            else
            {
                using (var open = new OpenFileDialog { Filter = filter, RestoreDirectory = true })
                {
                    if (open.ShowDialog(src) != DialogResult.OK) return;
                    contents = ReadWorkflowFile(open.FileName);
                }
            }
        }
        catch (DecoderFallbackException) { error = "请选择 UTF-8 编码的工作流或模板文件。"; }
        catch (Exception err) { error = err.Message; }
        if (!src.IsDisposed && !closing)
            src.web.CoreWebView2.PostWebMessageAsJson(json.Serialize(
                new { kind = "workflowFile", op = cmd.op, contents, error }));
    }

    static void HandleCmd(Pane src, Cmd cmd)
    {
        switch (cmd.op)
        {
        case "activity":
            if (src == main)
                activeJobs = cmd.busy;
            break;
        case "folder":
            using (var picker = new FolderBrowserDialog())
            {
                if (picker.ShowDialog(src) == DialogResult.OK)
                    src.web.CoreWebView2.PostWebMessageAsJson(
                        json.Serialize(new { kind = "folder", path = picker.SelectedPath }));
            }
            break;
        case "describeDocs":
            var folders = (cmd.paths ?? new string[0]).Where(p => Directory.Exists(ReferencePath(cmd, p))).ToArray();
            src.web.CoreWebView2.PostWebMessageAsJson(json.Serialize(
                new { kind = "docTypes", token = cmd.token, folders = folders }));
            break;
        case "documents":
        case "documentFolders":
            // Start the modal dialog after WebView2's message callback returns.
            src.BeginInvoke(new Action(() =>
            {
                try { PickDocuments(src, cmd); }
                catch (Exception err) { Fail(err); }
            }));
            break;
        case "importWorkflow":
        case "exportWorkflow":
            if (src == main)
                src.BeginInvoke(new Action(() => PickWorkflowFile(src, cmd)));
            break;
        case "caption":
            src.Text = cmd.caption + "  ·  AgentGroupPilot";
            break;
        case "ready":
            src.ready = true;
            Announce();
            break;
        case "close":
            if (cmd.id != "main" && panes.ContainsKey(cmd.id))
                panes[cmd.id].Close();
            break;
        case "focus":
            Bring(Get(cmd.id));
            break;
        case "layout":
        case "place":
            if (cmd.slots == null)
                return;
            if (cmd.op == "layout" && src == main)
            {
                foreach (var p in panes.Values.ToArray())
                    if (p != main && !cmd.slots.Any(slot => slot.id == p.key))
                        p.Close();
            }
            foreach (var r in cmd.slots)
            {
                Pane p = Get(r.id);
                p.Position(r);
                p.BringToFront();
            }
            if (cmd.id != null && panes.ContainsKey(cmd.id))
                Bring(panes[cmd.id]);
            Dirty();
            break;
        }
    }
    static void Fail(Exception ex)
    {

        MessageBox.Show(ex.Message, "AgentGroupPilot");
    }
    [STAThread]
    static void Main(string[] args)
    {
        folder = Path.Combine(args[0], "web");
        data = args[1];
        python = args[2];
        profile = Path.Combine(data, "WebView2");
        Directory.CreateDirectory(profile);
        SetProcessDpiAwarenessContext(new IntPtr(-4));
        Application.EnableVisualStyles();
        // In a repeated launch show the existing canvas, not a second copy.
        bool fresh;
        using (var single =
                   new Mutex(true, @"Local\AgentGroupPilot" + data.ToLowerInvariant().GetHashCode(), out fresh))
        {
            if (!fresh)
            {
                File.WriteAllText(Path.Combine(profile, "activate"), "1");
                return;
            }
            var active = new Timer { Interval = 750 };
            active.Tick += (o, e) =>
            {
                var f = Path.Combine(profile, "activate");
                if (main != null && File.Exists(f))
                {
                    File.Delete(f);
                    Bring(main);
                }
            };
            update.Tick += (o, e) =>
            {
                update.Stop();
                Announce();
            };
            var start = new Timer { Interval = 25 };
            start.Tick += async (o, e) =>
            {
                start.Stop();
                try
                {
                    env = await CoreWebView2Environment.CreateAsync(null, profile);
                    main = Get("main");
                    main.FormClosed += (x, y) => Application.ExitThread();
                    main.Show();
                    StartEngine();
                    active.Start();
                }
                catch (Exception ex)
                {
                    Fail(ex);
                    Application.ExitThread();
                }
            };
            start.Start();
            Application.Run();
            requests.CompleteAdding();
            if (engine != null)
                engine.WaitForExit(10000);
        }
    }
}
