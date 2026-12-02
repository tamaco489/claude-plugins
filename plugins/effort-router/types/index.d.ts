export type EffortBand = {
  /** 表示するエフォート */
  level: string;
  /** explicit: プロンプトで指定された / auto: このプラグインが決めた / session: セッションの設定のまま */
  source: "explicit" | "auto" | "session";
  /** 判定の理由とかかった時間 */
  note: string;
};

declare module "claude-code" {
  interface PluginState {
    "effort-router": { band: EffortBand | null };
  }
}
