import type { components } from "./schema";

// Single origin: nginx (deployed) and the Vite dev server (dev) both proxy /api
// to the Application. Session cookies stay same-origin, so CORS remains closed.
export const API_BASE = "/api";

type UnauthorizedListener = () => void;
const unauthorizedListeners = new Set<UnauthorizedListener>();

export function subscribeUnauthorized(listener: UnauthorizedListener): () => void {
  unauthorizedListeners.add(listener);
  return () => {
    unauthorizedListeners.delete(listener);
  };
}

/** Raised for any non-2xx response; `detail` carries the FastAPI error text. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly detail: string,
    /**
     * Slice 8.4 (W2): seconds from `Retry-After`, `null` when the response had
     * no such header. The quota lock (429) is the only producer today, and the
     * server already sends it — until now the wrapper dropped it, so the panel
     * could not say *how long*. It stays `null` rather than a guessed default:
     * inventing a duration would show a countdown the server never promised.
     */
    readonly retryAfterSeconds: number | null = null,
  ) {
    super(detail);
    this.name = "ApiError";
  }
}

function readRetryAfter(response: Response): number | null {
  // `headers` is optional-chained on purpose: this repo's component tests stub
  // `fetch` with hand-rolled `{ ok, status, json }` objects (they predate this
  // slice and none of them care about headers). A hard read would turn every
  // one of those into a TypeError inside the error path — i.e. this wrapper
  // would break error handling in tests that are about something else entirely.
  const raw = response.headers?.get("Retry-After") ?? null;
  if (raw === null) {
    return null;
  }
  const seconds = Number(raw);
  // The HTTP-date form is legal but this server never sends it; a non-numeric
  // value means "unknown", not 0 (0 would render as "retry now").
  return Number.isFinite(seconds) ? seconds : null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetchApi(path, init);
  if (!response.ok) {
    throw new ApiError(
      response.status,
      await readDetail(response),
      readRetryAfter(response),
    );
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

async function fetchApi(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
  });
  // Auth endpoints handle their own expected 401s. Any other 401 means a
  // previously valid browser session can no longer authorize workspace work.
  if (response.status === 401 && !path.startsWith("/auth/")) {
    for (const listener of unauthorizedListeners) {
      listener();
    }
  }
  return response;
}

async function readDetail(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") {
      return body.detail;
    }
    return JSON.stringify(body.detail ?? body);
  } catch {
    return response.statusText || `HTTP ${response.status}`;
  }
}

// Both request bodies and response payloads come from the generated OpenAPI
// types (SoT v1.6.95 put `response_model` on the Product shell spine, so the
// schema now carries real response shapes). Nothing here is hand-declared: a
// backend payload change fails the type check after `npm run gen:api`.
export type CreateProjectRequest = components["schemas"]["CreateProjectRequest"];
export type LoginRequest = components["schemas"]["LoginRequest"];
export type LoginResponse = components["schemas"]["LoginResponse"];
export type SignupRequest = components["schemas"]["SignupRequest"];
export type SignupResponse = components["schemas"]["SignupResponse"];
export type LogoutResponse = components["schemas"]["LogoutResponse"];
export type User = components["schemas"]["UserPayload"];
export type AdminUser = components["schemas"]["AdminUserPayload"];
export type AdminProject = components["schemas"]["AdminProjectPayload"];
export type AdminObservabilityKpi =
  components["schemas"]["AdminObservabilityKpiResponse"];
export type AccessGrant = components["schemas"]["AccessGrantPayload"];
export type AccessLogEntry = components["schemas"]["AccessLogEntryPayload"];
export type ActivityEvent = components["schemas"]["ActivityEventPayload"];
export type PersonalActivityEvent =
  components["schemas"]["PersonalActivityEventPayload"];
export type AdminAuditEvent = components["schemas"]["AdminAuditEventPayload"];
export type Project = components["schemas"]["ProjectPayload"];
export type ProjectListResponse = components["schemas"]["ProjectListResponse"];
export type ProjectBrief = components["schemas"]["ProjectBriefVersionPayload"];
export type ProjectBriefGetResponse = components["schemas"]["ProjectBriefGetResponse"];
export type PutProjectBriefRequest = components["schemas"]["PutProjectBriefRequest"];
export type ProjectBriefPutResponse = components["schemas"]["ProjectBriefPutResponse"];
export type ProjectBriefVersionListResponse =
  components["schemas"]["ProjectBriefVersionListResponse"];
export type CreateDraftRequest = components["schemas"]["CreateDraftRequest"];
export type Draft = components["schemas"]["DraftPayload"];
export type Scene = components["schemas"]["ScenePayload"];
export type DraftListResponse = components["schemas"]["DraftListResponse"];
export type Chapter = components["schemas"]["ChapterPayload"];
export type ChapterListResponse = components["schemas"]["ChapterListResponse"];
export type CreateChapterRequest = components["schemas"]["CreateChapterRequest"];
export type ChapterOrderPutRequest = components["schemas"]["ChapterOrderPutRequest"];
export type ChapterOrderPutResponse = components["schemas"]["ChapterOrderPutResponse"];
export type SceneOrderPutRequest = components["schemas"]["SceneOrderPutRequest"];
export type SceneOrderPutResponse = components["schemas"]["SceneOrderPutResponse"];
export type DraftVersion = components["schemas"]["DraftVersionMetaPayload"];
export type DraftVersionListResponse = components["schemas"]["DraftVersionListResponse"];
export type DraftVersionDetail = components["schemas"]["DraftVersionDetailResponse"];
export type DraftVersionExport = components["schemas"]["DraftVersionExportResponse"];
export type ProjectExport = components["schemas"]["ProjectExportResponse"];
export type SaveDraftRequest = components["schemas"]["SaveDraftRequest"];
export type SaveDraftResponse = components["schemas"]["SaveDraftResponse"];
export type FinalizeDraftResponse = components["schemas"]["FinalizeDraftResponse"];
export type WritingGenerateRequest = components["schemas"]["WritingGenerateRequest"];
export type WritingCandidate = components["schemas"]["WritingCandidatePayload"];
export type WritingContextBudget =
  components["schemas"]["WritingContextBudgetPayload"];
// Current servers queue every generation. During deployment an older server
// may still answer with a synchronous candidate.
export type WritingGenerationJob =
  components["schemas"]["WritingGenerationJobPayload"];
export type WritingGenerationJobAccepted =
  components["schemas"]["WritingGenerationJobAcceptedPayload"];
export type WritingGateRequest = components["schemas"]["WritingGateRequest"];
export type WritingGate = components["schemas"]["WritingGatePayload"];
export type WritingGateFinding = components["schemas"]["WritingGateFindingPayload"];
export type WritingReviseRequest = components["schemas"]["WritingReviseRequest"];
export type WritingReviseGateResponse =
  components["schemas"]["WritingReviseGateResponse"];
export type WritingReviseGatePartial =
  components["schemas"]["WritingReviseGatePartial"];
export type WritingLoop = components["schemas"]["WritingLoopPayload"];
export type WritingLoopStage = components["schemas"]["WritingStagePayload"];
export type WritingAcceptRequest = components["schemas"]["WritingAcceptRequest"];
export type WritingAcceptResponse = components["schemas"]["WritingAcceptResponse"];
export type WritingAcceptAnalysisPartial =
  components["schemas"]["WritingAcceptAnalysisPartial"];

