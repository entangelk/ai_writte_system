/**
 * 타이포 축의 무결성 (Phase 10 Slice 10.3).
 *
 * **왜 필요한가 — 스케일은 세우는 것보다 지키는 것이 어렵다.** 10.3 은
 * `DraftEditor` 화면의 font-size **18종을 8종으로** 줄였다. 그런데 CSS 는
 * `font-size: 0.83rem` 한 줄을 아무 저항 없이 받아 주고, `toHaveClass` 단정이
 * **0개**라 회귀는 전부 green 이다(10.1 이 `designTokens.test.ts` 를 만든 것과
 * 같은 이유이며, 같은 계열의 파일이다). 스케일은 **다음 한 줄부터** 무너진다.
 *
 * 여기서 재는 것 넷:
 *
 * 1. **램프의 출처** — 값이 `1.125^n` 계산 결과와 같은가. 지수는 `:root` 주석에
 *    적혀 있고 이 셀이 그 주장과 값을 대조한다.
 * 2. **이관 목록** — 10.3 이 옮긴 규칙이 토큰을 쓰는가(리터럴로 되돌아가지
 *    않았는가).
 * 3. **죽은 토큰 없음** — 선언한 계단을 아무도 안 쓰면 스케일이 아니라 장식이다.
 * 4. **목록이 스타일시트와 같은가** — 아래 목록의 키 집합 ≡ 실제로 `var(--type-*)`
 *    를 쓰는 규칙 집합. 2번이 *"목록에 적힌 것"* 을 검사한다면 이쪽은 **목록 자체**를
 *    검사한다.
 *
 * **양방향**:
 * - under-strict — 값을 손으로 고치면(0.889 → 0.9) 1번이 실패한다.
 * - over-strict — 비율을 바꾸겠다고 지수만 고치고 값을 안 옮겨도 **같은 셀**이
 *   실패한다. 그리고 이관된 규칙에 리터럴을 되박으면 2번이 실패한다.
 * - 목록에서 행을 지우면(= 감시를 줄이면) 4번이, 새 규칙을 토큰으로 옮겨 놓고
 *   목록에 안 더하면(= 감시가 안 따라가면) **같은 4번**이 실패한다.
 *
 * ★ **다른 화면은 아직 리터럴이고 그것은 결함이 아니다**(D1=ⓒ 점진). 화면
 * 슬라이스가 자기 차례에 옮기고 **그 화면의 선택자를 아래 목록에 더한다.**
 *
 * ★ **[닫힘 2026-08-13] 종전에는 *"목록에 없는 선택자는 이 파일이 보지 않는다"*
 * 가 이 가드의 한계였다** — 행을 지우면 아무 셀도 실패하지 않았다(뮤테이션 M5
 * 실측, 2026-08-12). 4번이 그 자리를 닫는다: 목록을 **스타일시트에서 유도한 집합과
 * 대조**하므로 행을 지우는 순간 불일치가 된다. 10.4 [`pageLayout.test.ts`](./pageLayout.test.ts)
 * 가 마크업에서 유도해 같은 계열의 한계를 피한 것과 같은 처방이다.
 */

import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const STYLESHEET = resolve(dirname(fileURLToPath(import.meta.url)), "styles.css");
const css = readFileSync(STYLESHEET, "utf8");

