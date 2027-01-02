import { lazy, Suspense, useEffect, useState } from "react";
import { call, EXPIRED_EVENT, setCsrf, type Session } from "./api";
import { Caught } from "./components/Caught";
import { Spinner } from "./components/Spinner";
import { Cases } from "./inbox/Cases";
import { Inbox } from "./inbox/Inbox";
import { modelsApi } from "./models/api";
import type { SetupStatus } from "./models/types";
import { FirstAccount } from "./onboarding/FirstAccount";
import { Welcome, welcomed } from "./onboarding/Welcome";
import { Login } from "./shell/Login";
import { incidentAt, startToken } from "./shell/routes";
import { forgetAll } from "./review/code/drafts";
import { DEMO } from "./settings/SetupDemo";
import { Shell } from "./shell/Shell";
import { signInReason } from "./shell/signInText";
import { growWindow } from "./window/host";
import { useHashRoute } from "./shell/useHashRoute";

const ModelsPage = lazy(() => import("./models/ModelsPage").then((m) => ({ default: m.ModelsPage })));
const ReadOnlyModel = lazy(() => import("./models/ModelsPage").then((m) => ({ default: m.ReadOnlyModel })));
const Wizard = lazy(() => import("./onboarding/Wizard").then((m) => ({ default: m.Wizard })));
const Rehearsal = lazy(() => import("./onboarding/Rehearsal").then((m) => ({ default: m.Rehearsal })));
const Incident = lazy(() => import("./review/Incident").then((m) => ({ default: m.Incident })));
const Settings = lazy(() => import("./settings/Settings").then((m) => ({ default: m.Settings })));

const Boot = () => (
  <div className="boot">
    <Spinner label="Loading Tracer" />
  </div>
);

export function App() {
  const [status, setStatus] = useState<SetupStatus | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [booted, setBooted] = useState(false);
  const [expired, setExpired] = useState(false);
  const [greeted, setGreeted] = useState(welcomed);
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
  const inside = session !== null && !(status?.needs_setup && !status.eval_locked && session.role === "admin");
  useEffect(() => {
    if (booted && inside) growWindow();
  }, [booted, inside]);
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
  if (!booted) return <Boot />;
  const fresh = Boolean(status && !status.eval_locked && (status.needs_account || status.needs_setup));
  if (fresh && !session && !greeted && !signInReason(route)) return <Welcome onDone={() => setGreeted(true)} />;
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
      <Suspense fallback={<Boot />}>
        <Wizard session={session} offline={status.offline} notice={signInReason(route)} onSession={setSession} onFinished={finishSetup} />
      </Suspense>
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
  if (route === DEMO && session.role === "admin")
    return (
      <Suspense fallback={<Boot />}>
        <Rehearsal session={session} onDone={(id) => navigate(id ? "/incidents/" + id : "/account/setup")} />
      </Suspense>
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
      <Caught key={incident?.id ?? route}>
        <Suspense fallback={<Spinner label="Loading" />}>{page()}</Suspense>
      </Caught>
    </Shell>
  );
}
