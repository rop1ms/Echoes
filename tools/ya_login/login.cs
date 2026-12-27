// Окошко входа в Яндекс для ECHOES. Показывает настоящую страницу Яндекса (движок Edge, режим InPrivate) и ждёт,
// когда Яндекс сам отдаст ключ доступа: переадресация на https://music.yandex.ru/#access_token=…
// Содержимое страниц не читает, скриптов в них не вставляет. Ключ — одной строкой в stdout, больше никуда.
// Аргументы: <адрес страницы согласия> <временная папка> <заголовок> <x> <y> <w> <h>. Выход: 0 — вошли, 1 — закрыли, 2 — отказ, 3 — нет движка.
using System; using System.Drawing; using System.Windows.Forms;
using Microsoft.Web.WebView2.Core; using Microsoft.Web.WebView2.WinForms;
class Login : Form {
    readonly WebView2 web = new WebView2(); readonly Label bar = new Label(); readonly string start, dir; static int code = 1;
    Login(string[] a) {
        start = a[0]; dir = a[1]; Text = a.Length > 2 ? a[2] : "Яндекс";
        BackColor = Color.FromArgb(13, 14, 17); StartPosition = FormStartPosition.CenterScreen; Size = new Size(520, 760); MinimumSize = new Size(420, 560);
        if (a.Length > 6) { StartPosition = FormStartPosition.Manual; int x=int.Parse(a[3]),y=int.Parse(a[4]),w=int.Parse(a[5]),h=int.Parse(a[6]); 
            var s = Screen.FromPoint(new Point(x+w/2,y+h/2)).WorkingArea; Height = Math.Min(Height, s.Height); Left = Math.Max(s.Left, Math.Min(s.Right-Width, x+(w-Width)/2)); Top = Math.Max(s.Top, Math.Min(s.Bottom-Height, y+(h-Height)/2)); }
        bar.Dock = DockStyle.Top; bar.Height = 30; bar.ForeColor = Color.FromArgb(200, 202, 208); bar.TextAlign = ContentAlignment.MiddleLeft;
        bar.Padding = new Padding(10, 0, 0, 0); bar.Font = new Font("Segoe UI", 9.5f); bar.Text = "Открываю страницу Яндекса…";
        web.Dock = DockStyle.Fill; web.DefaultBackgroundColor = Color.White; Controls.Add(web); Controls.Add(bar); Load += Go;
    }
    async void Go(object o, EventArgs e) {
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, dir, new CoreWebView2EnvironmentOptions(null, "ru"));
            var opt = env.CreateCoreWebView2ControllerOptions(); opt.IsInPrivateModeEnabled = true;
            await web.EnsureCoreWebView2Async(env, opt);
            var c = web.CoreWebView2; c.Settings.AreDevToolsEnabled = false; c.Settings.IsPasswordAutosaveEnabled = false; c.Settings.IsGeneralAutofillEnabled = false;
            c.NavigationStarting += (s, a) => { if (Take(a.Uri)) a.Cancel = true; else if (!Ok(a.Uri)) a.Cancel = true; };
            c.SourceChanged += (s, a) => { Take(c.Source); try { bar.Text = "🔒  " + new Uri(c.Source).Host; } catch { } };
            c.NewWindowRequested += (s, a) => { a.Handled = true; if (a.Uri.StartsWith("https://")) c.Navigate(a.Uri); };
            c.DownloadStarting += (s, a) => { a.Cancel = true; };
            c.PermissionRequested += (s, a) => { a.State = CoreWebView2PermissionState.Deny; };
            c.Navigate(start); Activate();
        } catch (Exception x) { Say(Console.OpenStandardError(), x.GetType().Name + ": " + x.Message); code = 3; Close(); }
    }
    static bool Ok(string u) {
#if TEST
        if (u.StartsWith("http://127.0.0.1:")) return true;   // только проверочная сборка (qa), в ECHOES не попадает
#endif
        return u.StartsWith("https://") || u == "about:blank";
    }
    static void Say(System.IO.Stream to, string s) { var b = System.Text.Encoding.UTF8.GetBytes(s + "\n"); to.Write(b, 0, b.Length); to.Flush(); }
    bool Take(string u) {
        Uri x; if (code != 1 || !Uri.TryCreate(u, UriKind.Absolute, out x) || x.Scheme != "https" || x.Host != "music.yandex.ru") return code == 0;
        string f = x.Fragment.TrimStart('#');
        if (f.Contains("access_token=")) { Say(Console.OpenStandardOutput(), f); code = 0; }
        else if (f.Contains("error=") || x.Query.Contains("error=")) code = 2;
        else return false;
        BeginInvoke(new Action(Close)); return true;
    }
    [System.Runtime.InteropServices.DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [STAThread] static int Main(string[] a) {
        if (a.Length < 2) return 1;
        SetProcessDPIAware(); Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new Login(a)); return code;
    }
}
