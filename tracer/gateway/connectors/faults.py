from tracer.domain.base import SourceOutcome


class SourceFault(Exception):
    outcome = SourceOutcome.unavailable
    ends_source = False

    def __init__(self, reason: str, passing: bool = False, wait_s: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.passing = passing
        self.wait_s = wait_s


class Denied(SourceFault):
    outcome = SourceOutcome.denied


class Refused(Denied):
    ends_source = True


class NotVisible(SourceFault):
    outcome = SourceOutcome.denied


class QuotaReached(SourceFault):
    ends_source = True


class Offline(SourceFault):
    ends_source = True


class Malformed(SourceFault):
    pass


class DeadlinePassed(SourceFault):
    outcome = SourceOutcome.timeout
    ends_source = True


class LimitReached(SourceFault):
    outcome = SourceOutcome.pagination_incomplete


class BudgetSpent(LimitReached):
    ends_source = True
