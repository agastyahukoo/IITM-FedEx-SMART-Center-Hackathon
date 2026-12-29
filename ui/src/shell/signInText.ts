import { ApiError } from "../api";

const REASONS: Record<string, string> = {
  wait: "Too many sign-in attempts. Wait a few minutes, then try again.",
  expired: "That sign-in took too long or was already used. Start again.",
  refused: "Your identity provider did not confirm this sign-in. Try again or ask your administrator.",
  unavailable: "Your identity provider could not be reached. Try again shortly.",
  unknown: "Your identity was confirmed, but it has no Tracer account. Ask your administrator for access.",
  disabled: "This Tracer account is disabled. Ask your administrator to restore it.",
};

export function signInReason(route: string): string | undefined {
  const reason = /^\/sign-in\/([a-z]+)$/.exec(route)?.[1];
  return reason ? (Object.hasOwn(REASONS, reason) ? REASONS[reason] : REASONS["refused"]) : undefined;
}

export function signInProblem(error: unknown): string {
  if (error instanceof ApiError && error.status === 429) {
    return "Too many failed attempts. Wait a few minutes, then try again.";
  }
  if (error instanceof ApiError && error.status === 403) {
    return "Password sign-in is not available for this account. Use single sign-on.";
  }
  return "That username and password did not match.";
}

export function startAddress(hash: string): string {
  const incident = /^#\/incidents\/([\w-]{1,64})$/.exec(hash)?.[1];
  return "/api/v1/auth/sso/start" + (incident ? "?incident=" + incident : "");
}
