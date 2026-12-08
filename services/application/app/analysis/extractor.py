"""Provider-backed Phase 2A extraction adapter."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Real
from typing import Any, Protocol

from services.application.app.analysis.prompt_builder import (
    AnalysisPromptBuildError,
    build_analysis_extract_request,
)
from services.application.app.analysis.models import (
    AnalysisCandidateType,
    AnalysisProvenance,
    CandidateSourceAnchor,
    SnapshotText,
)
from services.application.app.analysis.prompt_templates import (
    ANALYSIS_EXTRACT_PROMPT_VERSION,
    ANALYSIS_EXTRACT_TASK_TYPE,
    PromptTemplateError,
    PromptTemplateService,
)
from services.application.app.analysis.schema import (
    CHARACTER_ROLES,
    validate_candidate_payload,
)
from services.application.app.analysis.schema import InvalidAnalysisPayload
from services.application.app.core_sot.models import SourceRef
from services.application.app.observability.llm_call_scope import (
    PendingLlmCall,
    mark_pending_parse_error,
    repair_attempt_scope,
)
from services.application.app.writing.json_extract import strip_code_fence
from services.llm_gateway.app.payload import ChatCompletionRequest, ChatMessage
from services.llm_gateway.app.provider import LLMProvider


class AnalysisExtractionError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AnalysisCandidateDraft:
    candidate_type: AnalysisCandidateType
    provenance: AnalysisProvenance
    confidence: float
    source_anchors: tuple[CandidateSourceAnchor, ...]
    payload: Mapping[str, Any]
    logical_key: str
    # v10: 이 후보가 답한 떡밥 후보 id(요청의 open_questions 순번을 서버가 푼 값).
    resolves_candidate_id: str | None = None


class AnalysisExtractionAdapter:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        source_refs: Sequence[SourceRef] = (),
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        self._provider = provider
        self._source_refs = tuple(source_refs)
        self._model = model
        self._max_tokens = max_tokens

    async def extract(self, snapshot: SnapshotText) -> tuple[AnalysisCandidateDraft, ...]:
        result = await self._provider.generate(
            ChatCompletionRequest(
                messages=(
                    ChatMessage(
                        role="system",
                        content=(
                            "Return Phase 2A analysis JSON with a top-level "
                            "candidates array. Each source_anchors item must "
                            "contain only a zero-based source_ref_index from "
                            "the supplied request-local catalog."
                        ),
                    ),
                    ChatMessage(
                        role="user",
                        content=json.dumps(
                            {
                                "snapshot_raw_text": snapshot.raw_text,
                                "source_ref_catalog": [
                                    {"source_ref_index": index, "quote": ref.quote}
                                    for index, ref in enumerate(self._source_refs)
                                ],
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    ),
                ),
                model=self._model,
                max_tokens=self._max_tokens,
                thinking=False,
            )
        )
        return parse_analysis_extraction(
            result.content, source_refs=self._source_refs
        )


class SourceRefCatalog(Protocol):
    def list_source_refs(
        self, *, project_id: str, snapshot_id: str
    ) -> tuple[SourceRef, ...]: ...


class VersionedPromptAnalysisExtractionAdapter:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        prompt_templates: PromptTemplateService,
        source_ref_catalog: SourceRefCatalog,
        task_type: str = ANALYSIS_EXTRACT_TASK_TYPE,
        prompt_version: str = ANALYSIS_EXTRACT_PROMPT_VERSION,
        model: str | None = None,
        max_tokens: int = 2048,
    ) -> None:
        self._provider = provider
        self._prompt_templates = prompt_templates
        self._source_ref_catalog = source_ref_catalog
        self._task_type = task_type
        self._prompt_version = prompt_version
        self._model = model
        self._max_tokens = max_tokens

    async def extract(self, snapshot: SnapshotText) -> tuple[AnalysisCandidateDraft, ...]:
        try:
            prompt_template = self._prompt_templates.get_template(
                task_type=self._task_type,
                version=self._prompt_version,
            )
            source_refs = self._source_ref_catalog.list_source_refs(
                project_id=snapshot.project_id,
                snapshot_id=snapshot.snapshot_id,
            )
            request = build_analysis_extract_request(
                snapshot=snapshot,
                source_refs=source_refs,
                prompt_template=prompt_template,
                model=self._model,
                max_tokens=self._max_tokens,
            )
        except (PromptTemplateError, AnalysisPromptBuildError) as exc:
            raise AnalysisExtractionError(str(exc)) from exc

        with repair_attempt_scope(0) as initial_attempt:
            result = await self._provider.generate(request)
        try:
            # v7: 모델은 요청 로컬 순번만 내고, 영속 id/span/quote/hash는 서버가
            # 원본 SourceRef에서 조립한다. 서버 id는 LLM 요청에 들어가지 않는다.
            return parse_analysis_extraction(
                result.content, source_refs=source_refs,
                open_question_ids=tuple(
                    candidate_id for candidate_id, _ in snapshot.open_questions),
            )
        except AnalysisExtractionError as first_error:
            mark_pending_parse_error(initial_attempt.call, type(first_error).__name__)
            return await self._repair_once(
                request=request,
                error=str(first_error),
                source_refs=source_refs,
                open_question_ids=tuple(
                    candidate_id for candidate_id, _ in snapshot.open_questions),
                parent_call=initial_attempt.call,
            )

    async def _repair_once(
        self,
        *,
        request: ChatCompletionRequest,
        error: str,
        source_refs: tuple[SourceRef, ...],
        open_question_ids: tuple[str, ...] = (),
        parent_call: PendingLlmCall | None = None,
    ) -> tuple[AnalysisCandidateDraft, ...]:
        with repair_attempt_scope(1, parent=parent_call) as repair_attempt:
            repair = await self._provider.generate(
                _repair_request(
                    original_request=request,
                    parser_error=error,
                )
            )
        # v1.9.6: repair 도 본 요청의 open_questions(같은 순번)를 다시 실으므로
        # 회수 지목을 같은 id 열로 푼다.
        try:
            return parse_analysis_extraction(
                repair.content, source_refs=source_refs,
                open_question_ids=open_question_ids)
        except AnalysisExtractionError as second_error:
            mark_pending_parse_error(repair_attempt.call, type(second_error).__name__)
            raise


def parse_analysis_extraction(
    content: str,
    *,
    source_refs: Sequence[SourceRef] = (),
    open_question_ids: Sequence[str] = (),
) -> tuple[AnalysisCandidateDraft, ...]:
    catalog = tuple(source_refs)
    open_ids = tuple(open_question_ids)
    root = _json_object(content)
    raw_candidates = root.get("candidates")
    if not isinstance(raw_candidates, list):
        raise AnalysisExtractionError("candidates must be an array")
    return tuple(
        _candidate_draft(item, catalog, open_ids) for item in raw_candidates)


_REPAIR_SYSTEM_PROMPT = """Repair Phase 2A analysis extraction output.

