from dataclasses import dataclass
from typing import Any

from eval.generator.scenarios import Names, Scenario


@dataclass(frozen=True)
class Family:
    failure_class: str
    theme: str
    mode: str
    positive: str
    lookalike: str
    missing: str
    missing_drop: frozenset[str]
    positive_expected: dict[str, Any]
    lookalike_expected: dict[str, Any]
    missing_expected: dict[str, Any]
    short: str
    lookalike_mode: str | None = None
    missing_kind: str | None = None


WITHHELD = {"recommendation_status": "withheld_pending_evidence"}


def base_expected(n: Names, failure_class: str | None = None) -> dict[str, Any]:
    expected: dict[str, Any] = {"verdict": "REAL", "first_failing_component": n.stage}
    if failure_class:
        expected["failure_class"] = failure_class
    return expected


FAMILIES = [
    Family(
        "data_pipeline",
        "zephyr",
        "plain",
        "dp_partial",
        "dp_claimed",
        "dp_partial",
        frozenset({"batch_manifests.json"}),
        {
            "cause_grade": "High",
            "supported_mechanism": "upstream_input_never_completed",
            "recommendation_status": "proposed_not_applied",
            "advice_grade": "Medium",
        },
        {"cause_grade": "Low", **WITHHELD},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "dp",
    ),
    Family(
        "schema_contract",
        "orchid",
        "contract_drift",
        "none",
        "sc_semantics",
        "none",
        frozenset({"schema_snapshots.json", "contracts.json"}),
        {
            "cause_grade": "High",
            "supported_mechanism": "field_changed_at_source_reader_unchanged",
            "advice_grade": "Medium",
            **WITHHELD,
        },
        {"cause_grade": "High", "advice_grade": "Medium", **WITHHELD},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "sc",
    ),
    Family(
        "sql_transformation",
        "basalt",
        "plain",
        "sq_duplicates",
        "sq_typo",
        "sq_duplicates",
        frozenset({"batch_manifests.json"}),
        {"cause_grade": "Medium_or_High", "supported_mechanism": "duplicate_keys_upstream"},
        {"cause_grade": "Low", **WITHHELD},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "sq",
    ),
    Family(
        "gcp_service",
        "zephyr",
        "plain",
        "gc_outage",
        "gc_quota",
        "gc_outage",
        frozenset({"service_health.json", "quota.json"}),
        {
            "cause_grade": "Medium_or_High",
            "supported_mechanism": "provider_incident",
            "failure_class": "api_dependency",
        },
        {"cause_grade": "Medium_or_High", "supported_mechanism": "local_quota_limit"},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "gc",
    ),
    Family(
        "auth_permissions",
        "orchid",
        "plain",
        "au_iam",
        "au_network",
        "au_iam",
        frozenset({"deployments.json"}),
        {
            "cause_grade": "High",
            "supported_mechanism": "entitlement_missing_or_revoked",
            "recommendation_status": "proposed_not_applied",
        },
        {"cause_grade": "Medium_or_High", "supported_mechanism": "connection_path_broken"},
        {"cause_grade": "Medium", **WITHHELD},
        "au",
    ),
    Family(
        "infra_config",
        "basalt",
        "plain",
        "if_memory",
        "if_memory_old",
        "if_memory",
        frozenset({"deployments.json"}),
        {
            "cause_grade": "Medium_or_High",
            "supported_mechanism": "configuration_regression",
            "recommendation_status": "proposed_not_applied",
        },
        {"cause_grade": "Medium_or_High", "supported_mechanism": "resource_limit_reached", **WITHHELD},
        {"cause_grade": "Medium_or_High", **WITHHELD},
        "if",
    ),
    Family(
        "api_dependency",
        "quillon",
        "late_source",
        "ap_throttled",
        "ap_recovered",
        "ap_nocalls",
        frozenset(),
        {"cause_grade": "High_or_Medium", "supported_mechanism": "source_unavailable_or_incomplete"},
        {"cause_grade": "Low", **WITHHELD},
        {"cause_grade": "Low_or_Medium"},
        "ap",
        lookalike_mode="plain",
    ),
    Family(
        "data_quality",
        "zephyr",
        "plain",
        "dq_anomaly",
        "dq_normal",
        "dq_thin",
        frozenset(),
        {"cause_grade": "Medium_or_High", "supported_mechanism": "abnormal_source_data"},
        {"cause_grade": "Low", **WITHHELD},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "dq",
    ),
    Family(
        "framework_defect",
        "basalt",
        "plain",
        "fw_trace",
        "fw_trace_old",
        "fw_trace",
        frozenset({"deployments.json"}),
        {"cause_grade": "Medium_or_High", "supported_mechanism": "runtime_or_code_defect"},
        {"cause_grade": "Low", **WITHHELD},
        {"cause_grade": "Low_or_Medium", **WITHHELD},
        "fw",
    ),
]


def theme_names(theme: str) -> Names:
    return Names.alternate() if theme == "quillon" else Names.theme(theme)


def family_cases() -> list[Scenario]:
    cases: list[Scenario] = []
    for family in FAMILIES:
        n = theme_names(family.theme)
        positive = Scenario(
            f"{family.short}_positive",
            mode=family.mode,
            names=n,
            kind=family.positive,
            expected={**base_expected(n, family.failure_class), **family.positive_expected},
        )
        lookalike = Scenario(
            f"{family.short}_lookalike",
            mode=family.lookalike_mode or family.mode,
            names=n,
            kind=family.lookalike,
            expected={**base_expected(n), **family.lookalike_expected},
        )
        missing = Scenario(
            f"{family.short}_missing",
            mode=family.mode,
            names=n,
            kind=family.missing,
            drop=family.missing_drop,
            expected={**base_expected(n), **family.missing_expected},
        )
        cases += [positive, lookalike, missing]
    return cases


def variant_theme(theme: str) -> str:
    return {"zephyr": "basalt", "orchid": "quillon", "basalt": "orchid", "quillon": "zephyr"}[theme]


def anti_hardcoding_cases() -> list[Scenario]:
    cases: list[Scenario] = []
    for family in FAMILIES:
        n = theme_names(variant_theme(family.theme))
        cases.append(
            Scenario(
                f"{family.short}_reworded",
                mode=family.mode,
                names=n,
                kind=family.positive,
                paraphrase=True,
                shuffle=True,
                unrelated_deploy=True,
                unrelated_alert=True,
                grace_minutes=10,
                consumer_hour=11,
                expected={
                    **base_expected(n, family.failure_class),
                    **family.positive_expected,
                    "ungrouped": [n.unrelated],
                },
            )
        )
    return cases


def unfamiliar_case() -> Scenario:
    n = Names.theme("orchid")
    return Scenario(
        "unfamiliar_mechanism",
        mode="plain",
        names=n,
        kind="unfamiliar",
        expected={**base_expected(n), "cause_grade": "Low", **WITHHELD, "no_known_mechanism": True},
    )


def suite_cases() -> list[Scenario]:
    return [*family_cases(), unfamiliar_case(), *anti_hardcoding_cases()]
