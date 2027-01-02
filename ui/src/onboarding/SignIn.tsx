import type { Session } from "../api";
import { Notice } from "../components/Notice";
import { SignInForm } from "../shell/SignInForm";

interface Props {
  offline: boolean;
  notice?: string;
  onSession: (session: Session) => void;
}

export function SignIn({ offline, notice, onSession }: Props) {
  return (
    <SignInForm
      title="Sign in to set up Tracer"
      text="Use the administrator account."
      notice={notice && <Notice kind="info" title="Sign-in did not finish">{notice}</Notice>}
      onDone={onSession}
    >
      {offline && <Notice kind="offline" title="Offline mode">Downloads are off, so only models already on this machine can be used.</Notice>}
    </SignInForm>
  );
}
