import { useEffect, useRef, useState, type MouseEvent } from "react";
import { Link } from "react-router";
import {
  ApiError,
  analyzeVersion,
  describeApiError,
  describeQuotaError,
  getAnalysisRun,
  type AnalysisRunState,
  type BillableRequestOptions,
} from "../api/client";
import { useMemberQuota } from "../quota/useMemberQuota";
import { HelpTip } from "../help/HelpTip";
import { ANALYSIS_HELP } from "../help/helpTexts";

type AnalysisTriggerProps = {
  projectId: string;
  draftId: string;
  // The latest saved version + its snapshot; analysis runs against a saved
  // snapshot, so these are null until the first save.
  latestVersionId: string | null;
  latestSnapshotId: string | null;
  readOnly: boolean;
  dirty: boolean;
  onStatusChange?: (status: "idle" | "running" | "failed" | "complete") => void;
  onBeforeNavigateAway?: () => boolean;
  // 서버에서 아직 진행 중인 분석(최종 저장이 접수한 것, 또는 화면을 떠났다 돌아온
  // 것)의 잡 id. 주어지면 그 실행을 이어서 기다린다(2026-12-04 브리프 D5=A).
  resumeJobId?: string | null;
};

type Result = { candidateCount: number };

/** 분석 실행 조회 간격 — 그룹 승인 진행 조회와 같은 값이다. */
const ANALYSIS_POLL_MS = 3000;

/** 실행 자체가 돌지 못한 사유(``error``) → 사용자 문장. */
const ANALYSIS_RUN_ERRORS: Record<string, string> = {
  runner_not_configured:
    "이 서버에는 분석 실행기가 구성되어 있지 않습니다. 관리자에게 문의하세요.",
  not_found: "분석 대상을 찾지 못했습니다. 새로고침한 뒤 다시 시도하세요.",
  storage_unavailable:
    "저장소에 잠시 연결하지 못했습니다. 잠시 후 다시 분석하세요.",
  internal_error: "분석 실행 중 예기치 못한 오류가 났습니다. 다시 분석하세요.",
};

function isActiveRun(state: AnalysisRunState | null): boolean {
  return state === null || state.status === "queued" || state.status === "running";
}

/** 끝난 실행의 실패 문장. 성공이면 ``null``. */
function describeRunFailure(state: AnalysisRunState): string | null {
  if (state.error !== null) {
    return (
      ANALYSIS_RUN_ERRORS[state.error] ??
      `${state.error}${state.error_detail ? `: ${state.error_detail}` : ""}`
    );
  }
  if (state.job.status === "succeeded") return null;
  if (state.job.failure_reason === "interrupted") {
    // D3=A: 배포·재시작으로 끊긴 분석은 쿨다운 없이 곧바로 다시 돌릴 수 있다.
    return "서버가 재시작되면서 분석이 중단되었습니다. 다시 분석하세요.";
  }
  return (
    state.job.failure_detail ??
    `분석이 완료되지 않았습니다 (상태: ${state.job.status}).`
  );
}

