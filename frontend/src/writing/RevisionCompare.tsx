import { useState } from "react";

// 현재 글 수정·보정(오너 2026-12-02, docs/plans/scene-text-revision-decisions.md D3=A).
// 원문과 수정안을 나란히 보이고, "본문에 적용"은 편집기의 그 구간을 바꿔 **미저장**
// 상태로 둔다 — 정본(version)은 사람이 저장할 때만 바뀐다. 생성 패널(방금 만든 수정안)과
// 결과 패드(지나간 수정안)가 같은 표시를 쓴다.

export type RevisionTarget = { text: string; start: number };

/** 적용 결과: 성공이면 null, 적용하지 못했으면 사람이 읽을 이유. */
export type ApplyRevision = (target: RevisionTarget, replacement: string) => string | null;

export function RevisionCompare({ target, text, onApply, disabled }: {
  target: RevisionTarget;
  text: string;
  onApply?: ApplyRevision;
  disabled: boolean;
}) {
  const [applied, setApplied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function apply() {
    if (onApply === undefined || disabled || applied) return;
    const failure = onApply(target, text);
    setError(failure);
    setApplied(failure === null);
  }

  return (
    <div className="revision-compare">
      <div className="revision-columns">
        <section aria-label="원문">
          <p className="eyebrow">원문 ({[...target.text].length}자)</p>
          <p className="revision-text">{target.text}</p>
        </section>
        <section aria-label="수정안">
          <p className="eyebrow">수정안 ({[...text].length}자)</p>
          <p className="revision-text">{text}</p>
        </section>
      </div>
      {onApply !== undefined && (
        <div className="revision-actions">
          <button type="button" disabled={disabled || applied} onClick={apply}>
            {applied ? "적용했습니다" : "본문에 적용"}
          </button>
          {error !== null && (
            <span className="candidate-copy-error" role="alert">{error}</span>
          )}
          <span className="candidate-accept-note">
            적용하면 편집기의 그 부분이 바뀝니다. 아직 저장되지 않으니 검토한 뒤 저장하세요.
          </span>
        </div>
      )}
    </div>
  );
}
