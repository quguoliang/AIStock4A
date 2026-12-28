import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider } from './context/ThemeContext';
import { AuthProvider, useAuth } from './context/AuthContext';
import { ToastProvider } from './components/ui';
import { AppShell, NAV_ITEMS } from './components/AppShell';
import { AuthModal } from './components/AuthModal';
import { AiDrawer } from './components/AiDrawer';
import { LegacyTabFrame, type LegacyDeepLink } from './components/LegacyTabFrame';
import { NATIVE_TABS, type NavTabId } from './types/api';

const MarketPage = lazy(() => import('./pages/MarketPage').then((m) => ({ default: m.MarketPage })));
const RadarPage = lazy(() => import('./pages/RadarPage').then((m) => ({ default: m.RadarPage })));
const SectorPage = lazy(() => import('./pages/SectorPage').then((m) => ({ default: m.SectorPage })));
const IndustryWatchPage = lazy(() =>
  import('./pages/IndustryWatchPage').then((m) => ({ default: m.IndustryWatchPage })),
);
const MovesPage = lazy(() => import('./pages/MovesPage').then((m) => ({ default: m.MovesPage })));
const RiskReviewPage = lazy(() =>
  import('./pages/RiskReviewPage').then((m) => ({ default: m.RiskReviewPage })),
);
const StrategyLabPage = lazy(() =>
  import('./pages/StrategyLabPage').then((m) => ({ default: m.StrategyLabPage })),
);
const NewsPage = lazy(() => import('./pages/NewsPage').then((m) => ({ default: m.NewsPage })));
const RumorsPage = lazy(() => import('./pages/RumorsPage').then((m) => ({ default: m.RumorsPage })));
const HithinkPage = lazy(() => import('./pages/HithinkPage').then((m) => ({ default: m.HithinkPage })));

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

const VALID_TABS = new Set<NavTabId>(NAV_ITEMS.map((i) => i.id));

function parseUrlState(): {
  tab: NavTabId;
  focusCode?: string;
  focusSector?: string;
  holdCode?: string;
  riskCode?: string;
  industryCompare?: string;
} {
  const qs = new URLSearchParams(window.location.search);
  const focus = qs.get('focus') || undefined;
  const focusSector = qs.get('focusSector') || undefined;
  const hold = qs.get('hold') || undefined;
  const riskCode = qs.get('riskCode') || undefined;
  const industryCompare = qs.get('industryCompare') || undefined;
  const rawTab = (qs.get('tab') || '') as NavTabId;

  let tab: NavTabId = 'market';
  if (VALID_TABS.has(rawTab)) tab = rawTab;
  else if (hold) tab = 'holdings';
  else if (focus || industryCompare) tab = 'focus';
  else if (focusSector) tab = 'sector';
  else if (riskCode) tab = 'risk';

  return { tab, focusCode: focus, focusSector, holdCode: hold, riskCode, industryCompare };
}

function PageLoader() {
  return (
    <div className="mx-auto max-w-[1440px] px-4 py-10 md:px-7">
      <div className="desk-card h-44 animate-pulse bg-panel2/60" />
    </div>
  );
}

