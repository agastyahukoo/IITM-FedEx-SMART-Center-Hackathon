import { isActive, type IncidentRow } from "../api";
import { pretty } from "../review/text";

const RECORDED = {
  proposed: { label: "Proposed", tone: "good" },
  withheld: { label: "Withheld", tone: "warn" },
  none: { label: "No change", tone: "" },
};

export function rowStatus(row: Pick<IncidentRow, "status" | "stage" | "review_status" | "review_subject" | "recorded">): { label: string; tone: string } {
  if (row.recorded) return RECORDED[row.recorded.outcome];
  if (isActive(row.status) || row.status === "running")
    return { label: row.status === "queued" ? "Queued" : row.stage ? `Investigating · ${row.stage}` : "Investigating", tone: "accent" };
  if (row.status === "failed") return { label: "Investigation failed", tone: "bad" };
  switch (row.review_status) {
    case "pending":
      return { label: "Awaiting review", tone: "warn" };
    case "approve":
      return { label: row.review_subject === "assessment" ? "Assessment accepted" : row.review_subject ? "Recommendation approved" : "Approved", tone: "good" };
    case "reject":
      return { label: "Rejected", tone: "" };
    case "request_more":
      return { label: "More evidence requested", tone: "" };
    default:
      return { label: pretty(row.status), tone: "" };
  }
}
