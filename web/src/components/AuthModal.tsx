import { useEffect, useState, type FormEvent } from 'react';
import { useAuth } from '../context/AuthContext';
import { ModalShell } from './ui';
import { ShuffleText } from './reactbits/Shuffle';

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
    <ModalShell
      open={modalOpen}
      onClose={closeLoginModal}
      dismissible={canDismiss}
      maxWidthClass="max-w-[400px]"
      ariaLabel={mode === 'login' ? '登录 AIStock4A' : '创建研究账号'}
      title={
        <ShuffleText
          text={mode === 'login' ? '登录 AIStock4A' : '创建研究账号'}
          triggerKey={mode}
          duration={0.28}
          stagger={0.02}
        />
      }
      subtitle={
        authRequired
          ? '当前实例已启用访问鉴权，请登录后进入工作台。'
          : '登录后可同步管理持仓记录、风控报告与个股档案。'
      }
    >
      {allowRegister && (
        <div className="mb-4 flex gap-5 border-b border-line">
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

      <form onSubmit={onSubmit} className="space-y-4">
        <label className="block">
          <span className="mb-1.5 block text-[12px] font-medium text-metric">用户名</span>
          <input
            type="text"
            autoComplete="username"
            autoFocus
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder="请输入用户名"
            className="editorial-input w-full"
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
            className="editorial-input w-full"
            required
          />
        </label>

        {error && (
          <div
            role="alert"
            className="border-l-2 border-up px-3 py-2 text-[12.5px] font-medium text-up"
            style={{ backgroundColor: 'var(--up-wash)' }}
          >
            {error}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting}
          className="editorial-btn h-9 w-full bg-action text-[13px] font-semibold text-action-ink hover:opacity-90 disabled:opacity-50"
        >
          {submitting ? '登录中…' : mode === 'login' ? '登录' : '注册并登录'}
        </button>
      </form>
    </ModalShell>
  );
}
