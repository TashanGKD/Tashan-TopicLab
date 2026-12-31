import { useEffect, useState, type FormEvent } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { accountApi, type Account, type Connection } from '../api/account';
import { AuthApiError, clearAuthSession, tokenManager } from '../api/auth';
import AuthPasswordInput from '../components/AuthPasswordInput';
import { useCaptcha } from '../hooks/useCaptcha';
import '../components/UnifiedAuth.css';
import SharedProfileSection from './SharedProfileSection';
import './AccountCenter.css';

const login = '/sso/login?next=/sso/account';
const passwordFailure = '暂时无法确认密码修改结果，请稍后再试';
const labels = { username: '昵称', phone: '手机号', email: '通知邮箱' };
type Field = keyof typeof labels;
type Editor = Field | Connection | 'shared' | 'password';
type LoginChange = 'phone' | 'password';
type ErrorHandler = (error: unknown) => void;

export default function AccountCenter() {
  const [token, setToken] = useState(tokenManager.get);
  const [changed, setChanged] = useState<LoginChange>();
  const [dirty, setDirty] = useState(false);
  useEffect(() => {
    const previous = document.title;
    document.title = '用户中心 · 他山统一认证';
    const sync = () => {
      const next = tokenManager.get();
      if (next) setChanged(undefined);
      setToken(next);
    };
    window.addEventListener('storage', sync);
    window.addEventListener('auth-change', sync);
    window.addEventListener('pageshow', sync);
    return () => {
      document.title = previous;
      window.removeEventListener('storage', sync);
      window.removeEventListener('auth-change', sync);
      window.removeEventListener('pageshow', sync);
    };
  }, []);

  if (!token && !changed) return <Navigate replace to={login} />;
  return (
    <div className="unified-auth account">
      <div className="unified-auth__shapes" aria-hidden="true"><i /><i /><i /></div>
      <div className="account-wrap">
        <header className="account-header">
          <img src={import.meta.env.BASE_URL + 'auth-center/logo_horizontal.png'} alt="他山" />
          <span>他山统一认证</span>
          {token && <button onClick={() => {
            if (!dirty || window.confirm('个人资料尚未保存，确定退出登录吗？')) clearAuthSession();
          }}>退出登录</button>}
        </header>
        {token ? <Dashboard key={token} token={token} onDirty={setDirty} onChanged={field => {
          setChanged(field);
          clearAuthSession();
        }} /> : (
          <section className="account-box" role="status">
            <h1>{changed === 'password' ? '密码已修改' : '手机号已换绑'}</h1>
            <p>{changed === 'password' ? '原有登录已失效，请用新密码重新登录。' : '原有登录已失效，请用新手机号和原密码重新登录。'}</p>
            <Link to={login} replace>重新登录 →</Link>
          </section>
        )}
      </div>
    </div>
  );
}