Return valid JSON only. Do not wrap the JSON in markdown fences. Do not add prose.

The output must be one object with top-level key "candidates".
Each candidate must contain exactly these fields:
- candidate_type: one of character_observation, event_observation, open_question_observation
- provenance: source_observed or ai_inferred
- confidence: number from 0.0 to 1.0
- source_anchors: non-empty array of {"source_ref_index": 0} naming a zero-based item in the request-local catalog — identifiers, span, quote, and content_hash are derived by the server, so emit nothing else
- payload: character_observation requires {"name": "...", "observation": "..."} and may add an optional "aspect" (e.g. "voice", "trait") and an optional "role" ("lead", "supporting", "minor", or "extra"); event_observation requires {"event": "..."}; open_question_observation requires {"question": "..."} and may add an optional "horizon" ("long" or "short"), and, only when this text answers an item of open_questions, "answer" (the answer) with "resolves" (that item's question_index)

If known_character_names is given, name a character exactly as listed when the text refers to that character.

Write every payload text value (name, observation, event, question, and the optional aspect) in Korean — these strings are shown to the user as-is. Keys, enum values, and the JSON structure stay exactly as specified.

Use only source_ref_index values present in the authoritative_source_ref_catalog. If no valid candidate can be produced, return {"candidates":[]}.
Backend source references are server-owned and must never be invented or emitted.
"""


def _repair_request(
    *,
    original_request: ChatCompletionRequest,
    parser_error: str,
) -> ChatCompletionRequest:
    original_payload = json.loads(original_request.messages[-1].content)
    payload = {
        "parser_error": parser_error,
        # Repair regenerates from server-sanitized inputs. Echoing invalid output
        # could send a model-invented or copied backend identifier back across
        # the boundary that v7 closes.
        "snapshot_raw_text": original_payload["snapshot"]["raw_text"],
        "authoritative_source_ref_catalog": original_payload["source_ref_catalog"],
        # v1.9.6: 본 요청의 이름·떡밥 목록을 그대로 다시 싣는다 — 빠지면 repair 가
        # 이름 갈래를 다시 만들고 회수를 버린다. 둘 다 서버 id 가 없는 투영이다.
        **{
            key: original_payload[key]
            for key in ("known_character_names", "open_questions")
            if key in original_payload
        },
    }
    return ChatCompletionRequest(
        messages=(
            ChatMessage(role="system", content=_REPAIR_SYSTEM_PROMPT),
            ChatMessage(
                role="user",
                content=json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            ),
        ),
        model=original_request.model,
        temperature=original_request.temperature,
        top_p=original_request.top_p,
        max_tokens=original_request.max_tokens,
        thinking=False,
        chat_template_kwargs=original_request.chat_template_kwargs,
    )


def _candidate_draft(
    item: object,
    catalog: Sequence[SourceRef],
    open_question_ids: Sequence[str] = (),
) -> AnalysisCandidateDraft:
    if not isinstance(item, Mapping):
        raise AnalysisExtractionError("candidate must be an object")
    item = _with_role_in_payload(item)
    _require_fields(
        item,
        {
            "candidate_type",
            "provenance",
            "confidence",
            "source_anchors",
            "payload",
        },
    )
    candidate_type = _candidate_type(item["candidate_type"])
    provenance = _provenance(item["provenance"])
    confidence = _confidence(item["confidence"])
    source_anchors = _source_anchors(item["source_anchors"], catalog)
    raw_payload, resolves = _split_resolution(
        candidate_type, item["payload"], open_question_ids)
    if isinstance(raw_payload, Mapping) and "homonym_tag" in raw_payload:
        # 동명이인 브리프 D2=C1(2026-12-06): 태그는 작가만 만든다. 추출기가 낸
        # 값은 버린다 — 근거 없는 태그가 같은 사람을 다시 가른다. 거절하지 않는
        # 것은 회차 분석 전체를 실패시킬 일이 아니어서다. C2 가 고르기를 연다.
        raw_payload = {
            key: value for key, value in raw_payload.items() if key != "homonym_tag"
        }
    try:
        payload = validate_candidate_payload(candidate_type, raw_payload)
    except InvalidAnalysisPayload as exc:
        raise AnalysisExtractionError(str(exc)) from exc
    return AnalysisCandidateDraft(
        candidate_type=candidate_type,
        provenance=provenance,
        confidence=confidence,
        source_anchors=source_anchors,
        payload=payload,
        logical_key=_logical_key(
            candidate_type=candidate_type,
            source_anchors=source_anchors,
            payload=payload,
        ),
        resolves_candidate_id=resolves,
    )


def _with_role_in_payload(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """역할(v11)은 AI 참고값이다 — 자리나 값이 틀렸다고 회차 분석을 실패시키지 않는다.

    v1.9.14 30화 실측: 모델이 ``role`` 을 payload 가 아니라 후보 옆에 적어 후보
    키 검사에 걸렸고, 회차 27개 중 11개가 repair 를 한 번 더 불렀다(v10 은 30개
    중 0~1). 후보 옆의 ``role`` 은 인물 payload 안으로 옮긴다(payload 에 이미
    있으면 그쪽을 쓴다). 닫힌 넷 밖의 값이나 인물이 아닌 후보의 role 은 버린다.
    """
    top_role = item.get("role")
    payload = item.get("payload")
    if "role" not in item and not (
        isinstance(payload, Mapping) and "role" in payload
    ):
        return item
    is_character = item.get("candidate_type") == (
        AnalysisCandidateType.CHARACTER_OBSERVATION.value)
    fixed = {key: value for key, value in item.items() if key != "role"}
    if not isinstance(payload, Mapping):
        return fixed
    role = payload.get("role", top_role)
    payload = {key: value for key, value in payload.items() if key != "role"}
    if is_character and isinstance(role, str) and role in CHARACTER_ROLES:
        payload["role"] = role
    fixed["payload"] = payload
    return fixed


def _split_resolution(
    candidate_type: AnalysisCandidateType,
    raw_payload: object,
    open_question_ids: Sequence[str],
) -> tuple[object, str | None]:
    """v10: payload 의 ``resolves``(요청 로컬 순번)를 떼어 떡밥 후보 id 로 푼다.

    순번은 저장되지 않는다 — 서버 id 가 모델 경계를 넘지 않는 v7 원칙의 짝이다.
    """
    if not isinstance(raw_payload, Mapping) or "resolves" not in raw_payload:
        return raw_payload, None
    if candidate_type is not AnalysisCandidateType.OPEN_QUESTION_OBSERVATION:
        raise AnalysisExtractionError("only open questions can resolve open_questions")
    index = raw_payload["resolves"]
    if isinstance(index, bool) or not isinstance(index, int) or not (
        0 <= index < len(open_question_ids)
    ):
        raise AnalysisExtractionError(
            "resolves must identify an item in open_questions")
    if "answer" not in raw_payload:
        raise AnalysisExtractionError("a resolution must carry an answer")
    rest = {key: value for key, value in raw_payload.items() if key != "resolves"}
    return rest, open_question_ids[index]


def _json_object(content: str) -> Mapping[str, object]:
    try:
        payload = json.loads(strip_code_fence(content))
    except json.JSONDecodeError as exc:
        raise AnalysisExtractionError("provider content must be JSON") from exc
    if not isinstance(payload, Mapping):
        raise AnalysisExtractionError("provider content must be a JSON object")
    return payload


def _require_fields(payload: Mapping[str, object], required: set[str]) -> None:
    if set(payload.keys()) != required:
        raise AnalysisExtractionError("candidate fields do not match schema")


def _candidate_type(value: object) -> AnalysisCandidateType:
    try:
        return AnalysisCandidateType(value)
    except ValueError as exc:
        raise AnalysisExtractionError("unsupported analysis candidate type") from exc


def _provenance(value: object) -> AnalysisProvenance:
    try:
        return AnalysisProvenance(value)
    except ValueError as exc:
        raise AnalysisExtractionError("unsupported analysis provenance") from exc


def _confidence(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise AnalysisExtractionError("confidence must be a number")
    normalized = float(value)
    if not (0.0 <= normalized <= 1.0):
        raise AnalysisExtractionError("confidence must be between 0.0 and 1.0")
    return normalized


def _source_anchors(
    value: object,
    catalog: Sequence[SourceRef],
) -> tuple[CandidateSourceAnchor, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or not value:
        raise AnalysisExtractionError("source_anchors must be a non-empty array")
    return _dedupe_source_anchors(
        tuple(_source_anchor(item, catalog) for item in value)
    )


def _source_anchor(
    item: object,
    catalog: Sequence[SourceRef],
) -> CandidateSourceAnchor:
    # v7: 모델은 요청 로컬 배열 순번만 고른다. 영속 id와 나머지 provenance는
    # 서버가 같은 배열의 SourceRef에서 조립한다. 레거시 id 출력은 거부된다.
    if not isinstance(item, Mapping):
        raise AnalysisExtractionError("source_anchor must be an object")
    _require_fields(item, {"source_ref_index"})
    source_ref_index = item["source_ref_index"]
    if isinstance(source_ref_index, bool) or not isinstance(source_ref_index, int):
        raise AnalysisExtractionError("source_ref_index must be an integer")
    if source_ref_index < 0 or source_ref_index >= len(catalog):
        raise AnalysisExtractionError(
            "source_ref_index must identify an item in the source_ref catalog"
        )
    source_ref = catalog[source_ref_index]
    return CandidateSourceAnchor(
        source_ref_id=source_ref.id,
        start_offset=source_ref.start_offset,
        end_offset=source_ref.end_offset,
        quote=source_ref.quote,
        content_hash=source_ref.content_hash,
    )


def _non_empty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise AnalysisExtractionError(f"{field} must be a non-empty string")
    return value


def _logical_key(
    *,
    candidate_type: AnalysisCandidateType,
    source_anchors: tuple[CandidateSourceAnchor, ...],
    payload: Mapping[str, Any],
) -> str:
    canonical = {
        "candidate_type": candidate_type.value,
        "payload": dict(payload),
        "source_anchors": sorted(
            (
                _canonical_anchor(anchor)
                for anchor in _dedupe_source_anchors(source_anchors)
            ),
            key=lambda anchor: (
                anchor["source_ref_id"],
                anchor["start_offset"],
                anchor["end_offset"],
                anchor["quote"],
                anchor["content_hash"],
            ),
        ),
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return f"{candidate_type.value}:{hashlib.sha256(encoded).hexdigest()}"


def _dedupe_source_anchors(
    source_anchors: tuple[CandidateSourceAnchor, ...],
) -> tuple[CandidateSourceAnchor, ...]:
    unique: dict[tuple[str, int, int, str, str], CandidateSourceAnchor] = {}
    for anchor in source_anchors:
        unique.setdefault(_anchor_identity(anchor), anchor)
    return tuple(unique.values())


def _anchor_identity(anchor: CandidateSourceAnchor) -> tuple[str, int, int, str, str]:
    return (
        anchor.source_ref_id,
        anchor.start_offset,
        anchor.end_offset,
        anchor.quote,
        anchor.content_hash,
    )


def _canonical_anchor(anchor: CandidateSourceAnchor) -> dict[str, object]:
    return {
        "source_ref_id": anchor.source_ref_id,
        "start_offset": anchor.start_offset,
        "end_offset": anchor.end_offset,
        "quote": anchor.quote,
        "content_hash": anchor.content_hash,
    }
