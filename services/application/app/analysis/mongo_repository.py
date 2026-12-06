"""MongoDB adapter implementing the Phase 2A analysis repository contract."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, MongoClient, ReturnDocument
from pymongo.errors import (
    BulkWriteError,
    DuplicateKeyError,
    OperationFailure,
    PyMongoError,
)

from services.application.app.analysis.models import (
    AnalysisCandidate,
    AnalysisCandidateAction,
    AnalysisCandidateStatus,
    AnalysisCandidateType,
    AnalysisJob,
    AnalysisJobFailureReason,
    AnalysisJobStatus,
    AnalysisProvenance,
    AnalysisRunCharge,
    AnalysisRunRequest,
    AnalysisRunStatus,
    AnalysisTask,
    immutable_payload,
)
from services.application.app.analysis.repository import (
    DuplicateAnalysisCandidateRequest,
)
from services.application.app.core_sot.mongo_repository import DEFAULT_DB_NAME

_DUPLICATE_KEY_CODE = 11000


def _is_duplicate_key_error(exc: PyMongoError) -> bool:
    """Return True only when ``exc`` is a duplicate-key write failure.

    ``insert_many`` surfaces a duplicate unique index hit as a ``BulkWriteError``
    whose ``writeErrors`` carry code ``11000``. Any other ``BulkWriteError``
    (e.g. document validation, write concern) must keep its original type so an
    infrastructure failure is never mislabelled as a duplicate request.
    """

    if isinstance(exc, DuplicateKeyError):
        return True
    if isinstance(exc, BulkWriteError):
        write_errors = (exc.details or {}).get("writeErrors", [])
        return bool(write_errors) and all(
            error.get("code") == _DUPLICATE_KEY_CODE for error in write_errors
        )
    return False


class MongoAnalysisRepositorySetupError(RuntimeError):
    """Raised when MongoDB cannot install required analysis indexes."""


class MongoAnalysisRepository:
    """``AnalysisRepository`` backed by MongoDB collections.

    Transaction mode is the normal runtime path. The non-transaction fallback is
    single-writer only, matching the Core SOT local/test fallback constraint.
    """

    def __init__(
        self,
        client: MongoClient,
        *,
        db_name: str = DEFAULT_DB_NAME,
        use_transactions: bool = True,
    ) -> None:
        self._client = client
        self._db = client[db_name]
        self._use_transactions = use_transactions
        self._jobs = self._db["analysis_jobs"]
        self._tasks = self._db["analysis_tasks"]
        self._candidates = self._db["analysis_candidates"]
        # 분석 실행 요청(2026-12-04 브리프 D2=A). 문서 정체성은 job_id 하나다.
        self._runs = self._db["analysis_run_requests"]
        self.ensure_indexes()

    @classmethod
    def from_uri(
        cls,
        uri: str,
        *,
        db_name: str = DEFAULT_DB_NAME,
        use_transactions: bool = True,
    ) -> "MongoAnalysisRepository":
        return cls(
            MongoClient(uri),
            db_name=db_name,
            use_transactions=use_transactions,
        )

    def ensure_indexes(self) -> None:
        try:
            self._jobs.create_index(
                [
                    ("project_id", ASCENDING),
                    ("snapshot_id", ASCENDING),
                    ("idempotency_key", ASCENDING),
                ],
                unique=True,
                name="uniq_analysis_job_request",
            )
            self._tasks.create_index(
                [
                    ("project_id", ASCENDING),
                    ("job_id", ASCENDING),
                    ("candidate_type", ASCENDING),
                ],
                unique=True,
                name="uniq_analysis_task_request",
            )
            self._candidates.create_index(
                [
                    ("project_id", ASCENDING),
                    ("task_id", ASCENDING),
                    ("logical_key", ASCENDING),
                ],
                unique=True,
                name="uniq_analysis_candidate_request",
            )
            self._candidates.create_index(
                [("project_id", ASCENDING), ("job_id", ASCENDING)],
                name="analysis_candidates_by_job",
            )
            # v1.9.8: 정렬 키(_id)를 꼬리에 둔 목록 인덱스 — 없으면 플래너가 _id 인덱스로
            # 모든 프로젝트 문서를 훑는다.
            self._candidates.create_index(
                [("project_id", ASCENDING), ("status", ASCENDING),
                 ("_id", ASCENDING)],
                name="analysis_candidates_by_status",
            )
            self._runs.create_index(
                [("project_id", ASCENDING)],
                name="analysis_run_requests_by_project",
            )
            self._runs.create_index(
                [("status", ASCENDING), ("queued_at", ASCENDING)],
                name="analysis_run_requests_claim",
            )
        except OperationFailure as exc:
            raise MongoAnalysisRepositorySetupError(
                "failed to create required Analysis MongoDB indexes"
            ) from exc

    def next_job_id(self) -> str:
        return str(ObjectId())

    def next_task_id(self) -> str:
        return str(ObjectId())

    def next_candidate_id(self) -> str:
        return str(ObjectId())

    def get_job(self, job_id: str) -> AnalysisJob | None:
        doc = self._jobs.find_one({"_id": job_id})
        return _to_job(doc) if doc else None

    def find_job_request(
        self, project_id: str, snapshot_id: str, idempotency_key: str
    ) -> str | None:
        doc = self._jobs.find_one(
            {
                "project_id": project_id,
                "snapshot_id": snapshot_id,
                "idempotency_key": idempotency_key,
            },
            {"_id": 1},
        )
        return doc["_id"] if doc else None

    def list_jobs_for_snapshots(
        self, project_id: str, snapshot_ids: tuple[str, ...]
    ) -> tuple[AnalysisJob, ...]:
        if not snapshot_ids:
            return ()
        # uniq_analysis_job_request(project_id, snapshot_id, …) 의 앞 두 축.
        cursor = self._jobs.find(
            {"project_id": project_id, "snapshot_id": {"$in": list(snapshot_ids)}}
        )
        return tuple(_to_job(doc) for doc in cursor)

    def put_job(self, job: AnalysisJob) -> None:
        self._jobs.insert_one(_job_doc(job))

    def update_job(self, job: AnalysisJob) -> None:
        self._jobs.replace_one({"_id": job.id}, _job_doc(job))

    def get_task(self, task_id: str) -> AnalysisTask | None:
        doc = self._tasks.find_one({"_id": task_id})
        return _to_task(doc) if doc else None

    def find_task_request(
        self, project_id: str, job_id: str, candidate_type: AnalysisCandidateType
    ) -> str | None:
        doc = self._tasks.find_one(
            {
                "project_id": project_id,
                "job_id": job_id,
                "candidate_type": str(candidate_type),
            },
            {"_id": 1},
        )
        return doc["_id"] if doc else None

    def put_task(self, task: AnalysisTask) -> None:
        self._tasks.insert_one(_task_doc(task))

    def get_candidate(self, candidate_id: str) -> AnalysisCandidate | None:
        doc = self._candidates.find_one({"_id": candidate_id})
        return _to_candidate(doc) if doc else None

    def find_candidate_request(
        self, project_id: str, task_id: str, logical_key: str
    ) -> str | None:
        doc = self._candidates.find_one(
            {
                "project_id": project_id,
                "task_id": task_id,
                "logical_key": logical_key,
            },
            {"_id": 1},
        )
        return doc["_id"] if doc else None

    def put_candidate(
        self, candidate: AnalysisCandidate, *, logical_key: str
    ) -> None:
        self.put_candidates(((candidate, logical_key),))

    def put_candidates(
        self, candidates: Sequence[tuple[AnalysisCandidate, str]]
    ) -> None:
        if not candidates:
            return
        if self._use_transactions:
            self._put_candidates_transactional(candidates)
        else:
            self._put_candidates_fallback(candidates)

    def list_candidates_for_job(
        self, project_id: str, job_id: str
    ) -> tuple[AnalysisCandidate, ...]:
        cursor = self._candidates.find(
            {"project_id": project_id, "job_id": job_id}
        ).sort("_id", ASCENDING)
        return tuple(_to_candidate(doc) for doc in cursor)

    def list_needs_review_candidates(
        self, project_id: str
    ) -> tuple[AnalysisCandidate, ...]:
        cursor = self._candidates.find(
            {
                "project_id": project_id,
                "status": str(AnalysisCandidateStatus.NEEDS_REVIEW),
            }
        ).sort("_id", ASCENDING)
        return tuple(_to_candidate(doc) for doc in cursor)

    def list_needs_review_after(
        self, project_id: str, after: str | None, limit: int
    ) -> tuple[AnalysisCandidate, ...]:
        query: dict[str, Any] = {
            "project_id": project_id,
            "status": str(AnalysisCandidateStatus.NEEDS_REVIEW),
        }
        if after is not None:
            query["_id"] = {"$gt": after}
        # analysis_candidates_by_status(project_id, status, _id) 로 범위 스캔.
        cursor = self._candidates.find(query).sort("_id", ASCENDING).limit(limit)
        return tuple(_to_candidate(doc) for doc in cursor)

    def list_needs_review_candidate_ids(self, project_id: str) -> tuple[str, ...]:
        # 인덱스만 읽는(covered) 질의 — 본문(payload)을 읽지 않는다.
        cursor = self._candidates.find(
            {"project_id": project_id,
             "status": str(AnalysisCandidateStatus.NEEDS_REVIEW)},
            {"_id": 1},
        ).sort("_id", ASCENDING)
        return tuple(doc["_id"] for doc in cursor)

    def list_candidates_by_ids(
        self, project_id: str, candidate_ids: tuple[str, ...]
    ) -> tuple[AnalysisCandidate, ...]:
        if not candidate_ids:
            return ()
        cursor = self._candidates.find(
            {"_id": {"$in": list(candidate_ids)}, "project_id": project_id}
        )
        return tuple(_to_candidate(doc) for doc in cursor)

    def purge_project(self, project_id: str) -> None:
        # D8-6b: project 의 analysis 그래프(jobs·tasks·candidates) 전부 파기(직접 project_id 스코프).
        self._jobs.delete_many({"project_id": project_id})
        self._tasks.delete_many({"project_id": project_id})
        self._candidates.delete_many({"project_id": project_id})
        self._runs.delete_many({"project_id": project_id})

    def enqueue_run(self, request: AnalysisRunRequest) -> AnalysisRunRequest:
        # 끝난(또는 없는) 요청만 새 접수로 덮는다. 활성 요청이 있으면 필터가 비켜
        # 가고, upsert 의 _id 충돌(DuplicateKeyError)이 "이미 활성"을 알린다
        # (그룹 승인 잡과 같은 프리미티브).
        try:
            self._runs.replace_one(
                {"_id": request.job_id,
                 "status": {"$nin": [str(AnalysisRunStatus.QUEUED),
                                     str(AnalysisRunStatus.RUNNING)]}},
                _run_doc(request), upsert=True,
            )
        except DuplicateKeyError:
            pass
        else:
            return request
        existing = self._runs.find_one({"_id": request.job_id})
        return _to_run(existing) if existing is not None else request

    def get_run(self, job_id: str) -> AnalysisRunRequest | None:
        doc = self._runs.find_one({"_id": job_id})
        return _to_run(doc) if doc is not None else None

    def claim_next_run(
        self, *, now: datetime, stale_before: datetime
    ) -> AnalysisRunRequest | None:
        doc = self._runs.find_one_and_update(
            {"$or": [
                {"status": str(AnalysisRunStatus.QUEUED)},
                {"status": str(AnalysisRunStatus.RUNNING),
                 "claimed_at": {"$lte": stale_before}},
            ]},
            {"$set": {"status": str(AnalysisRunStatus.RUNNING),
                      "claimed_at": now}},
            sort=[("queued_at", ASCENDING), ("_id", ASCENDING)],
            return_document=ReturnDocument.AFTER,
        )
        return _to_run(doc) if doc is not None else None

    def finish_run(self, request: AnalysisRunRequest) -> bool:
        result = self._runs.replace_one(
            {"_id": request.job_id,
             "status": str(AnalysisRunStatus.RUNNING),
             "claimed_at": request.claimed_at},
            _run_doc(request),
        )
        return result.matched_count == 1

    def _put_candidates_transactional(
        self, candidates: Sequence[tuple[AnalysisCandidate, str]]
    ) -> None:
        docs = [_candidate_doc(candidate, logical_key) for candidate, logical_key in candidates]
        with self._client.start_session() as session:
            try:
                with session.start_transaction():
                    self._candidates.insert_many(docs, session=session)
            except (BulkWriteError, DuplicateKeyError) as exc:
                if _is_duplicate_key_error(exc):
                    raise DuplicateAnalysisCandidateRequest(
                        "analysis candidate request already exists"
                    ) from exc
                raise

    def update_candidate(self, candidate: AnalysisCandidate) -> None:
        # Phase 6 status transition: only the status field changes (logical_key
        # and the unique request index are untouched), so a targeted $set keeps
        # the idempotency index intact (mirrors update_job's in-place replace).
        self._candidates.update_one(
            {"_id": candidate.id},
            {"$set": {"status": str(candidate.status)}},
        )

    def _put_candidates_fallback(
        self, candidates: Sequence[tuple[AnalysisCandidate, str]]
    ) -> None:
        docs = [_candidate_doc(candidate, logical_key) for candidate, logical_key in candidates]
        inserted_ids = [doc["_id"] for doc in docs]
        try:
            self._candidates.insert_many(docs)
        except PyMongoError as exc:
            self._candidates.delete_many({"_id": {"$in": inserted_ids}})
            if _is_duplicate_key_error(exc):
                raise DuplicateAnalysisCandidateRequest(
                    "analysis candidate request already exists"
                ) from exc
            raise


def _job_doc(job: AnalysisJob) -> dict[str, Any]:
    return {
        "_id": job.id,
        "project_id": job.project_id,
        "snapshot_id": job.snapshot_id,
        "idempotency_key": job.idempotency_key,
        "status": str(job.status),
        "failure_reason": (
            str(job.failure_reason) if job.failure_reason is not None else None
        ),
        "failure_detail": job.failure_detail,
        "retry_count": job.retry_count,
        "failed_at": job.failed_at,
        "writing_candidate_report": (
            dict(job.writing_candidate_report)
            if job.writing_candidate_report is not None else None),
    }


def _aware(value: datetime | None) -> datetime | None:
    """BSON 날짜를 UTC-aware 로 되돌린다 — 저장소 공통의 경계 정규화.

    pymongo 는 client 가 ``tz_aware`` 가 아니면 naive 를 돌려주고, naive 와 aware 를
    빼면 TypeError 다. `retry_policy.cooldown_remaining` 이 aware `now` 와 여기서
    나온 ``failed_at`` 을 빼므로, 정규화가 빠지면 실패 잡의 retry 가 **500** 이다
    (2026-09-13 실측 · 같은 누락이 `writing/generation_job_mongo.py` 에도 있었다 —
    둘 다 `63b6c0d` 가 심었다). 라벨을 붙일 뿐 **시각을 옮기지 않는다** — BSON 은
    이미 UTC 라 `astimezone` 으로 바꾸면 값이 로컬 오프셋만큼 밀린다.
    """

    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _to_job(doc: dict[str, Any]) -> AnalysisJob:
    failure_reason = doc.get("failure_reason")
    return AnalysisJob(
        id=doc["_id"],
        project_id=doc["project_id"],
        snapshot_id=doc["snapshot_id"],
        idempotency_key=doc["idempotency_key"],
        status=AnalysisJobStatus(doc.get("status", AnalysisJobStatus.PENDING)),
        failure_reason=(
            AnalysisJobFailureReason(failure_reason)
            if failure_reason is not None
            else None
        ),
        failure_detail=doc.get("failure_detail"),
        retry_count=int(doc.get("retry_count") or 0),
        failed_at=_aware(doc.get("failed_at")),
        writing_candidate_report=(
            immutable_payload(doc["writing_candidate_report"])
            if doc.get("writing_candidate_report") is not None else None),
    )


def _task_doc(task: AnalysisTask) -> dict[str, Any]:
    return {
        "_id": task.id,
        "project_id": task.project_id,
        "job_id": task.job_id,
        "candidate_type": str(task.candidate_type),
    }


def _to_task(doc: dict[str, Any]) -> AnalysisTask:
    return AnalysisTask(
        id=doc["_id"],
        project_id=doc["project_id"],
        job_id=doc["job_id"],
        candidate_type=AnalysisCandidateType(doc["candidate_type"]),
    )


def _candidate_doc(candidate: AnalysisCandidate, logical_key: str) -> dict[str, Any]:
    return {
        "_id": candidate.id,
        "project_id": candidate.project_id,
        "job_id": candidate.job_id,
        "task_id": candidate.task_id,
        "logical_key": logical_key,
        "candidate_type": str(candidate.candidate_type),
        "action": str(candidate.action),
        "status": str(candidate.status),
        "provenance": str(candidate.provenance),
        "confidence": candidate.confidence,
        "source_ref_ids": list(candidate.source_ref_ids),
        "payload": dict(candidate.payload),
        "supersedes_candidate_id": candidate.supersedes_candidate_id,
    }


def _to_candidate(doc: dict[str, Any]) -> AnalysisCandidate:
    return AnalysisCandidate(
        id=doc["_id"],
        project_id=doc["project_id"],
        job_id=doc["job_id"],
        task_id=doc["task_id"],
        candidate_type=AnalysisCandidateType(doc["candidate_type"]),
        action=AnalysisCandidateAction(doc["action"]),
        status=AnalysisCandidateStatus(doc["status"]),
        provenance=AnalysisProvenance(doc["provenance"]),
        confidence=doc["confidence"],
        source_ref_ids=tuple(doc["source_ref_ids"]),
        payload=immutable_payload(doc["payload"]),
        supersedes_candidate_id=doc.get("supersedes_candidate_id"),
    )


def _run_doc(request: AnalysisRunRequest) -> dict[str, Any]:
    charge = request.charge
    return {
        "_id": request.job_id,
        "project_id": request.project_id,
        "status": str(request.status),
        "queued_at": request.queued_at,
        "claimed_at": request.claimed_at,
        "finished_at": request.finished_at,
        "error": request.error,
        "error_detail": request.error_detail,
        "charge": None if charge is None else {
            "user_id": charge.user_id,
            "action": charge.action,
            "dedupe_key": charge.dedupe_key,
            "confirmed": charge.confirmed,
        },
    }


def _to_run(doc: dict[str, Any]) -> AnalysisRunRequest:
    raw = doc.get("charge")
    return AnalysisRunRequest(
        job_id=doc["_id"],
        project_id=doc["project_id"],
        status=AnalysisRunStatus(doc["status"]),
        queued_at=_aware(doc["queued_at"]),
        claimed_at=_aware(doc.get("claimed_at")),
        finished_at=_aware(doc.get("finished_at")),
        error=doc.get("error"),
        error_detail=doc.get("error_detail"),
        charge=None if raw is None else AnalysisRunCharge(
            user_id=raw["user_id"],
            action=raw["action"],
            dedupe_key=raw["dedupe_key"],
            confirmed=bool(raw.get("confirmed", False)),
        ),
    )
