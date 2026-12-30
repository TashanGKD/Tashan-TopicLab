import { type ComponentType, useEffect, useState } from 'react';
import { authApi, AuthApiError, clearAuthSession, SsoEmailRequired, tokenManager } from '../api/auth';
import type { SsoEmailProfile } from '../api/auth';
import { Link, useLocation } from 'react-router-dom';
import { authPath } from '../utils/sso';
import AuthPageFrame from './AuthPageFrame';

const gaiaCallback = 'https://gaia.tashan.ac.cn/auth/callback';

export type AuthFormProps = { onAuthorized?: (token: string) => void };

// Unmount credentials and CAPTCHA before starting the SSO flow. A reload during
// profile completion can resume from the session instead of registering twice.
export default function SsoHandoff({ Form }: { Form: ComponentType<AuthFormProps> }) {
  const { search, pathname } = useLocation();
  const params = new URLSearchParams(search);
  const active = Boolean(params.get('sso_client') && params.get('sso_redirect'));
  const resume = /\/login\/?$/.test(pathname) || params.get('sso_redirect') === gaiaCallback;
  const [token, setToken] = useState(() => active && resume ? tokenManager.get() : null);
  if (active && token) return <Authorize key={search} token={token} params={params} />;
  return <Form onAuthorized={active ? setToken : undefined} />;
}

type Request = { token: string; params: URLSearchParams };
type RetryReason = 'saved' | 'conflict' | 'retry';

function changeAccount({ token, params }: Request) {
  if (tokenManager.get() === token) clearAuthSession();
  const login = authPath('/login', params, true);
  window.location.replace(import.meta.env.BASE_URL + login.slice(1));
}

// Only the authorization server decides whether this user and client require an email address.
function Authorize({ token, params }: Request) {
  const [attempt, setAttempt] = useState<{ reason?: RetryReason }>({});
  const [profile, setProfile] = useState<SsoEmailProfile>();
  const [error, setError] = useState('');
  const query = params.toString();

  useEffect(() => {
    let current = true;
    const request = new URLSearchParams(query);
    const redirect = request.get('sso_redirect')!;
    const state = request.get('sso_state');
    async function authorize() {
      if (!current) return;
      try {
        const { code } = await authApi.ssoAuthorize(token, request.get('sso_client')!, redirect, state, request.get('sso_code_challenge'));
        if (!current) return;
        if (tokenManager.get() !== token || !code) throw new Error('登录状态已变更，请重新登录');
        const target = new URL(redirect);
        target.searchParams.set('code', code);
        if (state) target.searchParams.set('state', state);
        window.location.replace(target.toString());
      } catch (err) {
        if (!current) return;
        if (err instanceof SsoEmailRequired) {
          setProfile(err.profile);
        } else if (err instanceof AuthApiError && err.status === 401) {
          changeAccount({ token, params: request });
        } else {
          setError(err instanceof Error ? err.message : '跨站登录授权失败');
        }
      }
    }
    // Skip the discarded effect in Strict Mode, so it cannot request a second code.
    void Promise.resolve().then(authorize);
    return () => { current = false; };
  }, [attempt, token, query]);

  function retry(reason: RetryReason) {
    setProfile(undefined);
    setError('');
    setAttempt({ reason });
  }

  if (profile) return <ContactEmail token={token} params={params} profile={profile} reason={attempt.reason} retry={retry} />;
  if (error) return (
    <AuthPageFrame unified title="暂时无法返回原网站">
      <h1 className="text-center">暂时无法返回原网站</h1>
      <p className="my-4 text-sm text-red-700" role="alert">{error}</p>
      <button className="w-full" type="button" onClick={() => retry('retry')}>重新授权</button>
      <div className="mt-4 text-center text-sm"><Link to="/sso/account">在用户中心管理关联网站</Link></div>
      <SwitchAccount token={token} params={params} />
    </AuthPageFrame>
  );
  return (
    <AuthPageFrame unified title="正在返回原网站">
      <h1 className="text-center" role="status">正在返回原网站</h1>
      <p className="mt-2 text-center text-sm text-gray-500">正在确认授权，请稍候…</p>
    </AuthPageFrame>
  );
}

function SwitchAccount(props: Request & { disabled?: boolean }) {
  return (
    <div className="mt-2 text-center text-sm">
      <button type="button" disabled={props.disabled} className="text-[#256381] hover:underline" onClick={() => changeAccount(props)}>
        退出并切换账号
      </button>
    </div>
  );
}

function ContactEmail({ token, params, profile, retry, reason }: Request & {
  profile: SsoEmailProfile;
  retry: (reason: RetryReason) => void;
  reason?: RetryReason;
}) {
  const [email, setEmail] = useState(profile.email);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const redirect = params.get('sso_redirect')!;
  const gaia = redirect === gaiaCallback;

  async function submit() {
    if (busy) return;
    const address = email.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
      setError('请输入完整的邮箱地址');
      return;
    }
    if (tokenManager.get() !== token) {
      setError('登录状态已变更，请重新登录');
      return;
    }
    setBusy(true);
    setError('');
    try {
      await authApi.saveSsoEmail(token, {
        email: address, profile_version: profile.profile_version,
        client_id: params.get('sso_client')!, redirect_uri: redirect, state: params.get('sso_state'),
        code_challenge: params.get('sso_code_challenge'), code_challenge_method: 'S256',
      });
      retry('saved');
    } catch (err) {
      if (err instanceof AuthApiError && err.status === 409) retry('conflict');
      else if (err instanceof AuthApiError && err.status === 401) changeAccount({ token, params });
      else setError(err instanceof AuthApiError ? err.message : '网络连接异常，请稍后重试');
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthPageFrame unified title="填写通知邮箱">
      <h1 className="mb-2 text-center">填写通知邮箱</h1>
      <p className="mb-5 text-sm leading-6 text-gray-500">
        邮箱将保存到你的他山账号，用于接收他山欢迎邮件{gaia ? '和后续的 Gaia 赛事通知' : ''}。无需邮箱验证码。
      </p>
      {reason === 'conflict' || reason === 'saved' ? (
        <p role="status" className="mb-4 text-sm text-blue-700">账号资料已更新，请核对邮箱后继续。</p>
      ) : null}
      <form className="space-y-4" onSubmit={e => { e.preventDefault(); void submit(); }}>
        <div>
          <label htmlFor="sso-email">邮箱地址</label>
          <input id="sso-email" type="email" autoComplete="email" maxLength={180} required autoFocus
            placeholder="请输入常用邮箱" value={email} disabled={busy}
            onChange={e => { setEmail(e.target.value); setError(''); }} />
        </div>
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        <button type="submit" className="w-full disabled:opacity-60" disabled={busy || !email.trim()}>
          {busy ? '正在保存…' : '保存并继续'}
        </button>
      </form>
      <SwitchAccount token={token} params={params} disabled={busy} />
    </AuthPageFrame>
  );
}
