using System.Drawing.Drawing2D;
using System.IO.Pipes;
using System.Runtime.InteropServices;

namespace AIStock4A;

internal sealed class TrayApplicationContext : ApplicationContext
{
    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool DestroyIcon(IntPtr hIcon);

    private readonly AppPreferences _prefs = new();
    private readonly ServerManager _server;
    private readonly PopoverForm _popover;
    private readonly NotifyIcon _trayIcon;
    private readonly ContextMenuStrip _menu;
    private readonly CancellationTokenSource _pipeCts = new();

    private Icon? _currentIcon;
    private string _lastBalloonPath = "/";

    public TrayApplicationContext()
    {
        _server = new ServerManager(_prefs);
        _popover = new PopoverForm(
            _prefs,
            _server,
            ShowBalloonNotification,
            QuitApplication,
            UpdateTrayVisuals);

        _menu = new ContextMenuStrip();
        _menu.Opening += (_, _) => RebuildContextMenu();

        _trayIcon = new NotifyIcon
        {
            Visible = true,
            ContextMenuStrip = _menu,
            Text = AppConstants.AppName
        };
        _trayIcon.MouseUp += OnTrayMouseUp;
        _trayIcon.BalloonTipClicked += (_, _) =>
        {
            _server.ClearUnread();
            _popover.OpenExternalPath(_lastBalloonPath);
        };

        BindServerEvents();
        UpdateTrayVisuals();
        StartSingleInstancePipeListener();

        _server.Start();
    }

    private void BindServerEvents()
    {
        _server.OnStateChange += () =>
        {
            UpdateTrayVisuals();
            _popover.OnServerStateChanged();
        };
        _server.OnAuthChange += () => _popover.OnServerAuthChanged();
        _server.OnServerReady += () => _popover.OnServerReady();
        _server.OnNewAlerts += items =>
        {
            if (!_prefs.DesktopNotifications || items.Count == 0) return;
            var first = items[0];
            var sideTag = first.Side == "buy" ? "买点" : first.Side == "sell" ? "卖点/止损" : "提醒";
            var gradeTag = string.IsNullOrEmpty(first.Grade) ? string.Empty : $"[{first.Grade}档] ";
            if (items.Count == 1)
            {
                var detail = string.IsNullOrEmpty(first.Label) ? first.Reason : first.Label;
                var body = first.PriceText == "—" ? detail : $"现价 {first.PriceText} · {detail}";
                ShowBalloonNotification($"AIStock4A · {sideTag} {gradeTag}{first.Name}", body, first.TargetPath, false);
            }
            else
            {
                var names = string.Join("、", items.Take(3).Select(i => i.Name));
                var extra = items.Count > 3 ? $" 等 {items.Count} 条" : string.Empty;
                ShowBalloonNotification(
                    $"AIStock4A · 新增 {items.Count} 条盘中提醒",
                    $"{names}{extra}，点击打开完整关注页面查看。",
                    "/?tab=focus",
                    false);
            }
        };
    }

    private void OnTrayMouseUp(object? sender, MouseEventArgs e)
    {
        if (e.Button != MouseButtons.Left) return;

        if (_popover.Visible)
        {
            _popover.HidePopover();
            return;
        }

        // Prevent immediate re-open when clicking the tray icon caused Deactivate just milliseconds ago.
        if ((DateTime.UtcNow - _popover.LastHiddenAtUtc).TotalMilliseconds < 280)
        {
            return;
        }

        _popover.ShowAnchored(Cursor.Position);
    }

    private void UpdateTrayVisuals()
    {
        // 1. Update tray icon badge
        var nextIcon = RenderTrayIcon();
        var prev = _currentIcon;
        _currentIcon = nextIcon;
        _trayIcon.Icon = nextIcon;
        prev?.Dispose();

        // 2. Update tooltip (Windows NotifyIcon.Text hard limit is 127 characters)
        var parts = new List<string> { AppConstants.AppName };
        switch (_server.Status)
        {
            case ServerStatus.Running:
                parts.Add(_server.IsRemote
                    ? $"远程 {_server.Endpoint.DisplayLabel}"
                    : (_server.AttachedExternal ? $"已接管 :{_server.Endpoint.Port}" : $"运行中 :{_server.Endpoint.Port}"));
                if (_prefs.ShowIndexInMenuBar && _server.LiveQuote != null)
                {
                    var q = _server.LiveQuote;
                    var sign = q.Chg > 0 ? "+" : string.Empty;
                    parts.Add($"上证 {q.Price:0.00} ({sign}{q.Chg:0.00}%)");
                }
                if (_server.UnreadCount > 0) parts.Add($"未读 {_server.UnreadCount}");
                else if (_server.Stale) parts.Add("代码已更新");
                break;
            case ServerStatus.Starting:
                parts.Add(_server.IsRemote ? "连接远程中…" : "启动后端中…");
                break;
            case ServerStatus.AuthRequired:
                parts.Add($"未登录 ({_server.Endpoint.DisplayLabel})");
                break;
            case ServerStatus.Error:
                parts.Add("服务异常");
                break;
            case ServerStatus.Stopped:
                parts.Add("已停止");
                break;
        }

        var tip = string.Join(" · ", parts);
        if (tip.Length > 127) tip = tip[..126] + "…";
        _trayIcon.Text = tip;
    }

