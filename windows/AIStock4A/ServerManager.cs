using System.Diagnostics;
using System.Net;
using System.Net.Http.Headers;
using System.Security.Authentication;
using System.Text;
using System.Text.Json;

namespace AIStock4A;

internal enum ServerStatus
{
    Starting,
    Running,
    AuthRequired,
    Error,
    Stopped
}

internal sealed record LiveIndexQuote(
    string Code,
    string Name,
    double Price,
    double Chg,
    string Time,
    bool IsLive);

internal sealed record IntradayAlertItem(
    string Key,
    string Time,
    string Side,
    string Group,
    string GroupLabel,
    string Code,
    string Name,
    string Grade,
    string PriceText,
    string Label,
    string Reason)
{
    public string TargetPath =>
        Code == "SUMMARY"
            ? "/?tab=market"
            : Group == "holding"
                ? $"/?hold={Uri.EscapeDataString(Code)}"
                : $"/?tab=focus&focus={Uri.EscapeDataString(Code)}";
}

internal sealed class ServerManager : IDisposable
{
    private readonly AppPreferences _prefs;
    private readonly SleepInhibitor _sleepInhibitor = new();
    private readonly HttpClient _http;
    private readonly System.Threading.Timer _pollTimer;
    private readonly SynchronizationContext? _uiCtx;
    private readonly object _logLock = new();
    private readonly object _refreshLock = new();

    private Process? _ownedProcess;
    private StreamWriter? _logWriter;
    private bool _intentionalStop;
    private bool _isStarting;
    private bool _viewingAlertsTab;
    private int _pollTickRunning;
    private Task<bool>? _refreshTask;
    private CancellationTokenSource _lifecycleCts = new();

    private DateTime _lastCalendarFetch = DateTime.MinValue;
    private DateTime _lastQuoteFetch = DateTime.MinValue;
    private DateTime _lastAlertsFetch = DateTime.MinValue;
    private HashSet<string> _nonTradingDates = new(StringComparer.Ordinal);
    private string? _calendarYear;

    public ServerStatus Status { get; private set; } = ServerStatus.Starting;
    public ServerEndpoint Endpoint { get; private set; }
    public bool IsRemote => Endpoint.IsRemote;
    public bool AttachedExternal { get; private set; }
    public string? RepoPath { get; private set; }
    public AuthSession? AuthSession { get; private set; }
    public bool AuthRequiredByServer { get; private set; }
    public string NotificationAuth { get; private set; } = "authorized";
    public int UnreadCount { get; private set; }
    public bool Stale { get; private set; }
    public string? StaleFile { get; private set; }
    public bool IsSyncRunning { get; private set; }
    public string? LastError { get; private set; }
    public LiveIndexQuote? LiveQuote { get; private set; }
    public int? OwnedPid => (_ownedProcess != null && !_ownedProcess.HasExited) ? _ownedProcess.Id : null;

    public string? LogFilePath =>
        string.IsNullOrWhiteSpace(RepoPath)
            ? null
            : Path.Combine(RepoPath, "backend", "data", "logs", "server.log");

    public event Action? OnStateChange;
    public event Action? OnAuthChange;
    public event Action? OnServerReady;
    public event Action<List<IntradayAlertItem>>? OnNewAlerts;

    public ServerManager(AppPreferences prefs)
    {
        _prefs = prefs;
        _uiCtx = SynchronizationContext.Current;
        Endpoint = ServerEndpoint.Local(AppConstants.DefaultHost, AppConstants.DefaultHost, AppConstants.DefaultPort);

        var handler = new HttpClientHandler
        {
            AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate
        };
        _http = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(10) };

