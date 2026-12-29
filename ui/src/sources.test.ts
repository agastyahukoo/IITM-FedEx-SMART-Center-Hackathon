import { expect, test } from "vitest";
import { raisedFrom, sourcePlace, sourceSummary } from "./sources";

const place = {
  connector: "airflow-prod",
  provider: "airflow",
  resource: "orders_daily/load",
  id: "run-1:1",
  observed_at: "2026-07-14T02:00:00Z",
};

test("a record from a connected source keeps its link", () => {
  const url = "https://airflow.example.com/dags/orders_daily";
  expect(sourcePlace({ file: "pipeline_runs.json", source: { ...place, url } })?.url).toBe(url);
});

test("only secure links are offered", () => {
  expect(sourcePlace({ source: { ...place, url: "javascript:alert(1)" } })?.url).toBeNull();
  expect(sourcePlace({ source: { ...place, url: "http://airflow.example.com" } })?.url).toBeNull();
});

test("a record from a file has no source link", () => {
  expect(sourcePlace({ file: "pipeline_runs.json", index: 1 })).toBeNull();
});

test("each source says how complete it is", () => {
  const source = {
    name: "airflow-prod",
    provider: "airflow",
    outcome: "denied",
    observed_at: place.observed_at,
    records: 0,
    requests: 1,
    retries: 0,
    newest_record_at: null,
    stale: false,
  };
  expect(sourceSummary([source, { ...source, name: "dbt", outcome: "ok", stale: true }])).toBe(
    "airflow-prod: access denied · dbt: read, out of date",
  );
  expect(sourceSummary(undefined)).toBe("");
});

test("an incident names the channel that raised it", () => {
  const link = "https://example.pagerduty.com/incidents/Q1";
  expect(raisedFrom([{ source: "webhook", link: null }, { source: "pagerduty", link }])).toEqual({
    name: "PagerDuty",
    link,
  });
  expect(raisedFrom([{ source: "slack", link: "javascript:alert(1)" }])?.link).toBeNull();
  expect(raisedFrom([{ source: "webhook", link }])).toBeNull();
});
