using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace AIStock4A;

internal sealed class PopoverForm : Form
{
    private const int LogicalWidth = 476;
    private const int LogicalHeight = 604;
    private const int DwmwaWindowCornerPreference = 33;
    private const int DwmwcpRound = 2;

    [DllImport("dwmapi.dll", PreserveSig = true)]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

    private readonly AppPreferences _prefs;
    private readonly ServerManager _server;
    private readonly Action<string, string, string, bool> _notifyCallback;
    private readonly Action _quitCallback;
    private readonly Action _updateTrayCallback;

    private readonly Panel _borderHost;
    private readonly Panel _loadingOverlay;
    private readonly Label _loadingEyebrow;
    private readonly Label _loadingBrand;
    private readonly Label _loadingStatus;
    private readonly WebView2 _webView;
    private readonly System.Windows.Forms.Timer _readyTimeoutTimer;
    private bool _webViewReady;
    private bool _webLoadedRemote;
    private bool _webReady;
    private bool _showingServerConfig;
    private bool _isDarkTheme = true;
    private string? _pendingTab;
    private string? _lastFallbackSignature;
    private string? _authScriptId;

    public DateTime LastHiddenAtUtc { get; private set; } = DateTime.MinValue;

    public PopoverForm(
        AppPreferences prefs,
        ServerManager server,
        Action<string, string, string, bool> notifyCallback,
        Action quitCallback,
        Action updateTrayCallback)
    {
        _prefs = prefs;
        _server = server;
        _notifyCallback = notifyCallback;
        _quitCallback = quitCallback;
        _updateTrayCallback = updateTrayCallback;

        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        ShowInTaskbar = false;
        TopMost = true;
        KeyPreview = true;
        AutoScaleMode = AutoScaleMode.Dpi;
        BackColor = Color.FromArgb(18, 18, 16);

        _borderHost = new Panel
        {
            Dock = DockStyle.Fill,
            Padding = new Padding(1),
            BackColor = Color.FromArgb(37, 35, 30)
        };

        _webView = new WebView2
        {
            Dock = DockStyle.Fill,
            DefaultBackgroundColor = Color.FromArgb(18, 18, 16)
        };

        _loadingOverlay = new Panel
        {
            Dock = DockStyle.Fill,
            BackColor = Color.FromArgb(18, 18, 16)
        };
        var centerBox = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 5
        };
        centerBox.RowStyles.Add(new RowStyle(SizeType.Percent, 44f));
        centerBox.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        centerBox.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        centerBox.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        centerBox.RowStyles.Add(new RowStyle(SizeType.Percent, 56f));

        _loadingEyebrow = new Label
        {
            Text = "量 化 投 研 简 报",
            AutoSize = false,
            Height = 20,
            Dock = DockStyle.Fill,
            TextAlign = ContentAlignment.MiddleCenter,
            Font = new Font("Microsoft YaHei UI", 8.5f, FontStyle.Regular),
            ForeColor = Color.FromArgb(168, 160, 144)
        };
        _loadingBrand = new Label
        {
            Text = "AIStock4A",
            AutoSize = false,
            Height = 36,
            Dock = DockStyle.Fill,
            TextAlign = ContentAlignment.MiddleCenter,
            Font = new Font("Segoe UI", 18f, FontStyle.Bold),
            ForeColor = Color.FromArgb(243, 239, 230)
        };
        _loadingStatus = new Label
        {
            Text = "正在载入盘面简报…",
            AutoSize = false,
            Height = 24,
            Dock = DockStyle.Fill,
            TextAlign = ContentAlignment.MiddleCenter,
            Font = new Font("Microsoft YaHei UI", 9f, FontStyle.Regular),
            ForeColor = Color.FromArgb(168, 160, 144)
        };
        centerBox.Controls.Add(_loadingEyebrow, 0, 1);
        centerBox.Controls.Add(_loadingBrand, 0, 2);
        centerBox.Controls.Add(_loadingStatus, 0, 3);
        _loadingOverlay.Controls.Add(centerBox);

        _readyTimeoutTimer = new System.Windows.Forms.Timer { Interval = 6000 };
        _readyTimeoutTimer.Tick += (_, _) =>
        {
            _readyTimeoutTimer.Stop();
            if (_webLoadedRemote && !_webReady)
            {
                _webLoadedRemote = false;
                _webReady = false;
                _lastFallbackSignature = null;
                RenderFallbackPage();
            }
        };
        FormClosed += (_, _) => _readyTimeoutTimer.Dispose();

        _borderHost.Controls.Add(_webView);
        _borderHost.Controls.Add(_loadingOverlay);
        _loadingOverlay.BringToFront();
        Controls.Add(_borderHost);

        ApplyScaledSize();
        Deactivate += (_, _) => HidePopover();
        KeyDown += (_, e) =>
        {
            if (e.KeyCode == Keys.Escape)
            {
                e.Handled = true;
                HidePopover();
            }
        };

