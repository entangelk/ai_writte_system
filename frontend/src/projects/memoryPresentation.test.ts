import { describe, expect, it } from "vitest";
import { memoryBody, memoryFieldLabel, payloadValueText } from "./memoryPresentation";
import type { CanonicalMemory } from "../api/client";

describe("payloadValueText", () => {
  it("translates the closed horizon values", () => {
    expect(payloadValueText("horizon", "long")).toBe("장기 떡밥");
    expect(payloadValueText("horizon", "short")).toBe("단기 긴장");
  });

  it("shows an unknown horizon literal verbatim", () => {
    expect(payloadValueText("horizon", "medium")).toBe("medium");
  });

  it("never translates the same word in another field", () => {
    // over-strict guard: "long" in free text stays as written.
    expect(payloadValueText("answer", "long")).toBe("long");
  });

  it("serialises non-string values", () => {
    expect(payloadValueText("question", 3)).toBe("3");
  });

  it("labels the v10 fields", () => {
    expect(memoryFieldLabel("horizon")).toBe("떡밥 길이");
    expect(memoryFieldLabel("answer")).toBe("회수된 답");
  });
});

describe("memoryBody", () => {
  const question = (payload: Record<string, unknown>) =>
    ({ memory_type: "open_question_observation", payload }) as unknown as CanonicalMemory;

  it("shows the answer of a resolved open question", () => {
    expect(memoryBody(question({ question: "정체는?", answer: "실험장" }))).toBe(
      "회수됨 — 실험장",
    );
  });

  it("keeps the question for an open one", () => {
    expect(memoryBody(question({ question: "정체는?" }))).toBe("정체는?");
  });

  it("never treats another type's answer field as a resolution", () => {
    const event = {
      memory_type: "event_observation",
      payload: { event: "폭풍", answer: "x" },
    } as unknown as CanonicalMemory;
    expect(memoryBody(event)).toBe("폭풍");
  });
});
