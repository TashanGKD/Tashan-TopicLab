import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { accountApi } from '../api/account';
import { authApi, AuthApiError, tokenManager } from '../api/auth';
import AccountCenter from './AccountCenter';
import Login from './Login';

function open() {
  render(<MemoryRouter initialEntries={['/sso/account']}>
    <Routes>
      <Route path="/sso/account" element={<AccountCenter />} />
      <Route path="/sso/login" element={<Login />} />
    </Routes>
  </MemoryRouter>);
}

const user = { id: 9, username: '小林', phone: '13800000001', created_at: '' };
const profile = { ...user, email: 'user@example.org', version: 2, sso_enabled: true };
const shared = { real_name: '林舟', organization: '自然科学研究院', identities: ['研究助理'] };
const site = { client_id: 'example', name: '示例站点', origin: 'https://example.org',
  active_sessions: 1, last_login_at: null, linked: true, enabled: true };
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

beforeEach(() => {
  tokenManager.set('current');
  tokenManager.setUser(user);
  vi.spyOn(authApi, 'getCaptchaConfig').mockResolvedValue({ enabled: false });
  vi.spyOn(accountApi, 'load').mockResolvedValue({ ...profile, shared_profile: shared, connections: [site] });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

describe('统一认证用户中心', () => {
  it('shows the authenticated World account without external grants or a cached nickname', async () => {
    vi.mocked(accountApi.load).mockResolvedValueOnce({
      ...profile, id: 27, username: null, sso_enabled: false, shared_profile: shared, connections: [],
    });
    open();
    await screen.findByText('他山世界');
    expect(screen.getByText('他山账号 27')).toBeTruthy();
    expect(screen.queryByText(/小林/)).toBeNull();
    expect(screen.getByRole('heading', { name: '关联网站 1' })).toBeTruthy();
    expect(screen.getByRole('link', { name: '进入他山世界的个人中心' })).toHaveAttribute('href', '/me');
    expect(screen.queryByRole('button', { name: /解绑/ })).toBeNull();
    expect(screen.queryByRole('region', { name: '其他账号记录' })).toBeNull();
    expect(screen.getByText('此账号的跨站登录已停用。')).toBeTruthy();
  });

  it('keeps historical services and external login sources separate from grants', async () => {
    vi.mocked(accountApi.load).mockResolvedValueOnce({
      ...profile, shared_profile: shared, connections: [site],
      account_history: ['watcha', 'openbrain', 'org_builder', 'openbrain'],
    });
    open();
    const history = within(await screen.findByRole('region', { name: '其他账号记录' }));
    expect(history.getByText('OpenBrain')).toBeTruthy();
    expect(history.getByText('AI 组织构建器')).toBeTruthy();
    expect(history.getAllByText('历史共用账号')).toHaveLength(2);
    expect(history.getByText(/历史记录不代表当前授权/)).toBeTruthy();
    expect(history.getByText('观猹（Watcha）')).toBeTruthy();
    expect(history.getByText('外部登录来源')).toBeTruthy();
    expect(history.queryByRole('link')).toBeNull();
    expect(history.queryByRole('button')).toBeNull();
    expect(screen.getByRole('heading', { name: '关联网站 2' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '解绑 示例站点' })).toBeEnabled();
  });

  it('shows only the recorded login source and respects an empty history on refresh', async () => {
    vi.mocked(accountApi.load).mockResolvedValueOnce({
      ...profile, shared_profile: shared, connections: [], account_history: ['watcha'],
    });
    vi.spyOn(accountApi, 'editShared').mockResolvedValueOnce({
      ...profile, shared_profile: { ...shared, city: '北京' }, connections: [], account_history: [],
    });
    open();
    await screen.findByText('外部登录来源');
    expect(screen.queryByText('历史共用账号')).toBeNull();
    expect(screen.getByRole('heading', { name: '关联网站 1' })).toBeTruthy();
    click('编辑个人资料');
    fireEvent.click(screen.getByText('职业与身份'));
    fill('所在城市', '北京');
    click('保存资料');
    await screen.findByText('个人资料已更新');
    expect(screen.queryByRole('region', { name: '其他账号记录' })).toBeNull();
  });

  it('returns to the requested center after login and masks the number', async () => {
    localStorage.clear();
    vi.spyOn(authApi, 'login').mockResolvedValue({ user, message: '', token: 'session' });
    open();
    await screen.findByText('欢迎回来');
    fill('手机号', user.phone);
    fill('密码', 'fixture-only');
    await waitFor(() => expect(screen.getByRole('button', { name: '登录' })).toBeEnabled());
    click('登录');
    expect(await screen.findByText('138 **** 0001')).toBeTruthy();
    expect(accountApi.load).toHaveBeenCalledWith('session');
  });

  it('keeps the edited version and cache, and reports stale writes without overwriting', async () => {
    const edit = vi.spyOn(accountApi, 'edit').mockResolvedValueOnce({ ...profile, username: '新名字', version: 3 })
      .mockRejectedValueOnce(new AuthApiError('资料已更新', 409));
    open();
    await screen.findByText('小林');
    click('修改昵称');
    fill('新昵称', '新名字');
    click('保存');
    await screen.findByText('新名字');
    expect(screen.getByText('新名字 · 他山账号 9')).toBeTruthy();
    expect(tokenManager.getUser()?.username).toBe('新名字');
    click('修改通知邮箱');
    fill('新通知邮箱', 'new@example.org');
    click('保存');
    expect(await screen.findByRole('alert')).toHaveTextContent('资料已更新');
    expect(edit).toHaveBeenLastCalledWith('current', 'email', 'new@example.org', 3);
    expect(screen.getByText(profile.email)).toBeTruthy();
  });

  it('requires an explicit confirmation for both disconnect and re-enable', async () => {
    const connect = vi.spyOn(accountApi, 'connect').mockResolvedValue({});
    open();
    await screen.findByText(site.name);
    expect(screen.getByRole('heading', { name: '关联网站 2' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '解绑 他山世界' })).toBeNull();
    click('解绑 示例站点');
    click('取消');
    expect(connect).not.toHaveBeenCalled();
    click('解绑 示例站点');
    click('确认解绑');
    await screen.findByText('已解绑');
    expect(screen.getByRole('heading', { name: '关联网站 1' })).toBeTruthy();
    expect(screen.getByText('小林 · 他山账号 9')).toBeTruthy();
    expect(connect).toHaveBeenCalledWith('current', 'example', false);
    click('允许登录 示例站点');
    click('确认允许');
    await screen.findByText('已关联');
    expect(connect).toHaveBeenLastCalledWith('current', 'example', true);
    expect(screen.queryByText(/1 个有效会话/)).toBeNull();
  });

  it('requests a code with the current password and signs out on success', async () => {
    const send = vi.spyOn(accountApi, 'send').mockResolvedValue({ retry_after: 60 });
    const change = vi.spyOn(accountApi, 'change').mockResolvedValue({});
    open();
    await screen.findByText('小林');
    click('换绑手机号');
    fill('新手机号', '13800000002');
    fill('当前登录密码', 'fixture-only');
    await waitFor(() => expect(screen.getByRole('button', { name: '获取验证码' })).toBeEnabled());
    click('获取验证码');
    await screen.findByText(/验证码已发送至新手机/);
    expect(send).toHaveBeenCalledWith('current', '13800000002', 'fixture-only', undefined);
    expect(screen.getByLabelText('当前登录密码')).toHaveValue('');
    fill('短信验证码', '123456');
    click('确认换绑');
    await screen.findByText('手机号已换绑');
    expect(change).toHaveBeenCalledWith('current', '13800000002', '123456', 2);
    expect(tokenManager.get()).toBeNull();
    expect(tokenManager.getUser()).toBeNull();
  });
});

describe('修改登录密码', () => {
  const current = ' old-fixture ';
  const next = ' new-fixture ';
  async function start() {
    open();
    await screen.findByText('小林');
    click('修改密码');
    fill('当前登录密码', current);
  }
  function submit(password: string, confirmation = password) {
    fill('新密码', password);
    fill('确认新密码', confirmation);
    click('确认修改密码');
  }

  it('posts only the credentials and version, then clears the session and offers sign-in', async () => {
    const request = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ ok: true })));
    await start();
    expect(screen.getByLabelText('当前登录密码')).toHaveAttribute('autocomplete', 'current-password');
    expect(screen.getByLabelText('新密码')).toHaveAttribute('autocomplete', 'new-password');
    expect(screen.getByLabelText('确认新密码')).toHaveAttribute('type', 'password');
    expect(screen.getByRole('button', { name: '编辑个人资料' })).toBeDisabled();
    submit(next);
    await screen.findByText('密码已修改');
    expect(request).toHaveBeenCalledTimes(1);
    const [url, options] = request.mock.calls[0];
    expect(url).toBe('/api/auth/sso/account/password');
    expect(options).toMatchObject({ method: 'POST', cache: 'no-store',
      headers: { Authorization: 'Bearer current', 'Content-Type': 'application/json' } });
    expect(JSON.parse(String(options?.body))).toEqual({ current_password: current, new_password: next, expected_version: 2 });
    expect(screen.getByRole('link', { name: /重新登录/ })).toHaveAttribute('href', '/sso/login?next=/sso/account');
    expect(tokenManager.get()).toBeNull();
    expect(tokenManager.getUser()).toBeNull();
    expect(screen.queryByLabelText('当前登录密码')).toBeNull();
  });

  it('counts code points and UTF-8 bytes, checks confirmation and discards cancelled secrets', async () => {
    const change = vi.spyOn(accountApi, 'changePassword').mockResolvedValue({ ok: true });
    await start();
    submit('🪐'.repeat(7));
    expect(screen.getByRole('alert')).toHaveTextContent('至少需要 8 个字符');
    submit(' '.repeat(10));
    expect(screen.getByRole('alert')).toHaveTextContent('不能全为空格');
    submit('云'.repeat(24) + 'a');
    expect(screen.getByRole('alert')).toHaveTextContent('不能超过 72 个字节');
    submit(current);
    expect(screen.getByRole('alert')).toHaveTextContent('不能与当前密码相同');
    submit(next, next.trim());
    expect(screen.getByRole('alert')).toHaveTextContent('两次输入的新密码不一致');
    click('取消');
    expect(change).not.toHaveBeenCalled();
    click('修改密码');
    expect(screen.getByLabelText('当前登录密码')).toHaveValue('');
    expect(screen.getByLabelText('新密码')).toHaveValue('');
    expect(screen.getByLabelText('确认新密码')).toHaveValue('');
    fill('当前登录密码', current);
    submit('云'.repeat(24));
    await screen.findByText('密码已修改');
    expect(change).toHaveBeenCalledTimes(1);
  });

  it('never echoes credential errors and signs out only on confirmed success or expired credentials', async () => {
    vi.spyOn(accountApi, 'changePassword')
      .mockRejectedValueOnce(new AuthApiError(current, 400))
      .mockRejectedValueOnce(new AuthApiError(current, 403))
      .mockRejectedValueOnce(new AuthApiError(next, 409))
      .mockRejectedValueOnce(new AuthApiError(next, 422))
      .mockRejectedValueOnce(new AuthApiError(next, 429))
      .mockResolvedValueOnce({ ok: false })
      .mockRejectedValueOnce(new AuthApiError('过期', 401));
    await start();
    for (const hint of ['请检查当前密码', '请使用本人正式账号重新登录', '账号信息已变化',
      '请检查新密码是否符合要求', '尝试次数过多', '暂时无法确认密码修改结果']) {
      submit(next);
      await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(hint));
      expect(document.body.textContent).not.toContain('fixture');
      expect(JSON.stringify(localStorage)).not.toContain('fixture');
      expect(tokenManager.get()).toBe('current');
    }
    submit(next);
    await screen.findByText('欢迎回来');
    expect(tokenManager.get()).toBeNull();
  });

  it('does not clear a replacement session after a late response', async () => {
    const change = vi.spyOn(accountApi, 'changePassword').mockImplementation(async () => {
      tokenManager.set('replacement');
      return { ok: true };
    });
    await start();
    submit('🪐'.repeat(8));
    await waitFor(() => expect(screen.getByRole('button', { name: '确认修改密码' })).toBeEnabled());
    expect(change).toHaveBeenCalledTimes(1);
    expect(tokenManager.get()).toBe('replacement');
  });
});

