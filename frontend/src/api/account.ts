import { AuthApiError, tokenManager } from './auth';
import { readApiError } from './httpError';

export interface Connection {
  client_id: string;
  name: string;
  origin: string;
  last_login_at: number | null;
  active_sessions: number;
  enabled: boolean;
  linked: boolean;
}

export interface Profile {
  id: number;
  username: string | null;
  phone: string | null;
  email: string | null;
  version: number;
  sso_enabled: boolean;
}

export type SharedTextField =
  | 'real_name' | 'organization' | 'major' | 'research_direction'
  | 'department' | 'education_stage' | 'major_code' | 'supervisor' | 'discipline_field'
  | 'research_interest' | 'postdoc_station' | 'major_research_direction'
  | 'city' | 'job_position' | 'professional_title_level' | 'specific_title'
  | 'identity_description' | 'bio' | 'personal_introduction';

export type SharedProfile = Partial<Record<SharedTextField, string | null>> & { identities: string[] };
export type SharedChanges = Partial<Record<SharedTextField, string>> & { identities?: string[] };
export type Account = Profile & {
  connections: Connection[];
  shared_profile: SharedProfile;
  account_history?: ('openbrain' | 'org_builder' | 'watcha')[];
};

async function request<T>(token: string, path = '', body?: object): Promise<T> {
  if (tokenManager.get() !== token) throw new AuthApiError('登录状态已变更', 401);
  const res = await fetch(`${import.meta.env.BASE_URL}api/auth/sso/account${path}`, {
    method: body ? 'POST' : 'GET',
    cache: 'no-store',
    headers: { Authorization: `Bearer ${token}`, ...(body && { 'Content-Type': 'application/json' }) },
    body: body && JSON.stringify(body),
  });
  if (!res.ok) throw new AuthApiError(await readApiError(res, '操作失败，请重试'), res.status);
  return res.json();
}

export const accountApi = {
  load: (token: string) => request<Account>(token),
  edit: (token: string, field: 'username' | 'email', value: string, expected_version: number) =>
    request<Profile>(token, '/profile', { field, value, expected_version }),
  editShared: (token: string, expected_version: number, changes: SharedChanges) =>
    request<Account>(token, '/shared-profile', { expected_version, changes }),
  send: (token: string, phone: string, password: string, captcha_verify_param?: string) =>
    request<{ retry_after: number }>(token, '/phone/code', { phone, password, captcha_verify_param }),
  change: (token: string, phone: string, code: string, expected_version: number) =>
    request(token, '/phone', { phone, code, expected_version }),
  changePassword: (token: string, current_password: string, new_password: string, expected_version: number) =>
    request<{ ok: boolean }>(token, '/password', { current_password, new_password, expected_version }),
  connect: (token: string, client_id: string, linked: boolean) =>
    request(token, '/connection', { client_id, linked }),
};
