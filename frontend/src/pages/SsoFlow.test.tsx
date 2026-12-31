import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest';
import { act, render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import MyPage from './MyPage';
import Login from './Login';
import ForgotPassword from './ForgotPassword';
import Register from './Register';
import { shouldHideGlobalChrome } from '../utils/layoutChrome';
import { authApi } from '../api/auth';
import { authPath, authReturnPath } from '../utils/sso';
import { siteConfiguration } from '../api/ssoAdmin';

const params = new URLSearchParams({sso_client:'site-test',sso_redirect:'https://site.example/auth/callback',sso_state:'s'.repeat(43),sso_code_challenge:'c'.repeat(43),sso_code_challenge_method:'S256'});
beforeEach(()=>{localStorage.clear();vi.spyOn(authApi,"getCaptchaConfig").mockResolvedValue({enabled:false});});
afterEach(()=>{cleanup();vi.restoreAllMocks();});
describe('SSO navigation',()=>{
  it('switches between ready login and registration when CAPTCHA teardown clears the instance', async () => {
    vi.useFakeTimers();
    vi.mocked(authApi.getCaptchaConfig).mockResolvedValue({
      enabled: true, prefix: 'test', region: 'cn', scenes: { login: 'login', sms: 'sms' },
    });
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({ registration_requires_sms: true, skip_sms_until: null });
    const destroyed: string[] = [];
    window.initAliyunCaptcha = options => {
      options.getInstance({
        destroyCaptcha() {
          destroyed.push(options.SceneId);
          options.getInstance(undefined);
        },
      });
    };
    try {
      render(
        <MemoryRouter initialEntries={[`/sso/login?${params}`]}>
          <Routes>
            <Route path="/sso/login" element={<Login />} />
            <Route path="/sso/register" element={<Register />} />
          </Routes>
        </MemoryRouter>,
      );
      await act(async () => { await vi.advanceTimersByTimeAsync(2200); });
      expect(screen.getByRole('button', { name: '登录' })).toBeEnabled();
      fireEvent.click(screen.getByRole('link', { name: '立即注册' }));
      await act(async () => { await vi.advanceTimersByTimeAsync(2200); });
      expect(screen.getByRole('heading', { name: '创建账号' })).toBeTruthy();
      const back = screen.getByRole('link', { name: '立即登录' });
      expect(back.getAttribute('href')).toBe(`/sso/login?${params}`);
      fireEvent.click(back);
      expect(destroyed).toEqual(['login', 'sms']);
      expect(screen.getByRole('link', { name: '立即注册' }).getAttribute('href')).toBe(`/sso/register?${params}`);
    } finally {
      cleanup();
      delete window.initAliyunCaptcha;
      vi.useRealTimers();
    }
  });
  it('preserves PKCE/state through registration and password recovery',()=>{
    render(<MemoryRouter initialEntries={[`/login?${params}`]}><Login/></MemoryRouter>);
    expect(screen.getByRole('link',{name:'立即注册'}).getAttribute('href')).toBe(`/sso/register?${params}`);
    expect(screen.getByRole('link',{name:'忘记密码？'}).getAttribute('href')).toBe(`/sso/forgot-password?${params}`);
    cleanup();
    render(<MemoryRouter initialEntries={[`/forgot-password?${params}`]}><ForgotPassword/></MemoryRouter>);
    expect(screen.getByRole('link',{name:'返回登录'}).getAttribute('href')).toBe(`/sso/login?${params}`);
  });
  it.each(['/sso/login', `/sso/login?${params}`, `/login?${params}`])('unified entry %s has its own branding and no Watcha', (entry) => {
    render(<MemoryRouter initialEntries={[entry]}><Login/></MemoryRouter>);
    expect(screen.getByText('他山统一认证')).toBeTruthy();
    expect(document.title).toBe('登录 · 他山统一认证');
    expect(screen.queryByRole('button', {name:/观猹/})).toBeNull();
    expect(screen.getByRole('link', {name:'立即注册'}).getAttribute('href')).toMatch(/^\/sso\/register/);
  });
  it('World login uses the shared shell and retains Watcha and local navigation',async()=>{
    const start=vi.spyOn(authApi,'startWatchaLogin').mockRejectedValue(new Error('local test'));
    render(<MemoryRouter initialEntries={['/login?next=%2Fme']}><Login/></MemoryRouter>);
    expect(screen.getByText('他山统一认证')).toBeTruthy();
    expect(screen.getByText('使用他山账号登录他山世界')).toBeTruthy();
    expect(screen.getByRole('button', { name: '显示密码' })).toBeTruthy();
    expect(screen.getByRole('link',{name:'立即注册'}).getAttribute('href')).toBe('/register?next=%2Fme');
    fireEvent.click(screen.getByRole('button',{name:/观猹/}));
    await waitFor(()=>expect(start).toHaveBeenCalled());
    expect(start.mock.calls[0][1]).toBe('/me');
  });
  it('offers account editing from World login when a session already exists', () => {
    localStorage.setItem('auth_token', 'fixture');
    render(<MemoryRouter initialEntries={['/login']}><Login /></MemoryRouter>);
    expect(screen.getByRole('link', { name: /修改账号信息/ })).toHaveAttribute('href', '/sso/account');
  });
  it('links from My Page to account editing and keeps the World return path through recovery and registration', async () => {
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({ registration_requires_sms: false, skip_sms_until: null });
    const start = vi.spyOn(authApi, 'startWatchaLogin').mockRejectedValue(new Error('local test'));
    render(
      <MemoryRouter initialEntries={['/me?tab=1#activity']}>
        <Routes>
          <Route path="/me" element={<MyPage />} />
          <Route path="/login" element={<Login />} />
          <Route path="/register" element={<Register />} />
          <Route path="/forgot-password" element={<ForgotPassword />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: /修改账号信息/ })).toHaveAttribute('href', '/sso/account');
    const clickLink = (name: string) => fireEvent.click(screen.getByRole('link', { name }));
    clickLink('登录');
    clickLink('忘记密码？');
    expect(document.title).toBe('重置密码 · 他山统一认证');
    clickLink('返回登录');
    clickLink('立即注册');
    expect(document.title).toBe('创建账号 · 他山统一认证');
    clickLink('立即登录');
    fireEvent.click(screen.getByRole('button', { name: /观猹/ }));
    await waitFor(() => expect(start).toHaveBeenCalledWith(expect.any(String), '/me?tab=1#activity', null));
  });
  it('keeps World claim and favorites context while rejecting nonlocal and chained SSO return paths', () => {
    const context = new URLSearchParams({ next: '/favorites?type=topics', openclaw_claim: 'claim-1' });
    expect(authPath('/register', context)).toBe('/register?openclaw_claim=claim-1&next=%2Ffavorites%3Ftype%3Dtopics');
    expect(authReturnPath(context.get('next'))).toBe('/favorites?type=topics');
    for (const value of [null, {}, 'https://outside.example', '//outside.example', '/\\outside.example', '/..//outside.example', '/\n/outside.example', '/sso/login?sso_client=site']) {
      expect(authReturnPath(value)).toBe('/');
    }
  });
  it('registration and recovery retain the shell without a requesting site', async()=>{
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({registration_requires_sms:false,skip_sms_until:null});
    render(<MemoryRouter initialEntries={['/sso/register']}><Register/></MemoryRouter>);
    expect(screen.getByText('他山统一认证')).toBeTruthy();
    expect(screen.getByRole('link',{name:'立即登录'}).getAttribute('href')).toBe('/sso/login');
    await waitFor(()=>expect(screen.queryByPlaceholderText('请输入验证码')).toBeNull());
    cleanup();
    render(<MemoryRouter initialEntries={['/sso/forgot-password']}><ForgotPassword/></MemoryRouter>);
    expect(screen.getByText('他山统一认证')).toBeTruthy();
    expect(screen.getByRole('link',{name:'返回登录'}).getAttribute('href')).toBe('/sso/login');
  });
  it('direct unified login finishes inside the authentication shell', async()=>{
    vi.spyOn(authApi,'login').mockResolvedValue({token:'test-token',user:{id:1,phone:'13800000000',username:'Test'}} as never);
    const handoff=vi.spyOn(authApi,'ssoAuthorize');
    render(<MemoryRouter initialEntries={['/sso/login']}><Login/></MemoryRouter>);
    fireEvent.change(screen.getByPlaceholderText(/手机号/),{target:{value:'13800000000'}});
    fireEvent.change(screen.getByPlaceholderText(/密码/),{target:{value:'test-password'}});
    await waitFor(()=>expect((screen.getByRole('button',{name:'登录'}) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button',{name:'登录'}));
    expect(await screen.findByText('已登录他山账号')).toBeTruthy();
    expect(screen.getByText('他山统一认证')).toBeTruthy();
    expect(handoff).not.toHaveBeenCalled();
  });
  it('hides World navigation throughout unified authentication',()=>{
    for (const path of ['/sso/login','/sso/register','/sso/forgot-password','/forgot-password']) {
      expect(shouldHideGlobalChrome(path)).toBe(true);
    }
    expect(shouldHideGlobalChrome('/')).toBe(false);
  });
  it('failed handoff stays on login instead of leaving the requesting site behind',async()=>{
    vi.spyOn(authApi,'login').mockResolvedValue({token:'test-token',user:{id:1,phone:'13800000000',username:'Test'}} as never);
    const handoff=vi.spyOn(authApi,'ssoAuthorize').mockRejectedValue(new Error('网站已停用'));
    render(<MemoryRouter initialEntries={[`/login?${params}`]}><Login/></MemoryRouter>);
    fireEvent.change(screen.getByPlaceholderText(/手机号/),{target:{value:'13800000000'}});
    fireEvent.change(screen.getByPlaceholderText(/密码/),{target:{value:'test-password'}});
    await waitFor(()=>expect((screen.getByRole('button',{name:'登录'}) as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByRole('button',{name:'登录'}));
    await waitFor(()=>expect(handoff).toHaveBeenCalledWith('test-token','site-test',params.get('sso_redirect'),params.get('sso_state'),params.get('sso_code_challenge')));
    expect(await screen.findByText('网站已停用')).toBeTruthy();
  });
  it('does not carry unrelated parameters',()=>{
    expect(authPath('/login',new URLSearchParams('unrelated=secret'))).toBe('/login');
  });
  it('download config is usable by the SDK without translating fields',()=>{
    const value=siteConfiguration({client_id:'site-test',name:'Test',origin:'https://site.example',enabled:1,version:1,redirect_uri:'https://site.example/auth/callback',client_secret:'c'.repeat(43),session_secret:'s'.repeat(43)});
    expect(value.clientId).toBe('site-test');expect(value.clientSecret).toHaveLength(43);
    expect(value.loginUrl).toBe(new URL('/login',window.location.origin).href);
    expect(value.apiBase).toBe(new URL('/api',window.location.origin).href);
  });
});

describe('SSO notification email', () => {
  const gaia = new URLSearchParams(params);
  gaia.set('sso_redirect', 'https://gaia.tashan.ac.cn/auth/callback');
  const authorization = {
    client_id: params.get('sso_client'), redirect_uri: gaia.get('sso_redirect'),
    state: params.get('sso_state'), code_challenge: params.get('sso_code_challenge'), code_challenge_method: 'S256',
  };
  const user = { id: 1, phone: '13800000000', username: 'Test', created_at: '' };
  const required = (email = '', profile_version = 1) =>
    Response.json({ detail: { code: 'EMAIL_REQUIRED', email, profile_version } }, { status: 428 });

  afterEach(() => vi.unstubAllGlobals());

  it.each([
    { entry: 'direct', email: '', route: '/sso/register' },
    { entry: 'Gaia', email: 'hello@example.org', route: '/sso/register?' + gaia },
  ])('submits $entry SMS registration with optional email and no email verification request', async ({ email, route }) => {
    const replace = vi.fn();
    vi.stubGlobal('location', { ...window.location, replace });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(Response.json({ token: 'fresh-token', user }))
      .mockResolvedValueOnce(Response.json({ code: 'grant' }));
    vi.stubGlobal('fetch', fetchMock);
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({ registration_requires_sms: true, skip_sms_until: null });
    render(<MemoryRouter initialEntries={[route]}><Register /></MemoryRouter>);
    const submit = await screen.findByRole('button', { name: '注册' });
    await waitFor(() => expect(submit).toBeEnabled());
    const field = screen.getByLabelText('邮箱（选填）');
    expect(field).not.toBeRequired();
    expect(field).toHaveAttribute('type', 'email');
    expect(field).toHaveAccessibleDescription('注册后您将收到一封欢迎邮件。');
    fireEvent.change(screen.getByLabelText('用户名'), { target: { value: user.username } });
    fireEvent.change(screen.getByLabelText('手机号'), { target: { value: user.phone } });
    fireEvent.change(screen.getByLabelText('验证码'), { target: { value: '012345' } });
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'test-password' } });
    fireEvent.change(screen.getByLabelText('确认密码'), { target: { value: 'test-password' } });
    if (email) fireEvent.change(field, { target: { value: ' ' + email + ' ' } });
    fireEvent.click(submit);
    if (email) {
      await waitFor(() => expect(replace).toHaveBeenCalledWith(
        gaia.get('sso_redirect') + '?code=grant&state=' + gaia.get('sso_state'),
      ));
      expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(['/api/auth/register', '/api/auth/sso/authorize']);
      expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual(authorization);
      expect(screen.queryByLabelText('邮箱地址')).toBeNull();
    } else {
      expect(await screen.findByText('已登录他山账号')).toBeTruthy();
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(replace).not.toHaveBeenCalled();
    }
    expect(fetchMock.mock.calls[0][0]).toBe('/api/auth/register');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({
      phone: user.phone, code: '012345', password: 'test-password', username: user.username,
      claim_token: null, ...(email ? { email } : {}),
    });
  });

  it.each(['login', 'register'])('uses the new %s session without repeating credentials or sending automatically', async entry => {
    const fetchMock = vi.fn().mockResolvedValueOnce(required());
    vi.stubGlobal('fetch', fetchMock);
    const login = vi.spyOn(authApi, 'login').mockResolvedValue({ message: '', token: 'fresh-token', user });
    const register = vi.spyOn(authApi, 'register').mockResolvedValue({ message: '', token: 'fresh-token', user });
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({ registration_requires_sms: false, skip_sms_until: null });
    const registering = entry === 'register';
    render(<MemoryRouter initialEntries={['/sso/' + entry + '?' + gaia]}>{registering ? <Register /> : <Login />}</MemoryRouter>);
    const submit = await screen.findByRole('button', { name: registering ? '注册' : '登录' });
    await waitFor(() => expect(submit).toBeEnabled());
    fireEvent.change(screen.getByLabelText('手机号'), { target: { value: user.phone } });
    fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'test-password' } });
    if (registering) {
      fireEvent.change(screen.getByLabelText('用户名'), { target: { value: 'Test' } });
      fireEvent.change(screen.getByLabelText('确认密码'), { target: { value: 'test-password' } });
    }
    fireEvent.click(submit);
    expect(await screen.findByLabelText('邮箱地址')).toHaveValue('');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe('Bearer fresh-token');
    expect(registering ? register : login).toHaveBeenCalledOnce();
    expect(screen.queryByLabelText('密码')).toBeNull();
  });

  it('saves once, preserves SSO state and retries only authorization after a temporary failure', async () => {
    localStorage.setItem('auth_token', 'existing-token');
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(required('', 7))
      .mockResolvedValueOnce(Response.json({ ok: true }))
      .mockResolvedValueOnce(Response.json({ detail: '授权服务忙' }, { status: 503 }))
      .mockResolvedValueOnce(Response.json({ detail: '网站已停用' }, { status: 403 }));
    vi.stubGlobal('fetch', fetchMock);
    render(<MemoryRouter initialEntries={['/sso/register?' + gaia]}><Register /></MemoryRouter>);
    const email = await screen.findByLabelText('邮箱地址');
    expect(screen.getByText(/他山欢迎邮件.*Gaia 赛事通知.*无需邮箱验证码/)).toBeTruthy();
    expect(screen.queryByLabelText('邮箱验证码')).toBeNull();
    expect(authApi.getCaptchaConfig).not.toHaveBeenCalled();
    expect(screen.getByText('保存并继续')).toBeDisabled();
    fireEvent.change(email, { target: { value: 'new@example.org' } });
    fireEvent.click(screen.getByText('保存并继续'));
    expect(screen.getByText('正在保存…')).toBeDisabled();
    expect(await screen.findByText('授权服务忙')).toBeTruthy();
    fireEvent.click(screen.getByText('重新授权'));
    expect(await screen.findByText('网站已停用')).toBeTruthy();
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual(
      ['authorize','email','authorize','authorize'].map(path => '/api/auth/sso/' + path),
    );
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
      ...authorization, email: 'new@example.org', profile_version: 7,
    });
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual(authorization);
    for (const [, options] of fetchMock.mock.calls) {
      expect(options.method).toBe('POST');
      expect(options.headers.Authorization).toBe('Bearer existing-token');
    }
  });

  it('continues to the Gaia callback without a form or save when authorization succeeds immediately', async () => {
    localStorage.setItem('auth_token', 'prior-session');
    const replace = vi.fn();
    vi.stubGlobal('location', { ...window.location, replace });
    const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({ code: 'grant' }));
    vi.stubGlobal('fetch', fetchMock);
    render(<MemoryRouter initialEntries={['/sso/login?' + gaia]}><Login /></MemoryRouter>);
    await waitFor(() => expect(replace).toHaveBeenCalledWith(
      gaia.get('sso_redirect') + '?code=grant&state=' + gaia.get('sso_state'),
    ));
    expect(screen.queryByLabelText('邮箱地址')).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('allows correction after invalid input or a save failure without repeating login', async () => {
    localStorage.setItem('auth_token', 'prior-session');
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(required())
      .mockResolvedValueOnce(Response.json({ detail: '邮箱格式不正确' }, { status: 422 }));
    vi.stubGlobal('fetch', fetchMock);
    render(<MemoryRouter initialEntries={['/sso/login?' + gaia]}><Login /></MemoryRouter>);
    const email = await screen.findByLabelText('邮箱地址');
    fireEvent.change(email, { target: { value: 'name@domain' } });
    fireEvent.click(screen.getByText('保存并继续'));
    expect(await screen.findByRole('alert')).toHaveTextContent('请输入完整的邮箱地址');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    fireEvent.change(email, { target: { value: 'name@example.org' } });
    fireEvent.click(screen.getByText('保存并继续'));
    expect(await screen.findByRole('alert')).toHaveTextContent('邮箱格式不正确');
    expect(email).toHaveValue('name@example.org');
    expect(screen.getByText('保存并继续')).toBeEnabled();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('keeps registration available for other sites with an existing token', async () => {
    localStorage.setItem('auth_token', 'prior-session');
    const authorize = vi.spyOn(authApi, 'ssoAuthorize');
    vi.spyOn(authApi, 'getRegisterConfig').mockResolvedValue({ registration_requires_sms: false, skip_sms_until: null });
    render(<MemoryRouter initialEntries={['/sso/register?' + params]}><Register /></MemoryRouter>);
    expect(await screen.findByRole('button', { name: '注册' })).toBeTruthy();
    expect(authorize).not.toHaveBeenCalled();
  });

  it('refreshes once on a version conflict and asks for explicit confirmation', async () => {
    localStorage.setItem('auth_token', 'prior-session');
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(required('prior@example.org', 4))
      .mockResolvedValueOnce(Response.json({ detail: '资料已更新' }, { status: 409 }))
      .mockResolvedValueOnce(required('latest@example.org', 5));
    vi.stubGlobal('fetch', fetchMock);
    render(<MemoryRouter initialEntries={['/sso/login?' + gaia]}><Login /></MemoryRouter>);
    fireEvent.click(await screen.findByText('保存并继续'));
    expect(await screen.findByText(/请核对邮箱后继续/)).toBeTruthy();
    expect(screen.getByLabelText('邮箱地址')).toHaveValue('latest@example.org');
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
