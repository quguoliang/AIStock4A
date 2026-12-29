import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useIsFetching, useIsMutating, useQueryClient } from '@tanstack/react-query';
import {
  Activity,
  BarChart3,
  BookOpen,
  Briefcase,
  FlaskConical,
  Flame,
  GitBranch,
  LayoutGrid,
  Layers,
  Menu,
  MessageSquareText,
  Moon,
  Newspaper,
  PanelLeftClose,
  PanelLeftOpen,
  Radar,
  Settings,
  ShieldAlert,
  Star,
  Sun,
  User,
  LogOut,
  ExternalLink,
  RefreshCw,
} from 'lucide-react';
import { useTheme } from '../context/ThemeContext';
import { useAuth } from '../context/AuthContext';
import { GlobalSearch } from './GlobalSearch';
import { apiFetch } from '../lib/api';
import { useToast } from './ui';
import { HexagonBackground } from './animate-ui/HexagonBackground';
import { ShuffleText } from './reactbits/Shuffle';
import type { NavTabId } from '../types/api';

interface NavItem {
  id: NavTabId;
  label: string;
  pageTitle: string;
  group: '行情' | '研究与跟踪' | '资讯';
  icon: typeof LayoutGrid;
}

export const NAV_ITEMS: NavItem[] = [
  { id: 'market', label: '大盘概览', pageTitle: '大盘概览', group: '行情', icon: LayoutGrid },
  { id: 'radar', label: '资金雷达', pageTitle: '资金雷达', group: '行情', icon: Radar },
  { id: 'sector', label: '行业板块', pageTitle: '行业板块', group: '行情', icon: Layers },
  { id: 'industry', label: '行业追踪', pageTitle: '行业追踪', group: '研究与跟踪', icon: GitBranch },
  { id: 'focus', label: '我的关注', pageTitle: '我的关注', group: '研究与跟踪', icon: Star },
  { id: 'moves', label: '市场异动', pageTitle: '市场异动', group: '研究与跟踪', icon: Activity },
  { id: 'dragon', label: '擒龙', pageTitle: '擒龙', group: '研究与跟踪', icon: Flame },
  { id: 'holdings', label: '我的持仓', pageTitle: '我的持仓', group: '研究与跟踪', icon: Briefcase },
  { id: 'risk', label: '个股风险', pageTitle: '个股风险评测', group: '研究与跟踪', icon: ShieldAlert },
  { id: 'lab', label: '策略实验室', pageTitle: '策略实验室', group: '研究与跟踪', icon: FlaskConical },
  { id: 'news', label: '市场消息', pageTitle: '市场消息', group: '资讯', icon: Newspaper },
  { id: 'rumors', label: '小作文', pageTitle: '小作文', group: '资讯', icon: MessageSquareText },
  { id: 'hithink', label: '同花顺', pageTitle: '同花顺', group: '资讯', icon: BarChart3 },
];

const NAV_GROUPS: NavItem['group'][] = ['行情', '研究与跟踪', '资讯'];
const MOBILE_PRIMARY: NavTabId[] = ['market', 'industry', 'lab', 'risk', 'holdings'];

const LOCAL_QUERY_ROOTS = new Set([
  'kline',
  'intraday',
  'index-chart',
  'search',
  'flow-history',
  'm5',
  'radar-m5',
  'dragon-m5',
  'ai-brief',
  'sector-members',
]);

