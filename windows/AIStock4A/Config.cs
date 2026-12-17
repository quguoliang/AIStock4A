using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.Win32;

namespace AIStock4A;

internal static class AppConstants
{
    public const string AppName = "AIStock4A";
    public const string AppVersion = "1.0.0";
    public const string DefaultHost = "127.0.0.1";
    public const int DefaultPort = 8100;
    public const string SingleInstanceMutex = "Local\\AIStock4A_Desktop_SingleInstance_v1";
    public const string SingleInstancePipe = "AIStock4A_Desktop_SingleInstance_Pipe_v1";
    public const string RunRegistryPath = @"Software\Microsoft\Windows\CurrentVersion\Run";
    public const string RunRegistryValueName = "AIStock4A";

    public static string AppDataDirectory
    {
        get
        {
            var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(local, AppName);
        }
    }

    public static string? BundledRemoteUrl
    {
        get
        {
            var attrs = Assembly.GetExecutingAssembly().GetCustomAttributes<AssemblyMetadataAttribute>();
            foreach (var attr in attrs)
            {
                if (string.Equals(attr.Key, "AIStockRemoteUrl", StringComparison.OrdinalIgnoreCase))
                {
                    var v = (attr.Value ?? string.Empty).Trim();
                    return string.IsNullOrEmpty(v) ? null : v;
                }
            }
            return null;
        }
    }
}

internal sealed record ServerEndpoint(
    string Scheme,
    string BindHost,
    string ConnectHost,
    int Port,
    bool IsRemote)
{
    public bool IsDefaultPort =>
        (Scheme == "http" && Port == 80) || (Scheme == "https" && Port == 443);

    public string BaseUrl
    {
        get
        {
            var hostPart = ConnectHost.Contains(':') && !ConnectHost.StartsWith('[')
                ? $"[{ConnectHost}]"
                : ConnectHost;
            return IsDefaultPort
                ? $"{Scheme}://{hostPart}"
                : $"{Scheme}://{hostPart}:{Port}";
        }
    }

    public string DisplayLabel =>
        !IsRemote
            ? $":{Port}"
            : (IsDefaultPort ? ConnectHost : $"{ConnectHost}:{Port}");

    public static ServerEndpoint Local(string bindHost, string connectHost, int port) =>
        new("http", bindHost, connectHost, port, false);

    public static ServerEndpoint? ParseRemote(string? raw)
    {
        var trimmed = (raw ?? string.Empty).Trim().TrimEnd('/');
        if (string.IsNullOrEmpty(trimmed)) return null;
        if (!trimmed.Contains("://", StringComparison.Ordinal))
        {
            trimmed = "https://" + trimmed;
        }

        if (!Uri.TryCreate(trimmed, UriKind.Absolute, out var uri)) return null;
        var scheme = uri.Scheme.ToLowerInvariant();
        if (scheme != "https" && scheme != "http") return null;
        if (string.IsNullOrWhiteSpace(uri.Host)) return null;

        var port = uri.IsDefaultPort ? (scheme == "https" ? 443 : 80) : uri.Port;
        if (port < 1 || port > 65535) return null;

        return new ServerEndpoint(scheme, uri.Host, uri.Host, port, true);
    }
}

internal sealed class AuthSession
{
    [JsonPropertyName("accessToken")]
    public string AccessToken { get; set; } = string.Empty;

    [JsonPropertyName("refreshToken")]
    public string RefreshToken { get; set; } = string.Empty;

    [JsonPropertyName("username")]
    public string Username { get; set; } = string.Empty;

    [JsonPropertyName("role")]
    public string Role { get; set; } = "admin";

    public string ToWebStorageJson()
    {
        var payload = new Dictionary<string, object?>
        {
            ["access_token"] = AccessToken,
            ["refresh_token"] = RefreshToken,
            ["saved_at"] = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()
        };
        if (!string.IsNullOrWhiteSpace(Username))
        {
            payload["user"] = new Dictionary<string, string>
            {
                ["username"] = Username,
                ["role"] = string.IsNullOrWhiteSpace(Role) ? "admin" : Role
            };
        }
        return JsonSerializer.Serialize(payload);
    }
}

internal static class AuthTokenStore
{
    private static readonly object SyncLock = new();
    private static string FilePath => Path.Combine(AppConstants.AppDataDirectory, "auth.json");

