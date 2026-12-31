// Only local paths may be used for World navigation. External callbacks
// go through SsoHandoff and require server authorization.
export function authReturnPath(value: unknown): string {
  if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || /[\\\u0000-\u001f]/.test(value)) {
    return '/';
  }
  const url = new URL(value, window.location.origin);
  if (url.origin !== window.location.origin || url.pathname.startsWith('//')) return '/';
  if ([...url.searchParams.keys()].some(key => key.startsWith('sso_'))) return '/';
  return value;
}

export function isUnifiedAuth(pathname: string, search: URLSearchParams): boolean {
  return pathname.startsWith('/sso/') || [...search.keys()].some((key) => key.startsWith('sso_'));
}

// Only carry authentication context through login, registration and password recovery.
export function authPath(path: string, search: URLSearchParams, unified = isUnifiedAuth(path, search)): string {
  if (unified && !path.startsWith('/sso/')) path = `/sso${path}`;
  const kept = new URLSearchParams();
  for (const key of ['sso_client', 'sso_redirect', 'sso_state', 'sso_code_challenge', 'sso_code_challenge_method', 'openclaw_claim', 'next']) {
    const value = search.get(key);
    if (value) kept.set(key, value);
  }
  return kept.size ? `${path}?${kept}` : path;
}
