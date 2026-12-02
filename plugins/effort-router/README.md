# effort-router

モデルは固定したまま、メインの会話のエフォート (low〜xhigh) を、ターンごとに自動で決める mod。
プロンプトの内容と直近の会話から作業の重さを判定し、短い確認の質問は low、設計の判断は xhigh のように切り替える。

## なぜモデルではなくエフォートを切り替えるのか

- プロンプトキャッシュはモデルごとに別々なので、セッションの途中でモデルを替えると、次のリクエストで会話の履歴全体をキャッシュなしで読み直す
- 会話が長くなるほど、1 ターンの費用の大部分は履歴の読み込みになる。軽い質問のために小さなモデルへ替えても、安くなるとは限らない
- 一方、対応するモデル (下の「使える環境」) では、エフォートを変えてもキャッシュが残る

## 使い方

1. プラグインを導入する (導入の手順は [リポジトリの README](../../docs/README.ja.md)、範囲の選び方は下の「入れる範囲」を参照)
2. 普段どおりに作業する。プロンプトを送るたびに、そのターンのエフォートが決まる

エフォートを自分で決めたいときは、プロンプトに書く。

| 書き方                                     | 結果                                               |
| ------------------------------------------ | -------------------------------------------------- |
| 「high で」「エフォート low で」           | そのレベルにする (`low`〜`xhigh`)                  |
| 「effort: medium」「xhigh effort」         | 同上                                               |
| 「じっくり」「正確に」「時間をかけていい」 | xhigh にする                                       |
| `/effort` で `max` にする                  | このプラグインは触らない (セッションの max で動く) |

## 入れる範囲 (scope)

