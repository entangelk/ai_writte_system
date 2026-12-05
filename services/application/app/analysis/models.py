"""Phase 2A analysis candidate contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping, Sequence


class AnalysisCandidateType(StrEnum):
    CHARACTER_OBSERVATION = "character_observation"
    EVENT_OBSERVATION = "event_observation"
    OPEN_QUESTION_OBSERVATION = "open_question_observation"


class AnalysisProvenance(StrEnum):
    SOURCE_OBSERVED = "source_observed"
    AI_INFERRED = "ai_inferred"
    # 정본 기억 수동 수정(오너 결정 2026-10-06, B안): 검토함 후보가 아니라 사람이
    # 직접 고친 canonical 버전이 쓰는 값. 위 둘은 "값을 누가 주장했나"에 대해
    # 둘 다 거짓말을 하므로 세 번째 값을 열었다 — 감사 축에 남는 provenance 는
    # 정직해야 한다. 후보 생성 경로(추출기)는 이 값을 만들지 않는다.
    HUMAN_EDITED = "human_edited"


class AnalysisCandidateAction(StrEnum):
    CREATE = "create"


class AnalysisCandidateStatus(StrEnum):
    NEEDS_REVIEW = "needs_review"
    # Phase 6 review state transition (v1.6.61): a reviewer confirms (approved →
    # promoted to canonical) or rejects a candidate. Both leave needs_review, so
    # the candidate is de-indexed and no longer surfaces as candidate evidence.
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    # Phase 6 candidate edit (v1.6.66): a reviewer corrects a candidate's payload.
    # The edited value becomes a new candidate version (append-only) that is
    # confirmed + promoted; the original candidate is retained as ``superseded``
    # (audit history) and de-indexed. Reachable only via the edit path, not via
    # the confirm/reject transition channel. See
    # docs/plans/06-candidate-edit-decisions.md.
    SUPERSEDED = "superseded"


class AnalysisJobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class AnalysisJobFailureReason(StrEnum):
    SNAPSHOT_NOT_FOUND = "snapshot_not_found"
    SOURCE_INVALID = "source_invalid"
    SCHEMA_INVALID = "schema_invalid"
    PROVIDER_ERROR = "provider_error"
    DUPLICATE_CONFLICT = "duplicate_conflict"
    # 분석 실행 비동기 잡(2026-12-04 브리프 D3=A): 워커가 실행 중에 사라져 lease 가
    # 만료된 잡. 재시도 쿨다운을 걸지 않는다 — 사용자의 실패가 아니라 배포·크래시다.
    INTERRUPTED = "interrupted"


class AnalysisRunStatus(StrEnum):
    """분석 실행 요청의 큐 상태(브리프 D2=A). 분석 잡 상태와 별개다.

    ``done`` 은 **정체성 판정까지 끝난 뒤**다 — 분석 잡은 추출 직후 ``succeeded``
    가 되므로 그것만 보고 "완료"를 알리면 그룹이 아직 안 묶인 검토함이 보인다.
    """

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class AnalysisRunCharge:
    """요청 경로가 입장에서 받은 차감 의도(브리프 D6=A). 워커가 이대로 정산한다.

    리터럴·키는 요청 경로 그대로다 — 분석 버튼은 ``analysis_extract``(키 job_id),
    최종 저장은 ``draft_finalize``(키 idempotency_key). ``confirmed`` 는 확인된
    재실행의 +1(G4=A)을 워커까지 들고 간다.
    """

    user_id: str
    action: str
    dedupe_key: str
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class AnalysisRunRequest:
    job_id: str
    project_id: str
    status: AnalysisRunStatus
    queued_at: datetime
    claimed_at: datetime | None = None
    finished_at: datetime | None = None
    #: 실행 자체가 돌지 못한 사유(``runner_not_configured``·``not_found``·
    #: ``storage_unavailable``·``internal_error``). 분석이 돌다 실패한 것은 분석
    #: 잡의 ``failure_reason`` 이 말한다.
    error: str | None = None
    error_detail: str | None = None
    charge: AnalysisRunCharge | None = None


@dataclass(frozen=True, slots=True)
class AnalysisJob:
    id: str
    project_id: str
    snapshot_id: str
    idempotency_key: str
    status: AnalysisJobStatus = AnalysisJobStatus.PENDING
    failure_reason: AnalysisJobFailureReason | None = None
    failure_detail: str | None = None
    writing_candidate_report: Mapping[str, Any] | None = None
    # S-1 D2(오너 2026-09-05): 재시도 상한·쿨다운의 재료. ``retry_count`` 는
    # FAILED→PENDING 되돌림마다 1씩 오르고, ``failed_at`` 은 실패 시각이다(없는
    # 옛 행은 쿨다운이 없다).
    retry_count: int = 0
    failed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AnalysisTask:
    id: str
    project_id: str
    job_id: str
    candidate_type: AnalysisCandidateType


@dataclass(frozen=True, slots=True)
class AnalysisCandidate:
    id: str
    project_id: str
    job_id: str
    task_id: str
    candidate_type: AnalysisCandidateType
    action: AnalysisCandidateAction
    status: AnalysisCandidateStatus
    provenance: AnalysisProvenance
    confidence: float
    source_ref_ids: tuple[str, ...]
    payload: Mapping[str, Any]
    # Phase 6 candidate edit (v1.6.66): set on an edit successor to link back to
    # the candidate version it replaced (append-only). ``None`` for every
    # extraction-minted candidate, so existing constructions stay valid.
    supersedes_candidate_id: str | None = None


@dataclass(frozen=True, slots=True)
class CreateAnalysisJobResult:
    job: AnalysisJob
    idempotent_replay: bool


@dataclass(frozen=True, slots=True)
class RecordAnalysisCandidateResult:
    candidate: AnalysisCandidate
    idempotent_replay: bool


@dataclass(frozen=True, slots=True)
class AnalysisCandidateRecordRequest:
    task_id: str
    logical_key: str
    candidate_type: AnalysisCandidateType
    action: AnalysisCandidateAction
    provenance: AnalysisProvenance
    confidence: float
    source_ref_ids: Sequence[str]
    payload: Mapping[str, Any]
    source_anchors: Sequence["CandidateSourceAnchor"] | None = None


@dataclass(frozen=True, slots=True)
class CandidateSourceAnchor:
    source_ref_id: str
    start_offset: int
    end_offset: int
    quote: str
    content_hash: str


@dataclass(frozen=True, slots=True)
class SnapshotText:
    project_id: str
    snapshot_id: str
    raw_text: str
    content_hash: str
    block_ids: tuple[str, ...]
    writing_candidate_report: Mapping[str, Any] | None = None
    # 추출 프롬프트 v9(2026-12-05): 이 프로젝트가 이미 쓰는 인물 이름(빈도순).
    # 비어 있으면 요청에 싣지 않는다 — 첫 회차·공급자 없는 조립은 종전과 같다.
    known_character_names: tuple[str, ...] = ()
    # 추출 프롬프트 v10: 아직 안 풀린 떡밥 (후보 id, 질문). id 는 서버에만 남고
    # 모델은 요청 로컬 순번만 본다(v7 원칙).
    open_questions: tuple[tuple[str, str], ...] = ()


def immutable_payload(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    return MappingProxyType(dict(payload))