/** 규칙을 셀 때 주석 안의 `{`·`font-size` 가 섞이지 않도록 **자리를 유지한 채** 지운다. */
const blanked = css.replace(/\/\*[\s\S]*?\*\//g, (block) => block.replace(/[^\n]/g, " "));

/** 선택자(공백 정규화) → 그 규칙이 선언한 font-size 값. */
const declaredFontSize = new Map<string, string>();
for (const rule of blanked.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
  const size = /font-size:\s*([^;]+);/.exec(rule[2]);
  if (size === null) continue;
  declaredFontSize.set(rule[1].trim().replace(/\s+/g, " "), size[1].trim());
}

/**
 * 10.3 이 타이포 축으로 옮긴 규칙 — `DraftEditor` 화면(레일의 이어쓰기·분석·검토
 * 패널 포함)이 실제로 그리는 자리 전부다.
 */
const MIGRATED: Record<string, string> = {
  ".landing-blocks > section::before": "small",
  ".landing-section-heading h2, .landing-start-copy h2": "title",
  ".landing-hero-caption": "micro",
  ".landing-hero h1": "panel",
  ".landing-wordmark": "display",
  ".landing-nav a:not(.landing-logo)": "small",
  ".landing-logo": "subhead",
  ".resource-link": "reading",
  ".app-header .brand": "subhead",
  ".tab-badge": "micro",
  ".rail-section-heading span, .rail-review-list small": "micro",
  ".rail-source-list button span": "micro",
  ".rail-detail-fields dt": "micro",
  ".eyebrow": "micro",
  ".candidate-model": "micro",
  // 검토함 목록 행(Phase 6 B)과 장면 상태 — 스타일시트는 이미 토큰으로 옮겨
  // 놓고 이 목록만 뒤처져 있었다(HANDOFF 미수리 "이관 목록 49↔54").
  ".review-preview-fields dt": "micro",
  ".review-detail-link": "micro",
  ".scene-status": "micro",
  // W3(2026-09-12): 상태 배지를 칩으로 바꾸며 0.74rem 리터럴에서 계단으로 옮김.
  ".status-badge": "micro",

  ".workspace-status": "meta",
  ".source-jump-notice": "meta",
  ".editor-meta": "meta",
  ".writing-counter": "meta",
  ".editor-actions": "meta",
  ".writing-form label": "meta",
  ".loop-status, .loop-action, .loop-counts, .loop-error": "meta",
  ".loop-stages li": "meta",
  ".candidate-accept-note": "meta",
  ".generation-pad-list": "meta",
  ".generation-pad-failed button": "meta",
  ".writing-retry": "meta",
  ".writing-quota": "meta",
  ".writing-confirm-actions button": "meta",
  ".candidate-summary": "meta",

  // 2026-09-08 — 채택 제거로 후보를 꺼내는 길이 복사 하나가 됐다. 복사 실패 문구는
  // **버튼 옆**에 그린다(위쪽 오류 상자는 이 패널에서 화면 밖이 된다 — HANDOFF 14번).
  ".candidate-copy-error": "meta",

  ".back-link": "small",
  // 오너 2026-08-28 — 화면 가장자리 도구 탭은 축소 화면에서도 식별되어야 한다.
  ".rail-dock button": "base",
  ".version-empty": "small",
  ".empty-state span, .status-copy, .read-only-note": "small",
  ".alert": "small",
  ".writing-block, .writing-hint": "small",
  ".writing-notice": "small",
  ".gate-decision": "small",
  ".gate-empty": "small",
  ".gate-finding": "small",
  ".section-link": "small",
  ".inline-navigation-link": "small",
  ".writing-progress": "small",
  ".generation-pad-lead": "small",
  ".generation-pad-failed": "small",
  ".writing-confirm p": "small",
  ".review-link": "small",
  ".scratch-recovery-lead": "small",
  ".scratch-recovery-error": "small",
  // 2026-09-08 — 후보 접기(오너 "글들이 너무 긴데 접어둘 수 없나"). 두 표면이 한 규칙을
  // 공유한다: 새 후보는 기본 펼침, 패드의 지나간 후보는 기본 접힘.
  ".candidate-fold > summary, .scratch-recovery-fold > summary": "small",

  // 장면 메모 Slice 3~4 — 목록 미리보기·드로어의 메모 상자와 그 상태 줄.
  ".note-preview": "small",
  ".rail-note-editor": "small",
  ".note-body": "small",
  ".rail-note-status": "micro",
  // 행 꼬리줄(수정 시각 · "더 보기"). `.note-expand` 는 `inherit` 이라 여기 없다 —
  // 계단을 다시 고르지 않고 꼬리줄의 것을 그대로 물려받는 자리다.
  ".note-row-meta": "micro",

  // Slice 6 — 정체성 그룹의 경고 문구와 그룹 액션 결과 상자.
  ".group-warning": "small",
  // "?" 도움말(2026-12-06) — 버튼 글자와 펼친 본문.
  ".help-tip-button": "small",
  ".help-tip-body": "small",
  ".group-outcome": "small",

  ".page-heading > p:last-child": "base",
  // 검토함 목록 행을 UI 본문 계단에 고정하는 자리. 종전 `var(--type-body)` 는
  // **선언된 적 없는 토큰**이라 선언이 버려져 상속값(1rem)으로 떨어졌다 — 이
  // 규칙은 cascade 에서 이미 이기고 있어 가시 변화는 0 이고, 교정은 같은 계산값을
  // 유효 선언으로 만든 정리다(2026-09-06 검증 실측, Slice 6 검증 B2 정정).
  ".review-summary-link": "base",

  ".editor-form textarea": "reading",
  ".candidate-text": "reading",
  ".scratch-recovery-text": "reading",
  // 현재 글 수정(2026-12-02): 원문·수정안 비교 본문.
  ".revision-text": "reading",

  ".review-summary-heading strong": "subhead",

  ".rail-section-heading h2": "subhead",
  ".rail-drawer-tabs button": "small",
  ".version-panel-heading h2": "panel",

  // 10.4 — 화면 제목은 전 표면이 한 계단을 쓴다. 종전에는 `.page-heading h1`
  // clamp(2.8~5.4rem) · `.project-heading h1` clamp(2.5~4.7rem) · `.editor-heading h1`
  // 셋으로 갈려 있었고, 앞의 둘은 첫 화면의 절반을 먹었다(실측 근거는 styles.css).
  ".page-heading h1, .workspace-page > h1, .legal-document > h1": "title",
  // 로그인은 작업 화면이 아니라 정문이라 한 계단 위를 쓴다 — 램프 밖으로 나가지는 않는다.
  ".login-heading h1": "display",
  ".login-heading > p:last-child": "small",
  // 로그인 2분할 비주얼 패널(2026-12-08) — 에디토리얼 캡션.
  ".auth-visual-mark": "subhead",
  ".auth-visual-lead": "reading",
  ".auth-visual-sub": "small",

  // 약관·방침 페이지와 공개 푸터(브리프 landing-page-scope D2=ⓐ). 읽는 글이라
  // 본문은 UI 본문 계단(1rem)을 상속하고, **조 제목과 보조 표면만** 계단을 고른다.
  ".legal-document h2": "subhead",
  ".legal-document .legal-meta": "small",
  ".legal-notice": "small",
  ".legal-table": "small",
  ".legal-footer": "small",

  // 랜딩(D1=ⓒ) — 소개 블록의 제목·보조 문구와 정직한 한계 상자. 소개 블록의
  // h2 는 문서 조 제목(subhead)이 아니라 카드 소제목이라 base 계단을 쓴다.
  ".landing-blocks h3": "reading",
  ".landing-blocks p": "small",
  ".landing-limits h2": "base",
  ".landing-limits li": "small",
};

describe("타이포 축 (Phase 10 Slice 10.3)", () => {
  it("derives every step from the 1.125 ramp it claims to follow", () => {
    // 선언 줄에서 **값과 지수를 함께** 읽는다(`--type-small: 0.889rem;` 뒤에 붙은
    // `1.125^-1` 주석). 둘을 따로 두면 어느 한쪽만 고쳐도 조용히 통과한다.
    const steps = [
      ...css.matchAll(
        /^\s*(--type-[a-z]+):\s*([\d.]+)rem;\s*\/\*\s*1\.125\^(-?\d+)/gm,
      ),
    ];

    /**
     * ★ **정규식이 놓친 토큰은 검사도 안 받는다**(독립 검증 H1, M6 탐침으로 실증
     * 2026-08-12): 위 패턴은 `1.125^n` 주석이 **붙어 있는 줄만** 잡으므로,
     * 주석 없이 선언한 `--type-*` 은 램프 검사를 **조용히 통과**한다. 그러면
     * "값은 계산 결과다" 라는 이 파일의 주장이 새 토큰에는 성립하지 않는데
     * 아무도 모른다 — M5(가드는 목록이 부른 이름만 본다)와 **같은 계열의 맹점**이다.
     *
     * 그래서 **선언된 토큰 전부가 출처를 달고 있는지**를 먼저 잠근다. 이것이
     * `steps.length > 0` 보다 강하다(0건뿐 아니라 **일부 누락**도 잡는다).
     */
    const declared = [...css.matchAll(/^\s*(--type-[a-z]+)\s*:/gm)].map((m) => m[1]);
    const documented = new Set(steps.map((m) => m[1]));

    expect(declared.filter((token) => !documented.has(token))).toEqual([]);
    expect(declared.length).toBeGreaterThan(0);

    const drifted = steps
      .map(([, token, value, exponent]) => ({
        token,
        declared: Number(value),
        computed: Math.round(1.125 ** Number(exponent) * 1000) / 1000,
      }))
      .filter(({ declared, computed }) => declared !== computed);

    expect(drifted).toEqual([]);
  });

  it("leaves no step declared that nothing draws with", () => {
    // 아무도 안 쓰는 계단은 스케일이 아니라 장식이고, 다음 사람이 "이건 뭐에
    // 쓰는 거지" 하고 아무 데나 쓰기 시작하는 자리다.
    const declared = new Set(
      [...css.matchAll(/^\s*(--type-[a-z]+)\s*:/gm)].map((m) => m[1]),
    );
    const consumed = new Set(
      [...css.matchAll(/var\(\s*(--type-[a-z]+)\s*[,)]/g)].map((m) => m[1]),
    );

    expect([...declared].filter((t) => !consumed.has(t)).sort()).toEqual([]);
  });

  it("keeps the migrated rules on the scale instead of raw literals", () => {
    const offenders = Object.entries(MIGRATED)
      .map(([selector, step]) => ({
        selector,
        expected: `var(--type-${step})`,
        actual: declaredFontSize.get(selector) ?? "(규칙 또는 font-size 선언 없음)",
      }))
      .filter(({ expected, actual }) => expected !== actual);

    expect(offenders).toEqual([]);
  });

  it("keeps the migration list identical to what the stylesheet actually migrated", () => {
    /**
     * ★ **위 셀은 목록이 부른 이름만 본다** — 행을 지우면 그 선택자는 그냥
     * 검사 대상에서 빠지고 아무것도 실패하지 않는다(M5). 그래서 목록을
     * **스타일시트에서 유도한 집합**과 맞대어, 목록이 줄거나 뒤처지는 것 자체를
     * 불일치로 만든다.
     *
     * 유도 기준은 *"font-size 를 `var(--type-*)` 로 선언한 규칙"* 이다 — 이관의
     * 정의가 정확히 그것이고, 그래서 새 화면을 옮기는 사람은 목록에 더하는 것
     * 말고는 이 셀을 통과시킬 방법이 없다.
     */
    const migratedInStylesheet = [...declaredFontSize]
      .filter(([, value]) => value.startsWith("var(--type-"))
      .map(([selector]) => selector)
      .sort();

    expect(Object.keys(MIGRATED).sort()).toEqual(migratedInStylesheet);
  });
});
