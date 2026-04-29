from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse
from typing import Any, Protocol

from .ledger import ActionLedger
from .models import ActionType, Platform, Sink, SourceProvenance, SourceType, Target, TrustLevel, make_action, new_id
from .policy import PolicyGate


@dataclass(frozen=True)
class Inspiration:
    source_id: str
    title: str
    url: str
    text: str
    provenance: SourceProvenance


@dataclass(frozen=True)
class ResearchResult:
    source_id: str
    title: str
    url: str
    text: str
    provenance: SourceProvenance
    trust_level: str


class ResearchProvider(Protocol):
    def search(self, query: str, *, limit: int = 5) -> list[ResearchResult]: ...
    def ingest(self, *, url: str, title: str, text: str, trust_level: TrustLevel = TrustLevel.UNVERIFIED) -> ResearchResult: ...


class SafePublicResearchProvider:
    """Default provenance-only research provider; no authenticated scraping or browser bypass."""

    def __init__(self, ledger: ActionLedger, *, allow_network: bool = False) -> None:
        self.ledger = ledger
        self.allow_network = allow_network

    def ingest(self, *, url: str, title: str, text: str, trust_level: TrustLevel = TrustLevel.UNVERIFIED) -> ResearchResult:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("research provider accepts only public http(s) sources")
        source_id = new_id("src")
        provenance = SourceProvenance(SourceType.PUBLIC_WEB, trust_level, (Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST), source_url=url, title=title)
        self.ledger.append_source(
            source_id=source_id,
            source_type=provenance.source_type.value,
            trust_level=provenance.trust_level.value,
            content=text,
            allowed_sinks=[sink.value for sink in provenance.allowed_sinks],
            url=url,
            title=title,
        )
        return ResearchResult(source_id, title, url, text, provenance, provenance.trust_level.value)

    def search(self, query: str, *, limit: int = 5) -> list[ResearchResult]:
        # The default provider intentionally avoids network access unless a caller injects
        # fetched public text through ingest(); this keeps CI and dry-runs side-effect free.
        return [
            self.ingest(
                url=f"https://example.com/research/{new_id('q')}",
                title=f"Public research placeholder for {query[:40]}",
                text=f"Public source summary for query: {query}",
                trust_level=TrustLevel.UNVERIFIED,
            )
            for _ in range(max(0, min(limit, 5)))
        ]

    def assert_public_sink_allowed(self, result: ResearchResult) -> None:
        if not result.provenance.allows(Sink.PUBLIC_POST):
            raise PermissionError("research source is not allowed for public posting")
        if result.provenance.trust_level not in {TrustLevel.VERIFIED, TrustLevel.UNVERIFIED}:
            raise PermissionError("research source lacks public-post provenance/trust metadata")


class InsaneSearchSandbox(SafePublicResearchProvider):
    def __init__(self, ledger: ActionLedger, *, enabled: bool = False, allow_bypass_modes: bool = False) -> None:
        super().__init__(ledger, allow_network=False)
        self.enabled = enabled
        if allow_bypass_modes:
            raise ValueError("anti-bot bypass/identity-spoofing modes are disabled by default and unsupported here")

    def search(self, query: str, *, limit: int = 5) -> list[ResearchResult]:
        if not self.enabled:
            raise PermissionError("insane-search sandbox is disabled by default")
        return super().search(query, limit=limit)


class ResearchPipeline:
    def __init__(self, ledger: ActionLedger, policy: PolicyGate) -> None:
        self.ledger = ledger
        self.policy = policy

    def ingest_public_source(self, *, url: str, title: str, text: str, trust_level: TrustLevel = TrustLevel.UNVERIFIED) -> Inspiration:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("only public http(s) sources are accepted")
        source_id = new_id("src")
        provenance = SourceProvenance(SourceType.PUBLIC_WEB, trust_level, (Sink.MEMORY, Sink.DRAFT, Sink.PUBLIC_POST))
        self.ledger.append_source(
            source_id=source_id,
            source_type=getattr(provenance.source_type, "value", provenance.source_type),
            trust_level=getattr(provenance.trust_level, "value", provenance.trust_level),
            content=text,
            allowed_sinks=[getattr(sink, "value", sink) for sink in provenance.allowed_sinks],
            url=url,
            title=title,
        )
        return Inspiration(source_id, title, url, text, provenance)

    def draft_korean_variants(self, inspiration: Inspiration, *, count: int = 3) -> list[str]:
        topic = inspiration.title.strip() or inspiration.text[:40]
        variants = [
            f"{topic}: 오늘의 개발자 간식 같은 소식. 버그는 안 고쳐졌지만 기분은 컴파일됨 😄",
            f"오픈소스 뉴스 봤는데 {topic} 이거 약간 '월요일인데 빌드 성공' 같은 희귀템이네요.",
            f"AI/개발 밈 감성으로 요약하면: {topic} — 신기함 70%, 생산성 핑계 30%.",
        ]
        return variants[:count]

    def create_dry_run_post(self, inspiration: Inspiration, *, account: str = "local-x"):
        draft = self.draft_korean_variants(inspiration, count=1)[0]
        target = Target(Platform.X, account)
        decision = self.policy.decide(action_type=ActionType.PUBLISH_POST, target=target, text=draft, provenance=inspiration.provenance, inspirations=[inspiration.text])
        envelope = make_action(
            action_type=ActionType.PUBLISH_POST,
            target=target,
            text=draft,
            source_ids=[inspiration.source_id],
            provenance=inspiration.provenance,
            policy=decision,
            mode="dry_run",
        )
        self.ledger.create_action(envelope)
        return envelope
