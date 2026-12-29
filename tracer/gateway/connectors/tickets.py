from datetime import datetime, timedelta
from typing import Annotated
from urllib.parse import quote

from pydantic import Field

from tracer.common.readings import timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of
from tracer.gateway.connectors.client import Operation, Reply

ServiceId = Annotated[str, Field(pattern=r"^[A-Z0-9]{5,20}$")]
ProjectKey = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{1,30}$")]
Label = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.\- ]+$", max_length=100)]
SysId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
PAGE = 100
CONTEXT = ("past_incident", "reference")

PD_INCIDENTS = Operation("PagerDuty incidents", "/incidents")
JIRA_SEARCH = Operation("Jira search", "/rest/api/3/search/jql")
SN_INCIDENTS = Operation("ServiceNow incidents", "/api/now/table/incident")
SN_CHANGES = Operation("ServiceNow changes", "/api/now/table/change_request")
SN_KNOWLEDGE = Operation("ServiceNow knowledge", "/api/now/table/kb_knowledge")


class History(Resources):
    history_days: int = Field(default=170, ge=1, le=730)


class PagerDutyResources(History):
    services: list[ServiceId] = Field(min_length=1, max_length=50)
    history_days: int = Field(default=170, ge=1, le=179)


class JiraResources(History):
    projects: list[ProjectKey] = Field(min_length=1, max_length=20)
    incident_types: list[Label] = Field(default=["Incident"], min_length=1, max_length=20)
    change_types: list[Label] = Field(default_factory=list, max_length=20)
    runbook_label: str = Field(default="", pattern=r"^[A-Za-z0-9_.\-]*$", max_length=100)


class ServiceNowResources(History):
    groups: list[SysId] = Field(min_length=1, max_length=50)
    changes: bool = True
    knowledge_bases: list[SysId] = Field(default_factory=list, max_length=20)


class TicketConnector(Connector):
    @property
    def since(self) -> datetime:
        return self.window.end - timedelta(days=self.asked.history_days)

    def past(self, mark: str, closed: str, summary: str, about: str, place: Place, reply: Reply) -> None:
        row = {"incident_id": mark, "closed_at": closed, "summary": summary, "operation": about or None}
        self.add("past_incident", row, place, reply)

    def refer(
        self,
        kind: str,
        mark: str,
        title: str,
        component: str,
        status: str,
        at: str | None,
        place: Place,
        reply: Reply,
    ) -> None:
        row = {
            "reference_id": mark,
            "kind": kind,
            "title": title,
            "component": component or None,
            "status": status or None,
            "updated_at": at,
        }
        self.add("reference", row, place, reply)


class PagerDuty(TicketConnector):
    provider = "pagerduty"
    versions = ("v2",)
    resources = PagerDutyResources

    def parts(self) -> list[Part]:
        return [Part("incident history", CONTEXT, self.incidents)]

    def incidents(self) -> None:
        def following(reply: Reply, current: Row) -> Row | None:
            if not (isinstance(reply.data, dict) and reply.data.get("more")):
                return None
            return {"offset": int(current["offset"]) + int(current["limit"])}

        params = {
            "since": iso(self.since),
            "until": iso(self.window.end),
            "service_ids[]": list(self.asked.services),
            "sort_by": "created_at:desc",
            "time_zone": "UTC",
            "limit": PAGE,
            "offset": 0,
        }
        for reply in self.client.pages(PD_INCIDENTS, following, params=params):
            for row in items_of(reply.data, "incidents", PD_INCIDENTS):
                service = row.get("service") or {}
                if service.get("id") not in self.asked.services:
                    continue
                mark = str(row["id"])
                url = self.link(f"/incidents/{quote(mark)}") if self.source.web_url else ""
                name = str(service.get("summary") or service["id"])
                place = Place("incidents", name, mark, url)
                title = str(row.get("title") or row.get("summary") or "")
                closed = timestamp(row.get("resolved_at") or row.get("last_status_change_at"))
                if row.get("status") == "resolved" and closed and closed <= iso(self.window.end):
                    self.past(mark, closed, title, name, place, reply)
                else:
                    opened = timestamp(row.get("created_at"))
                    self.refer("open_incident", mark, title, name, "open at the alert", opened, place, reply)


