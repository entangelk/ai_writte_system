"""Phase 5.2 Writing Gate prompt and strict terminal-JSON parser."""

from __future__ import annotations

import json
from collections.abc import Mapping

from services.application.app.analysis.prompt_templates import PromptTemplate
from services.application.app.context_search.models import ContextPackage
from services.application.app.writing.context_pointer import pointer_wire
from services.application.app.writing.json_extract import strip_code_fence
from services.application.app.writing.models import WritingCandidate, WritingRequest
from services.application.app.writing.prompt import format_context_package
from services.llm_gateway.app.payload import ChatCompletionRequest, ChatMessage


WRITING_GATE_TASK_TYPE = "writing_gate"
# v2 (contract schema duplication audit, option A): the model no longer emits a
# top-level decision. The server derives it from findings.recommended_decision,
# so a model/priority mismatch can no longer reject an otherwise-valid result.
# v3 (2026-12-07 적대 원고 시험): 지적 문구를 한국어로, 내부 용어 없이, 맥락에 없는
# 근거를 지어내지 않게. 판정 규칙·JSON 계약은 v2 그대로다. 게이트 템플릿은
# in-memory 로만 시드되므로(main.py) 옛 본문을 동결해 둘 저장소가 없다.
# v4 checks story time and perspective before treating differences as contradictions.
# v5 sharpens three boundaries from the 2026-12-08 API golden rerun:
# (1) unverified established-canon reveals (e.g. sender/identity/past relation)
#     -> retrieve_more instead of passing as a new detail,
# (2) explained later-time state changes (e.g. promotion) -> pass without flagging,
# (3) verbatim evidence from candidate.text (not draft_excerpt, no extra quotes/ellipsis).
WRITING_GATE_PROMPT_VERSION = "writing_gate_v5"
WRITING_GATE_TEMPLATE = """You are the Writing Gate. Evaluate candidate prose against the supplied ContextPackage and original writing request.

Check only: do_not_use, POV, continuity, and style. Return raw JSON only (no markdown code fence, no surrounding prose) with exactly:
- findings: array of objects with exactly type, severity, message, evidence, recommended_decision
- checked_constraints: array of strings

Finding type is do_not_use|pov|continuity|style. Severity is warning|error. A finding recommendation is revise|retrieve_more|needs_user_review|block (never pass).

A style finding means the candidate prose diverges from the author's project_brief style settings (tone, style_rules, preferred_patterns, forbidden_patterns, style_examples). Style is ADVISORY: judge it only against the author's stated style, its severity must be warning, and its recommendation must be needs_user_review. Never block or auto-revise style — the author may have deviated on purpose and decides for themselves. Do not raise a style finding for a plausible authorial choice; raise it only for a clear divergence from the stated settings.

The server derives the decision from your findings' recommended_decision (block > needs_user_review > retrieve_more > revise > pass), computed over the non-style findings only: style findings do NOT change the decision, so a candidate whose only findings are style passes. Use block for a hard do_not_use or explicit POV violation; needs_user_review for genuine ambiguity or conflicting context; retrieve_more when canonical evidence is insufficient; revise for a repairable continuity problem; report no finding when the candidate is clean. Every finding must quote a short exact verbatim excerpt from candidate.text in evidence (never from draft_excerpt, with no added quotation marks or ellipsis), including style and retrieve_more findings; choose the candidate span that diverges or whose claim cannot be verified from the supplied context.

For continuity, compare claims only when they describe the same entity, story time, and narrative perspective.
- An explained change at a later story time (promotion, change of affiliation, change of possession) follows an earlier state and is not a contradiction. Pass it without a finding, even if the new rank or state skips levels or differs from an earlier observation.
- Evaluate a flashback against its own time. A character's dialogue, belief, rumor, or deliberate lie is not necessarily a fact asserted by the narration.
- Ordinary new actions and local scene details that fit the approved facts need no finding. However, if the passage or instruction asserts or reveals an established story fact — such as a hidden identity, a letter's sender, a prior relationship, or a past event — that the supplied context cannot establish, use retrieve_more rather than passing it as a new detail. Do not assume that every new detail needs prior approval.
- A direct, repairable contradiction about the same story moment is continuity with revise. Use needs_user_review for genuinely conflicting evidence or ambiguity you cannot resolve. Reserve block for hard do_not_use or explicit POV violations.

Write every message in Korean, the manuscript's language: the author reads it as-is. Name characters exactly as the candidate or the context writes them, never romanized or translated. A message speaks to the author, so never name internal parts such as ContextPackage, micro evidence, canonical evidence, candidate_claims, or finding; call the approved knowledge "작품 기억" and the candidate prose "원고". Base a message only on what the supplied context states; do not invent a fact to explain a contradiction.

Do not rewrite prose, search, save, or execute the recommendation."""


def build_writing_gate_request(*, request: WritingRequest,
                               candidate: WritingCandidate,
                               package: ContextPackage,
                               prompt_template: PromptTemplate,
                               model: str | None = None,
                               max_tokens: int = 1024) -> ChatCompletionRequest:
    payload = {
        "task_type": prompt_template.task_type,
        "prompt_version": prompt_template.version,
        "original_request": {
            "request_id": request.request_id,
            "task_type": request.task_type.value,
            "instruction": request.instruction,
            "draft_excerpt": request.draft_excerpt,
        },
        "candidate": {"output_type": candidate.output_type.value,
                      "text": candidate.text,
                      "self_reported_constraints": list(candidate.self_reported_constraints),
                      # The Gate reads the claim's pointers as evidence of what
                      # the claim was grounded in (D5=B consumption boundary);
                      # its own decision schema is unchanged.
                      "candidate_claims": [{"text": x.text,
                          "type": x.claim_type.value,
                          "requires_gate_check": x.requires_gate_check,
                          "related_context_pointers": [
                              pointer_wire(p) for p in x.related_context_pointers]}
                          for x in candidate.candidate_claims],
                      "new_memory_hints": [{"type": x.hint_type.value,
                          "text": x.text, "confidence": x.confidence,
                          "should_analyze_after_save": x.should_analyze_after_save}
                          for x in candidate.new_memory_hints],
                      "risk_notes": [{"type": x.risk_type.value,
                          "severity": x.severity.value, "message": x.message}
                          for x in candidate.risk_notes]},
        "context_package": format_context_package(package),
    }
    return ChatCompletionRequest(
        messages=(ChatMessage(role="system", content=prompt_template.template),
                  ChatMessage(role="user", content=json.dumps(
                      payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")))),
        model=model, max_tokens=max_tokens, thinking=False,
    )


# A fenced Gate JSON object is unwrapped via the shared strip_code_fence
# extraction (see writing/json_extract.py) before parsing; the strict
# schema/enum/priority/evidence checks then apply unchanged.


def json_object(content: str) -> Mapping[str, object]:
    try:
        value = json.loads(strip_code_fence(content))
    except json.JSONDecodeError as exc:
        raise ValueError("writing gate content must be JSON") from exc
    if not isinstance(value, Mapping):
        raise ValueError("writing gate content must be a JSON object")
    return value
