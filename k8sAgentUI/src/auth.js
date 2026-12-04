import { reactive } from 'vue';

export const auth = reactive({ ready: false, user: null, error: '' });
export const can = (role) => !!auth.user?.roles?.includes(role);
const base = (import.meta.env.VITE_CONTROL_API_BASE || '').replace(/\/$/, '');
const channel = typeof BroadcastChannel === 'undefined' ? null : new BroadcastChannel('k8s-auth');
if (channel) channel.onmessage = ({ data }) => {
  if (data === 'signed-out') auth.user = null;
  if (data === 'identity-changed') refreshIdentity();
};

export async function authenticatedFetch(url, options = {}) {
  const headers = new Headers(options.headers || {});
  if (auth.user?.csrf_token) headers.set('X-CSRF-Token', auth.user.csrf_token);
  const response = await fetch(url, { ...options, headers, credentials: 'include' });
  if (response.status === 401 && !url.endsWith('/auth/login')) {
    auth.user = null;
    channel?.postMessage('signed-out');
  }
  return response;
}

export async function refreshIdentity() {
  auth.error = '';
  try {
    const response = await authenticatedFetch(`${base}/api/v1/auth/me`);
    if (response.ok) auth.user = await response.json();
    else if (response.status !== 401) throw Error('登录服务尚未就绪，请检查认证配置和数据库迁移。');
  } catch (error) { auth.error = error.message || '无法连接登录服务。'; }
  finally { auth.ready = true; }
}

export async function login(username, password) {
  const response = await authenticatedFetch(`${base}/api/v1/auth/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });
  if (!response.ok) throw Error(response.status === 429 ? '登录尝试过多，请一分钟后重试。' : response.status === 401 ? '账号或密码不正确。' : '登录失败，请检查服务配置。');
  auth.user = await response.json();
  channel?.postMessage('identity-changed');
  auth.error = '';
}

export async function logout() {
  const response = await authenticatedFetch(`${base}/api/v1/auth/logout`, { method: 'POST' });
  if (!response.ok && response.status !== 401) throw Error('退出失败，请重试。');
  auth.user = null;
  channel?.postMessage('signed-out');
}
