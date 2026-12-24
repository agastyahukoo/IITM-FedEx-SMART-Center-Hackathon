# Local evaluation

These historical results cover synthetic cases with the model disabled. The same team built the cases and the agent. The second runs measure regression performance after fixes.

## Evidence folders

| Suite, in the order written | First run, every field right | After fixing what it found |
|---|---:|---:|
| **1.** 32 incidents in Tracer's bundle format, all nine classes, novel causes and traps (`eval/blind`) | **14 of 32** | 32 of 32 |
| **2.** 20 raw evidence folders in 20 layouts (`eval/blind2`) | **17 of 20** | 20 of 20 |
| **3.** 12 folders of tool exports: git, Kubernetes, dbt, Airflow, audit logs (`eval/blind3`) | **2 of 12** | 12 of 12 |
| **4.** 12 folders as a team would hand them over: reports, spreadsheets, notes (`eval/blind4`) | **4 of 12** | 12 of 12 |
| **5.** 12 folders with nested events, pull requests, measurement series, status pages (`eval/blind5`) | **4 of 12** | 12 of 12 |
| **6.** 12 folders of synthetic exports (`eval/blind6`) | **5 of 12** | 12 of 12, one status key corrected |
| **7.** 12 more of the same kit, other failures (`eval/blind7`) | **7 of 12** | 12 of 12, one location key widened |

## Parcel platform

The lab injected 35 faults and ran three healthy controls. Tracer received no direct alert.

| Measure | First run, agent unchanged | After fixes, new seeds |
|---|---:|---:|
| Noticed, or rightly stayed silent | **38 of 38** | 38 of 38 |
| One incident for one break | **34 of 35** | 35 of 35 |
| First failing component | **32 of 35** | 35 of 35 |
| Failure class (first run 35, later 34 scored) | **24 of 35** | 34 of 34 |
| Cause | **23 of 35** | 35 of 35 |
| No wrong cause stated as supported | **35 of 35** | 35 of 35 |

The later run used new seeds. One service outage changed category from `gcp_service` to `api_dependency`. Four cases intentionally omitted evidence. Recorded results are in [eval/lab_results](../eval/lab_results).
