/**
 * effort-router — メインのループのエフォートを、プロンプトごとに自動で決める mod。
 *
 * モデルは変えない (変えるとプロンプトキャッシュが効かなくなるため)。
 * エフォートだけを low / medium / high / xhigh から選ぶ。max は自動では選ばない。
 *
 * 流れ:
 *   prompt.submit  プロンプトでレベルの指定や丁寧さの指示があれば、それで決める。
 *                  無ければ、プロンプトと直近の会話の抜粋を小さなモデル (既定は haiku) に判定させる。
 *                  ただし、覚えたセッションのエフォートが書き換えの対象外 (max、数値、無し) なら、
 *                  判定役を呼ばずに「何も変えない」計画にする (どうせ turn.step が書き換えないため)。
 *                  まだ見ていない (セッションの最初、/effort の直後) ときは呼ぶ。
 *                  決めた計画を `$.state` の待ちの列に置いてから、プロンプトを通す。
 *                  列は前の値から作るので、必ず update で書く ($.state.get は 1 回の dispatch の中で
 *                  同じ時点を読むため、get と set に分けると、並んだ dispatch の書き込みを消す)
 *   turn.start     始まったターンの計画を列から取り出し、そのターンの判定として `$.state` に置く
 *                  (結び付け方は turns.ts の先頭)
 *   turn.step      ターンのすべてのステップで、そのターンの判定のエフォートに書き換える。
 *                  最初のステップで、ステータスラインの表示を書き、書き換える前のエフォートを
 *                  セッションのエフォートとして `$.state` に覚える (スラッシュコマンドのターンなどは除く。turns.ts)
 *   command.run    /effort と /model を見たら、覚えたセッションのエフォートを「まだ見ていない」に戻す。
 *                  変えた直後のプロンプトが、古い値で判定役を飛ばさないようにするため
 *   ui.render      ステータスライン (settings の statusLine の出力) の 1 行目の末尾に、今のエフォートを足す。
 *                  設定の statusLine が false なら登録しない
 *
 * 対象外 (書き換えない):
 *   - サブエージェントのターンとリクエスト (e.agentId)。サブエージェントの定義か
 *     CLAUDE_CODE_SUBAGENT_EFFORT で決める
 *   - スラッシュコマンドのターン。スキルの frontmatter の effort を優先する
 *   - メタのプロンプト (e.isMeta) と、どのプロンプトとも結び付かないターン。何も動いていないときの
 *     メタのプロンプトは「何もしない」計画を列に置き、前の計画がそのターンに使われないようにする
 *   - セッションのエフォートが max か数値のとき、エフォートが無いとき (エフォートを取らないモデルなど)。
 *     このときは判定役も呼ばない。ただし設定ファイルや Remote Control の端末から途中で変えたときは、
 *     次のターンの最初のステップで覚え直すまで、1 ターン遅れて効く
 * 利用者以外から来たプロンプト (タスクの通知など) は、判定せず、利用者の直前の判定を引き継ぐ。
 *
 * 失敗したとき (判定役のエラー、時間切れ、返答が読めない、hook の例外) は何も変えずに通す。
 * 会話の抜粋は、セッションと同じ認証で、セッションと同じ提供元のモデルにだけ送る。
 */
import type {
  EngineInterface,
  ModelCompleteResult,
  PromptOrigin,
  PromptSubmitInput,
  Register,
  TurnUsage,
  UiLogSink,
} from "claude-code";
import { atom, read, update } from "claude-code";
import type {
  EffortBand,
  ObservedEffort,
  PendingPlan,
  TurnPlan,
} from "../types";
import type { Config, Decision, Judgement, Level } from "./policy";
import {
  buildExcerpt,
  displayText,
  EXCERPT_MESSAGES,
  JUDGE_SCHEMA,
  JUDGE_SYSTEM,
  judgedDecision,
  judgePrompt,
  quickDecision,
  readConfig,
  readJudgement,
} from "./policy";
import type { Claimed, SessionEffort } from "./turns";
import {
  bandFor,
  claim,
  decisionFor,
  discard,
  enqueue,
  observedFrom,
  observesEffort,
  observesTurn,
  pinnedSessionEffort,
  resolveTurn,
  sameBand,
  sameObserved,
  statusLineWith,
  stepLevel,
  withJudgeTime,
  withNote,
} from "./turns";

