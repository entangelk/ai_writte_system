import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { HelpTip } from "./HelpTip";
import { ANALYSIS_HELP, GROUPING_HELP, HOMONYM_TAG_HELP } from "./helpTexts";

/**
 * "?" 도움말(2026-12-06). under — 눌러도 안 열리거나 다시 눌러도 안 닫히면
 * 첫 셀이 실패한다. over — 처음부터 펼쳐 두면(화면이 설명으로 덮인다) 첫
 * 단정이 실패한다. 문구 셀은 SoT v1.9.11·v1.9.12 의 동작이 도움말에서 빠지면
 * 실패한다(떡밥 비자동 묶음·사람 정리·태그는 작가만).
 */
describe("HelpTip", () => {
  it("opens on click and closes on the second click", async () => {
    render(<HelpTip topic="묶음" lines={["첫 줄", "둘째 줄"]} />);
    const button = screen.getByRole("button", { name: "도움말: 묶음" });
    expect(screen.queryByRole("note")).toBeNull();
    expect(button).toHaveAttribute("aria-expanded", "false");

    await userEvent.click(button);
    expect(screen.getByRole("note")).toHaveTextContent("첫 줄둘째 줄");
    expect(button).toHaveAttribute("aria-expanded", "true");

    await userEvent.click(button);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("states what is automatic and what the author tidies up", () => {
    const grouping = GROUPING_HELP.join(" ");
    expect(grouping).toMatch(/이름이 같으면 같은 사람/);
    expect(grouping).toMatch(/떡밥: 자동으로 묶지 않습니다/);
    expect(grouping).toMatch(/하나를 거절해 정리/);
    expect(grouping).toMatch(/그룹 이름 수정.*합쳐집니다/);
    expect(HOMONYM_TAG_HELP.join(" ")).toMatch(/AI는 태그를 만들지 않습니다/);
    expect(ANALYSIS_HELP.join(" ")).toMatch(/떡밥은 자동으로 묶지 않습니다/);
  });
});
