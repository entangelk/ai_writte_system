"""MongoDB adapter for the identity group approval store (Slice 5).

``identity_groups_mongo`` 선례를 따른다: 문서 정체성은 (project, group)이고
멱등 쓰기는 그 축 위의 ``replace_one(..., upsert=True)``다. steps는 문서에
내장 배열로 저장한다(그룹당 1문서 — 서비스 계약 참조).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure

from services.application.app.analysis.identity_group_approvals import (
    CandidateIdentityGroupApproval,
    GroupApprovalJob,
    GroupApprovalJobResult,
    GroupApprovalJobStatus,
    GroupApprovalStep,
    GroupApprovalStepStatus,
)
from services.application.app.core_sot.mongo_repository import DEFAULT_DB_NAME


def _aware(value: datetime) -> datetime:
    """BSON 날짼 tzinfo 없이 돌아온다 — UTC 로 되돌린다(경계 정규화)."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


class MongoCandidateIdentityGroupApprovalRepositorySetupError(RuntimeError):
    """Raised when MongoDB cannot install required approval-store indexes."""


class MongoCandidateIdentityGroupApprovalRepository:
    """``CandidateIdentityGroupApprovalRepository`` backed by one collection."""

    def __init__(
        self,
        client: MongoClient,
        *,
        db_name: str = DEFAULT_DB_NAME,
    ) -> None:
        self._client = client
        db = client[db_name]
        self._approvals = db["candidate_identity_group_approvals"]
        # 비동기 잡(2026-12-04) — 진행 문서와 다른 컬렉션(저장 계약 docstring 참조).
        self._jobs = db["candidate_identity_group_approval_jobs"]
        self._ensure_indexes()

    @classmethod
    def from_uri(
        cls, uri: str, *, db_name: str = DEFAULT_DB_NAME
    ) -> "MongoCandidateIdentityGroupApprovalRepository":
        return cls(MongoClient(uri), db_name=db_name)

    def _ensure_indexes(self) -> None:
        try:
            self._approvals.create_index(
                [("project_id", ASCENDING)],
                name="candidate_identity_group_approvals_by_project",
            )
            self._jobs.create_index(
                [("project_id", ASCENDING)],
                name="candidate_identity_group_approval_jobs_by_project",
            )
            self._jobs.create_index(
                [("status", ASCENDING), ("queued_at", ASCENDING)],
                name="candidate_identity_group_approval_jobs_claim",
            )
        except OperationFailure as exc:
            raise MongoCandidateIdentityGroupApprovalRepositorySetupError(
                "failed to create required approval-store MongoDB indexes"
            ) from exc

    def save(self, approval: CandidateIdentityGroupApproval) -> None:
        self._approvals.replace_one(
            {"_id": approval.group_id}, _approval_doc(approval), upsert=True
        )

    def get(
        self, project_id: str, group_id: str
    ) -> CandidateIdentityGroupApproval | None:
        doc = self._approvals.find_one({"_id": group_id})
        if doc is None or doc["project_id"] != project_id:
            return None
        return _to_approval(doc)

    def enqueue_job(self, job: GroupApprovalJob) -> GroupApprovalJob:
        # 끝난(또는 없는) 잡만 새 접수로 덮는다. 활성 잡이 있으면 필터가 비켜
        # 가고, upsert 의 _id 충돌(DuplicateKeyError)이 "이미 활성"을 알린다.
        try:
            self._jobs.replace_one(
                {"_id": job.group_id,
                 "status": {"$nin": [str(s) for s in (
                     GroupApprovalJobStatus.QUEUED,
                     GroupApprovalJobStatus.RUNNING)]}},
                _job_doc(job), upsert=True,
            )
        except DuplicateKeyError:
            pass
        else:
            return job
        existing = self._jobs.find_one({"_id": job.group_id})
        return _to_job(existing) if existing is not None else job

    def get_job(
        self, project_id: str, group_id: str
    ) -> GroupApprovalJob | None:
        doc = self._jobs.find_one({"_id": group_id})
        if doc is None or doc["project_id"] != project_id:
            return None
        return _to_job(doc)

    def claim_next_job(
        self, *, now: datetime, stale_before: datetime
    ) -> GroupApprovalJob | None:
        doc = self._jobs.find_one_and_update(
            {"$or": [
                {"status": str(GroupApprovalJobStatus.QUEUED)},
                {"status": str(GroupApprovalJobStatus.RUNNING),
                 "claimed_at": {"$lte": stale_before}},
            ]},
            {"$set": {"status": str(GroupApprovalJobStatus.RUNNING),
                      "claimed_at": now}},
            sort=[("queued_at", ASCENDING), ("_id", ASCENDING)],
            return_document=ReturnDocument.AFTER,
        )
        return _to_job(doc) if doc is not None else None

    def finish_job(self, job: GroupApprovalJob) -> bool:
        result = self._jobs.replace_one(
            {"_id": job.group_id,
             "status": str(GroupApprovalJobStatus.RUNNING),
             "claimed_at": job.claimed_at},
            _job_doc(job),
        )
        return result.matched_count == 1

    def purge_project(self, project_id: str) -> None:
        self._approvals.delete_many({"project_id": project_id})
        self._jobs.delete_many({"project_id": project_id})


