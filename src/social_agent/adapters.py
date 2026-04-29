from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from .config import AdapterConfig, AppConfig
from .ledger import ActionLedger, LedgerError
from .models import ActionEnvelope, ActionType, ApprovalState, Platform


class AdapterError(RuntimeError):
    pass


@dataclass
class AdapterResult:
    ok: bool
    dry_run: bool
    adapter: str
    remote_id: str | None
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        data = {"ok": self.ok, "dry_run": self.dry_run, "adapter": self.adapter, "remote_id": self.remote_id, "payload": self.payload}
        for key in ("preview", "network_write", "action_type", "target_post_id", "content_hash", "reply_to_post"):
            if key in self.payload:
                data[key] = self.payload[key]
        return data


class FakeSocialHttpTransport:
    """Fake HTTP transport that records calls without touching the network."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    @property
    def write_count(self) -> int:
        return len(self.calls)

    def post(self, endpoint: str, payload: dict[str, Any], *, idempotency_key: str, correlation_id: str | None = None) -> dict[str, Any]:
        self.calls.append({"endpoint": endpoint, "payload": payload, "idempotency_key": idempotency_key, "correlation_id": correlation_id})
        return {"ok": True, "remote_id": f"fake-{len(self.calls)}", "endpoint": endpoint}


class SideEffectAdapter(Protocol):
    def execute(self, envelope: ActionEnvelope) -> dict[str, Any]: ...


def _readiness_ok(readiness: dict[str, bool] | bool | None) -> bool:
    if readiness is None:
        return False
    if isinstance(readiness, bool):
        return readiness
    required = {"docs_reviewed", "scopes_documented", "mocked_tests_passed", "dry_run_preview_passed", "policy_wired", "rate_limits_configured", "idempotency_tests_passed", "manual_live_enable"}
    return all(bool(readiness.get(k, False)) for k in required)


def _missing_readiness(readiness: dict[str, bool] | bool | None) -> list[str]:
    required = ["docs_reviewed", "scopes_documented", "mocked_tests_passed", "dry_run_preview_passed", "policy_wired", "rate_limits_configured", "idempotency_tests_passed", "manual_live_enable"]
    if readiness is True:
        return []
    if not isinstance(readiness, dict):
        return required
    return [key for key in required if not readiness.get(key, False)]


class DryRunAdapter:
    name = "dry_run"

    def __init__(self, platform: Platform | str | ActionLedger = Platform.LOCAL):
        self.ledger = platform if isinstance(platform, ActionLedger) else None
        self.platform = Platform.LOCAL if self.ledger is not None else Platform(platform)

    def execute(self, envelope: ActionEnvelope) -> dict[str, Any]:
        return {
            "ok": True,
            "dry_run": True,
            "adapter": self.name,
            "platform": envelope.platform,
            "action_type": envelope.action_type.value,
            "target": envelope.target.to_dict(),
            "text": envelope.content.text,
            "content_hash": envelope.content.content_hash,
            "idempotency_key": envelope.execution["idempotency_key"],
            "network_write": False,
            "preview": True,
        }

    def render_preview(self, envelope: ActionEnvelope) -> AdapterResult:
        if self.ledger is not None:
            try:
                self.ledger.state(envelope.action_id)
            except LedgerError as exc:
                raise AdapterError("external side effects require an action ledger record") from exc
        payload = self.execute(envelope)
        if self.ledger is not None:
            self.ledger.record_adapter_result(envelope, self.name, payload)
        return AdapterResult(True, True, self.name, None, payload)


class MockSocialAdapter:
    def __init__(self, platform: Platform | str, readiness: dict[str, bool] | bool = False, live_enabled: bool = False, ledger: ActionLedger | None = None):
        self.platform = Platform(platform)
        self.readiness = readiness
        self.live_enabled = live_enabled
        self.ledger = ledger
        self._executed: set[str] = set()

    def execute(self, envelope: ActionEnvelope) -> dict[str, Any]:
        if envelope.target.platform != self.platform:
            raise AdapterError(f"wrong platform for {self.platform.value} adapter")
        if self.ledger is not None:
            try:
                state = self.ledger.state(envelope.action_id)
            except LedgerError as exc:
                raise AdapterError("external side effects require an action ledger record") from exc
        else:
            state = envelope.state
        if envelope.mode == "live":
            if self.ledger is None:
                raise AdapterError("external side effects require an action ledger record")
            if state not in {"approved_for_live", "scheduled", "executing"} or envelope.approval.state not in {ApprovalState.APPROVED_FOR_LIVE, ApprovalState.SCHEDULED, ApprovalState.EXECUTING}:
                raise AdapterError("live adapter blocked: state is not approved")
            if not self.live_enabled or not _readiness_ok(self.readiness):
                raise AdapterError("live adapter blocked: readiness gates are not complete")
            if envelope.execution["idempotency_key"] in self._executed:
                raise AdapterError("duplicate idempotency key")
            self._executed.add(envelope.execution["idempotency_key"])
        payload = {
            "ok": True,
            "dry_run": envelope.mode == "dry_run",
            "adapter": self.platform.value,
            "platform": envelope.platform,
            "action_type": envelope.action_type.value,
            "content_hash": envelope.content.content_hash,
            "idempotency_key": envelope.execution["idempotency_key"],
            "network_write": envelope.mode == "live",
            "remote_id": None if envelope.mode == "dry_run" else f"{self.platform.value}-mock-{envelope.action_id}",
        }
        if envelope.action_type == ActionType.REPLY_TO_POST:
            payload["reply_to_post"] = envelope.target.post_id
            payload["target_post_id"] = envelope.target.post_id
        return payload


class MockXAdapter(MockSocialAdapter):
    def __init__(self, ledger: ActionLedger | None = None, readiness: dict[str, bool] | bool = False, live_enabled: bool = False):
        if isinstance(ledger, dict) or isinstance(ledger, bool):
            readiness = ledger
            ledger = None
        super().__init__(Platform.X, readiness=readiness, live_enabled=live_enabled, ledger=ledger)

    def publish_post(self, envelope: ActionEnvelope) -> AdapterResult:
        if envelope.action_type != ActionType.PUBLISH_POST:
            raise AdapterError("x publish_post requires publish_post envelope")
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], "x", result.get("remote_id"), result)

    def reply_to_post(self, envelope: ActionEnvelope) -> AdapterResult:
        if envelope.action_type != ActionType.REPLY_TO_POST:
            raise AdapterError("x reply_to_post requires reply_to_post envelope")
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], "x", result.get("remote_id"), result)

    def dry_run(self, envelope: ActionEnvelope) -> dict[str, Any]:
        data = DryRunAdapter(Platform.X).execute(envelope)
        data.update({"action_type": envelope.action_type.value, "target_post_id": envelope.target.post_id, "network_write": False})
        return data


class MockThreadsAdapter(MockSocialAdapter):
    def __init__(self, ledger: ActionLedger | None = None, readiness: dict[str, bool] | bool = False, live_enabled: bool = False):
        if isinstance(ledger, dict) or isinstance(ledger, bool):
            readiness = ledger
            ledger = None
        super().__init__(Platform.THREADS, readiness=readiness, live_enabled=live_enabled, ledger=ledger)

    def publish_post(self, envelope: ActionEnvelope) -> AdapterResult:
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], "threads", result.get("remote_id"), result)

    def dry_run(self, envelope: ActionEnvelope) -> dict[str, Any]:
        data = DryRunAdapter(Platform.THREADS).execute(envelope)
        data.update({"action_type": envelope.action_type.value, "target_post_id": envelope.target.post_id, "network_write": False})
        return data


class OfficialSocialAdapter:
    """Ledger-gated official social API adapter skeleton with dry-run and fake transport paths."""

    platform: Platform = Platform.LOCAL
    name = "official"
    endpoint = "/publish"

    def __init__(self, ledger: ActionLedger, config: AdapterConfig | None = None, *, transport: FakeSocialHttpTransport | None = None) -> None:
        self.ledger = ledger
        self.config = config or AdapterConfig()
        self.transport = transport or FakeSocialHttpTransport()
        self._executed: set[str] = set()

    def render_preview(self, envelope: ActionEnvelope) -> AdapterResult:
        self._ensure_ledgered(envelope)
        if envelope.target.platform != self.platform:
            raise AdapterError(f"{self.name} adapter requires {self.platform.value} envelope")
        payload = self._payload(envelope, network_write=False)
        payload["preview"] = True
        self.ledger.record_adapter_result(envelope, self.name, payload)
        return AdapterResult(True, True, self.name, None, payload)

    def execute(self, envelope: ActionEnvelope) -> dict[str, Any]:
        self._ensure_ledgered(envelope)
        if envelope.target.platform != self.platform:
            raise AdapterError(f"{self.name} adapter requires {self.platform.value} envelope")
        if envelope.mode != "live":
            return self.render_preview(envelope).payload
        state = self.ledger.state(envelope.action_id)
        if state not in {"approved_for_live", "executing", "scheduled"} or envelope.approval.state not in {ApprovalState.APPROVED_FOR_LIVE, ApprovalState.EXECUTING, ApprovalState.SCHEDULED}:
            raise AdapterError("live official adapter blocked: ledger action is not approved")
        missing = _missing_readiness(self.config.readiness)
        if not self.config.enabled or not self.config.live_enabled or missing:
            raise AdapterError(f"live official adapter blocked: readiness incomplete ({', '.join(missing) or 'adapter disabled'})")
        key = envelope.execution["idempotency_key"]
        if key in self._executed:
            raise AdapterError("duplicate idempotency key")
        self._executed.add(key)
        correlation_id = envelope.metadata.get("correlation_id")
        remote = self.transport.post(self.endpoint, self._payload(envelope, network_write=True), idempotency_key=key, correlation_id=correlation_id)
        payload = {**self._payload(envelope, network_write=True), "remote_id": remote.get("remote_id"), "correlation_id": correlation_id}
        self.ledger.record_adapter_result(envelope, self.name, payload)
        return payload

    def _ensure_ledgered(self, envelope: ActionEnvelope) -> None:
        try:
            self.ledger.state(envelope.action_id)
        except LedgerError as exc:
            raise AdapterError("external side effects require an action ledger record") from exc

    def _payload(self, envelope: ActionEnvelope, *, network_write: bool) -> dict[str, Any]:
        return {
            "ok": True,
            "dry_run": not network_write,
            "adapter": self.name,
            "platform": self.platform.value,
            "action_type": envelope.action_type.value,
            "text": envelope.content.text,
            "content_hash": envelope.content.content_hash,
            "idempotency_key": envelope.execution["idempotency_key"],
            "correlation_id": envelope.metadata.get("correlation_id"),
            "network_write": network_write,
        }


class XOfficialAdapter(OfficialSocialAdapter):
    platform = Platform.X
    name = "x_official"
    endpoint = "/2/tweets"

    def publish_post(self, envelope: ActionEnvelope) -> AdapterResult:
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], self.name, result.get("remote_id"), result)

    def reply_to_post(self, envelope: ActionEnvelope) -> AdapterResult:
        if envelope.action_type != ActionType.REPLY_TO_POST:
            raise AdapterError("x reply_to_post requires reply_to_post envelope")
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], self.name, result.get("remote_id"), result)


class ThreadsOfficialAdapter(OfficialSocialAdapter):
    platform = Platform.THREADS
    name = "threads_official"
    endpoint = "/threads/publish"


class InstagramOfficialAdapter(OfficialSocialAdapter):
    platform = Platform.INSTAGRAM
    name = "instagram_graph_official"
    endpoint = "/instagram/content_publish"


class MockDiscordAdapter:
    name = "discord"

    def __init__(self, ledger: ActionLedger | None = None, config: AdapterConfig | None = None, allowed_channels: set[str] | frozenset[str] | list[str] | tuple[str, ...] | None = None):
        if allowed_channels is None and ledger is not None and not isinstance(ledger, ActionLedger):
            allowed_channels = ledger  # type: ignore[assignment]
            ledger = None
        self.ledger = ledger
        self.config = config or AdapterConfig(enabled=True, allowed_channels=list(allowed_channels or []))
        if allowed_channels is not None:
            self.config.allowed_channels = list(allowed_channels)

    def send_message(self, envelope: ActionEnvelope) -> AdapterResult:
        result = self.execute(envelope)
        return AdapterResult(True, result["dry_run"], "discord", result.get("remote_id"), result)

    def dry_run(self, envelope: ActionEnvelope) -> dict[str, Any]:
        if self.config.allowed_channels and envelope.target.account_or_channel_id not in self.config.allowed_channels:
            raise AdapterError("discord channel is not allowlisted")
        return DryRunAdapter(Platform.DISCORD).execute(envelope)

    def execute(self, envelope: ActionEnvelope) -> dict[str, Any]:
        if envelope.target.platform != Platform.DISCORD:
            raise AdapterError("discord adapter requires discord envelope")
        if self.config.allowed_channels and envelope.target.account_or_channel_id not in self.config.allowed_channels:
            raise AdapterError("discord channel is not allowlisted")
        if envelope.mode == "live":
            if self.ledger is None:
                raise AdapterError("external side effects require an action ledger record")
            try:
                state = self.ledger.state(envelope.action_id)
            except LedgerError as exc:
                raise AdapterError("external side effects require an action ledger record") from exc
            if state not in {"approved_for_live", "scheduled", "executing"} or envelope.approval.state not in {ApprovalState.APPROVED_FOR_LIVE, ApprovalState.SCHEDULED, ApprovalState.EXECUTING}:
                raise AdapterError("live adapter blocked: state is not approved")
        return {**DryRunAdapter(Platform.DISCORD).execute(envelope), "adapter": "discord"}


class Executor:
    """Compatibility executor exported from adapters for older tests."""

    def __init__(self, ledger: ActionLedger, config: AppConfig):
        self.ledger = ledger
        self.config = config
        self.dry_run = DryRunAdapter()
        self.x = MockXAdapter(ledger, readiness=config.adapter("x").readiness, live_enabled=config.adapter("x").live_enabled)
        self.threads = MockThreadsAdapter(ledger, readiness=config.adapter("threads").readiness, live_enabled=config.adapter("threads").live_enabled)
        self.instagram = InstagramOfficialAdapter(ledger, config.adapter("instagram"))
        self.discord = MockDiscordAdapter(ledger, config.adapter("discord"))

    def execute(self, action_id: str) -> AdapterResult:
        env = self.ledger.get_action(action_id)
        state = self.ledger.state(action_id)
        if env.mode == "dry_run":
            if state not in {"dry_run_ready", "needs_human_approval", "approved_for_live"}:
                raise AdapterError(f"dry-run execution blocked from state {state}")
            payload = self.dry_run.execute(env)
            self.ledger.record_adapter_result(env, "dry_run", payload)
            self.ledger.transition(action_id, "dry_run_completed", actor="executor", payload={"result": payload})
            return AdapterResult(True, True, "dry_run", None, payload)
        if self.config.runtime.paused:
            raise AdapterError("executor paused")
        executing = self.ledger.transition(action_id, "executing", actor="executor")
        if env.platform == "x":
            result = self.x.execute(executing)
            adapter = "x"
        elif env.platform == "threads":
            result = self.threads.execute(executing)
            adapter = "threads"
        elif env.platform == "instagram":
            result = self.instagram.execute(executing)
            adapter = "instagram_graph_official"
        elif env.platform == "discord":
            result = self.discord.execute(executing)
            adapter = "discord"
        else:
            raise AdapterError("no live adapter for envelope")
        self.ledger.record_adapter_result(env, adapter, result)
        self.ledger.transition(action_id, "completed", actor="executor", payload={"result": result})
        return AdapterResult(True, False, adapter, result.get("remote_id"), result)