    private static Dictionary<string, AuthSession> ReadAll()
    {
        try
        {
            if (!File.Exists(FilePath)) return new Dictionary<string, AuthSession>(StringComparer.OrdinalIgnoreCase);
            var text = File.ReadAllText(FilePath, Encoding.UTF8);
            return JsonSerializer.Deserialize<Dictionary<string, AuthSession>>(text)
                   ?? new Dictionary<string, AuthSession>(StringComparer.OrdinalIgnoreCase);
        }
        catch
        {
            return new Dictionary<string, AuthSession>(StringComparer.OrdinalIgnoreCase);
        }
    }

    private static void WriteAll(Dictionary<string, AuthSession> map)
    {
        try
        {
            Directory.CreateDirectory(AppConstants.AppDataDirectory);
            if (map.Count == 0)
            {
                if (File.Exists(FilePath)) File.Delete(FilePath);
                return;
            }
            var tmp = FilePath + ".tmp";
            var json = JsonSerializer.Serialize(map, new JsonSerializerOptions { WriteIndented = true });
            File.WriteAllText(tmp, json, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
            File.Move(tmp, FilePath, overwrite: true);
        }
        catch
        {
            // Non-fatal: session remains in memory for current run.
        }
    }

    public static AuthSession? Load(string baseUrl)
    {
        lock (SyncLock)
        {
            var map = ReadAll();
            return map.TryGetValue(baseUrl, out var session) ? session : null;
        }
    }

    public static void Save(string baseUrl, AuthSession session)
    {
        lock (SyncLock)
        {
            var map = ReadAll();
            map[baseUrl] = session;
            WriteAll(map);
        }
    }

    public static void Clear(string baseUrl)
    {
        lock (SyncLock)
        {
            var map = ReadAll();
            if (map.Remove(baseUrl))
            {
                WriteAll(map);
            }
        }
    }
}

internal static class EnvReader
{
    public static ServerEndpoint ResolveLocalEndpoint(string? repoPath)
    {
        var env = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (!string.IsNullOrWhiteSpace(repoPath))
        {
            var candidates = new[]
            {
                Path.Combine(repoPath, ".env"),
                Path.Combine(repoPath, "backend", ".env")
            };
            foreach (var file in candidates)
            {
                if (!File.Exists(file)) continue;
                ParseInto(file, env);
                break;
            }
        }

        var rawHost = env.TryGetValue("HOST", out var h) ? h.Trim() : AppConstants.DefaultHost;
        var bindHost = string.IsNullOrEmpty(rawHost) ? AppConstants.DefaultHost : rawHost;
        var connectHost = (bindHost == "0.0.0.0" || bindHost == "::" || string.IsNullOrEmpty(bindHost))
            ? AppConstants.DefaultHost
            : bindHost;

        var port = AppConstants.DefaultPort;
        if (env.TryGetValue("PORT", out var pStr) && int.TryParse(pStr.Trim(), out var parsed) && parsed >= 1 && parsed <= 65535)
        {
            port = parsed;
        }

        return ServerEndpoint.Local(bindHost, connectHost, port);
    }

    private static void ParseInto(string filePath, Dictionary<string, string> target)
    {
        try
        {
            foreach (var rawLine in File.ReadLines(filePath, Encoding.UTF8))
            {
                var line = rawLine.Trim();
                if (string.IsNullOrEmpty(line) || line.StartsWith('#')) continue;
                if (line.StartsWith("export ", StringComparison.Ordinal))
                {
                    line = line[7..].Trim();
                }

                var eq = line.IndexOf('=');
                if (eq <= 0) continue;

                var key = line[..eq].Trim();
                var val = line[(eq + 1)..].Trim();
                if (val.Length >= 2 &&
                    ((val.StartsWith('"') && val.EndsWith('"')) || (val.StartsWith('\'') && val.EndsWith('\''))))
                {
                    val = val[1..^1];
                }
                else
                {
                    var hash = val.IndexOf(" #", StringComparison.Ordinal);
                    if (hash >= 0) val = val[..hash].Trim();
                }
                target[key] = val;
            }
        }
        catch
        {
            // Ignore unreadable .env and fall back to defaults.
        }
    }
}

internal sealed class PrefsData
{
    public bool DesktopNotifications { get; set; } = true;
    public bool PreventIdleSleep { get; set; } = true;
    public bool ShowIndexInMenuBar { get; set; } = true;
    public string? RepoPathOverride { get; set; }
    public string? RemoteServerUrl { get; set; }
    public bool HasSeededAlerts { get; set; }
    public string? SeenAlertDate { get; set; }
    public List<string> SeenAlertKeys { get; set; } = new();
}

internal sealed class AppPreferences
{
    private readonly object _lock = new();
    private readonly string _filePath = Path.Combine(AppConstants.AppDataDirectory, "prefs.json");
    private PrefsData _data;

