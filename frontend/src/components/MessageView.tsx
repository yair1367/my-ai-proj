import ReactMarkdown from "react-markdown";
import type { Approval, ChatMessage } from "../types";

const STATUS_TEXT: Record<Exclude<Approval["status"], "pending">, string> = {
  approved: "Approved - the statement was executed",
  rejected: "Rejected - nothing was executed",
  timeout: "No answer in time - nothing was executed",
  cancelled: "Cancelled - nothing was executed",
};

function ApprovalCard({
  a,
  onDecide,
}: {
  a: Approval;
  onDecide: (id: string, approve: boolean) => void;
}) {
  const pending = a.status === "pending";
  return (
    <section className={`approval ${a.status}`} role={pending ? "alert" : undefined} aria-label="SQL approval request">
      <div className="approval-head">
        The assistant wants to run this SQL on <strong>{a.connection}</strong>
      </div>
      {a.reason && <div className="muted small">{a.reason}</div>}
      <pre className="sql">{a.sql}</pre>
      {a.status === "pending" ? (
        <div className="row">
          <button className="primary" disabled={a.busy} onClick={() => onDecide(a.id, true)}>
            Approve and run
          </button>
          <button disabled={a.busy} onClick={() => onDecide(a.id, false)}>
            Reject
          </button>
          <span className="muted small">Nothing changes unless you approve.</span>
        </div>
      ) : (
        <div className="approval-status">{STATUS_TEXT[a.status]}</div>
      )}
    </section>
  );
}

interface Props {
  m: ChatMessage;
  onDecide: (approvalId: string, approve: boolean) => void;
}

export default function MessageView({ m, onDecide }: Props) {
  const isAssistant = m.role === "assistant";
  return (
    <article className={`msg ${m.role}${m.error ? " failed" : ""}`}>
      <div className="who">
        {isAssistant ? "Assistant" : "You"}
        {isAssistant && m.model ? <span className="chip">{m.model}</span> : null}
      </div>

      {isAssistant && m.steps && m.steps.length > 0 && (
        <details className="steps" open={m.pending}>
          <summary>
            {m.pending
              ? "Working…"
              : `How it answered (${m.steps.length} ${m.steps.length === 1 ? "step" : "steps"})`}
          </summary>
          <ul>
            {m.steps.map((s, i) => (
              <li key={i} className={s.kind}>
                {s.kind === "tool" ? "🔧 " : s.kind === "result" ? "↳ " : "• "}
                {s.text}
              </li>
            ))}
          </ul>
        </details>
      )}

      {isAssistant && m.approvals?.map((a) => <ApprovalCard key={a.id} a={a} onDecide={onDecide} />)}

      {isAssistant ? (
        m.text ? (
          <div className="body markdown">
            <ReactMarkdown>{m.text}</ReactMarkdown>
          </div>
        ) : m.pending && !m.approvals?.some((a) => a.status === "pending") ? (
          <div className="body muted">Thinking…</div>
        ) : null
      ) : (
        <div className="body plain">{m.text}</div>
      )}

      {isAssistant && m.sources && m.sources.length > 0 && (
        <details className="sources">
          <summary>Sources ({m.sources.length})</summary>
          <ol>
            {m.sources.map((s, i) => (
              <li key={i}>
                <strong>{s.source}</strong>
                {s.page !== null ? `, page ${s.page + 1}` : ""}{" "}
                {s.scope && <span className="chip">{s.scope === "yours" ? "Your file" : "Shared"}</span>}{" "}
                <span className="muted">(score {s.score.toFixed(3)})</span>
                <div className="snippet">{s.text}</div>
              </li>
            ))}
          </ol>
        </details>
      )}
    </article>
  );
}
