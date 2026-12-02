/**
 * プロンプトとターンを結び付け、ターンのステップで使うエフォートと表示を決める。
 * `$` も入出力も持たない純粋な関数だけを置く。状態の読み書きは register.tsx が行う。
 *
 * 流れ:
 *   prompt.submit  pinnedSessionEffort で、覚えたセッションのエフォートが書き換えの対象外なら、判定役を呼ばない。
 *                  決めた計画 (TurnPlan) を enqueue で待ちの列に入れる
 *   turn.start     claim で、始まったターンの計画を列から取り出し、resolveTurn で判定にする。
 *                  observesEffort で、そのターンでセッションのエフォートを覚えるかを決める
 *   turn.step      stepLevel で、そのステップを書き換えるレベルを決める。最初のステップで bandFor の表示を出し、
 *                  observesTurn が真なら、observedFrom でセッションのエフォートを覚える
 *
 * プロンプトとターンの結び付け:
 *   - ほかのターンが動いていないときに打ったプロンプト (prompt.submit の turnId が無い) は、
 *     すぐに自分のターンを始める。それより前に待っていた計画は、もう使われないので捨てる
 *   - ターンの途中で打ったプロンプトは、動いているターンに入るか、後で自分のターンを始めるかが、
 *     打った時点では分からない。ターンが始まったときに、本文 (turn.start の text) が同じなら結び付ける。
 *     動いているターンに入ったものは、次に何も動いていないときのプロンプトで捨てる
 *   - どの計画とも結び付かないターンは、触らない
 */

import type { TurnStepInput } from "claude-code";
import type {
  CarriedLevel,
  CurrentTurn,
  EffortBand,
  ObservedEffort,
  PendingPlan,
  TurnPlan,
} from "../types";
import type { Decision, Level } from "./policy";
import { isLevel } from "./policy";

/** 待ちの列に置く計画の上限。ターンの途中で打ったプロンプトが、ターンに入って残り続けても増えすぎないように */
export const MAX_PENDING = 8;

/** 引き継いだターンの表示の理由 */
const NOTE_CARRIED = "carried over";
/** セッションのエフォートが無い (エフォートを取らないモデルなど) ときの表示 */
const SESSION_DEFAULT = "default";
/** セッションのエフォートのうち、人が意図して決めたものとして触らないもの */
const SESSION_MAX = "max";

/** 項目の区切り。多くのステータスラインの書き方に合わせる */
export const SEPARATOR = " | ";
/** 表示の頭の語 */
const BAND_LABEL = "effort";
/** ステータスラインの行の区切り */
const LINE_BREAK = "\n";
/** 判定役にかかった時間の表示 ("判定 1.2s") の語と単位 */
const JUDGE_TIME_LABEL = "判定";
const SECONDS_UNIT = "s";
/** 出どころの表示 ("(auto)") の括弧 */
const SOURCE_OPEN = "(";
const SOURCE_CLOSE = ")";
/** 秒への換算と、表示する桁 */
const MS_PER_SECOND = 1000;
const SECONDS_DIGITS = 1;

// レベルごとの色 (SGR)。重いほど目立つ色にする。ステータスラインの文字列は SGR を描く
const LEVEL_SGR = {
  low: "\x1b[1;32m",
  medium: "\x1b[1;36m",
  high: "\x1b[1;33m",
  xhigh: "\x1b[1;35m",
} as const satisfies Record<Level, string>;
const SGR_RESET = "\x1b[0m";

/** セッションのエフォート (turn.step の e.effort) */
export type SessionEffort = TurnStepInput["effort"];

/** claim の結果 */
export interface Claimed {
  /** このターンの計画。結び付くものが無ければ null */
  readonly plan: TurnPlan | null;
  /** 残った待ちの列 */
  readonly rest: readonly PendingPlan[];
}

/** resolveTurn の結果 */
export interface ResolvedTurn {
  readonly decision: Decision;
  /** 次に引き継ぐレベル */
  readonly carried: CarriedLevel | null;
}

