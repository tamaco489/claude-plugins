/**
 * effort-router — メインのループのエフォートを、プロンプトごとに自動で決める mod。
 *
 * モデルは変えない (変えるとプロンプトキャッシュが効かなくなるため)。
 * エフォートだけを low / medium / high / xhigh から選ぶ。max は自動では選ばない。
 *
 * 流れ:
 *   prompt.submit  プロンプトでレベルの指定や丁寧さの指示があれば、それで決める。
 *                  無ければ、プロンプトと直近の会話の抜粋を小さなモデル (既定は haiku) に判定させる
 *   turn.step      そのターンの最初のリクエストで、決めたエフォートに書き換える。
 *                  同じターンの残りのステップにも同じエフォートを使う
 *   ui.render      ステータスライン (settings の statusLine の出力) の 1 行目の末尾に、今のエフォートを足す
 *
 * 対象外:
 *   - サブエージェントのリクエスト (e.agentId)。サブエージェントの定義か
 *     CLAUDE_CODE_SUBAGENT_EFFORT で決める
 *   - スラッシュコマンド。スキルの frontmatter の effort を優先する
 *   - 利用者以外から来たプロンプト (タスクの通知など)。直前の判定を引き継ぐ
 *
 * 失敗したとき (判定役のエラー、時間切れ、返答が読めない) は何も変えない。
 * 会話の抜粋は、セッションと同じ認証で Anthropic のモデルにだけ送り、ほかには送らない。
 */
import { atom, read, update } from "claude-code";
import type { Register } from "claude-code";
import type { EffortBand } from "../types";
import {
  buildExcerpt,
  decide,
  EXCERPT_MESSAGES,
  JUDGE_SCHEMA,
  JUDGE_SYSTEM,
  judgePrompt,
  pendingSlot,
  quickDecision,
  readConfig,
  readJudgement,
} from "./policy.ts";
import type { Judgement, Level } from "./policy.ts";

/** 判定役の返答の上限 (トークン)。JSON 1 行で足りる */
const JUDGE_MAX_TOKENS = 200;

// 利用者が自分で打ったプロンプトの出どころ。これ以外は判定せず、直前の判定を引き継ぐ
const USER_ORIGINS: ReadonlySet<string> = new Set([
  "composer",
  "bridge",
  "sdk",
]);

const TAG = "[effort-router]";

// ステータスラインに出す内容。描画のたびに読む
const band = atom({ plugin: "effort-router", key: "band" } as const, null);

// レベルごとの色 (SGR)。重いほど目立つ色にする。ステータスラインの文字列は SGR を描く
const LEVEL_SGR: Readonly<Record<string, string>> = {
  low: "\x1b[1;32m",
  medium: "\x1b[1;36m",
  high: "\x1b[1;33m",
  xhigh: "\x1b[1;35m",
};
const SGR_RESET = "\x1b[0m";
// 項目の区切り。多くのステータスラインの書き方に合わせる
const SEPARATOR = " | ";

/** ステータスラインに足す文字列 */
function bandText(shown: EffortBand): string {
  const color = LEVEL_SGR[shown.level] ?? "";
  const note = shown.note ? `${SEPARATOR}${shown.note}` : "";
  return `effort ${color}${shown.level}${color ? SGR_RESET : ""} (${shown.source})${note}`;
}

