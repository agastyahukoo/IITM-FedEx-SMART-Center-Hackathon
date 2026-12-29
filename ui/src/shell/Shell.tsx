import { FolderOpen, Inbox, LogOut, Package, Settings } from "lucide-react";
import type { ReactNode } from "react";
import type { Session } from "../api";
import { Mark, TeamLogo } from "../components/TeamLogo";
import { DefaultPasswordBanner } from "../settings/Account";
import { ModelChip } from "./ModelChip";

interface Props {
  session: Session;
  route: string;
  onSignOut: () => void;
  children: ReactNode;
}

const ROLES: Record<string, string> = { admin: "Administrator", reviewer: "Reviewer", none: "Read only" };

export function Shell({ session, route, onSignOut, children }: Props) {
  const admin = session.role === "admin";
  const here = (match: boolean) => (match ? ("page" as const) : undefined);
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
            <Mark size={24} />
            <span>Tracer</span>
          </a>
        </div>
        <nav aria-label="Main">
          <a href="#/" aria-label="Incidents" aria-current={here(route === "/" || route.startsWith("/incidents"))}>
            <Inbox size={17} aria-hidden="true" />
            <span>Incidents</span>
          </a>
          {session.role !== "none" && (
            <a href="#/cases" aria-label="Recorded cases" aria-current={here(route === "/cases")}>
              <FolderOpen size={17} aria-hidden="true" />
              <span>Recorded cases</span>
            </a>
          )}
          {admin && (
            <a href="#/models" aria-label="Models" aria-current={here(route === "/models")}>
              <Package size={17} aria-hidden="true" />
              <span>Models</span>
            </a>
          )}
          <a href="#/account" aria-label="Settings" aria-current={here(route.startsWith("/account"))}>
            <Settings size={17} aria-hidden="true" />
            <span>Settings</span>
          </a>
        </nav>
        <div className="team">
          <TeamLogo height={60} />
        </div>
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
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        <DefaultPasswordBanner session={session} />
        {children}
      </main>
    </div>
  );
}
