import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import {
  RAW_TEXT_MAX_CHARS,
  RAW_TEXT_WARN_CHARS,
  formatCharCount,
} from "../writing/tokenEstimate";
import {
  ApiError,
  describeApiError,
  createDraft,
  exportDraftVersion,
  finalizeDraft,
  getDraft,
  getDraftVersion,
  getProject,
  getSceneDraft,
  listDrafts,
  listDraftVersions,
  putSceneOrder,
  saveDraft,
  type Draft,
  type DraftVersion,
  type Project,
  type ReviewSourcePointer,
} from "../api/client";
import { WritingPanel } from "../writing/WritingPanel";
import { ScratchRecovery } from "../writing/ScratchRecovery";
import { GenerationPad } from "../writing/GenerationPad";
import { useGenerationJobs } from "../writing/useGenerationJobs";
import { AnalysisTrigger } from "../review/AnalysisTrigger";
import { WorkspaceReviewPanel } from "../review/WorkspaceReviewPanel";
import { SceneNotePanel } from "../notes/SceneNotePanel";
import type { NextSceneSeed } from "../writing/NextSceneButton";
import type { RevisionTarget } from "../writing/RevisionCompare";

type SaveIntent = {
  key: string;
  rawText: string;
};

const DEFINITIVE_SAVE_FAILURES = new Set([400, 404, 409, 422]);

const FINALIZE_ANALYSIS_RUNNING =
  "본문을 저장했습니다. 분석이 끝나면 최종 확정됩니다.";
const FINALIZE_ANALYSIS_DONE = "최종 저장과 분석이 완료되었습니다";
const FINALIZE_ANALYSIS_MANUAL =
  "본문은 저장되었습니다. 최종 확정하려면 분석을 다시 시도해 주세요.";

/** 저장 기록에서 접지 않고 바로 내놓는 최신 version 수 (오너 2026-08-27). */
const RECENT_VERSION_COUNT = 5;

type ToolPanel = "writing" | "analysis" | "review" | "notes";

const TOOL_PANELS: ToolPanel[] = ["writing", "analysis", "review", "notes"];

const TOOL_PANEL_LABELS: Record<ToolPanel, string> = {
  writing: "이어쓰기",
  analysis: "분석",
  review: "검토",
  notes: "메모",
};

function toolPanelLabel(panel: ToolPanel): string {
  return TOOL_PANEL_LABELS[panel];
}

function latestOf(versions: DraftVersion[]): DraftVersion | null {
  return versions.reduce<DraftVersion | null>(
    (selected, version) =>
      selected === null || version.version_number > selected.version_number
        ? version
        : selected,
    null,
  );
}

function codePointSpan(rawText: string, start: number, end: number) {
  const points = Array.from(rawText);
  if (start < 0 || end <= start || end > points.length) return null;
  return {
    quote: points.slice(start, end).join(""),
    start: points.slice(0, start).join("").length,
    end: points.slice(0, end).join("").length,
  };
}

