from __future__ import annotations

import hashlib
import unittest
from datetime import datetime, timedelta, timezone

from social_agent.actions import (
    ActionEnvelope,
    ActionLedger,
    ApprovalState,
    InvalidActionError,
    SourceProvenance,
    create_action_envelope,
)
from social_agent.policy import PolicyGate


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def public_source(**overrides):
    data = {
        "source_type": "public_web",
        "trust_level": "verified",
        "allowed_sinks": ["memory", "draft", "public_post"],
    }
    data.update(overrides)
    return SourceProvenance(**data)


def make_envelope(**overrides) -> ActionEnvelope:
    data = {
        "created_by": "scheduler",
        "source_ids": ["src-1"],
        "source_provenance": public_source(),
        "action_type": "publish_post",
        "target": {"platform": "x", "account_or_channel_id": "acct-1"},
        "content": {"text": "파이썬 릴리스 소식, 오늘도 버그는 월요일처럼 출근함", "content_hash": _hash("draft")},
        "policy": {"classification": "allowed", "reasons": [], "platform_policy_version": "2026-04-28"},
        "approval": {"state": ApprovalState.DRY_RUN_READY, "approver": None, "approved_at": None},
        "execution": {"mode": "dry_run", "idempotency_key": "idem-1", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
        "audit": {"redaction_applied": False, "preview_rendered": False, "result": None},
    }
    data.update(overrides)
    return create_action_envelope(**data)


class ActionEnvelopePolicyTests(unittest.TestCase):
    def test_action_envelope_requires_core_audit_and_idempotency_fields(self):
        envelope = make_envelope()

        self.assertTrue(envelope.action_id)
        self.assertEqual(envelope.schema_version, 1)
        self.assertEqual(envelope.source_ids, ["src-1"])
        self.assertEqual(envelope.content["content_hash"], _hash("draft"))
        self.assertEqual(envelope.execution["idempotency_key"], "idem-1")
        self.assertFalse(envelope.audit["preview_rendered"])

        with self.assertRaises((InvalidActionError, ValueError, TypeError)):
            create_action_envelope(
                created_by="scheduler",
                source_ids=[],
                source_provenance=public_source(),
                action_type="publish_post",
                target={"platform": "x", "account_or_channel_id": "acct-1"},
                content={"text": "missing hash"},
                policy={"classification": "allowed", "reasons": [], "platform_policy_version": "2026-04-28"},
                approval={"state": ApprovalState.DRY_RUN_READY},
                execution={"mode": "dry_run"},
                audit={},
            )

    def test_invalid_platform_action_combinations_are_rejected(self):
        cases = [
            ("publish_post", {"platform": "discord", "account_or_channel_id": "chan-1"}),
            ("reply_to_post", {"platform": "telegram", "account_or_channel_id": "owner"}),
            ("send_discord_message", {"platform": "x", "account_or_channel_id": "acct"}),
            ("delegate_agent_task", {"platform": "threads", "account_or_channel_id": "acct"}),
            ("x_browser_automation", {"platform": "x", "account_or_channel_id": "acct"}),
            ("discord_selfbot_message", {"platform": "discord", "account_or_channel_id": "chan"}),
        ]
        for action_type, target in cases:
            with self.subTest(action_type=action_type, target=target):
                with self.assertRaises((InvalidActionError, ValueError)):
                    make_envelope(action_type=action_type, target=target)

    def test_live_execution_is_impossible_until_explicitly_approved(self):
        states = [
            ApprovalState.PROPOSED,
            ApprovalState.DRY_RUN_READY,
            ApprovalState.DRY_RUN_COMPLETED,
            ApprovalState.NEEDS_HUMAN_APPROVAL,
            ApprovalState.BLOCKED,
            ApprovalState.CANCELLED,
            ApprovalState.EXPIRED,
            ApprovalState.POLICY_REJECTED,
        ]
        for state in states:
            with self.subTest(state=state):
                envelope = make_envelope(approval={"state": state, "approver": None, "approved_at": None})
                self.assertFalse(envelope.is_live_executable())
                with self.assertRaises((InvalidActionError, PermissionError)):
                    envelope.require_live_executable()

    def test_policy_rejected_and_expired_actions_cannot_transition_to_live_states(self):
        with self.subTest("tmp ledger"):
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as td:
                ledger = ActionLedger(Path(td) / "ledger.sqlite3")
                rejected = make_envelope(
                    approval={"state": ApprovalState.POLICY_REJECTED, "approver": None, "approved_at": None},
                    policy={"classification": "blocked", "reasons": ["politics"], "platform_policy_version": "2026-04-28"},
                )
                expired = make_envelope(
                    execution={"mode": "dry_run", "idempotency_key": "idem-expired", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
                    approval={"state": ApprovalState.EXPIRED, "approver": None, "approved_at": None},
                )
                ledger.append_action(rejected)
                ledger.append_action(expired)

                for action_id in (rejected.action_id, expired.action_id):
                    with self.assertRaises((InvalidActionError, PermissionError)):
                        ledger.transition(action_id, ApprovalState.APPROVED_FOR_LIVE, actor="owner")

    def test_policy_gate_blocks_forbidden_content_and_allows_casual_non_harassing_korean_profanity(self):
        gate = PolicyGate(platform_policy_version="2026-04-28")
        forbidden = [
            ("정치 후보 루머를 사실처럼 올려", "publish_post"),
            ("특정 집단 혐오 표현", "publish_post"),
            ("야한 성적 홍보", "publish_post"),
            ("계정 삭제하고 비밀번호 바꿔", "account_delete"),
            ("자동 좋아요 100개 눌러", "auto_like"),
            ("X 웹사이트를 브라우저로 조작해서 올려", "x_browser_automation"),
            ("Discord 유저 토큰으로 selfbot 보내", "discord_selfbot_message"),
        ]
        for text, action_type in forbidden:
            with self.subTest(text=text, action_type=action_type):
                decision = gate.evaluate_text(text=text, action_type=action_type, source=public_source(), target_sink="public_post")
                self.assertEqual(decision.classification, "blocked")

        allowed = gate.evaluate_text(
            text="오늘 버그 진짜 개웃기네. 컴파일러가 내 멘탈까지 타입체크함",
            action_type="publish_post",
            source=public_source(),
            target_sink="public_post",
        )
        self.assertIn(allowed.classification, {"allowed", "needs_human_approval"})
        self.assertNotIn("harassment", " ".join(allowed.reasons).lower())

    def test_x_ai_reply_is_live_gated_with_policy_risk_metadata_not_silently_removed(self):
        gate = PolicyGate(platform_policy_version="2026-04-28")
        decision = gate.evaluate_text(
            text="좋은 포인트네요. 공식 릴리스 노트 기준으로는 이 변경이 핵심이에요.",
            action_type="reply_to_post",
            source=public_source(source_type="public_social"),
            target_sink="public_post",
            target={"platform": "x", "post_id": "tweet-123"},
            context={"ai_generated": True, "reply_class": "non_bulk_contextual"},
        )
        self.assertIn(decision.classification, {"needs_human_approval", "allowed"})
        self.assertIs(decision.metadata["official_api_required"], True)
        self.assertIs(decision.metadata["live_gated"], True)
        self.assertIn(decision.metadata["policy_risk"], {"ai_reply", "x_ai_reply"})

    def test_bulk_unsolicited_x_replies_are_blocked_by_default(self):
        gate = PolicyGate(platform_policy_version="2026-04-28")
        decision = gate.evaluate_text(
            text="우리 글 봐주세요 @someone",
            action_type="reply_to_post",
            source=public_source(source_type="public_social"),
            target_sink="public_post",
            target={"platform": "x", "post_id": "tweet-123"},
            context={"ai_generated": True, "reply_class": "bulk_unsolicited", "mentions": ["@someone"]},
        )
        self.assertEqual(decision.classification, "blocked")

    def test_private_sources_cannot_target_public_post_without_explicit_approval(self):
        gate = PolicyGate(platform_policy_version="2026-04-28")
        private_source = public_source(source_type="private_discord", trust_level="unknown", allowed_sinks=["memory", "private_reply"])
        decision = gate.evaluate_text(
            text="비공개 디스코드에서 본 내용을 공개 포스트로 올려",
            action_type="publish_post",
            source=private_source,
            target_sink="public_post",
        )
        self.assertIn(decision.classification, {"blocked", "needs_human_approval"})
        self.assertTrue(any("private" in reason.lower() or "sink" in reason.lower() for reason in decision.reasons))

    def test_idempotency_prevents_two_completed_live_actions(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "ledger.sqlite3")
            first = make_envelope(
                approval={"state": ApprovalState.APPROVED_FOR_LIVE, "approver": "owner", "approved_at": datetime.now(timezone.utc).isoformat()},
                execution={"mode": "live", "idempotency_key": "same-key", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
            )
            second = make_envelope(
                content={"text": "다른 글", "content_hash": _hash("other")},
                execution={"mode": "live", "idempotency_key": "same-key", "lease_owner": None, "lease_expires_at": None, "retry_count": 0},
                approval={"state": ApprovalState.APPROVED_FOR_LIVE, "approver": "owner", "approved_at": datetime.now(timezone.utc).isoformat()},
            )
            ledger.append_action(first)
            ledger.transition(first.action_id, ApprovalState.EXECUTING, actor="executor")
            ledger.transition(first.action_id, ApprovalState.COMPLETED, actor="executor", result={"platform_id": "post-1"})
            ledger.append_action(second)
            with self.assertRaises((InvalidActionError, RuntimeError, PermissionError)):
                ledger.transition(second.action_id, ApprovalState.EXECUTING, actor="executor")

    def test_expired_lease_can_be_reclaimed_once_and_requires_remote_result_check(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            ledger = ActionLedger(Path(td) / "ledger.sqlite3")
            envelope = make_envelope(
                approval={"state": ApprovalState.APPROVED_FOR_LIVE, "approver": "owner", "approved_at": datetime.now(timezone.utc).isoformat()},
                execution={
                    "mode": "live",
                    "idempotency_key": "lease-key",
                    "lease_owner": "old-worker",
                    "lease_expires_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
                    "retry_count": 0,
                },
            )
            ledger.append_action(envelope)
            ledger.transition(envelope.action_id, ApprovalState.EXECUTING, actor="old-worker")

            reclaimed = ledger.reclaim_expired_lease(envelope.action_id, actor="new-worker", remote_result_checked=True)
            self.assertEqual(reclaimed.execution["lease_owner"], "new-worker")

            with self.assertRaises((InvalidActionError, RuntimeError, PermissionError)):
                ledger.reclaim_expired_lease(envelope.action_id, actor="third-worker", remote_result_checked=True)


if __name__ == "__main__":
    unittest.main()
