export interface Source {
  source: string;
  page: number | null;
  score: number;
  text: string;
  /** "yours" = the user's own upload, "shared" = the shared documents. Absent in older saved history. */
  scope?: "yours" | "shared";
}

export interface UploadedFile {
  id: string;
  filename: string;
  size_bytes: number;
  kind: string;
  status: "queued" | "processing" | "ready" | "error";
  progress: number;
  chunks: number;
  error: string | null;
  created_at: number;
}

/** One visible step of how the assistant produced an answer. */
export interface Step {
  kind: "model" | "tool" | "result";
  text: string;
}

/** A SQL statement that changes data and waits for the user's decision. */
export interface Approval {
  id: string;
  connection: string;
  sql: string;
  reason: string;
  status: "pending" | "approved" | "rejected" | "timeout" | "cancelled";
  busy?: boolean;
}

export interface Connection {
  id: number;
  name: string;
  kind: "postgres" | "redshift";
  host: string;
  port: number;
  database: string;
  username: string;
  sslmode: "require" | "verify-full";
}

export interface ConnectionInput extends Omit<Connection, "id"> {
  password: string;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  text: string;
  steps?: Step[];
  approvals?: Approval[];
  sources?: Source[];
  model?: string | null;
  error?: boolean;
  pending?: boolean;
}

/** Events streamed by POST /api/chat (server-sent events). */
export type ServerEvent =
  | { type: "model"; seconds: number; prompt_tokens: number; completion_tokens: number; tool_names: string[] }
  | { type: "tool"; name: string; args: Record<string, unknown>; label: string }
  | { type: "tool_result"; name: string; seconds: number; preview: string; new_sources: number }
  | { type: "text"; text: string }
  | { type: "approval_required"; id: string; connection: string; sql: string; reason: string }
  | { type: "approval_result"; id: string; status: Approval["status"]; connection: string }
  | { type: "done"; sources: Source[]; truncated: boolean }
  | { type: "error"; message: string };

/** A row of GET /api/history. */
export interface HistoryRow {
  id: number;
  ts: number;
  role: "user" | "assistant";
  text: string;
  tools: string[];
  sources: Source[];
  model: string | null;
}
