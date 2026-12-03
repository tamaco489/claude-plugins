import { describe, expect, test } from "claude-code/testing";
import type { Decision } from "../hooks/policy";
import {
  bandFor,
  bandText,
  claim,
  discard,
  enqueue,
  MAX_PENDING,
  observedFrom,
  observesEffort,
  observesTurn,
  pinnedSessionEffort,
  resolveTurn,
  sameObserved,
  statusLineWith,
  stepLevel,
  withJudgeTime,
} from "../hooks/turns";
import type {
  CarriedLevel,
  CurrentTurn,
  ObservedEffort,
  PendingPlan,
  TurnPlan,
} from "../types";

const HIGH: Decision = {
  kind: "set",
  level: "high",
  source: "auto",
  note: "理由",
};
const LOW: Decision = {
  kind: "set",
  level: "low",
  source: "explicit",
  note: "",
};
const KEEP: Decision = { kind: "keep", note: "判定なし" };
const CARRIED: CarriedLevel = { level: "high", source: "auto" };
/** セッションのエフォートが数値のとき */
const NUMERIC_EFFORT = 32_000;
/** 判定役にかかった時間 (ミリ秒) */
const JUDGE_MS = 1234;
/** 待ちの列の上限を超えて入れる数 */
const EXTRA_PLANS = 3;
const OVERFLOW = MAX_PENDING + EXTRA_PLANS;
const UNSEEN: ObservedEffort = { seen: false };

function idle(text: string, plan: TurnPlan): PendingPlan {
  return { text, isMidTurn: false, plan };
}

function midTurn(text: string, plan: TurnPlan): PendingPlan {
  return { text, isMidTurn: true, plan };
}

describe("プロンプトとターンの結び付け", () => {
  test("何も動いていないときのプロンプトは、本文が違っても次のターンのもの", () => {
    const claimed = claim(
      [idle("/review", { kind: "skip" })],
      "展開されたスキルの本文",
    );
    expect(claimed.plan).toEqual({ kind: "skip" });
    expect(claimed.rest).toEqual([]);
  });

  test("ターンの途中で打ったプロンプトは、本文が同じターンにだけ結び付ける", () => {
    const pending = [midTurn("B", HIGH)];
    expect(claim(pending, "別の本文").plan).toBe(null);
    expect(claim(pending, "B").plan).toEqual(HIGH);
  });

  test("動いているターンに入ったプロンプトの計画は、次の何も動いていないときのプロンプトで捨てる", () => {
    // 不具合: 前は 2 つ待っていると両方捨て、次のターンを carried over にしていた
    const afterB = enqueue([], midTurn("B", LOW));
    const afterC = enqueue(afterB, idle("C", HIGH));
    expect(afterC).toEqual([idle("C", HIGH)]);
    expect(claim(afterC, "C").plan).toEqual(HIGH);
  });

  test("ターンの途中で 2 つ打たれたら、それぞれ本文で結び付け、前のものを捨てる", () => {
    const pending = enqueue(enqueue([], midTurn("B", LOW)), midTurn("C", HIGH));
    const claimed = claim(pending, "C");
    expect(claimed.plan).toEqual(HIGH);
    expect(claimed.rest).toEqual([]);
  });

  test("待ちの列は上限を超えない", () => {
    let pending: readonly PendingPlan[] = [];
    for (let i = 0; i < OVERFLOW; i += 1) {
      pending = enqueue(pending, midTurn(String(i), HIGH));
    }
    expect(pending.length).toBe(MAX_PENDING);
    expect(pending[MAX_PENDING - 1]?.text).toBe(String(OVERFLOW - 1));
  });

  test("会話に入らなかったプロンプトの計画を除く", () => {
    expect(discard([idle("A", HIGH)], "A")).toEqual([]);
  });

  test("結び付くものが無ければ、列はそのまま", () => {
    const pending = [midTurn("B", HIGH)];
    expect(claim(pending, "X")).toEqual({ plan: null, rest: pending });
  });
});

describe("ターンの判定", () => {
  test("結び付く計画が無いターンは触らない", () => {
    expect(resolveTurn(null, CARRIED)).toEqual({
      decision: { kind: "keep", note: "" },
      carried: CARRIED,
    });
  });

  test("スラッシュコマンドのターンは、直前の判定を引き継がずに触らない", () => {
    // 不具合: 前はスキルの frontmatter の effort を、直前のエフォートで上書きしていた
    const resolved = resolveTurn({ kind: "skip" }, CARRIED);
    expect(resolved.decision.kind).toBe("keep");
    expect(resolved.carried).toEqual(CARRIED);
  });

  test("タスクの通知などのターンは、利用者の直前の判定を引き継ぐ", () => {
    expect(resolveTurn({ kind: "carry" }, CARRIED).decision).toEqual({
      kind: "set",
      level: "high",
      source: "auto",
      note: "carried over",
    });
    expect(resolveTurn({ kind: "carry" }, null).decision.kind).toBe("keep");
  });

  test("利用者のプロンプトの判定を、次に引き継ぐ。判定が無ければ引き継がない", () => {
    expect(resolveTurn(LOW, CARRIED).carried).toEqual({
      level: "low",
      source: "explicit",
    });
    expect(resolveTurn(KEEP, CARRIED).carried).toBe(null);
  });
});

