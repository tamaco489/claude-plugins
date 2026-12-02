import { describe, expect, test } from "claude-code/testing";
import {
  buildExcerpt,
  decide,
  DEFAULT_CONFIG,
  explicitLevel,
  pendingSlot,
  readConfig,
  readJudgement,
} from "../hooks/policy.ts";

const SHORT = "それって何だっけ？";
const LONG = "この関数の実装について、".repeat(20);

describe("decide", () => {
  test("明示的に丁寧さを頼まれたら、判定役より優先して xhigh", async () => {
    const d = decide(
      "時間かけていいんで、じっくり調査してください",
      { level: "low", reason: "" },
      undefined,
    );
    expect(d.level).toBe("xhigh");
  });

  test("セッションが max なら触らない", async () => {
    expect(decide("じっくり", { level: "high", reason: "" }, "max").level).toBe(
      null,
    );
  });

  test("判定が無ければ触らない", async () => {
    expect(decide(SHORT, null, undefined).level).toBe(null);
  });

  test("上げる判定はそのまま使う", async () => {
    expect(decide(LONG, { level: "high", reason: "" }, undefined).level).toBe(
      "high",
    );
  });

  test("短いプロンプトなら low に下げる", async () => {
    expect(decide(SHORT, { level: "low", reason: "" }, undefined).level).toBe(
      "low",
    );
  });

  test("長いプロンプトは、low と判定されても medium に留める", async () => {
    expect(decide(LONG, { level: "low", reason: "" }, undefined).level).toBe(
      "medium",
    );
  });

  test("画像などの添付があれば、短くても low に下げない", async () => {
    expect(
      decide(SHORT, { level: "low", reason: "" }, undefined, true).level,
    ).toBe("medium");
  });

  test("添付があっても、上げる判定はそのまま使う", async () => {
    expect(
      decide(SHORT, { level: "high", reason: "" }, undefined, true).level,
    ).toBe("high");
  });

  test("長くても「ざっくり」なら low に下げる", async () => {
    expect(
      decide(
        `ざっくりでいいので${LONG}`,
        { level: "low", reason: "" },
        undefined,
      ).level,
    ).toBe("low");
  });
});

describe("readJudgement", () => {
  test("JSON を読む", async () => {
    expect(readJudgement('{"effort":"high","reason":"new area"}')?.level).toBe(
      "high",
    );
  });

  test("前後に地の文があっても読む", async () => {
    expect(
      readJudgement('Sure: {"effort":"low","reason":"x"} done')?.level,
    ).toBe("low");
  });

  test("max や知らない値は読まない", async () => {
    expect(readJudgement('{"effort":"max","reason":"x"}')).toBe(null);
    expect(readJudgement("not json")).toBe(null);
  });
});

describe("buildExcerpt", () => {
  test("ツールは名前と回数だけを残す", async () => {
    const text = buildExcerpt([
      {
        role: "assistant",
        text: "調べました",
        toolUses: [
          { tool: "Read", tool_use_id: "t1", input: {} },
          { tool: "Read", tool_use_id: "t1", input: {} },
          { tool: "Grep", tool_use_id: "t3", input: {} },
        ],
      },
    ]);
    expect(text).toBe("[assistant] 調べました (tools: Readx2, Grep)");
  });
});

describe("pendingSlot", () => {
  test("2 つ待っていたら、どちらも渡さない", async () => {
    const slot = pendingSlot();
    slot.put({ level: "low", source: "auto", note: "" });
    slot.put({ level: "high", source: "auto", note: "" });
    expect(slot.take()).toBe(null);
  });
});

describe("explicitLevel", () => {
  test("指定されたレベルを読む", async () => {
    const cases: [string, string | null][] = [
      ["low で作業して", "low"],
      ["エフォート high でお願い", "high"],
      ["effort: medium", "medium"],
      ["XHIGH effort で", "xhigh"],
      ["max で", null],
      ["highlight を直して", null],
      ["普通の依頼", null],
      ["effort high (auto) | 未経験領域の設計 って出てた", null],
      ["effort low (session) のまま", null],
      ["effort medium (explicit) と出た", null],
    ];
    for (const [prompt, want] of cases)
      expect(explicitLevel(prompt)).toBe(want);
  });

  test("指定は、判定役や丁寧さの指示より優先する", async () => {
    expect(
      decide("じっくり、でも low で", { level: "high", reason: "" }, undefined)
        .level,
    ).toBe("low");
  });

  test("長いプロンプトでも、指定があれば low にする", async () => {
    expect(
      decide(
        `low で。${"説明".repeat(100)}`,
        { level: "high", reason: "" },
        undefined,
      ).level,
    ).toBe("low");
  });
});

describe("表示用の出どころと理由", () => {
  test("レベルの指定は explicit で、理由は出さない", async () => {
    const d = decide(
      "high で",
      { level: "low", reason: "短い確認" },
      undefined,
    );
    expect(d.source).toBe("explicit");
    expect(d.note).toBe("");
  });

  test("丁寧さの指示は auto で、理由にその旨を出す", async () => {
    expect(decide("じっくり調べて", null, undefined).note).toBe(
      "丁寧な作業の指示",
    );
  });

  test("判定で決めたら、判定役の理由を出す", async () => {
    expect(
      decide(LONG, { level: "high", reason: "未経験領域の設計" }, undefined)
        .note,
    ).toBe("未経験領域の設計");
  });

  test("下げずに留めたら、その旨を理由に足す", async () => {
    expect(
      decide(LONG, { level: "low", reason: "短い確認" }, undefined).note,
    ).toBe("短い確認 → medium に留めた");
  });
});

describe("readConfig", () => {
  test("設定が無ければ既定値", async () => {
    expect(readConfig({})).toEqual(DEFAULT_CONFIG);
  });

  test("正しい値は使う", async () => {
    const config = readConfig({
      judgeModel: "sonnet",
      maxLevel: "high",
      shortPromptChars: 60,
      log: false,
    });
    expect(config.judgeModel).toBe("sonnet");
    expect(config.maxLevel).toBe("high");
    expect(config.shortPromptChars).toBe(60);
    expect(config.log).toBe(false);
  });

  test("形の違う値や範囲の外の値は既定値に戻す", async () => {
    const config = readConfig({
      judgeModel: " ",
      maxLevel: "max",
      shortPromptChars: -1,
      judgeTimeoutMs: "x",
      statusLine: "no",
    });
    expect(config).toEqual(DEFAULT_CONFIG);
  });
});

describe("maxLevel", () => {
  const config = { ...DEFAULT_CONFIG, maxLevel: "high" as const };

  test("判定が上限を超えたら上限に下げる", async () => {
    expect(
      decide(LONG, { level: "xhigh", reason: "" }, undefined, false, config)
        .level,
    ).toBe("high");
  });

  test("丁寧さの指示も上限を超えない", async () => {
    expect(decide("じっくり", null, undefined, false, config).level).toBe(
      "high",
    );
  });

  test("指定も上限を超えない", async () => {
    expect(decide("xhigh で", null, undefined, false, config).level).toBe(
      "high",
    );
  });

  test("短いプロンプトの判定は shortPromptChars で決まる", async () => {
    const strict = { ...DEFAULT_CONFIG, shortPromptChars: 5 };
    expect(
      decide(SHORT, { level: "low", reason: "" }, undefined, false, strict)
        .level,
    ).toBe("medium");
  });
});
