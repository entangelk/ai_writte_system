import { useCallback, useEffect, useRef, useState } from "react";
import {
  getGenerationJob,
  getWritingDraftState,
  retryGenerationJob,
  type WritingGenerationJob,
} from "../api/client";

// 증분 3 (D6): async medium/long generations run in the background worker. This
// hook tracks the jobs a session started, polls each every 5s WHILE it is still
// running (D6=A: "생성 중일 때만 폴링"), and reports settled jobs so the pad can
// refresh and the tab can show a completion badge. Entering a draft also
// re-fetches its still-running jobs from the server (오너 2026-12-02), so a
// refresh or a navigation back no longer drops the live indicators.
export const GENERATION_POLL_INTERVAL_MS = 5000;
const ACTIVE_STATUSES = new Set(["pending", "running"]);

function isActive(job: WritingGenerationJob): boolean {
  return ACTIVE_STATUSES.has(job.status);
}

type Options = {
  // Fired once when a tracked job reaches a terminal state (succeeded OR failed).
  // The editor uses this to re-fetch the scratch list (a succeeded result was
  // appended there by the worker).
  onSettled?: (job: WritingGenerationJob) => void;
};

export type GenerationJobsHandle = {
  // Jobs still pending/running (rendered as "생성 중" in the pad).
  activeJobs: WritingGenerationJob[];
  // Jobs that ended in failure (surfaced so a failure is never silent, D6=A).
  failedJobs: WritingGenerationJob[];
  // Register a freshly enqueued async job to begin polling it.
  track: (job: WritingGenerationJob) => void;
  // Count of jobs that settled but have not been acknowledged (the tab badge).
  settledUnseen: number;
  // Clear the unseen count (the editor calls this when the writing tab is shown).
  acknowledge: () => void;
  // Drop a failed job from the pad (session-local).
  dismissFailed: (jobId: string) => void;
  // Retry a failed job: reset it to pending server-side, which resumes polling.
  retry: (jobId: string) => Promise<void>;
  // 같은 장에 이 장면 뒤의 활성 장면이 이미 있는가(서버 판정, 오너 정책 2026-12-02).
  nextSceneExists: boolean;
};

export function useGenerationJobs(
  projectId: string,
  draftId: string,
  { onSettled }: Options = {},
): GenerationJobsHandle {
  const [jobs, setJobs] = useState<WritingGenerationJob[]>([]);
  const [settledUnseen, setSettledUnseen] = useState(0);
  const [nextSceneExists, setNextSceneExists] = useState(false);

  // The poll effect keys off `hasActive` only, so keep the live job list and the
  // latest onSettled in refs to avoid stale closures / needless effect restarts.
  const jobsRef = useRef<WritingGenerationJob[]>(jobs);
  jobsRef.current = jobs;
  const onSettledRef = useRef(onSettled);
  onSettledRef.current = onSettled;

  const track = useCallback((job: WritingGenerationJob) => {
    setJobs((current) =>
      current.some((existing) => existing.job_id === job.job_id)
        ? current
        : [job, ...current],
    );
  }, []);

  const acknowledge = useCallback(() => setSettledUnseen(0), []);

  const dismissFailed = useCallback((jobId: string) => {
    setJobs((current) => current.filter((job) => job.job_id !== jobId));
  }, []);

  const retry = useCallback(
    async (jobId: string) => {
      const target = jobsRef.current.find((job) => job.job_id === jobId);
      if (target === undefined || target.status !== "failed") return;
      let next: WritingGenerationJob;
      try {
        next = await retryGenerationJob(projectId, jobId);
      } catch {
        // Retry request failed: leave the job failed so the user can try again.
        return;
      }
      // The server reset it to pending → it becomes active again, so the poll
      // effect re-arms and picks up the eventual result.
      setJobs((current) =>
        current.map((job) => (job.job_id === jobId ? next : job)),
      );
    },
    [projectId],
  );

  // Switching drafts abandons the previous draft's tracked jobs (jobs are keyed
  // per (project, draft); the previous draft's badge must not bleed over).
  //
  // 오너 2026-12-02: 화면에 (다시) 들어왔을 때 생성 중인 job 을 서버에서 되찾아
  // 추적한다. 종전에는 진행 표시가 생성 버튼을 누른 세션의 메모리에만 있어서,
  // 나갔다 들어오면 아무것도 안 보이다가 새로고침해야 결과가 나왔다. 되찾은
  // job 은 track 과 같은 경로로 들어가 아래 폴링이 끝까지 따라간다.
  //
  // 같은 응답이 "같은 장에 다음 장면이 이미 있는가"도 준다(오너 정책 2026-12-02:
  // 있으면 "다음 장면 시작"을 화면에서 없앤다). 조회가 실패하면 false — 화면은
  // 막지 않고 서버의 409 가 정책을 지킨다.
  useEffect(() => {
    setJobs([]);
    setSettledUnseen(0);
    setNextSceneExists(false);
    if (projectId === "" || draftId === "") return;
    let cancelled = false;
    getWritingDraftState(projectId, draftId)
      .then(({ active_jobs: activeFromServer, next_scene_exists }) => {
        if (cancelled) return;
        setNextSceneExists(next_scene_exists);
        if (activeFromServer.length === 0) return;
        setJobs((current) => [
          ...current,
          ...activeFromServer.filter(
            (item) => !current.some((existing) => existing.job_id === item.job_id),
          ),
        ]);
      })
      .catch(() => {
        // 조회 실패는 표시를 더하지 않을 뿐이다 — 결과는 scratch 패드가 다시 보여 준다.
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, draftId]);

  const activeJobs = jobs.filter(isActive);
  const failedJobs = jobs.filter((job) => job.status === "failed");
  const hasActive = activeJobs.length > 0;

  useEffect(() => {
    if (!hasActive) return;
    let cancelled = false;

    async function poll() {
      const stillActive = jobsRef.current.filter(isActive);
      await Promise.all(
        stillActive.map(async (job) => {
          let next: WritingGenerationJob;
          try {
            next = await getGenerationJob(projectId, job.job_id);
          } catch {
            // Transient poll failure: leave the job active and retry next tick.
            return;
          }
          if (cancelled) return;
          if (isActive(next)) {
            // Reflect pending → running, but keep the same array reference when
            // nothing changed so the pad does not re-render on every poll.
            setJobs((current) => {
              const index = current.findIndex(
                (entry) => entry.job_id === next.job_id,
              );
              if (index === -1 || current[index].status === next.status) {
                return current;
              }
              const updated = [...current];
              updated[index] = next;
              return updated;
            });
            return;
          }
          setSettledUnseen((count) => count + 1);
          // 자동으로 열린 다음 장면이 곧 "다음 장면"이다 — 같은 화면에서 또 만들지 않게.
          if (next.next_scene_draft_id) setNextSceneExists(true);
          onSettledRef.current?.(next);
          setJobs((current) =>
            next.status === "succeeded"
              ? current.filter((entry) => entry.job_id !== next.job_id)
              : current.map((entry) =>
                  entry.job_id === next.job_id ? next : entry,
                ),
          );
        }),
      );
    }

    const timer = setInterval(() => void poll(), GENERATION_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [hasActive, projectId]);

  return {
    activeJobs,
    failedJobs,
    track,
    settledUnseen,
    acknowledge,
    dismissFailed,
    retry,
    nextSceneExists,
  };
}
