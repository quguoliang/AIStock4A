import { createContext, use, useCallback, useEffect, useState, type ReactNode } from 'react';
import { apiFetch } from '../lib/api';
import type { ThemeMode } from '../types/api';

interface ThemeContextValue {
  theme: ThemeMode;
  setTheme: (next: ThemeMode) => void;
  toggleTheme: () => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

function readInitialTheme(): ThemeMode {
  try {
    const saved = localStorage.getItem('astock_theme');
    if (saved === 'dark' || saved === 'light') return saved;
  } catch {
    // ignore
  }
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, setThemeState] = useState<ThemeMode>(readInitialTheme);

  const applyDom = useCallback((mode: ThemeMode) => {
    const root = document.documentElement;
    if (root.dataset.theme !== mode) {
      root.classList.add('theme-switching');
      root.dataset.theme = mode;
      void root.offsetHeight;
      window.requestAnimationFrame(() => root.classList.remove('theme-switching'));
    }
    try {
      localStorage.setItem('astock_theme', mode);
    } catch {
      // ignore
    }
    window.dispatchEvent(new CustomEvent('astock-theme-changed', { detail: mode }));
  }, []);

  useEffect(() => {
    applyDom(theme);
  }, [theme, applyDom]);

  useEffect(() => {
    let active = true;
    const loadServerTheme = () => {
      apiFetch<{ theme?: string }>('/api/ui/theme', { skipAuthIntercept: true })
        .then((d) => {
          if (active && (d?.theme === 'dark' || d?.theme === 'light')) {
            setThemeState(d.theme);
          }
        })
        .catch(() => {});
    };
    loadServerTheme();
    window.addEventListener('astock-auth-changed', loadServerTheme);
    return () => {
      active = false;
      window.removeEventListener('astock-auth-changed', loadServerTheme);
    };
  }, []);

  const setTheme = useCallback(
    (next: ThemeMode) => {
      setThemeState(next);
      applyDom(next);
      apiFetch('/api/ui/theme', { method: 'POST', body: { theme: next } }).catch(() => {});
    },
    [applyDom],
  );

  const toggleTheme = useCallback(() => {
    setTheme(theme === 'dark' ? 'light' : 'dark');
  }, [theme, setTheme]);

  return <ThemeContext value={{ theme, setTheme, toggleTheme }}>{children}</ThemeContext>;
}

export function useTheme(): ThemeContextValue {
  const ctx = use(ThemeContext);
  if (!ctx) throw new Error('useTheme must be used within ThemeProvider');
  return ctx;
}
