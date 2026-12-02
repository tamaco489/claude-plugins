import type { ModelCompleteResult, On, PromptOrigin } from "claude-code";
import type { Engine } from "claude-code/testing";
import { describe, expect, mock, test } from "claude-code/testing";

/** 判定役の答え */
const JUDGED_HIGH = '{"effort":"high","reason":"未経験領域"}';
/** 長いプロンプト (low に下げないため) */
const LONG_PROMPT = "この関数の実装を調べて、設計を見直してほしい。".repeat(10);
const ZERO_USAGE = {
  input_tokens: 0,
  output_tokens: 0,
  cache_read_input_tokens: 0,
  cache_creation_input_tokens: 0,
};
const HIGH_WORLD: World = { reply: answered(JUDGED_HIGH) };
/** 壊れた待ちの列 (列でない値) */
const BROKEN_PENDING = 42;
const COMPOSER: PromptOrigin = { kind: "composer" };
const NOTIFICATION: PromptOrigin = { kind: "task-notification" };

/** 下の hook (エンジンの代わり) が見たもの */
interface Seen {
  /** turn.step が受け取ったエフォート (ステップごと) */
  readonly efforts: unknown[];
  /** 判定役を呼んだ回数 */
  judgeCalls: number;
  /** 会話に出したログ */
  readonly logs: string[];
}

/** エンジンの代わりの振る舞い */
interface World {
  /** 判定役の返答。Error なら送る前に拒まれた (例外) とする */
  readonly reply: ModelCompleteResult | Error;
  /** プロンプトを会話に入れずに止めるか。文字列なら、その本文のプロンプトだけを止める */
  readonly dropsPrompts?: boolean | string;
  /** 止める前に、これが解決するまで待つ (その間に、ほかの dispatch を流すため) */
  readonly dropAfter?: Promise<void>;
}

/** プラグインの下に、エンジンの代わりの hook を置く */
function beneath(on: On, world: World): Seen {
  const seen: Seen = { efforts: [], judgeCalls: 0, logs: [] };
  mock.clock(on);
  on("prompt.submit", async (_, e) => {
    const drops = world.dropsPrompts === true || world.dropsPrompts === e.text;
    if (!drops) return { text: e.text };
    await world.dropAfter;
    return { drop: "止めた" };
  });
  on("turn.start", (_, e) => ({ turnId: e.turnId }));
  // biome-ignore lint/correctness/useYield: streaming event の hook は generator でなければならない (StreamHook)。エンジンの代わりなので何も流さない
  on("turn.step", async function* (_, e) {
    seen.efforts.push(e.effort);
    return {
      turnId: e.turnId,
      index: e.index,
      answer: "",
      toolUses: [],
      stopReason: null,
      usage: null,
    };
  });
  on("session.messages", () => ({ value: [] }));
  on("model.complete", () => {
    seen.judgeCalls += 1;
    if (world.reply instanceof Error) throw world.reply;
    return { value: world.reply };
  });
  on("ui.log", (_, e) => {
    if (e.to !== "debug") seen.logs.push(e.text);
    return { value: undefined };
  });
  return seen;
}

function answered(text: string): ModelCompleteResult {
  return { isAnswered: true, text, usage: ZERO_USAGE };
}

async function submit(
  $: Engine,
  text: string,
  extra: {
    origin?: PromptOrigin;
    turnId?: string;
    command?: string;
    isMeta?: boolean;
  } = {},
) {
  const command =
    extra.command === undefined
      ? {}
      : { command: { name: extra.command, args: "" } };
  return $.prompt.submit({
    text,
    wait: false,
    origin: extra.origin ?? COMPOSER,
    ...(extra.turnId === undefined ? {} : { turnId: extra.turnId }),
    ...(extra.isMeta === true ? { isMeta: true as const } : {}),
    ...command,
  });
}

