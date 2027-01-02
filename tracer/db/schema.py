from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.schema import Computed

REVISION = "0011"
metadata = MetaData()
TS = DateTime(timezone=True)

incidents = Table(
    "incidents",
    metadata,
    Column("incident_id", String, primary_key=True),
    Column("environment", String, nullable=False),
    Column("project_scope", String, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("status", String, nullable=False, server_default="queued"),
    Column("current_revision", Integer),
    Column("summary", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("schema_version", String, nullable=False, server_default="1.0"),
)

signals = Table(
    "signals",
    metadata,
    Column("signal_id", String, primary_key=True),
    Column("source", String, nullable=False),
    Column("source_event_id", String, nullable=False),
    Column("environment", String, nullable=False),
    Column("project_scope", String, nullable=False),
    Column("fired_at", TS, nullable=False),
    Column("rule", String, nullable=False),
    Column("threshold", String),
    Column("reporting_interval", String),
    Column("resource_ref", JSONB, nullable=False),
    Column("payload_sanitised", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    UniqueConstraint("environment", "project_scope", "source_event_id", name="signals_source_event_uq"),
)

incident_signals = Table(
    "incident_signals",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("signal_id", String, nullable=False),
    Column("grouping_reason", String, nullable=False),
    Column("evidence_ids", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"]),
    ForeignKeyConstraint(["signal_id"], ["signals.signal_id"]),
    UniqueConstraint("incident_id", "signal_id"),
)

runs = Table(
    "runs",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("parent_run_id", String),
    Column("follow_up_question", Text),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("accepted_at", TS),
    Column("data_cutoff", TS, nullable=False),
    Column("deadline", TS),
    Column("wall_clock_s", Integer),
    Column("stage", String),
    Column("status", String, nullable=False, server_default="queued"),
    Column("budget_state", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("lease_token", String),
    Column("lease_expires_at", TS),
    Column("next_seq", Integer, nullable=False, server_default="1"),
    Column("last_complete_stage", String),
    Column("state", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("scope", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("model_profile_id", String),
    Column("claims", Integer, nullable=False, server_default="0"),
    Column("claimed_at", TS),
    Column("started_at", TS),
    Column("finished_at", TS),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"]),
    Index("runs_status_created", "status", "created_at"),
    Index("runs_claimed", "claimed_at"),
    Index("runs_finished", "finished_at"),
)

run_scopes = Table(
    "run_scopes",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("scope", JSONB, nullable=False),
    ForeignKeyConstraint(["run_id"], ["runs.run_id"]),
)

run_events = Table(
    "run_events",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("ts", TS, nullable=False),
    Column("stage", String, nullable=False),
    Column("type", String, nullable=False),
    Column("payload", JSONB, nullable=False),
    ForeignKeyConstraint(["run_id"], ["runs.run_id"]),
    Index("run_events_kind", "type", "ts"),
)

resource_handles = Table(
    "resource_handles",
    metadata,
    Column("handle", String, primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("resource_type", String, nullable=False),
    Column("display_name", String, nullable=False),
    Column("native_identity", JSONB, nullable=False),
    Column("identity_key", String, nullable=False),
    Column("snapshot", String),
    Column("discovered_in", String),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"]),
    UniqueConstraint("incident_id", "handle"),
    UniqueConstraint("incident_id", "identity_key"),
)

evidence = Table(
    "evidence",
    metadata,
    Column("evidence_no", BigInteger, Identity(), nullable=False, unique=True),
    Column("incident_id", String, nullable=False),
    Column("evidence_id", String, nullable=False),
    Column("run_id", String),
    Column("capability", String, nullable=False),
    Column("source_type", String, nullable=False),
    Column("locator", JSONB, nullable=False),
    Column("locator_key", String, nullable=False),
    Column("origin_key", String, nullable=False),
    Column("origin_group", String),
    Column("resource_handle", String),
    Column("event_time", TS),
    Column("observation_time", TS),
    Column("retrieval_time", TS, nullable=False),
    Column("original_offset", String),
    Column("clock_uncertainty_ms", Integer),
    Column("revision", String),
    Column("units", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("values", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("excerpt", Text),
    Column("excerpt_omitted_reason", String),
    Column("sha256", String, nullable=False),
    Column("redactions", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("flags", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("retrieved_by_attempt", String),
    UniqueConstraint("incident_id", "evidence_id", name="evidence_case_uq"),
    UniqueConstraint("incident_id", "locator_key", "sha256", name="evidence_locator_uq"),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"]),
    Index("evidence_origin", "origin_key"),
    Index("evidence_resource", "incident_id", "resource_handle"),
    Index("evidence_run", "run_id"),
    Index("evidence_event_time", "incident_id", "event_time"),
)


evidence_reads = Table(
    "evidence_reads",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("evidence_id", String, primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("attempt_id", String),
    Column("resource_handle", String),
    Column("retrieval_time", TS, nullable=False),
    ForeignKeyConstraint(["incident_id", "evidence_id"], ["evidence.incident_id", "evidence.evidence_id"]),
    Index("evidence_reads_record", "incident_id", "evidence_id"),
)

attempts = Table(
    "attempts",
    metadata,
    Column("attempt_id", String, primary_key=True),
    Column("run_id", String, nullable=False),
    Column("incident_id", String, nullable=False),
    Column("capability", String, nullable=False),
    Column("resource_handle", String),
    Column("outcome", String, nullable=False),
    Column("physical", Integer, nullable=False, server_default="1"),
    Column("cache_hit", Boolean, nullable=False, server_default=text("false")),
    Column("duration_ms", Integer, nullable=False, server_default="0"),
    Column("bytes", Integer, nullable=False, server_default="0"),
    Column("denial_reason", String),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Index("attempts_run", "run_id"),
    Index("attempts_created", "created_at"),
)

derivations = Table(
    "derivations",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("derivation_id", String, nullable=False),
    Column("run_id", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("inputs", JSONB, nullable=False),
    Column("method", String, nullable=False),
    Column("parameters", JSONB, nullable=False),
    Column("result", JSONB, nullable=False),
    UniqueConstraint("incident_id", "run_id", "derivation_id", name="derivations_run_uq"),
)

assets = Table(
    "assets",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("handle", String, nullable=False),
    Column("asset_type", String, nullable=False),
    Column("criticality", String, nullable=False, server_default="unknown"),
    Column("owner", String),
    Column("policy_ref", String),
    UniqueConstraint("incident_id", "handle"),
)

edges = Table(
    "edges",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("from_handle", String, nullable=False),
    Column("to_handle", String, nullable=False),
    Column("kind", String, nullable=False, server_default="data"),
    Column("evidence_ids", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("valid_from", TS),
    Column("valid_to", TS),
    Column("verification", String, nullable=False),
    Column("scoped_run", String),
    UniqueConstraint("incident_id", "from_handle", "to_handle", "kind"),
    Index("edges_from", "incident_id", "from_handle"),
    Index("edges_to", "incident_id", "to_handle"),
)

hypotheses = Table(
    "hypotheses",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("run_id", String, nullable=False),
    Column("hypothesis_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("data", JSONB, nullable=False),
    UniqueConstraint("incident_id", "run_id", "hypothesis_id"),
)

claims = Table(
    "claims",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("run_id", String, nullable=False),
    Column("claim_id", String, nullable=False),
    Column("status", String, nullable=False),
    Column("data", JSONB, nullable=False),
    UniqueConstraint("incident_id", "run_id", "claim_id"),
    UniqueConstraint("incident_id", "claim_id", name="claims_case_uq"),
)

claim_evidence = Table(
    "claim_evidence",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("claim_id", String, nullable=False),
    Column("evidence_id", String, nullable=False),
    Column("role", String, nullable=False),
    ForeignKeyConstraint(["incident_id", "claim_id"], ["claims.incident_id", "claims.claim_id"]),
    ForeignKeyConstraint(["incident_id", "evidence_id"], ["evidence.incident_id", "evidence.evidence_id"]),
    UniqueConstraint("incident_id", "claim_id", "evidence_id", "role"),
)

packages = Table(
    "packages",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("run_id", String, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("content", JSONB, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    UniqueConstraint("incident_id", "revision"),
)

review_events = Table(
    "review_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("fingerprint", String, nullable=False),
    Column("decision", String, nullable=False),
    Column("reviewer_id", String, nullable=False),
    Column("reason", Text),
    Column("question", Text),
    Column("idempotency_key", String, nullable=False, unique=True),
    Column("follow_up_run_id", String),
    Column("terminal", Boolean, nullable=False, server_default=text("true")),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Index("review_one_terminal", "incident_id", "revision", unique=True, postgresql_where=text("terminal")),
)

usage = Table(
    "usage",
    metadata,
    Column("run_id", String, primary_key=True),
    Column("data", JSONB, nullable=False),
)

past_incidents = Table(
    "past_incidents",
    metadata,
    Column("incident_id", String, primary_key=True),
    Column("closed_at", TS, nullable=False),
    Column("summary", JSONB, nullable=False),
    Column("body", Text, nullable=False),
    Column("tsv", TSVECTOR, Computed("to_tsvector('english', body)", persisted=True)),
    Index("past_incidents_tsv", "tsv", postgresql_using="gin"),
)

bundles = Table(
    "bundles",
    metadata,
    Column("bundle_handle", String, primary_key=True),
    Column("path", String, nullable=False),
    Column("label", String, nullable=False),
    Column("meta", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("registered_at", TS, nullable=False, server_default=text("now()")),
)

aliases = Table(
    "aliases",
    metadata,
    Column("incident_id", String, nullable=False),
    Column("kind", String, nullable=False),
    Column("value_hash", String, nullable=False),
    Column("n", Integer, nullable=False),
    UniqueConstraint("incident_id", "kind", "value_hash"),
)

reviewers = Table(
    "reviewers",
    metadata,
    Column("reviewer_id", String, primary_key=True),
    Column("username", String, nullable=False, unique=True),
    Column("password_hash", String, nullable=False),
    Column("role", String, nullable=False, server_default="reviewer"),
    Column("disabled_at", TS),
)

sessions = Table(
    "sessions",
    metadata,
    Column("token_hash", String, primary_key=True),
    Column("reviewer_id", String, nullable=False),
    Column("csrf_secret", String, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("expires_at", TS, nullable=False),
    Column("last_seen_at", TS, nullable=False, server_default=text("now()")),
    Column("default_password", Boolean, nullable=False, server_default=text("false")),
    Column("label", String),
    ForeignKeyConstraint(["reviewer_id"], ["reviewers.reviewer_id"]),
)

model_verifications = Table(
    "model_verifications",
    metadata,
    Column("verification_id", String, primary_key=True),
    Column("model_name", String, nullable=False),
    Column("digest", String, nullable=False),
    Column("passed", Boolean, nullable=False),
    Column("checks", JSONB, nullable=False),
    Column("tokens_per_second", Float),
    Column("ollama_version", String),
    Column("created_by", String, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Index("model_verifications_lookup", "model_name", "digest", "created_at"),
)

model_profiles = Table(
    "model_profiles",
    metadata,
    Column("profile_id", String, primary_key=True),
    Column("model_name", String, nullable=False),
    Column("digest", String, nullable=False),
    Column("ollama_version", String),
    Column("verification_id", String, nullable=False),
    Column("family", String),
    Column("licence", String),
    Column("tokens_per_second", Float),
    Column("verified_at", TS, nullable=False),
    Column("created_by", String, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("provider", String, nullable=False, server_default="ollama"),
    ForeignKeyConstraint(["verification_id"], ["model_verifications.verification_id"]),
)

active_model = Table(
    "active_model",
    metadata,
    Column("singleton", Boolean, primary_key=True, server_default=text("true")),
    Column("profile_id", String, nullable=False),
    Column("updated_at", TS, nullable=False, server_default=text("now()")),
    CheckConstraint("singleton"),
    ForeignKeyConstraint(["profile_id"], ["model_profiles.profile_id"]),
)

connections = Table(
    "connections",
    metadata,
    Column("connection_id", String, primary_key=True),
    Column("allowed", Boolean, nullable=False),
    Column("sealed_key", String),
    Column("key_hint", String),
    Column("updated_by", String, nullable=False),
    Column("updated_at", TS, nullable=False, server_default=text("now()")),
)

connection_events = Table(
    "connection_events",
    metadata,
    Column("event_id", BigInteger, Identity(), primary_key=True),
    Column("connection_id", String, nullable=False),
    Column("action", String, nullable=False),
    Column("actor", String, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
)

allowed_domains = Table(
    "allowed_domains",
    metadata,
    Column("domain", String, primary_key=True),
    Column("note", String, nullable=False, server_default=""),
    Column("added_by", String, nullable=False),
    Column("added_at", TS, nullable=False, server_default=text("now()")),
)

model_servers = Table(
    "model_servers",
    metadata,
    Column("server_id", String, primary_key=True),
    Column("address", String, nullable=False),
    Column("label", String, nullable=False, server_default=""),
    Column("sealed_key", String),
    Column("key_hint", String),
    Column("added_by", String, nullable=False),
    Column("added_at", TS, nullable=False, server_default=text("now()")),
)

notify_channels = Table(
    "notify_channels",
    metadata,
    Column("channel_id", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column("label", String, nullable=False),
    Column("host", String, nullable=False),
    Column("sealed_address", String, nullable=False),
    Column("sealed_secret", String),
    Column("project_scope", String),
    Column("when_to_send", String, nullable=False, server_default="incidents"),
    Column("with_detail", Boolean, nullable=False, server_default=text("false")),
    Column("added_by", String, nullable=False),
    Column("added_at", TS, nullable=False, server_default=text("now()")),
)

notices = Table(
    "notices",
    metadata,
    Column("notice_id", BigInteger, Identity(), primary_key=True),
    Column("channel_id", String, nullable=False),
    Column("run_id", String),
    Column("incident_id", String),
    Column("body", JSONB, nullable=False),
    Column("status", String, nullable=False, server_default="waiting"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("due_at", TS, nullable=False, server_default=text("now()")),
    Column("problem", String),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("sent_at", TS),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"], ondelete="CASCADE"),
    ForeignKeyConstraint(["channel_id"], ["notify_channels.channel_id"], ondelete="CASCADE"),
    Index("notices_waiting", "status", "due_at"),
    UniqueConstraint("channel_id", "run_id"),
)

questions = Table(
    "questions",
    metadata,
    Column("question_id", String, primary_key=True),
    Column("incident_id", String, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("asked_by", String, nullable=False),
    Column("question", Text, nullable=False),
    Column("answer", JSONB, nullable=False),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    ForeignKeyConstraint(["incident_id"], ["incidents.incident_id"], ondelete="CASCADE"),
    Index("questions_by_incident", "incident_id", "created_at"),
)

setup_state = Table(
    "setup_state",
    metadata,
    Column("key", String, primary_key=True),
    Column("value", JSONB, nullable=False),
    Column("updated_at", TS, nullable=False, server_default=text("now()")),
)

live_projects = Table(
    "live_projects",
    metadata,
    Column("project", String, primary_key=True),
    Column("records_end", TS),
    Column("checked_at", TS),
    Column("note", Text),
)

findings = Table(
    "findings",
    metadata,
    Column("finding_id", BigInteger, Identity(), primary_key=True),
    Column("project", String, nullable=False),
    Column("key", String, nullable=False),
    Column("group_id", String, nullable=False),
    Column("environment", String, nullable=False, server_default="unknown"),
    Column("alert", JSONB, nullable=False),
    Column("status", String, nullable=False),
    Column("incident_id", String),
    Column("found_at", TS, nullable=False, server_default=text("now()")),
    Column("resolved_at", TS),
    CheckConstraint("status in ('new', 'related', 'joined', 'raised')", name="findings_status"),
)
Index("findings_open", findings.c.project, findings.c.resolved_at)


organizations = Table(
    "organizations",
    metadata,
    Column("organization_id", String, primary_key=True),
    Column("name", String, nullable=False),
)

projects = Table(
    "projects",
    metadata,
    Column("project_scope", String, primary_key=True),
    Column("organization_id", String, nullable=False),
    Column("name", String, nullable=False),
    Column("intake_digest", String),
    ForeignKeyConstraint(["organization_id"], ["organizations.organization_id"]),
)

project_memberships = Table(
    "project_memberships",
    metadata,
    Column("project_scope", String, primary_key=True),
    Column("reviewer_id", String, primary_key=True),
    Column("role", String, nullable=False),
    ForeignKeyConstraint(["project_scope"], ["projects.project_scope"]),
    ForeignKeyConstraint(["reviewer_id"], ["reviewers.reviewer_id"]),
    CheckConstraint("role in ('viewer','operator','reviewer','owner')", name="project_membership_role"),
)

workspace_access = Table(
    "workspace_access",
    metadata,
    Column("singleton", Boolean, primary_key=True, server_default=text("true")),
    Column("enforced", Boolean, nullable=False, server_default=text("false")),
    CheckConstraint("singleton", name="workspace_access_singleton"),
)


workspace_access_events = Table(
    "workspace_access_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("applied_at", TS, nullable=False, server_default=text("now()")),
    Column("applied_by", String, nullable=False),
    Column("ownership_digest", String, nullable=False),
    Column("projects", Integer, nullable=False),
)


identities = Table(
    "identities",
    metadata,
    Column("issuer", String, primary_key=True),
    Column("subject", String, primary_key=True),
    Column("reviewer_id", String, nullable=False, unique=True),
    Column("created_at", TS, nullable=False, server_default=text("now()")),
    Column("last_login_at", TS),
    ForeignKeyConstraint(["reviewer_id"], ["reviewers.reviewer_id"]),
)

sign_ins = Table(
    "sign_ins",
    metadata,
    Column("state_hash", String, primary_key=True),
    Column("browser_hash", String, nullable=False),
    Column("nonce", String, nullable=False),
    Column("code_verifier", String, nullable=False),
    Column("expires_at", TS, nullable=False),
)

login_failures = Table(
    "login_failures",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("key_hash", String, nullable=False, index=True),
    Column("at", TS, nullable=False, server_default=text("clock_timestamp()")),
)

account_events = Table(
    "account_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("at", TS, nullable=False, server_default=text("now()")),
    Column("actor", String, nullable=False),
    Column("action", String, nullable=False),
    Column("reviewer_id", String, nullable=False),
    Column("detail", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Index("account_events_reviewer", "reviewer_id", "at"),
)

intake_bindings = Table(
    "intake_bindings",
    metadata,
    Column("binding_id", String, primary_key=True),
    Column("project_scope", String, nullable=False),
    Column("digest", String, nullable=False),
    ForeignKeyConstraint(["project_scope"], ["projects.project_scope"]),
)

retention_policies = Table(
    "retention_policies",
    metadata,
    Column("project_scope", String, primary_key=True),
    Column("package_days", Integer),
    Column("snapshot_days", Integer),
    Column("expire_undecided", Boolean, nullable=False, server_default=text("false")),
    Column("updated_by", String, nullable=False),
    Column("updated_at", TS, nullable=False, server_default=text("now()")),
    CheckConstraint("package_days is null or package_days >= 1", name="retention_package_days"),
    CheckConstraint("snapshot_days is null or snapshot_days >= 0", name="retention_snapshot_days"),
)

legal_holds = Table(
    "legal_holds",
    metadata,
    Column("hold_id", String, primary_key=True),
    Column("project_scope", String, nullable=False),
    Column("incident_id", String),
    Column("reason", Text, nullable=False),
    Column("placed_by", String, nullable=False),
    Column("placed_at", TS, nullable=False, server_default=text("now()")),
    Column("released_by", String),
    Column("released_at", TS),
    Index("legal_holds_active", "project_scope", postgresql_where=text("released_at is null")),
)

retention_events = Table(
    "retention_events",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("at", TS, nullable=False, server_default=text("now()")),
    Column("actor", String, nullable=False),
    Column("action", String, nullable=False),
    Column("project_scope", String, nullable=False),
    Column("subject", String, nullable=False),
    Column("detail", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
)

service_health = Table(
    "service_health",
    metadata,
    Column("service", String, primary_key=True),
    Column("instance", String, primary_key=True),
    Column("seen_at", TS, nullable=False, server_default=text("now()")),
    Column("detail", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
)