function Dashboard({ token, onChanged, onDirty }: {
  token: string; onChanged: (field: LoginChange) => void; onDirty: (dirty: boolean) => void;
}) {
  const [data, setData] = useState<Account>();
  const [edit, setEdit] = useState<Editor>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  function fail(e: unknown) {
    if (token !== tokenManager.get()) return;
    if (e instanceof AuthApiError && e.status === 401) {
      clearAuthSession();
      return;
    }
    // Password requests must never echo a response body or submitted fields.
    if (edit === 'password') {
      const status = e instanceof AuthApiError ? e.status : 0;
      if (status === 400) return setError('请检查当前密码，并确保新密码与当前密码不同');
      if (status === 403) return setError('请使用本人正式账号重新登录');
      if (status === 409) return setError('账号信息已变化，请刷新资料后重试');
      if (status === 422) return setError('请检查新密码是否符合要求');
      if (status === 429) return setError('尝试次数过多，请稍后再试');
      return setError(passwordFailure);
    }
    setError(e instanceof Error ? e.message : '操作失败，请重试');
  }

  useEffect(() => {
    let current = true;
    accountApi.load(token).then(account => {
      if (current && tokenManager.get() === token) setData(account);
    }).catch(e => { if (current) fail(e); });
    return () => { current = false; };
  }, [token, attempt]);

  function open(target?: Editor) {
    setError('');
    setMessage('');
    setEdit(target);
  }
  function reload() {
    open();
    setData(undefined);
    setAttempt(n => n + 1);
  }
  const warning = error && <div className="account-warning" role="alert">{error} <button onClick={reload} type="button">刷新资料</button></div>;
  if (!data) return <section className="account-box">{warning || <p role="status">正在读取账号信息…</p>}</section>;

  async function save(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!edit || edit === 'shared' || busy || !data) return;
    const form = new FormData(e.currentTarget);
    setError('');
    setBusy(true);
    try {
      let notice: string;
      if (typeof edit === 'object') {
        await accountApi.connect(token, edit.client_id, !edit.linked);
        setData({ ...data, connections: data.connections.map(site => site.client_id === edit.client_id
          ? { ...site, linked: !edit.linked, active_sessions: 0 } : site) });
        notice = edit.linked ? '已解除关联' : '已允许重新登录，请前往该网站登录';
      } else if (edit === 'phone') {
        await accountApi.change(token, String(form.get('phone')), String(form.get('code')), data.version);
        if (tokenManager.get() === token) onChanged(edit);
        return;
      } else if (edit === 'password') {
        const current = String(form.get('current_password') ?? '');
        const next = String(form.get('new_password') ?? '');
        if (!current) return setError('请填写当前登录密码');
        if (!next.trim() || Array.from(next).length < 8) return setError('新密码至少需要 8 个字符，不能全为空格');
        if (new TextEncoder().encode(next).length > 72) return setError('新密码不能超过 72 个字节');
        if (next === current) return setError('新密码不能与当前密码相同');
        if (next !== form.get('confirm_password')) return setError('两次输入的新密码不一致');
        const result = await accountApi.changePassword(token, current, next, data.version);
        if (tokenManager.get() !== token) return;
        if (result?.ok !== true) return setError(passwordFailure);
        onChanged(edit);
        return;
      } else {
        const profile = await accountApi.edit(token, edit, String(form.get('value')).trim(), data.version);
        if (tokenManager.get() !== token) return;
        setData({ ...data, ...profile });
        const cached = tokenManager.getUser();
        if (cached?.id === profile.id) {
          tokenManager.setUser({ ...cached, username: profile.username });
          window.dispatchEvent(new CustomEvent('auth-change'));
        }
        notice = labels[edit] + '已更新';
      }
      setEdit(undefined);
      setMessage(notice);
    } catch (e) { fail(e); }
    finally { setBusy(false); }
  }

  const actions = (text: string, danger = false) => (
    <>
      {warning}
      <div className="account-actions">
        <button type="button" disabled={busy} onClick={() => open()}>取消</button>
        <button className={danger ? 'danger' : 'primary'} type="submit" disabled={busy}>{busy ? '处理中…' : text}</button>
      </div>
    </>
  );

  // World uses this authenticated account directly. Only external clients have a revocable grant.
  const linked = 1 + data.connections.filter(site => site.linked).length;
  return <>
    <div className="account-intro">
      <h1>用户中心</h1>
      <span>他山账号 · {data.id}</span>
    </div>
    <div role="status" className="account-notice">{message}</div>
    <section className="account-box" aria-label="账号资料">
      <h2>账号资料</h2>
      {(Object.keys(labels) as Field[]).map(field => {
        const value = data[field];
        const phone = field === 'phone';
        const display = phone && value ? value.slice(0, -8) + ' **** ' + value.slice(-4) : value;
        return <div key={field} className="account-item">
          <div className="account-row">
            <span className="account-label">{labels[field]}</span>
            <strong>{display || '未设置'}</strong>
            {phone && !value ? <small>暂不支持自助换绑</small> : edit !== field &&
              <button aria-label={(phone ? '换绑' : '修改') + labels[field]} disabled={!!edit}
                onClick={() => open(field)}>{phone ? '换绑' : '修改'}</button>}
          </div>
          {edit === field && <form className="account-edit" onSubmit={save}>
            {field === 'phone'
              ? <PhoneEditor token={token} busy={busy} setBusy={setBusy} fail={fail} clear={() => setError('')} />
              : <>
                <label htmlFor="account-value">新{labels[field]}</label>
                <input id="account-value" name="value" autoFocus required disabled={busy}
                  defaultValue={value || ''} type={field === 'email' ? 'email' : 'text'}
                  autoComplete={field === 'email' ? 'email' : 'nickname'} maxLength={field === 'email' ? 180 : 80} />
                <p>{field === 'email' ? '用于接收他山通知，请核对地址。登录仍使用手机号。' : '关联网站下次读取统一资料时会获取新昵称。'}</p>
              </>}
            {actions(phone ? '确认换绑' : '保存')}
          </form>}
        </div>;
      })}
      <div className="account-item">
        <div className="account-row">
          <span className="account-label">登录密码</span>
          {edit !== 'password' && <button aria-label="修改密码" disabled={!!edit} onClick={() => open('password')}>修改</button>}
        </div>
        {edit === 'password' && <form className="account-edit" method="post" onSubmit={save}>
          <p>修改后需用新密码重新登录，关联网站也需要重新登录。</p>
          <label htmlFor="account-current-password">当前登录密码</label>
          <AuthPasswordInput unified autoFocus required id="account-current-password" name="current_password"
            aria-label="当前登录密码" autoComplete="current-password" disabled={busy} />
          <label htmlFor="account-new-password">新密码</label>
          <AuthPasswordInput unified required id="account-new-password" name="new_password" aria-label="新密码"
            autoComplete="new-password" disabled={busy} aria-describedby="account-password-help" />
          <p id="account-password-help">至少 8 个字符，最多 72 个字节。一个汉字通常占 3 个字节。</p>
          <label htmlFor="account-confirm-password">确认新密码</label>
          <AuthPasswordInput unified required id="account-confirm-password" name="confirm_password"
            aria-label="确认新密码" autoComplete="new-password" disabled={busy} />
          {actions('确认修改密码')}
        </form>}
      </div>
    </section>
    {data.shared_profile && <SharedProfileSection token={token} account={data} disabled={!!edit} editing={edit === 'shared'}
      onOpen={() => open('shared')} onClose={() => open()} onDirty={onDirty}
      onUpdate={updated => setData(updated.id === data.id
        ? { account_history: data.account_history, ...updated }
        : updated)}
      onSaved={() => { open(); setMessage('个人资料已更新'); }} />}
    <section className="account-box" aria-label="关联网站">
      <h2>关联网站 <span>{linked}</span></h2>
      <p>他山世界与统一认证共用账号。已授权的网站可单独解绑，解绑后会保留站内数据。</p>
      {!data.sso_enabled && <p className="account-warning">此账号的跨站登录已停用。</p>}
      <div className="account-item account-row">
        <div className="account-site">
          <strong>他山世界</strong>
          <span className="connected">共用账号</span>
          <p>{data.username ? `${data.username} · ` : ''}他山账号 {data.id}</p>
          <small>world.tashan.chat · 无法单独解绑</small>
        </div>
        <Link to="/me" target="_blank" rel="noopener noreferrer" aria-label="进入他山世界的个人中心">进入网站 ↗</Link>
      </div>
      {data.connections.map(site => {
        const editing = typeof edit === 'object' && edit.client_id === site.client_id;
        const action = site.linked ? '解绑' : '允许登录';
        return <div key={site.client_id} className="account-item">
          <div className="account-row">
            <div className="account-site">
              <strong>{site.name}</strong>
              <span className={site.linked && site.enabled && data.sso_enabled ? 'connected' : ''}>
                {!site.linked ? '已解绑' : !site.enabled || !data.sso_enabled ? '已停用' : '已关联'}
              </span>
              <p>{site.origin}</p>
              <small>{site.last_login_at ? '最近登录 ' + new Date(site.last_login_at * 1000).toLocaleString('zh-CN', {dateStyle:'medium', timeStyle:'short'}) : '暂无登录时间'}
                {site.linked && (site.active_sessions ? ` · ${site.active_sessions} 个有效会话` : ' · 当前未登录')}</small>
            </div>
            {!editing && <button disabled={!!edit || (!site.linked && (!site.enabled || !data.sso_enabled))}
              aria-label={action + ' ' + site.name} onClick={() => open(site)}>{action}</button>}
          </div>
          {editing && <form className="account-edit" onSubmit={save}>
            <strong>{site.linked ? '确认解绑' : '允许重新登录'}「{site.name}」？</strong>
            <p>{site.linked
              ? '该网站的所有他山登录会话将被撤销，网站下次校验时生效。网站已保存的数据会保留。重新登录前需在这里允许授权。'
              : '允许后，可再次用他山账号登录该网站。之前的会话不会恢复。'}</p>
            {actions(site.linked ? '确认解绑' : '确认允许', site.linked)}
          </form>}
        </div>;
      })}
      <AccountHistory history={data.account_history} />
    </section>
  </>;
}

