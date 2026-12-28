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
      className="fixed inset-0 z-[150] flex items-center justify-center bg-black/55 p-4 backdrop-blur-[3px]"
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
            className="absolute right-4 top-4 grid h-7 w-7 place-items-center rounded-lg text-muted hover:bg-panel2 hover:text-ink"
          >
            <X className="h-4 w-4" />
          </button>
        )}

        <h2 className="font-display text-[20px] font-bold tracking-[-0.025em] text-ink">
          {mode === 'login' ? '登录 AIStock4A' : '创建账号'}
        </h2>
        <p className="mt-1 text-[13px] text-muted">
          {authRequired
            ? '当前实例已开启访问鉴权，请登录后继续使用'
            : '登录后可查看和管理个人持仓、风控报告与研究档案'}
        </p>

        {allowRegister && (
          <div className="mt-4 grid grid-cols-2 gap-1 rounded-[10px] border border-line bg-panel2 p-1">
            {(['login', 'register'] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => {
                  setMode(m);
                  setError('');
                }}
                className={`rounded-lg py-1.5 text-[12.5px] font-semibold transition-colors ${
                  mode === m ? 'bg-panel text-ink shadow-sm' : 'text-muted hover:text-ink'
                }`}
              >
                {m === 'login' ? '登录' : '注册'}
              </button>
            ))}
          </div>
        )}

        <form onSubmit={onSubmit} className="mt-5 space-y-3.5">
          <label className="block">
            <span className="mb-1.5 block text-[12px] font-medium text-metric">用户名</span>
            <input
              type="text"
              autoComplete="username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="请输入用户名"
              className="h-10 w-full rounded-[10px] border border-line bg-panel2 px-3 text-[13.5px] text-ink outline-none focus:border-ink"
              required
            />
          </label>
          <label className="block">
            <span className="mb-1.5 block text-[12px] font-medium text-metric">密码</span>
            <input
              type="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={mode === 'login' ? '请输入密码' : '至少 8 位密码'}
              className="h-10 w-full rounded-[10px] border border-line bg-panel2 px-3 text-[13.5px] text-ink outline-none focus:border-ink"
              required
            />
          </label>

          {error && <div className="text-[12.5px] font-medium text-up">{error}</div>}

          <button
            type="submit"
            disabled={submitting}
            className="h-10 w-full rounded-[10px] bg-action text-[13.5px] font-semibold text-action-ink transition-opacity hover:opacity-92 disabled:opacity-50"
          >
            {submitting ? '请稍候…' : mode === 'login' ? '登录' : '注册并登录'}
          </button>
        </form>
      </div>
    </div>
  );
}