    public AppPreferences()
    {
        _data = LoadFromDisk();
    }

    private PrefsData LoadFromDisk()
    {
        try
        {
            if (File.Exists(_filePath))
            {
                var json = File.ReadAllText(_filePath, Encoding.UTF8);
                var parsed = JsonSerializer.Deserialize<PrefsData>(json);
                if (parsed != null) return parsed;
            }
        }
        catch
        {
            // Fallback to defaults.
        }
        return new PrefsData();
    }

    private void SaveToDisk()
    {
        try
        {
            Directory.CreateDirectory(AppConstants.AppDataDirectory);
            var tmp = _filePath + ".tmp";
            var json = JsonSerializer.Serialize(_data, new JsonSerializerOptions { WriteIndented = true });
            File.WriteAllText(tmp, json, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
            File.Move(tmp, _filePath, overwrite: true);
        }
        catch
        {
            // Non-fatal.
        }
    }

    public bool DesktopNotifications
    {
        get { lock (_lock) return _data.DesktopNotifications; }
        set { lock (_lock) { _data.DesktopNotifications = value; SaveToDisk(); } }
    }

    public bool PreventIdleSleep
    {
        get { lock (_lock) return _data.PreventIdleSleep; }
        set { lock (_lock) { _data.PreventIdleSleep = value; SaveToDisk(); } }
    }

    public bool ShowIndexInMenuBar
    {
        get { lock (_lock) return _data.ShowIndexInMenuBar; }
        set { lock (_lock) { _data.ShowIndexInMenuBar = value; SaveToDisk(); } }
    }

    public string? RepoPathOverride
    {
        get { lock (_lock) return string.IsNullOrWhiteSpace(_data.RepoPathOverride) ? null : _data.RepoPathOverride; }
        set { lock (_lock) { _data.RepoPathOverride = string.IsNullOrWhiteSpace(value) ? null : value.Trim(); SaveToDisk(); } }
    }

    /// <summary>
    /// Stored remote URL override. null falls back to assembly metadata; "" forces local mode.
    /// </summary>
    public string? RemoteServerUrl
    {
        get { lock (_lock) return _data.RemoteServerUrl; }
        set { lock (_lock) { _data.RemoteServerUrl = value; SaveToDisk(); } }
    }

    public string? ResolvedRemoteUrl
    {
        get
        {
            string? raw;
            lock (_lock)
            {
                raw = _data.RemoteServerUrl ?? AppConstants.BundledRemoteUrl;
            }
            var trimmed = (raw ?? string.Empty).Trim();
            return string.IsNullOrEmpty(trimmed) ? null : trimmed;
        }
    }

    public bool HasSeededAlerts
    {
        get { lock (_lock) return _data.HasSeededAlerts; }
        set { lock (_lock) { _data.HasSeededAlerts = value; SaveToDisk(); } }
    }

    public string? SeenAlertDate
    {
        get { lock (_lock) return _data.SeenAlertDate; }
        set { lock (_lock) { _data.SeenAlertDate = value; SaveToDisk(); } }
    }

    public HashSet<string> SeenAlertKeys
    {
        get { lock (_lock) return new HashSet<string>(_data.SeenAlertKeys, StringComparer.Ordinal); }
        set
        {
            lock (_lock)
            {
                _data.SeenAlertKeys = value.OrderBy(x => x, StringComparer.Ordinal).ToList();
                SaveToDisk();
            }
        }
    }
}

internal static class StartupManager
{
    public static bool IsEnabled
    {
        get
        {
            try
            {
                using var key = Registry.CurrentUser.OpenSubKey(AppConstants.RunRegistryPath, writable: false);
                var val = key?.GetValue(AppConstants.RunRegistryValueName) as string;
                return !string.IsNullOrWhiteSpace(val);
            }
            catch
            {
                return false;
            }
        }
    }

