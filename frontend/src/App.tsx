import { useEffect, useState } from "react";
import { api } from "./api";
import AuthForm from "./components/AuthForm";
import Chat from "./components/Chat";

export default function App() {
  const [email, setEmail] = useState<string | null>(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    api
      .me()
      .then((r) => setEmail(r.email))
      .catch(() => setEmail(null))
      .finally(() => setChecking(false));
  }, []);

  if (checking) return <div className="center muted">Loading…</div>;
  if (!email) return <AuthForm onAuthed={setEmail} />;
  return <Chat email={email} onLogout={() => setEmail(null)} />;
}
