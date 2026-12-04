import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AnalysisTrigger } from "./AnalysisTrigger";

/** Queue one JSON response per fetch call, in order. */
function mockFetch(...responses: Array<{ status?: number; body: unknown }>) {
  const fetchMock = vi.fn();
  for (const { status = 200, body } of responses) {
    fetchMock.mockResolvedValueOnce({
      ok: status >= 200 && status < 300,
      status,
      statusText: "",
      json: async () => body,
    });
  }
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

// The two blocks the version detail exposes; catalog coverage is matched by
// exact (start_offset, end_offset).
const VERSION_DETAIL = {
  body: {
    draft_version: { id: "v1" },
    snapshot: { id: "s1" },
    blocks: [
      { start_offset: 0, end_offset: 10, kind: "paragraph" },
      { start_offset: 12, end_offset: 20, kind: "paragraph" },
    ],
  },
};
// A catalog that already covers BOTH blocks → no source_ref is created.
const CATALOG_FULL = {
  body: { source_refs: [{ start_offset: 0, end_offset: 10 }, { start_offset: 12, end_offset: 20 }] },
};
// A catalog left half-built by an earlier partial failure (only block 1).
const CATALOG_PARTIAL = { body: { source_refs: [{ start_offset: 0, end_offset: 10 }] } };
const CATALOG_EMPTY = { body: { source_refs: [] } };
const JOB_CREATED = { body: { job: { id: "j1", status: "pending" }, idempotent_replay: false } };
const JOB_FAILED = {
  body: {
    job: {
      id: "j1",
      status: "failed",
      failure_reason: "source_invalid",
      failure_detail: "source_ref not found",
    },
    idempotent_replay: true,
  },
};
// 분석 실행(2026-12-04 D4=A): `/run` 은 202 로 실행 상태를 준다. 테스트 대부분은
// 이미 끝난(done) 상태를 돌려 폴링 없이 결과를 본다 — 폴링은 아래 전용 셀이 본다.
function runState(
  status: "queued" | "running" | "done" | null,
  job: Record<string, unknown> = { id: "j1", status: "succeeded" },
  extra: Record<string, unknown> = {},
) {
  return {
    status: 202,
    body: {
      job_id: job.id,
      status,
      error: null,
      error_detail: null,
      job,
      candidate_count: null,
      queued_at: null,
      finished_at: null,
      ...extra,
    },
  };
}
const runResult = (n: number, jobId = "j1") =>
  runState("done", { id: jobId, status: "succeeded" }, { candidate_count: n });

function renderTrigger(
  props: Partial<React.ComponentProps<typeof AnalysisTrigger>> = {},
) {
  return render(
    <MemoryRouter initialEntries={["/projects/p1/drafts/d1"]}>
      <Routes>
        <Route path="/projects/:projectId/review" element={<p>검토함 페이지</p>} />
        <Route
          path="/projects/:projectId/drafts/:draftId"
          element={
            <AnalysisTrigger
              projectId="p1"
              draftId="d1"
              latestVersionId="v1"
              latestSnapshotId="s1"
              readOnly={false}
              dirty={false}
              {...props}
            />
          }
        />
      </Routes>
    </MemoryRouter>,
  );
}

const runButton = () => screen.getByRole("button", { name: /이 원고 분석/ });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("AnalysisTrigger", () => {
  it("runs the job and reports the candidate count with a review link when the catalog is complete", async () => {
    const fetchMock = mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runResult(2));
    const onStatusChange = vi.fn();
    renderTrigger({ onStatusChange });
    await userEvent.click(runButton());

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(4));
    // Over-strict single-origin /api paths; catalog fully covers both blocks so
    // no source_ref POST, straight to create-job + run.
    expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/p1/snapshots/s1/source-refs");
    expect(fetchMock.mock.calls[1][0]).toBe("/api/projects/p1/drafts/d1/versions/v1");
    expect(fetchMock.mock.calls[2][0]).toBe("/api/projects/p1/analysis/jobs");
    // D5=A alignment: per-snapshot deterministic key (mirrors accept's
    // analysis_job_key) so accept's job + re-clicks converge on one job — a
    // random uuid here would orphan accept's job and duplicate candidates.
    expect(JSON.parse(fetchMock.mock.calls[2][1].body).idempotency_key).toBe("analyze:s1");
    expect(fetchMock.mock.calls[3][0]).toBe("/api/projects/p1/analysis/jobs/j1/run");
    expect(await screen.findByText(/2개 검토 후보가 생성/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: /검토함에서 확인/ }),
    ).toHaveAttribute("href", "/projects/p1/review");
    expect(onStatusChange.mock.calls.map(([status]) => status)).toEqual([
      "running",
      "complete",
    ]);
  });

  it("builds a source_ref catalog per uncovered block when none exists", async () => {
    const fetchMock = mockFetch(
      CATALOG_EMPTY,
      VERSION_DETAIL,
      { body: { id: "sr1" } }, // create block 1
      { body: { id: "sr2" } }, // create block 2
      JOB_CREATED,
      runResult(3),
    );
    renderTrigger();
    await userEvent.click(runButton());

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(6));
    expect(fetchMock.mock.calls[2][0]).toBe("/api/projects/p1/snapshots/s1/source-refs");
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({ start_offset: 0, end_offset: 10 });
    expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({ start_offset: 12, end_offset: 20 });
    expect(await screen.findByText(/3개 검토 후보가 생성/)).toBeInTheDocument();
  });

  it("self-heals a partial catalog: creates only the missing block, then runs", async () => {
    // Blocking #3 regression: an earlier partial failure left block 1's ref. The
    // retry must create only the MISSING block 2 (not skip because refs exist,
    // which would run extraction against a missing anchor).
    const fetchMock = mockFetch(
      CATALOG_PARTIAL,
      VERSION_DETAIL,
      { body: { id: "sr2" } }, // create ONLY the missing block 2
      JOB_CREATED,
      runResult(1),
    );
    renderTrigger();
    await userEvent.click(runButton());

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
    // Exactly one create, and it is block 2 (the missing one), not block 1.
    expect(fetchMock.mock.calls[2][0]).toBe("/api/projects/p1/snapshots/s1/source-refs");
    expect(fetchMock.mock.calls[2][1].method).toBe("POST");
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({ start_offset: 12, end_offset: 20 });
    expect(fetchMock.mock.calls[3][0]).toBe("/api/projects/p1/analysis/jobs");
    expect(await screen.findByText(/1개 검토 후보가 생성/)).toBeInTheDocument();
  });

  it("stops with a clear error when the snapshot has no anchorable blocks", async () => {
    // All blocks degenerate (end <= start) → nothing to catalog → extraction
    // would 400. The trigger surfaces a friendly message instead of running.
    const fetchMock = mockFetch(CATALOG_EMPTY, {
      body: { draft_version: { id: "v1" }, snapshot: { id: "s1" }, blocks: [{ start_offset: 5, end_offset: 5 }] },
    });
    renderTrigger();
    await userEvent.click(runButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("분석할 본문 블록이 없습니다");
    // No job was created/run — it stopped at the catalog step.
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("does not launch a second run on a fast double-click (busyRef guard)", async () => {
    const fetchMock = mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runResult(2));
    renderTrigger();
    // Capture the element once (its label flips to "분석 중…" after the first
    // click) and click twice: only ONE analyze sequence must run (4 calls, not 8).
    const btn = runButton();
    fireEvent.click(btn);
    fireEvent.click(btn);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(4));
    expect(await screen.findByText(/2개 검토 후보가 생성/)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it("reports when a run extracts no candidates", async () => {
    mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runResult(0));
    renderTrigger();
    await userEvent.click(runButton());
    expect(
      await screen.findByText(/새 검토 후보가 추출되지 않았습니다/),
    ).toBeInTheDocument();
  });

  it("explicitly retries the same failed snapshot job before running it", async () => {
    const fetchMock = mockFetch(
      CATALOG_FULL,
      VERSION_DETAIL,
      JOB_FAILED,
      { body: { id: "j1", status: "pending", failure_reason: null, failure_detail: null } },
      runResult(1),
    );
    renderTrigger();
    await userEvent.click(runButton());

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
    expect(fetchMock.mock.calls[3][0]).toBe("/api/projects/p1/analysis/jobs/j1/retry");
    expect(fetchMock.mock.calls[4][0]).toBe("/api/projects/p1/analysis/jobs/j1/run");
    expect(await screen.findByText(/1개 검토 후보가 생성/)).toBeInTheDocument();
  });

  it("asks before a succeeded replay and cancel leaves the old job untouched", async () => {
    const fetchMock = mockFetch(
      CATALOG_FULL,
      VERSION_DETAIL,
      { body: { job: { id: "j1", status: "succeeded" }, idempotent_replay: true } },
    );
    renderTrigger();
    await userEvent.click(runButton());

    const prompt = await screen.findByRole("alertdialog", { name: "재분석 확인" });
    expect(prompt).toHaveTextContent("재분석 하시겠습니까?");
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.queryByText(/검토 후보가 생성/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "취소" }));
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("runs a distinct job after confirmation while keeping the first snapshot key", async () => {
    vi.stubGlobal("crypto", { randomUUID: () => "fresh-intent" });
    const fetchMock = mockFetch(
      CATALOG_FULL, VERSION_DETAIL,
      { body: { job: { id: "j1", status: "succeeded" }, idempotent_replay: true } },
      CATALOG_FULL, VERSION_DETAIL,
      { body: { job: { id: "j2", status: "pending" }, idempotent_replay: false } },
      runResult(1, "j2"),
    );
    renderTrigger();
    await userEvent.click(runButton());
    await userEvent.click(await screen.findByRole("button", { name: "예, 재분석" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(7));
    expect(JSON.parse(fetchMock.mock.calls[2][1].body).idempotency_key).toBe("analyze:s1");
    expect(JSON.parse(fetchMock.mock.calls[5][1].body).idempotency_key)
      .toBe("reanalyze:s1:fresh-intent");
    expect(fetchMock.mock.calls[6][0]).toBe("/api/projects/p1/analysis/jobs/j2/run");
    expect(await screen.findByText(/1개 검토 후보가 생성/)).toBeInTheDocument();
  });

  it("retries a failed confirmed reanalysis with the same intent key", async () => {
    vi.stubGlobal("crypto", { randomUUID: () => "fresh-intent" });
    const fetchMock = mockFetch(
      CATALOG_FULL, VERSION_DETAIL,
      { body: { job: { id: "j1", status: "succeeded" }, idempotent_replay: true } },
      CATALOG_FULL, VERSION_DETAIL,
      { body: { job: { id: "j2", status: "pending" }, idempotent_replay: false } },
      { status: 502, body: { detail: "provider unavailable" } },
      CATALOG_FULL, VERSION_DETAIL,
      { body: { job: { id: "j2", status: "failed" }, idempotent_replay: true } },
      { body: { id: "j2", status: "pending" } },
      runResult(1, "j2"),
    );
    renderTrigger();
    await userEvent.click(runButton());
    await userEvent.click(await screen.findByRole("button", { name: "예, 재분석" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("provider unavailable");
    await userEvent.click(screen.getByRole("button", { name: "다시 분석" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(12));
    expect(JSON.parse(fetchMock.mock.calls[5][1].body).idempotency_key)
      .toBe("reanalyze:s1:fresh-intent");
    expect(JSON.parse(fetchMock.mock.calls[9][1].body).idempotency_key)
      .toBe("reanalyze:s1:fresh-intent");
    expect(fetchMock.mock.calls[10][0]).toBe("/api/projects/p1/analysis/jobs/j2/retry");
    expect(fetchMock.mock.calls[11][0]).toBe("/api/projects/p1/analysis/jobs/j2/run");
    expect(await screen.findByText(/1개 검토 후보가 생성/)).toBeInTheDocument();
  });

  it("treats a finished failed run as an error instead of an empty success", async () => {
    mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runState("done", {
      id: "j1",
      status: "failed",
      failure_reason: "source_invalid",
      failure_detail: "source_ref not found",
    }));
    renderTrigger();
    await userEvent.click(runButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("source_ref not found");
    expect(screen.queryByText(/새 검토 후보가 추출되지 않았습니다/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "다시 분석" })).toBeInTheDocument();
  });

  it("disables the button and states why when there is no saved version", () => {
    renderTrigger({ latestSnapshotId: null, latestVersionId: null });
    expect(runButton()).toBeDisabled();
    expect(screen.getByText(/저장된 version이 없습니다/)).toBeInTheDocument();
  });

  it("disables the button and states why when there are unsaved changes", () => {
    renderTrigger({ dirty: true });
    expect(runButton()).toBeDisabled();
    expect(screen.getByText(/먼저 저장한 뒤 분석/)).toBeInTheDocument();
  });

  it("lets the editor guard cancel an in-app review link while text is dirty", async () => {
    const onBeforeNavigateAway = vi.fn(() => false);
    renderTrigger({ dirty: true, onBeforeNavigateAway });

    await userEvent.click(screen.getByRole("link", { name: "검토함 →" }));

    expect(onBeforeNavigateAway).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("heading", { name: "원고 분석" })).toBeInTheDocument();
    expect(screen.queryByText("검토함 페이지")).toBeNull();
  });

  it("disables the button for an archived (read-only) draft", () => {
    renderTrigger({ readOnly: true });
    expect(runButton()).toBeDisabled();
    expect(screen.getByText(/보관된 원고는 분석할 수 없습니다/)).toBeInTheDocument();
  });

  it("follows an accepted run until the worker finishes it", async () => {
    // 2026-12-04 D4=A — 프록시 100초를 넘던 동기 실행의 처방. 첫 조회는 곧바로,
    // 다음은 간격 뒤다. under-strict: 접수(queued)를 완료로 읽으면 후보 수가 안 맞고,
    // over-strict: 기다리지 않으면 둘째 조회가 없다.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = mockFetch(
        CATALOG_FULL, VERSION_DETAIL, JOB_CREATED,
        runState("queued", { id: "j1", status: "pending" }),
        { body: runState("running", { id: "j1", status: "running" }).body },
        { body: runResult(4).body },
      );
      const onStatusChange = vi.fn();
      renderTrigger({ onStatusChange });
      fireEvent.click(runButton());
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5));
      expect(fetchMock.mock.calls[4][0]).toBe("/api/projects/p1/analysis/jobs/j1/run");
      expect(fetchMock.mock.calls[4][1]?.method ?? "GET").toBe("GET");
      expect(screen.getByRole("status")).toHaveTextContent("서버에서 계속됩니다");
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(await screen.findByText(/4개 검토 후보가 생성/)).toBeInTheDocument();
      expect(fetchMock).toHaveBeenCalledTimes(6);
      expect(onStatusChange.mock.calls.map(([status]) => status)).toEqual([
        "running",
        "complete",
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("resumes an analysis the server is still running (final save, revisit)", async () => {
    const fetchMock = mockFetch({ body: runResult(2, "j9").body });
    const onStatusChange = vi.fn();
    renderTrigger({ resumeJobId: "j9", onStatusChange });

    expect(await screen.findByText(/2개 검토 후보가 생성/)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe("/api/projects/p1/analysis/jobs/j9/run");
    expect(onStatusChange.mock.calls.map(([status]) => status)).toEqual([
      "running",
      "complete",
    ]);
  });

  it("names an interrupted analysis and offers to run it again", async () => {
    mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runState("done", {
      id: "j1", status: "failed", failure_reason: "interrupted",
      failure_detail: "the analysis run was interrupted",
    }));
    renderTrigger();
    await userEvent.click(runButton());

    expect(await screen.findByRole("alert"))
      .toHaveTextContent("서버가 재시작되면서 분석이 중단되었습니다");
    expect(screen.getByRole("button", { name: "다시 분석" })).toBeInTheDocument();
  });

  it("explains a run that could not start on the server", async () => {
    mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runState(
      "done", { id: "j1", status: "pending" },
      { error: "runner_not_configured", error_detail: "analysis runner is not configured" },
    ));
    renderTrigger();
    await userEvent.click(runButton());

    expect(await screen.findByRole("alert"))
      .toHaveTextContent("분석 실행기가 구성되어 있지 않습니다");
  });

  it("keeps a pre-run 524 as an error because no analysis run started", async () => {
    // A proxy timeout before the run was accepted is an ordinary error.
    const fetchMock = mockFetch(
      CATALOG_FULL, VERSION_DETAIL,
      { status: 524, body: { detail: "A timeout occurred" } },
    );
    renderTrigger();
    await userEvent.click(runButton());

    expect(await screen.findByRole("alert")).toHaveTextContent("524");
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it("surfaces an error and offers retry when the run fails", async () => {
    mockFetch(CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, { status: 502, body: { detail: "extraction failed" } });
    const onStatusChange = vi.fn();
    renderTrigger({ onStatusChange });
    await userEvent.click(runButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("extraction failed");
    expect(screen.getByRole("button", { name: "다시 분석" })).toBeInTheDocument();
    expect(onStatusChange.mock.calls.map(([status]) => status)).toEqual([
      "running",
      "failed",
    ]);
  });

  it("asks before re-spending a unit when the run is locked as a duplicate (429)", async () => {
    // 8.4 W3=A. 분석도 유료 요청이라 같은 확인 통로를 쓴다 — 여기서 되묻지 않으면
    // 이 화면만 raw `"429: …"` 를 뿌린다.
    const fetchMock = mockFetch(
      CATALOG_FULL, VERSION_DETAIL, JOB_CREATED,
      { status: 429, body: { detail: "the same request was just made" } },
      CATALOG_FULL, VERSION_DETAIL, JOB_CREATED, runResult(1),
    );
    renderTrigger();
    await userEvent.click(runButton());
    const prompt = await screen.findByRole("alertdialog", {
      name: "중복 요청 확인",
    });
    expect(prompt).toHaveTextContent("사용량이 1회 더 듭니다");
    // 확인 전에는 아무것도 다시 나가지 않는다(W4=A).
    expect(fetchMock).toHaveBeenCalledTimes(4);

    await userEvent.click(screen.getByRole("button", { name: "다시 분석" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(8));
    const runCall = fetchMock.mock.calls[7];
    expect(runCall[0]).toBe("/api/projects/p1/analysis/jobs/j1/run");
    expect(
      new Headers(runCall[1].headers as HeadersInit).get("X-Confirm-Duplicate"),
    ).toBe("1");
  });

  it("explains an exhausted quota without offering a retry (402)", async () => {
    mockFetch(
      CATALOG_FULL, VERSION_DETAIL, JOB_CREATED,
      { status: 402, body: { detail: "weekly request quota exhausted (100/100)" } },
    );
    renderTrigger();
    await userEvent.click(runButton());
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("이번 사용 한도를 모두 썼습니다");
    expect(alert).not.toHaveTextContent("402:");
  });
});