    public static bool SetEnabled(bool enabled)
    {
        try
        {
            using var key = Registry.CurrentUser.OpenSubKey(AppConstants.RunRegistryPath, writable: true)
                            ?? Registry.CurrentUser.CreateSubKey(AppConstants.RunRegistryPath);
            if (key == null) return false;

            if (enabled)
            {
                var exePath = Environment.ProcessPath;
                if (string.IsNullOrWhiteSpace(exePath)) return false;
                key.SetValue(AppConstants.RunRegistryValueName, $"\"{exePath}\"");
            }
            else
            {
                key.DeleteValue(AppConstants.RunRegistryValueName, throwOnMissingValue: false);
            }
            return true;
        }
        catch
        {
            return false;
        }
    }
}

internal sealed class SleepInhibitor : IDisposable
{
    [Flags]
    private enum ExecutionState : uint
    {
        EsSystemRequired = 0x00000001,
        EsContinuous = 0x80000000
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern ExecutionState SetThreadExecutionState(ExecutionState esFlags);

    private bool _active;

    public void SetActive(bool active)
    {
        if (active == _active) return;
        try
        {
            SetThreadExecutionState(active
                ? (ExecutionState.EsContinuous | ExecutionState.EsSystemRequired)
                : ExecutionState.EsContinuous);
            _active = active;
        }
        catch
        {
            // Ignore on unsupported environments.
        }
    }

    public void Dispose()
    {
        SetActive(false);
    }
}

internal static class RepoLocator
{
    public static bool IsValidRepo(string? path)
    {
        if (string.IsNullOrWhiteSpace(path)) return false;
        return File.Exists(Path.Combine(path, "backend", "main.py"));
    }

    public static string? Locate(AppPreferences prefs)
    {
        if (IsValidRepo(prefs.RepoPathOverride))
        {
            return prefs.RepoPathOverride;
        }

        var searchRoots = new List<string>();
        var baseDir = AppContext.BaseDirectory;
        if (!string.IsNullOrWhiteSpace(baseDir))
        {
            var dir = new DirectoryInfo(baseDir);
            for (var i = 0; i < 6 && dir != null; i++)
            {
                searchRoots.Add(dir.FullName);
                dir = dir.Parent;
            }
        }

        var cwd = Environment.CurrentDirectory;
        if (!string.IsNullOrWhiteSpace(cwd))
        {
            searchRoots.Add(cwd);
        }

        var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        if (!string.IsNullOrWhiteSpace(profile))
        {
            searchRoots.Add(Path.Combine(profile, "AIStock4A"));
            searchRoots.Add(Path.Combine(profile, "Desktop", "AIStock4A"));
            searchRoots.Add(Path.Combine(profile, "Documents", "AIStock4A"));
        }

        foreach (var candidate in searchRoots.Distinct(StringComparer.OrdinalIgnoreCase))
        {
            if (IsValidRepo(candidate)) return candidate;
        }
        return null;
    }
}

internal static class PythonLocator
{
    public static (string Executable, string PrefixArgs)? Locate(string repoPath)
    {
        var venvCandidates = new[]
        {
            Path.Combine(repoPath, ".venv", "Scripts", "python.exe"),
            Path.Combine(repoPath, "venv", "Scripts", "python.exe"),
            Path.Combine(repoPath, ".venv", "Scripts", "pythonw.exe")
        };
        foreach (var path in venvCandidates)
        {
            if (File.Exists(path)) return (path, string.Empty);
        }

        var pathEnv = Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
        foreach (var dir in pathEnv.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
        {
            var trimmed = dir.Trim().Trim('"');
            if (string.IsNullOrEmpty(trimmed)) continue;
            var py = Path.Combine(trimmed, "python.exe");
            if (File.Exists(py)) return (py, string.Empty);
        }

        var winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        var pyLauncher = Path.Combine(winDir, "py.exe");
        if (File.Exists(pyLauncher)) return (pyLauncher, "-3 ");

        return null;
    }
}
