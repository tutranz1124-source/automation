"""Versioned data contracts. Validation here does not authorize execution."""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(min_length=1, max_length=4096)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitId = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Positive = Annotated[int, Field(gt=0)]
Nonnegative = Annotated[int, Field(ge=0)]
PathText = Annotated[str, StringConstraints(min_length=1, max_length=1024)]
State = Literal[
    "INITIALIZED", "COLLECTING_CONTEXT", "WAITING_FOR_PROVIDER", "VALIDATING_PATCH",
    "CHECKPOINT_CREATED", "APPLYING", "VERIFYING", "ACCEPTING", "REPORTING",
    "ROLLING_BACK", "COMPLETED", "FAILED", "PAUSED", "CANCELLED",
    "RECOVERING", "RECOVERY_REQUIRED", "AWAITING_APPROVAL",
]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Versioned(Contract):
    schema_version: Literal[1]


class Project(Contract):
    name: Text
    root: PathText
    allowed_paths: Annotated[list[PathText], Field(min_length=1, max_length=256)]


class Workspace(Contract):
    strategy: Literal["git_worktree"]
    require_clean_origin: Literal[True]
    auto_push: Literal[False]
    auto_merge: Literal[False]


class Execution(Contract):
    max_iterations: Annotated[int, Field(ge=1, le=100)]
    max_consecutive_failures: Annotated[int, Field(ge=1, le=100)]
    max_system_retries: Annotated[int, Field(ge=1, le=100)]
    provider_timeout_seconds: Annotated[int, Field(ge=1, le=86400)]
    command_timeout_seconds: Annotated[int, Field(ge=1, le=86400)]
    max_patch_bytes: Annotated[int, Field(ge=1, le=16777216)]
    max_log_bytes: Annotated[int, Field(ge=1, le=16777216)]
    auto_rollback: Literal[True]


class Command(Contract):
    name: Identifier
    argv: Annotated[list[Text], Field(min_length=1, max_length=128)]
    required: bool

    @model_validator(mode="after")
    def valid_args(self):
        if any("\x00" in arg for arg in self.argv) or not self.argv[0].strip():
            raise ValueError("Invalid command argument")
        return self


class Verification(Contract):
    mode: Literal["blocked", "trusted_project", "isolated"]
    commands: Annotated[list[Command], Field(min_length=1, max_length=64)]

    @model_validator(mode="after")
    def validate_commands(self):
        if not any(c.required for c in self.commands):
            raise ValueError("At least one required verification command is needed")
        if len({c.name.casefold() for c in self.commands}) != len(self.commands):
            raise ValueError("Duplicate command name")
        return self


class Security(Contract):
    require_network_denial: bool
    redact_secrets: Literal[True]
    protected_paths: Annotated[list[PathText], Field(max_length=256)]


class Provider(Contract):
    type: Literal["manual_bridge"]


class ProjectProfile(Versioned):
    project: Project
    workspace: Workspace
    execution: Execution
    verification: Verification
    security: Security
    provider: Provider

    @model_validator(mode="after")
    def validate_policy(self):
        if self.security.require_network_denial and self.verification.mode == "trusted_project":
            raise ValueError("Trusted execution cannot guarantee network denial")
        return self


class PatchEnvelope(Versioned):
    session_id: Identifier
    task_id: Identifier
    iteration: Positive
    base_commit: GitId
    decision: Literal["CONTINUE", "DONE"]
    summary: Text
    artifact_type: Literal["unified_diff", "none"]
    artifact_reference: PathText | None
    expected_files: Annotated[list[PathText], Field(max_length=1024)]

    @model_validator(mode="after")
    def validate_artifact(self):
        if self.artifact_type == "none":
            if self.decision != "DONE" or self.artifact_reference is not None or self.expected_files:
                raise ValueError("Only DONE may omit an artifact")
        else:
            name = self.artifact_reference
            if (not name or any(c in name for c in "/\\:\x00") or name in {".", ".."}
                    or not name.lower().endswith((".patch", ".diff")) or not self.expected_files):
                raise ValueError("A patch requires a basename and expected files")
        if len({p.casefold() for p in self.expected_files}) != len(self.expected_files):
            raise ValueError("Duplicate expected files")
        return self


class RunState(Versioned):
    session_id: Identifier
    task_id: Identifier
    project_id: Identifier
    state: State
    iteration: Nonnegative
    consecutive_failures: Nonnegative
    original_commit: GitId
    last_accepted_commit: GitId
    candidate_commit: GitId | None
    worktree_id: Identifier
    profile_digest: Digest
    pending_operation_id: Identifier | None
    revision: Nonnegative
    updated_at: Text
    stop_reason: Text | None


class VerificationCheck(Contract):
    name: Identifier
    status: Literal["pass", "fail", "timeout", "cancelled", "blocked"]
    exit_code: int | None
    duration_ms: Nonnegative
    excerpt: Text | Literal[""]

    @model_validator(mode="after")
    def validate_result(self):
        if self.status == "pass" and self.exit_code != 0:
            raise ValueError("Passing command must exit zero")
        return self


class VerificationReport(Versioned):
    session_id: Identifier
    task_id: Identifier
    iteration: Positive
    base_commit: GitId
    candidate_digest: Digest | None
    resulting_commit: GitId | None
    apply_status: Literal["not_run", "pass", "fail"]
    verification_status: Literal["not_run", "pass", "fail", "blocked"]
    rollback_status: Literal["not_needed", "pass", "fail"]
    changed_files: Annotated[list[PathText], Field(max_length=1024)]
    checks: Annotated[list[VerificationCheck], Field(max_length=64)]
    next_action: Literal["request_next", "request_fix", "review_complete", "stop"]
    error_summary: Text | Literal[""]

    @model_validator(mode="after")
    def validate_report(self):
        if self.verification_status == "pass" and (
            not self.checks or not any(c.status == "pass" for c in self.checks)
            or self.apply_status == "fail"
        ):
            raise ValueError("Verification pass requires successful checks and no apply failure")
        if self.next_action == "review_complete" and (
            self.verification_status != "pass" or self.rollback_status != "not_needed"
            or self.resulting_commit is None
        ):
            raise ValueError("Completion requires a verified resulting commit")
        if self.rollback_status == "fail" and self.next_action != "stop":
            raise ValueError("Failed rollback must stop")
        return self
