// The installer of Trùm Cuối, and the program that takes it off the PC again.
//
// TrumCuoi-Setup.exe is this program with the packed files behind it (make.py puts it together). A copy without files lies as
// GoCaiDat.exe next to the installed app and removes it. Windows 10 and 11 have all that it needs (.NET Framework 4, cabinet.dll).
// Everything goes into the user's own folders and settings, so Windows never asks for administrator rights.
//
// /S        without a window; the exit code is 0 if all went well
// /D=path   another folder
// /noicon   nothing on the desktop

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Cài đặt Trùm Cuối")]
[assembly: AssemblyProduct("Trùm Cuối")]
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)] // not from the folder that it was downloaded into
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.6.2")] // else it refuses every path of more than 259 letters

/// <summary>What can go wrong in a way that the user can do something about. The message is for them.</summary>
sealed class Trouble : Exception
{
    public Trouble(string message) : base(message) { }
}

// ===== The files behind this program =====

sealed class Pack
{
    public sealed class Item
    {
        public string Path, Hash;
        public long Size;
        public Version Version;
    }

    struct Piece
    {
        public Item Item;
        public int Length;
    }

    sealed class Block
    {
        public long At;
        public int Packed, Plain;
        public readonly List<Piece> Pieces = new List<Piece>(); // one after the other they fill the block
    }

    sealed class Target : IDisposable
    {
        public readonly FileStream File;
        public readonly SHA256 Hash = new SHA256Cng();
        public Target(string path)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            File = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 16);
        }
        public void Dispose() { File.Dispose(); Hash.Dispose(); }
    }

    const string Sign = "TRUMCUOI";
    public readonly List<Item> Items = new List<Item>();
    public long Own; // how long this program is without them
    readonly List<Block> blocks = new List<Block>();
    readonly string source;

    Pack(string source) { this.source = source; }

    /// <summary>null: no files lie behind this program, or the file is not whole.</summary>
    public static Pack Open(string source)
    {
        using (FileStream file = File.OpenRead(source))
        {
            byte[] end = new byte[24];
            file.Seek(-end.Length, SeekOrigin.End);
            file.Read(end, 0, end.Length);
            if (Encoding.ASCII.GetString(end, 16, 8) != Sign) return null;
            Pack pack = new Pack(source) { Own = BitConverter.ToInt64(end, 0) };
            byte[] list = new byte[BitConverter.ToInt64(end, 8)];
            file.Seek(-end.Length - list.Length, SeekOrigin.End);
            file.Read(list, 0, list.Length);
            long at = pack.Own;
            foreach (string line in Encoding.UTF8.GetString(list).Split('\n'))
            {
                string[] part = line.Split('\t');
                if (part[0] == "file")
                    pack.Items.Add(new Item { Path = part[1], Size = long.Parse(part[2]), Hash = part[3], Version = part[4] == "" ? null : new Version(part[4]) });
                else if (part[0] == "block")
                {
                    pack.blocks.Add(new Block { At = at, Packed = int.Parse(part[1]), Plain = int.Parse(part[2]) });
                    at += pack.blocks.Last().Packed;
                }
                else if (part[0] == "piece")
                    pack.blocks.Last().Pieces.Add(new Piece { Item = pack.Items[int.Parse(part[1])], Length = int.Parse(part[2]) });
            }
            return pack;
        }
    }

    public void Unpack(string folder, HashSet<Item> wanted, Action<long> written, CancellationToken stop)
    {
        List<Block> todo = blocks.Where(b => b.Pieces.Any(p => wanted.Contains(p.Item))).ToList();
        Dictionary<Item, Target> targets = new Dictionary<Item, Target>(); // the files that are being written
        try
        {
            foreach (Item item in wanted) if (item.Size == 0) new Target(Path.Combine(folder, item.Path)).Dispose();
            Task<byte[]> next = todo.Count > 0 ? Task.Run(() => Load(todo[0])) : null;
            for (int i = 0; i < todo.Count; i++)
            {
                byte[] plain = next.GetAwaiter().GetResult();
                Block coming = i + 1 < todo.Count ? todo[i + 1] : null;
                if (coming != null) next = Task.Run(() => Load(coming)); // while this one is being written
                int at = 0;
                foreach (Piece piece in todo[i].Pieces)
                {
                    stop.ThrowIfCancellationRequested();
                    if (wanted.Contains(piece.Item))
                    {
                        Target target;
                        if (!targets.TryGetValue(piece.Item, out target)) targets[piece.Item] = target = new Target(Path.Combine(folder, piece.Item.Path));
                        target.File.Write(plain, at, piece.Length);
                        target.Hash.TransformBlock(plain, at, piece.Length, null, 0);
                        written(piece.Length);
                        if (target.File.Position == piece.Item.Size)
                        {
                            target.Hash.TransformFinalBlock(new byte[0], 0, 0);
                            if (Text.Hex(target.Hash.Hash) != piece.Item.Hash) throw new Trouble(Text.Damaged);
                            targets.Remove(piece.Item);
                            target.Dispose();
                        }
                    }
                    at += piece.Length;
                }
            }
            if (targets.Count > 0) throw new Trouble(Text.Damaged);
        }
        finally
        {
            foreach (Target target in targets.Values) target.Dispose();
        }
    }

    byte[] Load(Block block)
    {
        byte[] packed = new byte[block.Packed];
        using (FileStream file = File.OpenRead(source))
        {
            file.Seek(block.At, SeekOrigin.Begin);
            file.Read(packed, 0, packed.Length);
        }
        if (block.Packed == block.Plain) return packed; // had been packed before, more cannot be done with it
        byte[] plain = new byte[block.Plain];
        IntPtr tool, length;
        if (!CreateDecompressor(5, IntPtr.Zero, out tool)) throw new Trouble("Windows trên máy này không mở được gói cài đặt.");
        try
        {
            if (!Decompress(tool, packed, (IntPtr)packed.Length, plain, (IntPtr)plain.Length, out length) || (int)length != plain.Length) throw new Trouble(Text.Damaged);
        }
        finally { CloseDecompressor(tool); }
        return plain;
    }

    [DllImport("cabinet.dll")] static extern bool CreateDecompressor(uint kind, IntPtr memory, out IntPtr tool); // 5 = LZMS
    [DllImport("cabinet.dll")] static extern bool Decompress(IntPtr tool, byte[] packed, IntPtr size, byte[] plain, IntPtr room, out IntPtr length);
    [DllImport("cabinet.dll")] static extern bool CloseDecompressor(IntPtr tool);
}

