// Cygnus.exe: starts the version that current.txt names (see autoapply/updates.py).
//   Cygnus.exe [--option ...]   the app, without a console window
//   Cygnus.exe run --limit 50   an autoapply command, hidden (the overnight schedule uses this)
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

static class Launcher
{
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Current = Path.Combine(Root, "current.txt");
    static readonly string Previous = Path.Combine(Root, "previous.txt");

    static string Quote(string a)
    {
        // the rules of CommandLineToArgvW: double the backslashes before a quote and at the end
        var b = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in a)
        {
            if (c == '\\') { slashes++; continue; }
            b.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            slashes = 0;
            b.Append(c);
        }
        return b.Append('\\', slashes * 2).Append('"').ToString();
    }

    static int Start(string[] args, bool app, bool wait)
    {
        string runtime = Path.Combine(Root, File.ReadAllLines(Current)[0].Trim());
        var line = new StringBuilder(app ? "-m autoapply.desktop" : "-m autoapply");
        foreach (string a in args) line.Append(' ').Append(Quote(a));
        var info = new ProcessStartInfo(Path.Combine(runtime, app ? "pythonw.exe" : "python.exe"), line.ToString());
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.WorkingDirectory = Root;
        using (Process p = Process.Start(info))
        {
            if (!wait) return 0;
            p.WaitForExit();
            return p.ExitCode;
        }
    }

    [STAThread]
    static int Main(string[] args)
    {
        try
        {
            bool app = args.Length == 0 || args[0].StartsWith("--");
            bool quit = Array.IndexOf(args, "--quit") >= 0;
            // right after an update, stay: if the new version does not start, go back to the one before
            bool fresh = app && !quit && File.Exists(Previous);
            int rc = Start(args, app, !app || quit || fresh);
            if (fresh && rc != 0 && File.Exists(Previous))
            {
                File.Copy(Previous, Current, true);
                File.Delete(Previous);
                rc = Start(args, app, false);
            }
            return rc;
        }
        catch (Exception e)
        {
            MessageBox.Show("Cygnus could not start: " + e.Message + "\n\nInstalling it again fixes this; your applications and settings are kept.",
                            "Cygnus", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