function TopbarBusyBar() {
  const isFetching = useIsFetching({
    predicate: (q) => !LOCAL_QUERY_ROOTS.has(String(q.queryKey[0] ?? '')),
  });
  const isMutating = useIsMutating();
  const rawBusy = isFetching > 0 || isMutating > 0;
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (!rawBusy) {
      setVisible(false);
      return;
    }
    const timer = window.setTimeout(() => setVisible(true), 200);
    return () => window.clearTimeout(timer);
  }, [rawBusy]);

  return (
    <div
      aria-hidden="true"
      className={`pointer-events-none absolute inset-x-0 bottom-0 z-20 h-[2px] overflow-hidden bg-line/35 transition-opacity duration-200 ${
        visible ? 'opacity-100' : 'opacity-0'
      }`}
    >
      {visible && (
        <>
          <div className="topbar-progress-bar absolute inset-y-0 left-0 w-1/2" />
          <div className="topbar-progress-bar-trail absolute inset-y-0 left-0 w-1/3" />
        </>
      )}
    </div>
  );
}

export function AppShell({
  activeTab,
  onSelectTab,
  onSelectStock,
  onSelectSector,
  onOpenAI,
  children,
}: {
  activeTab: NavTabId;
  onSelectTab: (tab: NavTabId) => void;
  onSelectStock: (code: string) => void;
  onSelectSector: (code: string) => void;
  onOpenAI: () => void;
  children: ReactNode;
}) {
  const qc = useQueryClient();
  const { theme, toggleTheme, setTheme } = useTheme();
  const { user, authEnabled, isLoggedIn, openLoginModal, logout } = useAuth();
  const { toast } = useToast();

  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem('astock_fold') === '1';
    } catch {
      return false;
    }
  });
  const [mobileDrawer, setMobileDrawer] = useState(false);
  const [cfgOpen, setCfgOpen] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [mastheadHoverKey, setMastheadHoverKey] = useState(0);
  const cfgRef = useRef<HTMLDivElement>(null);
  const userRef = useRef<HTMLDivElement>(null);

  const currentItem = NAV_ITEMS.find((n) => n.id === activeTab) || NAV_ITEMS[0];

  useEffect(() => {
    document.title = `${currentItem.pageTitle} · AIStock4A`;
  }, [currentItem.pageTitle]);

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (cfgRef.current && !cfgRef.current.contains(e.target as Node)) setCfgOpen(false);
      if (userRef.current && !userRef.current.contains(e.target as Node)) setUserMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setCfgOpen(false);
        setUserMenuOpen(false);
        setMobileDrawer(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    window.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('keydown', onKey);
    };
  }, []);

  const toggleFold = () => {
    const next = !collapsed;
    setCollapsed(next);
    try {
      localStorage.setItem('astock_fold', next ? '1' : '0');
    } catch {
      // ignore
    }
  };

  const triggerSync = async () => {
    setCfgOpen(false);
    try {
      const res = await apiFetch<{
        started?: boolean;
        reason?: string;
        status?: { mode?: string; status?: string; running?: boolean; step?: string };
      }>('/api/sync/run', {
        method: 'POST',
        body: { mode: 'quick' },
      });
      if (res?.status?.status === 'failed') {
        toast(res.status.step || '数据同步失败，请稍后重试', true);
        return;
      }
      if (!res?.started) {
        toast(res?.reason || '同步任务已在运行中');
        return;
      }
      if (res?.status?.running) {
        toast('已启动盘后数据同步，完成后将自动刷新');
        let tries = 0;
        const poll = async () => {
          tries += 1;
          try {
            const st = await apiFetch<{ running?: boolean; status?: string; step?: string }>('/api/sync/status');
            if (!st?.running) {
              if (st?.status === 'failed') toast(st.step || '盘后同步失败', true);
              else {
                toast('盘后数据同步完成');
                void qc.invalidateQueries();
              }
              return;
            }
          } catch {
            return;
          }
          if (tries < 40) window.setTimeout(() => void poll(), 3000);
        };
        window.setTimeout(() => void poll(), 3000);
      } else {
        toast(res?.status?.mode === 'live' ? '盘中行情已刷新' : '数据同步完成');
        void qc.invalidateQueries();
      }
    } catch (e) {
      toast(e instanceof Error ? `同步失败：${e.message}` : '同步失败', true);
    }
  };

  return (
    <div className="min-h-screen bg-canvas text-ink">
      {/* Desktop Broadsheet Index Rail */}
      <aside
        className={`fixed inset-y-0 left-0 z-50 hidden md:flex flex-col border-r transition-[width] duration-150 ${
          collapsed ? 'w-[60px]' : 'w-[196px]'
        }`}
        style={{ background: 'var(--rail-bg)', borderColor: 'var(--rail-line)' }}
      >
        <button
          type="button"
          onClick={() => onSelectTab('market')}
          onMouseEnter={() => setMastheadHoverKey((k) => k + 1)}
          onFocus={() => setMastheadHoverKey((k) => k + 1)}
          className={`relative overflow-hidden flex h-[60px] shrink-0 flex-col justify-center border-b text-left ${
            collapsed ? 'items-center px-0' : 'px-5'
          }`}
          style={{ borderColor: 'var(--rail-line)' }}
          aria-label="AIStock4A 大盘"
        >
          <HexagonBackground hexagonSize={34} fade="bottom" interactive />
          {collapsed ? (
            <span className="relative z-10 font-display text-[17px] font-bold tracking-[-0.03em] text-ink">
              <ShuffleText
                text="A"
                triggerKey={mastheadHoverKey}
                triggerOnHover={false}
                duration={0.28}
                stagger={0.02}
              />
              <span className="text-up">
                <ShuffleText
                  text="4"
                  triggerKey={mastheadHoverKey}
                  triggerOnHover={false}
                  duration={0.28}
                  stagger={0.02}
                />
              </span>
            </span>
          ) : (
            <div className="relative z-10 flex flex-col">
              <span className="font-display text-[20px] font-bold leading-none tracking-[-0.02em] text-ink">
                <ShuffleText
                  text="AIStock"
                  triggerKey={mastheadHoverKey}
                  triggerOnHover={false}
                  duration={0.28}
                  stagger={0.02}
                />
                <span className="text-up">
                  <ShuffleText
                    text="4A"
                    triggerKey={mastheadHoverKey}
                    triggerOnHover={false}
                    duration={0.28}
                    stagger={0.02}
                  />
                </span>
              </span>
              <span className="mt-1 text-[11.5px] tracking-[0.04em]" style={{ color: 'var(--rail-muted)' }}>
                量化投研简报
              </span>
            </div>
          )}
        </button>

        <nav className="flex-1 overflow-y-auto px-2.5 py-3.5" aria-label="功能导航">
          {NAV_GROUPS.map((group, gi) => (
            <div
              key={group}
              className={gi > 0 ? 'mt-4 border-t pt-3.5' : ''}
              style={gi > 0 ? { borderColor: 'var(--rail-line)' } : undefined}
            >
              {!collapsed && (
                <div
                  className="mb-1.5 px-2.5 text-[11px] font-medium tracking-[0.04em]"
                  style={{ color: 'var(--rail-muted)' }}
                >
                  {group}
                </div>
              )}
              <div className="space-y-0.5">
                {NAV_ITEMS.filter((i) => i.group === group).map((item) => {
                  const Icon = item.icon;
                  const active = activeTab === item.id;
                  return (
                    <button
                      key={item.id}
                      type="button"
                      title={item.pageTitle}
                      aria-current={active ? 'page' : undefined}
                      onClick={() => onSelectTab(item.id)}
                      className={`group relative flex h-[34px] w-full items-center rounded-[2px] text-[13px] transition-colors ${
                        collapsed ? 'justify-center px-0' : 'gap-2.5 px-2.5'
                      } ${
                        active
                          ? 'font-semibold'
                          : 'font-normal hover:bg-black/[0.035] dark:hover:bg-white/[0.04]'
                      }`}
                      style={
                        active
                          ? {
                              background: 'var(--rail-active-bg)',
                              color: 'var(--rail-active-text)',
                            }
                          : { color: 'var(--rail-text)' }
                      }
                    >
                      {active && (
                        <span
                          className="absolute left-0 top-1 bottom-1 w-[2.5px]"
                          style={{ background: 'var(--rail-active-bar)' }}
                        />
                      )}
                      <Icon className="h-[15px] w-[15px] shrink-0 opacity-80" strokeWidth={active ? 2 : 1.6} />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <button
          type="button"
          onClick={toggleFold}
          className={`flex h-[44px] shrink-0 items-center border-t text-[12px] text-muted transition-colors hover:text-ink ${
            collapsed ? 'justify-center px-0' : 'gap-2.5 px-5'
          }`}
          style={{ borderColor: 'var(--rail-line)' }}
          aria-expanded={!collapsed}
          title={collapsed ? '展开导航' : '收起导航'}
        >
          {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
          {!collapsed && <span>收起目录</span>}
        </button>
      </aside>

      {/* Main Column */}
      <div
        className={`flex min-h-screen flex-col pb-16 md:pb-0 transition-[padding] duration-150 ${
          collapsed ? 'md:pl-[60px]' : 'md:pl-[196px]'
        }`}
      >
        {/* Archival Editorial Topbar */}
        <header
          className="sticky top-0 z-40 flex h-[60px] items-center gap-3 overflow-visible border-b bg-canvas px-4 md:px-8"
          style={{ borderColor: 'var(--line)' }}
        >
          <TopbarBusyBar />
          <button
            type="button"
            onClick={() => setMobileDrawer(true)}
            className="relative z-10 grid h-8 w-8 shrink-0 place-items-center text-metric hover:text-ink md:hidden"
            aria-label="全部功能"
          >
            <Menu className="h-5 w-5" />
          </button>

          <h1 className="font-display relative z-10 shrink-0 text-[21px] md:text-[23px] font-bold tracking-[-0.02em] text-ink">
            <ShuffleText
              text={currentItem.pageTitle}
              triggerKey={activeTab}
              shuffleDirection="up"
              duration={0.28}
              stagger={0.02}
            />
          </h1>

          <div className="relative z-10 ml-auto flex flex-1 items-center justify-end gap-2.5 min-w-0">
            <div className="hidden sm:flex flex-1 justify-end max-w-[290px]">
              <GlobalSearch onSelectStock={onSelectStock} onSelectSector={onSelectSector} />
            </div>

            <button
              type="button"
              onClick={onOpenAI}
              title="打开 AI 研判与多轮追问"
              className="editorial-btn inline-flex h-8 shrink-0 items-center gap-1.5 border border-line bg-panel2/70 px-3 text-[12px] font-semibold text-ink hover:border-muted hover:bg-panel2"
            >
              <BookOpen className="h-3.5 w-3.5 text-up" strokeWidth={1.8} />
              <span className="hidden lg:inline">AI 研判</span>
            </button>

            <button
              type="button"
              onClick={toggleTheme}
              title="切换深浅纸色"
              aria-label="切换深浅纸色"
              className="editorial-btn grid h-8 w-8 shrink-0 place-items-center border border-line text-metric hover:border-ink hover:text-ink"
            >
              {theme === 'dark' ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
            </button>

            {authEnabled && (
              <div ref={userRef} className="relative">
                <button
                  type="button"
                  onClick={() => (isLoggedIn && user ? setUserMenuOpen((o) => !o) : openLoginModal())}
                  className="editorial-btn inline-flex h-8 max-w-[120px] items-center gap-1.5 border border-line px-2.5 text-[12px] font-medium text-ink hover:border-ink"
                >
                  <User className="h-3.5 w-3.5 shrink-0 text-muted" />
                  <span className="truncate">{user?.username || '登录'}</span>
                </button>
                {userMenuOpen && (
                  <div className="desk-float absolute right-0 top-[calc(100%+8px)] z-50 w-48 p-1.5">
                    <div className="border-b border-line px-2.5 py-2 text-[11.5px] text-muted">
                      当前账号 <b className="ml-1 text-ink">{user?.username || '—'}</b>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setUserMenuOpen(false);
                        openLoginModal();
                      }}
                      className="mt-1 flex w-full items-center gap-2 px-2.5 py-2 text-[12.5px] text-ink hover:bg-panel2"
                    >
                      <User className="h-3.5 w-3.5 text-muted" />
                      切换账号
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setUserMenuOpen(false);
                        void logout();
                      }}
                      className="flex w-full items-center gap-2 px-2.5 py-2 text-[12.5px] text-up hover:bg-panel2"
                    >
                      <LogOut className="h-3.5 w-3.5" />
                      退出登录
                    </button>
                  </div>
                )}
              </div>
            )}

            <div ref={cfgRef} className="relative">
              <button
                type="button"
                onClick={() => setCfgOpen((o) => !o)}
                title="配置与运维"
                aria-label="配置与运维"
                className="editorial-btn grid h-8 w-8 shrink-0 place-items-center border border-line text-metric hover:border-ink hover:text-ink"
              >
                <Settings className="h-3.5 w-3.5" />
              </button>

              {cfgOpen && (
                <div className="desk-float absolute right-0 top-[calc(100%+8px)] z-50 w-[290px] p-2">
                  <div className="border-b border-line px-2.5 pb-2 pt-1 text-[12px] font-semibold text-ink">
                    配置与运维
                  </div>
                  <div className="mt-1 space-y-0.5">
                    {[
                      { href: '/static/config.html', title: '系统设置', sub: 'AI 模型、数据源与密钥配置' },
                      { href: '/static/config.html#notify', title: '盘中提醒', sub: '通知渠道、巡检频率与仓位提示' },
                      { href: '/static/autotrade.html', title: '自动交易', sub: '交易开关、限额与试算' },
                      { href: '/static/jobs.html', title: '调度任务', sub: '运行计划与系统健康报告' },
                      { href: '/static/ops.html', title: '运行监控', sub: '实例状态与数据检查' },
                      { href: '/?legacy=1', title: '切换经典版界面', sub: '临时切回旧版单文件主站' },
                      { href: '/?view=mobile', title: '经典手机版视图', sub: '轻量移动端直出页面' },
                    ].map((link) => (
                      <a
                        key={link.href}
                        href={link.href}
                        className="flex items-center justify-between rounded-[2px] px-2.5 py-2 text-ink transition-colors hover:bg-panel2"
                      >
                        <div className="min-w-0">
                          <div className="text-[13px] font-semibold">{link.title}</div>
                          <div className="truncate text-[11.5px] text-muted">{link.sub}</div>
                        </div>
                        <ExternalLink className="h-3.5 w-3.5 shrink-0 text-muted" />
                      </a>
                    ))}
                    <button
                      type="button"
                      onClick={() => void triggerSync()}
                      className="flex w-full items-center justify-between rounded-[2px] px-2.5 py-2 text-left text-ink transition-colors hover:bg-panel2"
                    >
                      <div>
                        <div className="text-[13px] font-semibold">快速同步数据</div>
                        <div className="text-[11.5px] text-muted">拉取最新指数、板块与自选行情</div>
                      </div>
                      <RefreshCw className="h-3.5 w-3.5 shrink-0 text-muted" />
                    </button>
                  </div>
                  <div className="mt-1.5 flex items-center justify-between border-t border-line px-2.5 pt-2.5 pb-1">
                    <span className="text-[12px] font-medium text-metric">界面主题</span>
                    <div className="inline-flex gap-0.5 rounded-[2px] border border-line bg-panel2 p-0.5">
                      {(['light', 'dark'] as const).map((m) => (
                        <button
                          key={m}
                          type="button"
                          onClick={() => setTheme(m)}
                          className={`rounded-[2px] px-2.5 py-1 text-[11.5px] font-medium transition-colors ${
                            theme === m
                              ? 'border border-line bg-panel font-semibold text-ink'
                              : 'border border-transparent text-muted hover:text-ink'
                          }`}
                        >
                          {m === 'light' ? '浅色' : '深色'}
                        </button>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        </header>

        {/* Main Workspace Body */}
        <main className="flex-1 min-w-0">{children}</main>
      </div>

      {/* Mobile Bottom Navigation */}
      <nav
        aria-label="移动端主导航"
        className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 border-t border-line bg-panel pb-[env(safe-area-inset-bottom)] md:hidden"
      >
        {MOBILE_PRIMARY.map((id) => {
          const item = NAV_ITEMS.find((n) => n.id === id)!;
          const Icon = item.icon;
          const active = activeTab === id;
          return (
            <button
              key={id}
              type="button"
              onClick={() => onSelectTab(id)}
              className={`flex flex-col items-center justify-center gap-0.5 border-t-2 py-2 text-[11.5px] transition-colors ${
                active ? 'border-up font-semibold text-ink' : 'border-transparent text-muted'
              }`}
            >
              <Icon className="h-[18px] w-[18px]" strokeWidth={active ? 2 : 1.65} />
              <span>{item.label.slice(0, 4)}</span>
            </button>
          );
        })}
      </nav>

      {/* Mobile Full Drawer */}
      {mobileDrawer && (
        <div
          className="fixed inset-0 z-50 bg-black/45 md:hidden"
          onClick={() => setMobileDrawer(false)}
        >
          <div
            className="absolute inset-y-0 left-0 flex w-[264px] flex-col border-r border-line p-3"
            style={{ background: 'var(--rail-bg)' }}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-3 flex items-center justify-between border-b border-line pb-3 px-2">
              <span className="font-display text-[17px] font-bold tracking-[-0.03em]">
                <ShuffleText text="AIStock" duration={0.28} stagger={0.02} />
                <span className="text-up">
                  <ShuffleText text="4A" duration={0.28} stagger={0.02} />
                </span>
              </span>
              <button
                type="button"
                onClick={() => setMobileDrawer(false)}
                className="editorial-btn border border-line px-2 py-0.5 text-[11.5px] text-metric hover:border-ink hover:text-ink"
              >
                关闭
              </button>
            </div>
            <div className="mb-3">
              <GlobalSearch
                onSelectStock={(c) => {
                  setMobileDrawer(false);
                  onSelectStock(c);
                }}
                onSelectSector={(c) => {
                  setMobileDrawer(false);
                  onSelectSector(c);
                }}
              />
            </div>
            <div className="flex-1 overflow-y-auto space-y-3">
              {NAV_GROUPS.map((group) => (
                <div key={group}>
                  <div className="mb-1 px-2 text-[11.5px] font-medium text-muted">{group}</div>
                  {NAV_ITEMS.filter((i) => i.group === group).map((item) => {
                    const Icon = item.icon;
                    const active = activeTab === item.id;
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => {
                          setMobileDrawer(false);
                          onSelectTab(item.id);
                        }}
                        className={`relative flex h-9 w-full items-center gap-2.5 rounded-[2px] px-3 text-[13px] transition-colors ${
                          active ? 'font-semibold text-ink' : 'text-metric hover:text-ink'
                        }`}
                        style={
                          active
                            ? {
                                background: 'var(--rail-active-bg)',
                                color: 'var(--rail-active-text)',
                              }
                            : undefined
                        }
                      >
                        {active && (
                          <span
                            className="absolute left-0 top-1 bottom-1 w-[2.5px]"
                            style={{ background: 'var(--rail-active-bar)' }}
                          />
                        )}
                        <Icon className="h-4 w-4 shrink-0 opacity-80" strokeWidth={active ? 2 : 1.6} />
                        <span>{item.label}</span>
                      </button>
                    );
                  })}
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