static class Text
{
    public const string Damaged = "File cài đặt này không trọn vẹn, có thể do tải chưa hết. Tải lại rồi mở nhé.";

    public static string Hex(byte[] bytes) { return BitConverter.ToString(bytes).Replace("-", "").ToLowerInvariant(); }

    /// <summary>What went wrong, in words for the user.</summary>
    public static string Of(Exception problem)
    {
        if (problem is Trouble) return problem.Message;
        if ((problem.HResult & 0xFFFF) == 112) return "Ổ đĩa đã đầy. Dọn bớt rồi thử lại nhé.";
        if (problem is UnauthorizedAccessException) return "Không ghi được vào thư mục này. Chọn chỗ khác, hoặc bấm chuột phải vào file cài đặt rồi chọn Run as administrator nhé.";
        return "Có lỗi: " + problem.Message;
    }
}

// ===== What is done to the PC =====

static class Job
{
    public const string App = "TrumCuoi.exe", Remover = "GoCaiDat.exe", Python = @"bin\python";
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\TrumCuoi"; // core/self_update.py knows it, too
    static readonly string[] Settings = { "config.json", "danh_sach_tai.json" };
    public static readonly string Me = Assembly.GetExecutingAssembly().Location; // Application.ExecutablePath gets lost in a folder like "Tr%C3%B9m"

    static string LinkIn(Environment.SpecialFolder place) { return Path.Combine(Environment.GetFolderPath(place, Environment.SpecialFolderOption.Create), "Trùm Cuối.lnk"); }
    static string Desktop { get { return LinkIn(Environment.SpecialFolder.DesktopDirectory); } }
    static string StartMenu { get { return LinkIn(Environment.SpecialFolder.Programs); } }
    public static bool OnDesktop { get { return File.Exists(Desktop); } }