/** ターンを始め、ステップを流す */
async function runTurn(
  $: Engine,
  turnId: string,
  text: string,
  steps: { first?: number; count?: number; effort?: "medium" | "max" } = {},
): Promise<void> {
  if ((steps.first ?? 0) === 0) await $.turn.start({ turnId, text });
  const first = steps.first ?? 0;
  const count = steps.count ?? 2;
  for (let index = first; index < first + count; index += 1) {
    const stream = $.turn.step({
      turnId,
      index,
      model: "opus",
      effort: steps.effort ?? "medium",
      messageCount: 1,
    });
    for await (const _ of stream) {
      // 下の hook は何も流さない
    }
  }
}

describe("ターンごとのエフォート", () => {
  test("判定役の答えで、ターンのすべてのステップを書き換える", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, LONG_PROMPT);
    await runTurn($, "t1", LONG_PROMPT);
    expect(seen.efforts).toEqual(["high", "high"]);
    expect(seen.judgeCalls).toBe(1);
    expect(seen.logs.some((line) => line.includes("judge: high"))).toBe(true);
  });

  test("スラッシュコマンドのターンは、直前の判定を引き継がずに触らない", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, LONG_PROMPT);
    await runTurn($, "t1", LONG_PROMPT, { count: 1 });
    await submit($, "/review", { command: "review" });
    await runTurn($, "t2", "展開されたスキルの本文", { count: 1 });
    expect(seen.efforts).toEqual(["high", "medium"]);
    expect(seen.judgeCalls).toBe(1);
  });

  test("ターンの途中で打ったプロンプトが今のターンに入っても、次のプロンプトの判定を捨てない", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, LONG_PROMPT);
    await $.turn.start({ turnId: "t1", text: LONG_PROMPT });
    // t1 の途中で打ち、t1 に入った (自分のターンを始めない) プロンプト
    await submit($, "low で", { turnId: "t1" });
    await runTurn($, "t1", LONG_PROMPT, { first: 1, count: 1 });
    await submit($, "xhigh で");
    await runTurn($, "t2", "xhigh で", { count: 1 });
    expect(seen.efforts).toEqual(["high", "xhigh"]);
  });

  test("ターンの途中で打ったプロンプトが、後で自分のターンを始めたら、その判定を使う", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, "low で", { turnId: "t0" });
    await runTurn($, "t1", "low で", { count: 1 });
    expect(seen.efforts).toEqual(["low"]);
  });

  test("タスクの通知で始まるターンは、判定せずに直前の判定を引き継ぐ", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, LONG_PROMPT);
    await runTurn($, "t1", LONG_PROMPT, { count: 1 });
    await submit($, "<task-notification>", { origin: NOTIFICATION });
    await runTurn($, "t2", "<task-notification>", { count: 1 });
    expect(seen.efforts).toEqual(["high", "high"]);
    expect(seen.judgeCalls).toBe(1);
  });

  test("どのプロンプトとも結び付かないターンは触らない", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await runTurn($, "t1", "", { count: 1 });
    expect(seen.efforts).toEqual(["medium"]);
  });

  test("セッションが max なら触らない", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, "high で");
    await runTurn($, "t1", "high で", { count: 1, effort: "max" });
    expect(seen.efforts).toEqual(["max"]);
  });

  test("判定役が答えなければ触らない", async ($, on) => {
    const seen = beneath(on, {
      reply: { isAnswered: false, reason: "empty-reply", usage: ZERO_USAGE },
    });
    await submit($, LONG_PROMPT);
    await runTurn($, "t1", LONG_PROMPT, { count: 1 });
    expect(seen.efforts).toEqual(["medium"]);
  });

  test("判定役の呼び出しが例外になっても、プロンプトを通して何も変えない", async ($, on) => {
    const seen = beneath(on, { reply: new Error("blocked model") });
    const entered = await submit($, LONG_PROMPT);
    await runTurn($, "t1", LONG_PROMPT, { count: 1 });
    expect(entered.text).toBe(LONG_PROMPT);
    expect(seen.efforts).toEqual(["medium"]);
  });

  test("会話に入らなかったプロンプトの判定を、次のターンに使わない", async ($, on) => {
    const seen = beneath(on, { ...HIGH_WORLD, dropsPrompts: true });
    await submit($, "xhigh で");
    await runTurn($, "t1", "", { count: 1 });
    expect(seen.efforts).toEqual(["medium"]);
  });
});

