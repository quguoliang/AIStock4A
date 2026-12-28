import { useEffect, useState, type FormEvent } from 'react';
import { X } from 'lucide-react';
import { useAuth } from '../context/AuthContext';

export function AuthModal() {
  const { modalOpen, closeLoginModal, login, authRequired, allowRegister, isLoggedIn } = useAuth();
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const canDismiss = !(authRequired && !isLoggedIn);

  useEffect(() => {
    if (!modalOpen) {
      setError('');
      setPassword('');
    }
  }, [modalOpen]);

  useEffect(() => {
    if (!modalOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && canDismiss) closeLoginModal();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [modalOpen, canDismiss, closeLoginModal]);

  if (!modalOpen) return null;

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) {
      setError('请填写用户名和密码');
      return;
    }
    setSubmitting(true);
    setError('');
    try {
      await login(username.trim(), password, mode);
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请检查凭据');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && canDismiss) closeLoginModal();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="登录 AIStock4A"
        className="desk-float relative w-full max-w-[390px] p-7"
      >
        {canDismiss && (
          <button
            type="button"
            onClick={closeLoginModal}
            aria-label="关闭"
            className="absolute right-4 top-4 grid h-7 w-7 place-items-center text-muted hover:text-ink"
          >
            <X className="h-4 w-4" />
          </button>
        )}

        <h2 className="font-display text-[22px] font-bold tracking-[-0.02em] text-ink">
          {mode === 'login' ? 'AIStock4A · 身份核验' : '创建研究账号'}
        </h2>
        <p className="mt-1.5 text-[12.5px] text-muted">
          {authRequired
            ? '当前实例已启用访问鉴权，请登录后进入投研工作台。'
            : '登录后可同步管理个人持仓、风控报告与深度档案。'}
        </p>

        {allowRegister && (
          <div className="mt-4 flex gap-5 border-b border-line">
            {(['login', 'register'] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => {
                  setMode(m);
                  setError('');
                }}
                className={`-mb-px border-b-2 pb-2 text-[13px] transition-colors ${
                  mode === m ? 'border-ink font-semibold text-ink' : 'border-transparent text-muted hover:text-ink'
                }`}
              >
                {m === 'login' ? '登录' : '注册'}
              </button>
            ))}
          </div>
        )}

        <form onSubmit={onSubmit} className="mt-5 space-y-4">
          <label className="block">
            <span className="mb-1 block text-[12px] font-medium text-metric">用户名</span>
            <input
              type="text"
              autoComplete="username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="请输入用户名"
              className="h-9 w-full rounded-[2px] border border-line bg-canvas px-3 text-[13.5px] text-ink outline-none focus:border-ink"
              required
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-[12px] font-medium text-metric">密码</span>
            <input
              type="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={mode === 'login' ? '请输入密码' : '至少 8 位密码'}
              className="h-9 w-full rounded-[2px] border border-line bg-canvas px-3 text-[13.5px] text-ink outline-none focus:border-ink"
              required
            />
          </label>

          {error && <div className="text-[12.5px] font-medium text-up">{error}</div>}

          <button
            type="submit"
            disabled={submitting}
            className="editorial-btn h-10 w-full bg-action text-[13px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
          >
            {submitting ? '核验中…' : mode === 'login' ? '进入工作台' : '注册并登录'}
          </button>
        </form>
      </div>
    </div>
  );
}