/** 判定役の返答の上限 (トークン)。JSON 1 行で足りる */
const JUDGE_MAX_TOKENS = 200;
/** 判定役には考えさせない。時間は出力の長さで決まるため */
const JUDGE_EFFORT = "low";
/** ログに出す、エラーの文の上限 (UTF-16 の単位) */
const ERROR_CHARS = 200;
/**
 * セッションのエフォートを変えうるスラッシュコマンド (スラッシュを除いた名前)。見たら、覚えたセッションのエフォートを忘れる。
 * /model は、モデル (エフォートを取るか) と、選ぶ画面のエフォートを変えうる
 */
const FORGET_COMMANDS = ["effort", "model"] as const;

// 利用者が自分で打ったプロンプトの出どころ。これ以外は判定せず、直前の判定を引き継ぐ
const USER_ORIGINS: ReadonlySet<PromptOrigin["kind"]> = new Set([
  "composer",
  "bridge",
  "sdk",
]);

// ログの文言。可変の部分は、下の *Log の関数で組み立てる
const TAG = "[effort-router]";
/** 書き換えないとき */
const UNCHANGED = "unchanged";
/** 判定役の答えが無いとき */
const NO_JUDGEMENT = "none";
const JUDGE_LABEL = "judge:";
const JUDGE_FAILED_LABEL = "judge failed:";
const JUDGE_SKIPPED = "judge skipped";
/** セッションのエフォートが対象外で、判定役を呼ばなかったときの頭の語 */
const SESSION_LABEL = "session:";
const MS_UNIT = "ms";
const ARROW = "→";
const DOT = "·";
/** ターンの途中で打ったプロンプトの判定。今のターンは変えず、そのプロンプトのターンが始まったら使う */
const QUEUED = "(queued)";
const HOOK_FAILED = "prompt.submit hook failed;";
const FAILED_AFTER_ENTERED = "after the prompt entered";
const FAILED_PASSED_THROUGH = "prompt passed through";
const STEP_LOG_LABEL = "step 0 at";
const CACHE_READ_LABEL = "cache read";
const CACHE_WRITE_LABEL = "write";
/** 何もしない判定 */
const UNTOUCHED: Decision = { kind: "keep", note: "" };
/** セッションのエフォートを、まだ見ていない */
const UNSEEN: ObservedEffort = { seen: false };
/** 会話に出すログ */
const TRANSCRIPT: UiLogSink = "transcript";
/** debug log だけに出すログ */
const DEBUG: UiLogSink = "debug";

// `$.state` の値。値の形を変えたら shape の名前も変える (古いコードが書いた値を「無い」と読ませるため)
const BAND_REF = { plugin: "effort-router", key: "band" } as const;
const BAND_SHAPE = "band-2";
const band = atom(BAND_REF, null, { shape: BAND_SHAPE });
const PENDING_REF = { plugin: "effort-router", key: "pending" } as const;
const PENDING_SHAPE = "pending-1";
const pending = atom(PENDING_REF, [], { shape: PENDING_SHAPE });
const TURN_REF = { plugin: "effort-router", key: "turn" } as const;
const TURN_SHAPE = "turn-2";
const turn = atom(TURN_REF, null, { shape: TURN_SHAPE });
const CARRIED_REF = { plugin: "effort-router", key: "carried" } as const;
const CARRIED_SHAPE = "carried-1";
const carried = atom(CARRIED_REF, null, { shape: CARRIED_SHAPE });
const SESSION_REF = { plugin: "effort-router", key: "session" } as const;
const SESSION_SHAPE = "session-1";
const session = atom(SESSION_REF, UNSEEN, { shape: SESSION_SHAPE });

