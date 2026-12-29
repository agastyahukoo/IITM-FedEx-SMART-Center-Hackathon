import { describe, expect, it } from "vitest";
import type { IncidentPage, Pack, Session, TraceEvent } from "../../ui/src/api";
import { library } from "./library";
import { replay, textOf, type Refusal } from "./transport";

async function get<T>(path: string): Promise<T> {
  const response = await replay(library)(`/api/v1${path}`);
  expect(response.status).toBe(200);
  return (await response.json()) as T;
}

describe("the offline replay", () => {
  it("signs in a reader who can neither run nor review", async () => {
    expect((await get<Session>("/auth/me")).role).toBe("none");
  });

  it("lists every recorded case and filters by search", async () => {
    const page = await get<IncidentPage>("/incidents/page?view=all");
    expect(page.items.map((r) => r.incident_id)).toEqual(library.map((c) => c.pack.identity.incident_id));
    const found = await get<IncidentPage>("/incidents/page?view=all&search=freight%20conflict");
    expect(found.items).toHaveLength(1);
  });

  it("shows the recorded outcome of each case and puts the two renames together", async () => {
    const { items, pending_count, recorded } = await get<IncidentPage>("/incidents/page?view=all");
    expect([pending_count, recorded]).toEqual([0, true]);
    for (const [n, { pack }] of library.entries())
      expect(items[n]!.recorded!.outcome).toBe(pack.recommendation.status === "proposed_not_applied" ? "proposed" : "withheld");
    expect(items.slice(0, 2).map((r) => r.recorded!.outcome)).toEqual(["proposed", "withheld"]);
    expect(items[1]!.recorded!.note).toContain("including freight");
  });

  it("returns each package and each trace in full and unchanged", async () => {
    for (const { pack, events } of library) {
      const { incident_id: incident, revision, run_id: run } = pack.identity;
      expect(await get<Pack>(`/incidents/${incident}/packages/${revision}`)).toEqual(pack);
      const read: TraceEvent[] = [];
      for (;;) {
        const next = await get<TraceEvent[]>(`/runs/${run}/events?after_seq=${read.at(-1)?.seq ?? 0}`);
        read.push(...next);
        if (next.length < 500) break;
      }
      expect(read).toEqual(events);
    }
  });

  it.each(["POST", "PUT", "PATCH", "DELETE"])("refuses %s and records the attempt", async (method) => {
    const refused: Refusal[] = [];
    const { incident_id: incident, revision } = library[0]!.pack.identity;
    const path = `/incidents/${incident}/packages/${revision}/review`;
    const response = await replay(library, refused)(`/api/v1${path}`, { method, body: "{}" });
    expect(response.status).toBe(403);
    expect(refused).toEqual([{ method, path }]);
  });

  it.each(["https://example.com/", "http://127.0.0.1:8000/api/v1/auth/me", "//example.com/x", "file:///etc/hosts"])(
    "never reaches %s",
    async (address) => {
      const refused: Refusal[] = [];
      await expect(replay(library, refused)(address)).rejects.toThrow("no network request");
      expect(refused).toHaveLength(1);
    },
  );

  it("shows only files that belong to a recorded case", () => {
    const { incident_id: incident, revision, run_id: run } = library[0]!.pack.identity;
    expect(textOf(library, `/api/v1/incidents/${incident}/packages/${revision}`)?.text).toBe(library[0]!.files.json);
    expect(textOf(library, `/api/v1/runs/${run}/trace`)?.text).toBe(library[0]!.files.trace);
    expect(textOf(library, "/api/v1/runs/other/trace")).toBeNull();
  });
});
