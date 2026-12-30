import { type ComponentType, useEffect, useRef, useState } from 'react';
import { authApi, AuthApiError, clearAuthSession, SsoEmailRequired, tokenManager } from '../api/auth';
import type { SsoEmailProfile, SsoEmailChallenge } from '../api/auth';
import { useLocation } from 'react-router-dom';
import { authPath } from '../utils/sso';
import AuthPageFrame from './AuthPageFrame';

const gaiaCallback = 'https://gaia.tashan.ac.cn/auth/callback';

export type AuthFormProps = { onAuthorized?: (token: string) => void };

// Unmount credentials and CAPTCHA before starting the SSO flow. A reload during
// verification can resume from the session instead of registering twice.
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
type RetryReason = 'verified' | 'conflict' | 'retry';

function changeAccount({ token, params }: Request) {
  if (tokenManager.get() === token) clearAuthSession();
  const login = authPath('/login', params, true);
  window.location.replace(import.meta.env.BASE_URL + login.slice(1));
}

// Only the authorization server decides whether this user and client require a verified address.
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

  if (profile) return <VerifyEmail token={token} params={params} profile={profile} reason={attempt.reason} retry={retry} />;
  if (error) return (
    <AuthPageFrame unified title="暂时无法返回原网站">
      <h1 className="text-center">暂时无法返回原网站</h1>
      <p className="my-4 text-sm text-red-700" role="alert">{error}</p>
      <button className="w-full" type="button" onClick={() => retry('retry')}>重新授权</button>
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

function VerifyEmail({ token, params, profile, retry, reason }: Request & {
  profile: SsoEmailProfile;
  retry: (reason: RetryReason) => void;
  reason?: RetryReason;
}) {
  const [email, setEmail] = useState(profile.email);
  const [challenge, setChallenge] = useState<SsoEmailChallenge>();
  const [code, setCode] = useState('');
  const [resendAt, setResendAt] = useState(0);
  const [remaining, setRemaining] = useState(0);
  const [busy, setBusy] = useState<'send' | 'verify'>();
  const [error, setError] = useState('');
  const codeField = useRef<HTMLInputElement>(null);
  const emailField = useRef<HTMLInputElement>(null);
  const redirect = params.get('sso_redirect')!;
  const gaia = redirect === gaiaCallback;

  useEffect(() => {
    if (!resendAt) return;
    const timer = setInterval(() => {
      const seconds = Math.max(0, Math.ceil((resendAt - Date.now()) / 1000));
      setRemaining(seconds);
      if (!seconds) clearInterval(timer);
    }, 1000);
    return () => clearInterval(timer);
  }, [resendAt]);

  useEffect(() => { (challenge ? codeField : emailField).current?.focus(); }, [challenge]);

  async function submit(action: 'send' | 'verify') {
    if (busy || (action === 'send' && remaining)) return;
    const address = email.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) {
      setError('请输入完整的邮箱地址');
      return;
    }
    if (tokenManager.get() !== token) {
      setError('登录状态已变更，请重新登录');
      return;
    }
    const body = {
      email: address, profile_version: profile.profile_version,
      client_id: params.get('sso_client')!, redirect_uri: redirect, state: params.get('sso_state'),
      code_challenge: params.get('sso_code_challenge'), code_challenge_method: 'S256' as const,
    };
    setBusy(action);
    setError('');
    try {
      if (action === 'send') {
        const sent = await authApi.sendSsoEmail(token, body);
        setEmail(address);
        setChallenge(sent);
        setRemaining(sent.resend_after);
        setResendAt(Date.now() + sent.resend_after * 1000);
        setCode('');
      } else if (challenge) {
        await authApi.verifySsoEmail(token, { ...body, challenge_id: challenge.challenge_id, code });
        retry('verified');
      }
    } catch (err) {
      if (action === 'send' && err instanceof AuthApiError && err.retryAfter) {
        setRemaining(err.retryAfter);
        setResendAt(Date.now() + err.retryAfter * 1000);
      }
      if (err instanceof AuthApiError && err.status === 409) retry('conflict');
      else if (err instanceof AuthApiError && err.status === 401) changeAccount({ token, params });
      else setError(err instanceof AuthApiError ? err.message : '网络连接异常，请稍后重试');
    } finally {
      setBusy(undefined);
    }
  }

  return (
    <AuthPageFrame unified title="验证通知邮箱">
      <h1 className="mb-2 text-center">验证通知邮箱</h1>
      <p className="mb-5 text-sm leading-6 text-gray-500">
        验证后，邮箱将保存到你的他山账号{gaia ? '，用于接收赛事和账号通知。' : '，用于接收账号通知。'}
      </p>
      {reason === 'conflict' || reason === 'verified' ? (
        <p role="status" className="mb-4 text-sm text-blue-700">统一资料已更新，请核对最新邮箱后重新验证。</p>
      ) : null}
      <form className="space-y-4" onSubmit={e => { e.preventDefault(); void submit(challenge ? 'verify' : 'send'); }}>
        <div>
          <label htmlFor="sso-email">邮箱地址</label>
          <input id="sso-email" type="email" autoComplete="email" maxLength={180} required ref={emailField}
            placeholder="请输入常用邮箱" value={email} disabled={!!busy}
            onChange={e => { setEmail(e.target.value); setChallenge(undefined); setCode(''); setError(''); }} />
        </div>
        {challenge && (
          <div>
            <p role="status" className="mb-3 text-sm text-gray-500">验证码已发送，{Math.ceil(challenge.expires_in / 60)} 分钟内有效。未收到时请检查垃圾邮件。</p>
            <label htmlFor="sso-email-code">邮箱验证码</label>
            <input id="sso-email-code" ref={codeField} autoComplete="one-time-code" inputMode="numeric" required
              pattern="[0-9]{6}" maxLength={6} placeholder="请输入 6 位验证码" disabled={!!busy}
              value={code} onChange={e => setCode(e.target.value.replace(/\D/g, ''))} />
            <button type="button" disabled={!!busy || remaining > 0} className="text-sm text-[#256381] disabled:opacity-60"
              onClick={() => void submit('send')}>
              {remaining ? remaining + ' 秒后可重新发送' : '重新发送验证码'}
            </button>
          </div>
        )}
        {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
        <button type="submit" className="w-full disabled:opacity-60" disabled={!!busy || (challenge ? code.length !== 6 : remaining > 0)}>
          {busy === 'send' ? '正在发送…' : busy === 'verify' ? '正在验证…' : challenge ? '验证并继续' :
            remaining ? remaining + ' 秒后可重新发送' : '发送邮箱验证码'}
        </button>
      </form>
      {gaia && <p className="mt-4 text-sm leading-6 text-gray-500">赛事站的登录请求 5 分钟内有效。若返回时已超时，请从赛事站重新登录。</p>}
      <SwitchAccount token={token} params={params} disabled={!!busy} />
    </AuthPageFrame>
  );
}
