import { useEffect, useRef, useState } from 'react';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import type { NavTabId } from '../types/api';

export interface LegacyDeepLink {
  tab: NavTabId;
  focusCode?: string;
  focusSector?: string;
  holdCode?: string;
  industryCompare?: string;
  nonce: number;
}

export function LegacyTabFrame({
  visible,
  deepLink,
  aiNonce,
}: {
  visible: boolean;
  deepLink: LegacyDeepLink | null;
  aiNonce: number;
}) {
  const { theme } = useTheme();
  const { token } = useAuth();
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [mounted, setMounted] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const initialSrcRef = useRef<string | null>(null);
  const lastSentNonceRef = useRef<number | null>(null);

  if (visible && !mounted) {
    setMounted(true);
  }

  if (mounted && !initialSrcRef.current) {
    const params = new URLSearchParams({ embed: '1', view: 'desktop' });
    if (deepLink?.tab) params.set('tab', deepLink.tab);
    if (deepLink?.focusCode) params.set('focus', deepLink.focusCode);
    if (deepLink?.focusSector) params.set('focusSector', deepLink.focusSector);
    if (deepLink?.holdCode) params.set('hold', deepLink.holdCode);
    if (deepLink?.industryCompare) params.set('industryCompare', deepLink.industryCompare);
    initialSrcRef.current = `/static/index.html?${params.toString()}`;
    // Record initial nonce so we do not double-navigate right after first iframe onLoad
    lastSentNonceRef.current = deepLink?.nonce ?? null;
  }

  // Sync deep-link / tab switch into the already-loaded legacy frame (skip duplicate initial load)
  useEffect(() => {
    if (!loaded || !deepLink) return;
    if (deepLink.nonce === lastSentNonceRef.current) return;
    const win = iframeRef.current?.contentWindow;
    if (!win) return;
    lastSentNonceRef.current = deepLink.nonce;
    win.postMessage(
      {
        type: 'aistock:navigate',
        tab: deepLink.tab,
        focusCode: deepLink.focusCode || '',
        focusSector: deepLink.focusSector || '',
        holdCode: deepLink.holdCode || '',
        industryCompare: deepLink.industryCompare || '',
      },
      window.location.origin,
    );
  }, [loaded, deepLink]);

  // Trigger ECharts resize whenever iframe returns from hidden -> visible
  useEffect(() => {
    if (!loaded || !visible) return;
    const timer = window.setTimeout(() => {
      iframeRef.current?.contentWindow?.postMessage(
        { type: 'aistock:resize' },
        window.location.origin,
      );
    }, 40);
    return () => window.clearTimeout(timer);
  }, [loaded, visible]);

  // Sync theme changes instantaneously
  useEffect(() => {
    if (!loaded) return;
    iframeRef.current?.contentWindow?.postMessage(
      { type: 'aistock:setTheme', theme },
      window.location.origin,
    );
  }, [loaded, theme]);

  // Sync auth token changes
  useEffect(() => {
    if (!loaded) return;
    iframeRef.current?.contentWindow?.postMessage(
      { type: 'aistock:syncAuth' },
      window.location.origin,
    );
  }, [loaded, token]);

  // Trigger AI drawer on request
  useEffect(() => {
    if (!loaded || !aiNonce) return;
    iframeRef.current?.contentWindow?.postMessage(
      { type: 'aistock:openAI' },
      window.location.origin,
    );
  }, [loaded, aiNonce]);

  if (!mounted || !initialSrcRef.current) return null;

  return (
    <div
      className={visible ? 'relative flex-1 min-h-[calc(100dvh-62px)] w-full' : 'hidden'}
      aria-hidden={!visible}
    >
      {!loaded && (
        <div className="absolute inset-0 z-10 flex items-center justify-center bg-canvas text-[13px] text-muted">
          正在加载模块…
        </div>
      )}
      <iframe
        ref={iframeRef}
        src={initialSrcRef.current}
        title="AIStock4A 工作区模块"
        onLoad={() => {
          setLoaded(true);
          iframeRef.current?.contentWindow?.postMessage(
            { type: 'aistock:setTheme', theme },
            window.location.origin,
          );
        }}
        className="block h-[calc(100dvh-62px)] w-full border-0 bg-canvas"
      />
    </div>
  );
}
