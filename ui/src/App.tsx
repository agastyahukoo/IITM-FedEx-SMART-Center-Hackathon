import { useEffect, useState } from "react";
import { call, EXPIRED_EVENT, setCsrf, type Session } from "./api";
import { Spinner } from "./components/Spinner";
import { Cases } from "./inbox/Cases";
import { Inbox } from "./inbox/Inbox";
import { modelsApi } from "./models/api";
import { ModelsPage, ReadOnlyModel } from "./models/ModelsPage";
import type { SetupStatus } from "./models/types";
import { FirstAccount } from "./onboarding/FirstAccount";
import { Wizard } from "./onboarding/Wizard";
import { Incident } from "./review/Incident";
import { Settings } from "./settings/Settings";
import { Login } from "./shell/Login";
import { incidentAt, startToken } from "./shell/routes";
import { forgetAll } from "./review/code/drafts";
import { Shell } from "./shell/Shell";
import { signInReason } from "./shell/signInText";
import { useHashRoute } from "./shell/useHashRoute";

export function App() {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [booted, setBooted] = useState(false);
  const [expired, setExpired] = useState(false);
  const [route, navigate] = useHashRoute();
  useEffect(() => {
    const listener = () => {
      setSession((current) => {
        if (current) setExpired(true);
        return null;
      });
    };
    window.addEventListener(EXPIRED_EVENT, listener);
    return () => window.removeEventListener(EXPIRED_EVENT, listener);
  }, []);
  useEffect(() => {
    void Promise.all([
      modelsApi.setupStatus().catch(() => null),
      call<Session>("/auth/me").catch(() => null),
    ]).then(([setup, me]) => {
      if (me) setCsrf(me.csrf_token);
      setStatus(setup);
      setSession(me);
      setBooted(true);
    });
  }, []);
  const signOut = () => {
    void call("/auth/logout", { method: "POST" }).finally(() => {
      forgetAll();
      setSession(null);
      setExpired(false);
      navigate("/");
    });
  };
  const finishSetup = (incidentId: string | null) => {
    setStatus((current) => (current ? { ...current, needs_setup: false } : current));
    navigate(incidentId ? "/incidents/" + incidentId : "/");
  };
  if (!booted)
    return (
      <div className="boot">
        <Spinner label="Loading Tracer" />
      </div>
    );
  if (status?.needs_account && !session)
    return (
      <FirstAccount
        token={startToken(route)}
        onDone={(next) => {
          setStatus((current) => (current ? { ...current, needs_account: false } : current));
          setSession(next);
          navigate("/");
        }}
      />
    );
  const wizard = status?.needs_setup && !status.eval_locked && (!session || session.role === "admin");
  if (wizard)
    return (
      <Wizard session={session} offline={status.offline} notice={signInReason(route)} onSession={setSession} onFinished={finishSetup} />
    );
  if (!session)
    return (
      <Login
        notice={expired ? "You were signed out after a period without activity. Sign in again to continue." : signInReason(route)}
        onDone={(next) => {
          setExpired(false);
          setSession(next);
          if (signInReason(route)) navigate("/");
        }}
      />
    );
  const open = (id: string) => navigate("/incidents/" + id);
  const incident = incidentAt(route);
  const page = () => {
    if (incident)
      return <Incident key={incident.id} incidentId={incident.id} section={incident.section} reviewer={session.role === "reviewer"} editor={session.role === "reviewer" || session.role === "admin"} />;
    if (route.startsWith("/account")) return <Settings session={session} route={route} onSession={setSession} />;
    if (route === "/models") return session.role === "admin" ? <ModelsPage onOpenIncident={open} /> : <ReadOnlyModel />;
    if (route === "/cases" && session.role !== "none") return <Cases open={open} />;
    return <Inbox session={session} open={open} />;
  };
  return (
    <Shell session={session} route={route} onSignOut={signOut}>
      {page()}
    </Shell>
  );
}
