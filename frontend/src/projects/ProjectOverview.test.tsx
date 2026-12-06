import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectOverview } from "./ProjectOverview";

function mockFetch(...bodies: unknown[]) {
  const fetchMock = vi.fn();
  for (const body of bodies) {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      status: 200,
      statusText: "",
      json: async () => body,
    });
  }
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderOverview() {
  return render(
    <MemoryRouter initialEntries={["/projects/p1/overview"]}>
      <Routes>
        <Route path="/projects/:projectId/overview" element={<ProjectOverview />} />
      </Routes>
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ProjectOverview", () => {
  it.each(["작품 전제", "장르", "톤", "시점(POV)"])(
    "%s shows the 1000-character boundary and blocks only an over-limit save",
    async (fieldLabel) => {
      mockFetch(
        { id: "p1", name: "겨울 이야기", archived: false },
        { brief: null },
        { memory: [] },
        { project_id: "p1", candidate_count: 0, gate_finding_count: 0 },
      );

      renderOverview();
      const field = await screen.findByLabelText(fieldLabel);
      const saveButton = screen.getByRole("button", { name: "저장" });

      // Over-strict guard: the backend accepts exactly 1000 code points.
      fireEvent.change(field, { target: { value: "가".repeat(1000) } });
      expect(screen.getByText("1000 / 1000자")).toHaveClass("limit-near");
      expect(saveButton).toBeEnabled();
      expect(field).not.toHaveAttribute("maxLength");

      // Under-strict guard: keep the extra input visible, but prevent the 422 round trip.
      fireEvent.change(field, { target: { value: "가".repeat(1001) } });
      expect(screen.getByText("1001 / 1000자")).toHaveClass("limit-over");
      expect(saveButton).toBeDisabled();
    },
  );

  it("progressively onboards an empty project and saves normalized fields", async () => {
    vi.stubGlobal("crypto", { randomUUID: vi.fn(() => "brief-key-1") });
    const fetchMock = mockFetch(
      { id: "p1", name: "겨울 이야기", archived: false },
      { brief: null },
      { memory: [] },
      { project_id: "p1", candidate_count: 0, gate_finding_count: 0 },
      {
        brief: {
          id: "pb1",
          project_id: "p1",
          version_number: 1,
          premise: "겨울 항구의 비밀",
          genre: null,
          tone: null,
          pov: null,
          constraints: ["시간 여행 금지"],
          style_rules: ["절제된 감각 묘사"],
          preferred_patterns: ["반전 뒤 짧은 문장"],
          forbidden_patterns: ["운명처럼"],
          style_examples: ["눈은 소리 없이 창틀에 쌓였다.\n바람도 잠잠했다."],
        },
        idempotent_replay: false,
      },
    );

    renderOverview();
    // 프로젝트 이름 머리글은 설정 셸(ProjectSettingsPage)이 쓴다 — 이 컴포넌트는
    // 그 탭 하나의 내용이다(오너 2026-08-27).
    await screen.findByRole("heading", { name: "작품 시작 정보" });
    await userEvent.type(screen.getByLabelText("작품 전제"), "  겨울 항구의 비밀  ");
    await userEvent.type(screen.getByLabelText(/핵심 제약/), " 시간 여행 금지 ");
    await userEvent.type(screen.getByLabelText(/문체 규칙/), " 절제된 감각 묘사 ");
    await userEvent.type(screen.getByLabelText(/선호 표현/), " 반전 뒤 짧은 문장 ");
    await userEvent.type(screen.getByLabelText(/피할 표현/), " 운명처럼 ");
    await userEvent.type(
      screen.getByLabelText("문체 예시 1"),
      " 눈은 소리 없이 창틀에 쌓였다.\n바람도 잠잠했다. ",
    );
    await userEvent.click(screen.getByRole("button", { name: "저장" }));

    expect(await screen.findByText(/version 1을 저장/)).toBeInTheDocument();
    const body = JSON.parse(fetchMock.mock.calls[4][1].body);
    expect(body).toEqual({
      base_version_id: null,
      idempotency_key: "brief-key-1",
      premise: "겨울 항구의 비밀",
      genre: null,
      tone: null,
      pov: null,
      constraints: ["시간 여행 금지"],
      style_rules: ["절제된 감각 묘사"],
      preferred_patterns: ["반전 뒤 짧은 문장"],
      forbidden_patterns: ["운명처럼"],
      style_examples: ["눈은 소리 없이 창틀에 쌓였다.\n바람도 잠잠했다."],
    });
  });

  it("separates canonical cards from pending review count", async () => {
    mockFetch(
      { id: "p1", name: "겨울 이야기", archived: false },
      {
        brief: {
          id: "pb2", project_id: "p1", version_number: 2,
          premise: "전제", genre: "미스터리", tone: null, pov: null,
          constraints: [],
          style_rules: [], preferred_patterns: [], forbidden_patterns: [],
          style_examples: ["눈은 소리 없이 창틀에 쌓였다."],
        },
      },
      {
        memory: [
          { id: "m1", memory_type: "character_observation", status: "canonical", payload: { name: "민아" }, version: 1 },
          { id: "m2", memory_type: "event_observation", status: "candidate", payload: { event: "숨은 후보" }, version: 1 },
        ],
      },
      // 개요는 검토함 목록이 아니라 개수만 읽는다(SoT v1.9.9).
      { project_id: "p1", candidate_count: 1, gate_finding_count: 1 },
    );

    renderOverview();

    expect(await screen.findByText("민아")).toBeInTheDocument();
    expect(screen.queryByText("숨은 후보")).not.toBeInTheDocument();
    // 개요는 검토함 목록 전체가 아니라 개수 API 를 부른다.
    expect(
      vi.mocked(fetch).mock.calls.map((call) => String(call[0])),
    ).toContain("/api/projects/p1/analysis/review-inbox/summary");
    expect(screen.getByRole("link", { name: "검토 전 2개 →" })).toHaveAttribute(
      "href",
      "/projects/p1/review",
    );
    expect(screen.getByText(/인물 · 정본/)).toBeInTheDocument();
    expect(screen.getByText("눈은 소리 없이 창틀에 쌓였다.")).toBeInTheDocument();
  });

  it("clears by appending an empty version and tells the user history remains", async () => {
    vi.stubGlobal("crypto", { randomUUID: vi.fn(() => "clear-key") });
    const current = {
      id: "pb1", project_id: "p1", version_number: 1,
      premise: "전제", genre: null, tone: null, pov: null, constraints: [],
      style_rules: [], preferred_patterns: [], forbidden_patterns: [], style_examples: [],
    };
    const fetchMock = mockFetch(
      { id: "p1", name: "겨울 이야기", archived: false },
      { brief: current },
      { memory: [] },
      { project_id: "p1", candidate_count: 0, gate_finding_count: 0 },
      {
        brief: { ...current, id: "pb2", version_number: 2, premise: null },
        idempotent_replay: false,
      },
    );

    renderOverview();
    await userEvent.click(
      await screen.findByRole("button", { name: "작품 정보 지우기 (이력 보존)" }),
    );

    expect(await screen.findByText(/이전 version 이력은 보존/)).toBeInTheDocument();
    expect(JSON.parse(fetchMock.mock.calls[4][1].body)).toMatchObject({
      base_version_id: "pb1",
      premise: null,
      constraints: [],
      style_rules: [],
      preferred_patterns: [],
      forbidden_patterns: [],
      style_examples: [],
    });
  });

  it("keeps archived projects readable without edit actions", async () => {
    mockFetch(
      { id: "p1", name: "보관 작품", archived: true },
      { brief: { id: "pb1", project_id: "p1", version_number: 1, premise: "남은 전제", genre: null, tone: null, pov: null, constraints: [], style_rules: [], preferred_patterns: [], forbidden_patterns: [], style_examples: [] } },
      { memory: [] },
      { project_id: "p1", candidate_count: 0, gate_finding_count: 0 },
    );
    renderOverview();
    expect(await screen.findByText("남은 전제")).toBeInTheDocument();
    expect(screen.getByText(/읽기만 가능/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("button", { name: "수정" })).not.toBeInTheDocument());
  });
});
