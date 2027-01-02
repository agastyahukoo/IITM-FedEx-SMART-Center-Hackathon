# Running Tracer in an organisation

These pages are for the people who install, connect and operate Tracer. The [guide](../GUIDE.md) covers the local demo and the review page, and the [design](../DESIGN.md) covers how an investigation works.

| Page | Read it to |
| --- | --- |
| [Deployment](deployment.md) | install the production profile, size it and upgrade it |
| [Access](access.md) | connect single sign-on and account provisioning, and assign projects |
| [Sources and alerts](sources.md) | connect read-only sources and signed alert channels |
| [Security](security.md) | rotate secrets, check outbound destinations and scan a release |
| [Records and recovery](records.md) | set retention and legal holds, back up, restore and roll back |
| [Operations](operations.md) | monitor the service, read the benchmark and handle an incident |
| [Pilot](pilot.md) | measure Tracer with a customer on blinded incidents |

## What Tracer will not do

Tracer reads evidence and writes only to its own database and snapshot folder. It never applies a change, even after a reviewer approves one. No setting turns that on. The only thing it sends is a [note that a report is ready](sources.md#send-notifications), to the channels an administrator adds.

## What has been observed, and what has not

| Subject | Status |
| --- | --- |
| Clean install, sign-in through OpenID Connect, evidence drill-down, all three decisions, backup, restore into an empty deployment | Observed on real containers on one host, rules only, with a stand-in identity provider |
| Upgrade from the previous release and rollback to it | Observed on one PostgreSQL server with two stored reports |
| Load, crash and outage behaviour | Measured on one 4-core machine with synthetic incidents |
| The AI model | Six incidents on a CPU, outside the production containers. Behind the production TLS front one request was answered, and requests to download, create or delete a model were refused |
| Source connectors and alert channels | Tested against recorded and simulated responses only. **None has read a real provider account** |
| A real identity provider | Not tested |
| Several copies of the API and worker on one database | Tested on one machine. [What is still single](deployment.md#high-availability) is listed |
| Several hosts, Kubernetes | Not tried |
| Notifications to Slack, Teams and webhooks | Tested against stand-ins only |
| Model servers | llama.cpp with a real model on a processor. vLLM against a stand-in only |
| A customer pilot | Not run. There are no customer results |
| External penetration test or certification | Not done |

`make rehearse-production` and `make upgrade-check` repeat the first two rows. Treat a provider as verified only after the [sandbox smoke test](sources.md#check-a-source-before-relying-on-it) passes with its owner's permission.
