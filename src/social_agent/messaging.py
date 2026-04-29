from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ledger import ActionLedger
from .models import ActionType, Platform, Sink, SourceProvenance, SourceType, TrustLevel, make_action, new_id
from .policy import PolicyGate


@dataclass(frozen=True)
class InboundMessage:
    surface: str
    user_id: str
    channel_id: str
    text: str
    private_reply_allowed: bool = True


@dataclass(frozen=True)
class MessagingResult:
    accepted: bool
    rejected: bool = False
    reason: str = ""
    action_id: str | None = None
    reply_preview: str | None = None
    adapter_called: bool = False


class FakeAgentMessengerClient:
    def __init__(self) -> None:
        self.outbound_previews: list[dict[str, Any]] = []

    def preview_private_reply(self, channel_id: str, text: str) -> dict[str, Any]:
        payload = {"channel_id": channel_id, "text": text, "network_write": False, "private_reply": True}
        self.outbound_previews.append(payload)
        return payload


class MessagingControlPlane:
    """Normalize inbound messaging events to ledgered control_command actions."""

    def __init__(self, ledger: ActionLedger, *, allowed_users: set[str] | None = None, allowed_channels: set[str] | None = None, client: FakeAgentMessengerClient | None = None) -> None:
        self.ledger = ledger
        self.allowed_users = allowed_users or {"owner"}
        self.allowed_channels = allowed_channels or {"control", "dev-agent-test"}
        self.client = client or FakeAgentMessengerClient()
        self.policy = PolicyGate(allowed_discord_channels=frozenset(self.allowed_channels))

    def handle_inbound(self, msg: InboundMessage) -> MessagingResult:
        if msg.user_id not in self.allowed_users or msg.channel_id not in self.allowed_channels:
            return MessagingResult(False, rejected=True, reason="unauthorized messaging command")
        platform = Platform.DISCORD if msg.surface == "discord" else Platform.TELEGRAM if msg.surface == "telegram" else Platform.LOCAL
        provenance = SourceProvenance(SourceType.PRIVATE_DISCORD if platform == Platform.DISCORD else SourceType.PRIVATE_DM, TrustLevel.UNKNOWN, (Sink.PRIVATE_REPLY, Sink.MEMORY))
        env = make_action(
            action_type=ActionType.CONTROL_COMMAND,
            platform=platform,
            text=msg.text,
            source_ids=[new_id("msg")],
            provenance=provenance,
            account_or_channel_id=msg.channel_id,
            created_by=msg.user_id,
            metadata={"surface": msg.surface, "private_reply_allowed": msg.private_reply_allowed},
        )
        env = self.policy.apply(env)
        self.ledger.create_action(env, actor=msg.user_id)
        preview = self.client.preview_private_reply(msg.channel_id, f"Queued dry-run task {env.action_id}")
        return MessagingResult(True, action_id=env.action_id, reply_preview=preview["text"], adapter_called=False)
