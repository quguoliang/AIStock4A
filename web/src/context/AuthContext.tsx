import { createContext, use, useCallback, useEffect, useState, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { apiFetch, readStoredAuth, registerAuthRequiredHandler, writeStoredAuth } from '../lib/api';
import type { AuthUser, HealthData, StoredAuth } from '../types/api';

interface AuthContextValue {
  user: AuthUser | null;
  token: string;
  authReady: boolean;
  authEnabled: boolean;
  authRequired: boolean;
  allowRegister: boolean;
  isLoggedIn: boolean;
  modalOpen: boolean;
  openLoginModal: () => void;
  closeLoginModal: () => void;
  login: (username: string, password: string, mode?: 'login' | 'register') => Promise<void>;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [stored, setStored] = useState<StoredAuth | null>(() => readStoredAuth());
  const [authReady, setAuthReady] = useState(false);
  const [authEnabled, setAuthEnabled] = useState(true);
  const [authRequired, setAuthRequired] = useState(false);
  const [allowRegister, setAllowRegister] = useState(false);
  const [modalOpen, setModalOpen] = useState(false);

  useEffect(() => {
    const onChange = () => setStored(readStoredAuth());
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'astock_auth_v2') onChange();
    };
    window.addEventListener('astock-auth-changed', onChange);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener('astock-auth-changed', onChange);
      window.removeEventListener('storage', onStorage);
    };
  }, []);

  useEffect(() => {
    registerAuthRequiredHandler(() => setModalOpen(true));
    return () => registerAuthRequiredHandler(null);
  }, []);

  useEffect(() => {
    let alive = true;
    apiFetch<HealthData>('/api/health', { skipAuthIntercept: true })
      .then((h) => {
        if (!alive) return;
        const enabled = h?.auth_enabled !== false;
        const required = enabled && h?.auth_required === true;
        setAuthEnabled(enabled);
        setAuthRequired(required);
        setAllowRegister(enabled && h?.allow_register === true);
        if (required && !readStoredAuth()?.access_token) {
          setModalOpen(true);
        }
      })
      .catch(() => {})
      .finally(() => {
        if (alive) setAuthReady(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const token = stored?.access_token || '';
  const user = stored?.user || null;
  const isLoggedIn = !authEnabled || Boolean(token);

  const openLoginModal = useCallback(() => {
    if (authEnabled) setModalOpen(true);
  }, [authEnabled]);

  const closeLoginModal = useCallback(() => {
    if (authRequired && !readStoredAuth()?.access_token) return;
    setModalOpen(false);
  }, [authRequired]);

  const login = useCallback(
    async (username: string, password: string, mode: 'login' | 'register' = 'login') => {
      const endpoint = mode === 'register' ? '/api/auth/register' : '/api/auth/login';
      const d = await apiFetch<StoredAuth>(endpoint, {
        method: 'POST',
        body: { username, password },
        skipAuthIntercept: true,
      });
      if (!d?.access_token) throw new Error('未返回有效凭证');
      writeStoredAuth(d);
      setStored(d);
      setModalOpen(false);
      void qc.resetQueries();
    },
    [qc],
  );

  const logout = useCallback(async () => {
    try {
      if (readStoredAuth()?.access_token) {
        await apiFetch('/api/auth/logout', { method: 'POST', skipAuthIntercept: true });
      }
    } catch {
      // ignore
    }
    writeStoredAuth(null);
    setStored(null);
    qc.clear();
    if (authRequired) setModalOpen(true);
  }, [authRequired, qc]);

  return (
    <AuthContext
      value={{
        user,
        token,
        authReady,
        authEnabled,
        authRequired,
        allowRegister,
        isLoggedIn,
        modalOpen,
        openLoginModal,
        closeLoginModal,
        login,
        logout,
      }}
    >
      {children}
    </AuthContext>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = use(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
