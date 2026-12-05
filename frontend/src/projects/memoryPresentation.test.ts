import { describe, expect, it } from "vitest";
import { memoryFieldLabel, payloadValueText } from "./memoryPresentation";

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
