import { useState, type FormEvent } from "react";
import { KeyRound, LogOut } from "lucide-react";
import { post, usePoll, type AuthStatus } from "./api";

// Shown above every control page. With auth disabled (loopback/SSH-tunnel
// deployments) it renders a one-line note instead of a form.
export function AuthBar({ onChange }: { onChange?: () => void }) {
  const { data: status, setData } = usePoll<AuthStatus>(
    "/api/v1/auth/status",
    15000,
  );
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (!status) return null;
  if (!status.enabled)
    return (
      <p className="secondary auth-note">
        Operator login is off (loopback access). Turn on <code>auth</code>{" "}
        before exposing the dashboard on a LAN or hotspot.
      </p>
    );
  const login = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const result = await post<AuthStatus>("/api/v1/auth/login", "auth", {
      password,
    });
    setBusy(false);
    setPassword("");
    if (result.ok) {
      setData(result.body);
      setMessage(null);
      onChange?.();
    } else setMessage(result.error);
  };
  const logout = async () => {
    const result = await post<AuthStatus>("/api/v1/auth/logout", "auth");
    if (result.ok) setData(result.body);
    onChange?.();
  };
  if (status.authenticated)
    return (
      <div className="auth-bar">
        <span className="green">Operator logged in</span>
        <button
          type="button"
          className="action-button small"
          onClick={() => void logout()}
        >
          <LogOut size={14} /> Log out
        </button>
      </div>
    );
  return (
    <form className="auth-bar" onSubmit={(e) => void login(e)}>
      <KeyRound size={16} />
      {status.configured ? (
        <>
          <label htmlFor="rdk-password">Operator password</label>
          <input
            id="rdk-password"
            type="password"
            autoComplete="current-password"
            value={password}
            maxLength={256}
            onChange={(e) => setPassword(e.target.value)}
          />
          <button
            type="submit"
            className="action-button small"
            disabled={busy || !password}
          >
            Log in
          </button>
        </>
      ) : (
        <span className="amber">
          No operator password set. Run <code>scripts/set_password.py</code> on
          the RDK.
        </span>
      )}
      {message && (
        <span className="unavailable" role="alert">
          {message}
        </span>
      )}
    </form>
  );
}
