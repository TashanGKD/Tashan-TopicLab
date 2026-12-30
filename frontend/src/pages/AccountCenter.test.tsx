import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
const site = { client_id: 'example', name: '示例站点', origin: 'https://example.org',
  active_sessions: 1, last_login_at: null, linked: true, enabled: true };
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

beforeEach(() => {
  tokenManager.set('current');
  tokenManager.setUser(user);
  vi.spyOn(authApi, 'getCaptchaConfig').mockResolvedValue({ enabled: false });
  vi.spyOn(accountApi, 'load').mockResolvedValue({ ...profile, connections: [site] });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); localStorage.clear(); });

describe('统一认证用户中心', () => {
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
    click('解绑 示例站点');
    click('取消');
    expect(connect).not.toHaveBeenCalled();
    click('解绑 示例站点');
    click('确认解绑');
    await screen.findByText('已解绑');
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
