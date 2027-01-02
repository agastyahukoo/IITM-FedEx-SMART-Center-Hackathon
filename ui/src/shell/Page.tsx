import type { ReactNode } from "react";

interface Props {
  title: string;
  /** A way back, shown before the title. */
  back?: ReactNode;
  badge?: ReactNode;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
}

/** A page of the app: one row with its name and its buttons, and the content that scrolls under it. */
export function Page({ title, back, badge, actions, className, children }: Props) {
  return (
    <>
      <header className="top">
        {back}
        <h1>{title}</h1>
        {badge}
        {actions && <div className="top-actions">{actions}</div>}
      </header>
      <div className="scroll">
        <div className={className ? `page ${className}` : "page"}>{children}</div>
      </div>
    </>
  );
}