    private Icon RenderTrayIcon()
    {
        using var bmp = new Bitmap(32, 32);
        using var g = Graphics.FromImage(bmp);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.Clear(Color.Transparent);

        // Dark rounded tile background
        using (var path = CreateRoundedRect(new Rectangle(2, 2, 28, 28), 7))
        using (var bgBrush = new SolidBrush(Color.FromArgb(20, 24, 33)))
        using (var borderPen = new Pen(Color.FromArgb(76, 86, 106), 1.5f))
        {
            g.FillPath(bgBrush, path);
            g.DrawPath(borderPen, path);
        }

        // Trend polyline color reflects SSE index or status
        var lineColor = Color.FromArgb(239, 68, 68); // default A-share red
        if (_server.Status == ServerStatus.Error || _server.Status == ServerStatus.Stopped || _server.Status == ServerStatus.AuthRequired)
        {
            lineColor = Color.FromArgb(245, 166, 35);
        }
        else if (_server.Status == ServerStatus.Running && _server.LiveQuote != null && _server.LiveQuote.Chg < 0)
        {
            lineColor = Color.FromArgb(46, 204, 113); // A-share green
        }

        using (var linePen = new Pen(lineColor, 2.8f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round })
        {
            g.DrawLines(linePen, new[]
            {
                new PointF(7f, 21f),
                new PointF(13f, 15f),
                new PointF(17.5f, 18.5f),
                new PointF(25f, 10.5f)
            });
        }

        // Unread red dot or stale/sync amber dot in top-right
        if (_server.UnreadCount > 0)
        {
            using var dotBrush = new SolidBrush(Color.FromArgb(240, 82, 82));
            using var ringPen = new Pen(Color.FromArgb(20, 24, 33), 1.5f);
            g.FillEllipse(dotBrush, 21, 2, 9, 9);
            g.DrawEllipse(ringPen, 21, 2, 9, 9);
        }
        else if (_server.Stale || _server.IsSyncRunning)
        {
            using var dotBrush = new SolidBrush(Color.FromArgb(245, 166, 35));
            using var ringPen = new Pen(Color.FromArgb(20, 24, 33), 1.5f);
            g.FillEllipse(dotBrush, 22, 3, 8, 8);
            g.DrawEllipse(ringPen, 22, 3, 8, 8);
        }

        var hIcon = bmp.GetHicon();
        try
        {
            return (Icon)Icon.FromHandle(hIcon).Clone();
        }
        finally
        {
            DestroyIcon(hIcon);
        }
    }

