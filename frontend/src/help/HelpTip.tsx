import { useId, useState } from "react";

/**
 * "?" 도움말(2026-12-06 오너: *"? 표시에 도움말을 쓰는 방향으로 잡아보자"*).
 *
 * 자동으로 되는 일과 사람이 정리할 일을 화면에서 설명한다. 누르면 펼치고 다시
 * 누르면 접는다 — 마우스를 올려야만 보이는 말풍선은 터치에서 안 열린다.
 * 제목 안에도 놓이도록 버튼과 본문 모두 phrasing 요소(span)다.
 */
export function HelpTip({ topic, lines }: { topic: string; lines: string[] }) {
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  return (
    <span className="help-tip">
      <button
        type="button"
        className="help-tip-button"
        aria-label={`도움말: ${topic}`}
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setOpen((value) => !value)}
      >
        ?
      </button>
      {open && (
        <span id={bodyId} className="help-tip-body" role="note">
          {lines.map((line) => (
            <span className="help-tip-line" key={line}>{line}</span>
          ))}
        </span>
      )}
    </span>
  );
}