type Dollar = EngineInterface;

/** ログに出す文と、出す先 */
interface PlanLog {
  readonly text: string;
  readonly to: UiLogSink;
}

/** プロンプトから決めた計画と、ログ (無ければ null) */
interface Planned {
  readonly plan: TurnPlan;
  readonly log: PlanLog | null;
}

/** 判定役に聞いた結果 */
interface Judged {
  readonly decision: Decision;
  /** ログに出す、判定役の答え */
  readonly summary: string;
  readonly ms: number;
}

function errorText(error: unknown): string {
  const text = error instanceof Error ? error.message : String(error);
  return displayText(text, ERROR_CHARS);
}

/** 判定役に聞き、判定を返す。失敗したら keep (何も変えない) */
async function judge(
  $: Dollar,
  prompt: PromptSubmitInput,
  config: Config,
  signal: AbortSignal,
): Promise<Judged> {
  const startedAt = await $.clock.now();
  const messages = await $.session.messages({ last: EXCERPT_MESSAGES });
  const excerpt = "deny" in messages ? "" : buildExcerpt(messages);
  const reply = await $.model.complete(
    {
      model: config.judgeModel,
      system: JUDGE_SYSTEM,
      prompt: judgePrompt(excerpt, prompt.text),
      schema: JUDGE_SCHEMA,
      effort: JUDGE_EFFORT,
      maxTokens: JUDGE_MAX_TOKENS,
      timeoutMs: config.judgeTimeoutMs,
    },
    { signal },
  );
  const ms = Math.round((await $.clock.now()) - startedAt);
  const judgement = reply.isAnswered ? readJudgement(reply.text) : null;
  const decision = judgedDecision({
    prompt: prompt.text,
    judgement,
    hasAttachments: (prompt.attachments?.length ?? 0) > 0,
    config,
  });
  const summary = judgementSummary(reply, judgement);
  return {
    decision: withNote(decision, withJudgeTime(decision.note, ms)),
    summary,
    ms,
  };
}

/** ログに出す、判定役の答え ("high (未経験領域)"、"none: aborted") */
function judgementSummary(
  reply: ModelCompleteResult,
  judgement: Judgement | null,
): string {
  if (judgement !== null) return `${judgement.level} (${judgement.reason})`;
  if (!reply.isAnswered) return `${NO_JUDGEMENT}: ${reply.reason}`;
  return NO_JUDGEMENT;
}

/** ログに出す、決めたレベル */
function resultText(decision: Decision): string {
  return decision.kind === "set" ? decision.level : UNCHANGED;
}

/** 判定役のログ ("[effort-router] judge: high (理由) → high · 1082ms") */
function judgedLog(judged: Judged): string {
  const result = resultText(judged.decision);
  const time = `${String(judged.ms)}${MS_UNIT}`;
  return `${TAG} ${JUDGE_LABEL} ${judged.summary} ${ARROW} ${result} ${DOT} ${time}`;
}

/** 判定役に聞かずに決めたときのログ ("[effort-router] explicit: low · judge skipped") */
function quickLog(decision: Decision): string {
  const source = decision.kind === "set" ? decision.source : UNCHANGED;
  return `${TAG} ${source}: ${resultText(decision)} ${DOT} ${JUDGE_SKIPPED}`;
}

/** セッションのエフォートが対象外で、判定役を呼ばなかったときのログ ("[effort-router] session: max · judge skipped") */
function pinnedLog(sessionEffort: string): string {
  return `${TAG} ${SESSION_LABEL} ${sessionEffort} ${DOT} ${JUDGE_SKIPPED}`;
}

/** 判定役の呼び出しが例外になったときのログ */
function judgeFailedLog(error: unknown): string {
  return `${TAG} ${JUDGE_FAILED_LABEL} ${errorText(error)}`;
}

