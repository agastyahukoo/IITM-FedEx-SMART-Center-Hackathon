import { FolderOpen, Inbox, LogOut, Search, Settings, Sparkles } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import type { Session } from "../api";
import { Mark, TeamLogo } from "../components/TeamLogo";
import { DefaultPasswordBanner } from "../settings/Account";
import { held, shortcut } from "./keys";
import { ModelChip } from "./ModelChip";
import { Palette, type Place } from "./Palette";

interface Props {
  session: Session;
  route: string;
  onSignOut: () => void;
  children: ReactNode;
}

const ROLES: Record<string, string> = { admin: "Administrator", reviewer: "Reviewer", none: "Read only" };

function placesFor(role: string): Place[] {
  const icon = { size: 17, "aria-hidden": true } as const;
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
  useEffect(() => {
    const press = (event: KeyboardEvent) => {
      if (!held(event)) return;
      const place = places.find((p) => p.key === event.key);
      if (event.key.toLowerCase() === "k") setSearching(true);
      else if (place) window.location.hash = "#" + place.path;
      else return;
      event.preventDefault();
    };
    window.addEventListener("keydown", press);
    return () => window.removeEventListener("keydown", press);
  }, [places]);
  return (
    <div className="app">
      <a className="skip" href="#main" onClick={(event) => {
        event.preventDefault();
        document.getElementById("main")?.focus();
      }}>
        Skip to content
      </a>
      <header className="rail">
        <div className="rail-top" data-drag>
          <a className="brand" href="#/" aria-label="Tracer home">
            <Mark size={22} />
            <span>Tracer</span>
          </a>
        </div>
        <button type="button" className="find" aria-label="Search" onClick={() => setSearching(true)}>
          <Search size={16} aria-hidden="true" />
          <span>Search</span>
          <kbd aria-hidden="true">{shortcut("K")}</kbd>
        </button>
        <nav aria-label="Main">
          {places.map((place) => (
            <a key={place.path} href={"#" + place.path} aria-label={place.label} aria-current={within(place.path, route) ? "page" : undefined}>
              {place.icon}
              <span>{place.label}</span>
            </a>
          ))}
        </nav>
        <div className="rail-foot">
          <ModelChip admin={admin} route={route} />
          <div className="who">
            <a href="#/account" aria-label={`Account settings for ${session.username}`}>
              <span className="initial" aria-hidden="true">{session.username.charAt(0)}</span>
              <span className="name">
                <span>{session.username}</span>
                <small>{ROLES[session.role] ?? session.role}</small>
              </span>
            </a>
            <button type="button" className="icon-btn" onClick={onSignOut} aria-label="Sign out" title="Sign out">
              <LogOut size={16} aria-hidden="true" />
            </button>
          </div>
          <div className="team">
            <TeamLogo height={26} />
          </div>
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
