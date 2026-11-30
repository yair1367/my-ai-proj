import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ApiError, api, streamChat } from "../api";
import { loadSettings, saveSettings, type Settings } from "../settings";
import type { Approval, ChatMessage, HistoryRow, ServerEvent } from "../types";
import ConnectionsDialog from "./ConnectionsDialog";
import FilesDialog from "./FilesDialog";
import MessageView from "./MessageView";
import SettingsDialog from "./SettingsDialog";

let counter = 0;
const uid = () => `m${Date.now()}-${counter++}`;

function fromHistory(rows: HistoryRow[]): ChatMessage[] {
  return rows.map((r) => ({
    id: `h${r.id}`,
    role: r.role,
    text: r.text,
    model: r.model,
    sources: r.sources,
    steps: r.tools.map((t) => ({ kind: "tool" as const, text: t })),
  }));
}

interface Props {
  email: string;
  onLogout: () => void;
}

export default function Chat({ email, onLogout }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [settings, setSettings] = useState<Settings>(loadSettings);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [dbOpen, setDbOpen] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    api
      .history()
      .then((rows) => setMessages(fromHistory(rows)))
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) onLogout();
      });
  }, [onLogout]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  const patch = useCallback((id: string, fn: (m: ChatMessage) => ChatMessage) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? fn(m) : m)));
  }, []);

  function applyEvent(id: string, ev: ServerEvent, model: string) {
    switch (ev.type) {
      case "model":
        patch(id, (m) => ({
          ...m,
          steps: [
            ...(m.steps ?? []),
            {
              kind: "model",
              text:
                `model call ${ev.seconds.toFixed(1)}s, ${ev.prompt_tokens} in / ${ev.completion_tokens} out tokens → ` +
                (ev.tool_names.length ? `wants to call ${ev.tool_names.join(", ")}` : "final answer"),
            },
          ],
        }));
        break;
      case "tool":
        patch(id, (m) => ({ ...m, steps: [...(m.steps ?? []), { kind: "tool", text: ev.label }] }));
        break;
      case "tool_result":
        patch(id, (m) => ({
          ...m,
          steps: [
            ...(m.steps ?? []),
            {
              kind: "result",
              text:
                `${ev.seconds.toFixed(1)}s` +
                (ev.new_sources ? `, ${ev.new_sources} passages` : "") +
                `: ${ev.preview}`,
            },
          ],
        }));
        break;
      case "approval_required":
        patch(id, (m) => ({
          ...m,
          approvals: [
            ...(m.approvals ?? []),
            { id: ev.id, connection: ev.connection, sql: ev.sql, reason: ev.reason, status: "pending" },
          ],
        }));
        break;
      case "approval_result":
        patch(id, (m) => ({
          ...m,
          approvals: (m.approvals ?? []).map((a) => (a.id === ev.id ? { ...a, status: ev.status, busy: false } : a)),
        }));
        break;
      case "text":
        patch(id, (m) => ({ ...m, text: m.text ? `${m.text}\n\n${ev.text}` : ev.text }));
        break;
      case "done":
        patch(id, (m) => ({
          ...m,
          pending: false,
          sources: ev.sources,
          model,
          text: ev.truncated ? `${m.text}\n\n_Stopped: too many tool rounds for one question._` : m.text,
        }));
        break;
      case "error":
        patch(id, (m) => ({ ...m, pending: false, error: true, text: m.text || ev.message }));
        setNotice(ev.message);
        break;
    }
  }

  async function send() {
    const text = input.trim();
    if (!text || busy) return;
    setNotice("");
    setInput("");
    setBusy(true);
    const replyId = uid();
    setMessages((prev) => [
      ...prev,
      { id: uid(), role: "user", text },
      { id: replyId, role: "assistant", text: "", steps: [], pending: true },
    ]);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await streamChat(text, settings.model, (ev) => applyEvent(replyId, ev, settings.model), controller.signal);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        onLogout();
        return;
      }
      const aborted = err instanceof DOMException && err.name === "AbortError";
      const message = aborted ? "Stopped." : err instanceof Error ? err.message : "Request failed.";
      patch(replyId, (m) => ({ ...m, pending: false, error: !aborted, text: m.text || message }));
      if (!aborted) setNotice(message);
    } finally {
      patch(replyId, (m) => ({ ...m, pending: false }));
      abortRef.current = null;
      setBusy(false);
    }
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      void send();
    }
  }

  /** The user clicked Approve or Reject on a SQL card. The server sends `approval_result` when it applies. */
  async function decide(approvalId: string, approve: boolean) {
    const mark = (fn: (a: Approval) => Approval) =>
      setMessages((prev) =>
        prev.map((m) => ({ ...m, approvals: m.approvals?.map((a) => (a.id === approvalId ? fn(a) : a)) })),
      );
    mark((a) => ({ ...a, busy: true }));
    try {
      await api.decide(approvalId, approve);
    } catch (err) {
      // 404/409: the request already ended (timed out, or decided in another tab).
      const gone = err instanceof ApiError && (err.status === 404 || err.status === 409);
      mark((a) => ({ ...a, busy: false, status: gone ? "timeout" : a.status }));
      setNotice(err instanceof Error ? err.message : "Could not send your decision.");
    }
  }

  async function clearHistory() {
    if (!window.confirm("Delete your whole chat history? This cannot be undone.")) return;
    await api.clearHistory();
    setMessages([]);
  }

  async function logout() {
    abortRef.current?.abort();
    await api.logout().catch(() => undefined);
    onLogout();
  }

  return (
    <div className="app">
      <header className="topbar">
        <strong>Chat with your documents</strong>
        <span className="spacer" />
        <span className="muted who-email">{email}</span>
        <button onClick={() => setFilesOpen(true)}>Files</button>
        <button onClick={() => setDbOpen(true)}>Databases</button>
        <button onClick={() => setSettingsOpen(true)}>Settings</button>
        <a className="button" href="/api/history.md" download="chat-history.md">
          Download history (.md)
        </a>
        <button onClick={clearHistory} disabled={busy || messages.length === 0}>
          Clear history
        </button>
        <button onClick={logout}>Sign out</button>
      </header>

      <main className="messages" aria-live="polite">
        {messages.length === 0 && (
          <div className="empty muted">
            <p>Ask a question about your documents.</p>
            <p>The assistant decides when to search them and shows each step it takes.</p>
          </div>
        )}
        {messages.map((m) => (
          <MessageView key={m.id} m={m} onDecide={(id, approve) => void decide(id, approve)} />
        ))}
        <div ref={endRef} />
      </main>

      {notice && (
        <div className="notice" role="alert">
          {notice}
        </div>
      )}

      <footer className="composer">
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="Ask a question…  (Enter to send, Shift+Enter for a new line)"
          rows={2}
          maxLength={8000}
          aria-label="Message"
        />
        {busy ? (
          <button onClick={() => abortRef.current?.abort()}>Stop</button>
        ) : (
          <button className="primary" onClick={() => void send()} disabled={!input.trim()}>
            Send
          </button>
        )}
      </footer>

      {filesOpen && <FilesDialog onClose={() => setFilesOpen(false)} />}
      {dbOpen && <ConnectionsDialog onClose={() => setDbOpen(false)} />}

      {settingsOpen && (
        <SettingsDialog
          initial={settings}
          onClose={() => setSettingsOpen(false)}
          onSave={(s) => {
            setSettings(s);
            saveSettings(s);
            setSettingsOpen(false);
          }}
        />
      )}
    </div>
  );
}