export function login(body: LoginRequest): Promise<LoginResponse> {
  return request("/auth/login", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// 승인제 가입 요청 (2026-08-22): 201이면 요청은 접수된 것 — 계정은 관리자 승인
// 전까지 아무것도 아니다(로그인 시도는 403 "승인 대기"). username 중복은 409.
export function requestSignup(
  body: SignupRequest,
): Promise<SignupResponse> {
  return request("/auth/signup", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function logout(): Promise<LogoutResponse> {
  return request("/auth/logout", { method: "POST" });
}

export function getCurrentUser(): Promise<User> {
  return request("/auth/me");
}

export function listAdminUsers(): Promise<components["schemas"]["AdminUserListResponse"]> {
  return request("/admin/users");
}

export function createAdminUser(
  body: components["schemas"]["CreateUserRequest"],
): Promise<AdminUser> {
  return request("/admin/users", { method: "POST", body: JSON.stringify(body) });
}

export function deactivateAdminUser(userId: string): Promise<AdminUser> {
  return request(`/admin/users/${encodeURIComponent(userId)}/deactivate`, {
    method: "POST",
  });
}

// 계정 잔여 정리(Slice 4b, 2026-09-12): dry-run 조사 → 사용자명 확인 → 실행.
// 조사는 파괴가 없고(②ⓐ), 실행의 사유는 감사 행에 남는다(③ⓐ).
export type AdminAccountReconcileSurvey =
  components["schemas"]["AdminAccountReconcileSurvey"];
export type AdminAccountReconcileResult =
  components["schemas"]["AdminAccountReconcileResult"];

export function surveyAdminAccountReconcile(
  userId: string,
): Promise<components["schemas"]["AdminAccountReconcileSurvey"]> {
  return request(`/admin/users/${encodeURIComponent(userId)}/reconcile`);
}

export function reconcileAdminAccount(
  userId: string,
  body: components["schemas"]["AdminAccountReconcileRequest"],
): Promise<components["schemas"]["AdminAccountReconcileResult"]> {
  return request(`/admin/users/${encodeURIComponent(userId)}/reconcile`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

// 승인제 가입(2026-08-22): 요청 목록·승인·거절. 승인·거절은 pending 요청에만
// 성공한다 — 서버가 이미 처리된 요청에 409 로 답하면 화면은 목록을 다시 읽는다.
export type AdminSignupRequest =
  components["schemas"]["AdminSignupPayload"];

export function listAdminSignupRequests(): Promise<
  components["schemas"]["AdminSignupListResponse"]
> {
  return request("/admin/signup-requests");
}

export function approveAdminSignup(
  userId: string,
): Promise<AdminSignupRequest> {
  return request(
    `/admin/signup-requests/${encodeURIComponent(userId)}/approve`,
    { method: "POST" },
  );
}

export function rejectAdminSignup(
  userId: string,
): Promise<AdminSignupRequest> {
  return request(
    `/admin/signup-requests/${encodeURIComponent(userId)}/reject`,
    { method: "POST" },
  );
}

// 회원 quota 운영(Phase 8.5, 2026-08-24): 조회 2종 + 변경 3종. 변경은 전부
// 감사 사유가 필수다(D3=ⓑ). 한도 변경은 두 창을 **통째로 대체**하므로 호출하는
// 쪽에서 변경 없는 창도 현재 유효값을 함께 실어야 한다(한 창만 보내면 다른
// 창이 null=무제한이 된다 — routers/admin.py change_quota_limits).
export type AdminQuotaPolicy = components["schemas"]["AdminQuotaPolicyPayload"];
export type AdminQuotaPolicyDetail =
  components["schemas"]["AdminQuotaPolicyDetailResponse"];

export function listAdminQuotaPolicies(): Promise<
  components["schemas"]["AdminQuotaPolicyListResponse"]
> {
  return request("/admin/quota-policies");
}

export function getAdminQuotaPolicy(
  userId: string,
): Promise<AdminQuotaPolicyDetail> {
  return request(`/admin/quota-policies/${encodeURIComponent(userId)}`);
}

export function changeAdminQuotaLimits(
  userId: string,
  body: components["schemas"]["AdminQuotaLimitsChangeRequest"],
): Promise<AdminQuotaPolicyDetail> {
  return request(`/admin/quota-policies/${encodeURIComponent(userId)}/limits`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function suspendAdminQuota(
  userId: string,
  reason: string,
): Promise<AdminQuotaPolicyDetail> {
  return request(`/admin/quota-policies/${encodeURIComponent(userId)}/suspend`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function activateAdminQuota(
  userId: string,
  reason: string,
): Promise<AdminQuotaPolicyDetail> {
  return request(`/admin/quota-policies/${encodeURIComponent(userId)}/activate`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function listAdminProjects(): Promise<components["schemas"]["AdminProjectListResponse"]> {
  return request("/admin/projects");
}

export function listAdminAuditEvents(): Promise<
  components["schemas"]["AdminAuditEventListResponse"]
> {
  return request("/admin/audit-events");
}

export function purgeAdminProject(projectId: string, reason: string): Promise<void> {
  return request(`/admin/projects/${encodeURIComponent(projectId)}/purge`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

// 관리 콘솔 아카이브(2026-08-28) — purge 는 보관된 프로젝트만 받는데 그 상태로
// 만드는 진입점이 없어 도달이 막혀 있었다. 소유자의 DELETE /projects/{id} 와
// 같은 동작을 admin 권한으로만.
export function adminArchiveProject(projectId: string): Promise<AdminProject> {
  return request(`/admin/projects/${encodeURIComponent(projectId)}/archive`, {
    method: "POST",
  });
}

export function getAdminObservabilityKpi(): Promise<AdminObservabilityKpi> {
  return request("/admin/observability/kpi");
}

export async function issueProjectAccessGrant(
  projectId: string,
  reason: string,
): Promise<AccessGrant> {
  const response = await request<components["schemas"]["AccessGrantCreateResponse"]>(
    `/admin/projects/${encodeURIComponent(projectId)}/access-grants`,
    { method: "POST", body: JSON.stringify({ reason }) },
  );
  return response.grant;
}

export async function listProjectAccessLog(projectId: string): Promise<AccessLogEntry[]> {
  const response = await request<components["schemas"]["AccessLogResponse"]>(
    `/projects/${encodeURIComponent(projectId)}/access-log`,
  );
  return response.entries;
}

/**
 * Phase 9 Slice 9.1 (A5=B, operation 77) — 소유자가 자기 프로젝트의 활동을 본다.
 *
 * ★ 응답은 **최신순 100건 고정**이다(서버 기본값, 페이징 파라미터 없음). 화면이 그
 * 사실을 문장으로 말해야 한다 — 말하지 않으면 사용자는 "전부"로 읽는다(브리프 S2=ⓐ).
 */
export async function listProjectActivity(projectId: string): Promise<ActivityEvent[]> {
  const response = await request<components["schemas"]["ActivityLogResponse"]>(
    `/projects/${encodeURIComponent(projectId)}/activity`,
  );
  return response.events;
}

/**
 * Slice 9.2 P1=ⓐ (operation 78) — 개인 허브의 통합 활동.
 *
 * **project id 를 넘기지 않는다**(S-3): 범위는 서버가 세션 주체에서 유도한 **소유
 * 프로젝트 집합**이다(P8=ⓐ). 응답은 project-scoped 와 한 필드만 다르다 — `project_id`.
 */
export async function listMyActivity(): Promise<PersonalActivityEvent[]> {
  const response = await request<
    components["schemas"]["PersonalActivityLogResponse"]
  >("/me/activity");
  return response.events;
}

// --- 계정 탈퇴 (Slice 1·2, 화면은 Slice 4) ------------------------------------

export type Withdrawal = components["schemas"]["WithdrawalResponse"];

/**
 * 유예 상태를 읽는다 (Slice 2 = ⓑ, operation 105).
 *
 * **탈퇴 중이 아닌 계정은 두 필드가 모두 `null` 이다** — 취소한 계정과 한 번도
 * 요청한 적 없는 계정은 이 payload 에서 구별되지 않는다(D5=A, 서버 계약).
 */
export function getMyWithdrawal(): Promise<Withdrawal> {
  return request("/me/withdrawal");
}

/**
 * 탈퇴를 요청한다. **아무것도 지우지 않는다** — 유예가 시작될 뿐이다.
 *
 * **재요청은 200 멱등**이라 먼저 찍힌 시각이 그대로 온다(화면의 "남은 N일" 이
 * 되돌아가지 않는다). **409 는 마지막 활성 관리자**다(D6) — H3 가 `detail` 분기를
 * 금지하므로 호출부는 **상태코드로** 가른다.
 */
export function requestMyWithdrawal(): Promise<Withdrawal> {
  return request("/me/withdrawal", { method: "POST" });
}

/**
 * 탈퇴를 취소한다. 계정은 **요청한 적 없는 상태로** 돌아간다(D5=A).
 *
 * **409 는 취소할 것이 없다는 뜻**이지 계정이 없다는 뜻이 아니다(404 를 안 쓰는
 * 이유가 그것이다). 다른 탭에서 이미 취소했을 때 여기로 온다.
 */
export function cancelMyWithdrawal(): Promise<Withdrawal> {
  return request("/me/withdrawal", { method: "DELETE" });
}

export function listProjects(): Promise<ProjectListResponse> {
  return request("/projects");
}

export function createProject(body: CreateProjectRequest): Promise<Project> {
  return request("/projects", { method: "POST", body: JSON.stringify(body) });
}

export function getProject(projectId: string): Promise<Project> {
  return request(`/projects/${projectId}`);
}

export type ObservabilityKpi = components["schemas"]["ObservabilityKpiResponse"];
export type ObservabilityKpiSite =
  components["schemas"]["ObservabilityKpiSitePayload"];

export function getObservabilityKpi(
  projectId: string,
): Promise<ObservabilityKpi> {
  return request(`/projects/${projectId}/observability/kpi`);
}

export function getProjectBrief(
  projectId: string,
): Promise<ProjectBriefGetResponse> {
  return request(`/projects/${projectId}/brief`);
}

export function putProjectBrief(
  projectId: string,
  body: PutProjectBriefRequest,
): Promise<ProjectBriefPutResponse> {
  return request(`/projects/${projectId}/brief`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function listProjectBriefVersions(
  projectId: string,
): Promise<ProjectBriefVersionListResponse> {
  return request(`/projects/${projectId}/brief/versions`);
}

export interface CanonicalMemory {
  id: string;
  memory_type: string;
  status: string;
  payload: Record<string, unknown>;
  version: number;
  // 아래는 GET 응답에 원래 실려 있던 _memory_payload 의 나머지 — 작품 기억
  // 탭(2026-10-06)이 이력·근거 수·출처 표시를 위해 읽기 시작했다.
  provenance: string;
  confidence: number;
  source_ref_ids: string[];
  analysis_job_id: string;
  source_candidate_id: string;
  promotion_mode: string;
  applied_threshold: number | null;
  scope: { scope_type: string; scope_id: string } | null;
  supersedes: string | null;
  // 정본 병합(2026-10-06, A안): 흡수된 항목이 병합 결과를 가리키는 앞링크.
  merged_into: string | null;
}

export function listCanonicalMemory(
  projectId: string,
): Promise<{ memory: CanonicalMemory[] }> {
  return request(`/projects/${projectId}/memory`);
}

export type StorylineEntry = components["schemas"]["StorylineEntry"];
export type StorylineLocation = components["schemas"]["StorylineLocation"];

export function getStoryline(projectId: string): Promise<components["schemas"]["StorylineResponse"]> {
  return request(`/projects/${encodeURIComponent(projectId)}/storyline`);
}

export function putStorylineResolutionPlan(
  projectId: string, memoryId: string, chapter: number | null,
): Promise<components["schemas"]["StorylineResolutionPlan"]> {
  return request(`/projects/${encodeURIComponent(projectId)}/storyline/${encodeURIComponent(memoryId)}/resolution-plan`, {
    method: "PUT",
    body: JSON.stringify({ planned_resolution_chapter: chapter }),
  });
}

// 정본 기억 수동 수정(2026-10-06 오너 결정 B안). append-only — 서버가 새
// canonical 버전을 발행하고 옛 버전은 superseded 로 보존한다. base_version 는
// 편집을 시작한 version(낡았으면 409), idempotency_key 는 재시도가 replay 가
// 되게 하는 값이다(brief PUT 과 같은 모양).
export interface PutCanonicalMemoryRequest {
  base_version: number;
  idempotency_key: string;
  payload: Record<string, string>;
}

export function putCanonicalMemory(
  projectId: string,
  memoryId: string,
  body: PutCanonicalMemoryRequest,
): Promise<{ memory: CanonicalMemory; idempotent_replay: boolean }> {
  return request(`/projects/${projectId}/memory/${memoryId}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

// 정본 기억 병합(2026-10-06, A안) — 갈라진 같은 인물 canonical 둘을 하나로.
// 결과는 생존 쪽의 다음 버전(사슬 승계), 흡수 항목은 merged_into 로 결과를
// 가리키며 SUPERSEDED 보존된다. payload 는 화면이 양쪽 관찰을 합쳐 다듬은 값.
export interface MergeCanonicalMemoryRequest {
  survivor_memory_id: string;
  absorbed_memory_id: string;
  base_survivor_version: number;
  base_absorbed_version: number;
  idempotency_key: string;
  payload: Record<string, string>;
}

export function mergeCanonicalMemory(
  projectId: string,
  body: MergeCanonicalMemoryRequest,
): Promise<{ memory: CanonicalMemory; idempotent_replay: boolean }> {
  return request(`/projects/${projectId}/memory/merge`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function listDrafts(projectId: string): Promise<DraftListResponse> {
  return request(`/projects/${projectId}/drafts`);
}

export function listChapters(projectId: string): Promise<ChapterListResponse> {
  return request(`/projects/${projectId}/chapters`);
}

export function createChapter(
  projectId: string,
  body: CreateChapterRequest,
): Promise<Chapter> {
  return request(`/projects/${projectId}/chapters`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function createDraft(
  projectId: string,
  body: CreateDraftRequest,
): Promise<Draft> {
  return request(`/projects/${projectId}/drafts`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function putChapterOrder(
  projectId: string,
  body: ChapterOrderPutRequest,
): Promise<ChapterOrderPutResponse> {
  return request(`/projects/${projectId}/chapter-order`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function putSceneOrder(
  projectId: string,
  chapterId: string,
  body: SceneOrderPutRequest,
): Promise<SceneOrderPutResponse> {
  return request(`/projects/${projectId}/chapters/${chapterId}/scene-order`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function archiveChapter(projectId: string, chapterId: string): Promise<Chapter> {
  return request(`/projects/${projectId}/chapters/${chapterId}/archive`, {
    method: "POST",
  });
}

export function purgeChapter(projectId: string, chapterId: string): Promise<void> {
  return request(`/projects/${projectId}/chapters/${chapterId}/purge`, {
    method: "POST",
  });
}

export function getDraft(projectId: string, draftId: string): Promise<Draft> {
  return request(`/projects/${projectId}/drafts/${draftId}`);
}

// 원고 삭제 2단계(2026-08-28) — 보관(soft)이 먼저다: 색인 제거(outbox)가
// 확정된 뒤에야 본체(purge)를 지운다. purge 는 active 생성 잡이 남아 있으면
// 409 로 거부된다(화면은 그대로 오류 문구로 보여 준다).
export function archiveDraft(projectId: string, draftId: string): Promise<Draft> {
  return request(`/projects/${projectId}/drafts/${draftId}`, { method: "DELETE" });
}

export function purgeDraft(projectId: string, draftId: string): Promise<void> {
  return request(`/projects/${projectId}/drafts/${draftId}/purge`, {
    method: "POST",
  });
}

// 프로젝트 삭제 2단계(2026-08-28) — 원고와 같은 모양. purge 는 영구 파기라
// 이름 확인 가드(설정 탭)가 앞선다. reason 은 파기 감사 원장 행에 남는다.
export function archiveProject(projectId: string): Promise<Project> {
  return request(`/projects/${projectId}`, { method: "DELETE" });
}

export function purgeProject(projectId: string, reason: string): Promise<void> {
  return request(`/projects/${projectId}/purge`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function listDraftVersions(
  projectId: string,
  draftId: string,
): Promise<DraftVersionListResponse> {
  return request(`/projects/${projectId}/drafts/${draftId}/versions`);
}

export function getDraftVersion(
  projectId: string,
  draftId: string,
  versionId: string,
): Promise<DraftVersionDetail> {
  return request(
    `/projects/${projectId}/drafts/${draftId}/versions/${versionId}`,
  );
}

export function saveDraft(
  projectId: string,
  draftId: string,
  body: SaveDraftRequest,
): Promise<SaveDraftResponse> {
  return request(`/projects/${projectId}/drafts/${draftId}/versions`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function finalizeDraft(
  projectId: string,
  draftId: string,
  body: SaveDraftRequest,
): Promise<FinalizeDraftResponse> {
  return request(`/projects/${projectId}/drafts/${draftId}/finalize`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function exportDraftVersion(
  projectId: string,
  draftId: string,
  versionId: string,
  format: "txt" | "markdown",
): Promise<DraftVersionExport> {
  return request(
    `/projects/${projectId}/drafts/${draftId}/versions/${versionId}/export?format=${format}`,
  );
}

export function exportProject(
  projectId: string,
  format: "txt" | "markdown",
  options: { manifest?: boolean; includeArchived?: boolean } = {},
): Promise<ProjectExport> {
  const query = new URLSearchParams({ format });
  if (options.manifest) {
    query.set("manifest", "true");
  }
  if (options.includeArchived) {
    query.set("include_archived", "true");
  }
  return request(`/projects/${projectId}/export?${query.toString()}`);
}

// --- 장면 메모 (Slice 1~2 API · Slice 3 화면) --------------------------------
// 목록 행은 **본문 전문을 싣지 않는다**(`body_preview`). 전문이
// 필요하면 단건 GET 을 부른다 — 상한이 12000자라 목록에 전문을 실으면 장면 수만큼
// 곱해진다. 화면이 목록에서 전문을 기대하게 만들지 말 것.
// payload 의 `truncated` 는 "더 보기"를 낼지 판단하는 신호이고, 목록 행이 그것을 읽는다
// (`SceneNoteSearch`) — 눌렀을 때 전문을 가져오는 것은 **단건 GET** 이지 목록이 아니다.
export type SceneNoteListItem = components["schemas"]["SceneNoteListItemPayload"];

/** `query` 는 서버가 적용한다(제목·본문 부분 일치, 대소문자 무시). */
export async function listSceneNotes(
  projectId: string,
  query?: string,
): Promise<SceneNoteListItem[]> {
  const search = new URLSearchParams();
  if (query !== undefined && query.trim() !== "") {
    search.set("query", query);
  }
  const suffix = search.toString() === "" ? "" : `?${search.toString()}`;
  const response = await request<components["schemas"]["SceneNoteListResponse"]>(
    `/projects/${encodeURIComponent(projectId)}/notes${suffix}`,
  );
  return response.notes;
}

/**
 * 한 장면의 현재 메모. **`body === null` 은 "메모 없음"이고 `""` 는 "빈 메모가
 * 저장됨"이다** — 저장 계약(SoT v1.8.11)이 그 둘을 구분하므로 화면도 구분한다.
 */
export type SceneNote = components["schemas"]["SceneNotePayload"];

export function getSceneNote(
  projectId: string,
  draftId: string,
): Promise<SceneNote> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/drafts/${encodeURIComponent(draftId)}/note`,
  );
}

/**
 * 명시적 저장 한 번(D4=A). `idempotency_key` 가 없는 것은 의도다 — 값을 통째로
 * 바꾸는 upsert 라 재전송해도 저장 결과가 같고, 재전송이 만드는 유일한 흔적인
 * 활동 행은 서버의 연타 창(5초)이 접는다. 화면은 요청 중 버튼을 비활성화해
 * 같은 실수를 앞단에서도 막는다.
 */
export function putSceneNote(
  projectId: string,
  draftId: string,
  body: string,
): Promise<SceneNote> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/drafts/${encodeURIComponent(draftId)}/note`,
    { method: "PUT", body: JSON.stringify({ body }) },
  );
}

// --- 유료 요청 (Phase 8) ------------------------------------------------------
// 8.0이 분류한 유료 동작 9개 중 화면에서 부르는 것은 5개다(generate·gate·
// revise-and-gate·accept·analysis extract). 그 다섯만 아래 옵션을 받는다.
//
// ★ 확인은 **사용자 응답에서만** 나온다(8.4 W4=A). 래퍼가 429를 보고 알아서 다시
// 보내거나 세션 플래그로 "이 사람은 확인했음"을 기억하면, 8.2b가 만든 중복 방어가
// 장식이 된다 — 사용자가 모르는 사이 사용량이 늘기 때문이다. 그래서 통로는 호출부가
// 명시적으로 넘기는 이 인자 하나뿐이고, 회귀가 자동 재전송이 없음을 잠근다.
export interface BillableRequestOptions {
  /** 사용자가 중복 확인 대화에서 "하나 더 만들기"를 누른 요청인가. */
  confirmDuplicate?: boolean;
}

function billableHeaders(options?: BillableRequestOptions): HeadersInit {
  // Q6=C: 값의 **내용**이 확인이다(서버가 빈 값을 확인으로 읽지 않는다).
  return options?.confirmDuplicate ? { "X-Confirm-Duplicate": "1" } : {};
}

export function generateWriting(
  projectId: string,
  body: WritingGenerateRequest,
  options?: BillableRequestOptions,
): Promise<WritingCandidate | WritingGenerationJobAccepted> {
  return request(`/projects/${projectId}/writing/generate`, {
    method: "POST",
    headers: billableHeaders(options),
    body: JSON.stringify(body),
  });
}

// 증분 3 (D6): the result pad polls this to learn when a background
// generation finishes (or fails), then re-reads the scratch list to surface the
// result. Read-only status; 404 covers both unknown job and wrong project.
export function getGenerationJob(
  projectId: string,
  jobId: string,
): Promise<WritingGenerationJob> {
  return request(
    `/projects/${projectId}/writing/generation-jobs/${encodeURIComponent(jobId)}`,
  );
}

// 오너 2026-12-02: 장면을 열 때 이어쓰기 화면이 알아야 하는 서버 상태 — 대기·실행
// 중인 생성 job(재진입해도 "생성 중"이 보이게)과 같은 장에 다음 장면이 이미 있는지.
export type WritingDraftState = components["schemas"]["WritingDraftStatePayload"];

export function getWritingDraftState(
  projectId: string,
  draftId: string,
): Promise<WritingDraftState> {
  return request(
    `/projects/${projectId}/writing/draft-state?draft_id=${encodeURIComponent(draftId)}`,
  );
}

// 다음 장면 자동 생성(오너 2026-12-02): 워커가 연 장면의 서버 보관 초안. version 이
// 있는 장면이거나 초안이 없으면 body 가 null 이다.
export type SceneDraft = components["schemas"]["SceneDraftPayload"];

export function getSceneDraft(
  projectId: string,
  draftId: string,
): Promise<SceneDraft> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/drafts/${encodeURIComponent(draftId)}/scene-draft`,
  );
}

// 재시도 슬라이스 (D4=A): reset a FAILED generation job to PENDING so the worker
// re-claims and re-runs it. Returns the reset job (status pending). 409 if the
// job is not failed, 404 if unknown/wrong project.
export function retryGenerationJob(
  projectId: string,
  jobId: string,
): Promise<WritingGenerationJob> {
  return request(
    `/projects/${projectId}/writing/generation-jobs/${encodeURIComponent(jobId)}/retry`,
    { method: "POST" },
  );
}

export function gateWriting(
  projectId: string,
  body: WritingGateRequest,
  options?: BillableRequestOptions,
): Promise<WritingGate> {
  return request(`/projects/${projectId}/writing/gate`, {
    method: "POST",
    headers: billableHeaders(options),
    body: JSON.stringify(body),
  });
}

export type WritingReviseGateOutcome =
  | {
      partial: false;
      status: 200;
      data: WritingReviseGateResponse;
      retryable: false;
    }
  | {
      partial: true;
      status: number;
      data: WritingReviseGatePartial;
      retryable: boolean;
    };

export async function reviseAndGateWriting(
  projectId: string,
  body: WritingReviseRequest,
  options?: BillableRequestOptions,
): Promise<WritingReviseGateOutcome> {
  const response = await fetchApi(
    `/projects/${projectId}/writing/revise-and-gate`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...billableHeaders(options) },
      body: JSON.stringify(body),
    },
  );
  const data = (await response.json()) as
    | WritingReviseGateResponse
    | WritingReviseGatePartial
    | components["schemas"]["ErrorDetailResponse"];
  if (response.ok) {
    return {
      partial: false,
      status: 200,
      data: data as WritingReviseGateResponse,
      retryable: false,
    };
  }
  if ("candidate" in data) {
    return {
      partial: true,
      status: response.status,
      data,
      retryable: response.status >= 500,
    };
  }
  throw new ApiError(response.status, data.detail, readRetryAfter(response));
}

// ★ 화면에는 채택 버튼이 없다(오너 2026-09-08) — 이 함수는 **완전 자동화가 쓸 통로**로
// 일부러 남겨 둔 것이지 잊힌 죽은 코드가 아니다. "호출자가 없다"는 이유로 지우지 말 것.
// 사람이 쓰는 길은 복사 → 편집기 붙여넣기 → 저장이고, 되살릴 트리거는 HANDOFF 유예 절에 있다.
//
// A normalized accept outcome. The endpoint's load-bearing behaviour is that a
// version can be saved even on a 502 (Analysis job failed after the save): a
// `502 + accepted=true + saved` is a successful write, not a plain error, and
// must never discard the saved version. `acceptWriting` folds the 200 success,
// the 200 non-pass, and the 502 partial into one discriminated result; only a
// true error (400/404/409/422, or a 502 without `saved`) throws ApiError.
export type WritingAcceptOutcome =
  | { accepted: true; savedVersionId: string; analysisFailed: boolean }
  | { accepted: false; gate: WritingGate | null };

export async function acceptWriting(
  projectId: string,
  body: WritingAcceptRequest,
  options?: BillableRequestOptions,
): Promise<WritingAcceptOutcome> {
  const response = await fetchApi(`/projects/${projectId}/writing/accept`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...billableHeaders(options) },
    body: JSON.stringify(body),
  });
  if (response.ok) {
    const data = (await response.json()) as WritingAcceptResponse;
    if (data.accepted && data.saved !== null) {
      return {
        accepted: true,
        savedVersionId: data.saved.draft_version_id,
        analysisFailed: false,
      };
    }
    return { accepted: false, gate: data.gate };
  }
  if (response.status === 502) {
    const partial = (await response.json()) as Partial<WritingAcceptAnalysisPartial> & {
      detail?: unknown;
    };
    if (partial.accepted === true && partial.saved != null) {
      return {
        accepted: true,
        savedVersionId: partial.saved.draft_version_id,
        analysisFailed: true,
      };
    }
    throw new ApiError(
      502,
      typeof partial.detail === "string"
        ? partial.detail
        : JSON.stringify(partial.detail ?? partial),
    );
  }
  throw new ApiError(
    response.status,
    await readDetail(response),
    readRetryAfter(response),
  );
}

// --- Unaccepted candidate recovery (brief D0=B/D1=B/D2=A) ------------------
// The scratch list/discard endpoints return `dict[str, object]` (no
// response_model), so the generated schema carries no shape for them — the
// payloads are hand-declared here, mirroring `_writing_scratch_payload` in
// main.py. This is the pre-dogfood safety net: a generated candidate is
// persisted to `writing_drafts_scratch` so a refresh before accept doesn't lose
// it. Cleared on a saved accept; the draft keeps a bounded newest-first history.

/** One recoverable unaccepted candidate (newest-first in the list). */
export interface ScratchCandidate {
  id: string;
  draft_id: string;
  request_id: string;
  task_type: string;
  output_type: string;
  instruction: string;
  candidate_text: string;
  intent: string | null;
  next_unit: { title: string; goal: string | null } | null;
  /** Version the candidate was generated against (async-pad D7); null for
   * records written before the field existed. */
  version_id: string | null;
  /** 현재 글 수정(task_type=revise_text, 2026-12-02): 고친 원문과 저장본 안의 시작
   * 위치 — 패드에서 "본문에 적용"할 구간. 이어쓰기 항목·옛 기록은 null(또는 없음). */
  target_text?: string | null;
  target_start?: number | null;
  created_at: string;
}

export interface ScratchListResponse {
  project_id: string;
  draft_id: string;
  items: ScratchCandidate[];
}

export function listWritingScratch(
  projectId: string,
  draftId: string,
): Promise<ScratchListResponse> {
  return request(
    `/projects/${projectId}/writing/scratch?draft_id=${encodeURIComponent(draftId)}`,
  );
}

export interface ScratchItemDiscardResponse {
  project_id: string;
  scratch_id: string;
  deleted: boolean;
}

// Per-item [버리기] (2026-08-26): retire exactly one scratch entry; siblings
// survive. Unknown id or another project's id → 404 (project-scoped like the
// job endpoints); the UI treats failure as "restore the optimistic removal".
export function discardWritingScratchItem(
  projectId: string,
  scratchId: string,
): Promise<ScratchItemDiscardResponse> {
  return request(
    `/projects/${projectId}/writing/scratch/${encodeURIComponent(scratchId)}`,
    { method: "DELETE" },
  );
}

// K-4 (프론트 글자수 표시·경고): R-a 유도 예산을 기존 short/medium/long 키로
// 받아 카운터의 경고 기준으로 쓴다 — 고정 상수(8192)가 아니라 배포·출력 프리셋을 따라간다.
export function getWritingContextBudget(
  projectId: string,
): Promise<WritingContextBudget> {
  return request(`/projects/${projectId}/writing/budget`);
}

export function discardWritingScratch(
  projectId: string,
  draftId: string,
): Promise<{ project_id: string; draft_id: string; deleted: number }> {
  return request(
    `/projects/${projectId}/writing/scratch?draft_id=${encodeURIComponent(draftId)}`,
    { method: "DELETE" },
  );
}

// --- Review Inbox (Phase 6 B) ---------------------------------------------
// The review-inbox / gate-finding read endpoints return `dict[str, object]`, so
// the generated schema has no response body for them (SoT: the remaining
// untyped endpoints are hand-declared in their consuming UI slice, as the very
// first Product-shell slice did before the spine got `response_model`). These
// shapes mirror `_review_inbox_payload` / `_gate_finding_payload` in main.py.
// The frontend never recomputes eligibility: it renders each `actions` entry's
// button `disabled` from `eligible` and branches only on `action` — `reason` is
// human display text, never pattern-matched (affordance contract v1.6.67).

/** One review action's availability. `reason` is display text only. */
export interface ReviewAffordance {
  action: string;
  eligible: boolean;
  reason: string | null;
}

/**
 * Identity-group metadata on a candidate row (Slice 3, `null` when ungrouped).
 * Every member of one group carries the same object, so the UI groups rows by
 * `group_id` rather than expecting the server to nest them.
 *
 * `group_revision` is the one field here that is not display-only: the group
 * approve endpoint requires it as `expected_revision` (D1=A), and this payload
 * is its only source — the 409 carries the current revision in `detail`, and
 * H3 forbids branching on that string.
 */
export interface ReviewIdentityGroup {
  group_id: string;
  group_size: number;
  group_status: string;
  group_revision: number;
  group_member_ids: string[];
  identity_rationale_summary: string | null;
}

/** A review-inbox candidate row (list) — detail adds source_refs/conflicts. */
export interface ReviewInboxItem {
  candidate_id: string;
  job_id: string;
  candidate_type: string;
  status: string;
  confidence: number;
  provenance: string;
  conflict_count: number;
  payload: Record<string, unknown>;
  actions: ReviewAffordance[];
  // Optional on the type because the fixtures that predate Slice 3 omit it;
  // the server always sends the key (null for ungrouped).
  identity_group?: ReviewIdentityGroup | null;
}

/** A resolved (or missing) source_ref pointer for a candidate's evidence quote. */
export interface ReviewSourcePointer {
  source_ref_id: string;
  status: "resolved" | "missing";
  snapshot_id?: string;
  block_id?: string;
  start_offset?: number;
  end_offset?: number;
  quote?: string;
  content_hash?: string;
}

export interface ReviewFieldDiff {
  field: string;
  before: unknown;
  after: unknown;
}

/** A conflict attached to a candidate. `actions` carries the merge/split affordances the
 * detail view submits via `reconcileConflict` — the "read-only, no merge/split yet" state
 * this comment used to describe ended when those actions landed. */
export interface ReviewConflict {
  entry_id: string;
  action: string;
  rationale: string;
  matched_memory: { id: string; payload: Record<string, unknown> } | null;
  diff: ReviewFieldDiff[];
  actions: ReviewAffordance[];
}

export interface ReviewInboxDetailItem extends ReviewInboxItem {
  source_refs: ReviewSourcePointer[];
  conflicts: ReviewConflict[];
}

export interface GateFinding {
  id: string;
  origin: string;
  status: string;
  check: string;
  detail: string;
  query: string;
  purpose: string;
  needs: string[];
  pointer_ids: string[];
  actions: ReviewAffordance[];
}

export interface ReviewInboxListResponse {
  project_id: string;
  items: ReviewInboxItem[];
  /** 다음 페이지 커서. 마지막 페이지면 null(SoT v1.9.9). 전체 항목 수는
   * 싣지 않는다(v1.9.10 창 스캔) — 개수는 `getReviewInboxSummary`. */
  next_cursor: string | null;
  gate_findings: GateFinding[];
}

/** 서버 기본 페이지 크기와 상한(`review_inbox.py` REVIEW_INBOX_PAGE_*). */
export const REVIEW_INBOX_PAGE_SIZE = 50;
export const REVIEW_INBOX_PAGE_MAX = 200;

export function listReviewInbox(
  projectId: string,
  page: { limit?: number; after?: string } = {},
): Promise<ReviewInboxListResponse> {
  const params = new URLSearchParams();
  if (page.limit !== undefined) params.set("limit", String(page.limit));
  if (page.after !== undefined) params.set("after", page.after);
  const query = params.toString();
  return request(
    `/projects/${projectId}/analysis/review-inbox${query ? `?${query}` : ""}`,
  );
}

export interface ReviewInboxSummary {
  project_id: string;
  candidate_count: number;
  gate_finding_count: number;
}

/** 검토할 것의 수만 — 개요가 검토함 전체를 내려받지 않게(SoT v1.9.9). */
export function getReviewInboxSummary(
  projectId: string,
): Promise<ReviewInboxSummary> {
  return request(`/projects/${projectId}/analysis/review-inbox/summary`);
}

export function getReviewInboxItem(
  projectId: string,
  candidateId: string,
): Promise<ReviewInboxDetailItem> {
  return request(
    `/projects/${projectId}/analysis/review-inbox/${candidateId}`,
  );
}

export function confirmCandidate(
  projectId: string,
  candidateId: string,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/candidates/${candidateId}/confirm`,
    { method: "POST" },
  );
}

export function rejectCandidate(
  projectId: string,
  candidateId: string,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/candidates/${candidateId}/reject`,
    { method: "POST" },
  );
}

// Edit re-versions the candidate with the edited payload (server re-validates
// against the candidate_type schema → 400 on invalid, 409 on non-needs_review).
// The payload fields are the taxonomy's exact key set of non-empty strings
// (character=name/observation, event=event, open_question=question). The UI
// navigates away on success, so the response body is unused (void).
export function editCandidate(
  projectId: string,
  candidateId: string,
  payload: Record<string, string>,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/candidates/${candidateId}/edit`,
    { method: "POST", body: JSON.stringify({ payload }) },
  );
}

// Reconcile a character conflict — `action` is the affordance literal
// ("merge" | "split"). Eligibility is already declared on the conflict's
// `actions`; the write endpoint remains the authority.
export function reconcileConflict(
  projectId: string,
  entryId: string,
  action: string,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/review-queue/${entryId}/reconcile`,
    { method: "POST", body: JSON.stringify({ action }) },
  );
}

// --- Identity group actions (Slice 4 reject · Slice 5 approve) -------------

/** Group reject is state-derived — no request body, and replays are idempotent. */
export interface IdentityGroupRejectResult {
  group_id: string;
  rejected: string[];
  skipped: string[];
  idempotent_replay: boolean;
}

/**
 * One member's outcome in a group approval pass. `status` is the server's
 * literal (`applied` | `conflict` | `failed` | `skipped` | `pending`) — the UI
 * renders it, never recomputes it. `pending` members did not run in this pass
 * (the first judge failure ends the pass, D4=A), so the group needs another
 * approve click; that is why a partial pass must not read as done.
 */
export interface IdentityGroupApproveStep {
  candidate_id: string;
  status: string;
  action: string | null;
  memory_id: string | null;
  version: number | null;
  error: string | null;
}

/**
 * A group approval runs as a background job (2026-12-04 brief D1~D4=A): the
 * POST answers 202 with this state, and the worker fills it in. `status` is
 * `null` for a group that was never submitted, `queued`/`running` while the
 * worker owns it and `done` at the end. `error` is a pass that could not run at
 * all (`revision_mismatch`, `not_found`, …); a member whose AI judgement failed
 * is a `failed` step instead, exactly as in the synchronous era.
 */
export interface IdentityGroupApprovalState {
  group_id: string;
  status: "queued" | "running" | "done" | null;
  error: string | null;
  error_detail: string | null;
  expected_revision: number | null;
  canonical_memory_id: string | null;
  steps: IdentityGroupApproveStep[];
  idempotent_replay: boolean | null;
  queued_at: string | null;
  finished_at: string | null;
}

export function correctIdentityGroupName(projectId: string, groupId: string, expectedRevision: number, name: string): Promise<{ group_id: string; group_revision: number; corrected_ids: string[]; merged_group_id: string | null }> {
  return request(`/projects/${projectId}/analysis/review-inbox/groups/${groupId}/correct-name`, {
    method: "POST", body: JSON.stringify({ expected_revision: expectedRevision, name }),
  });
}

/** 동명이인 태그(2026-12-06 브리프 D2=C1). 검토 대기 새 버전을 만들고 이름+태그로
 * 다시 묶는다 — 승인하지 않는다. 빈 문자열은 태그를 지운다. */
export function tagCandidateHomonym(projectId: string, candidateId: string, homonymTag: string): Promise<{ original_candidate_id: string; candidate_id: string; group_id: string | null; idempotent_replay: boolean }> {
  return request(`/projects/${projectId}/analysis/candidates/${candidateId}/homonym-tag`, {
    method: "POST", body: JSON.stringify({ homonym_tag: homonymTag }),
  });
}

export function rejectIdentityGroup(
  projectId: string,
  groupId: string,
): Promise<IdentityGroupRejectResult> {
  return request(
    `/projects/${projectId}/analysis/review-inbox/groups/${groupId}/reject`,
    { method: "POST" },
  );
}

// `expectedRevision` doubles as the idempotency key (D1=A): resending the same
// revision resumes the stored pass instead of redoing applied members, and a
// stale revision is a 409 telling the client to re-read the inbox.
export function approveIdentityGroup(
  projectId: string,
  groupId: string,
  expectedRevision: number,
): Promise<IdentityGroupApprovalState> {
  return request(
    `/projects/${projectId}/analysis/review-inbox/groups/${groupId}/approve`,
    {
      method: "POST",
      body: JSON.stringify({ expected_revision: expectedRevision }),
    },
  );
}

export function getIdentityGroupApproval(
  projectId: string,
  groupId: string,
): Promise<IdentityGroupApprovalState> {
  return request(
    `/projects/${projectId}/analysis/review-inbox/groups/${groupId}/approval`,
  );
}

export function resolveGateFinding(
  projectId: string,
  findingId: string,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/gate-findings/${findingId}/resolve`,
    { method: "POST" },
  );
}

export function dismissGateFinding(
  projectId: string,
  findingId: string,
): Promise<void> {
  return request(
    `/projects/${projectId}/analysis/gate-findings/${findingId}/dismiss`,
    { method: "POST" },
  );
}

// --- 요청 quota (Phase 8 Slice 8.4) ------------------------------------------

export type MyQuota = components["schemas"]["MyQuotaResponse"];

/**
 * 회원 자기 사용량. 서버가 통합 잔여 `min(일, 주)`를 이미 계산해 준다 —
 * 화면이 다시 세면 "3회 남음" 직후 402가 나는, 버그가 아니라 불신으로 보이는
 * 상태가 된다(8.4 W5=B).
 */
export function getMyQuota(): Promise<MyQuota> {
  return request("/me/quota");
}

export type QuotaRefusalKind = "locked" | "exhausted" | "suspended";

export interface QuotaRefusal {
  kind: QuotaRefusalKind;
  message: string;
  /** 확인 대화를 띄울 수 있는 사건인가(= 429 하나뿐). */
  confirmable: boolean;
  retryAfterSeconds: number | null;
}

/**
 * quota 거절 셋을 화면 언어로 옮긴다 (8.4 W2=A).
 *
 * **`status`로만 가른다.** H3 계약이 `detail`을 사람용으로 규정하므로 문자열 분기는
 * 계약 위반이고, 서버가 문구를 다듬는 순간 조용히 오작동한다. Q5=B가 코드를 셋으로
 * 나눈 이유가 정확히 여기다 — 화면이 해야 하는 **행동이 셋**이다.
 *
 * quota 사건이 아니면 `null`을 돌려준다. 호출부는 그때 기존 서술로 넘어간다.
 */
export function describeQuotaError(
  err: unknown,
  quota?: MyQuota | null,
): QuotaRefusal | null {
  if (!(err instanceof ApiError)) {
    return null;
  }
  if (err.status === 403 && quota?.status === "suspended") {
    // 403은 소유권 거절과 코드가 겹친다(Q5=B가 알고 받은 대가이며, 겹침을 푸는
    // 유일한 정직한 재료는 `detail` 문자열인데 H3가 그것을 금지한다). 그래서
    // 정지 판정의 정본은 상태코드가 아니라 **`GET /me/quota`의 `status`** 다 —
    // 그 값을 들고 있을 때만 정지로 말하고, 아니면 소유권 거절로 남겨 둔다.
    return {
      kind: "suspended",
      message: "계정이 정지되어 있습니다. 관리자에게 문의하세요.",
      confirmable: false,
      retryAfterSeconds: null,
    };
  }
  if (err.status === 429) {
    return {
      kind: "locked",
      message: "방금 같은 요청을 보냈습니다.",
      confirmable: true,
      retryAfterSeconds: err.retryAfterSeconds,
    };
  }
  if (err.status === 402) {
    return {
      kind: "exhausted",
      message: "이번 사용 한도를 모두 썼습니다. 창이 초기화되면 다시 쓸 수 있습니다.",
      confirmable: false,
      retryAfterSeconds: err.retryAfterSeconds,
    };
  }
  return null;
}

export function describeApiError(err: unknown): string {
  if (err instanceof ApiError) {
    return `${err.status}: ${err.detail}`;
  }
  return err instanceof Error ? err.message : String(err);
}

// Human-facing guidance for the writing loop's known failure signatures. A real
// 12B occasionally emits a report/revision the strict parser rejects; the
// backend already retries, so for these the actionable answer is "generate
// again". `retryable` drives whether the panel offers a retry affordance.
export function describeWritingError(err: unknown): {
  message: string;
  retryable: boolean;
} {
  if (err instanceof ApiError) {
    const d = err.detail;
    if (d.includes("invalid_candidate_report") || d.includes("report field")) {
      return {
        message: "AI가 근거 보고서를 형식에 맞게 만들지 못했습니다. 다시 생성해 주세요.",
        retryable: true,
      };
    }
    if (d.includes("invalid_writing_revision")) {
      return {
        message: "AI가 후보를 형식에 맞게 수정하지 못했습니다. 다시 생성하거나 지시를 바꿔 주세요.",
        retryable: true,
      };
    }
    if (d.includes("invalid_gate_result")) {
      return {
        message: "Gate 평가 결과를 해석하지 못했습니다. 다시 생성해 주세요.",
        retryable: true,
      };
    }
    if (err.status === 503) {
      return {
        message: "AI 서비스가 아직 준비되지 않았습니다. 잠시 후 다시 시도해 주세요.",
        retryable: true,
      };
    }
    if (err.status === 504) {
      return {
        message: "AI 응답이 제한 시간 안에 오지 않았습니다. 다시 생성해 주세요.",
        retryable: true,
      };
    }
    if (err.status >= 500) {
      return {
        message: "AI 생성 중 오류가 발생했습니다. 다시 생성해 주세요.",
        retryable: true,
      };
    }
    return { message: `${err.status}: ${err.detail}`, retryable: false };
  }
  return {
    message: err instanceof Error ? err.message : String(err),
    retryable: true,
  };
}

// Analysis trigger (review candidates). The jobs create/run endpoints are
// untyped (dict responses), so these shapes are hand-declared (v1.6.94 precedent
// for review reads). Running a job extracts needs_review candidates for the
// snapshot; they then surface in the Review Inbox.
interface AnalysisJobRef {
  id: string;
  status: string;
  failure_reason?: string | null;
  failure_detail?: string | null;
}

// 분석 실행 비동기 잡(2026-12-04 브리프 D4=A). `/run` 은 202 로 접수만 하고, 이 조회가
// 워커의 진행을 알린다. `status` 는 실행 요청의 큐 상태이고 `done` 은 정체성 판정까지
// 끝난 뒤다. `null` 은 접수된 적 없음. 실행 자체가 돌지 못한 사유는 `error`, 분석이
// 돌다 실패한 것은 `job.failure_reason` 이 말한다.
export interface AnalysisRunState {
  job_id: string;
  status: "queued" | "running" | "done" | null;
  error: string | null;
  error_detail: string | null;
  job: AnalysisJobRef;
  candidate_count: number | null;
  queued_at: string | null;
  finished_at: string | null;
}

export function getAnalysisRun(
  projectId: string,
  jobId: string,
): Promise<AnalysisRunState> {
  return request(`/projects/${projectId}/analysis/jobs/${jobId}/run`);
}

// Analysis anchors candidates to source_refs; without a catalog the extraction
// 400s "source_ref catalog is required". A saved snapshot has none until spans
// are cited, so the test-bed trigger catalogs every block (full-block span; the
// server derives quote/hash from the offsets).
//
// Coverage-based + idempotent so a partial failure self-heals: we create a
// full-span ref only for blocks not already covered (matched by exact offsets).
// A previous run that died after k of N creates leaves k refs; the retry sees
// them, skips those blocks, and creates only the missing ones — instead of the
// old "any refs exist → skip", which would leave the catalog permanently
// incomplete and run extraction against missing anchors. A mid-loop failure
// still throws (the caller surfaces it and can retry to completion); we never
// run the job against a partial catalog.
async function ensureSourceRefCatalog(
  projectId: string,
  draftId: string,
  versionId: string,
  snapshotId: string,
): Promise<number> {
  const existing = await request<{
    source_refs: { start_offset: number; end_offset: number }[];
  }>(`/projects/${projectId}/snapshots/${snapshotId}/source-refs`);
  const covered = new Set(
    existing.source_refs.map((ref) => `${ref.start_offset}:${ref.end_offset}`),
  );
  const detail = await getDraftVersion(projectId, draftId, versionId);
  let created = 0;
  for (const block of detail.blocks) {
    if (block.end_offset <= block.start_offset) continue;
    if (covered.has(`${block.start_offset}:${block.end_offset}`)) continue;
    await request(`/projects/${projectId}/snapshots/${snapshotId}/source-refs`, {
      method: "POST",
      body: JSON.stringify({
        start_offset: block.start_offset,
        end_offset: block.end_offset,
      }),
    });
    created += 1;
  }
  if (existing.source_refs.length + created === 0) {
    // No anchorable spans at all → extraction would 400. Surface a clear signal
    // instead of running into an opaque backend error.
    throw new ApiError(
      422,
      "분석할 본문 블록이 없습니다. 원고에 내용을 채운 뒤 다시 시도하세요.",
    );
  }
  return created;
}

export async function analyzeVersion(
  projectId: string,
  draftId: string,
  versionId: string,
  snapshotId: string,
  options?: BillableRequestOptions,
  reanalysisKey?: string,
): Promise<
  | { reanalysisRequired: true }
  | { reanalysisRequired: false; jobId: string; run: AnalysisRunState; sourceRefsCreated: number }
> {
  const sourceRefsCreated = await ensureSourceRefCatalog(
    projectId,
    draftId,
    versionId,
    snapshotId,
  );
  const created = await request<{ job: AnalysisJobRef }>(
    `/projects/${projectId}/analysis/jobs`,
    {
      method: "POST",
      body: JSON.stringify({
        snapshot_id: snapshotId,
        // First analysis shares accept's snapshot key. An explicit, confirmed
        // reanalysis uses its own stable key so a succeeded job stays immutable.
        idempotency_key: reanalysisKey ?? `analyze:${snapshotId}`,
      }),
    },
  );
  let job = created.job;
  if (job.status === "succeeded" && reanalysisKey === undefined) {
    return { reanalysisRequired: true };
  }
  if (job.status === "failed") {
    job = await request<AnalysisJobRef>(
      `/projects/${projectId}/analysis/jobs/${job.id}/retry`,
      { method: "POST" },
    );
    if (job.status !== "pending") {
      throw new ApiError(409, `분석 재시도 준비에 실패했습니다 (상태: ${job.status}).`);
    }
  }
  // 유료 동작은 이 `/run` 하나다 — job 생성과 재시도 준비는 provider 를 부르지
  // 않으므로 무료다(8.0 B4). 2026-12-04부터 접수(202)만 한다 — 결과는 호출부가
  // `getAnalysisRun` 으로 기다린다(프록시 100초 상한을 넘던 동기 실행의 처방).
  const run = await request<AnalysisRunState>(
    `/projects/${projectId}/analysis/jobs/${created.job.id}/run`,
    { method: "POST", headers: billableHeaders(options) },
  );
  return {
    reanalysisRequired: false,
    jobId: created.job.id,
    run,
    sourceRefsCreated,
  };
}