class Jira(TicketConnector):
    provider = "jira"
    versions = ("3",)
    resources = JiraResources

    def parts(self) -> list[Part]:
        return [Part("related issues", CONTEXT, self.issues)]

    def issues(self) -> None:
        asked = self.asked
        kinds = [*asked.incident_types, *asked.change_types]
        wanted = f"issuetype in ({', '.join(f'"{k}"' for k in kinds)})"
        since = f'updated >= "{self.since.strftime("%Y-%m-%d %H:%M")}"'
        self.attempt("incidents and changes", self.search, f"{wanted} AND {since}")
        if asked.runbook_label:
            self.attempt("runbooks", self.search, f'labels = "{asked.runbook_label}"')

    def search(self, clause: str) -> None:
        def following(reply: Reply, _: Row) -> Row | None:
            token = reply.data.get("nextPageToken") if isinstance(reply.data, dict) else None
            return {"nextPageToken": str(token)} if token and not reply.data.get("isLast") else None

        projects = ", ".join(f'"{p}"' for p in self.asked.projects)
        params = {
            "jql": f"project in ({projects}) AND {clause} ORDER BY updated DESC",
            "fields": "summary,status,issuetype,labels,components,created,updated,resolutiondate,project",
            "maxResults": PAGE,
        }
        for reply in self.client.pages(JIRA_SEARCH, following, params=params):
            for row in items_of(reply.data, "issues", JIRA_SEARCH):
                self.issue(row, reply)

    def issue(self, row: Row, reply: Reply) -> None:
        mark, told = str(row["key"]), row.get("fields") or {}
        if mark.rsplit("-", 1)[0] not in self.asked.projects:
            return
        kind = str((told.get("issuetype") or {}).get("name") or "")
        component = ", ".join(str(c["name"]) for c in told.get("components") or [])
        status = str((told.get("status") or {}).get("name") or "")
        title = str(told.get("summary") or "")
        closed, updated = timestamp(told.get("resolutiondate")), timestamp(told.get("updated"))
        place = Place("search", mark.rsplit("-", 1)[0], mark, self.link(f"/browse/{quote(mark)}"))
        if self.asked.runbook_label and self.asked.runbook_label in (told.get("labels") or []):
            self.refer("runbook", mark, title, component, status, updated, place, reply)
        elif kind in self.asked.change_types:
            self.refer("change_ticket", mark, title, component, status, closed or updated, place, reply)
        elif closed and closed <= iso(self.window.end):
            self.past(mark, closed, title, component, place, reply)
        else:
            opened = timestamp(told.get("created"))
            self.refer("open_incident", mark, title, component, "open at the alert", opened, place, reply)


class ServiceNow(TicketConnector):
    provider = "servicenow"
    versions = ("v1",)
    resources = ServiceNowResources

    def parts(self) -> list[Part]:
        return [Part("related tickets", CONTEXT, self.tickets)]

    def tickets(self) -> None:
        since = self.since.strftime("%Y-%m-%d %H:%M:%S")
        group = f"assignment_groupIN{','.join(self.asked.groups)}"
        order = "ORDERBYDESCsys_updated_on"
        fields = "sys_id,number,short_description,state,assignment_group,sys_updated_on"
        self.attempt(
            "incidents",
            self.table,
            SN_INCIDENTS,
            f"{group}^sys_updated_on>={since}^{order}",
            f"{fields},opened_at,resolved_at,cmdb_ci.name",
        )
        if self.asked.changes:
            self.attempt(
                "changes",
                self.table,
                SN_CHANGES,
                f"{group}^work_end>={since}^{order}",
                f"{fields},work_start,work_end,cmdb_ci.name",
            )
        if self.asked.knowledge_bases:
            bases = ",".join(self.asked.knowledge_bases)
            self.attempt(
                "runbooks",
                self.table,
                SN_KNOWLEDGE,
                f"kb_knowledge_baseIN{bases}^workflow_state=published^{order}",
                "sys_id,number,short_description,workflow_state,kb_knowledge_base,sys_updated_on",
            )

    def table(self, operation: Operation, query: str, fields: str) -> None:
        def following(reply: Reply, current: Row) -> Row | None:
            full = len(items_of(reply.data, "result", operation)) >= int(current["sysparm_limit"])
            reached = int(current["sysparm_offset"]) + int(current["sysparm_limit"])
            return {"sysparm_offset": reached} if full else None

        params = {
            "sysparm_query": query,
            "sysparm_fields": fields,
            "sysparm_display_value": "false",
            "sysparm_exclude_reference_link": "true",
            "sysparm_limit": PAGE,
            "sysparm_offset": 0,
        }
        for reply in self.client.pages(operation, following, params=params):
            for row in items_of(reply.data, "result", operation):
                self.ticket(operation, row, reply)

    def ticket(self, operation: Operation, row: Row, reply: Reply) -> None:
        name = operation.path.rsplit("/", 1)[-1]
        scoped = self.asked.knowledge_bases if operation is SN_KNOWLEDGE else self.asked.groups
        holder = row.get("kb_knowledge_base" if operation is SN_KNOWLEDGE else "assignment_group")
        if holder not in scoped:
            return
        mark, about = str(row["number"]), str(row.get("cmdb_ci.name") or "")
        url = self.link(f"/nav_to.do?uri={name}.do%3Fsys_id%3D{quote(str(row['sys_id']))}")
        place = Place(name, name, mark, url)
        title = str(row.get("short_description") or "")
        updated = utc(row.get("sys_updated_on"))
        if operation is SN_KNOWLEDGE:
            self.refer("runbook", mark, title, "", "published", updated, place, reply)
        elif operation is SN_CHANGES:
            self.refer("change_ticket", mark, title, about, "", utc(row.get("work_end")), place, reply)
        elif (closed := utc(row.get("resolved_at"))) and closed <= iso(self.window.end):
            self.past(mark, closed, title, about, place, reply)
        else:
            opened = utc(row.get("opened_at"))
            self.refer("open_incident", mark, title, about, "open at the alert", opened, place, reply)


def utc(value: object) -> str | None:
    return timestamp(f"{value}+00:00") if isinstance(value, str) and value else None