`claude plugin install effort-router@tamaco489 --scope <範囲>` で入れる。`--scope` を省くと `user` になる ([Discover plugins](https://code.claude.com/docs/en/discover-plugins))。

| 範囲      | 書かれる場所                                               | 誰に効くか                                       | 例                                                              |
| --------- | ---------------------------------------------------------- | ------------------------------------------------ | --------------------------------------------------------------- |
| `user`    | `~/.claude/settings.json` の `enabledPlugins`              | 自分の、このマシンのすべてのプロジェクト         | `claude plugin install effort-router@tamaco489`                 |
| `project` | `.claude/settings.json` (コミットする) の `enabledPlugins` | そのリポジトリで作業する全員 (各自が 1 回入れる) | `claude plugin install effort-router@tamaco489 --scope project` |
| `local`   | `.claude/settings.local.json` の `enabledPlugins`          | 自分の、そのリポジトリだけ                       | `claude plugin install effort-router@tamaco489 --scope local`   |

- 同じプラグインを複数の範囲で有効・無効にしたときは、`local` が `project` より、`project` が `user` より優先される。`user` で入れて、合わないプロジェクトだけ `local` で無効にする (`claude plugin disable effort-router@tamaco489 --scope local`) こともできる
- 判定役の費用は使う人の利用量に数えられる (下の「費用と送るデータ」)。チームで共有する `project` に入れるときは、そのことを伝える

### 設定の値は範囲ごとに分けられない

**設定 (`userConfig`) の値は、範囲ごとには持てない。** 「このプロジェクトだけ `maxLevel` を high にする」はできない。

- 値は、ユーザーの設定 (`~/.claude/settings.json`) の `pluginConfigs` に保存される ([Plugin manifest reference](https://code.claude.com/docs/en/plugins-reference#where-values-are-stored))
- `pluginConfigs` は、ユーザーの設定と管理者の設定 (managed) からだけ読まれ、プロジェクト (`.claude/settings.json`) とローカル (`.claude/settings.local.json`) に書いても無視される。clone したリポジトリが、プラグインに値を渡せないようにするため ([Settings reference の `pluginConfigs`](https://code.claude.com/docs/en/settings-reference#pluginconfigs))
- そのため、どの範囲で入れても、設定の値はすべてのプロジェクトで同じになる。プロジェクトごとに変えたいときは、プロンプトでレベルを指定する (上の「使い方」の表)

## エフォートの決め方

プロンプトを送ると、次の順で決める。決めたエフォートは、そのターンの最後まで変えない (再読み込みをはさんでも同じ)。

1. プロンプトでレベルを指定していれば、そのレベル (判定役のモデルは呼ばない)
2. 「じっくり」「正確に」「急いでない」などの丁寧さの指示があれば、xhigh (判定役のモデルは呼ばない)
3. 直近 12 件の会話の抜粋とプロンプトを、判定役の小さなモデル (既定は Haiku) に渡し、low・medium・high・xhigh のどれかを選ばせる
4. 判定が medium 以上なら、そのまま使う。low なら、次をすべて満たすときだけ low にし、それ以外は medium に留める
   - プロンプトが短い (既定は 120 文字以下)、または「ざっくり」「とりあえず」などの指示がある
   - 画像などの添付が無い (判定役には添付を渡していないため、短い文に画像が付くと作業の重さを読み違える)

判定役に渡す基準の目安は次のとおり。

| エフォート | 目安                                                                        |
| ---------- | --------------------------------------------------------------------------- |
| low        | 答えが直前の会話にある短い確認、コマンドを 1 つ流す、作業の済んだ PR の作成 |
| medium     | 仕様書・設計書・Issue に沿った実装、読み終えたファイルの修正、テストを足す  |
| high       | 前提の情報が無い領域での最初の依頼、原因の分からない不具合の調査            |
| xhigh      | 仕様や設計の詰め、セキュリティ、データの移行、元に戻せない操作              |

### 対象外

- **サブエージェント:** サブエージェントの定義 (frontmatter の `effort`) か、環境変数 `CLAUDE_CODE_SUBAGENT_EFFORT` で決まる
- **スラッシュコマンド:** スキルの frontmatter に書いた `effort` を優先し、直前の判定も引き継がない
- **利用者以外から来たプロンプト** (バックグラウンドのタスクの通知など): 判定せず、利用者の直前の判定を引き継ぐ
- **セッションのエフォートが `max` か数値のとき:** 人が意図して決めたものとして触らない
- **セッションのエフォートが無いとき** (エフォートを取らないモデル、`CLAUDE_CODE_EFFORT_LEVEL` が `unset`・`auto`): 触らない
- **メタのプロンプト** (利用者には打ったとおりに見えないプロンプト) で始まるターン: 触らず、直前の判定も引き継がない
- **どのプロンプトから始まったか分からないターン:** 触らない (下の「ターンの途中で打ったプロンプト」)
- 判定に失敗したとき (エラー、時間切れ、返答が読めない): エフォートを変えない

### ターンの途中で打ったプロンプト

作業中 (ターンの途中) に打ったプロンプトは、今のターンに入るか、今のターンが終わった後に自分のターンを始めるかが、打った時点では分からない。そのため、次のように扱う。

- 判定は、打ったときに行う
- 後で自分のターンを始めたら、本文が同じターンに、その判定を使う
- 今のターンに入ったときは、今のターンのエフォートを変えない (決めたエフォートはターンの最後まで変えないため)。その判定は使われずに捨てられる

## 表示

ステータスライン ([`statusLine`](https://code.claude.com/docs/en/statusline) の出力) の 1 行目の末尾に、今のエフォートを足す。ターンの最初のリクエストで書き換わる。セッションを始めてから最初のプロンプトを送るまでは、何も足さない (下の「限界」)。

```text
[Opus 5.5] 📁 my-project | 🌿 main | effort high (auto) | 未経験領域の設計 | 判定 1.2s
```

| 表示                | 意味                                                                                       |
| ------------------- | ------------------------------------------------------------------------------------------ |
| `(explicit)`        | プロンプトでレベルを指定した                                                               |
| `(auto)`            | このプラグインが決めた                                                                     |
| `(session)`         | 書き換えず、セッションの設定 (`/effort`) のまま。エフォートが無ければ `default`            |
| `判定 1.2s`         | 判定役のモデルにかかった時間。プロンプトが会話に入るまでの待ち時間に、そのまま上乗せされる |
| `→ medium に留めた` | 判定は low だったが、条件を満たさないので medium にした                                    |
| `carried over`      | タスクの通知などで始まったターンで、直前の判定を引き継いだ                                 |

レベルは色で分ける (low は緑、medium は水色、high は黄、xhigh は紫)。

会話の中にも、薄い字でログを出す。

- `[effort-router] judge: low (直前の内容への短い確認) → low · 1082ms`: 判定役の答えと、最終的なエフォート
- `[effort-router] explicit: low · judge skipped`: プロンプトの指定や丁寧さの指示で決め、判定役を呼ばなかった
- 末尾の `(queued)`: ターンの途中で打ったプロンプトの判定。今のターンのエフォートは変えず、そのプロンプトが自分のターンを始めたときに使う

エフォートを書き換えたターンの最初のリクエストで、キャッシュから読んだトークン数と新しく書いたトークン数を、debug log (`claude --debug`) にだけ出す (`[effort-router] step 0 at high: cache read 252596, write 55`)。read が 0 に近く write が大きければ、キャッシュが外れている。

## 設定

プラグインを有効にするときに聞かれ、あとから `/config` で変えられる ([User configuration](https://code.claude.com/docs/en/plugins-reference#user-configuration))。値は `settings.json` の `pluginConfigs` に保存される。

| 設定               | 既定値  | 内容                                                                     |
| ------------------ | ------- | ------------------------------------------------------------------------ |
| `judgeModel`       | `haiku` | 判定役のモデル。エイリアスかモデル ID                                    |
| `maxLevel`         | `xhigh` | 自動で選ぶエフォートの上限。指定や判定がこれを超えたら下げる             |
| `shortPromptChars` | `120`   | low に下げてよい、短いプロンプトの文字数                                 |
| `judgeTimeoutMs`   | `4000`  | 判定を待つ上限 (ミリ秒、500〜30000 の整数)。超えたらエフォートを変えない |
| `statusLine`       | `true`  | ステータスラインに表示する                                               |
| `log`              | `true`  | 判定のログを会話に、キャッシュのログを debug log に出す                  |

- 文字数 (`shortPromptChars`、送るデータの上限) は、UTF-16 の単位で数える。多くの漢字・かなは 1 文字で 1、絵文字などは 1 文字で 2 になる
- 形の違う値や範囲の外の値 (整数でない `judgeTimeoutMs` など) は、既定値として扱う
- 値はすべてのプロジェクトで共通 (上の「設定の値は範囲ごとに分けられない」)

## 使える環境

- **Claude Code v2.1.287 以降** (mod が動く版)。動作を確かめたのは v2.1.334
- **エフォートを変えてもキャッシュが残る環境で使う。** 次の条件を満たさない環境では、エフォートを変えるたびにキャッシュが外れ、かえって費用が増える
  - モデル: Fable 5.1 以降、Opus 5.5、Sonnet 5.5、Haiku 5.5
  - 認証: API キーか Claude のサブスクリプション
  - Amazon Bedrock、Google Cloud の Agent Platform、Claude apps gateway を使っていない。`CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS` を設定していない。組織が HIPAA の構成でない
- 環境変数 `CLAUDE_CODE_EFFORT_LEVEL` を設定していると、そちらが優先され、このプラグインの切り替えは効かない

## 使う能力

mod はサンドボックスに入っておらず、`$` を通して利用者の権限で動く。このプラグインが使うのは次の能力だけ (`scripts/mod-capabilities.json` の一覧と同じ。CI が `claude plugin validate` の結果と照らし合わせる)。

| 能力               | 使い方                                                               |
| ------------------ | -------------------------------------------------------------------- |
| `clock.now`        | 判定役にかかった時間を測る                                           |
| `model.complete`   | 判定役のモデルを呼ぶ (下の「費用と送るデータ」)                      |
| `session.messages` | 判定役に渡す、直近の会話を読む                                       |
| `state.get`        | 待っている判定、今のターンの判定、引き継ぐレベル、表示する内容を読む |
| `state.set`        | 同じものを書く。再読み込みで消えないよう、セッションの状態に置く     |
| `ui.log`           | 判定のログを会話に、キャッシュのログを debug log に出す              |

ファイル、プロセス、通信 (`$.http`)、環境変数は使わない。

## 費用と送るデータ

- 判定役のモデルを呼ぶたびに、そのリクエストの分の利用量がかかる (セッションと同じ認証で、セッションの利用量に数えられる。`/usage` で mod の分を確かめられる)。呼ぶのは、利用者が打ったプロンプト 1 つにつき多くて 1 回。レベルの指定や丁寧さの指示があるとき、スラッシュコマンド、利用者以外から来たプロンプトでは呼ばない
- 判定役に送るのは、直近 12 件の会話の抜粋 (1 件 600 文字まで、全体で 6,000 文字まで) とプロンプト (4,000 文字まで)。ツールは名前と回数だけを送り、入力や結果は送らない
- 送り先は、セッションと同じ提供元のモデル (Amazon Bedrock・Google Cloud を使っているなら、そちらのモデル)。ほかのサービスには送らない

## 限界

- 判定役は確信度を返さないため、low への下げすぎを機械的な条件 (短さ、添付) で抑えている。判定がずれることはある
- レベルの名前について話しているだけのプロンプト (「low で作業したらどうなる？」) も、指定として読むことがある
- **判定に約 1 秒 (時間切れまで最大 `judgeTimeoutMs`) かかり、その間、プロンプトが会話に表示されない。** 判定が終わってからプロンプトが会話に入り、作業が始まる
- **プロンプトインジェクションで、エフォートが最大 `maxLevel` まで上がりうる。** 会話や読んだファイルに、判定役を操る文言が入りうるため。上限は `maxLevel` で決まり、判定役が `max` を選ぶことはない (読まない)。費用を抑えたいときは `maxLevel` を下げる
- **判定役の理由 (ステータスラインとログ) に、偽の文言が出うる。** 同じく判定役を操られたとき。制御文字は除き、40 文字までに切るが、文言そのものは確かめられない
- 文字数は UTF-16 の単位で数える (上の「設定」)
- セッションのエフォートを起動の時点で読む手段が無いため、最初のプロンプトを送るまで、ステータスラインには何も足さない
- ターンの途中で打ったプロンプトを、ほかの hook が本文を書き換えてから会話に入れたときは、そのターンと結び付けられず、エフォートを変えない
- mod の API は、Claude Code の今後の版で変わることがある

## 構成

| ファイル                 | 役割                                                                                      |
| ------------------------ | ----------------------------------------------------------------------------------------- |
| `hooks/register.tsx`     | mod の入口。プロンプトの受け取り、ターンとの結び付け、エフォートの書き換え、表示          |
| `hooks/policy.ts`        | 判定の本体 (入出力の無い関数だけ)。判定役への基準もここにある                             |
| `hooks/turns.ts`         | プロンプトとターンの結び付け、ステップのエフォート、表示の組み立て (入出力の無い関数だけ) |
| `types/index.d.ts`       | `$.state` に置く値と、判定の型                                                            |
| `tests/policy.test.ts`   | 判定の回帰テスト (`claude plugin test`)                                                   |
| `tests/turns.test.ts`    | ターンとの結び付けと表示の回帰テスト                                                      |
| `tests/register.test.ts` | mod 全体をエンジンの代わりの hook の上で動かす回帰テスト                                  |

## 参考資料

- [Mods overview](https://code.claude.com/docs/en/mods): mod の仕組みと導入
- [Plugin manifest reference](https://code.claude.com/docs/en/plugins-reference): `userConfig` (設定) の書き方
- [How Claude Code uses prompt caching](https://code.claude.com/docs/en/prompt-caching): エフォートやモデルを変えたときのキャッシュ (「Changing effort level」「Switching models」)
- [Model configuration](https://code.claude.com/docs/en/model-config): エフォートの段階と、モデルがステップごとに考える量を決める仕組み
- [Customize your status line](https://code.claude.com/docs/en/statusline): ステータスラインの設定
- [Skills](https://code.claude.com/docs/en/skills) と [Subagents](https://code.claude.com/docs/en/sub-agents): frontmatter の `effort`
- [Environment variables](https://code.claude.com/docs/en/env-vars): `CLAUDE_CODE_EFFORT_LEVEL`、`CLAUDE_CODE_SUBAGENT_EFFORT`
- [Effort (Claude API)](https://platform.claude.com/docs/en/build-with-claude/effort) と [Prompt caching (Claude API)](https://platform.claude.com/docs/en/build-with-claude/prompt-caching): API での effort と、キャッシュが無効になる条件
