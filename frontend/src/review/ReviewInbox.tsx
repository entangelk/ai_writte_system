import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { buildEntries, type InboxEntry } from "./reviewEntries";
import {
  approveIdentityGroup,
  confirmCandidate,
  correctIdentityGroupName,
  describeApiError,
  dismissGateFinding,
  getIdentityGroupApproval,
  listReviewInbox,
  REVIEW_INBOX_PAGE_MAX,
  REVIEW_INBOX_PAGE_SIZE,
  rejectCandidate,
  rejectIdentityGroup,
  resolveGateFinding,
  tagCandidateHomonym,
  type IdentityGroupApprovalState,
  type IdentityGroupRejectResult,
  type ReviewAffordance,
  type ReviewInboxItem,
  type ReviewInboxListResponse,
} from "../api/client";
import { payloadValueText } from "../projects/memoryPresentation";
import { HelpTip } from "../help/HelpTip";
import { GROUPING_HELP, HOMONYM_TAG_HELP } from "../help/helpTexts";

// The frontend never recomputes eligibility. Each button is rendered from the
// server's affordance (`eligible` drives `disabled`, `reason` fills the title),
// and this slice only wires the four binary actions — confirm/reject on a
// candidate and resolve/dismiss on a gate finding. Candidate `edit` and conflict
// `merge`/`split` affordances are carried in the payload but not yet actioned.
const ACTION_LABELS: Record<string, string> = {
  confirm: "승인",
  reject: "거절",
  resolve: "해결",
  dismiss: "무시",
};

const CANDIDATE_TYPE_LABELS: Record<string, string> = {
  character_observation: "인물",
  event_observation: "사건",
  open_question_observation: "떡밥",
};

const PAYLOAD_FIELD_LABELS: Record<string, string> = {
  name: "이름",
  homonym_tag: "동명이인 태그",
  role: "역할",
  observation: "관찰",
  event: "사건",
  question: "미해결 질문",
  horizon: "떡밥 길이",
  answer: "회수된 답",
};

// Slice 6 — the server's step literals. Unknown values render verbatim rather
// than as "알 수 없음": a literal the UI has not learned yet is still a fact.
const STEP_STATUS_LABELS: Record<string, string> = {
  applied: "반영됨",
  conflict: "충돌 — 검토 대기열로",
  failed: "실패",
  skipped: "건너뜀",
  pending: "이번 패스에서 처리 안 됨",
};

const GROUP_STATUS_NOTES: Record<string, string> = {
  contradicted: "상충하는 판정이 있는 그룹입니다. 승인 전에 후보를 직접 확인하세요.",
};


function findAffordance(
  actions: ReviewAffordance[],
  action: string,
): ReviewAffordance | undefined {
  return actions.find((a) => a.action === action);
}

/** The last group action's outcome, kept across the reload that follows it. */
type GroupOutcome =
  | { kind: "approve"; groupId: string; result: IdentityGroupApprovalState }
  | { kind: "reject"; groupId: string; result: IdentityGroupRejectResult };

// 그룹 승인은 백그라운드 잡이다(2026-12-04 브리프 D1~D4=A). 접수 직후 한 번,
// 그 뒤로는 이 간격으로 진행을 읽는다.
const APPROVAL_POLL_MS = 3000;

// 화면을 떠났다 돌아와도 진행 중인 승인을 이어 보여 주기 위한 표식. 검토함을 열
// 때마다 그룹별 조회를 보내지 않도록, 이 탭에서 접수한 그룹 하나만 기억한다.
function approvalStorageKey(projectId: string): string {
  return `review-inbox:approval:${projectId}`;
}

function isActiveApproval(state: IdentityGroupApprovalState): boolean {
  return state.status === "queued" || state.status === "running";
}

// 패스가 아예 돌지 못한 사유(잡의 error). 멤버 판정 실패는 여기가 아니라
// 결과 상자의 "실패" step 이다.
const APPROVAL_JOB_ERRORS: Record<string, string> = {
  revision_mismatch:
    "그룹이 그 사이 바뀌어 승인을 시작하지 않았습니다. 목록을 다시 읽었으니 확인한 뒤 다시 승인하세요.",
  not_found: "그룹을 찾지 못해 승인을 시작하지 않았습니다. 목록을 다시 읽었습니다.",
  judge_not_configured: "AI 판정이 설정되지 않아 그룹을 승인할 수 없습니다.",
  storage_unavailable:
    "저장소에 일시적인 문제가 있었습니다. 이미 반영된 후보는 유지되며, 다시 승인하면 이어서 진행합니다.",
  internal_error:
    "승인 처리 중 오류가 났습니다. 이미 반영된 후보는 유지되며, 다시 승인하면 이어서 진행합니다.",
};