function WorkspaceApp() {
  const { authReady, authRequired, isLoggedIn, openLoginModal } = useAuth();
  const initial = parseUrlState();

  const [activeTab, setActiveTab] = useState<NavTabId>(initial.tab);
  const [riskCode, setRiskCode] = useState<string | undefined>(initial.riskCode);
  const [sectorCode, setSectorCode] = useState<string | undefined>(initial.focusSector);
  const [aiNonce, setAiNonce] = useState(0);
  const [aiDrawerOpen, setAiDrawerOpen] = useState(false);
  const [aiTarget, setAiTarget] = useState<{ code: string; name?: string } | null>(null);
  const [legacyLink, setLegacyLink] = useState<LegacyDeepLink | null>(() =>
    !NATIVE_TABS.has(initial.tab)
      ? {
          tab: initial.tab,
          focusCode: initial.focusCode,
          focusSector: initial.focusSector,
          holdCode: initial.holdCode,
          industryCompare: initial.industryCompare,
          nonce: 1,
        }
      : null,
  );

  const pushUrl = useCallback((tab: NavTabId, extra?: Record<string, string | undefined>) => {
    const url = new URL(window.location.href);
    url.search = '';
    if (tab !== 'market') url.searchParams.set('tab', tab);
    if (extra) {
      for (const [k, v] of Object.entries(extra)) {
        if (v) url.searchParams.set(k, v);
      }
    }
    window.history.pushState({ tab }, '', url.toString());
  }, []);

  useEffect(() => {
    const onPop = () => {
      const next = parseUrlState();
      setActiveTab(next.tab);
      setRiskCode(next.riskCode);
      setSectorCode(next.focusSector);
      if (!NATIVE_TABS.has(next.tab)) {
        setLegacyLink({
          tab: next.tab,
          focusCode: next.focusCode,
          focusSector: next.focusSector,
          holdCode: next.holdCode,
          industryCompare: next.industryCompare,
          nonce: Date.now(),
        });
      }
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  const navigateTab = useCallback(
    (tab: NavTabId) => {
      if (tab === 'holdings' && !isLoggedIn) {
        openLoginModal();
        return;
      }
      setActiveTab(tab);
      pushUrl(tab);
      if (!NATIVE_TABS.has(tab)) {
        setLegacyLink({ tab, nonce: Date.now() });
      }
      window.scrollTo({ top: 0 });
    },
    [isLoggedIn, openLoginModal, pushUrl],
  );

  const openStock = useCallback(
    (code: string) => {
      setActiveTab('focus');
      pushUrl('focus', { focus: code });
      setLegacyLink({ tab: 'focus', focusCode: code, nonce: Date.now() });
    },
    [pushUrl],
  );

  const openSector = useCallback(
    (code: string) => {
      setSectorCode(code);
      setActiveTab('sector');
      pushUrl('sector', { focusSector: code });
      window.scrollTo({ top: 0 });
    },
    [pushUrl],
  );

  const openRisk = useCallback(
    (code?: string) => {
      setRiskCode(code);
      setActiveTab('risk');
      pushUrl('risk', code ? { riskCode: code } : undefined);
      window.scrollTo({ top: 0 });
    },
    [pushUrl],
  );

  const openCompareStocks = useCallback(
    (codes: string[]) => {
      const joined = codes.join(',');
      setActiveTab('focus');
      pushUrl('focus', { industryCompare: joined });
      setLegacyLink({ tab: 'focus', industryCompare: joined, nonce: Date.now() });
    },
    [pushUrl],
  );

  const openAiForStock = useCallback((target: { code: string; name?: string }) => {
    setAiTarget(target);
    setAiDrawerOpen(true);
  }, []);

  const openAI = useCallback(() => {
    if (NATIVE_TABS.has(activeTab)) {
      setAiDrawerOpen(true);
    } else {
      setAiNonce((n) => n + 1);
    }
  }, [activeTab]);

  // Handle reverse navigation requests from embedded legacy modules (e.g. clicking 风险评测 ↗)
  useEffect(() => {
    const onMsg = (ev: MessageEvent) => {
      if (ev.origin !== window.location.origin || !ev.data || typeof ev.data !== 'object') return;
      const d = ev.data as { type?: string; tab?: NavTabId; riskCode?: string };
      if (d.type === 'aistock:openTab' && d.tab && VALID_TABS.has(d.tab)) {
        if (d.tab === 'risk') {
          openRisk(d.riskCode || undefined);
        } else {
          navigateTab(d.tab);
        }
      }
    };
    window.addEventListener('message', onMsg);
    return () => window.removeEventListener('message', onMsg);
  }, [openRisk, navigateTab]);

  const isLegacy = !NATIVE_TABS.has(activeTab);
  const canRenderWorkspace = authReady && (!authRequired || isLoggedIn);

  return (
    <AppShell
      activeTab={activeTab}
      onSelectTab={navigateTab}
      onSelectStock={openStock}
      onSelectSector={openSector}
      onOpenAI={openAI}
    >
      {!canRenderWorkspace ? (
        <div className="mx-auto flex min-h-[60vh] max-w-[460px] flex-col items-center justify-center px-6 text-center">
          <div className="desk-card w-full p-8">
            <h2 className="font-display text-[18px] font-bold text-ink">
              {authReady ? '请先登录工作台' : '正在核验登录状态…'}
            </h2>
            <p className="mt-2 text-[13px] text-muted">
              {authReady
                ? '当前实例已启用访问鉴权，完成登录后将自动加载行情与研究数据。'
                : '稍候片刻，正在连接服务接口。'}
            </p>
            {authReady && (
              <button
                type="button"
                onClick={openLoginModal}
                className="mt-5 h-9 rounded-[10px] bg-action px-5 text-[13px] font-semibold text-action-ink"
              >
                立即登录
              </button>
            )}
          </div>
        </div>
      ) : (
        <>
          <Suspense fallback={<PageLoader />}>
            {activeTab === 'market' && (
              <MarketPage onOpenStock={openStock} onOpenSector={openSector} />
            )}
            {activeTab === 'radar' && (
              <RadarPage onOpenStock={openStock} onOpenSector={openSector} />
            )}
            {activeTab === 'sector' && (
              <SectorPage
                initialSectorCode={sectorCode}
                onOpenStock={openStock}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'industry' && (
              <IndustryWatchPage onOpenRisk={openRisk} onCompareStocks={openCompareStocks} />
            )}
            {activeTab === 'moves' && (
              <MovesPage
                onOpenStock={openStock}
                onOpenSector={openSector}
                onOpenRisk={openRisk}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'risk' && (
              <RiskReviewPage initialCode={riskCode} onOpenStock={openStock} />
            )}
            {activeTab === 'lab' && <StrategyLabPage onOpenRisk={openRisk} />}
            {activeTab === 'news' && (
              <NewsPage onOpenStock={openStock} onOpenSector={openSector} />
            )}
            {activeTab === 'rumors' && <RumorsPage />}
            {activeTab === 'hithink' && <HithinkPage onOpenStock={openStock} />}
          </Suspense>

          <LegacyTabFrame visible={isLegacy} deepLink={legacyLink} aiNonce={aiNonce} />
          <AiDrawer
            open={aiDrawerOpen}
            target={aiTarget}
            onClose={() => setAiDrawerOpen(false)}
            onChangeTarget={setAiTarget}
          />
        </>
      )}
      <AuthModal />
    </AppShell>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <AuthProvider>
          <ToastProvider>
            <WorkspaceApp />
          </ToastProvider>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>
  );
}
