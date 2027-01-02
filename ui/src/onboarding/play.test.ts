import { expect, test } from "vitest";
import type { Session } from "../api";
import { play } from "./play";

const session = { username: "ada" } as unknown as Session;

test("the demo never sends a change to the server, except for the sample incident", async () => {
  let time = 1000;
  const sent: string[] = [];
  const answer = play(session, () => time);
  const ask = (method: string, path: string, body?: unknown, given: unknown = {}) =>
    answer(method, path, body, () => {
      sent.push(`${method} ${path}`);
      return Promise.resolve(given);
    }) as Promise<Record<string, unknown>>;

  for (const [method, path, body] of [
    ["POST", "/setup/account", { username: "x", password: "y" }],
    ["PUT", "/setup/state", { step: 2, model_name: "m" }],
    ["POST", "/models/active", { name: "m" }],
    ["PUT", "/models/connections/openai", { allowed: true }],
    ["PUT", "/models/connections/openai/key", { key: "secret-1234" }],
    ["DELETE", "/models/connections/openai/key", undefined],
    ["POST", "/models/servers", { address: "http://x" }],
    ["DELETE", "/models/installed?name=m", undefined],
    ["POST", "/setup/reviewer", {}],
    ["POST", "/setup/complete", {}],
    ["POST", "/some/later/route", {}],
  ] as const)
    await ask(method, path, body);
  expect(sent).toEqual([]);
  await ask("POST", "/bundles/abc/runs");
  expect(sent).toEqual(["POST /bundles/abc/runs"]);

  const job = await ask("POST", "/models/downloads", { name: "m" });
  expect(job.state).toBe("downloading");
  time += 60000;
  expect(await ask("GET", "/models/downloads")).toMatchObject([{ name: "m", state: "complete" }]);
  const tried = await ask("POST", "/models/verifications", { name: "m" });
  expect(tried.state).toBe("running");
  time += 60000;
  expect(await ask("GET", `/models/verifications/${String(tried.verification_id)}`)).toMatchObject({ state: "done", result: { passed: true, tokens_per_second: null } });
});