function AccountHistory({ history }: { history: Account['account_history'] }) {
  if (!Array.isArray(history)) return null;
  const services = ([
    ['openbrain', 'OpenBrain'],
    ['org_builder', 'AI 组织构建器'],
  ] as const).filter(([id]) => history.includes(id));
  const watcha = history.includes('watcha');
  if (!services.length && !watcha) return null;
  return <section className="account-item" aria-label="其他账号记录">
    <div className="account-row">
      <div>
        <h3>其他账号记录</h3>
        <p>以下记录不计入关联网站数量。{services.length > 0 && '历史记录不代表当前授权。'}</p>
      </div>
    </div>
    {services.map(([id, name]) => (
      <div className="account-item account-site account-row" key={id}>
        <div><strong>{name}</strong><span>历史共用账号</span></div>
      </div>
    ))}
    {watcha && <div className="account-item account-site account-row">
      <div>
        <strong>观猹（Watcha）</strong><span>外部登录来源</span>
        <p>你曾使用观猹登录他山世界。</p>
      </div>
    </div>}
  </section>;
}

function PhoneEditor({ token, busy, setBusy, fail, clear }: {
  token: string; busy: boolean; setBusy: (value: boolean) => void; fail: ErrorHandler; clear: () => void;
}) {
  const captcha = useCaptcha('sms');
  const [phone, setPhone] = useState('');
  const [password, setPassword] = useState('');
  const [sent, setSent] = useState('');
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!seconds) return;
    const timer = setTimeout(() => setSeconds(seconds - 1), 1000);
    return () => clearTimeout(timer);
  }, [seconds]);

  async function send() {
    clear();
    if (!/^1[3-9][0-9]{9}$/.test(phone)) return fail(new Error('请输入正确的新手机号'));
    if (!password) return fail(new Error('请填写当前登录密码'));
    setBusy(true);
    try {
      const result = await captcha.run(proof => accountApi.send(token, phone, password, proof));
      setSent(phone);
      setSeconds(result.retry_after);
      setPassword('');
    } catch (e) { fail(e); }
    finally { setBusy(false); }
  }

  return <>
    <p>换绑后需用新手机号和原密码重新登录，关联网站也需要重新登录。</p>
    {captcha.element}
    <label htmlFor="new-phone">新手机号</label>
    <input autoFocus id="new-phone" name="phone" autoComplete="tel" inputMode="numeric" maxLength={11}
      required pattern="1[3-9][0-9]{9}" value={phone} onChange={e => setPhone(e.target.value)} disabled={busy} />
    <label htmlFor="account-password">当前登录密码</label>
    <AuthPasswordInput unified id="account-password" autoComplete="current-password" disabled={busy}
      value={password} onChange={e => setPassword(e.target.value)} placeholder={sent === phone && sent ? '重新发送时请再次输入密码' : '用于验证身份'} />
    <label htmlFor="new-code">短信验证码</label>
    <div className="account-code">
      <input id="new-code" name="code" disabled={busy} inputMode="numeric" autoComplete="one-time-code"
        required pattern="[0-9]{6}" maxLength={6} placeholder="6 位数字" />
      <button type="button" disabled={busy || !!seconds || !captcha.ready} onClick={send}>
        {seconds ? seconds + ' 秒后重发' : sent ? '重新发送' : '获取验证码'}
      </button>
    </div>
    {sent && sent === phone && <p role="status">验证码已发送至新手机，5 分钟内有效。</p>}
  </>;
}