        _pollTimer = new System.Threading.Timer(_ => _ = PollTickAsync(), null, Timeout.Infinite, Timeout.Infinite);
        ResolveEndpointAndAuth();
    }

    private void ResolveEndpointAndAuth()
    {
        var remoteRaw = _prefs.ResolvedRemoteUrl;
        var remoteEndpoint = ServerEndpoint.ParseRemote(remoteRaw);
        if (remoteEndpoint != null)
        {
            Endpoint = remoteEndpoint;
            RepoPath = null;
        }
        else
        {
            RepoPath = RepoLocator.Locate(_prefs);
            Endpoint = EnvReader.ResolveLocalEndpoint(RepoPath);
        }

        AuthSession = AuthTokenStore.Load(Endpoint.BaseUrl);
    }

    public void Start()
    {
        if (_isStarting) return;
        _isStarting = true;
        _intentionalStop = false;

        CancelLifecycle();
        var ct = _lifecycleCts.Token;

        ResolveEndpointAndAuth();
        AttachedExternal = false;
        LastError = null;
        Stale = false;
        StaleFile = null;
        LiveQuote = null;
        SetStatus(ServerStatus.Starting);
        UpdateSleepAssertion();

        if (IsRemote)
        {
            _ = ConnectRemoteAsync(ct);
        }
        else
        {
            _ = StartLocalAsync(ct);
        }
    }

    public void Restart()
    {
        StopOwned(wait: true);
        _isStarting = false;
        Start();
    }

    public void SetRemoteServerUrl(string rawUrl)
    {
        StopOwned(wait: true);
        _isStarting = false;
        var trimmed = (rawUrl ?? string.Empty).Trim();
        _prefs.RemoteServerUrl = trimmed; // "" forces local mode
        AuthRequiredByServer = false;
        UnreadCount = 0;
        Start();
    }

    public void SetRepoPath(string repoPath)
    {
        StopOwned(wait: true);
        _isStarting = false;
        _prefs.RepoPathOverride = repoPath;
        _prefs.RemoteServerUrl = string.Empty;
        Start();
    }

    public void StopOwned(bool wait = false)
    {
        _intentionalStop = true;
        CancelLifecycle();
        StopPolling();

        var proc = _ownedProcess;
        _ownedProcess = null;
        if (proc != null)
        {
            try
            {
                if (!proc.HasExited)
                {
                    proc.Kill(entireProcessTree: true);
                    if (wait) proc.WaitForExit(3000);
                }
            }
            catch
            {
                // Ignore if already exited.
            }
            finally
            {
                proc.Dispose();
            }
        }

        CloseLogWriter();
        _sleepInhibitor.SetActive(false);
    }

    public void UpdateSleepAssertion()
    {
        var shouldHold = !IsRemote
                         && _prefs.PreventIdleSleep
                         && (Status == ServerStatus.Running || Status == ServerStatus.Starting);
        _sleepInhibitor.SetActive(shouldHold);
    }

    public void SetNotificationAuth(string auth)
    {
        if (NotificationAuth == auth) return;
        NotificationAuth = auth;
        EmitStateChange();
    }

    public void SetViewingAlertsTab(bool viewing)
    {
        _viewingAlertsTab = viewing;
        if (viewing) ClearUnread();
    }

    public void ClearUnread()
    {
        if (UnreadCount == 0) return;
        UnreadCount = 0;
        EmitStateChange();
    }

    public void HandleWebAuthRequired()
    {
        if (Status == ServerStatus.AuthRequired) return;
        AuthRequiredByServer = true;
        AuthSession = null;
        AuthTokenStore.Clear(Endpoint.BaseUrl);
        SetStatus(ServerStatus.AuthRequired);
        EmitAuthChange();
    }

    public void UpdateAuthFromWeb(string accessToken, string refreshToken, string username, string role)
    {
        if (string.IsNullOrWhiteSpace(accessToken)) return;
        AuthSession = new AuthSession
        {
            AccessToken = accessToken,
            RefreshToken = string.IsNullOrWhiteSpace(refreshToken) ? (AuthSession?.RefreshToken ?? string.Empty) : refreshToken,
            Username = string.IsNullOrWhiteSpace(username) ? (AuthSession?.Username ?? string.Empty) : username,
            Role = string.IsNullOrWhiteSpace(role) ? (AuthSession?.Role ?? "admin") : role
        };
        AuthTokenStore.Save(Endpoint.BaseUrl, AuthSession);
        EmitStateChange();
    }

    public async Task<(bool Ok, string? Error)> LoginAsync(string username, string password)
    {
        var url = Endpoint.BaseUrl + "/api/auth/login";
        try
        {
            var body = JsonSerializer.Serialize(new { username, password });
            using var req = new HttpRequestMessage(HttpMethod.Post, url)
            {
                Content = new StringContent(body, Encoding.UTF8, "application/json")
            };
            using var resp = await _http.SendAsync(req);
            var text = await resp.Content.ReadAsStringAsync();

            if (!resp.IsSuccessStatusCode)
            {
                var err = ExtractErrorDetail(text) ?? $"登录失败（HTTP {(int)resp.StatusCode}）";
                return (false, err);
            }

            using var doc = JsonDocument.Parse(text);
            var root = doc.RootElement.TryGetProperty("data", out var dataEl) ? dataEl : doc.RootElement;
            var at = GetString(root, "access_token");
            if (string.IsNullOrWhiteSpace(at))
            {
                return (false, "服务器未返回有效令牌");
            }

            var rt = GetString(root, "refresh_token") ?? string.Empty;
            var un = username;
            var role = "admin";
            if (root.TryGetProperty("user", out var userEl) && userEl.ValueKind == JsonValueKind.Object)
            {
                un = GetString(userEl, "username") ?? un;
                role = GetString(userEl, "role") ?? role;
            }

            AuthSession = new AuthSession
            {
                AccessToken = at,
                RefreshToken = rt,
                Username = un,
                Role = role
            };
            AuthTokenStore.Save(Endpoint.BaseUrl, AuthSession);
            LastError = null;
            SetStatus(ServerStatus.Running);
            EmitAuthChange();
            EmitServerReady();
            StartPolling();
            PollNow(forceQuote: true);
            return (true, null);
        }
        catch (Exception ex)
        {
            return (false, FormatConnectionError(ex));
        }
    }

    public void Logout()
    {
        var token = AuthSession?.AccessToken;
        if (!string.IsNullOrWhiteSpace(token))
        {
            _ = Task.Run(async () =>
            {
                try
                {
                    using var req = new HttpRequestMessage(HttpMethod.Post, Endpoint.BaseUrl + "/api/auth/logout");
                    req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
                    await _http.SendAsync(req);
                }
                catch
                {
                    // Best-effort remote logout.
                }
            });
        }

        AuthSession = null;
        AuthTokenStore.Clear(Endpoint.BaseUrl);
        EmitAuthChange();

        if (AuthRequiredByServer)
        {
            SetStatus(ServerStatus.AuthRequired);
        }
        else
        {
            EmitStateChange();
        }
    }

    public void PollNow(bool forceQuote = false)
    {
        if (forceQuote)
        {
            _lastQuoteFetch = DateTime.MinValue;
            _lastAlertsFetch = DateTime.MinValue;
        }
        _ = PollTickAsync();
    }

    public async Task<(bool Started, string Reason)> TriggerQuickSyncAsync(string mode = "quick")
    {
        try
        {
            var body = JsonSerializer.Serialize(new { mode });
            var (statusCode, text) = await SendAuthorizedAsync(HttpMethod.Post, "/api/sync/run", body, timeoutSec: 10);
            if (statusCode == HttpStatusCode.Unauthorized)
            {
                return (false, "登录凭据已失效，请重新登录");
            }
            if ((int)statusCode < 200 || (int)statusCode >= 300 || string.IsNullOrWhiteSpace(text))
            {
                return (false, ExtractErrorDetail(text) ?? $"请求失败（HTTP {(int)statusCode}）");
            }

            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            var started = GetBool(data, "started") ?? false;
            var reason = GetString(data, "reason") ?? string.Empty;
            if (started)
            {
                IsSyncRunning = true;
                EmitStateChange();
            }
            return (started, reason);
        }
        catch (Exception ex)
        {
            return (false, FormatConnectionError(ex));
        }
    }

    public string ReadLogTail(int maxBytes = 1800)
    {
        var path = LogFilePath;
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return string.Empty;
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            var len = fs.Length;
            var toRead = (int)Math.Min(len, maxBytes);
            fs.Seek(len - toRead, SeekOrigin.Begin);
            var buf = new byte[toRead];
            var n = fs.Read(buf, 0, toRead);
            return Encoding.UTF8.GetString(buf, 0, n);
        }
        catch
        {
            return string.Empty;
        }
    }

    public Dictionary<string, object?> StatePayload()
    {
        var map = new Dictionary<string, object?>
        {
            ["platform"] = "windows",
            ["host"] = Endpoint.ConnectHost,
            ["port"] = Endpoint.Port,
            ["baseUrl"] = Endpoint.BaseUrl,
            ["status"] = Status switch
            {
                ServerStatus.Starting => "starting",
                ServerStatus.Running => "running",
                ServerStatus.AuthRequired => "authRequired",
                ServerStatus.Error => "error",
                _ => "stopped"
            },
            ["attachedExternal"] = AttachedExternal,
            ["isRemote"] = IsRemote,
            ["serverLabel"] = Endpoint.DisplayLabel,
            ["authRequired"] = AuthRequiredByServer,
            ["authUser"] = AuthSession?.Username ?? string.Empty,
            ["repoPath"] = RepoPath ?? string.Empty,
            ["appVersion"] = AppConstants.AppVersion,
            ["launchAtLogin"] = StartupManager.IsEnabled,
            ["desktopNotifications"] = _prefs.DesktopNotifications,
            ["notificationAuth"] = NotificationAuth,
            ["preventIdleSleep"] = _prefs.PreventIdleSleep,
            ["showIndexInMenuBar"] = _prefs.ShowIndexInMenuBar,
            ["unreadCount"] = UnreadCount,
            ["stale"] = Stale,
            ["staleFile"] = StaleFile ?? string.Empty,
            ["isSyncRunning"] = IsSyncRunning,
            ["lastError"] = LastError ?? string.Empty,
            ["ownedPid"] = OwnedPid
        };

        if (LiveQuote != null)
        {
            map["liveQuote"] = new Dictionary<string, object?>
            {
                ["code"] = LiveQuote.Code,
                ["name"] = LiveQuote.Name,
                ["price"] = LiveQuote.Price,
                ["chg"] = LiveQuote.Chg,
                ["time"] = LiveQuote.Time,
                ["isLive"] = LiveQuote.IsLive
            };
        }
        return map;
    }

    // ---- Startup Flows ----

    private async Task ConnectRemoteAsync(CancellationToken ct)
    {
        try
        {
            var probe = await ProbeHealthAsync(timeoutSec: 6, ct);
            if (ct.IsCancellationRequested) return;
            _isStarting = false;

            if (!probe.Ok)
            {
                LastError = probe.Error ?? $"无法连接到远程服务 {Endpoint.BaseUrl}";
                SetStatus(ServerStatus.Error);
                return;
            }

            ApplyHealthInfo(probe);
            if (AuthRequiredByServer)
            {
                var authed = await VerifyOrRefreshAuthAsync(ct);
                if (ct.IsCancellationRequested) return;
                if (!authed)
                {
                    SetStatus(ServerStatus.AuthRequired);
                    return;
                }
            }

            SetStatus(ServerStatus.Running);
            EmitServerReady();
            StartPolling();
            PollNow(forceQuote: true);
        }
        catch (OperationCanceledException)
        {
            _isStarting = false;
        }
        catch (Exception ex)
        {
            _isStarting = false;
            LastError = FormatConnectionError(ex);
            SetStatus(ServerStatus.Error);
        }
    }

    private async Task StartLocalAsync(CancellationToken ct)
    {
        try
        {
            // 1. Check if an external backend is already running on this endpoint
            var firstProbe = await ProbeHealthAsync(timeoutSec: 2, ct);
            if (ct.IsCancellationRequested) return;
            if (firstProbe.Ok)
            {
                AttachedExternal = true;
                _isStarting = false;
                ApplyHealthInfo(firstProbe);
                if (AuthRequiredByServer && !await VerifyOrRefreshAuthAsync(ct))
                {
                    SetStatus(ServerStatus.AuthRequired);
                    return;
                }
                SetStatus(ServerStatus.Running);
                EmitServerReady();
                StartPolling();
                PollNow(forceQuote: true);
                return;
            }

            // 2. Locate repo & Python
            if (string.IsNullOrWhiteSpace(RepoPath) || !RepoLocator.IsValidRepo(RepoPath))
            {
                _isStarting = false;
                LastError = "未找到 AIStock4A 项目目录（缺少 backend\\main.py），请点击「指定项目目录」或「配置服务器」。";
                SetStatus(ServerStatus.Error);
                return;
            }

            var py = PythonLocator.Locate(RepoPath);
            if (py == null)
            {
                _isStarting = false;
                LastError = "未找到 Python 环境（.venv\\Scripts\\python.exe 或系统 python），请先运行 start.bat 初始化虚拟环境。";
                SetStatus(ServerStatus.Error);
                return;
            }

            // 3. Spawn uvicorn hidden
            SpawnLocalBackend(RepoPath, py.Value.Executable, py.Value.PrefixArgs);

            // 4. Wait up to 35 seconds for /api/health
            var deadline = DateTime.UtcNow.AddSeconds(35);
            while (DateTime.UtcNow < deadline && !ct.IsCancellationRequested)
            {
                if (_ownedProcess == null || _ownedProcess.HasExited)
                {
                    _isStarting = false;
                    var code = _ownedProcess?.ExitCode ?? -1;
                    LastError = $"本地后端进程已提前退出（退出码 {code}），请查看运行日志。";
                    SetStatus(ServerStatus.Error);
                    return;
                }

                var probe = await ProbeHealthAsync(timeoutSec: 2, ct);
                if (ct.IsCancellationRequested) return;
                if (probe.Ok)
                {
                    _isStarting = false;
                    ApplyHealthInfo(probe);
                    if (AuthRequiredByServer && !await VerifyOrRefreshAuthAsync(ct))
                    {
                        SetStatus(ServerStatus.AuthRequired);
                        return;
                    }
                    SetStatus(ServerStatus.Running);
                    EmitServerReady();
                    StartPolling();
                    PollNow(forceQuote: true);
                    return;
                }

                await Task.Delay(500, ct);
            }

            if (!ct.IsCancellationRequested)
            {
                _isStarting = false;
                LastError = $"等待本地服务就绪超时（{Endpoint.BaseUrl}），请查看运行日志。";
                SetStatus(ServerStatus.Error);
            }
        }
        catch (OperationCanceledException)
        {
            _isStarting = false;
        }
        catch (Exception ex)
        {
            _isStarting = false;
            LastError = $"启动本地服务异常：{ex.Message}";
            SetStatus(ServerStatus.Error);
        }
    }

    private void SpawnLocalBackend(string repoPath, string pythonExe, string prefixArgs)
    {
        OpenLogWriter(LogFilePath);

        var backendDir = Path.Combine(repoPath, "backend");
        var args = $"{prefixArgs}-m uvicorn main:app --host {Endpoint.BindHost} --port {Endpoint.Port} --app-dir \"{backendDir}\"";

        var psi = new ProcessStartInfo
        {
            FileName = pythonExe,
            Arguments = args,
            WorkingDirectory = repoPath,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8
        };
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUNBUFFERED"] = "1";

        var proc = new Process { StartInfo = psi, EnableRaisingEvents = true };
        proc.OutputDataReceived += (_, e) => { if (e.Data != null) WriteLogLine(e.Data); };
        proc.ErrorDataReceived += (_, e) => { if (e.Data != null) WriteLogLine(e.Data); };
        proc.Exited += (_, _) =>
        {
            if (_intentionalStop) return;
            LastError = "后台服务进程意外退出，请查看运行日志。";
            StopPolling();
            SetStatus(ServerStatus.Error);
        };

        WriteLogLine($"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] [AIStock4A] Starting: {pythonExe} {args}");
        proc.Start();
        proc.BeginOutputReadLine();
        proc.BeginErrorReadLine();
        _ownedProcess = proc;
    }

    private void OpenLogWriter(string? logPath)
    {
        CloseLogWriter();
        if (string.IsNullOrWhiteSpace(logPath)) return;
        try
        {
            var dir = Path.GetDirectoryName(logPath);
            if (!string.IsNullOrWhiteSpace(dir)) Directory.CreateDirectory(dir);
            var fi = new FileInfo(logPath);
            if (fi.Exists && fi.Length > 5 * 1024 * 1024)
            {
                var bak = logPath + ".1";
                if (File.Exists(bak)) File.Delete(bak);
                File.Move(logPath, bak);
            }
            var fs = new FileStream(logPath, FileMode.Append, FileAccess.Write, FileShare.ReadWrite);
            _logWriter = new StreamWriter(fs, new UTF8Encoding(false)) { AutoFlush = true };
        }
        catch
        {
            _logWriter = null;
        }
    }

    private void WriteLogLine(string line)
    {
        lock (_logLock)
        {
            try { _logWriter?.WriteLine(line); } catch { }
        }
    }

    private void CloseLogWriter()
    {
        lock (_logLock)
        {
            try { _logWriter?.Dispose(); } catch { }
            _logWriter = null;
        }
    }

    // ---- Polling ----

    private void StartPolling()
    {
        _pollTimer.Change(TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(15));
    }

    private void StopPolling()
    {
        _pollTimer.Change(Timeout.Infinite, Timeout.Infinite);
    }

    private async Task PollTickAsync()
    {
        if (Status != ServerStatus.Running) return;
        if (Interlocked.Exchange(ref _pollTickRunning, 1) == 1) return;
        try
        {
            var ct = _lifecycleCts.Token;
            var health = await ProbeHealthAsync(timeoutSec: 5, ct);
            if (ct.IsCancellationRequested) return;

            if (!health.Ok)
            {
                LastError = health.Error ?? "服务连接中断";
                SetStatus(ServerStatus.Error);
                return;
            }

            var prevStale = Stale;
            var prevFile = StaleFile;
            ApplyHealthInfo(health);
            if (prevStale != Stale || prevFile != StaleFile)
            {
                EmitStateChange();
            }

            if (AuthRequiredByServer && string.IsNullOrWhiteSpace(AuthSession?.AccessToken))
            {
                if (!await VerifyOrRefreshAuthAsync(ct))
                {
                    SetStatus(ServerStatus.AuthRequired);
                    return;
                }
            }

            var now = DateTime.UtcNow;
            if ((now - _lastCalendarFetch).TotalMinutes >= 30)
            {
                _lastCalendarFetch = now;
                await FetchTradingCalendarAsync(ct);
            }

            var isTrading = IsNowTradingSession();
            var quoteInterval = isTrading ? 20 : 60;
            if ((now - _lastQuoteFetch).TotalSeconds >= quoteInterval)
            {
                _lastQuoteFetch = now;
                await FetchLiveIndexAsync(isTrading, ct);
            }

            var alertInterval = isTrading ? 20 : 45;
            if ((now - _lastAlertsFetch).TotalSeconds >= alertInterval)
            {
                _lastAlertsFetch = now;
                await FetchIntradayAlertsAsync(ct);
                await FetchSyncStatusAsync(ct);
            }
        }
        catch (OperationCanceledException)
        {
            // Expected on restart/shutdown.
        }
        catch
        {
            // Keep polling resilient.
        }
        finally
        {
            Interlocked.Exchange(ref _pollTickRunning, 0);
        }
    }

    private sealed record HealthProbeResult(bool Ok, bool Stale, string? CodeFile, bool AuthRequired, string? Error);

    private async Task<HealthProbeResult> ProbeHealthAsync(int timeoutSec, CancellationToken ct)
    {
        try
        {
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(TimeSpan.FromSeconds(timeoutSec));
            using var resp = await _http.GetAsync(Endpoint.BaseUrl + "/api/health", cts.Token);
            var text = await resp.Content.ReadAsStringAsync(cts.Token);
            if (!resp.IsSuccessStatusCode)
            {
                return new HealthProbeResult(false, false, null, false, $"健康检查失败（HTTP {(int)resp.StatusCode}）");
            }
            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            var ok = GetBool(data, "ok") ?? true;
            var stale = GetBool(data, "stale") ?? false;
            var codeFile = GetString(data, "code_file");
            var authEnabled = GetBool(data, "auth_enabled") ?? false;
            var authRequired = authEnabled && (GetBool(data, "auth_required") ?? false);
            return new HealthProbeResult(ok, stale, codeFile, authRequired, ok ? null : "服务返回异常状态");
        }
        catch (Exception ex) when (ex is not OperationCanceledException || !ct.IsCancellationRequested)
        {
            return new HealthProbeResult(false, false, null, false, FormatConnectionError(ex));
        }
    }

    private void ApplyHealthInfo(HealthProbeResult health)
    {
        Stale = health.Stale;
        StaleFile = health.CodeFile;
        AuthRequiredByServer = health.AuthRequired;
    }

    private async Task<bool> VerifyOrRefreshAuthAsync(CancellationToken ct)
    {
        if (AuthSession == null || string.IsNullOrWhiteSpace(AuthSession.AccessToken))
        {
            if (!string.IsNullOrWhiteSpace(AuthSession?.RefreshToken))
            {
                return await TryRefreshTokenAsync(ct);
            }
            return false;
        }

        var (code, _) = await SendAuthorizedAsync(HttpMethod.Get, "/api/auth/me", null, timeoutSec: 6, ct: ct);
        return code == HttpStatusCode.OK;
    }

    private async Task<(HttpStatusCode StatusCode, string Body)> SendAuthorizedAsync(
        HttpMethod method,
        string path,
        string? jsonBody,
        int timeoutSec = 8,
        CancellationToken ct = default)
    {
        var usedToken = AuthSession?.AccessToken;
        var result = await SendOnceAsync(method, path, jsonBody, usedToken, timeoutSec, ct);
        if (result.StatusCode != HttpStatusCode.Unauthorized)
        {
            return result;
        }

        if (!string.IsNullOrWhiteSpace(AuthSession?.RefreshToken))
        {
            var refreshed = await TryRefreshTokenAsync(ct);
            if (refreshed && !string.IsNullOrWhiteSpace(AuthSession?.AccessToken))
            {
                result = await SendOnceAsync(method, path, jsonBody, AuthSession.AccessToken, timeoutSec, ct);
                if (result.StatusCode != HttpStatusCode.Unauthorized)
                {
                    return result;
                }
            }
        }

        if (AuthRequiredByServer)
        {
            HandleWebAuthRequired();
        }
        return result;
    }

    private async Task<(HttpStatusCode StatusCode, string Body)> SendOnceAsync(
        HttpMethod method,
        string path,
        string? jsonBody,
        string? bearer,
        int timeoutSec,
        CancellationToken ct)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(TimeSpan.FromSeconds(timeoutSec));
        using var req = new HttpRequestMessage(method, Endpoint.BaseUrl + path);
        if (!string.IsNullOrWhiteSpace(bearer))
        {
            req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", bearer);
        }
        if (jsonBody != null)
        {
            req.Content = new StringContent(jsonBody, Encoding.UTF8, "application/json");
        }
        using var resp = await _http.SendAsync(req, cts.Token);
        var text = await resp.Content.ReadAsStringAsync(cts.Token);
        return (resp.StatusCode, text);
    }

    private Task<bool> TryRefreshTokenAsync(CancellationToken ct)
    {
        lock (_refreshLock)
        {
            if (_refreshTask != null) return _refreshTask;
            _refreshTask = DoRefreshTokenAsync(ct);
            return _refreshTask;
        }
    }

    private async Task<bool> DoRefreshTokenAsync(CancellationToken ct)
    {
        try
        {
            var rt = AuthSession?.RefreshToken;
            if (string.IsNullOrWhiteSpace(rt)) return false;

            var body = JsonSerializer.Serialize(new { refresh_token = rt });
            using var req = new HttpRequestMessage(HttpMethod.Post, Endpoint.BaseUrl + "/api/auth/refresh")
            {
                Content = new StringContent(body, Encoding.UTF8, "application/json")
            };
            using var resp = await _http.SendAsync(req, ct);
            if (!resp.IsSuccessStatusCode) return false;

            var text = await resp.Content.ReadAsStringAsync(ct);
            using var doc = JsonDocument.Parse(text);
            var root = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            var newAt = GetString(root, "access_token");
            if (string.IsNullOrWhiteSpace(newAt)) return false;

            var newRt = GetString(root, "refresh_token") ?? rt;
            var username = AuthSession?.Username ?? string.Empty;
            var role = AuthSession?.Role ?? "admin";
            if (root.TryGetProperty("user", out var u) && u.ValueKind == JsonValueKind.Object)
            {
                username = GetString(u, "username") ?? username;
                role = GetString(u, "role") ?? role;
            }

            AuthSession = new AuthSession
            {
                AccessToken = newAt,
                RefreshToken = newRt,
                Username = username,
                Role = role
            };
            AuthTokenStore.Save(Endpoint.BaseUrl, AuthSession);
            EmitAuthChange();
            return true;
        }
        catch
        {
            return false;
        }
        finally
        {
            lock (_refreshLock)
            {
                _refreshTask = null;
            }
        }
    }

    private async Task FetchTradingCalendarAsync(CancellationToken ct)
    {
        try
        {
            var (code, text) = await SendAuthorizedAsync(HttpMethod.Get, "/api/jobs/calendar", null, timeoutSec: 6, ct: ct);
            if (code != HttpStatusCode.OK || string.IsNullOrWhiteSpace(text)) return;

            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            if (data.TryGetProperty("holidays", out var hols) && hols.ValueKind == JsonValueKind.Array)
            {
                var set = new HashSet<string>(StringComparer.Ordinal);
                foreach (var item in hols.EnumerateArray())
                {
                    if (item.ValueKind == JsonValueKind.String)
                    {
                        var s = item.GetString();
                        if (!string.IsNullOrWhiteSpace(s)) set.Add(s);
                    }
                }
                _nonTradingDates = set;
                _calendarYear = GetString(data, "year");
            }
        }
        catch
        {
            // Non-fatal.
        }
    }

    private bool IsNowTradingSession()
    {
        var tz = TimeZoneInfo.FindSystemTimeZoneById("China Standard Time");
        var bj = TimeZoneInfo.ConvertTimeFromUtc(DateTime.UtcNow, tz);
        if (bj.DayOfWeek == DayOfWeek.Saturday || bj.DayOfWeek == DayOfWeek.Sunday) return false;
        var dateKey = bj.ToString("yyyy-MM-dd");
        if (_nonTradingDates.Contains(dateKey)) return false;

        var mins = bj.Hour * 60 + bj.Minute;
        return (mins >= 9 * 60 + 15 && mins <= 11 * 60 + 35) || (mins >= 12 * 60 + 55 && mins <= 15 * 60 + 10);
    }

    private async Task FetchLiveIndexAsync(bool isTrading, CancellationToken ct)
    {
        if (isTrading)
        {
            try
            {
                var (code, text) = await SendAuthorizedAsync(HttpMethod.Get, "/api/live/sh000001", null, timeoutSec: 6, ct: ct);
                if (code == HttpStatusCode.OK && !string.IsNullOrWhiteSpace(text))
                {
                    using var doc = JsonDocument.Parse(text);
                    var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
                    var price = GetDouble(data, "price");
                    var chg = GetDouble(data, "chg");
                    var isToday = data.TryGetProperty("is_today", out var tdEl) && tdEl.ValueKind == JsonValueKind.True;
                    if (price.HasValue && chg.HasValue && isToday)
                    {
                        LiveQuote = new LiveIndexQuote(
                            "sh000001",
                            GetString(data, "name") ?? "上证指数",
                            price.Value,
                            chg.Value,
                            GetString(data, "time") ?? DateTime.Now.ToString("HH:mm"),
                            true);
                        EmitStateChange();
                        return;
                    }
                }
            }
            catch
            {
                // Fall back to /api/market snapshot below.
            }
        }

        try
        {
            var (code, text) = await SendAuthorizedAsync(HttpMethod.Get, "/api/market", null, timeoutSec: 6, ct: ct);
            if (code != HttpStatusCode.OK || string.IsNullOrWhiteSpace(text)) return;

            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            if (!data.TryGetProperty("indices", out var indices) || indices.ValueKind != JsonValueKind.Array) return;

            foreach (var idx in indices.EnumerateArray())
            {
                if (GetString(idx, "code") != "sh000001") continue;
                var price = GetDouble(idx, "price");
                var chg = GetDouble(idx, "chg");
                if (price.HasValue && chg.HasValue)
                {
                    var isLive = idx.TryGetProperty("is_live", out var liveEl) && liveEl.ValueKind == JsonValueKind.True;
                    var qTime = GetString(idx, "quote_time");
                    var fallbackDate = GetString(data, "date") ?? string.Empty;
                    LiveQuote = new LiveIndexQuote(
                        "sh000001",
                        GetString(idx, "name") ?? "上证指数",
                        price.Value,
                        chg.Value,
                        (isLive && !string.IsNullOrWhiteSpace(qTime)) ? qTime! : fallbackDate,
                        isLive);
                    EmitStateChange();
                }
                break;
            }
        }
        catch
        {
            // Non-fatal.
        }
    }

    private async Task FetchIntradayAlertsAsync(CancellationToken ct)
    {
        try
        {
            var (code, text) = await SendAuthorizedAsync(HttpMethod.Get, "/api/alerts/intraday/history", null, timeoutSec: 6, ct: ct);
            if (code != HttpStatusCode.OK || string.IsNullOrWhiteSpace(text)) return;

            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            var date = GetString(data, "date") ?? DateTime.Now.ToString("yyyy-MM-dd");
            if (!data.TryGetProperty("items", out var itemsEl) || itemsEl.ValueKind != JsonValueKind.Array) return;

            var parsed = new List<IntradayAlertItem>();
            foreach (var it in itemsEl.EnumerateArray())
            {
                var itemCode = GetString(it, "code") ?? string.Empty;
                var time = GetString(it, "time") ?? string.Empty;
                var side = GetString(it, "side") ?? "info";
                var label = GetString(it, "label") ?? string.Empty;
                var reason = GetString(it, "reason") ?? string.Empty;
                var priceText = "—";
                if (it.TryGetProperty("price", out var pEl))
                {
                    if (pEl.ValueKind == JsonValueKind.Number && pEl.TryGetDouble(out var pv))
                        priceText = pv.ToString("0.00");
                    else if (pEl.ValueKind == JsonValueKind.String && !string.IsNullOrWhiteSpace(pEl.GetString()))
                        priceText = pEl.GetString()!;
                }

                var key = $"{date}|{time}|{side}|{itemCode}|{label}";
                parsed.Add(new IntradayAlertItem(
                    key,
                    time,
                    side,
                    GetString(it, "group") ?? string.Empty,
                    GetString(it, "group_label") ?? string.Empty,
                    itemCode,
                    GetString(it, "name") ?? itemCode,
                    GetString(it, "grade") ?? string.Empty,
                    priceText,
                    label,
                    reason));
            }

            ReconcileAlerts(date, parsed);
        }
        catch
        {
            // Non-fatal.
        }
    }

    private void ReconcileAlerts(string date, List<IntradayAlertItem> items)
    {
        var seenDate = _prefs.SeenAlertDate;
        var seen = seenDate == date ? _prefs.SeenAlertKeys : new HashSet<string>(StringComparer.Ordinal);

        if (!_prefs.HasSeededAlerts)
        {
            foreach (var it in items) seen.Add(it.Key);
            _prefs.SeenAlertDate = date;
            _prefs.SeenAlertKeys = seen;
            _prefs.HasSeededAlerts = true;
            return;
        }

        var fresh = items.Where(it => !seen.Contains(it.Key)).ToList();
        if (fresh.Count == 0)
        {
            if (seenDate != date)
            {
                _prefs.SeenAlertDate = date;
                _prefs.SeenAlertKeys = seen;
            }
            return;
        }

        foreach (var it in fresh) seen.Add(it.Key);
        _prefs.SeenAlertDate = date;
        _prefs.SeenAlertKeys = seen;

        if (!_viewingAlertsTab)
        {
            UnreadCount += fresh.Count;
        }
        EmitStateChange();
        PostToUi(() => OnNewAlerts?.Invoke(fresh));
    }

    private async Task FetchSyncStatusAsync(CancellationToken ct)
    {
        try
        {
            var (code, text) = await SendAuthorizedAsync(HttpMethod.Get, "/api/sync/status", null, timeoutSec: 6, ct: ct);
            if (code != HttpStatusCode.OK || string.IsNullOrWhiteSpace(text)) return;

            using var doc = JsonDocument.Parse(text);
            var data = doc.RootElement.TryGetProperty("data", out var d) ? d : doc.RootElement;
            var running = GetBool(data, "running") ?? false;
            if (running != IsSyncRunning)
            {
                IsSyncRunning = running;
                EmitStateChange();
            }
        }
        catch
        {
            // Non-fatal.
        }
    }

    // ---- Helpers ----

    private void SetStatus(ServerStatus next)
    {
        Status = next;
        UpdateSleepAssertion();
        EmitStateChange();
    }

    private void EmitStateChange() => PostToUi(() => OnStateChange?.Invoke());
    private void EmitAuthChange() => PostToUi(() => OnAuthChange?.Invoke());
    private void EmitServerReady() => PostToUi(() => OnServerReady?.Invoke());

    private void PostToUi(Action action)
    {
        if (_uiCtx != null)
        {
            _uiCtx.Post(_ => action(), null);
        }
        else
        {
            action();
        }
    }

    private void CancelLifecycle()
    {
        try { _lifecycleCts.Cancel(); } catch { }
        try { _lifecycleCts.Dispose(); } catch { }
        _lifecycleCts = new CancellationTokenSource();
    }

    private static string FormatConnectionError(Exception ex)
    {
        var cur = ex;
        while (cur != null)
        {
            if (cur is AuthenticationException)
            {
                return "HTTPS 证书校验失败：若使用自签证书，请先双击根证书 (.crt) 安装到「受信任的根证书颁发机构」。";
            }
            cur = cur.InnerException;
        }
        if (ex is TaskCanceledException) return "连接超时，请检查网络或服务器地址。";
        return ex.Message;
    }

    private static string? ExtractErrorDetail(string? json)
    {
        if (string.IsNullOrWhiteSpace(json)) return null;
        try
        {
            using var doc = JsonDocument.Parse(json);
            return GetString(doc.RootElement, "detail") ?? GetString(doc.RootElement, "message");
        }
        catch
        {
            return null;
        }
    }

    private static string? GetString(JsonElement el, string prop)
    {
        if (el.ValueKind != JsonValueKind.Object || !el.TryGetProperty(prop, out var v)) return null;
        return v.ValueKind == JsonValueKind.String ? v.GetString() : v.ValueKind == JsonValueKind.Null ? null : v.ToString();
    }

    private static bool? GetBool(JsonElement el, string prop)
    {
        if (el.ValueKind != JsonValueKind.Object || !el.TryGetProperty(prop, out var v)) return null;
        return v.ValueKind switch
        {
            JsonValueKind.True => true,
            JsonValueKind.False => false,
            _ => null
        };
    }

    private static double? GetDouble(JsonElement el, string prop)
    {
        if (el.ValueKind != JsonValueKind.Object || !el.TryGetProperty(prop, out var v)) return null;
        if (v.ValueKind == JsonValueKind.Number && v.TryGetDouble(out var d)) return d;
        if (v.ValueKind == JsonValueKind.String && double.TryParse(v.GetString(), out var ds)) return ds;
        return null;
    }

    public void Dispose()
    {
        StopOwned(wait: true);
        _pollTimer.Dispose();
        _http.Dispose();
        _sleepInhibitor.Dispose();
        _lifecycleCts.Dispose();
    }
}