/** 計画を待ちの列に入れる */
export function enqueue(
  pending: readonly PendingPlan[],
  entry: PendingPlan,
): readonly PendingPlan[] {
  // 何も動いていないときのプロンプトは、すぐ自分のターンを始める。前の計画はもう使われない
  if (!entry.isMidTurn) return [entry];
  return [...pending, entry].slice(-MAX_PENDING);
}

/** 会話に入らなかった (drop された) プロンプトの計画を、列から除く */
export function discard(
  pending: readonly PendingPlan[],
  text: string,
): readonly PendingPlan[] {
  return pending.filter((entry) => entry.text !== text);
}

/** 本文が同じ計画のうち、いちばん新しいものの位置。無ければ -1 */
function findByText(pending: readonly PendingPlan[], text: string): number {
  for (let i = pending.length - 1; i >= 0; i -= 1) {
    if (pending[i]?.text === text) return i;
  }
  return -1;
}

/** 始まったターンの計画を、待ちの列から取り出す */
export function claim(
  pending: readonly PendingPlan[],
  turnText: string,
): Claimed {
  const index = findByText(pending, turnText);
  // それより前の計画は、もう始まらない (前のターンに入った) ので捨てる
  if (index !== -1) {
    return {
      plan: pending[index]?.plan ?? null,
      rest: pending.slice(index + 1),
    };
  }
  // 何も動いていないときのプロンプトは、本文が変わっていても、次に始まるターンのもの
  // (下の hook が本文を書き換えた、スラッシュコマンドが展開された、など)
  const first = pending[0];
  if (first !== undefined && !first.isMidTurn) {
    return { plan: first.plan, rest: pending.slice(1) };
  }
  return { plan: null, rest: pending };
}

/** 計画を、このターンの判定と、次に引き継ぐレベルにする */
export function resolveTurn(
  plan: TurnPlan | null,
  carried: CarriedLevel | null,
): ResolvedTurn {
  const untouched: Decision = { kind: "keep", note: "" };
  if (plan === null) return { decision: untouched, carried };
  if (plan.kind === "skip") return { decision: untouched, carried };
  if (plan.kind === "carry") {
    return { decision: carriedDecision(carried), carried };
  }
  if (plan.kind === "keep") return { decision: plan, carried: null };
  return {
    decision: plan,
    carried: { level: plan.level, source: plan.source },
  };
}

function carriedDecision(carried: CarriedLevel | null): Decision {
  if (carried === null) return { kind: "keep", note: "" };
  return { kind: "set", ...carried, note: NOTE_CARRIED };
}

/**
 * そのターンの最初のステップのエフォートを、セッションのエフォートとして読むか。
 * スラッシュコマンドとメタのプロンプトのターン (skip) は、スキルの frontmatter の effort で
 * 動きうるので読まない。どのプロンプトとも結び付かないターン (null) も、何で動いているか分からないので読まない
 */
export function observesEffort(plan: TurnPlan | null): boolean {
  if (plan === null) return false;
  return plan.kind !== "skip";
}

/** このターンの最初のステップで、セッションのエフォートを読むか */
export function observesTurn(
  turn: CurrentTurn | null,
  turnId: string,
): boolean {
  if (turn === null) return false;
  if (turn.turnId !== turnId) return false;
  return turn.observesEffort;
}

/** 最初のステップで見たエフォートを、覚える値にする */
export function observedFrom(effort: SessionEffort): ObservedEffort {
  return { seen: true, effort: effort ?? null };
}

/** 2 つの覚えた値が同じか。同じなら書かない */
export function sameObserved(a: ObservedEffort, b: ObservedEffort): boolean {
  if (!a.seen) return !b.seen;
  if (!b.seen) return false;
  return a.effort === b.effort;
}

/**
 * 覚えたセッションのエフォートが書き換えの対象外 (max、数値、無し) なら、その表示 ("max"、"default")。
 * 書き換えうる (low〜xhigh) か、まだ見ていないなら null (判定役を呼ぶ)
 */