describe('共享个人资料', () => {
  const latest = { ...profile, version: 4, connections: [site], shared_profile: {
    ...shared, real_name: '已更新的姓名', major: '物理', identities: ['博士研究生'],
  } };
  async function start() {
    open();
    await screen.findByText('林舟');
    click('编辑个人资料');
  }
  it('submits only the changed shared fields and carries the new version to other editors', async () => {
    vi.mocked(accountApi.load).mockResolvedValueOnce({
      ...profile, shared_profile: shared, connections: [site], account_history: ['org_builder'],
    });
    const request = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(latest)));
    const edit = vi.spyOn(accountApi, 'edit').mockResolvedValue({ ...profile, version: 5 });
    await start();
    expect(screen.getByRole('button', { name: '保存资料' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '解绑 示例站点' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '修改昵称' })).toBeDisabled();
    expect(document.querySelectorAll('.shared-grid [name]')).toHaveLength(19);
    fill('姓名', '已更新的姓名');
    fill('单位', ' 自然科学研究院 ');
    fill('专业', '物理');
    fireEvent.click(screen.getByText('职业与身份'));
    click('研究助理');
    click('博士研究生');
    click('保存资料');
    await screen.findByText('个人资料已更新');
    const [url, options] = request.mock.calls[0];
    expect(url).toBe('/api/auth/sso/account/shared-profile');
    expect(options?.headers).toMatchObject({Authorization: 'Bearer current'});
    expect(options?.method).toBe('POST');
    expect(JSON.parse(String(options?.body))).toEqual({ expected_version: 2,
      changes: { real_name: '已更新的姓名', major: '物理', identities: ['博士研究生'] } });
    expect(screen.getByText('已更新的姓名')).toBeTruthy();
    expect(screen.getByText('AI 组织构建器')).toBeTruthy();
    expect(screen.queryByText('OpenBrain')).toBeNull();
    click('修改昵称');
    fill('新昵称', '小方');
    click('保存');
    await waitFor(() => expect(edit).toHaveBeenCalledWith('current', 'username', '小方', 4));
  });

  it('retains the draft on conflict, shows current values and requires explicit reconciliation', async () => {
    const save = vi.spyOn(accountApi, 'editShared').mockRejectedValueOnce(new AuthApiError('冲突', 409))
      .mockResolvedValueOnce({ ...latest, version: 5 });
    await start();
    vi.mocked(accountApi.load).mockResolvedValueOnce(latest);
    fill('姓名', '我的填写');
    fill('研究方向', '凝聚态');
    click('保存资料');
    expect(await screen.findByRole('alert')).toHaveTextContent('已保留本次修改');
    expect(screen.getByLabelText('姓名')).toHaveValue('我的填写');
    expect(screen.getByLabelText('专业')).toHaveValue('物理');
    expect(screen.getByRole('button', { name: '保存资料' })).toBeDisabled();
    expect(save).toHaveBeenCalledTimes(1);
    click('使用最新资料');
    expect(screen.getByLabelText('姓名')).toHaveValue('已更新的姓名');
    click('保存资料');
    await screen.findByText('个人资料已更新');
    expect(save).toHaveBeenLastCalledWith('current', 4, { research_direction: '凝聚态' });
  });

  it('protects nonempty common fields and drafts while allowing custom identities and optional clears', async () => {
    vi.mocked(accountApi.load).mockResolvedValueOnce({ ...latest, shared_profile: { ...shared, city: '北京' } });
    const save = vi.spyOn(accountApi, 'editShared').mockResolvedValueOnce(latest);
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    await start();
    fill('姓名', ' ');
    click('保存资料');
    expect(await screen.findByRole('alert')).toHaveTextContent('姓名已填写，不能清空');
    expect(save).not.toHaveBeenCalled();
    fill('姓名', '林舟');
    fireEvent.click(screen.getByText('职业与身份'));
    fill('所在城市', '');
    click('学生');
    fill('自定义身份', '助教');
    click('添加');
    click('取消');
    click('退出登录');
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(tokenManager.get()).toBe('current');
    click('保存资料');
    await screen.findByText('个人资料已更新');
    expect(save).toHaveBeenCalledWith('current', 4, { city: '', identities: ['研究助理', '学生', '助教'] });
  });

  it('signs out on expired credentials without retaining the profile', async () => {
    vi.spyOn(accountApi, 'editShared').mockRejectedValue(new AuthApiError('已过期', 401));
    await start();
    fill('姓名', '过期草稿');
    click('保存资料');
    await screen.findByText('欢迎回来');
    expect(tokenManager.get()).toBeNull();
    expect(screen.queryByText('过期草稿')).toBeNull();
  });
});
