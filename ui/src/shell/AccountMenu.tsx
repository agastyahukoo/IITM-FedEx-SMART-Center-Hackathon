import * as Menu from "@radix-ui/react-dropdown-menu";
import { ChevronsUpDown, FolderInput, FolderOpen, LogOut, Power, UserRound, Wrench, Zap } from "lucide-react";
import type { Session } from "../api";
import { ask, inOwnWindow } from "../window/host";
import { onMac } from "./keys";

const ROLES: Record<string, string> = { admin: "Administrator", reviewer: "Reviewer", none: "Read only" };

const WINDOW = [
  [
    { action: "import", label: "Add a folder of exports…", icon: FolderInput },
    { action: "data", label: "Open the data folder", icon: FolderOpen },
  ],
  [
    { action: "break", label: "Break the demo parcel hub", icon: Zap },
    { action: "repair", label: "Repair the demo parcel hub", icon: Wrench },
  ],
] as const;

/** Who is signed in and, in Tracer's own window, what a Mac keeps in the menu bar at the top of the screen. */
export function AccountMenu({ session, onSignOut }: { session: Session; onSignOut: () => void }) {
  const own = inOwnWindow() && !onMac;
  const icon = { size: 15, "aria-hidden": true } as const;
  return (
    <Menu.Root modal={false}>
      <Menu.Trigger className="who" aria-label={`Account menu for ${session.username}`}>
        <span className="initial" aria-hidden="true">{session.username.charAt(0)}</span>
        <span className="name">
          <span>{session.username}</span>
          <small>{ROLES[session.role] ?? session.role}</small>
        </span>
        <ChevronsUpDown {...icon} />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Content className="menu" side="top" align="start" sideOffset={6}>
          <Menu.Item asChild>
            <a href="#/account">
              <UserRound {...icon} />
              Account settings
            </a>
          </Menu.Item>
          {own &&
            WINDOW.map((group) => (
              <Menu.Group key={group[0].action}>
                <Menu.Separator />
                {group.map(({ action, label, icon: Icon }) => (
                  <Menu.Item key={action} onSelect={() => ask(action)}>
                    <Icon {...icon} />
                    {label}
                  </Menu.Item>
                ))}
              </Menu.Group>
            ))}
          <Menu.Separator />
          <Menu.Item onSelect={onSignOut}>
            <LogOut {...icon} />
            Sign out
          </Menu.Item>
          {own && (
            <Menu.Item onSelect={() => ask("close")}>
              <Power {...icon} />
              Quit Tracer
            </Menu.Item>
          )}
        </Menu.Content>
      </Menu.Portal>
    </Menu.Root>
  );
}
