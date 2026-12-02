import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api";
import type { Connection } from "../types";

const DEFAULT_PORT = { postgres: 5432, redshift: 5439 } as const;

interface Props {
  onClose: () => void;
}

export default function ConnectionsDialog({ onClose }: Props) {
  const [items, setItems] = useState<Connection[]>([]);
  const [loadError, setLoadError] = useState("");
  const [adding, setAdding] = useState(false);

  const [name, setName] = useState("");
  const [kind, setKind] = useState<"postgres" | "redshift">("postgres");
  const [host, setHost] = useState("");
  const [port, setPort] = useState<number>(DEFAULT_PORT.postgres);
  const [database, setDatabase] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [sslmode, setSslmode] = useState<"require" | "verify-full">("require");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [testOk, setTestOk] = useState(false);

  function refresh() {
    api
      .connections()
      .then(setItems)
      .catch((e) => setLoadError(e instanceof Error ? e.message : "Could not load connections."));
  }
  useEffect(refresh, []);

  function changeKind(next: "postgres" | "redshift") {
    // Move the port along with the type only if the user has not typed their own.
    if (port === DEFAULT_PORT[kind]) setPort(DEFAULT_PORT[next]);
    setKind(next);
  }

  function formBody() {
    return { name: name.trim(), kind, host: host.trim(), port, database, username, password, sslmode };
  }

  async function runTest() {
    setBusy(true);
    setError("");
    setTestOk(false);
    try {
      await api.testConnection(formBody());
      setTestOk(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The connection test failed.");
    } finally {
      setBusy(false);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setTestOk(false);
    try {
      await api.addConnection(formBody());
      setPassword("");
      setName("");
      setAdding(false);
      refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save the connection.");
    } finally {
      setBusy(false);
    }
  }

  async function remove(c: Connection) {
    if (!window.confirm(`Delete the connection "${c.name}"?`)) return;
    try {
      await api.deleteConnection(c.id);
      refresh();
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "Could not delete the connection.");
    }
  }

  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-labelledby="db-title">
      <div className="card dialog wide">
        <h2 id="db-title">Database connections</h2>
        <p className="muted small">
          The assistant can run SQL on these databases to answer your questions. Queries that only read run
          automatically; anything that changes data or structure is shown to you first and only runs if you approve it.
        </p>

        {loadError && (
          <p className="error-text" role="alert">
            {loadError}
          </p>
        )}

        {items.length === 0 && !adding && <p className="muted">No connections yet.</p>}
        <ul className="connlist">
          {items.map((c) => (
            <li key={c.id}>
              <div>
                <strong>{c.name}</strong> <span className="chip">{c.kind === "redshift" ? "Redshift" : "PostgreSQL"}</span>
                <div className="muted small">
                  {c.username}@{c.host}:{c.port}/{c.database} · SSL {c.sslmode}
                </div>
              </div>
              <button type="button" onClick={() => void remove(c)}>
                Delete
              </button>
            </li>
          ))}
        </ul>

        {adding ? (
          <form onSubmit={submit} className="connform">
            <label>
              Name <small className="muted">(what the assistant calls it, e.g. warehouse)</small>
              <input value={name} onChange={(e) => setName(e.target.value)} required maxLength={40} />
            </label>
            <div className="grid2">
              <label>
                Type
                <select value={kind} onChange={(e) => changeKind(e.target.value as "postgres" | "redshift")}>
                  <option value="postgres">PostgreSQL</option>
                  <option value="redshift">Amazon Redshift</option>
                </select>
              </label>
              <label>
                SSL
                <select value={sslmode} onChange={(e) => setSslmode(e.target.value as "require" | "verify-full")}>
                  <option value="require">Encrypted (require)</option>
                  <option value="verify-full">Encrypted + verify certificate</option>
                </select>
              </label>
            </div>
            <div className="grid2 hostport">
              <label>
                Host
                <input value={host} onChange={(e) => setHost(e.target.value)} required autoComplete="off" spellCheck={false} />
              </label>
              <label>
                Port
                <input type="number" value={port} min={1} max={65535} onChange={(e) => setPort(Number(e.target.value))} required />
              </label>
            </div>
            <label>
              Database
              <input value={database} onChange={(e) => setDatabase(e.target.value)} required autoComplete="off" />
            </label>
            <div className="grid2">
              <label>
                Username
                <input value={username} onChange={(e) => setUsername(e.target.value)} required autoComplete="off" />
              </label>
              <label>
                Password
                <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="new-password" />
              </label>
            </div>
            <p className="notice-box small">
              <strong>Use a read-only database user.</strong> It is the strongest protection: even if something
              goes wrong, that user cannot change anything. Your password is stored encrypted on the server and is
              never shown again. Query results are sent to the AI model (Google Gemini) to write the answer, so only
              connect data you are allowed to share with it.
            </p>
            {error && (
              <p className="error-text" role="alert">
                {error}
              </p>
            )}
            {testOk && (
              <p className="ok-text" role="status">
                Connection works. Nothing is saved until you press Save.
              </p>
            )}
            <div className="row">
              <button type="button" onClick={() => void runTest()} disabled={busy || !host || !database || !username || !password}>
                {busy ? "Working…" : "Test connection"}
              </button>
              <span className="spacer" />
              <button type="button" onClick={() => setAdding(false)}>
                Cancel
              </button>
              <button type="submit" className="primary" disabled={busy}>
                Save
              </button>
            </div>
          </form>
        ) : (
          <div className="row">
            <button type="button" className="primary" onClick={() => setAdding(true)}>
              Add connection
            </button>
            <span className="spacer" />
            <button type="button" onClick={onClose}>
              Close
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
