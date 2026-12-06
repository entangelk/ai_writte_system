/**
 * 작품 기억(정본 canonical memory)의 표시용 라벨·제목 — ProjectOverview 요약과
 * 설정의 작품 기억 탭(2026-10-06)이 같이 쓴다. 백엔드 리터럴의 UI 문구 정본은
 * 이 파일이다(activityActions.ts 와 같은 자리).
 */
import type { CanonicalMemory } from "../api/client";

export const MEMORY_TYPE_LABELS: Record<string, string> = {
  character_observation: "인물",
  event_observation: "사건",
  open_question_observation: "떡밥·미해결 질문",
};

/** payload 필드키 → 사람 문구. taxonomy 필드 집합 그대로(edit 은 키 집합 불변). */
export const MEMORY_FIELD_LABELS: Record<string, string> = {
  name: "이름",
  observation: "관찰",
  aspect: "측면",
  homonym_tag: "동명이인 태그",
  role: "역할",
  event: "사건",
  question: "질문",
  horizon: "떡밥 길이",
  answer: "회수된 답",
};

/** 떡밥 길이(추출 프롬프트 v10) — AI 참고값이라 사람이 고치는 것이 전제다. */
export const HORIZON_LABELS: Record<string, string> = {
  long: "장기 떡밥",
  short: "단기 긴장",
};

/** 인물 역할(추출 프롬프트 v11) — AI 참고값. */
export const ROLE_LABELS: Record<string, string> = {
  lead: "주연",
  supporting: "조연",
  minor: "단역",
  extra: "엑스트라",
};

/** payload 값의 표시 문구. 닫힌 값(horizon·role)만 번역하고 나머지는 그대로 보인다.
 *  편집 폼의 초기값은 이것이 아니라 원래 값이어야 한다(서버가 닫힌 값을 검증). */
export function payloadValueText(field: string, value: unknown): string {
  if (typeof value !== "string") return JSON.stringify(value);
  if (field === "horizon") return HORIZON_LABELS[value] ?? value;
  if (field === "role") return ROLE_LABELS[value] ?? value;
  return value;
}

export const MEMORY_PROVENANCE_LABELS: Record<string, string> = {
  source_observed: "원문 관찰",
  ai_inferred: "AI 추론",
  human_edited: "사람 수정",
};

export function memoryTypeLabel(memoryType: string): string {
  return MEMORY_TYPE_LABELS[memoryType] ?? memoryType;
}

export function memoryProvenanceLabel(provenance: string): string {
  return MEMORY_PROVENANCE_LABELS[provenance] ?? provenance;
}

export function memoryFieldLabel(field: string): string {
  return MEMORY_FIELD_LABELS[field] ?? field;
}

export function memoryTitle(memory: CanonicalMemory): string {
  const payload = memory.payload;
  const preferred =
    memory.memory_type === "character_observation"
      ? payload.name
      : memory.memory_type === "event_observation"
        ? payload.event
        : payload.question;
  return typeof preferred === "string" ? preferred : "정본 항목";
}

/** 목록·상세가 함께 보여 주는 본문 — 제목이 아닌 관찰 내용 축.
 *  회수된 떡밥(v1.9.4 의 answer)은 답을 보여 준다 — 목록에서 풀린 떡밥이 구별된다. */
export function memoryBody(memory: CanonicalMemory): string {
  if (
    memory.memory_type === "open_question_observation" &&
    typeof memory.payload.answer === "string"
  ) {
    return `회수됨 — ${memory.payload.answer}`;
  }
  const value =
    memory.memory_type === "character_observation"
      ? memory.payload.observation
      : memory.memory_type === "event_observation"
        ? memory.payload.event
        : memory.payload.question;
  return typeof value === "string" ? value : "";
}