describe("ステップのエフォート", () => {
  test("判定のレベルに書き換える", () => {
    expect(stepLevel(HIGH, "medium")).toBe("high");
  });

  test("セッションと同じなら書き換えない", () => {
    expect(stepLevel(HIGH, "high")).toBe(null);
  });

  test("セッションが max か数値なら触らない", () => {
    expect(stepLevel(HIGH, "max")).toBe(null);
    expect(stepLevel(HIGH, NUMERIC_EFFORT)).toBe(null);
  });

  test("セッションのエフォートが無い (エフォートを取らないモデル) なら触らない", () => {
    expect(stepLevel(HIGH, undefined)).toBe(null);
  });

  test("判定が無い・keep なら触らない", () => {
    expect(stepLevel(null, "medium")).toBe(null);
    expect(stepLevel(KEEP, "medium")).toBe(null);
  });
});

describe("表示", () => {
  test("書き換えたら、そのレベルと出どころを出す", () => {
    expect(bandFor(HIGH, "medium")).toEqual({
      level: "high",
      source: "auto",
      note: "理由",
    });
  });

  test("書き換えないときは、セッションのエフォートを (session) で出す", () => {
    expect(bandFor(KEEP, "medium")).toEqual({
      level: "medium",
      source: "session",
      note: "判定なし",
    });
    expect(bandFor(HIGH, "max").source).toBe("session");
    expect(bandFor(null, undefined).level).toBe("default");
  });

  test("レベルに色を付ける。知らないレベルには付けない", () => {
    expect(bandText({ level: "high", source: "auto", note: "" })).toBe(
      "effort \u001b[1;33mhigh\u001b[0m (auto)",
    );
    expect(
      bandText({ level: "constructor", source: "session", note: "" }),
    ).toBe("effort constructor (session)");
  });

  test("ステータスラインの 1 行目の末尾に足す", () => {
    const band = { level: "max", source: "session", note: "" } as const;
    expect(statusLineWith("a\nb", band)).toBe("a | effort max (session)\nb");
    expect(statusLineWith(null, band)).toBe("effort max (session)");
    expect(statusLineWith("\nb", band)).toBe("effort max (session)\nb");
  });

  test("判定役の時間を理由に足す", () => {
    expect(withJudgeTime("理由", JUDGE_MS)).toBe("理由 | 判定 1.2s");
    expect(withJudgeTime("", JUDGE_MS)).toBe("判定 1.2s");
  });
});

describe("セッションのエフォートを覚える", () => {
  test("max・数値・無しなら、判定役を呼ばない (その表示を返す)", () => {
    expect(pinnedSessionEffort(observedFrom("max"))).toBe("max");
    expect(pinnedSessionEffort(observedFrom(NUMERIC_EFFORT))).toBe("32000");
    expect(pinnedSessionEffort(observedFrom(undefined))).toBe("default");
  });

  test("low〜xhigh か、まだ見ていないなら、判定役を呼ぶ", () => {
    for (const level of ["low", "medium", "high", "xhigh"] as const) {
      expect(pinnedSessionEffort(observedFrom(level))).toBe(null);
    }
    expect(pinnedSessionEffort(UNSEEN)).toBe(null);
  });

  test("スラッシュコマンドとメタのプロンプト、結び付かないターンでは覚えない", () => {
    expect(observesEffort({ kind: "skip" })).toBe(false);
    expect(observesEffort(null)).toBe(false);
    expect(observesEffort(HIGH)).toBe(true);
    expect(observesEffort(KEEP)).toBe(true);
    expect(observesEffort({ kind: "carry" })).toBe(true);
  });

  test("覚えるのは、今のターンで、覚えてよいと決めたターンだけ", () => {
    const current: CurrentTurn = {
      turnId: "t1",
      decision: KEEP,
      observesEffort: true,
    };
    expect(observesTurn(current, "t1")).toBe(true);
    expect(observesTurn(current, "t2")).toBe(false);
    expect(observesTurn({ ...current, observesEffort: false }, "t1")).toBe(
      false,
    );
    expect(observesTurn(null, "t1")).toBe(false);
  });

  test("「まだ見ていない」と「エフォートが無い」を分ける", () => {
    expect(sameObserved(UNSEEN, UNSEEN)).toBe(true);
    expect(sameObserved(UNSEEN, observedFrom(undefined))).toBe(false);
    expect(sameObserved(observedFrom(undefined), UNSEEN)).toBe(false);
    expect(sameObserved(observedFrom("max"), observedFrom("max"))).toBe(true);
    expect(sameObserved(observedFrom("max"), observedFrom("high"))).toBe(false);
  });
});
