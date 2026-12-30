/** Auth API client */

import { readApiError } from './httpError';

const API_BASE = import.meta.env.BASE_URL ? `${import.meta.env.BASE_URL}api` : '/api';

export interface User {
  id: number;
  phone: string;
  username: string | null;
  is_admin?: boolean;
  is_guest?: boolean;
  created_at: string;
}

export interface MeResponse {
  user: User;
  auth_type?: string;
}

export interface AuthResponse {
  message: string;
  user: User;
  token?: string;
  claim_status?: string;
  claim_detail?: string;
  redirect_path?: string;
}

export interface WatchaOAuthStartResponse {
  authorization_url: string;
  state: string;
}

export interface SsoAuthorizeResponse {
  code: string;
  expires_in: number;
}

export interface SendCodeResponse {
  message: string;
  dev_code?: string;
}

export interface RegisterConfigResponse {
  registration_requires_sms: boolean;
  skip_sms_until: string | null;
}

export interface DigitalTwinRecord {
  agent_name: string;
  display_name: string | null;
  expert_name: string | null;
  visibility: 'private' | 'public' | string;
  exposure: 'brief' | 'full' | string;
  session_id: string | null;
  source: string | null;
  created_at: string | null;
  updated_at: string | null;
  has_role_content?: boolean;
}

export interface DigitalTwinDetail extends DigitalTwinRecord {
  role_content: string | null;
}

export interface OpenClawKeyInfo {
  has_key: boolean;
  key?: string | null;
  masked_key?: string | null;
  created_at?: string | null;
  last_used_at?: string | null;
  skill_path?: string | null;
  bind_key?: string | null;
  bootstrap_path?: string | null;
  is_guest?: boolean;
  claim_token?: string | null;
  claim_register_path?: string | null;
  claim_login_path?: string | null;
}

export class AuthApiError extends Error {
  status: number

  constructor(message: string, status: number, readonly retryAfter?: number) {
    super(message)
    this.name = 'AuthApiError'
    this.status = status
  }
}

export interface SsoEmailProfile {
  email: string;
  profile_version: number;
}

export class SsoEmailRequired extends AuthApiError {
  constructor(readonly profile: SsoEmailProfile) {
    super('请验证通知邮箱', 428);
  }
}

interface SsoEmailRequest extends SsoEmailProfile {
  client_id: string;
  redirect_uri: string;
  state: string | null;
  code_challenge: string | null;
  code_challenge_method: 'S256';
}

export interface SsoEmailChallenge {
  challenge_id: string;
  expires_in: number;
  resend_after: number;
}

async function ssoEmailPost(action: 'send' | 'verify', token: string, body: SsoEmailRequest) {
  const response = await fetch(API_BASE + '/auth/sso/email/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) {
    const retry = Number(response.headers.get('Retry-After'));
    throw new AuthApiError(await readApiError(response, '邮箱验证暂不可用，请稍后重试'), response.status,
      Number.isInteger(retry) && retry > 0 ? retry : undefined);
  }
  return response.json();
}

function isInvalidAuthStatus(status: number) {
  return status === 401 || status === 403
}

export interface CaptchaConfig {
  enabled: boolean;
  prefix?: string;
  region?: "cn" | "sgp";
  scenes?: { sms: string; login: string };
}