describe("再読み込み", () => {
  test("ターンの途中で再読み込みしても、残りのステップは $.state のターンの判定を使う", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    // 再読み込みの前のコードが書いた値。クロージャの変数は消えるが、$.state は残る
    on("state.get", { plugin: "effort-router", key: "turn" }, () => ({
      value: {
        value: {
          shape: "turn-1",
          value: {
            turnId: "t1",
            decision: { kind: "set", level: "xhigh", source: "auto", note: "" },
          },
        },
        version: 1,
      },
    }));
    await submit($, "low で");
    await runTurn($, "t1", LONG_PROMPT, { first: 3, count: 1 });
    expect(seen.efforts).toEqual(["xhigh"]);
  });
});

describe("状態の書き込み", () => {
  test("並んで送られた 2 つのプロンプトの判定を、どちらも列に残す", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await Promise.all([
      submit($, "low で", { turnId: "t0" }),
      submit($, "xhigh で", { turnId: "t0" }),
    ]);
    await runTurn($, "t1", "low で", { count: 1 });
    await runTurn($, "t2", "xhigh で", { count: 1 });
    expect(seen.efforts).toEqual(["low", "xhigh"]);
  });

  test("止められたプロンプトの計画を除くとき、その間に取り出された計画を書き戻さない", async ($, on) => {
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const seen = beneath(on, {
      ...HIGH_WORLD,
      dropsPrompts: "xhigh で",
      dropAfter: gate,
    });
    // A はターンの途中で打たれ、まだ待っている。B は止められる (止まるまでの間に A のターンが始まる)
    await submit($, "high で", { turnId: "t0" });
    const dropped = submit($, "xhigh で", { turnId: "t0" });
    await runTurn($, "t1", "high で", { count: 1 });
    release();
    await dropped;
    // A は t1 で使い終えた。書き戻されていれば、同じ本文の次のターンにまた使われる
    await runTurn($, "t2", "high で", { count: 1 });
    expect(seen.efforts).toEqual(["high", "medium"]);
  });

  test("状態が壊れていて hook が落ちても、プロンプトを通す", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    // 列でない値。列に足そうとすると例外になる
    on("state.get", { plugin: "effort-router", key: "pending" }, () => ({
      value: {
        value: { shape: "pending-1", value: BROKEN_PENDING },
        version: 1,
      },
    }));
    const entered = await submit($, "high で", { turnId: "t0" });
    expect(entered.text).toBe("high で");
    expect(seen.logs).toEqual([
      "[effort-router] prompt.submit hook failed; prompt passed through",
    ]);
  });
});

describe("メタのプロンプトとログ", () => {
  test("何も動いていないときのメタのプロンプトは、前に待っていた計画をターンに使わせない", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    // t0 に入って使われなかった計画
    await submit($, "high で", { turnId: "t0" });
    await submit($, "meta", { isMeta: true });
    await runTurn($, "t1", "meta", { count: 1 });
    await runTurn($, "t2", "high で", { count: 1 });
    expect(seen.efforts).toEqual(["medium", "medium"]);
  });

  test("ターンの途中で打ったプロンプトのログに (queued) を付ける", async ($, on) => {
    const seen = beneath(on, HIGH_WORLD);
    await submit($, "low で", { turnId: "t0" });
    await submit($, "high で");
    expect(seen.logs).toEqual([
      "[effort-router] explicit: low · judge skipped (queued)",
      "[effort-router] explicit: high · judge skipped",
    ]);
  });
});
