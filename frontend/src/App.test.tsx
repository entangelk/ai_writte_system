import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";
import { acceptWriting, reviseAndGateWriting } from "./api/client";
import { AuthGate } from "./auth/AuthGate";

function response(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: "",
    json: async () => body,
  };
}

/**
 * 랜딩(루트의 익명 얼굴, 2026-09-12)이 로그인 폼 앞에 생겼다 — 루트에서 시작해
 * 로그인 폼을 세우는 셀은 문을 지나 들어온다. 딥링크 셀은 이 문이 없다.
 */
async function enterFromLanding() {
  await userEvent.click(
    await screen.findByRole("button", { name: "로그인" }),
  );
}

function mockFetch(...responses: Array<{ body: unknown; status?: number }>) {
  const fetchMock = vi.fn();
  for (const next of responses) {
    fetchMock.mockResolvedValueOnce(response(next.body, next.status));
  }
  // The draft editor's unaccepted-candidate recovery banner (ScratchRecovery)
  // fetches its own list on mount. That call is orthogonal to the routing these
  // tests pin, so it is served an empty list *outside* the recorded mock —
  // otherwise the expected request sequences below would gain a stray entry.
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    if (typeof url === "string" && url.includes("/writing/scratch")) {
      return Promise.resolve(
        response({ project_id: "p1", draft_id: "d1", items: [] }),
      );
    }
    // K-4: WritingPanel 마운트 시 /writing/budget GET 이 발생 — 기록된 시퀀스를 건드리지
    // 않게 자동 응답한다(scratch 가로채기와 같은 패턴).
    if (typeof url === "string" && url.includes("/writing/budget")) {
      return Promise.resolve(
        response({
          project_id: "p1",
          context_budget_tokens: { short: 8192, medium: 8192, long: 8192 },
        }),
      );
    }
    // 2026-12-02: 장면 진입 시 이어쓰기 상태와 version 없는 장면의 서버 초안을 읽는다 —
    // 라우팅과 직교라 같은 식으로 기록 밖에서 답한다.
    if (typeof url === "string" && url.includes("/writing/draft-state")) {
      return Promise.resolve(
        response({ draft_id: "d1", active_jobs: [], next_scene_exists: false }),
      );
    }
    if (typeof url === "string" && url.endsWith("/scene-draft")) {
      return Promise.resolve(response({ draft_id: "d1", body: null, created_at: null }));
    }
    return fetchMock(url, init);
  });
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("App routes", () => {
  it("shows the landing face to an anonymous visitor at the root route", async () => {
    // 랜딩(브리프 landing-page-scope D1=ⓒ, 2026-09-12): 주소를 치면 소개와
    // 정직한 한계가 먼저 나오고, 로그인 폼은 그 아래 문이다.
    // under-strict: 루트가 곧바로 로그인 폼이면(랜딩 얼굴 없음) 첫 단정이
    // 실패한다. over-strict: 랜딩의 버튼이 폼으로 못 넘어가면 둘째·셋째
    // 단정이 실패한다 — 소개가 도달 불가인 것도 과잉이다.
    mockFetch({ status: 401, body: { detail: "not authenticated" } });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", { name: "쓴 것을 기억하는 집필 작업실" }),
    ).toBeInTheDocument();
    // D1=ⓒ — 세 가지 정직한 한계가 가입 절차 앞에 있다.
    expect(screen.getByText("시작하기 전에")).toBeInTheDocument();
    expect(screen.getByText(/가입은 승인제입니다/)).toBeInTheDocument();
    expect(screen.getByText(/원고가 외부로 전송됩니다/)).toBeInTheDocument();
    expect(screen.getByText(/개인 프로젝트입니다/)).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "개인정보처리방침 제4조" }),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "로그인" }));
    expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
  });

  it("takes the landing signup button to the consent-gated form", async () => {
    mockFetch({ status: 401, body: { detail: "not authenticated" } });

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByRole("heading", { name: "쓴 것을 기억하는 집필 작업실" });
    await userEvent.click(screen.getByRole("button", { name: "새 계정 요청" }));
    // 도착지는 동의 게이트가 있는 가입 폼이다 — 랜딩이 그 길을 우회하지 않는다.
    expect(await screen.findByRole("checkbox")).toBeInTheDocument();
  });

  it("keeps deep links off the landing face", async () => {
    // 목적지가 이미 주소에 있는 사람은 문구를 건너뛴다 — 랜딩은 루트의 얼굴이지
    // 모든 익명 경로의 얼굴이 아니다(로그인 뒤 원래 화면으로 돌려보내는 딥링크
    // 계약, P5=ⓐ 와 같은 축). over-strict: 랜딩이 딥링크를 잡아먹으면 실패한다.
    mockFetch({ status: 401, body: { detail: "not authenticated" } });

    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "쓴 것을 기억하는 집필 작업실" }),
    ).toBeNull();
  });

  it("renders the project index at the root route", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { projects: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "프로젝트" })).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls).toHaveLength(2));
    for (const [, init] of fetchMock.mock.calls) {
      expect(init.credentials).toBe("same-origin");
    }
  });

  it("renders a directly addressed project workspace", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { id: "p1", name: "겨울 이야기", archived: false } },
      { body: { chapters: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", { name: "겨울 이야기" }),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/api/auth/me",
      "/api/projects/p1",
      "/api/projects/p1/chapters",
    ]);
  });

  it("renders a directly addressed draft editor", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { id: "p1", name: "겨울 이야기", archived: false } },
      {
        body: {
          id: "d1",
          project_id: "p1",
          title: "첫 장면",
          archived: false,
        },
      },
      { body: { versions: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/projects/p1/drafts/d1"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "첫 장면" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/api/auth/me",
      "/api/projects/p1",
      "/api/projects/p1/drafts/d1",
      "/api/projects/p1/drafts/d1/versions",
    ]);
  });

  it("keeps the scene-notes screen behind the session gate (메모 Slice 3)", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { notes: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/projects/p1/notes"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "메모" })).toBeInTheDocument();
    // 세션 확인이 먼저다 — 목록 요청이 `/auth/me` 앞에 나가면 route 가 AuthGate
    // 밖에 있다는 뜻이고, 그때 401 은 로그인 화면이 아니라 오류 문구로 보인다.
    await waitFor(() => {
      expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
        "/api/auth/me",
        "/api/projects/p1/notes",
      ]);
    });
  });

  it("keeps an unknown route inside the product shell", async () => {
    mockFetch({ body: { id: "u1", username: "alice", is_admin: false } });

    render(
      <MemoryRouter initialEntries={["/missing"]}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", { name: "이 작업 공간은 없습니다." }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "프로젝트로 돌아가기" })).toHaveAttribute(
      "href",
      "/",
    );
  });

  it("renders no protected route before the session check completes", () => {
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => undefined)));

    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <App />
      </MemoryRouter>,
    );

    expect(screen.getByText("세션을 확인하는 중…")).toBeInTheDocument();
    expect(screen.queryByText("로그인")).not.toBeInTheDocument();
    expect(screen.queryByText("불러오는 중…")).not.toBeInTheDocument();
  });

  it("keeps the addressed route while logging in and returns there after success", async () => {
    const fetchMock = mockFetch(
      { status: 401, body: { detail: "not authenticated" } },
      {
        body: {
          user: { id: "u1", username: "alice", is_admin: false },
        },
      },
      { body: { id: "p1", name: "겨울 이야기", archived: false } },
      { body: { chapters: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByLabelText("아이디");
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(["/api/auth/me"]);

    await userEvent.type(screen.getByLabelText("아이디"), "alice");
    await userEvent.type(screen.getByLabelText("비밀번호"), "pw123");
    await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

    expect(
      await screen.findByRole("heading", { name: "겨울 이야기" }),
    ).toBeInTheDocument();
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/api/auth/me",
      "/api/auth/login",
      "/api/projects/p1",
      "/api/projects/p1/chapters",
    ]);
    expect(fetchMock.mock.calls[1][1]).toMatchObject({
      method: "POST",
      credentials: "same-origin",
    });
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
      username: "alice",
      password: "pw123",
    });
  });

  it("sends an administrator to the console when they log in at the root", async () => {
    // 9.2 P5=ⓐ. 관리자에게 첫 화면은 관리 화면이다.
    mockFetch(
      { status: 401, body: { detail: "not authenticated" } },
      { body: { user: { id: "a1", username: "root", is_admin: true } } },
      { body: { users: [] } },
      { body: { projects: [] } },
      { body: { events: [] } },
      { body: { sites: [], totals: {} } },
    );

    render(
      <MemoryRouter initialEntries={["/"]}>
        <App />
      </MemoryRouter>,
    );

    await enterFromLanding();
    await screen.findByLabelText("아이디");
    await userEvent.type(screen.getByLabelText("아이디"), "root");
    await userEvent.type(screen.getByLabelText("비밀번호"), "pw123");
    await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

    expect(
      await screen.findByRole("heading", { name: "관리", level: 1 }),
    ).toBeInTheDocument();
  });

  it("does not swallow an administrator's deep link", async () => {
    // ★ P5 의 딥링크 지적. 이 게이트는 URL 을 바꾸지 않고 제자리에서 로그인
    // 화면을 그리므로, 관리자가 `/projects/p1` 로 들어왔으면 **그 화면을 받아야**
    // 한다. 무조건 `/admin` 으로 옮기면 의도한 도착지가 사라진다.
    //
    // ★ 이 성질 덕분에 `?next=` 가 필요 없고, 그래서 **open redirect 표면(S-2)이
    // 아예 생기지 않는다** — 없는 것을 검증할 수는 없으므로 이 셀이 그 자리다.
    mockFetch(
      { status: 401, body: { detail: "not authenticated" } },
      { body: { user: { id: "a1", username: "root", is_admin: true } } },
      { body: { id: "p1", name: "겨울 이야기", archived: false } },
      { body: { chapters: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/projects/p1"]}>
        <App />
      </MemoryRouter>,
    );

    await screen.findByLabelText("아이디");
    await userEvent.type(screen.getByLabelText("아이디"), "root");
    await userEvent.type(screen.getByLabelText("비밀번호"), "pw123");
    await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

    expect(
      await screen.findByRole("heading", { name: "겨울 이야기" }),
    ).toBeInTheDocument();
  });

  it("keeps the personal hub behind the session gate", async () => {
    // ★ S-1. 지금은 `AuthGate` 가 `<Routes>` 전체를 감싸 이것이 구조적으로 참이지만,
    // **공개 랜딩(F10)을 열면서 그 보호를 좁히는 순간 `/me` 가 딸려 나갈 수 있다**.
    // 그 변경이 오기 전에 셀을 놓아 둔다 — 진짜 방어는 백엔드 401 이고(`/me/activity`·
    // `/me/quota` 는 인증 전용 tier) 이것은 화면이 새지 않는지만 본다.
    mockFetch({ status: 401, body: { detail: "not authenticated" } });

    render(
      <MemoryRouter initialEntries={["/me"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "내 작업" })).toBeNull();
  });

  it("uses one generic message for every rejected login", async () => {
    mockFetch(
      { status: 401, body: { detail: "not authenticated" } },
      { status: 401, body: { detail: "invalid credentials" } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    await enterFromLanding();
    await userEvent.type(await screen.findByLabelText("아이디"), "ghost");
    await userEvent.type(screen.getByLabelText("비밀번호"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "아이디 또는 비밀번호를 확인해 주세요.",
    );
    expect(screen.queryByText("invalid credentials")).not.toBeInTheDocument();
    expect(screen.getByLabelText("비밀번호")).toHaveValue("");
  });

  it("replaces an administrator-set password before creating a session", async () => {
    const fetchMock = mockFetch(
      { status: 401, body: { detail: "not authenticated" } },
      { status: 409, body: { detail: "password replacement required" } },
      {
        body: {
          user: { id: "u1", username: "alice", is_admin: false },
        },
      },
      { body: { projects: [] } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    await enterFromLanding();
    await userEvent.type(await screen.findByLabelText("아이디"), "alice");
    await userEvent.type(screen.getByLabelText("비밀번호"), "temporary-password");
    await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

    expect(await screen.findByRole("heading", { name: "새 비밀번호 설정" })).toBeInTheDocument();
    expect(screen.getByLabelText("새 비밀번호")).toBeInTheDocument();
    expect(screen.getByLabelText("새 비밀번호 확인")).toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("새 비밀번호"), "short-pass1");
    await userEvent.type(screen.getByLabelText("새 비밀번호 확인"), "short-pass1");
    expect(screen.getByRole("button", { name: "비밀번호 바꾸고 입장" })).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("새 비밀번호"));
    await userEvent.clear(screen.getByLabelText("새 비밀번호 확인"));

    await userEvent.type(screen.getByLabelText("새 비밀번호"), "new-password");
    await userEvent.type(screen.getByLabelText("새 비밀번호 확인"), "different-one");
    expect(screen.getByRole("button", { name: "비밀번호 바꾸고 입장" })).toBeDisabled();

    await userEvent.clear(screen.getByLabelText("새 비밀번호 확인"));
    await userEvent.type(screen.getByLabelText("새 비밀번호 확인"), "new-password");
    await userEvent.click(screen.getByRole("button", { name: "비밀번호 바꾸고 입장" }));

    expect(await screen.findByRole("heading", { name: "프로젝트" })).toBeInTheDocument();
    expect(JSON.parse(fetchMock.mock.calls[2][1].body)).toEqual({
      username: "alice",
      password: "temporary-password",
      new_password: "new-password",
    });
  });

  it("does not expose the admin route or call admin APIs for a non-admin", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
    );

    render(
      <MemoryRouter initialEntries={["/admin"]}>
        <App />
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", { name: "관리자 권한이 필요합니다." }),
    ).toBeInTheDocument();
    // 10.0: 닫힌 채로 없는 것은 약하다 — **열어서** 없음을 본다.
    await userEvent.click(screen.getByRole("button", { name: "alice" }));
    expect(screen.queryByRole("link", { name: "관리" })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "내 작업" })).toBeInTheDocument();
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(["/api/auth/me"]);
  });

  it("exposes the guarded admin route to an administrator", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "root", is_admin: true } },
      { body: { users: [] } },
      { body: { projects: [] } },
      { body: {
        projects_considered: 0,
        totals: {
          calls: 0, success: 0, provider_error: 0, parse_error: 0,
          total_tokens: 0, tokens_counted_from: 0,
          thin_headroom_calls: 0, headroom_considered: 0,
        },
        sites: [], gate: {}, loop: {},
      } },
      { body: { events: [] } },
      // signup-requests 뒤의 6번째 마운트 fetch — 회원 사용량 한도 섹션.
      { body: { requests: [] } },
      { body: { policies: [] } },
    );

    render(
      <MemoryRouter initialEntries={["/admin"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "관리" })).toBeInTheDocument();
    // 10.0: 관리 링크는 계정 메뉴 안으로 들어갔다(D4 ⓐ+ⓒ).
    await userEvent.click(screen.getByRole("button", { name: "root" }));
    expect(screen.getByRole("link", { name: "관리" })).toHaveAttribute("href", "/admin");
    expect(fetchMock.mock.calls.map((call) => call[0])).toEqual([
      "/api/auth/me",
      "/api/admin/users",
      "/api/admin/projects",
      "/api/admin/observability/kpi",
      "/api/admin/audit-events",
      "/api/admin/signup-requests",
      "/api/admin/quota-policies",
    ]);
  });

  it("returns to login when a protected request reports an expired session", async () => {
    mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { status: 401, body: { detail: "not authenticated" } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByText("세션이 만료되었습니다.")).toBeInTheDocument();
    expect(screen.getByLabelText("아이디")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "프로젝트" })).not.toBeInTheDocument();
  });

  it("also expires the session for partial-envelope requests that bypass JSON request()", async () => {
    mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { status: 401, body: { detail: "not authenticated" } },
    );

    function PartialEnvelopeCaller() {
      return (
        <button
          type="button"
          onClick={() => {
            void acceptWriting("p1", {} as Parameters<typeof acceptWriting>[1]).catch(
              () => undefined,
            );
          }}
        >
          채택
        </button>
      );
    }

    render(
      <MemoryRouter>
        <AuthGate>
          <PartialEnvelopeCaller />
        </AuthGate>
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "채택" }));

    expect(await screen.findByText("세션이 만료되었습니다.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "채택" })).not.toBeInTheDocument();
  });

  it("also expires the session for revise-and-gate partial-envelope requests", async () => {
    mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { status: 401, body: { detail: "not authenticated" } },
    );

    function ReviseAndGateCaller() {
      return (
        <button
          type="button"
          onClick={() => {
            void reviseAndGateWriting(
              "p1",
              {} as Parameters<typeof reviseAndGateWriting>[1],
            ).catch(() => undefined);
          }}
        >
          부분 수정
        </button>
      );
    }

    render(
      <MemoryRouter>
        <AuthGate>
          <ReviseAndGateCaller />
        </AuthGate>
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "부분 수정" }));

    expect(await screen.findByText("세션이 만료되었습니다.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "부분 수정" })).not.toBeInTheDocument();
  });

  it("keeps the protected UI mounted until server logout succeeds", async () => {
    let resolveLogout!: (response: unknown) => void;
    const pendingLogout = new Promise((resolve) => {
      resolveLogout = resolve;
    });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(
        response({ id: "u1", username: "alice", is_admin: false }),
      )
      .mockResolvedValueOnce(response({ projects: [] }))
      .mockReturnValueOnce(pendingLogout);
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "alice" }));
    await userEvent.click(screen.getByRole("button", { name: "로그아웃" }));

    expect(screen.getByRole("button", { name: "나가는 중…" })).toBeDisabled();
    expect(screen.getByRole("heading", { name: "프로젝트" })).toBeInTheDocument();
    expect(screen.queryByLabelText("아이디")).not.toBeInTheDocument();

    resolveLogout(response({ ok: true }));

    await enterFromLanding();
    expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
  });

  it("keeps the authenticated workspace and shows an error when server logout fails", async () => {
    mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { projects: [] } },
      { status: 503, body: { detail: "storage unavailable" } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "alice" }));
    await userEvent.click(screen.getByRole("button", { name: "로그아웃" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "로그아웃하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    );
    expect(screen.getByRole("heading", { name: "프로젝트" })).toBeInTheDocument();
    expect(screen.getByText("alice")).toBeInTheDocument();
    expect(screen.queryByLabelText("아이디")).not.toBeInTheDocument();
  });

  it("revokes the server session before returning to the login surface", async () => {
    const fetchMock = mockFetch(
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { projects: [] } },
      { body: { ok: true } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "alice" }));
    await userEvent.click(screen.getByRole("button", { name: "로그아웃" }));

    await enterFromLanding();
    expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
    expect(fetchMock.mock.calls[2][0]).toBe("/api/auth/logout");
    expect(fetchMock.mock.calls[2][1]).toMatchObject({
      method: "POST",
      credentials: "same-origin",
    });
  });

  it("offers a retry instead of misreporting a session-check outage as logout", async () => {
    const fetchMock = mockFetch(
      { status: 503, body: { detail: "storage unavailable" } },
      { body: { id: "u1", username: "alice", is_admin: false } },
      { body: { projects: [] } },
    );

    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "세션을 확인하지 못했습니다.",
    );
    expect(screen.queryByLabelText("비밀번호")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "다시 시도" }));

    expect(await screen.findByRole("heading", { name: "프로젝트" })).toBeInTheDocument();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
  });
  describe("계정 메뉴 (Phase 10 Slice 10.0, D4 = ⓐ+ⓒ)", () => {
    /**
     * **`/me` 로 가는 링크가 저장소 전체에 하나도 없었다** — route 는 9.2 에 있었으나
     * 진입점이 없어 주소를 직접 쳐야 도달했다(2026-08-11 육안 확인). 여기가 그
     * 진입점을 잠그는 자리다.
     *
     * `role="menu"` 가 아니라 **disclosure** 인 이유는 `AuthGate.tsx` 의
     * `SessionMenu` docstring 에 있다.
     */

    it("puts the personal hub behind the username, closed until asked", async () => {
      mockFetch(
        { body: { id: "u1", username: "alice", is_admin: false } },
        { body: { projects: [] } },
      );

      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      const trigger = await screen.findByRole("button", { name: "alice" });
      // 닫혀 있을 때는 항목이 DOM 에 없다 — "보이지만 감춰짐" 이 아니다.
      expect(trigger).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryByRole("link", { name: "내 작업" })).not.toBeInTheDocument();

      await userEvent.click(trigger);

      expect(trigger).toHaveAttribute("aria-expanded", "true");
      expect(screen.getByRole("link", { name: "내 작업" })).toHaveAttribute("href", "/me");
    });

    it("closes on Escape and gives focus back to the trigger", async () => {
      mockFetch(
        { body: { id: "u1", username: "alice", is_admin: false } },
        { body: { projects: [] } },
      );

      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      const trigger = await screen.findByRole("button", { name: "alice" });
      await userEvent.click(trigger);
      expect(screen.getByRole("link", { name: "내 작업" })).toBeInTheDocument();

      // ★ 포커스를 **패널 안으로 옮긴 뒤** 눌러야 이 셀이 무엇인가를 잰다.
      // 트리거를 클릭한 직후에는 포커스가 이미 트리거에 있어서, 복귀를 지워도
      // `toHaveFocus()` 가 통과한다(2026-08-11 뮤테이션 실측 — 초판이 그랬다).
      await userEvent.tab();
      expect(screen.getByRole("link", { name: "내 작업" })).toHaveFocus();

      await userEvent.keyboard("{Escape}");

      expect(screen.queryByRole("link", { name: "내 작업" })).not.toBeInTheDocument();
      // 포커스를 안 돌려주면 키보드 사용자가 메뉴를 닫은 자리에서 길을 잃는다.
      expect(trigger).toHaveFocus();
    });

    it("keeps the logout progress visible instead of closing the panel", async () => {
      /**
       * over-strict 방향: 로그아웃 클릭에 `setOpen(false)` 를 넣으면 "나가는 중…"·
       * `disabled` 가 그 즉시 사라져 **진행 중이라는 유일한 신호를 잃는다.**
       * 초판이 실제로 그렇게 썼다가 이 성질 때문에 고쳤다.
       */
      let resolveLogout!: (value: unknown) => void;
      const pending = new Promise((resolve) => { resolveLogout = resolve; });
      const fetchMock = vi.fn()
        .mockResolvedValueOnce(
          response({ id: "u1", username: "alice", is_admin: false }),
        )
        .mockResolvedValueOnce(response({ projects: [] }))
        .mockReturnValueOnce(pending);
      vi.stubGlobal("fetch", fetchMock);

      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      await userEvent.click(await screen.findByRole("button", { name: "alice" }));
      await userEvent.click(screen.getByRole("button", { name: "로그아웃" }));

      expect(screen.getByRole("button", { name: "나가는 중…" })).toBeDisabled();

      resolveLogout(response({ ok: true }));
      await enterFromLanding();
      expect(await screen.findByLabelText("아이디")).toBeInTheDocument();
    });

    it("names the product 에-라잇 in the header, not the old working title", async () => {
      // D5. 로그인 화면은 9.2 부터 "에-라잇" 인데 헤더만 옛 이름으로 남아 있었다.
      mockFetch(
        { body: { id: "u1", username: "alice", is_admin: false } },
        { body: { projects: [] } },
      );

      render(
        <MemoryRouter>
          <App />
        </MemoryRouter>,
      );

      expect(await screen.findByRole("link", { name: "에-라잇" })).toHaveAttribute("href", "/");
      expect(screen.queryByText("AI Writing System")).not.toBeInTheDocument();
    });

    it("requests an account without ever implying it exists yet", async () => {
      // 승인제 가입(2026-08-22): 요청은 누구나 — 계정은 관리자 승인 뒤 생긴다.
      // under-strict: 접수 화면이 "가입 완료"를 말하면 셋째 단정이 실패한다.
      const fetchMock = mockFetch(
        { status: 401, body: { detail: "not authenticated" } },
        { status: 201, body: { username: "bob", status: "pending" } },
      );

      render(
        <MemoryRouter initialEntries={["/"]}>
          <App />
        </MemoryRouter>,
      );

      await enterFromLanding();
      await screen.findByLabelText("아이디");
      await userEvent.click(
        screen.getByRole("button", { name: "계정이 없나요? 새 계정 요청" }),
      );
      await userEvent.type(screen.getByLabelText("아이디"), "bob");
      await userEvent.type(screen.getByLabelText("비밀번호"), "long-enough-pw");
      await userEvent.type(screen.getByLabelText("비밀번호 확인"), "long-enough-pw");
      // 동의 게이트(방침 제3조): 체크가 서명 역할을 한다.
      await userEvent.click(screen.getByRole("checkbox"));
      await userEvent.click(
        screen.getByRole("button", { name: "가입 요청 보내기" }),
      );

      expect(
        await screen.findByRole("heading", { name: "가입 요청이 접수되었습니다" }),
      ).toBeInTheDocument();
      expect(fetchMock.mock.calls[1][0]).toBe("/api/auth/signup");
      expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
        username: "bob",
        password: "long-enough-pw",
        agreed_terms_version: "1.1",
      });
      // "가입 완료"가 아니다 — 세션이 없으니 승인 전엔 들어갈 수 없다.
      expect(screen.queryByText(/가입 완료/)).toBeNull();
    });

    it("keeps the signup request behind the terms consent checkbox", async () => {
      // 동의 게이트(방침 제3조, 2026-09-12). 서버가 400 으로 거부하지만 화면이
      // 먼저 잠가야 한다 — 체크 전 요청이 나가면 서버만 믿는 화면이 되고,
      // 사용자는 왜 거부됐는지 문구에서 듣지 못한다.
      // under-strict: 체크 없이도 제출이 가능해지면(버튼 잠금 제거) 두 번째
      // 단정이 실패한다. over-strict: 체크해도 풀리지 않으면 첫 번째 단정이
      // 실패한다 — 정상 가입을 막는 과잉이다.
      const fetchMock = mockFetch(
        { status: 401, body: { detail: "not authenticated" } },
      );

      render(
        <MemoryRouter initialEntries={["/"]}>
          <App />
        </MemoryRouter>,
      );

      await enterFromLanding();
      await screen.findByLabelText("아이디");
      await userEvent.click(
        screen.getByRole("button", { name: "계정이 없나요? 새 계정 요청" }),
      );
      await userEvent.type(screen.getByLabelText("아이디"), "bob");
      await userEvent.type(screen.getByLabelText("비밀번호"), "long-enough-pw");
      await userEvent.type(screen.getByLabelText("비밀번호 확인"), "long-enough-pw");

      // 아직 동의하지 않았다 — 서명(체크) 없이는 제출이 잠겨 있고, 강제로
      // 눌러도 요청은 나가지 않는다.
      const submit = screen.getByRole("button", { name: "가입 요청 보내기" });
      expect(submit).toBeDisabled();
      await userEvent.click(submit);
      expect(fetchMock.mock.calls).toHaveLength(1); // 세션 확인만 나갔다

      await userEvent.click(screen.getByRole("checkbox"));
      expect(submit).toBeEnabled();
      await userEvent.click(submit);
      expect(fetchMock.mock.calls).toHaveLength(2);
      expect(fetchMock.mock.calls[1][0]).toBe("/api/auth/signup");
      expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toMatchObject({
        agreed_terms_version: "1.1",
      });
    });

    it("states the consented version and opens the documents in a new tab", async () => {
      // 독립 검증 조건 C2(2026-09-12). 확인란 문구의 버전 표기와 문서 링크의
      // 새 탭이 어떤 셀의 단정이 아니었다 — 바디의 버전은 서버가 버리고
      // (400), 링크가 같은 탭이면 가입 폼의 입력이 라우트 이동으로 날아간다.
      // under-strict: 문구에서 버전이 빠지거나(동의의 대상이 무엇인지 화면이
      // 말하지 않는다) 링크가 같은 탭이 되면 실패한다. over-strict: 링크가
      // 다른 곳을 가리키면 href 단정이 실패한다.
      mockFetch({ status: 401, body: { detail: "not authenticated" } });

      render(
        <MemoryRouter initialEntries={["/"]}>
          <App />
        </MemoryRouter>,
      );

      await enterFromLanding();
      await screen.findByLabelText("아이디");
      await userEvent.click(
        screen.getByRole("button", { name: "계정이 없나요? 새 계정 요청" }),
      );

      const checkbox = screen.getByRole("checkbox");
      // 푸터도 같은 이름의 링크를 들고 있으므로 확인란 안에서만 잰다.
      const consent = within(checkbox.closest("label") as HTMLElement);
      // 문구는 **어느 판본에** 동의하는지를 말한다(방침 제3조 — 동의의 대상).
      expect(checkbox.closest("label")).toHaveTextContent(/버전 1\.1/);
      // 두 문서는 새 탭에서 열린다 — 폼 입력 보존.
      const terms = consent.getByRole("link", { name: "이용약관" });
      expect(terms).toHaveAttribute("href", "/terms");
      expect(terms).toHaveAttribute("target", "_blank");
      const privacy = consent.getByRole("link", { name: "개인정보처리방침" });
      expect(privacy).toHaveAttribute("href", "/privacy");
      expect(privacy).toHaveAttribute("target", "_blank");
    });

    it("tells a pending member their approval is still waiting", async () => {
      // 로그인 403 + "account approval pending" (H3 등재 예외의 유일 소비자).
      mockFetch(
        { status: 401, body: { detail: "not authenticated" } },
        { status: 403, body: { detail: "account approval pending" } },
      );

      render(
        <MemoryRouter initialEntries={["/"]}>
          <App />
        </MemoryRouter>,
      );

      await enterFromLanding();
      await screen.findByLabelText("아이디");
      await userEvent.type(screen.getByLabelText("아이디"), "bob");
      await userEvent.type(screen.getByLabelText("비밀번호"), "long-enough-pw");
      await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

      expect(
        await screen.findByText("가입 승인 대기 중입니다. 관리자가 승인하면 로그인할 수 있어요."),
      ).toBeInTheDocument();
      // 401 통일 문구와 갈라진다 — 이 사람은 비밀번호가 틀린 게 아니다.
      expect(
        screen.queryByText("아이디 또는 비밀번호를 확인해 주세요."),
      ).toBeNull();
    });

    it("tells a rejected member they can request again", async () => {
      mockFetch(
        { status: 401, body: { detail: "not authenticated" } },
        { status: 403, body: { detail: "signup request rejected" } },
      );

      render(
        <MemoryRouter initialEntries={["/"]}>
          <App />
        </MemoryRouter>,
      );

      await enterFromLanding();
      await screen.findByLabelText("아이디");
      await userEvent.type(screen.getByLabelText("아이디"), "bob");
      await userEvent.type(screen.getByLabelText("비밀번호"), "long-enough-pw");
      await userEvent.click(screen.getByRole("button", { name: "작업실 입장" }));

      expect(
        await screen.findByText(
          "가입 요청이 거절되었습니다. 다른 아이디로 다시 요청할 수 있어요.",
        ),
      ).toBeInTheDocument();
    });
  });

  it("keeps old overview/activity links alive by sending them to the settings tab", async () => {
    // 오너 2026-08-27: 두 화면이 설정 탭 아래로 모였다. 남아 있는 링크·북마크가
    // 죽지 않아야 하고, 열리는 곳은 **그 탭**이어야 한다(무조건 첫 탭이 아니라).
    // 셸(getProject)과 탭(listProjectActivity)이 나란히 나가므로 순서 큐가 아니라
    // 주소로 답한다 — 이 셀이 재는 것은 요청 순서가 아니라 도착지다.
    vi.stubGlobal("fetch", vi.fn(async (url: string) => response(
      url.includes("/auth/me")
        ? { id: "u1", username: "alice", is_admin: false }
        : url.includes("/activity")
          ? { events: [] }
          : { id: "p1", name: "겨울 이야기", archived: false },
    )));

    render(
      <MemoryRouter initialEntries={["/projects/p1/activity"]}>
        <App />
      </MemoryRouter>,
    );

    expect(await screen.findByRole("heading", { name: "겨울 이야기" }))
      .toBeInTheDocument();
    expect(await screen.findByRole("tab", { name: "활동 타임라인" }))
      .toHaveAttribute("aria-selected", "true");
  });
});
