import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider } from './context/ThemeContext';
import { AuthProvider, useAuth } from './context/AuthContext';
import { LoadingBlock, ToastProvider } from './components/ui';
import { AppShell, NAV_ITEMS } from './components/AppShell';
import { AuthModal } from './components/AuthModal';
import { AiDrawer } from './components/AiDrawer';
import { HexagonBackground } from './components/animate-ui/HexagonBackground';
import { ShuffleText } from './components/reactbits/Shuffle';
import type { NavTabId } from './types/api';

const MarketPage = lazy(() => import('./pages/MarketPage').then((m) => ({ default: m.MarketPage })));
const RadarPage = lazy(() => import('./pages/RadarPage').then((m) => ({ default: m.RadarPage })));
const SectorPage = lazy(() => import('./pages/SectorPage').then((m) => ({ default: m.SectorPage })));
const IndustryWatchPage = lazy(() =>
  import('./pages/IndustryWatchPage').then((m) => ({ default: m.IndustryWatchPage })),
);
const FocusPage = lazy(() => import('./pages/FocusPage').then((m) => ({ default: m.FocusPage })));
const MovesPage = lazy(() => import('./pages/MovesPage').then((m) => ({ default: m.MovesPage })));
const DragonPage = lazy(() => import('./pages/DragonPage').then((m) => ({ default: m.DragonPage })));
const HoldingsPage = lazy(() =>
  import('./pages/HoldingsPage').then((m) => ({ default: m.HoldingsPage })),
);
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

function parseCompareCodes(raw: string | null): string[] | undefined {
  if (!raw) return undefined;
  const list = raw
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  return list.length >= 2 ? list : undefined;
}

function parseUrlState(): {
  tab: NavTabId;
  focusCode?: string;
  focusSector?: string;
  holdCode?: string;
  riskCode?: string;
  newsDate?: string;
  compareCodes?: string[];
} {
  const qs = new URLSearchParams(window.location.search);
  const focus = qs.get('focus') || undefined;
  const focusSector = qs.get('focusSector') || undefined;
  const hold = qs.get('hold') || undefined;
  const riskCode = qs.get('riskCode') || undefined;
  const newsDate = qs.get('news') || undefined;
  const compareCodes = parseCompareCodes(qs.get('industryCompare'));
  const rawTab = (qs.get('tab') || '') as NavTabId;

  let tab: NavTabId = 'market';
  if (VALID_TABS.has(rawTab)) tab = rawTab;
  else if (hold) tab = 'holdings';
  else if (focus || compareCodes) tab = 'focus';
  else if (focusSector) tab = 'sector';
  else if (riskCode) tab = 'risk';
  else if (newsDate) tab = 'news';

  return { tab, focusCode: focus, focusSector, holdCode: hold, riskCode, newsDate, compareCodes };
}

function PageLoader() {
  return (
    <div className="page-frame">
      <div className="desk-card py-5">
        <LoadingBlock variant="split" label="正在载入投研模块…" />
      </div>
    </div>
  );
}

