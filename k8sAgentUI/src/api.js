export const controlApiBase = (
  import.meta.env.VITE_CONTROL_API_BASE || ""
).replace(/\/$/, "");
export const chatApiBase = (import.meta.env.VITE_CHAT_API_BASE || "").replace(
  /\/$/,
  "",
);

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export async function controlRequest(path, options = {}) {
  let response;
  try {
    response = await authenticatedFetch(`${controlApiBase}/api/v1${path}`, {
      ...options,
      signal: options.signal || AbortSignal.timeout(15000),
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(0, "暂时无法连接工单服务，请检查连接后重试。");
  }
  if (!response.ok) {
    const messages = {
      401: "登录已过期，请重新登录。",
      403: "当前账号没有此操作的权限。",
      404: "这张工单不存在或已不可访问。",
      409: "工单状态已变化，本次操作未生效。请刷新后重试。",
      422: "输入不符合要求，请检查操作原因或筛选条件。",
    };
    let detail;
    try { const payload = await response.json(); if (typeof payload.detail === "string") detail = payload.detail; } catch {}
    throw new ApiError(
      response.status,
      detail || messages[response.status] ||
        `工单服务暂时不可用（${response.status}），请稍后重试。`,
    );
  }
  return response.json();
}
import { authenticatedFetch } from './auth';
