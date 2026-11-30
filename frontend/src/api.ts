import type { Connection, ConnectionInput, HistoryRow, ServerEvent, UploadedFile } from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** FastAPI errors are {detail: "text"} or, for validation, {detail: [{msg, loc}, ...]}. */
async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    const d = body?.detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) {
      return d
        .map((x) => `${(x.loc ?? []).slice(1).join(".")} ${x.msg ?? ""}`.trim())
        .join("; ");
    }
  } catch {
    /* not JSON */
  }
  return `Request failed (${res.status})`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers ?? {}) },
  });
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  return res.json() as Promise<T>;
}

export const api = {
  me: () => request<{ email: string }>("/api/me"),
  register: (email: string, password: string, invite_code?: string) =>
    request<{ email: string }>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password, invite_code: invite_code || null }),
    }),
  login: (email: string, password: string) =>
    request<{ email: string }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
  history: () => request<HistoryRow[]>("/api/history"),
  clearHistory: () => request<{ deleted: number }>("/api/history", { method: "DELETE" }),
  files: () => request<UploadedFile[]>("/api/files"),
  deleteFile: (id: string) => request<{ ok: boolean }>(`/api/files/${id}`, { method: "DELETE" }),
  connections: () => request<Connection[]>("/api/connections"),
  addConnection: (body: ConnectionInput) =>
    request<Connection>("/api/connections", { method: "POST", body: JSON.stringify(body) }),
  deleteConnection: (id: number) => request<{ ok: boolean }>(`/api/connections/${id}`, { method: "DELETE" }),
  decide: (approvalId: string, approve: boolean) =>
    request<{ status: string }>(`/api/approvals/${approvalId}`, {
      method: "POST",
      body: JSON.stringify({ approve }),
    }),
};

/** Upload one file (multipart). Returns immediately with status "queued"; the server processes it in the background. */
export async function uploadFile(file: File): Promise<UploadedFile> {
  const body = new FormData();
  body.append("file", file); // no Content-Type header: the browser adds the multipart boundary
  const res = await fetch("/api/files", { method: "POST", body });
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  return res.json() as Promise<UploadedFile>;
}

/** POST /api/chat and call `onEvent` for every server-sent event as it arrives. */
export async function streamChat(
  message: string,
  model: string,
  onEvent: (ev: ServerEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, model }),
    signal,
  });
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  if (!res.body) throw new Error("The server sent no stream.");

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      for (const line of block.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)) as ServerEvent);
      }
    }
  }
}