/** prompt.submit の hook が落ちたときのログ */
function hookFailedLog(isCalled: boolean): string {
  const when = isCalled ? FAILED_AFTER_ENTERED : FAILED_PASSED_THROUGH;
  return `${TAG} ${HOOK_FAILED} ${when}`;
}

/** 会話に出すログ */
function transcriptLog(text: string): PlanLog {
  return { text, to: TRANSCRIPT };
}

/** debug log だけに出すログ */
function debugLog(text: string): PlanLog {
  return { text, to: DEBUG };
}

/** ターンの途中で打ったプロンプトのログには、今のターンが変わったと読めないよう印を付ける */
function promptLog(log: string, isMidTurn: boolean): string {
  if (!isMidTurn) return log;
  return `${log} ${QUEUED}`;
}

/** 書き換えた最初のステップの、キャッシュのログ */
function cacheLog(level: Level, usage: TurnUsage): string {
  const readTokens = String(usage.cache_read_input_tokens);
  const writeTokens = String(usage.cache_creation_input_tokens);
  return `${TAG} ${STEP_LOG_LABEL} ${level}: ${CACHE_READ_LABEL} ${readTokens}, ${CACHE_WRITE_LABEL} ${writeTokens}`;
}

/** プロンプトから、そのターンの計画を決める */
async function planFor(
  $: Dollar,
  prompt: PromptSubmitInput,
  config: Config,
  signal: AbortSignal,
): Promise<Planned> {
  // メタのプロンプトとスラッシュコマンドは触らない。「何もしない」をターンに伝えるため、計画は置く
  if (prompt.isMeta) return { plan: { kind: "skip" }, log: null };
  if (prompt.command) return { plan: { kind: "skip" }, log: null };
  if (!USER_ORIGINS.has(prompt.origin.kind)) {
    return { plan: { kind: "carry" }, log: null };
  }
  // レベルの指定や丁寧さの指示があれば、判定役に聞かずに決める
  const quick = quickDecision(prompt.text, config);
  if (quick) return { plan: quick, log: transcriptLog(quickLog(quick)) };
  // セッションのエフォートが書き換えの対象外なら、判定役を呼んでも turn.step が書き換えない。
  // 待ち時間と費用だけがかかるので呼ばない。毎ターン出るので debug log にだけ残す
  const pinned = pinnedSessionEffort(await read($, session));
  if (pinned !== null) {
    return { plan: UNTOUCHED, log: debugLog(pinnedLog(pinned)) };
  }
  try {
    const judged = await judge($, prompt, config, signal);
    return { plan: judged.decision, log: transcriptLog(judgedLog(judged)) };
  } catch (error) {
    // 送る前に拒まれた (使えないモデルなど) ときだけ例外になる。何も変えずに進める
    return { plan: UNTOUCHED, log: transcriptLog(judgeFailedLog(error)) };
  }
}

async function enqueuePlan($: Dollar, entry: PendingPlan): Promise<void> {
  await update($, pending, (list) => enqueue(list, entry));
}

async function discardPlan($: Dollar, text: string): Promise<void> {
  await update($, pending, (list) => discard(list, text));
}

/** 始まったターンの計画を列から取り出し、そのターンの判定として置く */
async function startTurn(
  $: Dollar,
  turnId: string,
  text: string,
): Promise<void> {
  // update は書き込みが重なると変更の関数を呼び直すので、結果は最後に呼ばれたときのものを使う
  let claimed: Claimed = { plan: null, rest: [] };
  await update($, pending, (list) => {
    claimed = claim(list, text);
    return claimed.rest;
  });
  let decision: Decision = UNTOUCHED;
  await update($, carried, (before) => {
    const resolved = resolveTurn(claimed.plan, before);
    decision = resolved.decision;
    return resolved.carried;
  });
  await $.state.set(TURN_REF, {
    shape: TURN_SHAPE,
    value: { turnId, decision, observesEffort: observesEffort(claimed.plan) },
  });
}