    private static GraphicsPath CreateRoundedRect(Rectangle bounds, int radius)
    {
        var d = radius * 2;
        var path = new GraphicsPath();
        path.AddArc(bounds.X, bounds.Y, d, d, 180, 90);
        path.AddArc(bounds.Right - d, bounds.Y, d, d, 270, 90);
        path.AddArc(bounds.Right - d, bounds.Bottom - d, d, d, 0, 90);
        path.AddArc(bounds.X, bounds.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    private void RebuildContextMenu()
    {
        _menu.Items.Clear();

        var statusLabel = _server.Status switch
        {
            ServerStatus.Running when _server.IsRemote => $"AIStock4A · 远程 ({_server.Endpoint.DisplayLabel})",
            ServerStatus.Running => _server.AttachedExternal
                ? $"AIStock4A · 已接管 (:{_server.Endpoint.Port})"
                : $"AIStock4A · 运行中 (:{_server.Endpoint.Port})",
            ServerStatus.Starting => _server.IsRemote ? "AIStock4A · 连接中…" : "AIStock4A · 启动中…",
            ServerStatus.AuthRequired => $"AIStock4A · 未登录 ({_server.Endpoint.DisplayLabel})",
            ServerStatus.Error => "AIStock4A · 服务异常",
            _ => "AIStock4A · 已停止"
        };

        var header = new ToolStripMenuItem(statusLabel) { Enabled = false };
        _menu.Items.Add(header);
        _menu.Items.Add(new ToolStripSeparator());

        _menu.Items.Add("打开完整应用", null, (_, _) => _popover.OpenExternalPath("/"));
        _menu.Items.Add("显示快捷面板", null, (_, _) => _popover.ShowAnchored(null));
        _menu.Items.Add(new ToolStripSeparator());

        _menu.Items.Add("刷新数据", null, (_, _) =>
        {
            _server.PollNow(forceQuote: true);
            _popover.RefreshWebIfReady();
        });

        var syncItem = new ToolStripMenuItem(_server.IsSyncRunning ? "数据同步进行中…" : "快速同步行情")
        {
            Enabled = _server.Status == ServerStatus.Running && !_server.IsSyncRunning
        };
        syncItem.Click += async (_, _) =>
        {
            var (started, reason) = await _server.TriggerQuickSyncAsync("quick");
            if (!started && !string.IsNullOrWhiteSpace(reason))
            {
                ShowBalloonNotification("AIStock4A", reason, "/", true);
            }
        };
        _menu.Items.Add(syncItem);

        if (_server.IsRemote)
        {
            _menu.Items.Add("重新连接远程服务", null, (_, _) => _popover.HandleRestart());
        }
        else
        {
            var restartItem = new ToolStripMenuItem("重启后台服务") { Enabled = !_server.AttachedExternal };
            restartItem.Click += (_, _) => _popover.HandleRestart();
            _menu.Items.Add(restartItem);
        }

        _menu.Items.Add(new ToolStripSeparator());

        var launchItem = new ToolStripMenuItem("开机自动启动") { Checked = StartupManager.IsEnabled };
        launchItem.Click += (_, _) => _popover.ApplyPref("launchAtLogin", !StartupManager.IsEnabled);
        _menu.Items.Add(launchItem);

        if (!_server.IsRemote)
        {
            var sleepItem = new ToolStripMenuItem("锁屏保活（防空闲睡眠）") { Checked = _prefs.PreventIdleSleep };
            sleepItem.Click += (_, _) => _popover.ApplyPref("preventIdleSleep", !_prefs.PreventIdleSleep);
            _menu.Items.Add(sleepItem);
        }

        var notifItem = new ToolStripMenuItem("桌面弹窗通知") { Checked = _prefs.DesktopNotifications };
        notifItem.Click += (_, _) => _popover.ApplyPref("desktopNotifications", !_prefs.DesktopNotifications);
        _menu.Items.Add(notifItem);

        var idxItem = new ToolStripMenuItem("托盘提示显示上证涨跌幅") { Checked = _prefs.ShowIndexInMenuBar };
        idxItem.Click += (_, _) => _popover.ApplyPref("showIndexInMenuBar", !_prefs.ShowIndexInMenuBar);
        _menu.Items.Add(idxItem);

        _menu.Items.Add(new ToolStripSeparator());

        _menu.Items.Add("配置远程服务器…", null, (_, _) => _popover.OpenServerConfig());
        if (!string.IsNullOrWhiteSpace(_server.AuthSession?.Username))
        {
            _menu.Items.Add($"退出登录（{_server.AuthSession.Username}）", null, (_, _) => _popover.HandleLogout());
        }
        if (!_server.IsRemote)
        {
            _menu.Items.Add("查看运行日志", null, (_, _) => _popover.OpenLogFile());
            _menu.Items.Add("打开项目目录", null, (_, _) => _popover.OpenRepoFolder());
            _menu.Items.Add("重新指定项目目录…", null, (_, _) => _popover.ChooseRepoFolder());
        }

        _menu.Items.Add(new ToolStripSeparator());
        var quitTitle = (!_server.IsRemote && _server.AttachedExternal)
            ? "退出图标（保留外部服务）"
            : "退出 AIStock4A";
        _menu.Items.Add(quitTitle, null, (_, _) => QuitApplication());
    }

    private void ShowBalloonNotification(string title, string body, string path, bool force)
    {
        if (!force && !_prefs.DesktopNotifications) return;
        _lastBalloonPath = string.IsNullOrWhiteSpace(path) ? "/" : path;
        _trayIcon.BalloonTipTitle = string.IsNullOrWhiteSpace(title) ? AppConstants.AppName : title;
        _trayIcon.BalloonTipText = string.IsNullOrWhiteSpace(body) ? "点击查看详情" : body;
        _trayIcon.BalloonTipIcon = ToolTipIcon.Info;
        _trayIcon.ShowBalloonTip(5000);
    }

    private void StartSingleInstancePipeListener()
    {
        _ = Task.Run(async () =>
        {
            while (!_pipeCts.IsCancellationRequested)
            {
                try
                {
                    await using var server = new NamedPipeServerStream(
                        AppConstants.SingleInstancePipe,
                        PipeDirection.In,
                        1,
                        PipeTransmissionMode.Byte,
                        PipeOptions.Asynchronous);
                    await server.WaitForConnectionAsync(_pipeCts.Token);
                    using var reader = new StreamReader(server);
                    var line = await reader.ReadLineAsync(_pipeCts.Token);
                    if (string.Equals(line?.Trim(), "SHOW", StringComparison.OrdinalIgnoreCase))
                    {
                        if (_popover.IsHandleCreated)
                        {
                            _popover.BeginInvoke(() => _popover.ShowAnchored(null));
                        }
                    }
                }
                catch (OperationCanceledException)
                {
                    break;
                }
                catch
                {
                    await Task.Delay(300, _pipeCts.Token);
                }
            }
        });
    }

    private void QuitApplication()
    {
        try { _pipeCts.Cancel(); } catch { }
        _trayIcon.Visible = false;
        _trayIcon.Dispose();
        _currentIcon?.Dispose();
        _popover.Dispose();
        _server.Dispose();
        ExitThread();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            try { _pipeCts.Cancel(); } catch { }
            _pipeCts.Dispose();
            _trayIcon.Dispose();
            _currentIcon?.Dispose();
            _menu.Dispose();
            _popover.Dispose();
            _server.Dispose();
        }
        base.Dispose(disposing);
    }
}
