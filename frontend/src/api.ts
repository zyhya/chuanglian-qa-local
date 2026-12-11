export const hostedPreview = location.hostname.endsWith(".chatgpt.site");

export async function api(path: string, method = "GET", body?: unknown, signal?: AbortSignal) {
  const multipart = body instanceof FormData;
  const response = await fetch("/api/" + path, {
    method,
    signal,
    credentials: "same-origin",
    cache: "no-store",
    headers:
      method === "GET"
        ? {}
        : {
            "X-QA-Client": "workspace",
            ...(multipart ? {} : { "Content-Type": "application/json" }),
          },
    body: multipart
      ? body
      : body === undefined
        ? undefined
        : JSON.stringify(body),
  });
  if (!response.headers.get("content-type")?.includes("application/json"))
    throw new Error("无法连接平台的 Python 服务");
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== "auth/login")
      window.dispatchEvent(new Event("qa-session-ended"));
    throw new Error(
      typeof result.detail === "string"
        ? result.detail
        : "操作失败，请检查填写的信息后重试",
    );
  }
  return result;
}