export function DraftEditor() {
  const { projectId, draftId } = useParams<{
    projectId: string;
    draftId: string;
  }>();
  const navigate = useNavigate();
  const location = useLocation();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedPanel = searchParams.get("panel");
  // 열거를 두 벌로 두지 않는다 — 탭을 더할 때 `TOOL_PANELS` 만 고치면 주소로
  // 여는 경로(`?panel=`)가 함께 따라온다.
  const routedPanel: ToolPanel | null =
    TOOL_PANELS.find((panel) => panel === requestedPanel) ?? null;
  const [lastPanel, setLastPanel] = useState<ToolPanel>(() => routedPanel ?? "writing");
  const activePanel = routedPanel ?? lastPanel;
  // 오버레이 드로어(2026-08-26): `panel` param 이 있으면 그 탭으로 열리고, 없으면
  // 닫힌다(기본). 닫힘 상태에서도 아래 레이어들은 마운트 유지 — 변환·aria-hidden
  // 으로만 숨는다(래일 마크업의 주석 참조).
  const drawerOpen = requestedPanel !== null;
  const [project, setProject] = useState<Project | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [rawText, setRawText] = useState("");
  const [baseline, setBaseline] = useState("");
  const [versions, setVersions] = useState<DraftVersion[]>([]);
  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(null);
  const [selectedContentHash, setSelectedContentHash] = useState<string | null>(null);
  const [versionNumber, setVersionNumber] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [finalizing, setFinalizing] = useState(false);
  const [selecting, setSelecting] = useState(false);
  const [creatingNextScene, setCreatingNextScene] = useState(false);
  const [exporting, setExporting] = useState<"txt" | "markdown" | null>(null);
  const [forcedReadOnly, setForcedReadOnly] = useState(false);
  // Bumped after a successful accept so the scratch-recovery banner re-fetches
  // and clears (the accept dropped the draft's scratch server-side).
  const [scratchRefresh, setScratchRefresh] = useState(0);
  const [analysisStatus, setAnalysisStatus] = useState<
    "idle" | "running" | "failed" | "complete"
  >("idle");
  // 현재 글 수정(2026-12-02): 편집기 선택 구간(문자열 인덱스). 없으면 장면 전체를 고친다.
  const [editorSelection, setEditorSelection] =
    useState<{ start: number; end: number } | null>(null);
  // 백그라운드 생성이 자동으로 연 다음 장면(초안 상태) — 바로 열 수 있게 링크를 준다.
  const [autoOpenedSceneId, setAutoOpenedSceneId] = useState<string | null>(null);
  const [pendingReviewCount, setPendingReviewCount] = useState<number | null>(null);
  const [sourceNotice, setSourceNotice] = useState<string | null>(null);
  const [pendingSelection, setPendingSelection] = useState<{
    start: number;
    end: number;
  } | null>(null);
  const savingRef = useRef(false);
  const finalizingRef = useRef(false);
  const selectingRef = useRef(false);
  const exportingRef = useRef(false);
  const intentRef = useRef<SaveIntent | null>(null);
  const editorRef = useRef<HTMLTextAreaElement | null>(null);
  const drawerRef = useRef<HTMLElement | null>(null);
  const dockRef = useRef<HTMLElement | null>(null);
  // Retain an already-created scene if reordering fails, and share it between
  // the live candidate and its scratch copy so retrying never creates another.
  const nextScenesRef = useRef(new Map<string, Draft>());
  const creatingNextSceneRef = useRef(false);

  // 증분 3 (D6): track async (medium/long) generations. Polling lives here (not in
  // WritingPanel) so it survives tab switches and drives the tab completion badge.
  // A settled job re-fetches the scratch list — the worker appended a succeeded
  // result there, so the result pad (ScratchRecovery) resurfaces it.
  const {
    activeJobs: generationJobs,
    failedJobs: failedGenerationJobs,
    track: trackGenerationJob,
    settledUnseen: unseenGenerationJobs,
    acknowledge: acknowledgeGenerationJobs,
    dismissFailed: dismissGenerationJob,
    retry: retryGenerationJob,
    // 오너 정책(2026-12-02): 같은 장에 이 장면 뒤의 활성 장면이 있으면 "다음 장면
    // 시작"과 "다음 장면 만들기"를 화면에서 없앤다(서버도 409 로 막는다).
    nextSceneExists: hasNextScene,
  } = useGenerationJobs(projectId ?? "", draftId ?? "", {
    onSettled: (job) => {
      setScratchRefresh((count) => count + 1);
      if (job.next_scene_draft_id) setAutoOpenedSceneId(job.next_scene_draft_id);
    },
  });

  useEffect(() => {
    if (projectId === undefined || draftId === undefined) {
      setError("원고 경로가 올바르지 않습니다.");
      setLoading(false);
      return;
    }

    let active = true;
    setLoading(true);
    void Promise.all([
      getProject(projectId),
      getDraft(projectId, draftId),
      listDraftVersions(projectId, draftId),
    ])
      .then(async ([nextProject, nextDraft, { versions }]) => {
        const latest = latestOf(versions);
        const detail = latest === null
          ? null
          : await getDraftVersion(projectId, draftId, latest.id);
        const seed = location.state as { draftId?: string; draftText?: string } | null;
        const seedText = latest === null && seed?.draftId === nextDraft.id &&
          typeof seed.draftText === "string" ? seed.draftText : null;
        // 다음 장면 자동 생성(2026-12-02): version 이 없는 장면은 서버 보관 초안이
        // 있으면 그것을 미저장 본문으로 연다. 저장된 version 이 있으면 정본이 우선이다.
        const serverDraftText = latest === null && seedText === null
          ? await getSceneDraft(projectId, draftId).then(
            (found) => found.body ?? null,
            () => null,
          )
          : null;
        if (!active) return;

        const nextText = detail?.snapshot.raw_text ?? "";
        setProject(nextProject);
        setDraft(nextDraft);
        setAutoOpenedSceneId(null);
        setEditorSelection(null);
        const initialText = seedText ?? serverDraftText;
        setRawText(initialText ?? nextText);
        setBaseline(nextText);
        setVersions(versions);
        setSelectedVersionId(detail?.draft_version.id ?? null);
        setSelectedContentHash(detail?.snapshot.content_hash ?? null);
        setVersionNumber(detail?.draft_version.version_number ?? null);
        setSourceNotice(null);
        setError(null);
        setNotice(seedText !== null
          ? "생성문을 새 장면의 초안으로 열었습니다. 검토한 뒤 저장하세요."
          : serverDraftText !== null
            ? "AI가 만든 다음 장면 초안입니다. 아직 저장되지 않았습니다. 검토한 뒤 저장하세요."
            : null);
      })
      .catch((err: unknown) => {
        if (active) setError(describeApiError(err));
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [projectId, draftId, location.state]);

  // 저장 기록: 최신 RECENT_VERSION_COUNT 개만 펼쳐 두고 나머지는 접는다
  // (오너 2026-08-27). 목록 자체는 자르지 않는다 — 접는 것은 화면이다.
  const orderedVersions = [...versions]
    .sort((left, right) => right.version_number - left.version_number);
  const recentVersions = orderedVersions.slice(0, RECENT_VERSION_COUNT);
  const olderVersions = orderedVersions.slice(RECENT_VERSION_COUNT);
  const selectedIsOlder = olderVersions
    .some((version) => version.id === selectedVersionId);

  const dirty = rawText !== baseline;
  // D5-2: 본문 상한. 코드포인트 단위([...text].length)로 세는 것은 formatCharCount 와
  // 서버 Python len 을 미러링하기 때문이다. ★ textarea 에 maxLength 를 붙이지 않는다 —
  // 붙여넣기가 잘려 정본이 소리 없이 손상된다(정본 보존 정책, DraftEditor.test.tsx 의
  // no-maxlength 셀이 잠금). 프론트의 시행은 **경고 + 저장 차단**이지 잘라내기가 아니다.
  const charCount = [...rawText].length;
  const overLimit = charCount > RAW_TEXT_MAX_CHARS;
  const nearLimit = !overLimit && charCount >= RAW_TEXT_WARN_CHARS;
  const readOnly = forcedReadOnly || project?.archived === true || draft?.archived === true;
  const latest = latestOf(versions);
  const latestVersionId = latest?.id ?? null;
  const latestSnapshotId = latest?.snapshot_id ?? null;
  const isFinalized = draft?.finalized_snapshot_id !== undefined && draft?.finalized_snapshot_id !== null;
  const analysisNeedsAttention = latestSnapshotId !== null && (
    draft?.analysis_snapshot_id !== latestSnapshotId ||
    draft?.analysis_status === undefined ||
    draft?.analysis_status === null ||
    draft?.analysis_status === "failed"
  );
  const analysisRunning = analysisStatus === "running" ||
    draft?.analysis_status === "pending" || draft?.analysis_status === "running";
  // 서버에서 진행 중인 최신 snapshot 의 분석 — 분석 패널이 그 실행을 이어서 기다린다
  // (최종 저장 직후·재방문, D5=A).
  const resumeAnalysisJobId = latestSnapshotId !== null &&
    draft?.analysis_snapshot_id === latestSnapshotId &&
    (draft?.analysis_status === "pending" || draft?.analysis_status === "running")
    ? draft?.analysis_job_id ?? null
    : null;
  const analysisLabel = analysisRunning
    ? "진행 중"
    : latestSnapshotId === null
      ? "미실행"
      : analysisNeedsAttention
        ? "필요"
        : "완료";
  const onLatest = selectedVersionId !== null && selectedVersionId === latestVersionId;
  const allowNavigationAway = useCallback(
    () => !dirty || window.confirm("저장하지 않은 변경 사항을 버리고 페이지를 이동하시겠습니까?"),
    [dirty],
  );

  // 현재 글 수정(오너 2026-12-02, scene-text-revision-decisions.md). 고칠 원문은 선택
  // 구간, 없으면 장면 전체다(D1=C). 생성은 미저장 변경이 없을 때만 열리므로 이 원문은
  // 저장된 최신 본문의 일부다.
  const revisionTarget = editorSelection !== null && editorSelection.end <= rawText.length
    ? {
      text: rawText.slice(editorSelection.start, editorSelection.end),
      start: editorSelection.start,
      selected: true,
    }
    : { text: rawText, start: 0, selected: false };

  // D3=A: 수정안을 편집기의 그 구간에 **미저장**으로 넣는다. 저장은 사용자가 한다.
  // 원문이 그 자리에 그대로 있으면 거기를, 아니면 본문에서 원문을 유일하게 찾을 때만
  // 바꾼다 — 못 찾거나 여러 곳이면 엉뚱한 곳을 바꾸느니 적용하지 않는다.
  function applyRevision(target: RevisionTarget, replacement: string): string | null {
    if (readOnly || saving || finalizing || selecting || creatingNextScene) {
      return "지금은 본문을 바꿀 수 없습니다.";
    }
    let index = rawText.slice(target.start, target.start + target.text.length) === target.text
      ? target.start
      : -1;
    if (index < 0) {
      const first = rawText.indexOf(target.text);
      if (first >= 0 && rawText.indexOf(target.text, first + 1) < 0) index = first;
    }
    if (index < 0) {
      return "본문이 바뀌어 원문을 찾지 못했습니다. 수정안을 직접 옮겨 주세요.";
    }
    setRawText(rawText.slice(0, index) + replacement + rawText.slice(index + target.text.length));
    setEditorSelection(null);
    setNotice("수정안을 본문에 적용했습니다. 아직 저장되지 않았습니다. 검토한 뒤 저장하세요.");
    return null;
  }

  async function createNextScene(seed: NextSceneSeed): Promise<boolean> {
    if (projectId === undefined || draft === null || readOnly || saving || finalizing || selecting ||
      creatingNextSceneRef.current || !allowNavigationAway()) return false;
    creatingNextSceneRef.current = true;
    setCreatingNextScene(true);
    try {
      const key = `${draft.id}:${seed.requestId}`;
      let target = nextScenesRef.current.get(key);
      if (target === undefined) {
        target = await createDraft(projectId, { chapter_id: draft.chapter_id, title: seed.title });
        nextScenesRef.current.set(key, target);
      }
      const { drafts } = await listDrafts(projectId);
      const ids = drafts.filter((scene) => scene.chapter_id === draft.chapter_id && scene.id !== target.id)
        .sort((left, right) => left.position - right.position).map((scene) => scene.id);
      const currentIndex = ids.indexOf(draft.id);
      if (currentIndex < 0) throw new Error("현재 장면을 찾지 못했습니다. 다시 시도하세요.");
      ids.splice(currentIndex + 1, 0, target.id);
      await putSceneOrder(projectId, draft.chapter_id, { ordered_draft_ids: ids });
      navigate(`/projects/${projectId}/drafts/${target.id}`, {
        state: { draftId: target.id, draftText: seed.text },
      });
      return true;
    } finally {
      creatingNextSceneRef.current = false;
      setCreatingNextScene(false);
    }
  }

  useEffect(() => {
    setAnalysisStatus("idle");
  }, [latestSnapshotId]);

  // Opening the writing tab of an OPEN drawer counts as seeing the completed
  // generations, so clear the tab badge. A closed drawer must not — the pad is
  // invisible behind it (2026-08-26 drawer regression guard) — and completions
  // landing on another tab keep it lit.
  useEffect(() => {
    if (drawerOpen && activePanel === "writing" && unseenGenerationJobs > 0) {
      acknowledgeGenerationJobs();
    }
  }, [drawerOpen, activePanel, unseenGenerationJobs, acknowledgeGenerationJobs]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  useEffect(() => {
    if (pendingSelection === null) return;
    const editor = editorRef.current;
    if (editor === null) return;
    editor.focus();
    editor.setSelectionRange(pendingSelection.start, pendingSelection.end);
    setPendingSelection(null);
  }, [pendingSelection, rawText]);

  useEffect(() => {
    if (routedPanel !== null) setLastPanel(routedPanel);
  }, [routedPanel]);

  function selectPanel(panel: ToolPanel): void {
    setLastPanel(panel);
    const next = new URLSearchParams(searchParams);
    next.set("panel", panel);
    if (panel !== "review") {
      next.delete("candidate");
      next.delete("source");
    }
    setSearchParams(next);
  }

  function closeDrawer(): void {
    // Leaving the drawer drops the review deep-link params too, mirroring
    // selectPanel's review cleanup. aria-hidden 요소가 포커스를 물고 있으면 안
    // 된다 — 닫히는 순간 활성 독 탭으로 옮긴다.
    const drawer = drawerRef.current;
    if (drawer !== null && drawer.contains(document.activeElement)) {
      dockRef.current
        ?.querySelector<HTMLButtonElement>(`[data-panel="${activePanel}"]`)
        ?.focus();
    }
    const next = new URLSearchParams(searchParams);
    next.delete("panel");
    next.delete("candidate");
    next.delete("source");
    setSearchParams(next);
  }

  // Esc closes the open drawer. Not bound while closed — Esc must keep meaning
  // "stop editing" (textarea blur etc.) in the editor.
  useEffect(() => {
    if (!drawerOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") closeDrawer();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawerOpen, searchParams, activePanel]);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (
      projectId === undefined ||
      draftId === undefined ||
      !dirty ||
      readOnly ||
      creatingNextSceneRef.current ||
      finalizingRef.current ||
      savingRef.current ||
      overLimit
    ) {
      return;
    }

    savingRef.current = true;
    setSaving(true);
    setNotice(null);
    const intent = intentRef.current?.rawText === rawText
      ? intentRef.current
      : { key: crypto.randomUUID(), rawText };
    intentRef.current = intent;

    try {
      const result = await saveDraft(projectId, draftId, {
        raw_text: intent.rawText,
        idempotency_key: intent.key,
      });
      setBaseline(intent.rawText);
      const savedVersion: DraftVersion = {
        id: result.draft_version.id,
        project_id: projectId,
        draft_id: draftId,
        version_number: result.draft_version.version_number,
        snapshot_id: result.draft_version.snapshot_id,
      };
      setVersions((current) => [
        savedVersion,
        ...current.filter((version) => version.id !== savedVersion.id),
      ]);
      setSelectedVersionId(savedVersion.id);
      setSelectedContentHash(result.snapshot.content_hash);
      setVersionNumber(result.draft_version.version_number);
      setSourceNotice(null);
      setError(null);
      setNotice(
        result.idempotent_replay
          ? `version ${result.draft_version.version_number} 재확인됨`
          : `version ${result.draft_version.version_number} 저장됨`,
      );
      intentRef.current = null;
    } catch (err) {
      setError(describeApiError(err));
      if (err instanceof ApiError && DEFINITIVE_SAVE_FAILURES.has(err.status)) {
        intentRef.current = null;
        if (err.status === 409) setForcedReadOnly(true);
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  async function finalize(): Promise<void> {
    if (
      projectId === undefined || draftId === undefined || readOnly || isFinalized ||
      finalizingRef.current || savingRef.current || creatingNextSceneRef.current || overLimit
    ) return;
    finalizingRef.current = true;
    setFinalizing(true);
    setAnalysisStatus("running");
    setError(null);
    try {
      const result = await finalizeDraft(projectId, draftId, {
        raw_text: rawText,
        idempotency_key: crypto.randomUUID(),
      });
      const savedVersion: DraftVersion = {
        id: result.draft_version.id, project_id: projectId, draft_id: draftId,
        version_number: result.draft_version.version_number,
        snapshot_id: result.draft_version.snapshot_id,
      };
      setVersions((current) => [savedVersion, ...current.filter((item) => item.id !== savedVersion.id)]);
      setBaseline(rawText);
      setSelectedVersionId(savedVersion.id);
      setSelectedContentHash(result.snapshot.content_hash);
      setVersionNumber(savedVersion.version_number);
      const analysisJobStatus = result.analysis_error === null ? result.analysis_job?.status : "failed";
      const confirmed = analysisJobStatus === "succeeded";
      setDraft((current) => current === null ? current : {
        ...current,
        finalized_snapshot_id: confirmed ? result.snapshot.id : current.finalized_snapshot_id,
        analysis_snapshot_id: result.analysis_job?.snapshot_id ?? null,
        analysis_status: analysisJobStatus ?? "failed",
        analysis_job_id: result.analysis_job?.id ?? null,
      });
      if (confirmed) {
        setAnalysisStatus("complete");
        setNotice(FINALIZE_ANALYSIS_DONE);
      } else if (analysisJobStatus === "pending" || analysisJobStatus === "running") {
        setAnalysisStatus("running");
        setNotice(FINALIZE_ANALYSIS_RUNNING);
      } else {
        setAnalysisStatus("failed");
        setNotice(FINALIZE_ANALYSIS_MANUAL);
      }
    } catch (err) {
      setAnalysisStatus("failed");
      setError(describeApiError(err));
    } finally {
      finalizingRef.current = false;
      setFinalizing(false);
    }
  }

  async function selectVersion(version: DraftVersion) {
    if (
      projectId === undefined ||
      draftId === undefined ||
      version.id === selectedVersionId ||
      savingRef.current ||
      creatingNextSceneRef.current ||
      selectingRef.current
    ) {
      return;
    }
    if (
      dirty &&
      !window.confirm("저장하지 않은 변경 사항을 버리고 이 version을 여시겠습니까?")
    ) {
      return;
    }

    selectingRef.current = true;
    setSelecting(true);
    try {
      const detail = await getDraftVersion(projectId, draftId, version.id);
      setRawText(detail.snapshot.raw_text);
      setBaseline(detail.snapshot.raw_text);
      setSelectedVersionId(detail.draft_version.id);
      setSelectedContentHash(detail.snapshot.content_hash);
      setVersionNumber(detail.draft_version.version_number);
      setSourceNotice(null);
      setError(null);
      setNotice(null);
      intentRef.current = null;
    } catch (err) {
      setError(describeApiError(err));
    } finally {
      selectingRef.current = false;
      setSelecting(false);
    }
  }

  const openSource = useCallback(async (source: ReviewSourcePointer) => {
    if (
      projectId === undefined ||
      draftId === undefined ||
      source.snapshot_id === undefined ||
      source.start_offset === undefined ||
      source.end_offset === undefined ||
      savingRef.current ||
      selectingRef.current
    ) return;

    let targetDraftId = draftId;
    let targetVersions = versions;
    let target = targetVersions.find(
      (version) => version.snapshot_id === source.snapshot_id,
    );

    try {
      if (target === undefined) {
        const { drafts } = await listDrafts(projectId);
        for (const candidateDraft of drafts) {
          if (candidateDraft.id === draftId) continue;
          const listed = await listDraftVersions(projectId, candidateDraft.id);
          const matched = listed.versions.find(
            (version) => version.snapshot_id === source.snapshot_id,
          );
          if (matched !== undefined) {
            targetDraftId = candidateDraft.id;
            targetVersions = listed.versions;
            target = matched;
            break;
          }
        }
      }

      if (target === undefined) {
        setError("이 근거가 가리키는 원고 version을 찾을 수 없습니다.");
        return;
      }

      if (targetDraftId !== draftId) {
        if (
          dirty &&
          !window.confirm("저장하지 않은 변경 사항을 버리고 다른 원고의 근거를 여시겠습니까?")
        ) return;
        const next = new URLSearchParams(searchParams);
        next.set("panel", "review");
        next.set("source", source.source_ref_id);
        navigate(
          `/projects/${projectId}/drafts/${targetDraftId}?${next.toString()}`,
        );
        return;
      }

      if (
        dirty &&
        target.id !== selectedVersionId &&
        !window.confirm("저장하지 않은 변경 사항을 버리고 근거 version을 여시겠습니까?")
      ) return;

      selectingRef.current = true;
      setSelecting(true);
      const detail = target.id === selectedVersionId
        ? null
        : await getDraftVersion(projectId, targetDraftId, target.id);
      const targetText = detail?.snapshot.raw_text ?? rawText;
      const targetHash = detail?.snapshot.content_hash ?? selectedContentHash;
      const span = codePointSpan(targetText, source.start_offset, source.end_offset);
      if (
        span === null ||
        (source.quote !== undefined && span.quote !== source.quote) ||
        (source.content_hash !== undefined && targetHash !== undefined &&
          source.content_hash !== targetHash)
      ) {
        setError("근거의 offset 또는 내용이 저장된 version과 일치하지 않습니다.");
        return;
      }

      if (detail !== null) {
        setRawText(targetText);
        setBaseline(targetText);
        setSelectedVersionId(detail.draft_version.id);
        setSelectedContentHash(detail.snapshot.content_hash);
        setVersionNumber(detail.draft_version.version_number);
        intentRef.current = null;
      }
      const newest = latestOf(targetVersions);
      setSourceNotice(
        target.id === newest?.id
          ? `최신 version ${target.version_number} 근거 · 선택 영역 ${source.start_offset}–${source.end_offset}`
          : `과거 version ${target.version_number} 근거 · 현재 최신 원고가 아님 · 선택 영역 ${source.start_offset}–${source.end_offset}`,
      );
      setPendingSelection({ start: span.start, end: span.end });
      setError(null);
      setNotice(null);
    } catch (err) {
      setError(describeApiError(err));
    } finally {
      selectingRef.current = false;
      setSelecting(false);
    }
  }, [
    dirty,
    draftId,
    navigate,
    projectId,
    rawText,
    searchParams,
    selectedContentHash,
    selectedVersionId,
    versions,
  ]);

  async function download(format: "txt" | "markdown") {
    if (
      projectId === undefined ||
      draftId === undefined ||
      selectedVersionId === null ||
      exportingRef.current
    ) {
      return;
    }

    exportingRef.current = true;
    setExporting(format);
    try {
      const exported = await exportDraftVersion(
        projectId,
        draftId,
        selectedVersionId,
        format,
      );
      const url = URL.createObjectURL(
        new Blob([exported.body], { type: exported.content_type }),
      );
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = exported.filename;
      document.body.append(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
      setError(null);
    } catch (err) {
      setError(describeApiError(err));
    } finally {
      exportingRef.current = false;
      setExporting(null);
    }
  }

  // Manual analysis changes the Draft read-model fields but creates no version.
  async function refreshAnalysisStatus() {
    if (projectId === undefined || draftId === undefined) return;
    try {
      const refreshed = await getDraft(projectId, draftId);
      setDraft(refreshed);
      return refreshed;
    } catch (err) {
      setError(describeApiError(err));
    }
  }

  return (
    <section className="workspace-page editor-page">
      <Link
        className="back-link"
        to={`/projects/${projectId ?? ""}`}
        onClick={(event) => {
          if (!allowNavigationAway()) event.preventDefault();
        }}
      >
        ← 원고 목록으로 돌아가기
      </Link>

      <header className="page-heading editor-heading">
        <div>
          <p className="eyebrow">원고 편집기</p>
          <h1>{draft?.title ?? "원고"}</h1>
          <p>{project?.name ?? "프로젝트"}</p>
        </div>
      </header>

      {error !== null && <p className="alert" role="alert">{error}</p>}

      {loading || (draft !== null && draft.id !== draftId) ? (
        <p className="status-copy">원고를 불러오는 중…</p>
      ) : project === null || draft === null ? null : (
        <>
          <div className="workspace-status" aria-label="작업 상태">
            <span>{dirty ? "저장 안 됨" : "저장됨"}</span>
            <span className={analysisNeedsAttention && !analysisRunning ? "status-attention" : undefined}>
              분석 {analysisLabel}
            </span>
            <span>{isFinalized ? latestSnapshotId === draft.finalized_snapshot_id ? "최종 저장됨" : "최종 저장 후 수정됨" : "초안"}</span>
            <span>검토 대기 {pendingReviewCount === null ? "—" : `${pendingReviewCount}건`}</span>
          </div>
          {/* 모바일에서는 원고 앞의 도구 줄, 데스크톱에서는 고정 우측 띠. */}
          {projectId !== undefined && draftId !== undefined && (
            <nav
              className="rail-dock"
              ref={dockRef}
              role="tablist"
              aria-label="집필 도구 선택"
              aria-hidden={drawerOpen}
            >
              {TOOL_PANELS.map((panel) => (
                <button
                  key={panel}
                  type="button"
                  role="tab"
                  data-panel={panel}
                  aria-selected={activePanel === panel}
                  onClick={() => selectPanel(panel)}
                >
                  {toolPanelLabel(panel)}
                  {panel === "writing" && unseenGenerationJobs > 0 && (
                    <span
                      className="tab-badge"
                      aria-label={`백그라운드 생성 완료 ${unseenGenerationJobs}건`}
                    >
                      {unseenGenerationJobs}
                    </span>
                  )}
                </button>
              ))}
            </nav>
          )}
          <div className="split-workspace">
            <div className="editor-canvas">
              {readOnly && (
                <p className="read-only-note">
                  보관된 원고는 읽기 전용입니다. 저장된 본문은 계속 읽을 수 있습니다.
                </p>
              )}
              {sourceNotice !== null && (
                <p className="source-jump-notice" role="status">{sourceNotice}</p>
              )}
              <form className="editor-form" onSubmit={submit}>
            <div className="editor-meta">
              <label htmlFor="draft-body">원고 본문</label>
              <span>
                {versionNumber === null ? "아직 저장된 version 없음" : `현재 version ${versionNumber}`}
              </span>
              <span
                className={
                  overLimit ? "editor-char-count limit-over"
                    : nearLimit ? "editor-char-count limit-near"
                    : "editor-char-count"
                }
              >
                {formatCharCount(rawText)}
                {overLimit
                  ? ` / 상한 ${RAW_TEXT_MAX_CHARS.toLocaleString("ko-KR")}자 초과 — 저장할 수 없습니다`
                  : nearLimit
                    ? ` / 상한 ${RAW_TEXT_MAX_CHARS.toLocaleString("ko-KR")}자 임박`
                    : ""}
              </span>
            </div>
            <textarea
              ref={editorRef}
              id="draft-body"
              value={rawText}
              onChange={(event) => {
                setRawText(event.target.value);
                setNotice(null);
                setSourceNotice(null);
              }}
              onSelect={(event) => {
                // 현재 글 수정(2026-12-02): 선택이 있으면 그 구간을 고친다(D1=C).
                const { selectionStart, selectionEnd } = event.currentTarget;
                setEditorSelection(selectionEnd > selectionStart
                  ? { start: selectionStart, end: selectionEnd }
                  : null);
              }}
              readOnly={readOnly || selecting || creatingNextScene}
              aria-busy={selecting}
              spellCheck="true"
              placeholder="이곳에서 원고를 시작하세요."
            />
              <div className="editor-actions">
              <span aria-live="polite">
                {notice ?? (dirty ? "저장하지 않은 변경 사항" : "모든 변경 사항 저장됨")}
              </span>
              {!readOnly && (
                <button
                  type="button"
                  className="final-save-button"
                  disabled={isFinalized || finalizing || saving || selecting || creatingNextScene || overLimit || notice === FINALIZE_ANALYSIS_RUNNING}
                  title={isFinalized ? "최종 저장은 Scene당 한 번만 할 수 있습니다." : undefined}
                  onClick={() => void finalize()}
                >
                  {finalizing ? "최종 저장 중…" : isFinalized ? "최종 저장 완료" : "최종 저장·분석"}
                </button>
              )}
              {!readOnly && (
                <button
                  type="submit"
                  disabled={!dirty || saving || finalizing || selecting || creatingNextScene || overLimit}
                >
                  {saving ? "저장 중…" : "저장"}
                </button>
              )}
            </div>
              </form>

              <section className="version-panel" aria-labelledby="version-history-title">
            <div className="version-panel-heading">
              <div>
                <p className="eyebrow">저장 기록</p>
                <h2 id="version-history-title">Version history</h2>
              </div>
              {selectedVersionId !== null && (
                <div className="export-actions" aria-label="선택 version 내보내기">
                  <button
                    type="button"
                    disabled={exporting !== null}
                    onClick={() => void download("txt")}
                  >
                    {exporting === "txt" ? "내보내는 중…" : "TXT 내보내기"}
                  </button>
                  <button
                    type="button"
                    disabled={exporting !== null}
                    onClick={() => void download("markdown")}
                  >
                    {exporting === "markdown" ? "내보내는 중…" : "Markdown 내보내기"}
                  </button>
                </div>
              )}
            </div>

            {versions.length === 0 ? (
              <p className="version-empty">저장하면 첫 version이 여기에 표시됩니다.</p>
            ) : (
              <>
                <ul className="version-list" aria-label="버전 기록">
                  {recentVersions.map((version) => (
                    <li key={version.id}>
                      <button
                        type="button"
                        aria-current={version.id === selectedVersionId ? "true" : undefined}
                        disabled={saving || selecting || creatingNextScene}
                        onClick={() => void selectVersion(version)}
                      >
                        version {version.version_number}
                      </button>
                    </li>
                  ))}
                </ul>
                {/* 오너 2026-08-27: 저장할수록 버튼이 끝없이 늘어났다. 자주 쓰는
                    것은 최신 몇 개뿐이라 그것만 손에 두고 나머지는 접는다 —
                    **자르지는 않는다**(옛 version 은 여전히 전부 고를 수 있다).
                    선택 중인 version 이 접힘 안에 있으면 열어 둔다: 무엇을 보고
                    있는지 화면에서 사라지면 안 된다. */}
                {olderVersions.length > 0 && (
                  <details className="version-older" open={selectedIsOlder}>
                    <summary>이전 version {olderVersions.length}개 더 보기</summary>
                    <ul className="version-list" aria-label="이전 버전 기록">
                      {olderVersions.map((version) => (
                        <li key={version.id}>
                          <button
                            type="button"
                            aria-current={version.id === selectedVersionId ? "true" : undefined}
                            disabled={saving || selecting || creatingNextScene}
                            onClick={() => void selectVersion(version)}
                          >
                            version {version.version_number}
                          </button>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </>
            )}
              </section>
            </div>
          </div>

          {/* 드로어는 마운트를 유지하고 `panel` param으로 열린 탭을 정한다. */}
          {projectId !== undefined && draftId !== undefined && (
            <>
              <aside
                className="workspace-rail rail-drawer"
                ref={drawerRef}
                data-open={drawerOpen}
                aria-hidden={!drawerOpen}
                aria-label="집필 도구"
              >
                <div className="rail-drawer-header">
                  <nav
                    className="rail-drawer-tabs"
                    role="tablist"
                    aria-label="열린 집필 도구 전환"
                  >
                    {TOOL_PANELS.map((panel) => (
                      <button
                        key={panel}
                        type="button"
                        role="tab"
                        aria-selected={activePanel === panel}
                        onClick={() => selectPanel(panel)}
                      >
                        {toolPanelLabel(panel)}
                        {panel === "writing" && unseenGenerationJobs > 0 && (
                          <span
                            className="tab-badge"
                            aria-label={`백그라운드 생성 완료 ${unseenGenerationJobs}건`}
                          >
                            {unseenGenerationJobs}
                          </span>
                        )}
                      </button>
                    ))}
                  </nav>
                  <button
                    type="button"
                    className="rail-drawer-close"
                    aria-label="패널 닫기"
                    onClick={closeDrawer}
                  >
                    ✕
                  </button>
                </div>
                <div className="rail-panel" role="tabpanel">
                  {/* Layer tabs (dogfood 결손 수정 → 드로어 개정 2026-08-26): panels
                      stay MOUNTED and only the inactive ones are hidden — now by the
                      drawer too, which hides via transform+aria-hidden rather than
                      unmounting — so WritingPanel input state and the background
                      GenerationPad/ScratchRecovery conduit survive BOTH tab switches
                      and drawer open/close. The active panel is selected by the
                      `panel` query param (selectPanel) — unchanged. */}
                  <div
                    className={
                      activePanel === "writing" ? "rail-layer" : "rail-layer hidden"
                    }
                    aria-hidden={activePanel !== "writing"}
                  >
                    <GenerationPad
                      activeJobs={generationJobs}
                      failedJobs={failedGenerationJobs}
                      onDismissFailed={dismissGenerationJob}
                      onRetryFailed={(jobId) => void retryGenerationJob(jobId)}
                    />
                    {autoOpenedSceneId !== null && (
                      <p className="auto-next-scene-notice" role="status">
                        다음 장면을 초안 상태로 만들었습니다.{" "}
                        <Link
                          to={`/projects/${projectId}/drafts/${autoOpenedSceneId}`}
                          onClick={(event) => {
                            if (!allowNavigationAway()) event.preventDefault();
                          }}
                        >
                          다음 장면 열기
                        </Link>
                      </p>
                    )}
                    <ScratchRecovery
                      key={`scratch:${draftId}`}
                      projectId={projectId}
                      draftId={draftId}
                      refreshKey={scratchRefresh}
                      readOnly={readOnly}
                      onCreateNextScene={hasNextScene ? undefined : createNextScene}
                      onApplyRevision={applyRevision}
                    />
                    <WritingPanel
                      key={`writing:${draftId}`}
                      projectId={projectId}
                      draftId={draftId}
                      latestVersionId={latestVersionId}
                      onLatest={onLatest}
                      dirty={dirty}
                      hasVersions={versions.length > 0}
                      readOnly={readOnly}
                      onAsyncJobStarted={trackGenerationJob}
                      onCreateNextScene={hasNextScene ? undefined : createNextScene}
                      nextSceneExists={hasNextScene}
                      revisionTarget={revisionTarget}
                      onApplyRevision={applyRevision}
                    />
                  </div>
                  <div
                    className={
                      activePanel === "analysis" ? "rail-layer" : "rail-layer hidden"
                    }
                    aria-hidden={activePanel !== "analysis"}
                  >
                    <AnalysisTrigger
                      projectId={projectId}
                      draftId={draftId}
                      latestVersionId={latestVersionId}
                      latestSnapshotId={latestSnapshotId}
                      readOnly={readOnly}
                      dirty={dirty}
                      resumeJobId={resumeAnalysisJobId}
                      onStatusChange={(status) => {
                        setAnalysisStatus(status);
                        if (status === "complete" || status === "failed") {
                          void refreshAnalysisStatus().then((refreshed) => {
                            setNotice((current) => current !== FINALIZE_ANALYSIS_RUNNING
                              ? current
                              : status === "complete" && refreshed?.finalized_snapshot_id === latestSnapshotId
                                ? FINALIZE_ANALYSIS_DONE
                                : FINALIZE_ANALYSIS_MANUAL);
                          });
                        }
                      }}
                      onBeforeNavigateAway={allowNavigationAway}
                    />
                  </div>
                  <div
                    className={
                      activePanel === "review" ? "rail-layer" : "rail-layer hidden"
                    }
                    aria-hidden={activePanel !== "review"}
                  >
                    <WorkspaceReviewPanel
                      key={draftId}
                      projectId={projectId}
                      tabActive={activePanel === "review"}
                      onSourceSelect={(source) => void openSource(source)}
                      onPendingCountChange={setPendingReviewCount}
                      onBeforeNavigateAway={allowNavigationAway}
                    />
                  </div>
                  <div
                    className={
                      activePanel === "notes" ? "rail-layer" : "rail-layer hidden"
                    }
                    aria-hidden={activePanel !== "notes"}
                  >
                    <SceneNotePanel
                      projectId={projectId}
                      draftId={draftId}
                      tabActive={activePanel === "notes"}
                      readOnly={readOnly}
                      onBeforeNavigateAway={allowNavigationAway}
                    />
                  </div>
                </div>
              </aside>
            </>
          )}
        </>
      )}
    </section>
  );
}
