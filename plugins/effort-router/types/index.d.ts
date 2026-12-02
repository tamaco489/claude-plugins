/**
 * effort-router が `$.state` に置く値の型。
 *
 * ターンをまたぐ値は、再読み込み (ファイルの保存、userConfig の変更) で消えないよう `$.state` に置く。
 * 値の形を変えたら、hooks/register.tsx の shape の名前も変える (古いコードが書いた値を「無い」と読ませるため)。
 * claude plugin validate は、このファイルに import を許さない (自分だけで完結させる) ので、判定の型もここに置く。
 */

/** このプラグインが選ぶエフォート (hooks/policy.ts の LEVELS と同じ) */
export type Level = "low" | "medium" | "high" | "xhigh";

/** どう決めたか。explicit: プロンプトでレベルを指定された / auto: このプラグインが決めた */
export type DecisionSource = "explicit" | "auto";

/** 1 つのプロンプトに対する判定。keep は書き換えない (セッションのエフォートのまま) */
export type Decision =
  | { readonly kind: "keep"; readonly note: string }
  | {
      readonly kind: "set";
      readonly level: Level;
      readonly source: DecisionSource;
      /** ステータスラインに出す短い理由。空なら出さない */
      readonly note: string;
    };

/** ステータスラインに出す内容 */
export interface EffortBand {
  /** 表示するエフォート (セッションのものは max や数値もありうる) */
  readonly level: string;
  /** explicit: プロンプトで指定された / auto: このプラグインが決めた / session: セッションの設定のまま */
  readonly source: DecisionSource | "session";
  /** 判定の理由とかかった時間 */
  readonly note: string;
}

/**
 * 1 つのプロンプトから、そのターンでどうするか。
 * skip: スラッシュコマンド。触らず、引き継ぎの元も変えない
 * carry: 利用者以外から来たプロンプト (タスクの通知など)。利用者の直前の判定を引き継ぐ
 */
export type TurnPlan =
  Decision | { readonly kind: "skip" } | { readonly kind: "carry" };

/** プロンプトを受けてから、そのターンが始まるまで待つ計画 */
export interface PendingPlan {
  /** プロンプトの本文。ターンの始まり (turn.start の text) と照らし合わせる */
  readonly text: string;
  /** ほかのターンが動いている間に打たれたか (prompt.submit の turnId があったか) */
  readonly isMidTurn: boolean;
  readonly plan: TurnPlan;
}

/** 利用者の最後のプロンプトで決めたエフォート。タスクの通知などで始まるターンに引き継ぐ */
export interface CarriedLevel {
  readonly level: Level;
  readonly source: DecisionSource;
}

/** 今のターンと、そこで使う判定。ターンの 2 ステップ目以降と、再読み込みの後にも同じ値を使う */
export interface CurrentTurn {
  readonly turnId: string;
  readonly decision: Decision;
  /**
   * このターンの最初のステップのエフォートを、セッションのエフォートとして読むか。
   * スラッシュコマンドのターン (スキルの frontmatter の effort で動きうる) と、
   * どのプロンプトとも結び付かないターンでは読まない
   */
  readonly observesEffort: boolean;
}

/** セッションのエフォート (turn.step の e.effort と同じ形) */
export type SessionEffortValue =
  "low" | "medium" | "high" | "xhigh" | "max" | number;

/**
 * メインのループのターンの最初のステップで見た、セッションのエフォート。
 * seen が false なら、まだ見ていない (セッションの最初と、/effort で変えた直後)。
 * effort が null なら、エフォートが無い (エフォートを取らないモデルなど)
 */
export type ObservedEffort =
  | { readonly seen: false }
  | { readonly seen: true; readonly effort: SessionEffortValue | null };

declare module "claude-code" {
  interface PluginState {
    "effort-router": {
      band: Shaped<EffortBand | null>;
      pending: Shaped<readonly PendingPlan[]>;
      turn: Shaped<CurrentTurn | null>;
      carried: Shaped<CarriedLevel | null>;
      session: Shaped<ObservedEffort>;
    };
  }
}