// The bridge from writing to review: running analysis extracts needs_review
// candidates (인물·사건·미해결 질문) from the latest saved snapshot via the 12B,
// which then appear in the Review Inbox. Without this the review surface stays
// empty and the loop is unreachable from the editor.
export function AnalysisTrigger(props: AnalysisTriggerProps) {
  const {
    projectId,
    draftId,
    latestVersionId,
    latestSnapshotId,
    readOnly,
    dirty,
    onStatusChange,
    onBeforeNavigateAway,
    resumeJobId = null,
  } = props;
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryKey, setRetryKey] = useState<string | undefined>();
  // Synchronous re-entrancy guard: setBusy is async, so a fast double-click can
  // pass the state check and launch two jobs (WritingPanel uses the same busyRef
  // pattern). The ref flips immediately.
  const busyRef = useRef(false);
  // 떠난 화면에 상태를 쓰지 않는다 — 분석은 서버에서 계속되고, 돌아오면 이어 간다.
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  // 8.4 W3=A: 분석도 유료 요청이라 같은 확인 통로를 쓴다. 여기서 되묻지 않으면
  // 이 화면만 raw `"429: …"` 를 뿌리게 된다.
  const [pendingConfirm, setPendingConfirm] =
    useState<{ kind: "duplicate" | "reanalyze"; message: string; run: () => void } | null>(null);
  const { quota, refresh: refreshQuota } = useMemberQuota();

  function guardNavigation(event: MouseEvent<HTMLAnchorElement>): void {
    if (onBeforeNavigateAway?.() === false) event.preventDefault();
  }

  const noVersion = latestSnapshotId === null || latestVersionId === null;
  const blocked =
    readOnly || dirty || noVersion
      ? readOnly
        ? "보관된 원고는 분석할 수 없습니다."
        : dirty
          ? "저장하지 않은 변경이 있습니다. 먼저 저장한 뒤 분석하세요."
          : "저장된 version이 없습니다. 본문을 먼저 저장하세요."
      : null;

  /**
   * 접수된 실행이 끝날 때까지 기다린다(2026-12-04 D4=A). 첫 조회는 곧바로, 이후는
   * ANALYSIS_POLL_MS 간격이다. 화면을 떠나면 ``null`` 이다(분석은 서버에서 계속된다).
   */
  async function follow(
    jobId: string,
    initial: AnalysisRunState | null,
  ): Promise<AnalysisRunState | null> {
    let state = initial;
    let polled = false;
    while (isActiveRun(state)) {
      if (polled) {
        await new Promise((resolve) => window.setTimeout(resolve, ANALYSIS_POLL_MS));
      }
      polled = true;
      if (!alive.current) return null;
      state = await getAnalysisRun(projectId, jobId);
      if (!alive.current) return null;
    }
    return state;
  }

  /** 끝난 실행을 화면에 옮긴다. 성공이면 ``true``. */
  function finish(state: AnalysisRunState): boolean {
    const failure = describeRunFailure(state);
    if (failure !== null) {
      setError(failure);
      onStatusChange?.("failed");
      return false;
    }
    void refreshQuota();
    setResult({ candidateCount: state.candidate_count ?? 0 });
    onStatusChange?.("complete");
    return true;
  }

  // 진행 중인 분석을 이어서 기다린다(최종 저장 직후·재방문, D5=A). 사용자가 막 누른
  // 실행과 겹치지 않게 같은 busyRef 를 쓴다.
  useEffect(() => {
    if (resumeJobId === null || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    setResult(null);
    onStatusChange?.("running");
    void (async () => {
      try {
        const state = await follow(resumeJobId, null);
        if (state === null) return;
        if (state.status === "done") {
          finish(state);
        } else {
          onStatusChange?.("idle");
        }
      } catch (err) {
        if (!alive.current) return;
        setError(describeApiError(err));
        onStatusChange?.("failed");
      } finally {
        busyRef.current = false;
        if (alive.current) setBusy(false);
      }
    })();
    // follow·finish 는 렌더마다 새 함수지만 같은 projectId 를 읽는다 — 잡이 바뀔
    // 때만 다시 따라간다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resumeJobId]);

  async function run(options: BillableRequestOptions = {}, reanalysisKey?: string) {
    if (
      busyRef.current ||
      blocked !== null ||
      latestSnapshotId === null ||
      latestVersionId === null
    )
      return;
    busyRef.current = true;
    setBusy(true);
    onStatusChange?.("running");
    setError(null);
    setResult(null);
    setPendingConfirm(null);
    setRetryKey(reanalysisKey);
    try {
      const outcome = await analyzeVersion(
        projectId,
        draftId,
        latestVersionId,
        latestSnapshotId,
        options,
        reanalysisKey,
      );
      if (outcome.reanalysisRequired) {
        setPendingConfirm({
          kind: "reanalyze",
          message: "기존 분석이 있습니다. 재분석 하시겠습니까? 새 분석은 사용량 1회가 듭니다.",
          run: () => void run({}, `reanalyze:${latestSnapshotId}:${crypto.randomUUID()}`),
        });
        onStatusChange?.("idle");
        return;
      }
      const state = await follow(outcome.jobId, outcome.run);
      if (state === null) return;
      if (finish(state)) setRetryKey(undefined);
    } catch (err) {
      if (!alive.current) return;
      let refusal = describeQuotaError(err, quota);
      if (refusal === null && err instanceof ApiError && err.status === 403) {
        // 독립 검증 2026-08-04 H-1 — WritingPanel 과 같은 경합 창, 같은 처방.
        // 정지 계정의 첫 유료 요청이 잔여 조회보다 먼저 오면 정지가 소유권
        // 거절로 위장된다. 403 에서만 한 번 다시 읽어 확정한다.
        refusal = describeQuotaError(err, await refreshQuota());
      }
      if (refusal === null) {
        setError(describeApiError(err));
      } else {
        if (refusal.kind !== "suspended") {
          void refreshQuota();
        }
        if (refusal.confirmable) {
          // 확인은 사용자 클릭에서만 나온다(W4=A) — 여기서 바로 다시 보내면
          // 확인이 무력화된다.
          setPendingConfirm({
            kind: "duplicate",
            message:
              "방금 같은 분석을 요청했습니다. 다시 분석할까요? 사용량이 1회 더 듭니다.",
            run: () => void run({ confirmDuplicate: true }, reanalysisKey),
          });
        } else {
          setError(refusal.message);
        }
      }
      onStatusChange?.("failed");
    } finally {
      busyRef.current = false;
      if (alive.current) setBusy(false);
    }
  }

  return (
    <section className="workspace-panel analysis-trigger" aria-labelledby="analysis-title">
      <div className="version-panel-heading">
        <div>
          <p className="eyebrow">검토 후보 생성</p>
          <div className="heading-with-help">
            <h2 id="analysis-title">원고 분석</h2>
            <HelpTip topic="원고 분석" lines={ANALYSIS_HELP} />
          </div>
        </div>
        <Link
          className="review-link"
          to={`/projects/${projectId}/review`}
          onClick={guardNavigation}
        >
          검토함 →
        </Link>
      </div>

      {blocked !== null ? (
        <p className="writing-block" role="note">
          <span className="writing-block-reason">{blocked}</span>
        </p>
      ) : (
        <p className="writing-hint">
          최신 저장 version에서 인물·사건·미해결 질문을 추출해 검토 후보를 만듭니다.
          생성된 후보는 검토함에서 승인·거절·수정할 수 있습니다.
        </p>
      )}

      <div className="writing-actions">
        <button type="button" disabled={busy || blocked !== null || pendingConfirm !== null} onClick={() => void run()}>
          {busy ? "분석 중…" : "이 원고 분석"}
        </button>
      </div>

      {busy && (
        <p className="writing-progress" role="status" aria-live="polite">
          <span className="spinner" aria-hidden="true" />
          원고에서 검토 후보를 추출하는 중… 다른 화면으로 가도 분석은 서버에서
          계속됩니다.
        </p>
      )}
      {pendingConfirm !== null && (
        <div className="writing-confirm" role="alertdialog" aria-label={pendingConfirm.kind === "reanalyze" ? "재분석 확인" : "중복 요청 확인"}>
          <p>{pendingConfirm.message}</p>
          <div className="writing-confirm-actions">
            <button
              type="button"
              onClick={() => {
                const rerun = pendingConfirm.run;
                setPendingConfirm(null);
                rerun();
              }}
            >
              {pendingConfirm.kind === "reanalyze" ? "예, 재분석" : "다시 분석"}
            </button>
            <button type="button" onClick={() => setPendingConfirm(null)}>
              취소
            </button>
          </div>
        </div>
      )}
      {error !== null && (
        <div className="writing-error" role="alert">
          <p className="alert">{error}</p>
          <button
            type="button"
            className="writing-retry"
            disabled={busy || blocked !== null}
            onClick={() => void run({}, retryKey)}
          >
            다시 분석
          </button>
        </div>
      )}
      {result !== null && (
        <p className="writing-notice" role="status">
          {result.candidateCount > 0 ? (
            <>
              {result.candidateCount}개 검토 후보가 생성됐습니다.{" "}
              <Link className="inline-navigation-link" to={`/projects/${projectId}/review`} onClick={guardNavigation}>
                검토함에서 확인하세요 →
              </Link>
            </>
          ) : (
            "이번 분석에서는 새 검토 후보가 추출되지 않았습니다. 본문을 보완한 뒤 다시 시도해 보세요."
          )}
        </p>
      )}
    </section>
  );
}
