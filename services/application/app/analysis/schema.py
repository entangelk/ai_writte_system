"""Minimal Phase 2A taxonomy payload validation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from services.application.app.analysis.models import AnalysisCandidateType


class InvalidAnalysisPayload(ValueError):
    pass


_REQUIRED_FIELDS: Mapping[AnalysisCandidateType, tuple[str, ...]] = {
    AnalysisCandidateType.CHARACTER_OBSERVATION: ("name", "observation"),
    AnalysisCandidateType.EVENT_OBSERVATION: ("event",),
    AnalysisCandidateType.OPEN_QUESTION_OBSERVATION: ("question",),
}

# 문체/분량 슬라이스 증분 3 (D4=B, owner=optional): character observations MAY carry
# an ``aspect`` classifier (free string, e.g. "voice"/"trait") so the Writing Gate
# can mechanically compare character voice against the author's setting. It stays
# taxonomy-frozen (still 3 candidate types, 2A D5=A) and OPTIONAL so existing
# ``{name, observation}`` payloads keep validating — no migration. A present aspect
# must still be a non-empty string; unknown fields remain rejected.
_OPTIONAL_FIELDS: Mapping[AnalysisCandidateType, tuple[str, ...]] = {
    # 동명이인 태그(2026-12-06 브리프 D3=A): 같은 이름의 다른 사람을 가른다.
    # 이름 키 규칙은 ``memory/scope.character_key`` 하나가 정한다.
    # 역할(2026-12-07 호칭 갈래 브리프, 오너 결정): 주연·조연 같은 말은 이름이 아니라
    # 이 칸에 둔다. 추출 프롬프트 v11 이 채우는 AI 참고값이다.
    AnalysisCandidateType.CHARACTER_OBSERVATION: ("aspect", "homonym_tag", "role"),
    # 추출 프롬프트 v10(2026-12-05): 떡밥의 길이(AI 참고값)와 회수된 답. 둘 다
    # 선택이라 기존 {question} 은 그대로 유효하다(마이그레이션 없음).
    AnalysisCandidateType.OPEN_QUESTION_OBSERVATION: ("horizon", "answer"),
}

#: 인물 역할 — 주연 · 조연 · 단역 · 엑스트라.
CHARACTER_ROLES = frozenset({"lead", "supporting", "minor", "extra"})

#: 닫힌 값만 받는 선택 필드. 자유 문자열이면 타임라인 분류가 흐려진다.
_ENUM_FIELDS: Mapping[str, frozenset[str]] = {
    "horizon": frozenset({"long", "short"}),
    "role": CHARACTER_ROLES,
}


def validate_candidate_payload(
    candidate_type: AnalysisCandidateType,
    payload: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise InvalidAnalysisPayload("payload must be an object")
    if candidate_type not in _REQUIRED_FIELDS:
        raise InvalidAnalysisPayload("unsupported analysis candidate type")

    required_fields = _REQUIRED_FIELDS[candidate_type]
    optional_fields = _OPTIONAL_FIELDS.get(candidate_type, ())
    allowed_fields = set(required_fields) | set(optional_fields)
    observed_fields = set(payload.keys())
    if not set(required_fields) <= observed_fields:
        raise InvalidAnalysisPayload("payload is missing required fields")
    if not observed_fields <= allowed_fields:
        raise InvalidAnalysisPayload("payload has unknown fields")

    normalized: dict[str, str] = {}
    # Required first, then any present optional field, so ordering is deterministic.
    for field in (*required_fields, *optional_fields):
        if field not in payload:
            continue
        value = payload[field]
        if not isinstance(value, str) or not value:
            raise InvalidAnalysisPayload("payload fields must be non-empty strings")
        allowed = _ENUM_FIELDS.get(field)
        if allowed is not None and value not in allowed:
            raise InvalidAnalysisPayload(
                f"payload field {field} must be one of {sorted(allowed)}")
        normalized[field] = value
    return normalized
