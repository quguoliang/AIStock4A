import type { StoredAuth } from '../types/api';

export const AUTH_STORAGE_KEY = 'astock_auth_v2';

export class ApiError extends Error {
  status: number;
  constructor(message: string, status = 0) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export function readStoredAuth(): StoredAuth | null {
  try {
    const raw = localStorage.getItem(AUTH_STORAGE_KEY);
    return raw ? (JSON.parse(raw) as StoredAuth) : null;
  } catch {
    return null;
  }
}

export function writeStoredAuth(data: StoredAuth | null): void {
  try {
    if (data && data.access_token) {
      localStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify({ ...data, saved_at: Date.now() }));
    } else {
      localStorage.removeItem(AUTH_STORAGE_KEY);
    }
  } catch {
    // Ignore private browsing storage restrictions
  }
  window.dispatchEvent(new CustomEvent('astock-auth-changed', { detail: data }));
}

let refreshInFlight: Promise<boolean> | null = null;
let onAuthRequiredCallback: (() => void) | null = null;

export function registerAuthRequiredHandler(fn: (() => void) | null) {
  onAuthRequiredCallback = fn;
}

export async function refreshAuthToken(failedToken?: string): Promise<boolean> {
  const cur = readStoredAuth();
  if (failedToken && cur?.access_token && cur.access_token !== failedToken) {
    return true;
  }
  const rt = cur?.refresh_token;
  if (!rt) return false;
  if (refreshInFlight) return refreshInFlight;

  refreshInFlight = fetch('/api/auth/refresh', {
    method: 'POST',
    cache: 'no-store',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: rt }),
  })
    .then(async (r) => {
      const payload = await r.json().catch(() => null);
      if (!r.ok || !payload?.access_token) return false;
      writeStoredAuth({
        access_token: payload.access_token,
        refresh_token: payload.refresh_token || rt,
        user: payload.user || cur?.user || null,
      });
      return true;
    })
    .catch(() => false)
    .finally(() => {
      refreshInFlight = null;
    });

  return refreshInFlight;
}

interface FetchOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  raw?: boolean; // when true, do not unwrap `{ data }` envelope
  skipAuthIntercept?: boolean;
  signal?: AbortSignal;
}

export async function apiFetch<T = unknown>(path: string, opts: FetchOptions = {}): Promise<T> {
  const { method = 'GET', body, raw = false, skipAuthIntercept = false, signal } = opts;

  const exec = async (allowRetry: boolean): Promise<T> => {
    const auth = readStoredAuth();
    const token = auth?.access_token || '';
    const headers: Record<string, string> = {};
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    if (token && path !== '/api/health') headers['Authorization'] = `Bearer ${token}`;

    const res = await fetch(path, {
      method,
      cache: 'no-store',
      headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal,
    });

    if (res.status === 401 && !skipAuthIntercept && !path.startsWith('/api/auth/')) {
      if (allowRetry) {
        const refreshed = await refreshAuthToken(token);
        if (refreshed) return exec(false);
      }
      writeStoredAuth(null);
      onAuthRequiredCallback?.();
      throw new ApiError('登录已过期，请重新登录', 401);
    }

    const json = await res.json().catch(() => null);
    if (!res.ok) {
      const msg = json?.detail || json?.message || `HTTP ${res.status}`;
      throw new ApiError(msg, res.status);
    }
    if (raw || json == null || typeof json !== 'object') return json as T;
    if ('data' in json && ('code' in json || Object.keys(json).length <= 2)) {
      return json.data as T;
    }
    return json as T;
  };

  return exec(true);
}