export function pinnedSessionEffort(observed: ObservedEffort): string | null {
  if (!observed.seen) return null;
  if (observed.effort === null) return SESSION_DEFAULT;
  if (!isSessionPinned(observed.effort)) return null;
  return String(observed.effort);
}

/** セッションのエフォートを、人が意図して決めたもの (max か数値) として触らないか */
function isSessionPinned(effort: SessionEffort): boolean {
  return effort === SESSION_MAX || typeof effort === "number";
}

/** このターンの判定 */
export function decisionFor(
  turn: CurrentTurn | null,
  turnId: string,
): Decision | null {
  if (turn === null) return null;
  if (turn.turnId !== turnId) return null;
  return turn.decision;
}

/** ステップを書き換えるレベル。書き換えないなら null */
export function stepLevel(
  decision: Decision | null,
  sessionEffort: SessionEffort,
): Level | null {
  if (decision === null) return null;
  if (decision.kind === "keep") return null;
  // エフォートを取らないモデル、CLAUDE_CODE_EFFORT_LEVEL が unset・auto のときは e.effort が無い。書き換えない
  if (sessionEffort === undefined) return null;
  if (isSessionPinned(sessionEffort)) return null;
  if (decision.level === sessionEffort) return null;
  return decision.level;
}

/** ステータスラインに出す内容 */
export function bandFor(
  decision: Decision | null,
  sessionEffort: SessionEffort,
): EffortBand {
  const session: EffortBand = {
    level: String(sessionEffort ?? SESSION_DEFAULT),
    source: "session",
    note: decision?.note ?? "",
  };
  if (decision === null || decision.kind === "keep") return session;
  if (sessionEffort === undefined || isSessionPinned(sessionEffort)) {
    return session;
  }
  return {
    level: decision.level,
    source: decision.source,
    note: decision.note,
  };
}

/** 判定役にかかった時間 ("判定 1.2s") */
function judgeTimeText(ms: number): string {
  const seconds = (ms / MS_PER_SECOND).toFixed(SECONDS_DIGITS);
  return `${JUDGE_TIME_LABEL} ${seconds}${SECONDS_UNIT}`;
}

/** 判定の理由に、判定役にかかった時間を足す ("未経験領域の設計 | 判定 1.2s") */
export function withJudgeTime(note: string, ms: number): string {
  const time = judgeTimeText(ms);
  if (!note) return time;
  return `${note}${SEPARATOR}${time}`;
}

/** 判定に理由の文言を足す */
export function withNote(decision: Decision, note: string): Decision {
  return { ...decision, note };
}

/** ステータスラインに足す文字列 */
export function bandText(band: EffortBand): string {
  const color = isLevel(band.level) ? LEVEL_SGR[band.level] : "";
  const reset = color ? SGR_RESET : "";
  const note = band.note ? `${SEPARATOR}${band.note}` : "";
  const source = `${SOURCE_OPEN}${band.source}${SOURCE_CLOSE}`;
  return `${BAND_LABEL} ${color}${band.level}${reset} ${source}${note}`;
}

/** ステータスラインの出力の 1 行目の末尾に足す。出力が無ければ、その 1 行だけにする */
export function statusLineWith(text: string | null, band: EffortBand): string {
  const added = bandText(band);
  if (!text) return added;
  const breakAt = text.indexOf(LINE_BREAK);
  if (breakAt === -1) return `${text}${SEPARATOR}${added}`;
  const first = text.slice(0, breakAt);
  const rest = text.slice(breakAt);
  if (!first) return `${added}${rest}`;
  return `${first}${SEPARATOR}${added}${rest}`;
}

/** 2 つの表示が同じか。同じなら書かない (書くと描画がやり直しになるため) */
export function sameBand(a: EffortBand | null, b: EffortBand): boolean {
  if (a === null) return false;
  return a.level === b.level && a.source === b.source && a.note === b.note;
}
