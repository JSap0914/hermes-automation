from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class AdapterConfig:
    enabled: bool = False
    live_enabled: bool = False
    credential_profile_id: str | None = None
    artifact_dir: str | None = None
    readiness: dict[str, bool] = field(default_factory=lambda: {
        "docs_reviewed": False,
        "scopes_documented": False,
        "mocked_tests_passed": False,
        "dry_run_preview_passed": False,
        "policy_wired": False,
        "rate_limits_configured": False,
        "idempotency_tests_passed": False,
        "manual_live_enable": False,
    })
    allowed_channels: list[str] = field(default_factory=list)
    allowed_users: list[str] = field(default_factory=list)
    owner_ids: list[str] = field(default_factory=list)

    def ready_for_live(self) -> bool:
        required = [
            "docs_reviewed",
            "scopes_documented",
            "mocked_tests_passed",
            "dry_run_preview_passed",
            "policy_wired",
            "rate_limits_configured",
            "idempotency_tests_passed",
            "manual_live_enable",
        ]
        return self.enabled and self.live_enabled and all(self.readiness.get(k, False) for k in required)

    @property
    def ready(self) -> bool:
        return self.ready_for_live()

    @property
    def can_live(self) -> bool:
        return self.ready_for_live()


@dataclass(slots=True)
class RuntimeConfig:
    dry_run_default: bool = True
    paused: bool = False
    database_path: str = ".local/social_agent.sqlite3"
    raw_log_dir: str = "memory/raw"
    wiki_dir: str = "memory/wiki"
    safe_mode: bool = True


@dataclass(slots=True)
class PolicyConfig:
    platform_policy_version: str = "2026-04-28"
    max_post_chars: int = 280
    similarity_threshold: float = 0.82
    allow_autonomous_live: bool = False


@dataclass(slots=True)
class BrainConfig:
    provider: str = "hermes"
    hermes_command: str = "hermes"
    artifacts_dir: str = ".local/artifacts"
    codex_profile_id: str = "codex-local"
    claude_profile_id: str = "claude-local"


@dataclass(slots=True)
class MemoryConfig:
    provider: str = "wiki"
    wiki_dir: str = "memory/wiki"


@dataclass(slots=True)
class ResearchConfig:
    provider: str = "safe_public"
    allow_network: bool = False
    insane_search_enabled: bool = False


@dataclass(slots=True)
class ExperimentalConfig:
    private_session_enabled: bool = False
    experimental_cookie_write: bool = False
    anti_bot_bypass_enabled: bool = False


@dataclass(slots=True)
class AgentDirectoryEntry:
    name: str
    channel_id: str
    repo: str = "."
    timeout_seconds: int = 1800


@dataclass(slots=True, init=False)
class AppConfig:
    runtime: RuntimeConfig
    policy: PolicyConfig
    brain: BrainConfig
    memory: MemoryConfig
    research: ResearchConfig
    experimental: ExperimentalConfig
    adapters: dict[str, AdapterConfig]
    agents: list[AgentDirectoryEntry]

    def __init__(
        self,
        database_path: str | os.PathLike[str] | None = None,
        *,
        dry_run_default: bool = True,
        paused: bool = False,
        runtime: RuntimeConfig | None = None,
        policy: PolicyConfig | None = None,
        brain: BrainConfig | None = None,
        memory: MemoryConfig | None = None,
        research: ResearchConfig | None = None,
        experimental: ExperimentalConfig | None = None,
        adapters: dict[str, AdapterConfig] | None = None,
        agents: list[AgentDirectoryEntry] | None = None,
    ) -> None:
        self.runtime = runtime or RuntimeConfig(dry_run_default=dry_run_default, paused=paused)
        if database_path is not None:
            self.runtime.database_path = str(database_path)
        self.policy = policy or PolicyConfig()
        self.brain = brain or BrainConfig()
        self.memory = memory or MemoryConfig()
        self.research = research or ResearchConfig()
        self.experimental = experimental or ExperimentalConfig()
        self.adapters = adapters or {
            "x": AdapterConfig(),
            "threads": AdapterConfig(),
            "instagram": AdapterConfig(),
            "discord": AdapterConfig(enabled=True, allowed_channels=["dev-agent-test", "control"], allowed_users=["owner"]),
            "telegram": AdapterConfig(enabled=True, owner_ids=["owner"]),
        }
        self.agents = agents or [AgentDirectoryEntry("codex-local", "dev-agent-test")]

    def adapter(self, name: str) -> AdapterConfig:
        return self.adapters.setdefault(name, AdapterConfig())

    @property
    def database_path(self) -> str:
        return self.runtime.database_path

    @property
    def wiki_dir(self) -> str:
        return self.runtime.wiki_dir

    @property
    def raw_log_dir(self) -> str:
        return self.runtime.raw_log_dir

    @property
    def dry_run_default(self) -> bool:
        return self.runtime.dry_run_default

    @property
    def paused(self) -> bool:
        return self.runtime.paused


def _parse_scalar(value: str) -> Any:
    value = value.strip().strip('"').strip("'")
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [part.strip().strip('"').strip("'") for part in inner.split(",")]
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def _minimal_yaml(path: Path) -> dict[str, Any]:
    """Tiny parser for the committed config.example.yaml shape; avoids PyYAML dependency."""
    if not path.exists():
        return {}
    root: dict[str, Any] = {}
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if line.startswith("-"):
            # The default config only uses list-of-map under agents.allowed; handled by defaults.
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if value.strip() == "":
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_scalar(value)
    return root


def load_config(path: str | os.PathLike[str] | None = None) -> AppConfig:
    path = path or os.environ.get("SOCIAL_AGENT_CONFIG", "config.example.yaml")
    data = _minimal_yaml(Path(path))
    cfg = AppConfig()
    runtime = data.get("runtime", {})
    for key in RuntimeConfig.__dataclass_fields__:
        if key in runtime:
            setattr(cfg.runtime, key, runtime[key])
    policy = data.get("policy", {})
    for key in PolicyConfig.__dataclass_fields__:
        if key in policy:
            setattr(cfg.policy, key, policy[key])
    brain = data.get("brain", {})
    for key in BrainConfig.__dataclass_fields__:
        if key in brain:
            setattr(cfg.brain, key, brain[key])
    memory = data.get("memory", {})
    for key in MemoryConfig.__dataclass_fields__:
        if key in memory:
            setattr(cfg.memory, key, memory[key])
    research = data.get("research", {})
    for key in ResearchConfig.__dataclass_fields__:
        if key in research:
            setattr(cfg.research, key, research[key])
    experimental = data.get("experimental", {})
    for key in ExperimentalConfig.__dataclass_fields__:
        if key in experimental:
            setattr(cfg.experimental, key, experimental[key])
    adapters = data.get("adapters", {})
    for name, adata in adapters.items():
        adapter = cfg.adapter(name)
        if isinstance(adata, dict):
            for key in ("enabled", "live_enabled", "credential_profile_id", "artifact_dir", "allowed_channels", "allowed_users", "owner_ids"):
                if key in adata:
                    setattr(adapter, key, adata[key])
            if isinstance(adata.get("readiness"), dict):
                adapter.readiness.update(adata["readiness"])
    if os.environ.get("SOCIAL_AGENT_DB"):
        cfg.runtime.database_path = os.environ["SOCIAL_AGENT_DB"]
    live = os.environ.get("SOCIAL_AGENT_LIVE_ENABLED")
    if live and live.lower() not in {"1", "true", "yes"}:
        for adapter in cfg.adapters.values():
            adapter.live_enabled = False
    return cfg