function GroupApprovalProgress({ state }: { state: IdentityGroupApprovalState | null }) {
  const [elapsedSeconds, setElapsedSeconds] = useState(0);

  useEffect(() => {
    const startedAt = Date.now();
    const timer = window.setInterval(() => {
      setElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  const appliedCount = state?.steps.filter((step) => step.status === "applied").length ?? 0;
  return (
    <div className="group-outcome">
      <p className="status-copy" role="status">
        {state?.status === "queued"
          ? "그룹 승인을 접수했습니다. 곧 판정을 시작합니다."
          : "후보를 순서대로 판정하고 있습니다."}{" "}
        AI가 후보를 정본과 비교하므로 수분이 걸릴 수 있습니다.
      </p>
      <p>경과 시간: {Math.floor(elapsedSeconds / 60)}분 {elapsedSeconds % 60}초</p>
      {state !== null && state.steps.length > 0 && (
        <p>진행: 반영 {appliedCount}건 / 후보 {state.steps.length}건</p>
      )}
      {elapsedSeconds >= 60 && (
        <p className="status-copy" role="status">
          AI 응답을 기다리고 있습니다. 응답 지연이나 판정 재시도로 시간이 더 걸릴 수 있습니다.
        </p>
      )}
      <p className="status-copy">
        승인은 서버에서 진행됩니다. 이 화면을 떠나도 멈추지 않고, 돌아오면 결과를 보여 줍니다.
      </p>
    </div>
  );
}

export function ReviewInbox() {
  const { projectId } = useParams<{ projectId: string }>();
  const [data, setData] = useState<ReviewInboxListResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  // 지금 보이는 항목 수. 검토 뒤 다시 읽을 때 이만큼(상한까지) 받아, "더 보기"로
  // 펼친 목록이 첫 페이지로 접히지 않게 한다.
  const shownEntries = useRef(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [groupNameDraft, setGroupNameDraft] = useState<{ groupId: string; name: string } | null>(null);
  const [tagDraft, setTagDraft] = useState<{ candidateId: string; tag: string } | null>(null);
  // Kept out of `data` on purpose: the reload after an action replaces `data`,
  // and a partial pass (conflict/failed/pending members) must not disappear
  // with it — "부분 실패는 성공처럼 닫지 않는다" lives here.
  const [outcome, setOutcome] = useState<GroupOutcome | null>(null);
  const [approvalProgress, setApprovalProgress] =
    useState<IdentityGroupApprovalState | null>(null);
  // 화면을 떠나면 폴링만 멈춘다 — 승인 자체는 서버 잡이라 계속 진행된다.
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    if (projectId === undefined) {
      return;
    }
    // 한 페이지 이하만 보고 있으면 기본 페이지 그대로다.
    const response = await listReviewInbox(
      projectId,
      shownEntries.current > REVIEW_INBOX_PAGE_SIZE
        ? { limit: Math.min(REVIEW_INBOX_PAGE_MAX, shownEntries.current) }
        : {},
    );
    setData(response);
  }, [projectId]);

  async function loadMore(): Promise<void> {
    if (projectId === undefined || data === null || !data.next_cursor) {
      return;
    }
    setLoadingMore(true);
    try {
      const next = await listReviewInbox(projectId, { after: data.next_cursor });
      setData((previous) => {
        if (previous === null) return next;
        // 앞 항목이 검토로 빠지면 그룹 키가 커져 다시 올 수 있다 — id 로 거른다.
        const known = new Set(previous.items.map((item) => item.candidate_id));
        return {
          ...next,
          items: [
            ...previous.items,
            ...next.items.filter((item) => !known.has(item.candidate_id)),
          ],
        };
      });
      setError(null);
    } catch (err: unknown) {
      setError(describeApiError(err));
    } finally {
      setLoadingMore(false);
    }
  }

  /**
   * Follow a submitted group approval until the worker finishes it. The first
   * read is immediate, later ones wait APPROVAL_POLL_MS. A finished pass becomes
   * the page-level outcome; a pass that could not run at all becomes an error.
   */
  async function followApproval(
    groupId: string,
    initial: IdentityGroupApprovalState,
  ): Promise<void> {
    if (projectId === undefined) {
      return;
    }
    const storageKey = approvalStorageKey(projectId);
    window.sessionStorage.setItem(storageKey, groupId);
    let state = initial;
    let polled = false;
    try {
      setApprovalProgress(state);
      while (isActiveApproval(state)) {
        if (polled) {
          await new Promise((resolve) => window.setTimeout(resolve, APPROVAL_POLL_MS));
        }
        polled = true;
        if (!alive.current) {
          return;
        }
        state = await getIdentityGroupApproval(projectId, groupId);
        if (!alive.current) {
          return;
        }
        setApprovalProgress(state);
      }
    } finally {
      if (alive.current) {
        setApprovalProgress(null);
      }
    }
    window.sessionStorage.removeItem(storageKey);
    if (state.status !== "done") {
      return;
    }
    if (state.error !== null) {
      await load();
      throw new Error(
        APPROVAL_JOB_ERRORS[state.error] ??
          `${state.error}${state.error_detail ? `: ${state.error_detail}` : ""}`,
      );
    }
    setOutcome({ kind: "approve", groupId, result: state });
  }

  // 이 탭에서 접수한 승인이 화면을 떠난 사이 진행 중이거나 끝났다면 이어서 보여 준다.
  useEffect(() => {
    if (projectId === undefined) {
      return;
    }
    const groupId = window.sessionStorage.getItem(approvalStorageKey(projectId));
    if (groupId === null) {
      return;
    }
    void getIdentityGroupApproval(projectId, groupId)
      .then((state) => {
        if (!alive.current) {
          return;
        }
        if (state.status === null) {
          window.sessionStorage.removeItem(approvalStorageKey(projectId));
          return;
        }
        return runAction(`group-confirm:${groupId}`, () => followApproval(groupId, state));
      })
      .catch(() => {
        // 조회 실패는 조용히 둔다 — 다시 승인을 누르면 서버가 같은 잡을 돌려준다.
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId]);

  useEffect(() => {
    if (projectId === undefined) {
      setError("프로젝트 경로가 올바르지 않습니다.");
      setLoading(false);
      return;
    }

    let active = true;
    setLoading(true);
    void listReviewInbox(projectId)
      .then((response) => {
        if (active) {
          setData(response);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(describeApiError(err));
        }
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });

    return () => {
      active = false;
    };
  }, [projectId]);

  // Run one review action, then re-read the inbox so the rendered list is always
  // the server's truth (the acted item leaves the inbox). No optimistic patch.
  async function runAction(
    key: string,
    op: () => Promise<void>,
  ): Promise<void> {
    if (busy !== null) {
      return;
    }
    setBusy(key);
    try {
      await op();
      setError(null);
      await load();
    } catch (err) {
      setError(describeApiError(err));
    } finally {
      setBusy(null);
    }
  }

  function toggleGroup(groupId: string): void {
    setCollapsed((current) => {
      const next = new Set(current);
      if (next.has(groupId)) {
        next.delete(groupId);
      } else {
        next.add(groupId);
      }
      return next;
    });
  }

  function candidateActions(item: ReviewInboxItem) {
    const confirm = findAffordance(item.actions, "confirm");
    const reject = findAffordance(item.actions, "reject");
    return (
      <div className="row-actions">
        {confirm && (
          <button
            type="button"
            disabled={!confirm.eligible || busy !== null}
            title={confirm.reason ?? undefined}
            onClick={() =>
              runAction(`confirm:${item.candidate_id}`, () =>
                confirmCandidate(projectId!, item.candidate_id),
              )
            }
          >
            {ACTION_LABELS.confirm}
          </button>
        )}
        {reject && (
          <button
            type="button"
            className="ghost"
            disabled={!reject.eligible || busy !== null}
            title={reject.reason ?? undefined}
            onClick={() =>
              runAction(`reject:${item.candidate_id}`, () =>
                rejectCandidate(projectId!, item.candidate_id),
              )
            }
          >
            {ACTION_LABELS.reject}
          </button>
        )}
        {item.candidate_type === "character_observation" && (
          <button type="button" className="ghost" disabled={busy !== null}
            onClick={() => setTagDraft({ candidateId: item.candidate_id, tag: String(item.payload.homonym_tag ?? "") })}>
            동명이인 태그
          </button>
        )}
      </div>
    );
  }

  // 같은 이름은 같은 인물로 묶인다(2026-12-06). 다른 사람이면 태그를 붙여 떼어 낸다 —
  // 서버가 새 검토 대기 버전을 만들고 이름+태그가 같은 후보와 다시 묶는다.
  function tagForm(item: ReviewInboxItem) {
    if (tagDraft?.candidateId !== item.candidate_id) return null;
    const inputId = `homonym-tag-${item.candidate_id}`;
    return (
      <form className="group-name-form" onSubmit={(event) => {
        event.preventDefault();
        void runAction(`homonym-tag:${item.candidate_id}`, async () => {
          await tagCandidateHomonym(projectId!, item.candidate_id, tagDraft.tag.trim());
          setTagDraft(null);
        });
      }}>
        <span>
          <label htmlFor={inputId}>동명이인 태그 — 같은 이름의 다른 사람을 가릅니다(비우면 태그를 지웁니다)</label>
          <HelpTip topic="동명이인 태그" lines={HOMONYM_TAG_HELP} />
        </span>
        <input id={inputId} value={tagDraft.tag} placeholder="예: 형사"
          onChange={(event) => setTagDraft({ candidateId: item.candidate_id, tag: event.target.value })} />
        <div className="row-actions">
          <button type="submit" disabled={busy !== null}>태그 적용</button>
          <button type="button" className="ghost" disabled={busy !== null} onClick={() => setTagDraft(null)}>취소</button>
        </div>
      </form>
    );
  }

  function candidateSummary(item: ReviewInboxItem) {
    return (
      <Link
        className="resource-link review-summary-link"
        to={`/projects/${projectId}/review/${item.candidate_id}`}
      >
        <div className="review-summary">
          <div className="review-summary-heading">
            <strong>
              {CANDIDATE_TYPE_LABELS[item.candidate_type] ?? item.candidate_type}
            </strong>
            <span className="row-meta">
              신뢰도 {item.confidence.toFixed(2)}
              {item.conflict_count > 0 && ` · 충돌 ${item.conflict_count}`}
              {/* 그룹 안에서 후보를 가르는 축은 어느 분석 job이 만들었는가다. */}
              {item.identity_group != null && ` · 분석 ${item.job_id}`}
            </span>
          </div>
          <dl className="review-preview-fields">
            {Object.entries(item.payload).map(([key, value]) => (
              <div key={key}>
                <dt>{PAYLOAD_FIELD_LABELS[key] ?? key}</dt>
                <dd>{payloadValueText(key, value)}</dd>
              </div>
            ))}
          </dl>
          <span className="review-detail-link">상세 검토 →</span>
        </div>
      </Link>
    );
  }

  /**
   * The last group action's outcome, rendered at page level rather than inside
   * the group row. A finished group leaves the inbox entirely, so a panel that
   * lived in the row would vanish with it — and the reject summary ("건너뜀 N건")
   * and a partial pass are exactly the facts that must outlive the reload.
   */
  function groupOutcomePanel() {
    if (outcome === null) {
      return null;
    }
    if (outcome.kind === "reject") {
      const { rejected, skipped, idempotent_replay } = outcome.result;
      return (
        <div className="group-outcome" role="status">
          <p>
            그룹 거절 — 거절 {rejected.length}건 · 건너뜀 {skipped.length}건
            {idempotent_replay && " (이미 끝난 그룹이라 새로 바뀐 것은 없습니다)"}
          </p>
        </div>
      );
    }
    const { steps, canonical_memory_id, idempotent_replay } = outcome.result;
    // A pass is unfinished while any member is not `applied`/`skipped`. Saying
    // so explicitly is the point: the click succeeded (200) but the group did
    // not close, and the next click resumes from the stored progress.
    const unfinished = steps.filter(
      (step) => step.status !== "applied" && step.status !== "skipped",
    );
    const appliedCount = steps.filter((step) => step.status === "applied").length;
    const failedCount = steps.filter((step) => step.status === "failed").length;
    return (
      <div className="group-outcome" role="status">
        <p>
          그룹 승인 — 반영 {appliedCount}건
          {canonical_memory_id !== null && ` · 정본 기억 ${canonical_memory_id}`}
          {idempotent_replay && " (이미 끝난 패스의 재확인입니다)"}
        </p>
        {unfinished.length === 0 && <p>그룹 승인이 완료됐습니다.</p>}
        {failedCount > 0 && (
          <p>
            {failedCount}건의 AI 판정에 실패했습니다.
            {appliedCount > 0 && ` 이미 반영된 ${appliedCount}건은 유지됩니다.`}
          </p>
        )}
        <ul className="group-step-list">
          {steps.map((step) => (
            <li key={step.candidate_id}>
              <span className="group-step-status">
                {STEP_STATUS_LABELS[step.status] ?? step.status}
              </span>
              <span className="row-meta">
                {step.candidate_id}
                {step.action !== null && ` · ${step.action}`}
                {step.error !== null && ` · ${step.error === "InvalidJudgeResult"
                  ? "AI 판정 응답을 해석하지 못했습니다 (InvalidJudgeResult)"
                  : step.error === "ProviderError"
                    ? "AI 서비스 호출에 실패했습니다 (ProviderError)"
                    : step.error}`}
              </span>
            </li>
          ))}
        </ul>
        {unfinished.length > 0 && (
          <p className="group-outcome-remaining">
            {unfinished.length}건이 남았습니다. 충돌 후보는 검토 대기열에서 개별로
            처리하고, 나머지는 승인을 다시 눌러 이어서 진행합니다.
          </p>
        )}
      </div>
    );
  }

  function groupEntry(entry: Extract<InboxEntry, { kind: "group" }>) {
    const { group, members } = entry;
    const isCollapsed = collapsed.has(group.group_id);
    const note = GROUP_STATUS_NOTES[group.group_status];
    return (
      <li className="resource-row review-group" key={`group:${group.group_id}`}>
        <div className="review-group-header">
          <div className="review-group-copy">
            <div className="review-summary-heading">
              <strong>
                {CANDIDATE_TYPE_LABELS[members[0].candidate_type] ??
                  members[0].candidate_type}{" "}
                후보 {group.group_size}건이 같은 대상으로 묶였습니다
              </strong>
              <span className="row-meta">
                {group.group_status === "contradicted" ? "상충" : "묶임"}
              </span>
            </div>
            {group.identity_rationale_summary !== null && (
              <p className="row-meta">
                근거 — {group.identity_rationale_summary}
              </p>
            )}
            {note !== undefined && <p className="group-warning">{note}</p>}
          </div>
          <div className="row-actions">
            <button
              type="button"
              className="ghost"
              aria-expanded={!isCollapsed}
              onClick={() => toggleGroup(group.group_id)}
            >
              {isCollapsed ? "펼치기" : "접기"}
            </button>
            {members[0].candidate_type === "character_observation" && (
              <button type="button" className="ghost" disabled={busy !== null}
                onClick={() => setGroupNameDraft({ groupId: group.group_id, name: String(members[0].payload.name ?? "") })}>
                그룹 이름 수정
              </button>
            )}
            <button
              type="button"
              disabled={busy !== null}
              onClick={() =>
                runAction(`group-confirm:${group.group_id}`, async () => {
                  // 202 접수 — 판정은 서버 잡이 하고 화면은 진행을 따라 읽는다.
                  const accepted = await approveIdentityGroup(
                    projectId!,
                    group.group_id,
                    group.group_revision,
                  );
                  await followApproval(group.group_id, accepted);
                })
              }
            >
              {busy === `group-confirm:${group.group_id}` ? "그룹 승인 중…" : "그룹 승인"}
            </button>
            <button
              type="button"
              className="ghost"
              disabled={busy !== null}
              onClick={() =>
                runAction(`group-reject:${group.group_id}`, async () => {
                  const result = await rejectIdentityGroup(
                    projectId!,
                    group.group_id,
                  );
                  setOutcome({
                    kind: "reject",
                    groupId: group.group_id,
                    result,
                  });
                })
              }
            >
              그룹 거절
            </button>
          </div>
        </div>

        {groupNameDraft?.groupId === group.group_id && (
          <form className="group-name-form" onSubmit={(event) => {
            event.preventDefault();
            if (!groupNameDraft.name.trim()) return;
            void runAction(`group-name:${group.group_id}`, async () => {
              await correctIdentityGroupName(projectId!, group.group_id, group.group_revision, groupNameDraft.name.trim());
              setGroupNameDraft(null);
            });
          }}>
            <label htmlFor={`group-name-${group.group_id}`}>그룹에 함께 적용할 인물 이름</label>
            <input id={`group-name-${group.group_id}`} value={groupNameDraft.name}
              onChange={(event) => setGroupNameDraft({ groupId: group.group_id, name: event.target.value })} />
            <div className="row-actions">
              <button type="submit" disabled={busy !== null || !groupNameDraft.name.trim()}>이름 적용</button>
              <button type="button" className="ghost" disabled={busy !== null} onClick={() => setGroupNameDraft(null)}>취소</button>
            </div>
          </form>
        )}

        {!isCollapsed && (
          <ul
            className="review-group-members"
            aria-label="그룹 안 후보 목록"
          >
            {members.map((item) => (
              <li className="review-row" key={item.candidate_id}>
                {candidateSummary(item)}
                {candidateActions(item)}
                {tagForm(item)}
              </li>
            ))}
          </ul>
        )}
      </li>
    );
  }

  const entries = data === null ? [] : buildEntries(data.items);
  shownEntries.current = entries.length;

  return (
    <section className="workspace-page page-enter">
      <Link className="back-link" to={`/projects/${projectId}`}>
        ← 원고 작업 공간으로
      </Link>

      <header className="page-heading">
        <p className="eyebrow">검토함</p>
        <h1>기억 후보와 게이트 지적</h1>
        <p>AI가 만든 기억 후보와 문맥 게이트 지적을 확인하고 처리합니다.</p>
      </header>

      {/* 승인 뒤 정본을 확인·수정·병합하러 가는 길(2026-10-06 오너 요청). */}
      <p>
        <Link
          className="inline-navigation-link"
          to={`/projects/${projectId}/settings?tab=memory`}
        >승인된 작품 기억 보기 →</Link>
      </p>

      {error !== null && <p className="alert" role="alert">{error}</p>}

      {groupOutcomePanel()}

      {busy?.startsWith("group-confirm:") && (
        <GroupApprovalProgress key={busy} state={approvalProgress} />
      )}

      {loading ? (
        <p className="status-copy">검토 항목을 불러오는 중…</p>
      ) : data === null ? null : (
        <>
          <div className="heading-with-help">
            <h2 className="section-title">기억 후보</h2>
            <HelpTip topic="후보가 묶이는 방식" lines={GROUPING_HELP} />
          </div>
          {data.items.length === 0 ? (
            <div className="empty-state">
              <p>검토할 기억 후보가 없습니다.</p>
              <span>분석이 새 후보를 만들면 여기에서 승인·거절할 수 있습니다.</span>
            </div>
          ) : (
            <ul className="resource-list" aria-label="기억 후보 목록">
              {entries.map((entry) =>
                entry.kind === "group" ? (
                  groupEntry(entry)
                ) : (
                  <li
                    className="resource-row review-row"
                    key={entry.item.candidate_id}
                  >
                    {candidateSummary(entry.item)}
                    {candidateActions(entry.item)}
                    {tagForm(entry.item)}
                  </li>
                ),
              )}
            </ul>
          )}
          {data.next_cursor && (
            <div className="row-actions">
              <p className="status-copy">
                {entries.length}항목 표시
              </p>
              <button
                type="button"
                className="ghost"
                disabled={loadingMore}
                onClick={() => void loadMore()}
              >
                {loadingMore ? "불러오는 중…" : "더 보기"}
              </button>
            </div>
          )}

          <h2 className="section-title">게이트 지적</h2>
          {data.gate_findings.length === 0 ? (
            <div className="empty-state">
              <p>열린 게이트 지적이 없습니다.</p>
            </div>
          ) : (
            <ul className="resource-list" aria-label="게이트 지적 목록">
              {data.gate_findings.map((finding) => {
                const resolve = findAffordance(finding.actions, "resolve");
                const dismiss = findAffordance(finding.actions, "dismiss");
                return (
                  <li className="resource-row review-row" key={finding.id}>
                    <div className="finding-copy">
                      <span className="finding-check">{finding.check}</span>
                      <span className="row-meta">{finding.detail}</span>
                    </div>
                    <div className="row-actions">
                      {resolve && (
                        <button
                          type="button"
                          disabled={!resolve.eligible || busy !== null}
                          title={resolve.reason ?? undefined}
                          onClick={() =>
                            runAction(`resolve:${finding.id}`, () =>
                              resolveGateFinding(projectId!, finding.id),
                            )
                          }
                        >
                          {ACTION_LABELS.resolve}
                        </button>
                      )}
                      {dismiss && (
                        <button
                          type="button"
                          className="ghost"
                          disabled={!dismiss.eligible || busy !== null}
                          title={dismiss.reason ?? undefined}
                          onClick={() =>
                            runAction(`dismiss:${finding.id}`, () =>
                              dismissGateFinding(projectId!, finding.id),
                            )
                          }
                        >
                          {ACTION_LABELS.dismiss}
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