export const register: Register = (on, options) => {
  const config = readConfig(options);
  const pending = pendingSlot();
  // いまのターンと、そこで使うエフォート。ターンの 2 ステップ目以降に同じ値を使うため
  let currentTurnId: string | undefined;
  let currentLevel: Level | null = null;
  // 利用者の最後のプロンプトで決めたエフォート。タスクの通知などで始まるターンに引き継ぐ
  let lastUserLevel: Level | null = null;
  let lastUserSource: EffortBand["source"] = "auto";
  // 最後の判定の要約。ステータスラインに出す
  let lastNote = "";

  on("prompt.submit", async ($, e, next) => {
    if (e.command) return next(e);
    if (e.isMeta || !USER_ORIGINS.has(e.origin.kind)) return next(e);

    // レベルの指定や丁寧さの指示があれば、判定役に聞かずに決める
    const quick = quickDecision(e.text, config);
    if (quick) {
      lastNote = quick.note;
      pending.put(quick);
      // プロンプトが会話に入る前に書いたログは、プロンプトより上に置かれて見落としやすい。
      // 入った後に書き、プロンプトの下に出す
      const entered = await next(e);
      if (config.log)
        $.ui.log(`${TAG} ${quick.source}: ${quick.level} · judge skipped`);
      return entered;
    }

    let judgement: Judgement | null = null;
    const startedAt = await $.clock.now();
    try {
      const messages = await $.session.messages({ last: EXCERPT_MESSAGES });
      const excerpt = "deny" in messages ? "" : buildExcerpt(messages);
      const reply = await $.model.complete({
        model: config.judgeModel,
        system: JUDGE_SYSTEM,
        prompt: judgePrompt(excerpt, e.text),
        schema: JUDGE_SCHEMA,
        effort: "low",
        maxTokens: JUDGE_MAX_TOKENS,
        timeoutMs: config.judgeTimeoutMs,
      });
      if (reply.isAnswered) judgement = readJudgement(reply.text);
      else if (config.log)
        $.ui.log(`${TAG} judge gave no answer: ${reply.reason}`);
    } catch (error) {
      if (config.log) $.ui.log(`${TAG} judge failed: ${String(error)}`);
    }
    const ms = Math.round((await $.clock.now()) - startedAt);

    // セッションのエフォートは turn.step で分かるので、max / 数値の扱いはそちらで行う
    const decision = decide(
      e.text,
      judgement,
      undefined,
      (e.attachments?.length ?? 0) > 0,
      config,
    );
    const judgeTime = `判定 ${(ms / 1000).toFixed(1)}s`;
    lastNote = decision.note
      ? `${decision.note}${SEPARATOR}${judgeTime}`
      : judgeTime;
    pending.put(decision);
    const entered = await next(e);
    if (config.log) {
      const judged = judgement
        ? `${judgement.level} (${judgement.reason})`
        : "none";
      $.ui.log(
        `${TAG} judge: ${judged} → ${decision.level ?? "unchanged"} · ${ms}ms`,
      );
    }
    return entered;
  }).catch(($, e, next) => {
    // 判定で落ちても、プロンプトは止めずにそのまま通す
    if (config.log)
      $.ui.log(`${TAG} prompt.submit hook failed; prompt passed through`);
    return next(e);
  });

  on("turn.step", async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e);

    // 同じターンの 2 ステップ目以降は、最初に決めた値を使い続ける
    if (e.index > 0 && e.turnId === currentTurnId) {
      return yield* next(currentLevel ? { ...e, effort: currentLevel } : e);
    }

    const decision = pending.take();
    currentTurnId = e.turnId;
    // 判定が無いターン (タスクの通知など) は、利用者の直前の判定を引き継ぐ
    let level: Level | null = decision ? decision.level : lastUserLevel;
    // セッションが max か数値なら、人が意図して決めたものとして触らない
    if (e.effort === "max" || typeof e.effort === "number") level = null;
    currentLevel = level;
    if (decision) {
      lastUserLevel = decision.level;
      lastUserSource = decision.source;
    }

    const shown: EffortBand = level
      ? {
          level,
          source: decision ? decision.source : lastUserSource,
          note: decision ? lastNote : "carried over",
        }
      : {
          level: String(e.effort ?? "default"),
          source: "session",
          note: decision ? lastNote : "",
        };
    await update($, band, () => shown);
    if (!level || level === e.effort) return yield* next(e);

    const result = yield* next({ ...e, effort: level });
    // 書き換えたステップでキャッシュが読めたかを残す。read が 0 で write が大きければ外れている
    const usage = result?.usage;
    if (usage && config.log) {
      $.ui.log(
        `${TAG} step 0 at ${level}: cache read ${usage.cache_read_input_tokens}, write ${usage.cache_creation_input_tokens}`,
      );
    }
    return result;
  });

  on("ui.render", { component: "StatusLine" }, async ($, e, next) => {
    if (!config.statusLine) return next(e);
    const shown = await read($, band);
    if (shown === null) return next(e);

    // ステータスラインの出力の 1 行目の末尾に足す。出力が無ければその 1 行だけを出す
    const lines = (e.props.text ?? "").split("\n");
    lines[0] = lines[0]
      ? `${lines[0]}${SEPARATOR}${bandText(shown)}`
      : bandText(shown);
    return next({ ...e, props: { ...e.props, text: lines.join("\n") } });
  });
};
