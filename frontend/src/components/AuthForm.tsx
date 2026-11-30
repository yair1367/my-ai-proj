import { useState, type FormEvent } from "react";
import { api } from "../api";

export default function AuthForm({ onAuthed }: { onAuthed: (email: string) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [invite, setInvite] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const r =
        mode === "login"
          ? await api.login(email, password)
          : await api.register(email, password, invite);
      onAuthed(r.email);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  }

  const registering = mode === "register";
  return (
    <main className="center">
      <form className="card auth" onSubmit={submit}>
        <h1>Chat with your documents</h1>
        <p className="muted">{registering ? "Create an account" : "Sign in to continue"}</p>

        <label>
          Email
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="username"
            required
          />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={registering ? "new-password" : "current-password"}
            minLength={registering ? 10 : undefined}
            required
          />
          {registering && <small className="muted">At least 10 characters.</small>}
        </label>
        {registering && (
          <label>
            Invite code <span className="muted">(only if your server requires one)</span>
            <input value={invite} onChange={(e) => setInvite(e.target.value)} autoComplete="off" />
          </label>
        )}

        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? "Please wait…" : registering ? "Create account" : "Sign in"}
        </button>
        <button
          type="button"
          className="link"
          onClick={() => {
            setMode(registering ? "login" : "register");
            setError("");
          }}
        >
          {registering ? "I already have an account" : "Create an account"}
        </button>
      </form>
    </main>
  );
}