/** 最初のステップの、書き換える前のエフォートを、セッションのエフォートとして覚える。変わらなければ書かない */
async function observeEffort(
  $: Dollar,
  sessionEffort: SessionEffort,
): Promise<void> {
  const observed = observedFrom(sessionEffort);
  if (sameObserved(await read($, session), observed)) return;
  await $.state.set(SESSION_REF, { shape: SESSION_SHAPE, value: observed });
}

/** 覚えたセッションのエフォートを忘れる (/effort で変えたとき)。もう忘れていれば書かない */
async function forgetEffort($: Dollar): Promise<void> {
  if (sameObserved(await read($, session), UNSEEN)) return;
  await $.state.set(SESSION_REF, { shape: SESSION_SHAPE, value: UNSEEN });
}

/** ターンの最初のステップで、ステータスラインの表示を書く。変わらなければ書かない */
async function showBand(
  $: Dollar,
  decision: Decision | null,
  sessionEffort: SessionEffort,
): Promise<EffortBand> {
  const shown = bandFor(decision, sessionEffort);
  if (sameBand(await read($, band), shown)) return shown;
  await $.state.set(BAND_REF, { shape: BAND_SHAPE, value: shown });
  return shown;
}

export const register: Register = (on, options) => {
  const config = readConfig(options);

  on("prompt.submit", async ($, e, next) => {
    const isMidTurn = e.turnId !== undefined;
    // ターンの途中のメタのプロンプトは、そのターンに入るだけで、ターンを始めない
    if (e.isMeta && isMidTurn) return next(e);
    const planned = await planFor($, e, config, next.signal);
    // 判定を、そのターンが始まる前に置く (next(e) の中でターンが始まるため)
    await enqueuePlan($, { text: e.text, isMidTurn, plan: planned.plan });
    const entered = await next(e);
    if (entered.drop !== undefined) await discardPlan($, e.text);
    // プロンプトが会話に入る前に書いたログは、プロンプトより上に置かれて見落としやすい。入った後に書く
    if (config.log && planned.log !== null) {
      $.ui.log(promptLog(planned.log.text, isMidTurn), { to: planned.log.to });
    }
    return entered;
  }).catch(($, e, next) => {
    // 止めるための hook ではないので、落ちてもプロンプトはそのまま通す (next は呼び直しても 1 回だけ流れる)
    if (config.log) $.ui.log(hookFailedLog(next.called));
    return next(e);
  });

  on("turn.start", async ($, e, next) => {
    if (e.agentId !== undefined) return next(e);
    await startTurn($, e.turnId, e.text);
    return next(e);
  });

  on("command.run", { command: FORGET_COMMANDS }, async ($, e, next) => {
    const result = await next(e);
    await forgetEffort($);
    return result;
  });

  on("turn.step", async function* ($, e, next) {
    if (e.agentId !== undefined) return yield* next(e);
    const current = await read($, turn);
    const decision = decisionFor(current, e.turnId);
    if (e.index === 0) await showBand($, decision, e.effort);
    // 最初のステップの e.effort は、このプラグインがまだ書き換えていない、セッションの値
    if (e.index === 0 && observesTurn(current, e.turnId)) {
      await observeEffort($, e.effort);
    }
    const level = stepLevel(decision, e.effort);
    if (level === null) return yield* next(e);

    const result = yield* next({ ...e, effort: level });
    // 書き換えた最初のステップで、キャッシュが読めたかを残す。read が 0 で write が大きければ外れている
    if (config.log && e.index === 0 && result.usage !== null) {
      $.ui.log(cacheLog(level, result.usage), { to: DEBUG });
    }
    return result;
  });

  if (!config.statusLine) return;
  on("ui.render", { component: "StatusLine" }, async ($, e, next) => {
    const shown = await read($, band);
    if (shown === null) return next(e);
    return next({
      ...e,
      props: { ...e.props, text: statusLineWith(e.props.text, shown) },
    });
  });
};
