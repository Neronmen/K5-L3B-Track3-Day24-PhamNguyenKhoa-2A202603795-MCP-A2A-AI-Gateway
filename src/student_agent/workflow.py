"""Multi-agent complaint investigation: coordinator -> specialists -> policy -> verifier.

Every conclusion comes from MCP evidence; the customer message is only used to route work.
Agents degrade with ``gateway.try_call`` instead of guessing when a source is unreachable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

MONEY_EPS = 0.005  # tolerance when comparing BRL amounts (half a cent)

CONFIDENCE_CLEAR = 0.9  # rule fired on complete, consistent evidence
CONFIDENCE_CONTRADICTED = 0.85  # evidence contradicts the claim
CONFIDENCE_ABSENT = 0.4  # entity absent: we know little, keep it low
CONFIDENCE_DEGRADED = 0.2  # a required source was unreachable

# Claim routing only (never used as a fact).
PAYMENT_WORDS = re.compile(
    r"charged|charge|payment|amount taken|does not match|twice|double", re.IGNORECASE
)
DELIVERY_WORDS = re.compile(
    r"late|promised date|never received|arrived|delivery|package", re.IGNORECASE
)


class SourceUnavailable(Exception):
    """A required MCP source failed after the gateway's retries."""

    def __init__(self, tool: str, kind: str) -> None:
        super().__init__(f"{tool}:{kind}")
        self.tool = tool
        self.kind = kind


def _money(value: float) -> float:
    return round(float(value) + 1e-9, 2)


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "").replace("T", " "))


@dataclass
class Finding:
    """What the coordinator assembles before the verifier checks it."""

    primary_issue: str
    case_status: str
    confidence: float
    causes: list[str]
    parties: list[dict[str, Any]]
    actions: list[str]
    refund_lines: list[dict[str, Any]] = field(default_factory=list)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    claim_verdict: str = "supported"


class CaseContext:
    """Per-case blackboard: evidence received, refs cited and trace helpers."""

    def __init__(self, case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter):
        self.case = case
        self.cid: str = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.received: set[str] = set()  # every ref the gateway returned in this case
        self.cited: list[str] = []  # refs that support the conclusion (go to output)
        self.entities: dict[str, list[str]] = {
            "order_ids": [], "item_ids": [], "seller_ids": [],
            "payment_references": [], "shipment_ids": [],
        }

    # ---- trace helpers -------------------------------------------------------------
    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str] | None = None) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code, evidence_refs=refs or None)

    # ---- evidence ------------------------------------------------------------------
    async def fetch(self, agent: str, tool: str, **args: str) -> dict[str, Any]:
        """Call one MCP tool for this case; record the ref and the consumption event."""
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **args)
        if not outcome.ok or outcome.evidence is None:
            raise SourceUnavailable(tool, str(outcome.error_kind))
        evidence = outcome.evidence
        ref = evidence["evidence_ref"]
        self.received.add(ref)
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[ref])
        return evidence

    def cite(self, *evidence: dict[str, Any] | None) -> None:
        for item in evidence:
            if item and item["evidence_ref"] not in self.cited:
                self.cited.append(item["evidence_ref"])

    def add_entity(self, kind: str, *values: str | None) -> None:
        for value in values:
            if value and value not in self.entities[kind]:
                self.entities[kind].append(value)


# ======================================================================================
# Specialist agents: each one only calls the tools of its own domain.
# ======================================================================================


async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    found = order["data"].get("found", True)
    ctx.handoff("order-agent", "ORDER_FOUND" if found else "ORDER_NOT_FOUND",
                [order["evidence_ref"]])
    return order


async def item_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ITEMS")
    items = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
    count = len(items["data"].get("items") or [])
    ctx.handoff("order-agent", "ITEMS_FOUND" if count else "NO_ITEMS", [items["evidence_ref"]])
    return items


