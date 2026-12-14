"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError, closeWorkspace, getAuthConfig, getSession, openWorkspace, sessionExpired, sessionResumed,
  signIn, signOut, type Schema, type Session,
} from "@/lib/api";
import { message, useRequest } from "./requests";
import { Failure, Icon } from "./ui";
import "@/styles/session.css";

type Credentials = Schema["LoginRequest"] | null;
type State = { session?: Session; locked?: boolean; error?: string };
type Login = (credentials: Credentials) => Promise<void>;

function LoginForm({ login, expired }: { login: Login; expired: boolean }) {
  const { value: config, error, retry } = useRequest(getAuthConfig);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [show, setShow] = useState(false);
  const local = config?.mode === "local";

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!config || busy) return;
    const data = new FormData(event.currentTarget);
    setShow(false);
    setProblem("");
    setBusy(true);
    try {
      await login(local ? null : {
        username: String(data.get("username")).trim(), password: String(data.get("password")),
      });
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) setProblem("Неверный логин или пароль.");
      else if (reason instanceof ApiError && reason.status === 429) setProblem("Слишком много попыток. Попробуйте позже.");
      else setProblem(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <h1 id="login-title">{expired ? "Сессия истекла" : local ? "Учебный проект" : "Вход в систему"}</h1>
    {expired && config && !local && <p>Войдите под тем же логином, чтобы продолжить работу.</p>}
    {error ? <Failure error={error} retry={retry} /> : !config ? <p role="status">Проверяем доступ…</p> :
      <form method="post" onSubmit={submit}>
        {local ? <p>Используйте только учебные документы.</p> : <>
          <label htmlFor="login-name">Логин
            <input id="login-name" name="username" required autoComplete="username"
              autoCapitalize="none" spellCheck={false} maxLength={64} readOnly={busy} />
          </label>
          <div className="login-password">
            <label htmlFor="login-password">Пароль</label>
            <input id="login-password" name="password" type={show ? "text" : "password"}
              required autoComplete="current-password" autoCapitalize="none" spellCheck={false}
              maxLength={256} readOnly={busy} />
            <button type="button" className="link" aria-controls="login-password" aria-pressed={show}
              onClick={() => setShow(!show)}>{show ? "Скрыть" : "Показать"}</button>
          </div>
        </>}
        {problem && <p role="alert">{problem}</p>}
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Входим…" : local ? "Войти в учебный проект" : "Войти"}
        </button>
      </form>}
  </>;
}

function LoginScreen({ state, login, retry }: { state: State; login: Login; retry: () => void }) {
  // A native modal covers open route editors too. Its opaque backdrop shields the
  // document while keeping the current user's unsaved input in memory.
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const node = ref.current;
    node?.showModal();
    return () => node?.close();
  }, []);

  return <dialog className="login-screen" ref={ref} aria-label="Вход в ТехКонтроль"
    onCancel={(event) => event.preventDefault()}>
    <section className="login-card">
      <div className="brand">
        <span><Icon name="layers" /></span>ТехКонтроль
        <svg viewBox="-80 -80 160 160" aria-hidden="true" fill="none" stroke="currentColor">
          <circle r="66" /><circle r="41" /><circle r="29" />
          <circle r="53" strokeDasharray="9 3 2 3" />
          <path d="M-78 0H78M0 -78V78" strokeDasharray="12 3 2 3" />
          {[0, 60, 120, 180, 240, 300].map((angle) => <g key={angle} transform={`rotate(${angle})`}>
            <circle cx="53" r="6.5" /><path d="M43 0H63M53 -10V10" />
          </g>)}
        </svg>
      </div>
      <div className="login-body">
        {state.error ? <Failure error={state.error} retry={retry} /> : state.locked ?
          <LoginForm login={login} expired={!!state.session} /> : <p role="status">Открываем проект…</p>}
      </div>
    </section>
  </dialog>;
}

/** Session events never carry credentials, identity or project data between tabs. */
export function useSession() {
  const [state, setState] = useState<State>({});
  const session = useRef<Session | undefined>(undefined);
  const channel = useRef<BroadcastChannel | null>(null);
  const pending = useRef<AbortController | null>(null);
  const submitting = useRef(false);

  const lock = useCallback((forget = false) => {
    pending.current?.abort();
    closeWorkspace();
    if (forget) session.current = undefined;
    setState({ session: session.current, locked: true });
  }, []);

  const check = useCallback(async (credentials?: Credentials) => {
    if (submitting.current) return;
    const signingIn = credentials !== undefined;
    submitting.current = signingIn;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    const { signal } = controller;
    try {
      if (signingIn) await signIn(credentials, signal);
      const next = await getSession(signal, session.current);
      if (signal.aborted) return;
      if (!next) {
        lock();
        if (signingIn) throw new ApiError(403, "Не удалось открыть сессию. Проверьте, разрешены ли cookie.");
        return;
      }
      if (signingIn || next !== session.current) {
        openWorkspace(next);
        if (session.current?.user.id === next.user.id) window.dispatchEvent(new Event(sessionResumed));
      }
      session.current = next;
      setState({ session: next });
      if (signingIn) channel.current?.postMessage("login");
    } catch (error) {
      if (signingIn) throw error;
      if (!signal.aborted) {
        closeWorkspace();
        setState({ session: session.current, error: message(error) });
      }
    } finally {
      if (pending.current === controller) submitting.current = false;
    }
  }, [lock]);

  useEffect(() => {
    const start = setTimeout(() => void check(), 0);
    const expired = () => lock();
    const visible = () => { if (!document.hidden) void check(); };
    const restored = (event: PageTransitionEvent) => { if (event.persisted) void check(); };
    window.addEventListener(sessionExpired, expired);
    window.addEventListener("pageshow", restored);
    document.addEventListener("visibilitychange", visible);
    if ("BroadcastChannel" in window) {
      channel.current = new BroadcastChannel("techcontrol-session");
      channel.current.onmessage = ({ data }) => {
        if (data === "logout") lock(true);
        if (data === "login") void check();
      };
    }
    return () => {
      clearTimeout(start);
      pending.current?.abort();
      channel.current?.close();
      window.removeEventListener(sessionExpired, expired);
      window.removeEventListener("pageshow", restored);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [check, lock]);

  async function logout() {
    pending.current?.abort();
    submitting.current = true;
    try {
      await signOut();
      lock(true);
      channel.current?.postMessage("logout");
    } finally {
      submitting.current = false;
    }
  }

  const hidden = !!state.locked || !!state.error;
  const screen = (!state.session || hidden) && <LoginScreen state={state} login={check} retry={() => void check()} />;
  return { session: state.session, hidden, screen, logout };
}
