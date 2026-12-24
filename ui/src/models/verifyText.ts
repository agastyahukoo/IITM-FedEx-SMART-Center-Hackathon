import type { Check, VerificationResult } from "./types";

export const EXPECTED_CHECKS = [
  { check_id: "responds", label: "Responds to a prompt" },
  { check_id: "structured", label: "Returns valid structured output" },
  { check_id: "digest", label: "Exact version is recorded" },
];

const PLAIN_FAILURE: Record<string, string> = {
  installed: "The model is not on this machine yet.",
  responds: "The model did not answer. It may still be loading, or it may not fit in this machine's memory.",
  structured:
    "The model answered, but not in the strict format Tracer needs. Pick a larger model or a different family.",
  digest: "Tracer could not record exactly which version this is, so it cannot be used for audited runs.",
};

export function plainFailure(result: VerificationResult): string {
  const failed = result.checks.find((check) => !check.passed);
  return failed ? (PLAIN_FAILURE[failed.check_id] ?? failed.detail) : "";
}

export function checkRows(result: VerificationResult | undefined): Check[] {
  if (!result) return [];
  const seen = new Set(result.checks.map((check) => check.check_id));
  const skipped = EXPECTED_CHECKS.filter((check) => !seen.has(check.check_id)).map((check) => ({
    ...check,
    passed: false,
    detail: "Not run because an earlier check failed.",
  }));
  return [...result.checks, ...skipped];
}