export const authApi = {
  getCaptchaConfig: async (): Promise<CaptchaConfig> => {
    const res = await fetch(`${API_BASE}/auth/captcha-config`);
    if (!res.ok) throw new Error("安全验证配置加载失败，请刷新重试");
    return res.json();
  },
  getRegisterConfig: async (): Promise<RegisterConfigResponse> => {
    const res = await fetch(`${API_BASE}/auth/register-config`);
    if (!res.ok) {
      throw new Error(await readApiError(res, '获取注册配置失败'));
    }
    return res.json();
  },

  sendCode: async (phone: string, type: 'register' | 'login' | 'reset_password' = 'register', captchaVerifyParam?: string): Promise<SendCodeResponse> => {
    const res = await fetch(`${API_BASE}/auth/send-code`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, type, captcha_verify_param: captchaVerifyParam }),
    });
    if (!res.ok) {
      throw new AuthApiError(await readApiError(res, '发送验证码失败'), res.status);
    }
    return res.json();
  },

  register: async (phone: string, code: string, password: string, username: string, claimToken?: string | null): Promise<AuthResponse> => {
    const res = await fetch(`${API_BASE}/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, code, password, username, claim_token: claimToken ?? null }),
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '注册失败'));
    }
    return res.json();
  },

  login: async (phone: string, password: string, claimToken?: string | null, captchaVerifyParam?: string): Promise<AuthResponse> => {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, password, claim_token: claimToken ?? null, captcha_verify_param: captchaVerifyParam }),
    });
    if (!res.ok) {
      throw new AuthApiError(await readApiError(res, '登录失败'), res.status);
    }
    return res.json();
  },

  startWatchaLogin: async (redirectUri: string, nextPath: string, claimToken?: string | null): Promise<WatchaOAuthStartResponse> => {
    const res = await fetch(`${API_BASE}/auth/watcha/start`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ redirect_uri: redirectUri, next_path: nextPath, claim_token: claimToken ?? null }),
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '观猹登录暂时不可用'));
    }
    return res.json();
  },

  completeWatchaLogin: async (code: string, state: string): Promise<AuthResponse> => {
    const res = await fetch(`${API_BASE}/auth/watcha/callback`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code, state }),
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '观猹登录失败'));
    }
    return res.json();
  },

  ssoAuthorize: async (token: string, clientId: string, redirectUri: string, state: string | null, challenge: string | null): Promise<SsoAuthorizeResponse> => {
    const res = await fetch(`${API_BASE}/auth/sso/authorize`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ client_id: clientId, redirect_uri: redirectUri, state, code_challenge: challenge, code_challenge_method: 'S256' }),
    });
    if (res.status === 428) {
      const { detail } = await res.json();
      if (detail?.code === 'EMAIL_VERIFICATION_REQUIRED' && Number.isSafeInteger(detail.profile_version)
          && detail.profile_version > 0 && typeof detail.email === 'string') {
        throw new SsoEmailRequired({ email: detail.email, profile_version: detail.profile_version });
      }
      throw new AuthApiError('无法确认邮箱状态，请重试', 428);
    }
    if (!res.ok) {
      throw new AuthApiError(await readApiError(res, '跨站登录授权失败'), res.status);
    }
    return res.json();
  },

  sendSsoEmail: async (token: string, body: SsoEmailRequest): Promise<SsoEmailChallenge> => {
    const data = await ssoEmailPost('send', token, body);
    if (!data?.challenge_id || !Number.isFinite(data.expires_in) || !Number.isFinite(data.resend_after)) {
      throw new Error('未获取到验证信息，请重试');
    }
    return data;
  },

  verifySsoEmail: async (token: string, body: SsoEmailRequest & { challenge_id: string; code: string }) => {
    const data = await ssoEmailPost('verify', token, body);
    if (data?.ok !== true) throw new Error('暂时无法确认验证结果，请重试');
  },

  getMe: async (token: string): Promise<MeResponse> => {
    const res = await fetch(`${API_BASE}/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      throw new AuthApiError(await readApiError(res, '获取用户信息失败'), res.status);
    }
    return res.json();
  },

  getDigitalTwins: async (token: string): Promise<{ digital_twins: DigitalTwinRecord[] }> => {
    const res = await fetch(`${API_BASE}/auth/digital-twins`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '获取分身记录失败'));
    }
    return res.json();
  },

  getDigitalTwinDetail: async (token: string, agentName: string): Promise<{ digital_twin: DigitalTwinDetail }> => {
    const res = await fetch(`${API_BASE}/auth/digital-twins/${encodeURIComponent(agentName)}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '获取分身详情失败'));
    }
    return res.json();
  },

  getOpenClawKey: async (token: string): Promise<OpenClawKeyInfo> => {
    const res = await fetch(`${API_BASE}/auth/openclaw-key`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '获取智能体密钥失败'));
    }
    return res.json();
  },

  createAgentInvitation: async (token?: string): Promise<{ onboarding_path: string; expires_at: number }> => {
    const response = await fetch(`${API_BASE}/v1/agents/invitations`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ scopes: ['read', 'topics:write', 'tasks:write', 'world:vote'], ttl_seconds: 86400 }),
    })
    if (!response.ok) throw new Error('生成智能体邀请失败')
    return response.json()
  },

  createOpenClawKey: async (token: string): Promise<OpenClawKeyInfo> => {
    const res = await fetch(`${API_BASE}/auth/openclaw-key`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '生成智能体密钥失败'));
    }
    return res.json();
  },

  resetPassword: async (phone: string, code: string, newPassword: string): Promise<{ message: string }> => {
    const res = await fetch(`${API_BASE}/auth/reset-password`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone, code, new_password: newPassword }),
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '密码重置失败'));
    }
    return res.json();
  },

  createGuestOpenClawKey: async (): Promise<OpenClawKeyInfo> => {
    const res = await fetch(`${API_BASE}/auth/openclaw-guest`, {
      method: 'POST',
    });
    if (!res.ok) {
      throw new Error(await readApiError(res, '生成临时智能体账号失败'));
    }
    return res.json();
  },
};

export const tokenManager = {
  get: (): string | null => localStorage.getItem('auth_token'),
  set: (token: string) => localStorage.setItem('auth_token', token),
  remove: () => localStorage.removeItem('auth_token'),
  getUser: (): User | null => {
    const user = localStorage.getItem('auth_user');
    return user ? JSON.parse(user) : null;
  },
  setUser: (user: User) => localStorage.setItem('auth_user', JSON.stringify(user)),
  clearUser: () => localStorage.removeItem('auth_user'),
};

export function clearAuthSession() {
  tokenManager.remove()
  tokenManager.clearUser()
  window.dispatchEvent(new CustomEvent('auth-change'))
}

export async function refreshCurrentUserProfile(): Promise<User | null> {
  const token = tokenManager.get()
  if (!token) {
    tokenManager.clearUser()
    return null
  }

  try {
    const me = await authApi.getMe(token)
    tokenManager.setUser(me.user)
    return me.user
  } catch (error) {
    if (error instanceof AuthApiError && isInvalidAuthStatus(error.status)) {
      clearAuthSession()
      return null
    }
    return tokenManager.getUser()
  }
}