        _ = InitializeWebViewAsync();
    }

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ClassStyle |= 0x00020000; // CS_DROPSHADOW
            cp.ExStyle |= 0x00000080;    // WS_EX_TOOLWINDOW (hide from Alt+Tab)
            return cp;
        }
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        try
        {
            var pref = DwmwcpRound;
            DwmSetWindowAttribute(Handle, DwmwaWindowCornerPreference, ref pref, sizeof(int));
        }
        catch
        {
            // Windows 10 ignores DWMWA_WINDOW_CORNER_PREFERENCE.
        }
    }

    private void ApplyScaledSize()
    {
        var scale = DeviceDpi / 96.0;
        if (scale <= 0) scale = 1.0;
        Size = new Size((int)Math.Round(LogicalWidth * scale), (int)Math.Round(LogicalHeight * scale));
    }

    private async Task InitializeWebViewAsync()
    {
        try
        {
            var userDataFolder = Path.Combine(AppConstants.AppDataDirectory, "WebView2");
            Directory.CreateDirectory(userDataFolder);
            var env = await CoreWebView2Environment.CreateAsync(null, userDataFolder);
            await _webView.EnsureCoreWebView2Async(env);

            var core = _webView.CoreWebView2;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = true;
            core.Settings.AreDevToolsEnabled = true;
            core.Settings.IsZoomControlEnabled = false;

            core.WebMessageReceived += OnWebMessageReceived;
            core.NavigationStarting += OnNavigationStarting;
            core.NavigationCompleted += OnNavigationCompleted;

            _webViewReady = true;
            await InstallAuthUserScriptAsync();

            if (_showingServerConfig)
            {
                RenderFallbackPage();
            }
            else if (_server.Status == ServerStatus.Running)
            {
                await LoadRemotePopoverAsync();
            }
            else
            {
                RenderFallbackPage();
            }
        }
        catch (Exception ex)
        {
            ShowWebView2MissingFallback(ex.Message);
        }
    }

    private void ShowWebView2MissingFallback(string err)
    {
        _borderHost.Controls.Clear();
        var box = new Panel { Dock = DockStyle.Fill, BackColor = Color.FromArgb(28, 29, 33), Padding = new Padding(24) };
        var lbl = new Label
        {
            Dock = DockStyle.Top,
            Height = 140,
            ForeColor = Color.FromArgb(238, 240, 244),
            Font = new Font("Microsoft YaHei UI", 9.5f),
            Text = $"未检测到 Microsoft Edge WebView2 运行时，无法渲染快捷面板。\n\n请安装 WebView2 Runtime 后重启 AIStock4A。\n\n详情：{err}"
        };
        var btn = new Button
        {
            Text = "前往下载 WebView2 Runtime",
            AutoSize = true,
            FlatStyle = FlatStyle.Flat,
            ForeColor = Color.White,
            BackColor = Color.FromArgb(72, 102, 210),
            Top = 160,
            Left = 24
        };
        btn.Click += (_, _) => OpenExternalUrl("https://developer.microsoft.com/microsoft-edge/webview2/");
        box.Controls.Add(btn);
        box.Controls.Add(lbl);
        _borderHost.Controls.Add(box);
    }

    public void ShowAnchored(Point? anchorCursor = null)
    {
        ApplyScaledSize();
        PositionNearTaskbar(anchorCursor);

        if (!Visible)
        {
            Show();
        }
        Activate();
        BringToFront();

        if (!_webViewReady) return;

        if (_showingServerConfig)
        {
            RenderFallbackPage();
        }
        else if (_server.Status == ServerStatus.Running)
        {
            if (!_webLoadedRemote)
            {
                _ = LoadRemotePopoverAsync();
            }
            else if (_webReady)
            {
                HideLoadingOverlay();
                EvalJs("window.__onPopoverOpen && window.__onPopoverOpen();");
                PushNativeState();
                if (!string.IsNullOrEmpty(_pendingTab))
                {
                    var tab = _pendingTab;
                    _pendingTab = null;
                    SwitchWebTab(tab);
                }
            }
        }
        else
        {
            RenderFallbackPage();
        }
    }

    public void HidePopover()
    {
        if (!Visible) return;
        Hide();
        LastHiddenAtUtc = DateTime.UtcNow;
        _server.SetViewingAlertsTab(false);
    }

    public void OpenServerConfig()
    {
        _showingServerConfig = true;
        _webLoadedRemote = false;
        _webReady = false;
        _lastFallbackSignature = null;
        ShowAnchored(null);
        RenderFallbackPage();
    }

    public void HandleLogout()
    {
        _showingServerConfig = false;
        _webLoadedRemote = false;
        _webReady = false;
        _lastFallbackSignature = null;
        _server.Logout();
        RenderFallbackPage();
    }

    public void HandleRestart()
    {
        _webLoadedRemote = false;
        _webReady = false;
        _lastFallbackSignature = null;
        RenderFallbackPage();
        _server.Restart();
    }

    public void RefreshWebIfReady()
    {
        if (_webReady)
        {
            EvalJs("window.__onPopoverOpen && window.__onPopoverOpen();");
        }
    }

    public void OnServerStateChanged()
    {
        if (_showingServerConfig) return;
        if (_server.Status == ServerStatus.AuthRequired)
        {
            _webLoadedRemote = false;
            _webReady = false;
            RenderFallbackPage();
            return;
        }
        if (_webReady && _server.Status == ServerStatus.Running)
        {
            PushNativeState();
        }
        else if (!_webLoadedRemote)
        {
            RenderFallbackPage();
        }
        else if (_server.Status == ServerStatus.Error || _server.Status == ServerStatus.Starting)
        {
            PushNativeState();
        }
    }

    public async void OnServerAuthChanged()
    {
        await InstallAuthUserScriptAsync();
        if (!_webReady) return;
        if (_server.AuthSession != null)
        {
            var json = _server.AuthSession.ToWebStorageJson();
            var literal = JsonSerializer.Serialize(json);
            EvalJs($"window.__onNativeAuth && window.__onNativeAuth(JSON.parse({literal}));");
        }
        else
        {
            EvalJs("window.__onNativeAuth && window.__onNativeAuth(null);");
        }
    }

    public void OnServerReady()
    {
        if (_showingServerConfig) return;
        if (!_webLoadedRemote)
        {
            _ = LoadRemotePopoverAsync();
        }
        else
        {
            PushNativeState();
        }
    }

    private void PositionNearTaskbar(Point? anchorCursor)
    {
        var cursor = anchorCursor ?? Cursor.Position;
        var screen = Screen.FromPoint(cursor) ?? Screen.PrimaryScreen!;
        var work = screen.WorkingArea;
        var margin = (int)Math.Round(10 * (DeviceDpi / 96.0));

        var w = Math.Min(Width, Math.Max(360, work.Width - margin * 2));
        var h = Math.Min(Height, Math.Max(360, work.Height - margin * 2));
        if (w != Width || h != Height)
        {
            Size = new Size(w, h);
        }

        int x;
        int y;
        if (anchorCursor.HasValue && screen.Bounds.Contains(cursor))
        {
            x = Math.Clamp(cursor.X - w / 2, work.Left + margin, work.Right - w - margin);
            // If taskbar is at top, anchor near top; otherwise anchor above bottom taskbar.
            y = work.Top > screen.Bounds.Top
                ? work.Top + margin
                : work.Bottom - h - margin;
        }
        else
        {
            x = work.Right - w - margin;
            y = work.Bottom - h - margin;
        }

        Location = new Point(x, y);
    }

    private void ApplyPanelChrome()
    {
        if (_isDarkTheme)
        {
            var bg = Color.FromArgb(18, 18, 16);
            var border = Color.FromArgb(37, 35, 30);
            var ink = Color.FromArgb(243, 239, 230);
            var muted = Color.FromArgb(168, 160, 144);
            BackColor = bg;
            _borderHost.BackColor = border;
            _webView.DefaultBackgroundColor = bg;
            _loadingOverlay.BackColor = bg;
            _loadingBrand.ForeColor = ink;
            _loadingEyebrow.ForeColor = muted;
            _loadingStatus.ForeColor = muted;
        }
        else
        {
            var bg = Color.FromArgb(246, 243, 236);
            var border = Color.FromArgb(221, 215, 201);
            var ink = Color.FromArgb(22, 21, 18);
            var muted = Color.FromArgb(93, 87, 76);
            BackColor = bg;
            _borderHost.BackColor = border;
            _webView.DefaultBackgroundColor = bg;
            _loadingOverlay.BackColor = bg;
            _loadingBrand.ForeColor = ink;
            _loadingEyebrow.ForeColor = muted;
            _loadingStatus.ForeColor = muted;
        }
    }

    private void ShowLoadingOverlay(string status = "正在载入盘面简报…")
    {
        _loadingStatus.Text = status;
        _loadingOverlay.Visible = true;
        _loadingOverlay.BringToFront();
    }

    private void HideLoadingOverlay()
    {
        _readyTimeoutTimer.Stop();
        _loadingOverlay.Visible = false;
    }

    private async Task InstallAuthUserScriptAsync()
    {
        if (!_webViewReady) return;
        var core = _webView.CoreWebView2;
        if (!string.IsNullOrEmpty(_authScriptId))
        {
            try { core.RemoveScriptToExecuteOnDocumentCreated(_authScriptId); } catch { }
            _authScriptId = null;
        }

        string source;
        if (_server.AuthSession != null && !string.IsNullOrWhiteSpace(_server.AuthSession.AccessToken))
        {
            var literal = JsonSerializer.Serialize(_server.AuthSession.ToWebStorageJson());
            source = $"try{{localStorage.setItem('astock_auth_v2', {literal});}}catch(e){{}}";
        }
        else
        {
            source = "try{localStorage.removeItem('astock_auth_v2');}catch(e){}";
        }

        try
        {
            _authScriptId = await core.AddScriptToExecuteOnDocumentCreatedAsync(source);
        }
        catch
        {
            // Ignore if WebView2 is tearing down.
        }
    }

    private async Task LoadRemotePopoverAsync()
    {
        if (!_webViewReady) return;
        await InstallAuthUserScriptAsync();
        var url = $"{_server.Endpoint.BaseUrl}/static/popover.html";
        _showingServerConfig = false;
        _webLoadedRemote = true;
        _webReady = false;
        _lastFallbackSignature = null;
        ShowLoadingOverlay(_server.IsRemote ? "正在连接远程简报…" : "正在载入盘面简报…");
        _readyTimeoutTimer.Stop();
        _readyTimeoutTimer.Start();
        _webView.CoreWebView2.Navigate(url);
    }

    private void OnNavigationStarting(object? sender, CoreWebView2NavigationStartingEventArgs e)
    {
        var raw = e.Uri ?? string.Empty;
        if (string.IsNullOrEmpty(raw) || raw == "about:blank" || raw.StartsWith("data:", StringComparison.OrdinalIgnoreCase))
        {
            return;
        }

        if (Uri.TryCreate(raw, UriKind.Absolute, out var uri))
        {
            var scheme = uri.Scheme.ToLowerInvariant();
            var port = uri.IsDefaultPort ? (scheme == "https" ? 443 : 80) : uri.Port;
            var host = uri.Host.ToLowerInvariant();
            var targetHost = _server.Endpoint.ConnectHost.ToLowerInvariant();
            var isSameHost = host == targetHost || (!_server.IsRemote && (host == "127.0.0.1" || host == "localhost"));

            if (scheme == _server.Endpoint.Scheme
                && isSameHost
                && port == _server.Endpoint.Port
                && uri.AbsolutePath.StartsWith("/static/popover.html", StringComparison.OrdinalIgnoreCase))
            {
                return;
            }

            if (scheme == "http" || scheme == "https")
            {
                e.Cancel = true;
                OpenExternalUrl(raw);
                return;
            }
        }

        e.Cancel = true;
    }

    private void OnNavigationCompleted(object? sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (!e.IsSuccess && _webLoadedRemote)
        {
            _readyTimeoutTimer.Stop();
            _webLoadedRemote = false;
            _webReady = false;
            RenderFallbackPage();
        }
        else if (!_webLoadedRemote)
        {
            HideLoadingOverlay();
        }
    }

    private void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        try
        {
            using var doc = JsonDocument.Parse(e.WebMessageAsJson);
            var root = doc.RootElement;
            if (root.ValueKind != JsonValueKind.Object) return;
            if (!root.TryGetProperty("action", out var actEl) || actEl.ValueKind != JsonValueKind.String) return;
            var action = actEl.GetString() ?? string.Empty;
            HandleJsAction(action, root);
        }
        catch
        {
            // Ignore malformed messages.
        }
    }

    private void HandleJsAction(string action, JsonElement body)
    {
        switch (action)
        {
            case "ready":
                _webReady = true;
                HideLoadingOverlay();
                PushNativeState();
                if (!string.IsNullOrEmpty(_pendingTab))
                {
                    var tab = _pendingTab;
                    _pendingTab = null;
                    SwitchWebTab(tab);
                }
                break;

            case "openExternal":
                if (TryGetString(body, "path", out var path) && !string.IsNullOrEmpty(path))
                {
                    OpenExternalPath(path);
                }
                else if (TryGetString(body, "url", out var url) && !string.IsNullOrEmpty(url))
                {
                    OpenExternalUrl(url);
                }
                break;

            case "restartServer":
                HandleRestart();
                break;

            case "startServer":
                _showingServerConfig = false;
                _webLoadedRemote = false;
                _webReady = false;
                _lastFallbackSignature = null;
                _server.Start();
                RenderFallbackPage();
                break;

            case "openServerConfig":
                OpenServerConfig();
                break;

            case "cancelServerConfig":
                _showingServerConfig = false;
                _lastFallbackSignature = null;
                if (_server.Status == ServerStatus.Running)
                {
                    _ = LoadRemotePopoverAsync();
                }
                else
                {
                    RenderFallbackPage();
                }
                break;

            case "saveServerConfig":
            {
                TryGetString(body, "url", out var raw);
                raw = (raw ?? string.Empty).Trim();
                if (!string.IsNullOrEmpty(raw) && ServerEndpoint.ParseRemote(raw) == null)
                {
                    var msg = JsonSerializer.Serialize("地址格式无效，请输入如 https://1.2.3.4:18443");
                    EvalJs($"window.__onServerConfigError && window.__onServerConfigError({msg});");
                    return;
                }
                _showingServerConfig = false;
                _webLoadedRemote = false;
                _webReady = false;
                _lastFallbackSignature = null;
                _server.SetRemoteServerUrl(raw);
                RenderFallbackPage();
                break;
            }

            case "login":
            {
                TryGetString(body, "username", out var u);
                TryGetString(body, "password", out var p);
                _ = HandleLoginAsync(u ?? string.Empty, p ?? string.Empty);
                break;
            }

            case "logout":
                HandleLogout();
                break;

            case "authRequired":
                _server.HandleWebAuthRequired();
                break;

            case "authUpdated":
                if (TryGetString(body, "access_token", out var at) && !string.IsNullOrEmpty(at))
                {
                    TryGetString(body, "refresh_token", out var rt);
                    var un = string.Empty;
                    var role = string.Empty;
                    if (body.TryGetProperty("user", out var uEl) && uEl.ValueKind == JsonValueKind.Object)
                    {
                        TryGetString(uEl, "username", out un);
                        TryGetString(uEl, "role", out role);
                    }
                    _server.UpdateAuthFromWeb(at, rt ?? string.Empty, un ?? string.Empty, role ?? string.Empty);
                    _ = InstallAuthUserScriptAsync();
                }
                break;

            case "quitApp":
            case "detachAndQuit":
                _quitCallback();
                break;

            case "openLog":
                OpenLogFile();
                break;

            case "openRepo":
                OpenRepoFolder();
                break;

            case "chooseRepo":
                ChooseRepoFolder();
                break;

            case "refreshNative":
                _server.PollNow(forceQuote: true);
                break;

            case "clearUnread":
                _server.ClearUnread();
                break;

            case "setTab":
                if (TryGetString(body, "tab", out var tabName))
                {
                    _server.SetViewingAlertsTab(tabName == "alerts" && Visible);
                }
                break;

            case "setTheme":
                if (TryGetString(body, "theme", out var theme))
                {
                    _isDarkTheme = theme != "light";
                    ApplyPanelChrome();
                }
                break;

            case "setPref":
                if (TryGetString(body, "key", out var key)
                    && body.TryGetProperty("value", out var valEl)
                    && (valEl.ValueKind == JsonValueKind.True || valEl.ValueKind == JsonValueKind.False))
                {
                    ApplyPref(key!, valEl.GetBoolean());
                }
                break;

            case "testNotification":
                _notifyCallback(
                    "AIStock4A 测试通知",
                    "桌面弹窗通知已就绪；盘中触发新买卖点时会自动提醒，点击可直达浏览器。",
                    "/?tab=focus",
                    true);
                break;

            case "openNotificationSettings":
                OpenExternalUrl("ms-settings:notifications");
                break;
        }
    }

    private async Task HandleLoginAsync(string username, string password)
    {
        var (ok, err) = await _server.LoginAsync(username, password);
        if (!ok)
        {
            var lit = JsonSerializer.Serialize(err ?? "登录失败，请重试");
            EvalJs($"window.__onLoginError && window.__onLoginError({lit});");
        }
    }

    public void ApplyPref(string key, bool value)
    {
        switch (key)
        {
            case "launchAtLogin":
                StartupManager.SetEnabled(value);
                break;
            case "preventIdleSleep":
                _prefs.PreventIdleSleep = value;
                _server.UpdateSleepAssertion();
                break;
            case "desktopNotifications":
                _prefs.DesktopNotifications = value;
                break;
            case "showIndexInMenuBar":
                _prefs.ShowIndexInMenuBar = value;
                if (value && _server.LiveQuote == null)
                {
                    _server.PollNow(forceQuote: true);
                }
                break;
        }
        _updateTrayCallback();
        PushNativeState();
    }

    public void PushNativeState()
    {
        if (!_webReady || !_webViewReady) return;
        var json = JsonSerializer.Serialize(_server.StatePayload());
        EvalJs($"window.__onNativeState && window.__onNativeState({json});");
    }

    private void SwitchWebTab(string tab)
    {
        if (tab is not ("market" or "alerts" or "portfolio" or "news" or "service")) return;
        EvalJs($"window.__onSwitchTab && window.__onSwitchTab('{tab}');");
    }

    private void EvalJs(string script)
    {
        if (!_webViewReady) return;
        try
        {
            _ = _webView.CoreWebView2.ExecuteScriptAsync(script);
        }
        catch
        {
            // Ignore if WebView2 is disposed.
        }
    }

    public void OpenExternalPath(string path)
    {
        if (string.IsNullOrWhiteSpace(path) || !path.StartsWith('/')) return;
        OpenExternalUrl(_server.Endpoint.BaseUrl + path);
    }

    public void OpenExternalUrl(string url)
    {
        if (string.IsNullOrWhiteSpace(url)) return;
        var okScheme = url.StartsWith("http://", StringComparison.OrdinalIgnoreCase)
                       || url.StartsWith("https://", StringComparison.OrdinalIgnoreCase)
                       || url.StartsWith("ms-settings:", StringComparison.OrdinalIgnoreCase);
        if (!okScheme) return;
        try
        {
            Process.Start(new ProcessStartInfo { FileName = url, UseShellExecute = true });
        }
        catch
        {
            // Ignore shell open error.
        }
        HidePopover();
    }

    public void OpenLogFile()
    {
        var path = _server.LogFilePath;
        if (string.IsNullOrWhiteSpace(path)) return;
        try
        {
            var dir = Path.GetDirectoryName(path);
            if (!string.IsNullOrWhiteSpace(dir)) Directory.CreateDirectory(dir);
            if (!File.Exists(path)) File.WriteAllText(path, string.Empty, Encoding.UTF8);
            Process.Start(new ProcessStartInfo { FileName = path, UseShellExecute = true });
        }
        catch
        {
            // Ignore.
        }
        HidePopover();
    }

    public void OpenRepoFolder()
    {
        if (string.IsNullOrWhiteSpace(_server.RepoPath) || !Directory.Exists(_server.RepoPath)) return;
        try
        {
            Process.Start(new ProcessStartInfo { FileName = _server.RepoPath, UseShellExecute = true });
        }
        catch
        {
            // Ignore.
        }
        HidePopover();
    }

    public void ChooseRepoFolder()
    {
        HidePopover();
        using var dlg = new FolderBrowserDialog
        {
            Description = "选择 AIStock4A 项目根目录（需包含 backend\\main.py）",
            UseDescriptionForTitle = true,
            ShowNewFolderButton = false
        };
        if (dlg.ShowDialog() == DialogResult.OK && !string.IsNullOrWhiteSpace(dlg.SelectedPath))
        {
            if (RepoLocator.IsValidRepo(dlg.SelectedPath))
            {
                _webLoadedRemote = false;
                _webReady = false;
                _lastFallbackSignature = null;
                _server.SetRepoPath(dlg.SelectedPath);
            }
            else
            {
                MessageBox.Show(
                    "所选目录中未找到 backend\\main.py。",
                    "目录无效",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Warning);
            }
        }
    }

    private void RenderFallbackPage()
    {
        if (!_webViewReady) return;

        var themeAttr = _isDarkTheme ? "dark" : "light";
        const string baseCss = """
            *{box-sizing:border-box;margin:0;padding:0}
            html[data-theme="dark"]{--bg:#121210;--panel:#161613;--panel2:#1f1e19;--line:#25231e;--line-strong:#3d3930;--text:#f3efe6;--muted:#a8a090;--up:#ef6c59;--down:#4ab888;--action:#f3efe6;--action-ink:#121210}
            html[data-theme="light"]{--bg:#f6f3ec;--panel:#faf8f2;--panel2:#eeeae0;--line:#ddd7c9;--line-strong:#686154;--text:#161512;--muted:#5d574c;--up:#b42318;--down:#126b48;--action:#161512;--action-ink:#faf8f2}
            body{position:relative;height:100vh;background:var(--bg);color:var(--text);font-family:"Segoe UI","Microsoft YaHei UI",sans-serif;display:flex;flex-direction:column;justify-content:center;align-items:center;padding:28px;text-align:center;overflow:hidden}
            .hex-bg{position:fixed;inset:0;pointer-events:none;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='52' height='90' viewBox='0 0 52 90'%3E%3Cpath d='M26 0L52 15V45L26 60L0 45V15Z M26 90L52 75V45 M0 45V75L26 90' fill='none' stroke='%238a8272' stroke-opacity='0.2' stroke-width='0.9'/%3E%3C/svg%3E");background-size:52px 90px;mask-image:radial-gradient(circle at 50% 45%,rgba(0,0,0,.85) 0%,rgba(0,0,0,.22) 45%,transparent 75%)}
            .wrap{position:relative;z-index:1;width:100%;max-width:340px;display:flex;flex-direction:column;align-items:center}
            .eyebrow{font-size:10.5px;letter-spacing:.22em;color:var(--muted);margin-bottom:6px}
            .brand{font-family:"Segoe UI","Microsoft YaHei UI",sans-serif;font-size:24px;font-weight:700;letter-spacing:-.025em;line-height:1;margin-bottom:14px}
            .brand span{color:var(--up)}
            .candles{display:flex;align-items:flex-end;gap:5px;height:32px;margin:4px 0 14px}
            .c{position:relative;display:flex;align-items:center;justify-content:center;width:4.5px}
            .c::before{content:'';position:absolute;top:0;bottom:0;width:1px;background:currentColor;opacity:.34}
            .c i{position:relative;display:block;width:100%;border-radius:1px;background:currentColor;transform-origin:center center;animation:cp 1.2s cubic-bezier(.45,.05,.55,.95) infinite}
            .c.up{color:var(--up)}.c.dn{color:var(--down)}
            @keyframes cp{0%,100%{transform:scaleY(.36);opacity:.42}45%{transform:scaleY(1);opacity:1}}
            h2{font-family:"Segoe UI","Microsoft YaHei UI",sans-serif;font-size:16px;font-weight:700;margin-bottom:6px}
            p{font-size:12px;color:var(--muted);line-height:1.58;max-width:320px}
            pre{margin-top:12px;width:100%;max-height:164px;overflow:auto;text-align:left;background:var(--panel);border:1px solid var(--line);border-radius:2px;padding:9px;font-size:10.5px;line-height:1.48;color:var(--muted);white-space:pre-wrap;word-break:break-all;font-family:Consolas,monospace}
            .form{width:100%;max-width:300px;margin-top:14px;text-align:left;display:flex;flex-direction:column;gap:9px}
            label{display:flex;flex-direction:column;gap:4px;font-size:11.5px;color:var(--muted)}
            input{height:34px;padding:0 10px;border-radius:2px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:12.5px;outline:none;width:100%}
            input:focus{border-color:var(--line-strong)}
            .err{min-height:16px;font-size:11.5px;color:var(--up);line-height:1.4;text-align:left}
            .btns{display:flex;flex-wrap:wrap;justify-content:center;gap:7px;margin-top:14px}
            button{height:30px;padding:0 12px;border-radius:2px;border:1px solid var(--line);background:var(--panel);color:var(--text);font-size:12px;cursor:pointer}
            button:hover{background:var(--panel2);border-color:var(--line-strong)}
            button.primary{background:var(--action);border-color:var(--action);color:var(--action-ink);font-weight:600}
            button.full{width:100%;height:34px}
            button:disabled{opacity:.55;cursor:wait}
            button.danger{color:var(--up)}
            """;

        const string logoSvg = "<div class=\"eyebrow\">量化投研简报</div><div class=\"brand\">AIStock<span>4A</span></div>";
        const string candleLoader = """
            <div class="candles" aria-hidden="true">
              <span class="c dn" style="height:18px"><i style="height:9px;animation-delay:0ms"></i></span>
              <span class="c up" style="height:22px"><i style="height:12px;animation-delay:110ms"></i></span>
              <span class="c dn" style="height:17px"><i style="height:8px;animation-delay:220ms"></i></span>
              <span class="c up" style="height:25px"><i style="height:14px;animation-delay:330ms"></i></span>
              <span class="c up" style="height:29px"><i style="height:16px;animation-delay:440ms"></i></span>
            </div>
            """;

        string modeTag;
        string bodyHtml;
        string extraJs;

        if (_showingServerConfig)
        {
            var currentUrl = _prefs.ResolvedRemoteUrl ?? string.Empty;
            modeTag = $"cfg|{currentUrl}";
            var switchLocalBtn = _server.IsRemote
                ? "<button onclick=\"send('saveServerConfig',{url:''})\">切回本地模式</button>"
                : string.Empty;
            bodyHtml = $"""
                {logoSvg}
                <h2>配置服务器地址</h2>
                <p>填写云端 HTTPS 地址（如 https://1.2.3.4:18443）。使用自签证书前请先双击根证书安装到「受信任的根证书颁发机构」；留空则切回本地模式。</p>
                <form class="form" id="cfgForm">
                  <label>远程服务器 URL
                    <input id="srvUrl" type="text" placeholder="https://公网IP:18443" value="{EscapeHtml(currentUrl)}" autocomplete="off" spellcheck="false" />
                  </label>
                  <div class="err" id="srvErr"></div>
                  <button type="submit" class="primary full">保存并连接</button>
                </form>
                <div class="btns">
                  {switchLocalBtn}
                  <button onclick="send('cancelServerConfig')">取消</button>
                </div>
                """;
            extraJs = """
                setTimeout(function(){var el=document.getElementById('srvUrl');if(el){el.focus();el.select();}},40);
                document.getElementById('cfgForm').addEventListener('submit',function(e){
                  e.preventDefault();
                  var v=(document.getElementById('srvUrl').value||'').trim();
                  document.getElementById('srvErr').textContent='';
                  send('saveServerConfig',{url:v});
                });
                window.__onServerConfigError=function(m){document.getElementById('srvErr').textContent=m||'地址格式无效';};
                """;
        }
        else if (_server.Status == ServerStatus.AuthRequired)
        {
            modeTag = $"auth|{_server.Endpoint.BaseUrl}";
            var subtitle = _server.IsRemote
                ? $"远程服务：{_server.Endpoint.DisplayLabel}"
                : $"本地服务：{_server.Endpoint.DisplayLabel}";
            bodyHtml = $"""
                {logoSvg}
                <h2>登录 AIStock4A</h2>
                <p>{EscapeHtml(subtitle)}</p>
                <form class="form" id="loginForm">
                  <label>用户名
                    <input id="loginUser" type="text" value="admin" placeholder="用户名" autocomplete="username" required />
                  </label>
                  <label>密码
                    <input id="loginPass" type="password" placeholder="请输入密码" autocomplete="current-password" required />
                  </label>
                  <div class="err" id="loginErr"></div>
                  <button type="submit" class="primary full" id="loginBtn">登录</button>
                </form>
                <div class="btns">
                  <button onclick="send('openServerConfig')">更换服务器</button>
                  <button class="danger" onclick="send('quitApp')">退出</button>
                </div>
                """;
            extraJs = """
                setTimeout(function(){var el=document.getElementById('loginPass');if(el)el.focus();},40);
                document.getElementById('loginForm').addEventListener('submit',function(e){
                  e.preventDefault();
                  var u=(document.getElementById('loginUser').value||'').trim();
                  var p=document.getElementById('loginPass').value||'';
                  var btn=document.getElementById('loginBtn');
                  document.getElementById('loginErr').textContent='';
                  btn.disabled=true;btn.textContent='登录中…';
                  send('login',{username:u,password:p});
                });
                window.__onLoginError=function(m){
                  var btn=document.getElementById('loginBtn');
                  if(btn){btn.disabled=false;btn.textContent='登录';}
                  var err=document.getElementById('loginErr');
                  if(err)err.textContent=m||'登录失败，请重试';
                };
                """;
        }
        else
        {
            var isErr = _server.Status == ServerStatus.Error || _server.Status == ServerStatus.Stopped;
            var title = isErr
                ? (_server.IsRemote ? "无法连接远程服务" : "AIStock4A 启动失败")
                : (_server.IsRemote ? "正在连接 AIStock4A…" : "正在启动 AIStock4A…");
            var detail = isErr
                ? (_server.LastError ?? (_server.IsRemote ? $"无法连接到 {_server.Endpoint.BaseUrl}。" : "无法连接到本地服务。"))
                : (_server.IsRemote
                    ? $"正在连接远程服务（{_server.Endpoint.BaseUrl}），就绪后将自动加载面板。"
                    : $"正在后台拉起本地服务（{_server.Endpoint.BaseUrl}），就绪后将自动加载面板。");
            var tail = (isErr && !_server.IsRemote) ? _server.ReadLogTail(1800) : string.Empty;
            modeTag = $"{_server.Status}|{_server.IsRemote}|{_server.Endpoint.BaseUrl}|{detail}|{tail.Length}";

            var retryBtn = isErr
                ? $"<button class=\"primary\" onclick=\"send('startServer')\">{(_server.IsRemote ? "重试连接" : "重试启动")}</button>"
                : string.Empty;
            var localBtns = _server.IsRemote
                ? string.Empty
                : "<button onclick=\"send('openLog')\">查看日志</button><button onclick=\"send('chooseRepo')\">指定项目目录</button>";

            bodyHtml = $"""
                {logoSvg}
                {(isErr ? string.Empty : candleLoader)}
                <h2>{EscapeHtml(title)}</h2>
                <p>{EscapeHtml(detail)}</p>
                {(string.IsNullOrEmpty(tail) ? string.Empty : $"<pre>{EscapeHtml(tail)}</pre>")}
                <div class="btns">
                  {retryBtn}
                  <button onclick="send('openServerConfig')">配置服务器</button>
                  {localBtns}
                  <button class="danger" onclick="send('quitApp')">退出</button>
                </div>
                """;
            extraJs = string.Empty;
        }

        var fullSig = $"{themeAttr}|{modeTag}";
        if (_lastFallbackSignature == fullSig && !_webLoadedRemote)
        {
            HideLoadingOverlay();
            return;
        }
        _lastFallbackSignature = fullSig;

        var html = $$"""
            <!DOCTYPE html>
            <html lang="zh-CN" data-theme="{{themeAttr}}"><head><meta charset="utf-8"><style>{{baseCss}}</style></head><body>
            <div class="hex-bg" aria-hidden="true"></div>
            <div class="wrap">
            {{bodyHtml}}
            </div>
            <script>
            function send(a,extra){
              var msg=Object.assign({action:a},extra||{});
              window.chrome&&window.chrome.webview&&window.chrome.webview.postMessage(msg);
            }
            {{extraJs}}
            </script></body></html>
            """;
        _webView.CoreWebView2.NavigateToString(html);
    }

    private static string EscapeHtml(string s) =>
        s.Replace("&", "&amp;")
            .Replace("<", "&lt;")
            .Replace(">", "&gt;")
            .Replace("\"", "&quot;");

    private static bool TryGetString(JsonElement obj, string prop, out string? value)
    {
        if (obj.TryGetProperty(prop, out var el) && el.ValueKind == JsonValueKind.String)
        {
            value = el.GetString();
            return true;
        }
        value = null;
        return false;
    }
}