def _step_doc(step: GroupApprovalStep) -> dict[str, Any]:
    return {
        "candidate_id": step.candidate_id,
        "status": str(step.status),
        "action": step.action,
        "memory_id": step.memory_id,
        "version": step.version,
        "error": step.error,
    }


def _to_step(doc: dict[str, Any]) -> GroupApprovalStep:
    return GroupApprovalStep(
        candidate_id=doc["candidate_id"],
        status=GroupApprovalStepStatus(doc["status"]),
        action=doc.get("action"),
        memory_id=doc.get("memory_id"),
        version=doc.get("version"),
        error=doc.get("error"),
    )


def _approval_doc(approval: CandidateIdentityGroupApproval) -> dict[str, Any]:
    return {
        "_id": approval.group_id,
        "project_id": approval.project_id,
        "expected_revision": approval.expected_revision,
        "canonical_memory_id": approval.canonical_memory_id,
        "steps": [_step_doc(step) for step in approval.steps],
        "created_at": approval.created_at,
        "updated_at": approval.updated_at,
    }


def _to_approval(doc: dict[str, Any]) -> CandidateIdentityGroupApproval:
    return CandidateIdentityGroupApproval(
        group_id=doc["_id"],
        project_id=doc["project_id"],
        expected_revision=doc["expected_revision"],
        canonical_memory_id=doc.get("canonical_memory_id"),
        steps=tuple(_to_step(step) for step in doc.get("steps", ())),
        created_at=(
            _aware(doc["created_at"]) if doc.get("created_at") is not None else None
        ),
        updated_at=(
            _aware(doc["updated_at"]) if doc.get("updated_at") is not None else None
        ),
    )


def _job_doc(job: GroupApprovalJob) -> dict[str, Any]:
    result = job.result
    return {
        "_id": job.group_id,
        "project_id": job.project_id,
        "request_id": job.request_id,
        "expected_revision": job.expected_revision,
        "requested_by": job.requested_by,
        "status": str(job.status),
        "queued_at": job.queued_at,
        "claimed_at": job.claimed_at,
        "finished_at": job.finished_at,
        "error": job.error,
        "error_detail": job.error_detail,
        "result": None if result is None else {
            "expected_revision": result.expected_revision,
            "canonical_memory_id": result.canonical_memory_id,
            "steps": [_step_doc(step) for step in result.steps],
            "changed": result.changed,
        },
    }


def _optional_time(value: datetime | None) -> datetime | None:
    return _aware(value) if value is not None else None


def _to_job(doc: dict[str, Any]) -> GroupApprovalJob:
    raw = doc.get("result")
    return GroupApprovalJob(
        group_id=doc["_id"],
        project_id=doc["project_id"],
        request_id=doc["request_id"],
        expected_revision=doc["expected_revision"],
        requested_by=doc.get("requested_by"),
        status=GroupApprovalJobStatus(doc["status"]),
        queued_at=_aware(doc["queued_at"]),
        claimed_at=_optional_time(doc.get("claimed_at")),
        finished_at=_optional_time(doc.get("finished_at")),
        error=doc.get("error"),
        error_detail=doc.get("error_detail"),
        result=None if raw is None else GroupApprovalJobResult(
            expected_revision=raw["expected_revision"],
            canonical_memory_id=raw.get("canonical_memory_id"),
            steps=tuple(_to_step(step) for step in raw.get("steps", ())),
            changed=raw["changed"],
        ),
    )
