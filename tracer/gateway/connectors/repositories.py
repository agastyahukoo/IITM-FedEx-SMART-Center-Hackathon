from pathlib import PurePosixPath
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import Field, model_validator

from tracer.common.readings import timestamp
from tracer.common.timeutil import iso
from tracer.gateway.connectors.base import Connector, Part, Place, Resources, Row, items_of
from tracer.gateway.connectors.client import Operation, Reply
from tracer.gateway.connectors.faults import Malformed, SourceFault
from tracer.ingest.exports import file_changes, record_changes
from tracer.ingest.files import CODE_SUFFIXES, CONFIG_SUFFIXES
from tracer.ingest.formats import Collected

Repository = Annotated[
    str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]*(?:/[A-Za-z0-9][A-Za-z0-9_.\-]*)+$", max_length=300)
]
RefName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.\-/]*$", max_length=200)]
PAGE = 100
READABLE = CODE_SUFFIXES | CONFIG_SUFFIXES


def short_name(repository: str) -> str:
    return repository.rsplit("/", 1)[-1]


class RepositoryResources(Resources):
    repositories: list[Repository] = Field(min_length=1, max_length=50)
    environment: str = Field(default="", max_length=200)
    branch: RefName = "main"
    components: dict[Repository, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def distinct(self) -> "RepositoryResources":
        names = [short_name(r) for r in self.repositories]
        if len(names) != len(set(names)):
            raise ValueError("two repositories share a name")
        if set(self.components) - set(self.repositories):
            raise ValueError("a component names a repository that is not listed")
        return self


class RepositoryConnector(Connector):
    resources = RepositoryResources

    def parts(self) -> list[Part]:
        self.files: dict[tuple[str, str, str], bool] = {}
        self.compared_commits = 0
        self.deployed: set[str] = set()
        return [
            Part("deployments", ("deployment_event",), self.deployments),
            Part("commits", ("deployment_event",), self.commits),
        ]

    @property
    def names(self) -> dict[str, str]:
        return {short_name(r): r for r in self.asked.repositories}

    @property
    def environment(self) -> str:
        return str(self.asked.environment or self.source.environment)

    def deployments(self) -> None:
        for repository in self.asked.repositories:
            self.attempt(f"deployments of {repository}", self.deployments_of, repository)

    def commits(self) -> None:
        for repository in self.asked.repositories:
            self.attempt(f"commits of {repository}", self.commits_of, repository)

    def deployments_of(self, repository: str) -> None:
        raise NotImplementedError

    def commits_of(self, repository: str) -> None:
        raise NotImplementedError

    def difference(self, repository: str, base: str, head: str) -> list[tuple[str, Any]]:
        raise NotImplementedError

    def raw_file(self, repository: str, path: str, revision: str) -> tuple[Reply, str]:
        raise NotImplementedError

    def commit_url(self, repository: str, revision: str) -> str:
        raise NotImplementedError

    def released(self, repository: str, found: list[tuple[str, str, str, str, Reply]]) -> None:
        ordered = sorted(found, key=lambda f: f[1])
        for number, (mark, at, revision, url, reply) in enumerate(ordered):
            earlier = ordered[number - 1][2] if number else None
            if not self.window.holds(at):
                continue
            self.deployed.add(repository)
            self.attempt(
                f"deployment {mark} of {repository}",
                self.release,
                repository,
                Place("deployments", repository, mark, url, revision),
                at,
                earlier if earlier != revision else None,
                reply,
            )
        if found and repository not in self.deployed:
            self.note(f"{repository}: no deployment between {iso(self.window.start)} and the alert")

    def release(self, repository: str, place: Place, at: str, earlier: str | None, reply: Reply) -> None:
        files: list[str] = []
        patch: list[str] = []
        if earlier:
            what = f"changes in deployment {place.id} of {repository}"
            self.attempt(what, self.compared, repository, earlier, str(place.revision), patch, files)
        short, revision = short_name(repository), str(place.revision)
        summary = f"{repository} deployed at revision {revision[:12]}"

        def fill(into: Collected) -> None:
            into.deployments.append(
                {
                    "deploy_id": f"{short}-deploy-{place.id}",
                    "target": self.asked.components.get(repository),
                    "about": "\n".join([short, *files]),
                    "kind": "deployment",
                    "repo": short,
                    "revision": revision,
                    "previous_revision": earlier,
                    "deployed_at": at,
                    "files": files,
                    "summary": summary,
                }
            )
            self.settings(repository, patch, revision, earlier, at, summary, into)

        self.convert(place, reply, fill)

    def compared(self, repository: str, base: str, head: str, patch: list[str], files: list[str]) -> None:
        for name, text in self.difference(repository, base, head):
            files.append(name)
            if isinstance(text, str):
                patch.append(f"diff --git a/{name} b/{name}\n{text}")

    def settings(
        self,
        repository: str,
        patch: list[str],
        revision: str,
        earlier: str | None,
        at: str,
        summary: str,
        into: Collected,
    ) -> None:
        known = len(into.deployments)
        record_changes(
            file_changes("\n".join(patch)),
            sha=revision,
            parent=earlier,
            date=at,
            summary=summary,
            source=repository,
            into=into,
        )
        for row in into.deployments[known:]:
            row |= {"repo": short_name(repository), "previous_revision": earlier}

    def committed(
        self, repository: str, revision: str, parent: str | None, at: Any, message: str, reply: Reply
    ) -> None:
        when = timestamp(at)
        if when is None:
            self.note(f"{repository}: commit {revision[:12]} has no readable date and was left out")
            return
        files: list[str] = []
        patch: list[str] = []
        if self.compared_commits < self.source.limits.files:
            self.compared_commits += 1
            if parent:
                what = f"changes in commit {revision[:12]}"
                self.attempt(what, self.compared, repository, parent, revision, patch, files)
        else:
            self.note(f"the files of commits were read for the latest {self.source.limits.files} commits")
        short = short_name(repository)
        summary = " ".join(message.split())[:600]

        def fill(into: Collected) -> None:
            into.deployments.append(
                {
                    "deploy_id": f"commit-{revision[:12]}",
                    "target": self.asked.components.get(repository),
                    "about": "\n".join([*files, summary]),
                    "kind": "commit",
                    "repo": short,
                    "revision": revision,
                    "previous_revision": parent,
                    "deployed_at": when,
                    "files": files,
                    "summary": summary,
                }
            )
            if repository not in self.deployed:
                self.settings(repository, patch, revision, parent, when, summary, into)

        place = Place("commits", repository, revision, self.commit_url(repository, revision), revision)
        self.convert(place, reply, fill)

    def commit_note(self) -> None:
        self.note("commit times are not deployment times, and the authors of commits are not kept")

    def fetch(self, short: str, path: str, revision: str) -> bool:
        repository = self.names.get(short)
        wanted = (short, path, revision)
        if repository is None or wanted in self.files or PurePosixPath(path).suffix.lower() not in READABLE:
            return self.files.get(wanted, False)
        if ".." in PurePosixPath(path).parts or path.startswith("/"):
            return False
        if len(self.files) >= self.source.limits.files * 2:
            self.note(f"the limit of {self.source.limits.files * 2} file versions was reached")
            return False
        what = f"{path} at {revision[:12]}"
        try:
            self.files[wanted] = self.attempt(what, self.keep_file, repository, path, revision)
        except SourceFault as fault:
            self.note(f"{what}: {fault.reason}")
            self.files[wanted], self.closed = False, True
        return self.files[wanted]

    def keep_file(self, repository: str, path: str, revision: str) -> None:
        reply, url = self.raw_file(repository, path, revision)
        place = Place("file", repository, path, url, revision)
        self.add_file(short_name(repository), path, revision, place, reply)


class GitHub(RepositoryConnector):
    provider = "github"
    versions = ("2022-11-28",)

    DEPLOYMENTS = Operation("GitHub deployments", "/repos/{owner}/{repo}/deployments")
    STATUSES = Operation("GitHub deployment statuses", "/repos/{owner}/{repo}/deployments/{id}/statuses")
    COMMITS = Operation("GitHub commits", "/repos/{owner}/{repo}/commits")
    COMPARE = Operation("GitHub comparison", "/repos/{owner}/{repo}/compare/{base}...{head}")

    def place(self, repository: str) -> Row:
        owner, _, name = repository.partition("/")
        return {"owner": owner, "repo": name}

    @property
    def web(self) -> str:
        if self.source.web_url:
            return self.source.web_url
        if self.source.host == "api.github.com":
            return "https://github.com"
        return f"https://{self.source.host}"

    def commit_url(self, repository: str, revision: str) -> str:
        return f"{self.web}/{repository}/commit/{revision}"

    @staticmethod
    def next_page(reply: Reply, current: Row) -> Row | None:
        more = 'rel="next"' in reply.headers.get("link", "")
        return {"page": int(current.get("page", 1)) + 1} if more else None

    def deployments_of(self, repository: str) -> None:
        params = {"environment": self.environment, "per_page": PAGE}
        found: list[tuple[str, str, str, str, Reply]] = []
        never = 0
        try:
            for reply in self.client.pages(self.DEPLOYMENTS, self.next_page, self.place(repository), params):
                for row in items_of(reply.data, None, self.DEPLOYMENTS):
                    created = timestamp(row.get("created_at"))
                    if created is None or created > iso(self.window.end):
                        continue
                    at = self.succeeded(repository, row)
                    if at is None:
                        never += 1
                        continue
                    url = f"{self.web}/{repository}/deployments"
                    found.append((str(row["id"]), at, str(row["sha"]), url, reply))
                    if at < iso(self.window.start):
                        return
        finally:
            if never:
                self.note(f"{repository}: {never} deployments never reported success before the alert")
            self.released(repository, found)

    def succeeded(self, repository: str, row: Row) -> str | None:
        place = {**self.place(repository), "id": row["id"]}
        reply = self.client.read(self.STATUSES, place, {"per_page": PAGE})
        times = [
            at
            for s in items_of(reply.data, None, self.STATUSES)
            if s.get("state") == "success"
            and (at := timestamp(s.get("created_at")))
            and at <= iso(self.window.end)
        ]
        return min(times, default=None)

    def commits_of(self, repository: str) -> None:
        params = {
            "sha": self.asked.branch,
            "since": iso(self.window.start),
            "until": iso(self.window.end),
            "per_page": PAGE,
        }
        self.commit_note()
        for reply in self.client.pages(self.COMMITS, self.next_page, self.place(repository), params):
            for row in items_of(reply.data, None, self.COMMITS):
                told = row.get("commit") or {}
                parents = row.get("parents") or []
                self.committed(
                    repository,
                    str(row["sha"]),
                    str(parents[0]["sha"]) if parents else None,
                    (told.get("committer") or {}).get("date"),
                    str(told.get("message") or ""),
                    reply,
                )

    def difference(self, repository: str, base: str, head: str) -> list[tuple[str, Any]]:
        reply = self.client.read(
            self.COMPARE, {**self.place(repository), "base": base, "head": head}, {"per_page": PAGE}
        )
        rows = items_of(reply.data, "files", self.COMPARE)
        if len(rows) >= 300:
            self.note(f"{repository}: a comparison lists only its first 300 files")
        return [(str(r["filename"]), r.get("patch")) for r in rows]

    def raw_file(self, repository: str, path: str, revision: str) -> tuple[Reply, str]:
        steps = {f"p{n}": part for n, part in enumerate(path.split("/"))}
        inside = "/".join(f"{{{name}}}" for name in steps)
        call = Operation(
            "GitHub file",
            f"/repos/{{owner}}/{{repo}}/contents/{inside}",
            accept="application/vnd.github.raw+json",
        )
        reply = self.client.read(call, {**self.place(repository), **steps}, {"ref": revision})
        return reply, f"{self.web}/{repository}/blob/{revision}/{quote(path)}"


class GitLab(RepositoryConnector):
    provider = "gitlab"
    versions = ("v4",)

    DEPLOYMENTS = Operation("GitLab deployments", "/api/v4/projects/{project}/deployments")
    COMMITS = Operation("GitLab commits", "/api/v4/projects/{project}/repository/commits")
    COMPARE = Operation("GitLab comparison", "/api/v4/projects/{project}/repository/compare")
    FILE = Operation(
        "GitLab file", "/api/v4/projects/{project}/repository/files/{path}/raw", accept="text/plain, */*"
    )

    def commit_url(self, repository: str, revision: str) -> str:
        return self.link(f"/{repository}/-/commit/{revision}")

    @staticmethod
    def next_page(reply: Reply, _: Row) -> Row | None:
        following = reply.headers.get("x-next-page", "").strip()
        return {"page": int(following)} if following.isdigit() else None

    def deployments_of(self, repository: str) -> None:
        params = {
            "environment": self.environment,
            "status": "success",
            "order_by": "finished_at",
            "sort": "desc",
            "finished_before": iso(self.window.end),
            "per_page": PAGE,
        }
        found: list[tuple[str, str, str, str, Reply]] = []
        try:
            for reply in self.client.pages(self.DEPLOYMENTS, self.next_page, {"project": repository}, params):
                for row in items_of(reply.data, None, self.DEPLOYMENTS):
                    told = row.get("deployable") or {}
                    at = timestamp(row.get("finished_at") or told.get("finished_at"))
                    if at is None or row.get("status") != "success":
                        continue
                    mark = str(row.get("iid") or row["id"])
                    url = self.link(f"/{repository}/-/deployments/{mark}")
                    found.append((mark, at, str(row["sha"]), url, reply))
                    if at < iso(self.window.start):
                        return
        finally:
            self.released(repository, found)

    def commits_of(self, repository: str) -> None:
        params = {
            "ref_name": self.asked.branch,
            "since": iso(self.window.start),
            "until": iso(self.window.end),
            "per_page": PAGE,
        }
        self.commit_note()
        for reply in self.client.pages(self.COMMITS, self.next_page, {"project": repository}, params):
            for row in items_of(reply.data, None, self.COMMITS):
                parents = row.get("parent_ids") or []
                self.committed(
                    repository,
                    str(row["id"]),
                    str(parents[0]) if parents else None,
                    row.get("committed_date") or row.get("created_at"),
                    str(row.get("message") or row.get("title") or ""),
                    reply,
                )

    def difference(self, repository: str, base: str, head: str) -> list[tuple[str, Any]]:
        params = {"from": base, "to": head}
        reply = self.client.read(self.COMPARE, {"project": repository}, params)
        if not isinstance(reply.data, dict):
            raise Malformed("GitLab comparison: the answer is not an object")
        if reply.data.get("compare_timeout"):
            self.note(f"{repository}: a comparison was cut short by GitLab")
        rows = items_of(reply.data, "diffs", self.COMPARE)
        return [(str(r.get("new_path") or r["old_path"]), r.get("diff")) for r in rows]

    def raw_file(self, repository: str, path: str, revision: str) -> tuple[Reply, str]:
        reply = self.client.read(self.FILE, {"project": repository, "path": path}, {"ref": revision})
        return reply, self.link(f"/{repository}/-/blob/{revision}/{quote(path)}")
