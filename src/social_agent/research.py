from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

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
