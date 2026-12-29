import type { Session } from "../api";
import { SignInForm } from "./SignInForm";

export function Login({ onDone, notice }: { onDone: (session: Session) => void; notice?: string }) {
  return (
    <SignInForm
      title="Sign in"
      text="Investigate incidents and review recommendations."
      notice={
        notice && (
          <p className="callout plain" role="status">
            {notice}
          </p>
        )
      }
      onDone={onDone}
    />
  );
}
