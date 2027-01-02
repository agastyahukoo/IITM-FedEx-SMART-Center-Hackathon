import { FolderOpen, Inbox, PanelLeft, Search, Settings, Sparkles } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import type { Session } from "../api";
import { Mark } from "../components/TeamLogo";
import { DefaultPasswordBanner } from "../settings/Account";
import { AccountMenu } from "./AccountMenu";
import { held, shortcut } from "./keys";
import { ModelChip } from "./ModelChip";
import { Palette, type Place } from "./Palette";
import { RecentIncidents } from "./RecentIncidents";
import { incidentAt } from "./routes";

interface Props {
  session: Session;
  route: string;
  onSignOut: () => void;
  children: ReactNode;
}

const FOLDED = "tracer-sidebar-folded";

function placesFor(role: string): Place[] {
  const icon = { size: 16, "aria-hidden": true } as const;
  return [
    { label: "Incidents", path: "/", icon: <Inbox {...icon} />, key: "1" },
    ...(role !== "none" ? [{ label: "Recorded cases", path: "/cases", icon: <FolderOpen {...icon} />, key: "2" }] : []),
    ...(role === "admin" ? [{ label: "Models", path: "/models", icon: <Sparkles {...icon} />, key: "3" }] : []),
    { label: "Settings", path: "/account", icon: <Settings {...icon} />, key: "," },
  ];
}

const within = (path: string, route: string) => (path === "/" ? route === "/" || route.startsWith("/incidents") : route === path || route.startsWith(path + "/"));

export function Shell({ session, route, onSignOut, children }: Props) {
  const admin = session.role === "admin";
  const places = useMemo(() => placesFor(session.role), [session.role]);
  const [searching, setSearching] = useState(false);
  const [folded, setFolded] = useState(() => localStorage.getItem(FOLDED) === "1");
  useEffect(() => localStorage.setItem(FOLDED, folded ? "1" : "0"), [folded]);
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (!held(event)) return;
      const place = places.find((p) => p.key === event.key);
      if (event.key.toLowerCase() === "k") setSearching(true);
      else if (event.key.toLowerCase() === "b") setFolded((now) => !now);
      else if (place) window.location.hash = "#" + place.path;
      else return;
      event.preventDefault();
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, [places]);
  const [settings] = places.slice(-1);
  const link = (place: Place) => (
    <a key={place.path} href={"#" + place.path} aria-label={place.label} aria-current={within(place.path, route) ? "page" : undefined}>
      {place.icon}
      <span>{place.label}</span>
    </a>
  );
  const fold = (
    <button
      type="button"
      className="icon-btn fold-rail"
      aria-label={folded ? "Show the sidebar" : "Hide the sidebar"}
      title={`${folded ? "Show" : "Hide"} the sidebar (${shortcut("B")})`}
      aria-expanded={!folded}
      onClick={() => setFolded(!folded)}
    >
      <PanelLeft size={17} aria-hidden="true" />
    </button>
  );
  return (
    <div className={folded ? "app folded" : "app"}>
      <a className="skip" href="#main" onClick={(event) => {
        event.preventDefault();
        document.getElementById("main")?.focus();
      }}>
        Skip to content
      </a>
      {folded && fold}
      <header className="rail">
        <div className="rail-top">
          <a className="brand" href="#/" aria-label="Tracer home">
            <Mark size={19} />
            <span>Tracer</span>
          </a>
          <button type="button" className="icon-btn" aria-label="Search" title={`Search (${shortcut("K")})`} onClick={() => setSearching(true)}>
            <Search size={16} aria-hidden="true" />
          </button>
          {!folded && fold}
        </div>
        <nav aria-label="Main">{places.slice(0, -1).map(link)}</nav>
        <RecentIncidents open={incidentAt(route)?.id ?? null} />
        <div className="rail-foot">
          <ModelChip admin={admin} route={route} />
          <nav aria-label="More">{settings && link(settings)}</nav>
          <AccountMenu session={session} onSignOut={onSignOut} />
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        <DefaultPasswordBanner session={session} />
        {children}
      </main>
      <Palette open={searching} places={places} close={() => setSearching(false)} />
    </div>
  );
}