function WorkspaceApp() {
  const { authReady, authRequired, isLoggedIn, openLoginModal } = useAuth();
  const initial = parseUrlState();

  const [activeTab, setActiveTab] = useState<NavTabId>(initial.tab);
  const [focusCode, setFocusCode] = useState<string | undefined>(initial.focusCode);
  const [compareCodes, setCompareCodes] = useState<string[] | undefined>(initial.compareCodes);
  const [holdCode, setHoldCode] = useState<string | undefined>(initial.holdCode);
  const [riskCode, setRiskCode] = useState<string | undefined>(initial.riskCode);
  const [newsDate, setNewsDate] = useState<string | undefined>(initial.newsDate);
  const [sectorCode, setSectorCode] = useState<string | undefined>(initial.focusSector);
  const [aiDrawerOpen, setAiDrawerOpen] = useState(false);
  const [aiTarget, setAiTarget] = useState<{ code: string; name?: string } | null>(null);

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
      setFocusCode(next.focusCode);
      setCompareCodes(next.compareCodes);
      setHoldCode(next.holdCode);
      setRiskCode(next.riskCode);
      setNewsDate(next.newsDate);
      setSectorCode(next.focusSector);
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
      if (tab === 'focus') {
        setFocusCode(undefined);
        setCompareCodes(undefined);
      }
      setActiveTab(tab);
      pushUrl(tab);
      window.scrollTo({ top: 0 });
    },
    [isLoggedIn, openLoginModal, pushUrl],
  );

  const openStock = useCallback(
    (code: string) => {
      setFocusCode(code);
      setCompareCodes(undefined);
      setActiveTab('focus');
      pushUrl('focus', { focus: code });
      window.scrollTo({ top: 0 });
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
      const cleaned = codes.filter(Boolean);
      if (cleaned.length < 2) return;
      setCompareCodes([...cleaned]);
      setActiveTab('focus');
      pushUrl('focus', { industryCompare: cleaned.join(',') });
      window.scrollTo({ top: 0 });
    },
    [pushUrl],
  );

  const openAiForStock = useCallback((target: { code: string; name?: string }) => {
    setAiTarget(target);
    setAiDrawerOpen(true);
  }, []);

  const openAI = useCallback(() => {
    setAiDrawerOpen(true);
  }, []);

  const canRenderWorkspace = authReady && (!authRequired || isLoggedIn);

  useEffect(() => {
    const dismissSplash = () => {
      const el = document.getElementById('boot-splash');
      if (!el || el.dataset.dismissed === '1') return;
      el.dataset.dismissed = '1';
      el.classList.add('is-ready');
      window.setTimeout(() => {
        el.remove();
        document.getElementById('boot-splash-style')?.remove();
      }, 280);
    };

    if (authReady) {
      let raf2 = 0;
      const raf1 = window.requestAnimationFrame(() => {
        raf2 = window.requestAnimationFrame(dismissSplash);
      });
      return () => {
        window.cancelAnimationFrame(raf1);
        if (raf2) window.cancelAnimationFrame(raf2);
      };
    }

    const fallbackTimer = window.setTimeout(dismissSplash, 1600);
    return () => window.clearTimeout(fallbackTimer);
  }, [authReady]);

  return (
    <AppShell
      activeTab={activeTab}
      onSelectTab={navigateTab}
      onSelectStock={openStock}
      onSelectSector={openSector}
      onOpenAI={openAI}
    >
      {!canRenderWorkspace ? (
        <div className="relative overflow-hidden mx-auto flex min-h-[60vh] w-full flex-col items-center justify-center px-6 text-center">
          <HexagonBackground tone="subtle" fade="radial" hexagonSize={56} interactive />
          <div className="desk-card relative z-10 w-full max-w-[460px] bg-panel/90 p-8">
            <h2 className="font-display text-[18px] font-bold text-ink">
              <ShuffleText
                text={authReady ? '需要登录工作台' : '正在核验登录状态'}
                triggerKey={authReady ? 'ready' : 'checking'}
                duration={0.3}
                stagger={0.02}
              />
            </h2>
            <p className="mt-2 text-[13px] text-muted">
              {authReady
                ? '当前实例已启用访问鉴权，请登录后查看行情与研究数据。'
                : '正在连接服务端接口，请稍候。'}
            </p>
            {authReady && (
              <button
                type="button"
                onClick={openLoginModal}
                className="editorial-btn mt-5 h-9 bg-action px-5 text-[13px] font-semibold text-action-ink hover:opacity-90"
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
              <RadarPage onOpenStock={openStock} onOpenSector={openSector} onOpenAI={openAiForStock} />
            )}
            {activeTab === 'sector' && (
              <SectorPage
                initialSectorCode={sectorCode}
                onOpenStock={openStock}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'industry' && (
              <IndustryWatchPage
                onOpenRisk={openRisk}
                onCompareStocks={openCompareStocks}
                onOpenStock={openStock}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'focus' && (
              <FocusPage
                initialCode={focusCode}
                initialCompareCodes={compareCodes}
                onOpenRisk={openRisk}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'moves' && (
              <MovesPage
                onOpenStock={openStock}
                onOpenSector={openSector}
                onOpenRisk={openRisk}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'dragon' && (
              <DragonPage
                onOpenStock={openStock}
                onOpenRisk={openRisk}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'holdings' && (
              <HoldingsPage
                initialCode={holdCode}
                onOpenRisk={openRisk}
                onOpenAI={openAiForStock}
              />
            )}
            {activeTab === 'risk' && (
              <RiskReviewPage initialCode={riskCode} onOpenStock={openStock} />
            )}
            {activeTab === 'lab' && <StrategyLabPage onOpenRisk={openRisk} />}
            {activeTab === 'news' && (
              <NewsPage
                initialDate={newsDate}
                onOpenStock={openStock}
                onOpenSector={openSector}
              />
            )}
            {activeTab === 'rumors' && <RumorsPage />}
            {activeTab === 'hithink' && <HithinkPage onOpenStock={openStock} />}
          </Suspense>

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
