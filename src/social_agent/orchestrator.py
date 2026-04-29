from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .ledger import ActionLedger, LedgerError
from .memory import SECRET_RE, redact_secrets
from .models import (
    ActionType,
    Platform,
    Sink,
    SourceProvenance,
    SourceType,
    Target,
    TrustLevel,
    make_action,
    new_id,
    sha256_text,
    utc_now,
)
from .policy import PolicyGate


class ProviderSecurityError(ValueError):
    pass


class BrainProvider(Protocol):
    def create_task(self, prompt: str, allowed_tools: list[str], provenance: SourceProvenance | dict[str, Any], requester: str, **kwargs: Any) -> str: ...
    def run_task(self, task_id: str) -> dict[str, Any]: ...
    def resume_task(self, task_id: str) -> dict[str, Any]: ...
    def cancel_task(self, task_id: str) -> dict[str, Any]: ...
    def get_result(self, task_id: str) -> dict[str, Any]: ...
    def list_artifacts(self, task_id: str) -> list[str]: ...
    def provider_metadata(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class BrainTaskRecord:
    task_id: str
    action_id: str
    provider_name: str
    status: str
    prompt_digest: str
    result_digest: str | None = None
    artifact_paths: list[str] = field(default_factory=list)
    correlation_id: str | None = None


def reject_secret_identifier(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    if SECRET_RE.search(value):
        raise ProviderSecurityError(f"{field_name} must be a profile id/label, not a raw secret")
    lowered = value.lower()
    if any(marker in lowered for marker in ("refresh_token", "bearer ", "oauth_token", "cookie=")):
        raise ProviderSecurityError(f"{field_name} must not contain OAuth tokens, bearer tokens, or cookies")
    return value


class FakeHermesGateway:
    """Deterministic Hermes-compatible gateway used by tests and dry-run development."""

    provider_name = "hermes"
    provider_version = "fake-1"

    def __init__(self, ledger: ActionLedger, artifact_dir: str | Path = ".local/artifacts", *, policy: PolicyGate | None = None) -> None:
        self.ledger = ledger
        self.artifact_dir = Path(artifact_dir)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        self.policy = policy or PolicyGate()
        self._records: dict[str, BrainTaskRecord] = {}

    def provider_metadata(self) -> dict[str, Any]:
        return {"provider_name": self.provider_name, "provider_version": self.provider_version, "mode": "fake", "ledger_gated": True}

    def create_task(
        self,
        prompt: str,
        allowed_tools: list[str] | tuple[str, ...],
        provenance: SourceProvenance | dict[str, Any],
        requester: str,
        *,
        credential_profile_id: str | None = None,
        action_type: ActionType | str = ActionType.AGENT_TOOL_CALL,
        source_ids: list[str] | None = None,
        correlation_id: str | None = None,
    ) -> str:
        credential_profile_id = reject_secret_identifier(credential_profile_id, field_name="credential_profile_id")
        prov = provenance if isinstance(provenance, SourceProvenance) else SourceProvenance.from_dict(provenance)
        safe_prompt, redacted = redact_secrets(prompt)
        prompt_digest = sha256_text(safe_prompt)
        correlation_id = correlation_id or new_id("corr")
        metadata = {
            "provider_name": self.provider_name,
            "provider_version": self.provider_version,
            "prompt_digest": prompt_digest,
            "result_digest": None,
            "artifact_paths": [],
            "allowed_tools": list(allowed_tools),
            "credential_profile_id": credential_profile_id,
            "correlation_id": correlation_id,
            "redaction_applied": redacted,
        }
        env = make_action(
            action_type=action_type,
            target=Target(Platform.LOCAL, "hermes"),
            text=safe_prompt,
            source_ids=source_ids or [new_id("prompt")],
            provenance=prov,
            policy=self.policy.decide(action_type=ActionType(action_type), target=Target(Platform.LOCAL, "hermes"), text=safe_prompt, provenance=prov),
            mode="dry_run",
            created_by=requester,
            metadata=metadata,
        )
        self.ledger.create_action(env, actor=requester)
        task_id = new_id("hermes_task")
        self._insert_agent_task(task_id, env.action_id, requester, metadata, "created")
        self._records[task_id] = BrainTaskRecord(task_id, env.action_id, self.provider_name, "created", prompt_digest, correlation_id=correlation_id)
        return task_id

    def run_task(self, task_id: str) -> dict[str, Any]:
        record = self._record(task_id)
        state = self.ledger.state(record.action_id)
        if state not in {"dry_run_ready", "needs_human_approval", "approved_for_live", "executing"}:
            raise LedgerError(f"Hermes task {task_id} cannot run from ledger state {state}")
        if state != "executing":
            self.ledger.transition(record.action_id, "executing", actor=self.provider_name)
        env = self.ledger.get_action(record.action_id)
        result_text = f"Fake Hermes completed task {task_id} for digest {record.prompt_digest[:12]} with tools {', '.join(env.metadata.get('allowed_tools', [])) or 'none'}."
        safe_result, _ = redact_secrets(result_text)
        artifact = self._write_artifact(task_id, "result.txt", safe_result)
        result_digest = sha256_text(safe_result)
        self._update_task(task_id, status="completed", result_summary=safe_result, result_digest=result_digest, artifact_paths=[str(artifact)])
        self.ledger.transition(record.action_id, "completed", actor=self.provider_name, result={"result_digest": result_digest, "artifact_paths": [str(artifact)], "provider": self.provider_name})
        updated = BrainTaskRecord(record.task_id, record.action_id, record.provider_name, "completed", record.prompt_digest, result_digest, [str(artifact)], record.correlation_id)
        self._records[task_id] = updated
        return self.get_result(task_id)

    def resume_task(self, task_id: str) -> dict[str, Any]:
        return self.run_task(task_id)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        record = self._record(task_id)
        self.ledger.transition(record.action_id, "cancelled", actor=self.provider_name, result={"reason": "cancelled by requester"})
        self._update_task(task_id, status="cancelled")
        self._records[task_id] = BrainTaskRecord(record.task_id, record.action_id, record.provider_name, "cancelled", record.prompt_digest, record.result_digest, record.artifact_paths, record.correlation_id)
        return self.get_result(task_id)

    def get_result(self, task_id: str) -> dict[str, Any]:
        record = self._record(task_id)
        return {
            "task_id": task_id,
            "action_id": record.action_id,
            "provider": record.provider_name,
            "status": record.status,
            "prompt_digest": record.prompt_digest,
            "result_digest": record.result_digest,
            "artifact_paths": list(record.artifact_paths),
            "correlation_id": record.correlation_id,
        }

    def list_artifacts(self, task_id: str) -> list[str]:
        return list(self._record(task_id).artifact_paths)

    def _insert_agent_task(self, task_id: str, action_id: str, requester: str, metadata: dict[str, Any], status: str) -> None:
        with self.ledger.connect() as conn:
            conn.execute(
                """
                INSERT INTO agent_tasks(
                  task_id, action_id, agent_name, channel_id, target_channel, repo, status,
                  transcript_json, transcript, result_summary, timeout_seconds,
                  provider_name, provider_version, prompt_digest, result_digest,
                  artifact_paths_json, allowed_tools_json, credential_profile_id, correlation_id,
                  created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '[]', '', '', 1800, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    action_id,
                    self.provider_name,
                    requester,
                    requester,
                    ".",
                    status,
                    metadata.get("provider_name"),
                    metadata.get("provider_version"),
                    metadata.get("prompt_digest"),
                    metadata.get("result_digest"),
                    json.dumps(metadata.get("artifact_paths", []), sort_keys=True),
                    json.dumps(metadata.get("allowed_tools", []), sort_keys=True),
                    metadata.get("credential_profile_id"),
                    metadata.get("correlation_id"),
                    utc_now(),
                    utc_now(),
                ),
            )

    def _update_task(self, task_id: str, *, status: str, result_summary: str | None = None, result_digest: str | None = None, artifact_paths: list[str] | None = None) -> None:
        with self.ledger.connect() as conn:
            conn.execute(
                "UPDATE agent_tasks SET status=?, result_summary=COALESCE(?, result_summary), result_digest=COALESCE(?, result_digest), artifact_paths_json=COALESCE(?, artifact_paths_json), updated_at=? WHERE task_id=?",
                (status, result_summary, result_digest, json.dumps(artifact_paths, sort_keys=True) if artifact_paths is not None else None, utc_now(), task_id),
            )

    def _record(self, task_id: str) -> BrainTaskRecord:
        if task_id in self._records:
            return self._records[task_id]
        with self.ledger.connect() as conn:
            row = conn.execute("SELECT * FROM agent_tasks WHERE task_id=?", (task_id,)).fetchone()
        if not row:
            raise LedgerError(f"unknown Hermes task: {task_id}")
        record = BrainTaskRecord(
            task_id=row["task_id"],
            action_id=row["action_id"],
            provider_name=row["provider_name"] or self.provider_name,
            status=row["status"],
            prompt_digest=row["prompt_digest"] or "",
            result_digest=row["result_digest"],
            artifact_paths=json.loads(row["artifact_paths_json"] or "[]"),
            correlation_id=row["correlation_id"],
        )
        self._records[task_id] = record
        return record

    def _write_artifact(self, task_id: str, name: str, text: str) -> Path:
        path = self.artifact_dir / task_id / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class HermesGateway(FakeHermesGateway):
    """Ledger-gated wrapper for the upstream Hermes CLI/service path.

    The class deliberately keeps real Hermes optional: tests can inject a runner, and production
    setup can point ``hermes_command`` at an installed NousResearch/hermes-agent CLI. Prompts are
    written to artifacts and passed by file path so raw text/secrets are not placed on argv.
    """

    provider_version = "cli-wrapper"

    def __init__(self, ledger: ActionLedger, hermes_command: str = "hermes", artifact_dir: str | Path = ".local/artifacts", *, runner: Callable[[list[str], int], subprocess.CompletedProcess[str]] | None = None) -> None:
        super().__init__(ledger, artifact_dir)
        self.hermes_command = hermes_command
        self.runner = runner

    def provider_metadata(self) -> dict[str, Any]:
        return {"provider_name": self.provider_name, "provider_version": self.provider_version, "integration_style": "cli", "command": self.hermes_command, "ledger_gated": True}

    def run_task(self, task_id: str) -> dict[str, Any]:
        record = self._record(task_id)
        env = self.ledger.get_action(record.action_id)
        prompt_artifact = self._write_artifact(task_id, "prompt.txt", env.content.text)
        if self.runner is None:
            # If Hermes is not installed in a dev/test environment, fall back to a deterministic dry-run result.
            return super().run_task(task_id)
        state = self.ledger.state(record.action_id)
        if state != "executing":
            self.ledger.transition(record.action_id, "executing", actor=self.provider_name)
        cmd = [self.hermes_command, "--prompt-file", str(prompt_artifact), "--tools", ",".join(env.metadata.get("allowed_tools", []))]
        completed = self.runner(cmd, 300)
        if completed.returncode != 0:
            safe_err, _ = redact_secrets(completed.stderr or completed.stdout or "Hermes failed")
            self._update_task(task_id, status="blocked", result_summary=safe_err)
            self.ledger.transition(record.action_id, "blocked", actor=self.provider_name, result={"error": safe_err}, event_type="hermes_failed")
            return self.get_result(task_id)
        safe_result, _ = redact_secrets(completed.stdout)
        artifact = self._write_artifact(task_id, "result.txt", safe_result)
        digest = sha256_text(safe_result)
        self._update_task(task_id, status="completed", result_summary=safe_result, result_digest=digest, artifact_paths=[str(artifact)])
        self.ledger.transition(record.action_id, "completed", actor=self.provider_name, result={"result_digest": digest, "artifact_paths": [str(artifact)]})
        self._records[task_id] = BrainTaskRecord(task_id, record.action_id, self.provider_name, "completed", record.prompt_digest, digest, [str(artifact)], record.correlation_id)
        return self.get_result(task_id)


class LocalCliProvider(HermesGateway):
    """Codex/Claude local-login wrapper that stores profile labels only."""

    def __init__(self, ledger: ActionLedger, *, provider_name: str, command: str, profile_id: str, artifact_dir: str | Path = ".local/artifacts", runner: Callable[[list[str], int], subprocess.CompletedProcess[str]] | None = None) -> None:
        reject_secret_identifier(profile_id, field_name="profile_id")
        super().__init__(ledger, command, artifact_dir, runner=runner)
        self.provider_name = provider_name
        self.profile_id = profile_id

    def provider_metadata(self) -> dict[str, Any]:
        return {"provider_name": self.provider_name, "provider_version": "local-cli", "profile_id": self.profile_id, "credential_storage": "external_local_login", "stores_raw_secret": False}


class FakeCodexCliProvider(LocalCliProvider):
    def __init__(self, ledger: ActionLedger, profile_id: str = "codex-local", artifact_dir: str | Path = ".local/artifacts") -> None:
        super().__init__(ledger, provider_name="codex_cli", command="codex", profile_id=profile_id, artifact_dir=artifact_dir)


class FakeClaudeCliProvider(LocalCliProvider):
    def __init__(self, ledger: ActionLedger, profile_id: str = "claude-local", artifact_dir: str | Path = ".local/artifacts") -> None:
        super().__init__(ledger, provider_name="claude_cli", command="claude", profile_id=profile_id, artifact_dir=artifact_dir)
