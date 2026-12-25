import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from tracer.domain.reasoning import ResponseType
from tracer.gateway.catalog import CAPABILITIES
from tracer.playbooks.schema import Playbook
from tracer.worker.analysis.eligibility import REQUIRED_FIELDS, SAFETY_CONDITIONS
from tracer.worker.analysis.facts import FACTS

MAX_PLAYBOOK_BYTES = 64 * 1024


class PlaybookError(Exception):
    pass


@dataclass(frozen=True)
class LoadedPlaybook:
    playbook: Playbook
    sha256: str


class PlaybookRegistry:
    def __init__(self, playbooks: dict[str, LoadedPlaybook]) -> None:
        self.playbooks = playbooks

    @classmethod
    def load(cls, directory: Path) -> "PlaybookRegistry":
        loaded: dict[str, LoadedPlaybook] = {}
        for path in sorted(directory.glob("*.yaml")):
            if path.name.startswith("_"):
                continue
            raw = path.read_bytes()
            if len(raw) > MAX_PLAYBOOK_BYTES:
                raise PlaybookError(f"{path.name}: larger than {MAX_PLAYBOOK_BYTES} bytes")
            try:
                playbook = Playbook.model_validate(yaml.safe_load(raw))
            except (yaml.YAMLError, ValidationError) as error:
                raise PlaybookError(f"{path.name}: {error}") from error
            cls.check_references(path.name, playbook)
            if playbook.id in loaded:
                raise PlaybookError(f"{path.name}: duplicate playbook id {playbook.id}")
            loaded[playbook.id] = LoadedPlaybook(playbook, hashlib.sha256(raw).hexdigest())
        if "generic" not in loaded:
            raise PlaybookError("generic.yaml is required")
        return cls(loaded)

    @staticmethod
    def check_references(name: str, playbook: Playbook) -> None:
        unknown_facts = playbook.all_fact_ids() - set(FACTS)
        if unknown_facts:
            raise PlaybookError(f"{name}: unknown observations {sorted(unknown_facts)}")
        checks = list(playbook.fallback_checks)
        for mechanism in playbook.mechanisms:
            checks += mechanism.confirming_checks + mechanism.disconfirming_checks
        for check in checks:
            if check.capability not in CAPABILITIES:
                raise PlaybookError(f"{name}: capability {check.capability!r} is not in the catalogue")
            if check.capability not in playbook.allowed_capabilities:
                raise PlaybookError(
                    f"{name}: capability {check.capability!r} is not listed in allowed_capabilities"
                )
        for capability in playbook.allowed_capabilities:
            if capability not in CAPABILITIES:
                raise PlaybookError(f"{name}: allowed capability {capability!r} is not in the catalogue")

        policy = playbook.proposal
        for kind, listed, known in (
            ("response types", policy.allowed_response_types, {r.value for r in ResponseType}),
            ("required fields", policy.required_fields, REQUIRED_FIELDS),
            ("safety conditions", policy.safety_conditions, SAFETY_CONDITIONS.keys()),
        ):
            if unknown := sorted(set(listed) - set(known)):
                raise PlaybookError(f"{name}: unknown {kind} {unknown}")

    def policy_for(self, source: str | None) -> Playbook:
        """The playbook whose proposal rules apply to a hypothesis. A cause without one gets the generic rules."""
        found = self.playbooks.get((source or "").removeprefix("playbook:"))
        return (found or self.playbooks["generic"]).playbook

    def versions(self) -> dict[str, str]:
        return {pid: p.playbook.version for pid, p in sorted(self.playbooks.items())}

    def hashes(self) -> dict[str, str]:
        return {pid: p.sha256 for pid, p in sorted(self.playbooks.items())}

    def every(self) -> list[Playbook]:
        return [p.playbook for p in self.playbooks.values()]

    def route(self, tags: set[str]) -> list[Playbook]:
        active = [
            p.playbook
            for p in self.playbooks.values()
            if p.playbook.id != "generic" and tags & set(p.playbook.routing)
        ]
        generic = self.playbooks["generic"].playbook
        return [generic, *sorted(active, key=lambda p: p.id)]

    def get(self, playbook_id: str) -> Playbook:
        return self.playbooks[playbook_id].playbook