    /// <summary>Where the app is installed now, else null.</summary>
    public static string Installed()
    {
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(Key))
        {
            string folder = key == null ? null : key.GetValue("InstallLocation") as string;
            return folder != null && Directory.Exists(folder) ? folder : null; // also if the program itself is missing: a virus scanner may have taken it
        }
    }

    public static string UsualFolder { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Programs\TrumCuoi"); } }

    /// <summary>4.1 of the program itself, null if there is none.</summary>
    public static Version VersionOf(string program)
    {
        if (!File.Exists(program)) return null;
        FileVersionInfo about = FileVersionInfo.GetVersionInfo(program);
        return new Version(about.FileMajorPart, about.FileMinorPart, about.FileBuildPart, about.FilePrivatePart);
    }

    /// <summary>4.1, or 4.1.1</summary>
    public static string Short(Version version) { return version.ToString(version.Build > 0 ? 3 : 2); }

    static List<Process> Open() // not that of somebody else who is logged on, too
    {
        Process self = Process.GetCurrentProcess();
        return Process.GetProcessesByName("TrumCuoi").Where(app => app.SessionId == self.SessionId && app.Id != self.Id).ToList();
    }
    public static bool IsOpen { get { return Open().Count > 0; } }

    /// <summary>Close the app like a press on its X does: it stops its work and saves what it has to save.</summary>
    static void CloseApp()
    {
        for (int i = 0; IsOpen; i++)
        {
            if (i % 20 == 0) foreach (Process app in Open()) if (app.MainWindowHandle != IntPtr.Zero) app.CloseMainWindow();
            if (i == 120) throw new Trouble("Trùm Cuối đang mở và chưa đóng lại được. Bạn đóng app rồi bấm Thử lại nhé.");
            Thread.Sleep(250);
        }
    }

    public static void Install(Pack pack, string folder, bool icon, Action<double> tell, CancellationToken stop)
    {
        if (File.Exists(Path.Combine(folder, "TrumCuoi.spec"))) throw new Trouble("Trong thư mục này là mã nguồn của Trùm Cuối. Chọn chỗ khác nhé.");
        bool made = !Directory.Exists(folder);
        string box = Path.Combine(folder, "_cai"); // everything is unpacked here first: what is there now stays whole until the end
        try
        {
            CloseApp();
            if (Directory.Exists(box)) Patiently(() => Directory.Delete(box, true)); // from an installation that was cut off
            Directory.CreateDirectory(box);
            HashSet<Pack.Item> wanted = new HashSet<Pack.Item>(pack.Items.Where(item => !IsThere(item, folder)));
            if (wanted.Any(IsPython)) wanted.UnionWith(pack.Items.Where(IsPython)); // that folder is replaced as a whole: no file of an older one may stay in it
            long all = wanted.Sum(item => item.Size), done = 0, free, total, whole;
            if (GetDiskFreeSpaceEx(box, out free, out total, out whole) && free < all + (50L << 20)) throw new Trouble(string.Format("Ổ đĩa này không đủ chỗ, cần {0} MB trống. Dọn bớt hoặc chọn ổ khác nhé.", (all >> 20) + 50));
            if (wanted.Count > 0) pack.Unpack(box, wanted, length => { done += length; tell((double)done / all); }, stop);
            string remover = Path.Combine(box, Remover);
            using (FileStream own = File.OpenRead(Me), copy = File.Create(remover))
            {
                byte[] bytes = new byte[pack.Own];
                own.Read(bytes, 0, bytes.Length);
                copy.Write(bytes, 0, bytes.Length);
            }
            stop.ThrowIfCancellationRequested();

            CloseApp(); // somebody may have opened it again meanwhile
            foreach (Pack.Item item in wanted) if (!IsPython(item)) Put(Path.Combine(box, item.Path), Path.Combine(folder, item.Path));
            if (wanted.Any(IsPython)) PutPython(box, Path.Combine(folder, Python));
            Put(remover, Path.Combine(folder, Remover));

            string beside = Path.GetDirectoryName(Me), settings = Path.Combine(beside, Settings[0]); // the app was used without an installation up to now: its settings come along
            if (File.Exists(Path.Combine(beside, App)) && !File.Exists(Path.Combine(folder, Settings[0])) && File.Exists(settings) && Regex.IsMatch(File.ReadAllText(settings), @"""youtube""\s*:\s*\{")) // ours, not another program's
                foreach (string name in Settings) if (File.Exists(Path.Combine(beside, name))) File.Copy(Path.Combine(beside, name), Path.Combine(folder, name), true);
            TellWindows(folder, pack);
            Link(StartMenu, folder);
            if (icon) Link(Desktop, folder);
        }
        finally
        {
            Try(() => Directory.Delete(box, true));
            if (made) Try(() => Directory.Delete(folder)); // only if nothing has come into it
        }
    }

    /// <summary>The same file lies there already, or one that has renewed itself since: the app and its downloader do that.</summary>
    static bool IsThere(Pack.Item item, string folder)
    {
        string path = Path.Combine(folder, item.Path);
        if (!File.Exists(path)) return false;
        if (item.Version != null && VersionOf(path) > item.Version) return true;
        if (new FileInfo(path).Length != item.Size) return false;
        using (FileStream file = File.OpenRead(path))
        using (SHA256 hash = new SHA256Cng()) return Text.Hex(hash.ComputeHash(file)) == item.Hash;
    }

    static bool IsPython(Pack.Item item) { return item.Path.StartsWith(Python); }

    /// <summary>Put a file into its place. An old one goes only in the moment in which the new one is there, else it stays.</summary>
    static void Put(string from, string to)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(to));
        try
        {
            Patiently(() =>
            {
                if (!File.Exists(to)) { File.Move(from, to); return; }
                File.SetAttributes(to, FileAttributes.Normal);
                File.Replace(from, to, from + ".cu");
            });
        }
        catch (Exception problem)
        {
            if (!(problem is IOException || problem is UnauthorizedAccessException)) throw;
            throw new Trouble(!File.Exists(from) ? Taken(to) : Busy(to));
        }
    }

    static void PutPython(string box, string to)
    {
        string old = Path.Combine(box, "python_cu");
        if (Directory.Exists(to)) // as a whole: if one file in it is in use, nothing happens to the others
            try { Patiently(() => Directory.Move(to, old)); }
            catch (Exception) { throw new Trouble(Busy(to)); }
        Directory.CreateDirectory(Path.GetDirectoryName(to));
        try { Patiently(() => Directory.Move(Path.Combine(box, Python), to)); }
        catch (Exception)
        {
            if (Directory.Exists(old)) Try(() => Directory.Move(old, to));
            throw;
        }
    }

    static string Taken(string path) { return "Phần mềm diệt virus đã chặn " + Path.GetFileName(path) + ". Cho phép nó rồi bấm Thử lại nhé."; }

    static string Busy(string path)
    {
        try { File.Create(Path.Combine(Path.GetDirectoryName(path), "_thu"), 1, FileOptions.DeleteOnClose).Dispose(); }
        catch (UnauthorizedAccessException) { return "Thư mục này cần quyền quản trị. Bấm chuột phải vào " + Path.GetFileName(Me) + " rồi chọn Run as administrator nhé."; }
        return Path.GetFileName(path) + " đang được phần mềm khác dùng. Đóng phần mềm đó, hoặc khởi động lại máy, rồi bấm Thử lại nhé.";
    }

    /// <summary>What has just ended, or a virus scanner, can hold a file a moment longer.</summary>
    static void Patiently(Action work)
    {
        for (int i = 0; ; i++)
        {
            try { work(); return; }
            catch (Exception problem)
            {
                if (i == 40 || !(problem is IOException || problem is UnauthorizedAccessException)) throw;
                Thread.Sleep(250);
            }
        }
    }

    static void TellWindows(string folder, Pack pack)
    {
        Version there = VersionOf(Path.Combine(folder, App));
        if (there == null) throw new Trouble(Taken(App));
        using (RegistryKey key = Registry.CurrentUser.CreateSubKey(Key))
        {
            string remover = "\"" + Path.Combine(folder, Remover) + "\"";
            key.SetValue("DisplayName", "Trùm Cuối");
            key.SetValue("DisplayVersion", Short(there));
            key.SetValue("DisplayIcon", Path.Combine(folder, App));
            key.SetValue("InstallLocation", folder);
            key.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
            key.SetValue("UninstallString", remover);
            key.SetValue("QuietUninstallString", remover + " /S");
            key.SetValue("EstimatedSize", (int)(pack.Items.Sum(item => item.Size) >> 10), RegistryValueKind.DWord);
            key.SetValue("NoModify", 1, RegistryValueKind.DWord);
            key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
        }
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero); // so that the icons show up at once
    }

    public static void Remove(string folder, bool settingsToo)
    {
        CloseApp();
        foreach (string link in new[] { Desktop, StartMenu }) if (PointsInto(link, folder)) Try(() => File.Delete(link));
        // By name: whatever else somebody has put into the folder is not ours
        List<string> names = new List<string> { App, @"bin\yt-dlp.exe", @"bin\ffmpeg.exe", @"bin\ffprobe.exe", @"bin\node.exe", @"bin\GIAY-PHEP.txt", Python, "Vietsub_Browser_Extension", "ban_moi", "_cai" };
        if (settingsToo) names.AddRange(Settings);
        foreach (string path in names.Select(name => Path.Combine(folder, name)))
        {
            try
            {
                if (File.Exists(path)) Patiently(() => { File.SetAttributes(path, FileAttributes.Normal); File.Delete(path); });
                else if (Directory.Exists(path)) Patiently(() => Directory.Delete(path, true));
            }
            catch (Exception) { throw new Trouble(Busy(path)); }
        }
        if (settingsToo) foreach (string models in Models()) Try(() => Directory.Delete(models, true));
        Try(() => Directory.Delete(Path.Combine(folder, "bin")));
        Try(() => Directory.Delete(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonDocuments), @"..\TrumCuoi_tam"))); // if tools/youtube_engine.py has made it; it is empty while nothing is downloaded
        using (RegistryKey key = Registry.CurrentUser.OpenSubKey(Key))
            if (key == null || !string.Equals(key.GetValue("InstallLocation") as string, folder, StringComparison.OrdinalIgnoreCase)) return;
        Registry.CurrentUser.DeleteSubKeyTree(Key, false);
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
    }

    /// <summary>What the app has fetched from the net to listen and to cut out pictures: tools/whisper_worker_cli.py, tools/onnx_rembg_cli.py.</summary>
    static IEnumerable<string> Models()
    {
        yield return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "TienIchTongHop"); // the first name of the app
        string store = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), @".cache\huggingface\hub");
        if (Directory.Exists(store)) foreach (string model in Directory.GetDirectories(store)) if (Regex.IsMatch(Path.GetFileName(model), "^models--(Systran|mobiuslabsgmbh)--faster-whisper-")) yield return model;
    }

    /// <summary>A program cannot delete itself: the command line does it as soon as this one has ended.</summary>
    public static void RemoveMyself()
    {
        ProcessStartInfo line = new ProcessStartInfo("cmd.exe", "/d /v:on /c \"for /l %i in (1,1,20) do if exist \"!TC_FILE!\" (del /f /q \"!TC_FILE!\" & ping -n 2 127.0.0.1 >nul) & rd \"!TC_FOLDER!\"\"")
        { CreateNoWindow = true, UseShellExecute = false, WorkingDirectory = Path.GetTempPath() };
        line.EnvironmentVariables["TC_FILE"] = Me; // this way no sign in the path has a meaning for the command line
        line.EnvironmentVariables["TC_FOLDER"] = Path.GetDirectoryName(Me);
        Process.Start(line);
    }

    static void Try(Action work)
    {
        try { work(); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    // ----- Shortcuts -----

    static void Link(string link, string folder)
    {
        IShellLink shell = (IShellLink)new ShellLink();
        shell.SetPath(Path.Combine(folder, App));
        shell.SetWorkingDirectory(folder);
        try { ((IPersistFile)shell).Save(link, true); }
        catch (Exception) { } // Windows can keep unknown programs from writing to the desktop. The app is there all the same
    }

    static bool PointsInto(string link, string folder)
    {
        if (!File.Exists(link)) return false;
        IShellLink shell = (IShellLink)new ShellLink();
        StringBuilder path = new StringBuilder(1024);
        try
        {
            ((IPersistFile)shell).Load(link, 0);
            shell.GetPath(path, path.Capacity, IntPtr.Zero, 0);
        }
        catch (Exception) { return false; } // damaged
        return string.Equals(path.ToString(), Path.Combine(folder, App), StringComparison.OrdinalIgnoreCase);
    }

    [DllImport("shell32.dll")] static extern void SHChangeNotify(int what, uint flags, IntPtr one, IntPtr two);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern bool GetDiskFreeSpaceEx(string folder, out long free, out long total, out long whole);

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink { }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLink // all in this order, also those that are not used
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int room, IntPtr data, uint flags);
        void GetIDList(out IntPtr list);
        void SetIDList(IntPtr list);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int room);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int room);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string path);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int room);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetHotkey(out short key);
        void SetHotkey(short key);
        void GetShowCmd(out int show);
        void SetShowCmd(int show);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int room, out int number);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int number);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint nothing);
        void Resolve(IntPtr window, uint flags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
    }
}

// ===== The window =====

/// <summary>A button of the app: a coloured key that goes down when it is pressed.</summary>
sealed class KeyButton : Button
{
    public Color Face, Edge, Ink;
    bool over, down;

    public KeyButton()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        Cursor = Cursors.Hand;
    }

    protected override void OnMouseEnter(EventArgs e) { over = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { over = down = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs e) { down = true; Invalidate(); base.OnMouseDown(e); }
    protected override void OnMouseUp(MouseEventArgs e) { down = false; Invalidate(); base.OnMouseUp(e); }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics g = e.Graphics;
        g.Clear(Parent.BackColor);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float edge = Height * 0.1f, press = down ? edge * 0.8f : 0, round = Height * 0.3f;
        RectangleF face = new RectangleF(1, 1 + press, Width - 2, Height - edge - 2);
        using (GraphicsPath low = Window.Rounded(new RectangleF(1, 1 + edge, Width - 2, Height - edge - 2), round))
        using (SolidBrush brush = new SolidBrush(Enabled ? Edge : Color.FromArgb(207, 199, 232))) g.FillPath(brush, low);
        using (GraphicsPath high = Window.Rounded(face, round))
        using (SolidBrush brush = new SolidBrush(!Enabled ? Color.FromArgb(230, 225, 243) : over ? ControlPaint.Light(Face, 0.12f) : Face)) g.FillPath(brush, high);
        if (Focused && ShowFocusCues)
            using (GraphicsPath ring = Window.Rounded(RectangleF.Inflate(face, -Height * 0.09f, -Height * 0.09f), round * 0.75f))
            using (Pen pen = new Pen(Ink, Height * 0.035f)) g.DrawPath(pen, ring);
        TextRenderer.DrawText(g, Text, Font, Rectangle.Round(face), Enabled ? Ink : Color.FromArgb(142, 133, 172), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
    }
}

sealed class Window : Form
{
    static readonly Color Ground = Color.FromArgb(243, 239, 255), Ink = Color.FromArgb(36, 27, 63), Ink2 = Color.FromArgb(80, 70, 111),
        Purple = Color.FromArgb(122, 92, 255), Night = Color.FromArgb(51, 38, 95), Track = Color.FromArgb(221, 213, 246);

    readonly Pack pack; // null: this is the remover
    readonly bool removing;
    readonly float size; // one pixel of the drawing on this screen
    readonly Image picture = Image.FromStream(Assembly.GetExecutingAssembly().GetManifestResourceStream("hero.png"));
    readonly Label title, about;
    readonly LinkLabel elsewhere;
    readonly CheckBox choice;
    readonly KeyButton go, other;
    CancellationTokenSource stop = new CancellationTokenSource();
    string folder;
    double share = -1; // how much is done, -1: nothing runs
    Action next;

    public Window(Pack pack, string folder, bool icon)
    {
        this.pack = pack;
        this.folder = folder;
        removing = pack == null;
        using (Graphics g = CreateGraphics()) size = g.DpiX / 96;
        AutoScaleMode = AutoScaleMode.None;
        Text = removing ? "Gỡ Trùm Cuối" : "Cài đặt Trùm Cuối";
        Icon = new Icon(Assembly.GetExecutingAssembly().GetManifestResourceStream("app.ico"));
        BackColor = Ground;
        ForeColor = Ink;
        ClientSize = new Size(X(620), X(384));
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        DoubleBuffered = true;

        title = new Label { Font = Letters(17, true), Bounds = Box(24, 228, 572, 28), AutoEllipsis = true, UseMnemonic = false };
        about = new Label { Font = Letters(14, false), ForeColor = Ink2, Bounds = Box(24, 257, 572, 44), UseMnemonic = false };
        elsewhere = new LinkLabel { Text = "Đổi chỗ cài", Font = Letters(14, true), LinkColor = Purple, ActiveLinkColor = Night, AutoSize = true, LinkBehavior = LinkBehavior.HoverUnderline };
        elsewhere.LinkClicked += (s, e) => Choose();
        choice = new CheckBox { Font = Letters(14, false), Checked = icon && !removing, AutoSize = true, UseMnemonic = false };
        go = new KeyButton { Font = Letters(16, true), Bounds = Box(420, 322, 176, 48), Face = Night, Edge = Color.FromArgb(24, 15, 51), Ink = Color.White };
        other = new KeyButton { Font = Letters(15, true), Bounds = Box(292, 322, 116, 48), Face = Color.White, Edge = Color.FromArgb(207, 199, 232), Ink = Ink };
        go.Click += (s, e) => next();
        other.Click += (s, e) => Close();
        Controls.AddRange(new Control[] { elsewhere, title, about, choice, go, other });
        AcceptButton = go;
        CancelButton = other;
        Ask();
    }

    int X(double n) { return (int)Math.Round(n * size); }
    Rectangle Box(double x, double y, double w, double h) { return new Rectangle(X(x), X(y), X(w), X(h)); }
    Font Letters(float height, bool bold) { return new Font(bold ? "Segoe UI Semibold" : "Segoe UI", height * size, FontStyle.Regular, GraphicsUnit.Pixel); }

    public static GraphicsPath Rounded(RectangleF r, float round)
    {
        float d = Math.Min(round * 2, Math.Min(r.Width, r.Height));
        GraphicsPath path = new GraphicsPath();
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.DrawImage(picture, Box(20, 18, 580, 190));
        if (share < 0) return;
        RectangleF bar = Box(24, 268, 572, 20);
        using (GraphicsPath path = Rounded(bar, bar.Height / 2))
        using (SolidBrush brush = new SolidBrush(Track)) g.FillPath(brush, path);
        bar.Width = Math.Max(bar.Height, (float)(bar.Width * share));
        using (GraphicsPath path = Rounded(bar, bar.Height / 2))
        using (LinearGradientBrush brush = new LinearGradientBrush(RectangleF.Inflate(bar, 0, 1), Color.FromArgb(167, 147, 255), Purple, 90f)) g.FillPath(brush, path);
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        int colour = Ground.B << 16 | Ground.G << 8 | Ground.R;
        DwmSetWindowAttribute(Handle, 35, ref colour, 4); // Windows 11: the title bar in the colour of the window
    }

    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);

    // ----- What it shows -----

    void Show(string head, string text, string button, Action action, string second)
    {
        title.Text = head;
        about.Text = text;
        about.Visible = text != ""; // the bar is drawn where it stands
        go.Text = button;
        go.Visible = button != null;
        next = action;
        other.Text = second;
        other.Visible = second != null;
        other.Enabled = true;
        if (button == null) other.Left = go.Left + go.Width - other.Width;
        else other.Left = go.Left - other.Width - X(12);
        elsewhere.Visible = choice.Visible = false;
        share = -1;
        ActiveControl = button != null ? go : other;
        Invalidate();
    }

    /// <summary>The first page: what will happen, and what can be chosen.</summary>
    void Ask()
    {
        if (removing)
        {
            Show("Gỡ Trùm Cuối khỏi máy?", "Video, ảnh và file bạn đã làm vẫn còn nguyên." + (Job.IsOpen ? " App đang mở sẽ tự đóng lại." : ""), "Gỡ", Work, "Thôi");
            choice.Text = "Xóa luôn cài đặt và mô hình đã tải";
        }
        else
        {
            Version there = Job.VersionOf(Path.Combine(folder, Job.App)), mine = Job.VersionOf(Job.Me);
            string head = there == null ? "Cài bản " + Job.Short(mine) + " vào máy" : there < mine ? "Cập nhật từ bản " + Job.Short(there) + " lên " + Job.Short(mine)
                : there == mine ? "Cài lại bản " + Job.Short(mine) : "Máy đang có bản " + Job.Short(there) + ", mới hơn bản này";
            Show(head, folder + (Job.IsOpen ? "\nTrùm Cuối đang mở, app sẽ tự đóng lại." : ""), there == null ? "Cài đặt" : there < mine ? "Cập nhật" : there == mine ? "Cài lại" : "Sửa lại", Work, null);
            choice.Text = "Đặt biểu tượng ngoài màn hình";
            elsewhere.Visible = there == null;
            elsewhere.Location = new Point(X(596) - elsewhere.Width, X(233));
        }
        choice.Visible = true;
        choice.Location = new Point(X(27), X(334));
    }

    void Choose()
    {
        using (FolderBrowserDialog dialog = new FolderBrowserDialog { Description = "Chọn nơi cài Trùm Cuối. App sẽ nằm trong một thư mục riêng ở đó." })
        {
            if (dialog.ShowDialog(this) != DialogResult.OK) return;
            folder = Path.GetFileName(dialog.SelectedPath) == "TrumCuoi" ? dialog.SelectedPath : Path.Combine(dialog.SelectedPath, "TrumCuoi");
        }
        bool icon = choice.Checked;
        Ask();
        choice.Checked = icon;
    }

    void Work()
    {
        bool chosen = choice.Checked;
        Show(removing ? "Đang gỡ…" : "Đang cất đồ nghề vào hộp…", "", null, null, removing ? null : "Hủy");
        other.Left = go.Left - other.Width - X(12); // not in the place of the button that was just pressed: the second click of a double click would hit it
        ActiveControl = null;
        stop = new CancellationTokenSource();
        share = 0;
        int shown = 0;
        new Thread(() =>
        {
            Exception problem = null;
            try
            {
                if (removing) Job.Remove(folder, chosen);
                else Job.Install(pack, folder, chosen, done =>
                {
                    if ((int)(done * 200) == shown) return;
                    shown = (int)(done * 200);
                    BeginInvoke(new Action(() => { share = done; Invalidate(Box(20, 264, 580, 28)); }));
                }, stop.Token);
            }
            catch (Exception e) { problem = e; }
            BeginInvoke(new Action(() => End(problem)));
        }) { IsBackground = true }.Start();
    }

    void End(Exception problem)
    {
        if (stop.IsCancellationRequested && problem != null) { share = -1; Close(); } // else it was too late: the app is there
        else if (problem != null) Show(removing ? "Chưa gỡ được" : "Chưa cài được", Text2(problem), "Thử lại", Ask, "Đóng");
        else if (removing) { Gone = true; Show("Đã gỡ xong", "Hẹn gặp lại bạn nhé!", null, null, "Đóng"); }
        else Show("Xong rồi!", "Lần sau mở Trùm Cuối " + (Job.OnDesktop ? "từ biểu tượng ngoài màn hình hoặc " : "") + "trong menu Start.", "Mở Trùm Cuối", Launch, "Đóng");
    }

    static string Text2(Exception problem) { return global::Text.Of(problem); }

    public bool Gone; // the app is off the PC, only this program is left

    void Launch()
    {
        try
        {
            Process.Start(new ProcessStartInfo(Path.Combine(folder, Job.App)) { WorkingDirectory = folder });
            Close();
        }
        catch (Exception) { Show("Chưa mở được Trùm Cuối", "Có thể phần mềm diệt virus đã chặn TrumCuoi.exe. Cho phép nó rồi thử lại nhé.", "Thử lại", Ask, "Đóng"); }
    }

    /// <summary>In the middle of the work: that is broken off first, and tidied up.</summary>
    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        if (share < 0) return;
        e.Cancel = true;
        if (removing) return;
        stop.Cancel();
        title.Text = "Đang dọn lại…";
        other.Enabled = false;
    }
}

static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        string me = Job.Me, given = args.Where(a => a.StartsWith("/D=", StringComparison.OrdinalIgnoreCase)).Select(a => a.Substring(3).Trim('"')).FirstOrDefault(); // "/D=C:\x\" ends in a quotation mark
        bool silent = args.Contains("/S", StringComparer.OrdinalIgnoreCase), icon = !args.Contains("/noicon", StringComparer.OrdinalIgnoreCase);
        bool removing = string.Equals(Path.GetFileName(me), Job.Remover, StringComparison.OrdinalIgnoreCase);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        try
        {
            if (given != null) given = Path.GetFullPath(given + "\\.").TrimEnd('\\');
            Environment.CurrentDirectory = Path.GetTempPath(); // else the folder of the app could not be removed
            Pack pack = removing ? null : Pack.Open(me);
            if (!removing && pack == null) throw new Trouble(Text.Damaged);
            if (!Environment.Is64BitOperatingSystem || Environment.OSVersion.Version.Major < 10) throw new Trouble("Trùm Cuối cần Windows 10 hoặc 11, bản 64 bit.");
            string installed = Job.Installed(), folder = removing ? Path.GetDirectoryName(me) : given ?? installed ?? Job.UsualFolder;
            bool gone = false;
            if (!silent)
            {
                Window window = new Window(pack, folder, icon && (installed == null || Job.OnDesktop)); // an icon that was thrown away does not come back by itself
                Application.Run(window);
                gone = window.Gone;
            }
            else if (removing) { Job.Remove(folder, false); gone = true; }
            else Job.Install(pack, folder, icon, done => { }, CancellationToken.None);
            if (gone) Job.RemoveMyself();
            return 0;
        }
        catch (Exception problem)
        {
            if (!silent) MessageBox.Show(Text.Of(problem), "Trùm Cuối", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 1;
        }
    }
}
