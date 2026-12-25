// The codes job sites email you, in front of every window: company, code, Copy code, time ago.
// It never takes the keyboard focus, so a code can be pasted into the form you are in.
// stdin: one line per change, base64 of "id TAB company TAB code TAB unix-seconds" lines (all codes to show).
// stdout: the id of a code you dismissed. Ends when stdin closes. C# 5: compiled by the csc.exe in Windows.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class CodesPopup : Form
{
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int ht, uint flags);
    static readonly Color Blue = Color.FromArgb(31, 111, 235), Ink = Color.FromArgb(27, 33, 39), Grey = Color.FromArgb(93, 104, 114);
    readonly List<KeyValuePair<Label, long>> ages = new List<KeyValuePair<Label, long>>();
    readonly float k;

    CodesPopup()
    {
        using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) k = g.DpiX / 96f;
        Text = "Cygnus codes";
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.Manual;
        AutoScaleMode = AutoScaleMode.None;
        BackColor = Color.FromArgb(201, 208, 215);         // shows as the 1-pixel border
        var t = new System.Windows.Forms.Timer();
        t.Interval = 5000;
        t.Tick += delegate { foreach (var a in ages) a.Key.Text = Ago(a.Value); if (Visible) ToFront(); };
        t.Start();
    }

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            CreateParams p = base.CreateParams;
            p.ExStyle |= 0x8 | 0x80 | 0x08000000;          // TOPMOST, TOOLWINDOW, NOACTIVATE
            p.ClassStyle |= 0x20000;                       // drop shadow
            return p;
        }
    }

    int S(int n) { return (int)Math.Round(n * k); }

    void ToFront() { SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10); }   // topmost, not activated

    static string Ago(long at)
    {
        long s = (long)(DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds - at;
        return s < 60 ? "just now" : (s / 60) + " min ago";
    }

    Label Add(Panel p, string text, float size, FontStyle style, string font, Color color, Rectangle r, ContentAlignment align)
    {
        var l = new Label();
        l.Text = text; l.UseMnemonic = false; l.AutoEllipsis = true; l.ForeColor = color; l.TextAlign = align;
        l.Font = new Font(font, size, style);
        l.SetBounds(S(r.X), S(r.Y), S(r.Width), S(r.Height));
        p.Controls.Add(l);
        return l;
    }

    Button Btn(Panel p, string text, string name, Color back, Color fore, Rectangle r)
    {
        var b = new Button();
        b.Text = text; b.AccessibleName = name; b.FlatStyle = FlatStyle.Flat; b.FlatAppearance.BorderSize = 0;
        b.BackColor = back; b.ForeColor = fore; b.Font = new Font("Segoe UI", 9f, FontStyle.Bold); b.Cursor = Cursors.Hand;
        b.SetBounds(S(r.X), S(r.Y), S(r.Width), S(r.Height));
        p.Controls.Add(b);
        return b;
    }

    void Set(string[] rows)
    {
        SuspendLayout();
        while (Controls.Count > 0) Controls[0].Dispose();
        ages.Clear();
        int y = 1, w = S(340), h = S(92);
        foreach (string row in rows)
        {
            string[] f = row.Split('\t');
            if (f.Length != 4) continue;
            string id = f[0], code = f[2];
            long at = long.Parse(f[3]);
            var p = new Panel();
            p.BackColor = Color.White;
            p.SetBounds(1, y, w, h);
            var edge = new Panel();
            edge.BackColor = Blue;
            edge.SetBounds(0, 0, S(4), h);
            p.Controls.Add(edge);
            Add(p, f[1], 10f, FontStyle.Bold, "Segoe UI", Ink, new Rectangle(14, 10, 200, 22), ContentAlignment.MiddleLeft);
            ages.Add(new KeyValuePair<Label, long>(
                Add(p, Ago(at), 8.5f, FontStyle.Regular, "Segoe UI", Grey, new Rectangle(214, 10, 86, 22), ContentAlignment.MiddleRight), at));
            Add(p, code, code.Length > 8 ? 13f : 17f, FontStyle.Bold, "Consolas", Ink, new Rectangle(12, 42, 210, 38), ContentAlignment.MiddleLeft);
            Button copy = Btn(p, "Copy code", "Copy the code from " + f[1], Blue, Color.White, new Rectangle(226, 44, 100, 34));
            copy.Click += delegate
            {
                try { Clipboard.SetDataObject(code, true, 5, 100); copy.Text = "Copied"; }
                catch (ExternalException) { copy.Text = "Try again"; }
            };
            Button x = Btn(p, "\u2715", "Dismiss the code from " + f[1], Color.White, Grey, new Rectangle(304, 8, 28, 26));
            x.Click += delegate { Console.Out.WriteLine(id); Console.Out.Flush(); };
            Controls.Add(p);
            y += h + 1;
        }
        ResumeLayout();
        if (ages.Count == 0) { Hide(); return; }
        Rectangle area = Screen.FromPoint(Cursor.Position).WorkingArea;      // the screen you are working on
        SetBounds(area.Right - w - 2 - S(16), area.Top + S(16), w + 2, y);
        if (!Visible) Show();
        ToFront();
    }

    [STAThread]
    static void Main()
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        var form = new CodesPopup();
        IntPtr made = form.Handle;                         // so that Invoke works before it is shown
        var reader = new Thread(delegate()
        {
            string line;
            while ((line = Console.In.ReadLine()) != null)
            {
                string[] rows = Encoding.UTF8.GetString(Convert.FromBase64String(line)).Split(new[] { '\n' }, StringSplitOptions.RemoveEmptyEntries);
                form.Invoke((MethodInvoker)delegate { form.Set(rows); });
            }
            form.Invoke((MethodInvoker)Application.ExitThread);
        });
        reader.IsBackground = true;
        reader.Start();
        Application.Run();
        GC.KeepAlive(made);
    }
}
