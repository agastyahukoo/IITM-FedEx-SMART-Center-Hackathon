import time
from collections.abc import Callable
from dataclasses import dataclass, field

from tracer.common.settings import BudgetConfig
from tracer.domain.cases import BudgetState

ROLES = ("planner", "diagnostician", "adviser", "lead", "narrator")
ONLY_IF_TIME = {"lead"}
LATER_INPUT = 3000
LATER_OUTPUT = 500
LEAST_WAIT_S = 30.0


@dataclass
class BudgetManager:
    config: BudgetConfig
    started_monotonic: float
    wall_clock_s: float
    state: BudgetState = field(default_factory=BudgetState)
    clock: Callable[[], float] = time.monotonic
    model_seconds: float = 0.0
    limits_hit: list[str] = field(default_factory=list)
    repairs: int = 0
    thinking_tokens: int = 0
    source_calls_by_capability: dict[str, int] = field(default_factory=dict)
    inactive: set[str] = field(default_factory=set)
    cpu_started: float = field(default_factory=time.process_time)

    @classmethod
    def start(
        cls, config: BudgetConfig, remaining_s: float, clock: Callable[[], float] = time.monotonic
    ) -> "BudgetManager":
        return cls(config, clock(), remaining_s, clock=clock)

    def elapsed(self) -> float:
        return self.clock() - self.started_monotonic

    def remaining_s(self) -> float:
        return self.wall_clock_s - self.elapsed()

    def in_reserve(self) -> bool:
        return self.remaining_s() <= self.config.reserve_s

    def note(self, reason: str) -> None:
        if reason not in self.limits_hit:
            self.limits_hit.append(reason)

    def can_read(self) -> bool:
        if self.in_reserve():
            self.note("wall clock reserve reached: no new reads")
            return False
        if self.state.source_attempts_used >= self.config.source_attempts:
            self.note("source attempt budget exhausted")
            return False
        return True

    def estimate_tokens(self, text: str) -> int:
        return int(len(text) / 3.2) + 16

    def can_call_model(self, estimated_input: int, reserved_output: int) -> bool:
        if self.in_reserve():
            self.note("wall clock reserve reached: no new model calls")
            return False
        if self.state.model_calls_used >= self.config.model_calls:
            self.note("model call budget exhausted")
            return False
        if self.state.input_tokens_used + estimated_input > self.config.input_tokens:
            self.note("input token budget would be exceeded")
            return False
        if self.written() + reserved_output > self.config.output_tokens:
            self.note("output token budget would be exceeded")
            return False
        return True

    def record_read(self, capability: str, attempts: int, cache_hit: bool, denied: bool) -> None:
        if cache_hit:
            self.state.cache_hits += 1
            return
        if denied:
            self.state.denials += 1
            return
        self.state.source_attempts_used += attempts
        self.state.retries += max(0, attempts - 1)
        self.source_calls_by_capability[capability] = (
            self.source_calls_by_capability.get(capability, 0) + attempts
        )

    def spare_call(self, role: str, input_tokens: int, output_tokens: int) -> bool:
        later = self.after(role)
        calls = self.config.model_calls - self.state.model_calls_used
        share = self.config.input_tokens - self.state.input_tokens_used - input_tokens
        spoken = self.config.output_tokens - self.written() - output_tokens
        return (
            calls > len(later)
            and share >= LATER_INPUT * len(later)
            and spoken >= LATER_OUTPUT * len(later)
            and self.role_wait(role) >= LEAST_WAIT_S
        )

    def written(self) -> int:
        return self.state.output_tokens_used - self.thinking_tokens

    def after(self, role: str) -> list[str]:
        """The roles that still have a share coming. Leads are an extra, so nothing is held back for them."""
        rest = ROLES[ROLES.index(role) + 1 :]
        return [r for r in rest if r not in self.inactive and r not in ONLY_IF_TIME]

    def role_wait(self, role: str) -> float:
        role = role.removesuffix("_second")
        later = self.after(role) if role in ROLES else []
        kept = sum(self.config.role_wait_s.get(r, 0) for r in later)
        available = self.remaining_s() - self.config.reserve_s - kept
        return min(self.config.role_wait_s.get(role, available), available)

    def begin_model(self) -> None:
        self.state.model_calls_used += 1

    def record_failure(self, seconds: float, repair: bool) -> None:
        self.state.model_calls_failed += 1
        self.model_seconds += seconds
        if repair:
            self.repairs += 1

    def record_model(
        self,
        input_tokens: int | None,
        output_tokens: int | None,
        estimate: int,
        seconds: float,
        repair: bool,
        thinking: int = 0,
    ) -> None:
        self.thinking_tokens += min(thinking, output_tokens or 0)
        self.state.model_calls_completed += 1
        if input_tokens is None or output_tokens is None:
            self.state.token_counts_estimated += 1
        self.state.input_tokens_used += estimate if input_tokens is None else input_tokens
        self.state.output_tokens_used += output_tokens or 0
        self.model_seconds += seconds
        if repair:
            self.repairs += 1