async def payment_agent(ctx: CaseContext, order_id: str, expected_total: float | None
                        ) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (evidence, analysis). ``expected_total`` = items price + freight, if known."""
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    evidence = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    captures = [p for p in evidence["data"].get("payments") or []
                if p.get("status", "captured") == "captured"]
    captured = _money(sum(p["payment_value"] for p in captures))

    duplicate = None
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    for p in sorted(captures, key=lambda x: x.get("payment_sequential", 0)):
        key = (p.get("authorization_id"), _money(p["payment_value"]))
        if key in seen:
            duplicate = p  # the later capture is the duplicate one
            break
        seen[key] = p

    if duplicate is not None:
        verdict = "DUPLICATE_CAPTURE"
    elif expected_total is not None and captured > expected_total + MONEY_EPS:
        verdict = "OVERCHARGE"
    elif expected_total is not None and len(captures) > 1 and abs(captured - expected_total) <= MONEY_EPS:
        verdict = "VALID_SPLIT"
    else:
        verdict = "RECONCILED"
    ctx.handoff("payment-agent", verdict, [evidence["evidence_ref"]])
    return evidence, {"verdict": verdict, "captures": captures, "captured": captured,
                      "duplicate": duplicate}


async def shipment_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_SHIPMENT")
    evidence = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    found = evidence["data"].get("found", True)
    ctx.handoff("shipment-agent", "SHIPMENT_FOUND" if found else "SHIPMENT_NOT_FOUND",
                [evidence["evidence_ref"]])
    return evidence


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    evidence = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    refunds = evidence["data"].get("refunds") or []
    statuses = {r.get("status") for r in refunds}
    code = ("REFUND_FAILED" if "failed" in statuses
            else "REFUND_PENDING" if "pending" in statuses
            else "REFUND_EXISTS" if refunds else "NO_REFUND")
    ctx.handoff("refund-agent", code, [evidence["evidence_ref"]])
    return evidence


async def policy_agent(ctx: CaseContext, topic: str, rule: str) -> dict[str, Any]:
    ctx.assign("policy-agent", f"POLICY_{topic.upper()}")
    evidence = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=rule, evidence_refs=[evidence["evidence_ref"]])
    ctx.handoff("policy-agent", rule, [evidence["evidence_ref"]])
    return evidence


# ======================================================================================
# Coordinator reasoning per order status
# ======================================================================================


def classify_claim(message: str) -> str:
    if DELIVERY_WORDS.search(message) and not PAYMENT_WORDS.search(message):
        return "delivery"
    if PAYMENT_WORDS.search(message) and not DELIVERY_WORDS.search(message):
        return "payment"
    if re.search(r"canceled|refund", message, re.IGNORECASE):
        return "refund"
    return "unknown"


async def handle_canceled(ctx: CaseContext, order: dict, order_id: str) -> Finding:
    payments, pay = await payment_agent(ctx, order_id, expected_total=None)
    refunds_ev = await refund_agent(ctx, order_id)
    refunds = refunds_ev["data"].get("refunds") or []
    failed = [r for r in refunds if r.get("status") == "failed"]
    pending = [r for r in refunds if r.get("status") == "pending"]

    if failed:
        policy = await policy_agent(ctx, "refund_sla", "REISSUE_FAILED_REFUND")
        ctx.cite(order, refunds_ev, policy)
        ctx.add_entity("payment_references", *(r.get("payment_reference") for r in failed))
        lines = [{"reason_code": "REFUND_REISSUE", "amount_brl": _money(r["amount"]),
                  "entity_id": r["refund_id"]} for r in failed]
        return Finding("refund_failed", "action_required", CONFIDENCE_CLEAR,
                       ["REFUND_FAILED_AT_PAYMENT_PROVIDER"],
                       [{"party_type": "payment_provider", "party_id": None}],
                       ["REISSUE_REFUND", "NOTIFY_CUSTOMER"], lines)
    if pending:
        policy = await policy_agent(ctx, "refund_sla", "REFUND_PENDING_WITHIN_SLA")
        ctx.cite(order, refunds_ev, policy)
        ctx.add_entity("payment_references", *(r.get("payment_reference") for r in pending))
        received = _ts(ctx.case.get("received_at"))
        overdue = any(received and _ts(r.get("expected_by")) and received > _ts(r["expected_by"])
                      for r in pending)
        if overdue:  # past the SLA: escalate instead of only informing
            return Finding("refund_pending", "action_required", 0.6, ["REFUND_PAST_SLA"],
                           [{"party_type": "platform", "party_id": None}],
                           ["ESCALATE_REFUND", "NOTIFY_CUSTOMER"])
        return Finding("refund_pending", "no_action", CONFIDENCE_CLEAR,
                       ["REFUND_IN_PROGRESS_WITHIN_SLA"],
                       [{"party_type": "platform", "party_id": None}],
                       ["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"])

    policy = await policy_agent(ctx, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    ctx.cite(order, payments, policy)
    ctx.add_entity("payment_references", *(p["payment_reference"] for p in pay["captures"]))
    if pay["captured"] <= MONEY_EPS:
        return Finding("unsupported_claim", "no_action", CONFIDENCE_CONTRADICTED,
                       ["NO_CAPTURE_FOUND"], [], ["EXPLAIN_TO_CUSTOMER"],
                       claim_verdict="unsupported")
    return Finding("canceled_order_paid", "action_required", CONFIDENCE_CLEAR,
                   ["ORDER_CANCELED_PAYMENT_CAPTURED"],
                   [{"party_type": "platform", "party_id": None}],
                   ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"],
                   [{"reason_code": "CANCELED_ORDER_REFUND", "amount_brl": pay["captured"],
                     "entity_id": order_id}])


async def handle_unavailable(ctx: CaseContext, order: dict, order_id: str) -> Finding:
    items_ev = await item_agent(ctx, order_id)
    items = items_ev["data"].get("items") or []
    expected = _money(sum(i["price"] + i["freight_value"] for i in items)) if items else None
    payments, pay = await payment_agent(ctx, order_id, expected_total=expected)
    policy = await policy_agent(ctx, "refund", "REFUND_FULL_CAPTURED_AMOUNT")
    ctx.cite(order, items_ev, payments, policy)
    ctx.add_entity("item_ids", *(i["item_id"] for i in items))
    ctx.add_entity("seller_ids", *(i.get("seller_id") for i in items))
    ctx.add_entity("payment_references", *(p["payment_reference"] for p in pay["captures"]))
    if pay["captured"] <= MONEY_EPS:
        return Finding("unsupported_claim", "no_action", CONFIDENCE_CONTRADICTED,
                       ["NO_CAPTURE_FOUND"], [], ["EXPLAIN_TO_CUSTOMER"],
                       claim_verdict="unsupported")
    return Finding("unavailable_order_paid", "action_required", CONFIDENCE_CLEAR,
                   ["ITEM_UNAVAILABLE_PAYMENT_CAPTURED"],
                   [{"party_type": "platform", "party_id": None}],
                   ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"],
                   [{"reason_code": "UNAVAILABLE_ORDER_REFUND", "amount_brl": pay["captured"],
                     "entity_id": order_id}])


async def handle_payment_claim(ctx: CaseContext, order: dict, order_id: str) -> Finding:
    items_ev = await item_agent(ctx, order_id)
    items = items_ev["data"].get("items") or []
    expected = _money(sum(i["price"] + i["freight_value"] for i in items))
    payments, pay = await payment_agent(ctx, order_id, expected_total=expected)
    ctx.add_entity("payment_references", *(p["payment_reference"] for p in pay["captures"]))
    ctx.add_entity("item_ids", *(i["item_id"] for i in items))

    verdict = pay["verdict"]
    if verdict == "DUPLICATE_CAPTURE":
        policy = await policy_agent(ctx, "payments", "REFUND_DUPLICATE_CAPTURE")
        ctx.cite(order, payments, items_ev, policy)
        dup = pay["duplicate"]
        return Finding("duplicate_charge", "action_required", CONFIDENCE_CLEAR,
                       ["DUPLICATE_CAPTURE_SAME_AUTHORIZATION"],
                       [{"party_type": "payment_provider", "party_id": None}],
                       ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"],
                       [{"reason_code": "DUPLICATE_CAPTURE", "amount_brl": _money(dup["payment_value"]),
                         "entity_id": dup["payment_reference"]}])
    if verdict == "OVERCHARGE":
        policy = await policy_agent(ctx, "payments", "REFUND_OVERCHARGE_DIFFERENCE")
        ctx.cite(order, payments, items_ev, policy)
        diff = _money(pay["captured"] - expected)
        return Finding("payment_mismatch", "action_required", CONFIDENCE_CLEAR,
                       ["CAPTURED_ABOVE_ORDER_TOTAL"],
                       [{"party_type": "platform", "party_id": None}],
                       ["REFUND_OVERCHARGE_DIFFERENCE", "NOTIFY_CUSTOMER"],
                       [{"reason_code": "OVERCHARGE", "amount_brl": diff, "entity_id": order_id}])
    if verdict == "VALID_SPLIT":
        policy = await policy_agent(ctx, "payments", "SPLIT_PAYMENT_VALID")
        ctx.cite(order, payments, items_ev, policy)
        return Finding("valid_split_payment", "no_action", CONFIDENCE_CLEAR,
                       ["SPLIT_PAYMENT_SUM_MATCHES_TOTAL"], [], ["EXPLAIN_SPLIT_PAYMENT_TO_CUSTOMER"],
                       claim_verdict="unsupported")
    # Single capture equal to the order total: the evidence contradicts the claim.
    policy = await policy_agent(ctx, "payments", "PAYMENT_RECONCILED")
    ctx.cite(order, payments, items_ev, policy)
    return Finding("unsupported_claim", "no_action", CONFIDENCE_CONTRADICTED,
                   ["PAYMENT_MATCHES_ORDER_TOTAL"], [], ["EXPLAIN_TO_CUSTOMER"],
                   claim_verdict="unsupported")


async def handle_delivery_claim(ctx: CaseContext, order: dict, order_id: str) -> Finding:
    shipment_ev = await shipment_agent(ctx, order_id)
    ship = shipment_ev["data"]
    od = order["data"]
    if not ship.get("found", True):
        ctx.cite(order, shipment_ev)
        return insufficient(ctx, "SHIPMENT_NOT_FOUND", CONFIDENCE_ABSENT)
    ctx.add_entity("shipment_ids", ship.get("shipment_id"))

    conflicts: list[dict[str, Any]] = []
    order_delivered, ship_delivered = od.get("order_delivered_customer_date"), ship.get("delivered_at")
    delivered = ship_delivered or order_delivered
    source_policy = None
    if order_delivered and ship_delivered and order_delivered != ship_delivered:
        source_policy = await policy_agent(ctx, "data_sources", "CARRIER_TRACKING_AUTHORITATIVE")
        delivered = ship_delivered
        conflicts.append({"field": "delivered_at", "sources": ["order", "shipment"],
                          "selected_source": "shipment",
                          "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE"})

    estimated = ship.get("estimated_delivery_date") or od.get("order_estimated_delivery_date")
    delivered_ts, estimated_ts = _ts(delivered), _ts(estimated)
    if delivered_ts is None or estimated_ts is None:
        ctx.cite(order, shipment_ev, source_policy)
        finding = insufficient(ctx, "DELIVERY_TIMELINE_INCOMPLETE", CONFIDENCE_ABSENT)
        finding.conflicts = conflicts
        return finding

    late = delivered_ts.date() > estimated_ts.date()  # calendar-day rule (late_delivery policy)
    if not late:
        policy = await policy_agent(ctx, "late_delivery", "DELIVERED_ON_TIME")
        ctx.cite(order, shipment_ev, policy, source_policy)
        return Finding("unsupported_claim", "no_action", CONFIDENCE_CONTRADICTED,
                       ["DELIVERED_ON_OR_BEFORE_ESTIMATE"], [], ["EXPLAIN_TO_CUSTOMER"],
                       conflicts=conflicts, claim_verdict="unsupported")

    # Late: responsibility = handed to carrier after the latest shipping_limit_date (date+time).
    items_ev = await item_agent(ctx, order_id)
    items = items_ev["data"].get("items") or []
    ctx.add_entity("item_ids", *(i["item_id"] for i in items))
    limit = max((_ts(i["shipping_limit_date"]) for i in items if i.get("shipping_limit_date")),
                default=None)
    handed = _ts(ship.get("handed_to_carrier_at") or od.get("order_delivered_carrier_date"))
    freight = _money(sum(i["freight_value"] for i in items))
    if limit is None or handed is None:
        ctx.cite(order, shipment_ev, items_ev, source_policy)
        finding = insufficient(ctx, "HANDOFF_TIMELINE_INCOMPLETE", CONFIDENCE_ABSENT)
        finding.conflicts = conflicts
        return finding

    seller_late = handed > limit
    policy = await policy_agent(ctx, "late_delivery",
                                "SELLER_LATE_HANDOFF" if seller_late else "LOGISTICS_DELAY")
    ctx.cite(order, shipment_ev, items_ev, policy, source_policy)
    line = [{"reason_code": "LATE_DELIVERY_FREIGHT_REFUND", "amount_brl": freight,
             "entity_id": order_id}]
    if seller_late:
        sellers = list(dict.fromkeys(i["seller_id"] for i in items if i.get("seller_id")))
        ctx.add_entity("seller_ids", *sellers)
        return Finding("late_delivery_seller", "action_required", CONFIDENCE_CLEAR,
                       ["SELLER_HANDED_TO_CARRIER_AFTER_LIMIT"],
                       [{"party_type": "seller", "party_id": s} for s in sellers],
                       ["REFUND_FREIGHT", "NOTIFY_SELLER"], line, conflicts)
    return Finding("late_delivery_logistics", "action_required", CONFIDENCE_CLEAR,
                   ["CARRIER_DELIVERED_AFTER_ESTIMATE"],
                   [{"party_type": "logistics_provider", "party_id": ship.get("carrier_id")}],
                   ["REFUND_FREIGHT", "NOTIFY_CARRIER"], line, conflicts)


def insufficient(ctx: CaseContext, cause: str, confidence: float) -> Finding:
    return Finding("insufficient_evidence", "needs_investigation", confidence, [cause],
                   [{"party_type": "unknown", "party_id": None}],
                   ["REQUEST_MORE_INFORMATION", "ESCALATE_TO_MANUAL_REVIEW"],
                   claim_verdict="insufficient_evidence")


# ======================================================================================
# Verifier: no tool calls, only invariants. Failing a check downgrades the conclusion.
# ======================================================================================


def verifier(ctx: CaseContext, finding: Finding) -> tuple[Finding, str]:
    problems: list[str] = []
    total = _money(sum(line["amount_brl"] for line in finding.refund_lines))
    if any(line["amount_brl"] < 0 for line in finding.refund_lines):
        problems.append("NEGATIVE_REFUND")
    if finding.case_status == "no_action" and total > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if finding.case_status == "action_required" and not finding.actions:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    if finding.primary_issue == "insufficient_evidence" and (total > 0 or finding.confidence > 0.5):
        problems.append("INSUFFICIENT_WITH_REFUND_OR_HIGH_CONFIDENCE")
    if any(ref not in ctx.received for ref in ctx.cited):
        problems.append("CITED_REF_NOT_FROM_THIS_CASE")
    if not ctx.cited and finding.primary_issue != "insufficient_evidence":
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    if not 0 <= finding.confidence <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    seller_parties = {p["party_id"] for p in finding.parties if p["party_type"] == "seller"}
    if not seller_parties <= set(ctx.entities["seller_ids"]):
        problems.append("SELLER_PARTY_NOT_IN_ENTITIES")

    if problems:
        downgraded = insufficient(ctx, "VERIFIER_" + problems[0], CONFIDENCE_DEGRADED)
        return downgraded, "DOWNGRADED_" + problems[0]
    return finding, "PASS"


# ======================================================================================
# Coordinator entry point
# ======================================================================================


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    ctx = CaseContext(case, gateway, trace)
    order_ids = case.get("referenced_order_ids") or []
    claim = classify_claim(case.get("customer_message", ""))

    try:
        if not order_ids:
            finding = insufficient(ctx, "NO_ORDER_REFERENCED", CONFIDENCE_ABSENT)
        else:
            order_id = order_ids[0]
            order = await order_agent(ctx, order_id)
            if not order["data"].get("found", True):
                ctx.cite(order)  # evidence of absence
                finding = insufficient(ctx, "ORDER_NOT_FOUND", CONFIDENCE_ABSENT)
            else:
                ctx.add_entity("order_ids", order_id)
                status = order["data"].get("order_status")
                if status == "canceled":
                    finding = await handle_canceled(ctx, order, order_id)
                elif status == "unavailable":
                    finding = await handle_unavailable(ctx, order, order_id)
                elif claim == "delivery":
                    finding = await handle_delivery_claim(ctx, order, order_id)
                else:
                    finding = await handle_payment_claim(ctx, order, order_id)
    except SourceUnavailable as exc:
        # Degrade instead of guessing; keep only the evidence really received.
        finding = insufficient(ctx, f"SOURCE_UNAVAILABLE_{exc.tool.upper()}", CONFIDENCE_DEGRADED)
        if not ctx.cited and ctx.received:
            ctx.cited = sorted(ctx.received)

    finding, verdict = verifier(ctx, finding)
    trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
               decision_code=verdict, evidence_refs=ctx.cited[:20] or None,
               attributes={"primary_issue": finding.primary_issue, "claim_route": claim})
    return build_output(ctx, finding)


def build_output(ctx: CaseContext, finding: Finding) -> dict[str, Any]:
    refund_total = _money(sum(line["amount_brl"] for line in finding.refund_lines))
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": ctx.cid,
        "assessment": {
            "primary_issue": finding.primary_issue,
            "case_status": finding.case_status,
            "confidence": finding.confidence,
        },
        "affected_entities": ctx.entities,
        "claim_assessments": [{
            "claim_id": "C1",
            "verdict": finding.claim_verdict,
            "confidence": finding.confidence,
            "evidence_refs": ctx.cited[:30],
        }] if ctx.cited else [],
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": code[:80], "rank": rank}
                              for rank, code in enumerate(finding.causes[:5], start=1)],
            "responsible_parties": finding.parties[:5],
        },
        "evidence_refs": ctx.cited[:30],
        "data_conflicts": finding.conflicts[:5],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": refund_total,
            "refund_lines": finding.refund_lines[:10],
        },
        "resolution_actions": list(dict.fromkeys(finding.actions))[:8],
    }
