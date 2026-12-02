# mod (TypeScript の hooks module) の書き方

Claude Code の mod は、TypeScript で書く hooks module を持つプラグイン。Python の hook (`code/python.md`) では届かないところ (モデルへのリクエストの書き換え、ステータスラインの描画など) に使う。
仕組みは公式の [Mods overview](https://code.claude.com/docs/en/mods) にある。

このファイルには、mod の API (イベント、`$`、状態、設定) の決まりを書く。**mod を書くときは、このファイルと合わせて次の 4 つも読む。**

| 規約                  | 中身                                                       |
| --------------------- | ---------------------------------------------------------- |
| `code/common.md`      | 分岐 (早期 return)、定数、関数と状態、構成、コメント       |
| `code/security.md`    | 外から来た値、正規表現、別の解釈器に渡す文字列、送るデータ |
| `code/performance.md` | 呼ばれる頻度、利用者が待つ経路、入力の長さ、測って確かめる |
| `code/typescript.md`  | TypeScript の型と書き方                                    |

> [!IMPORTANT]
> 最低限、次の 6 つは必ず守る。
>
> 1. **使うイベントと `$` の関数は、記憶で書かず、型の定義 (`claude-code.d.ts`) で確かめてから書く。** API は版で変わる
> 2. **落ちても利用者の作業を止めない。** 判定に失敗したら何も変えずに通す
> 3. **ターンをまたぐ値と、描画が読む値は `$.state` に置く。** モジュールの変数は、再読み込みのたびに消える
> 4. **頻度の高いイベント (`turn.step`、`ui.render`) では、対象外のものをすぐ通し、重い仕事をしない**
> 5. **モデルの呼び出しには、`timeoutMs`・`maxTokens`・中断の合図を付ける。** 返答は外から来た値として確かめる
> 6. **使う `$` の能力は最小にし、README に書く**

| プラグイン    | 入口                 | 本体                                       |
| ------------- | -------------------- | ------------------------------------------ |
| effort-router | `hooks/register.tsx` | `hooks/policy.ts` (入出力の無い判定の関数) |

## 構成

```text
plugins/<名前>/
  .claude-plugin/plugin.json   名前、説明、types、userConfig (設定)
  hooks/hooks.json             { "modules": ["./register.tsx"] }
  hooks/register.tsx           入口。export const register: Register = (on, options) => { ... }
  hooks/<本体>.ts              判定などの本体。`$` を使わない純粋な関数だけを置く
  types/index.d.ts             $.state に置く値の型 (使うときだけ)
  tests/<本体>.test.ts         回帰テスト (claude plugin test)
  tsconfig.json                エディタ向け。.claude-plugin/types を読む
```

- **入口は小さくし、判定の本体は `$` を使わない関数にする。** 本体だけをテストで直接呼べるようにするため (Python の hook の「入口と本体を分ける」と同じ考え)
  - 入口 (`register`) は、イベントをつなぎ、`$` を呼び、本体の関数を呼ぶだけにする
  - 表示用の値の組み立て、状態の移り変わり (次のエフォートを決める、など) も本体の関数にする
  - イベントごとの処理が長くなったら、名前の付いた関数に分ける
- 同じプラグインのファイルは、拡張子を書かずに import する (`import ... from './policy'`)。Claude Code は拡張子を補って探す。`.ts` まで書くと、`claude plugin validate` が型のエラー (TS5097) を出し、検査が失敗する
- `.claude-plugin/types/` は、Claude Code が mod を読み込んだときに型の宣言を置く場所。版ごとに変わるので、git には入れない (`.gitignore`)
  - clone したばかりのときは無いので、エディタが `claude-code` や `claude-code/testing` を見つけられない。対話のセッションで 1 回読み込むと置かれる (`claude --plugin-dir plugins/<名前>`)
  - `claude -p` では置かれない。`claude plugin validate` と `claude plugin test` は、この型が無くても動く
- **実行環境には Node も DOM も無い。** 外の世界には `$` を通してだけ触れる。`import()` を含む module は読み込まれず、文字列を渡す `eval` と `new Function` は例外になる

## API の確かめ方

- API の型と説明は、`plugin-authoring` スキルを読み込むと書き出される `claude-code.d.ts` (または、読み込んだプラグインの `.claude-plugin/types/claude-code/index.d.ts`) にある。2 万行を超えるので、使うイベントや関数の名前で検索して、その説明と例を読む (`'turn.step'`、`export type TurnStepInput` など)
- 公式の説明: [Mods overview](https://code.claude.com/docs/en/mods)、[Plugins reference](https://code.claude.com/docs/en/plugins-reference)
- 型の定義に無いもの、説明と食い違うものは使わない

## イベント

### 落ちたときの扱いと `.catch`

- **落ちても利用者の作業を止めない。** 判定に失敗したら何も変えずに通す
- hook が例外を投げると、その hook は飛ばされる。`next` を呼ぶ前に落ちれば下の hook が代わりに走り、呼んだ後なら、その結果が残る。そのため、止める必要の無い hook には `.catch` が無くてよい
- **止めることを目的にした hook (gate) には `.catch` を付け、失敗したときにどちらへ倒すかを決める。** 形は `next.called ? next(e) : <止める答え>`
- 失敗をログに残したいときは、止めない hook にも `.catch` を付けてよい。その場合も `next.called` を見る形にする

### 時間の上限

- hook の時間の上限は、自分のコードの時間だけで 10 秒 (`.catch` は 1 秒)。超えると、その hook は無かったものとして扱われる
- **`$` の呼び出しと `next` を待つ時間は、上限に数えない。** 自前の Promise を待つ時間と `$.clock.sleep` は数える
- そのため、`$.model.complete` などは自分で上限 (`timeoutMs`) を付けないと、際限なく待ちうる

### `prompt.submit`

- `next(e)` が返るまで、プロンプトは会話に入らない。**ここで待つ時間は、そのまま利用者の待ち時間になる** (`performance.md` の「利用者が待つ経路」)
- スラッシュコマンド (`e.command`)、メタのプロンプト (`e.isMeta`)、利用者以外から来たプロンプト (`e.origin.kind`) を、最初に見分けて通す
- 対象外のプロンプトで「何もしない」と決めたときも、その決定を後のイベント (`turn.step`) に伝える。伝えないと、前の決定が使われてしまう
- **ログは、プロンプトが会話に入った後 (`await next(e)` の後) に書く。** 前に書くと、プロンプトより上に置かれて見落としやすい (実際に使って確かめたこと)

### `turn.step`

- モデルへのリクエストのたびに呼ばれる。サブエージェントの分も含む。**いちばん頻度の高いイベントの 1 つ**
- async generator で書き、通すときは `return yield* next(e)` にする
- **サブエージェント (`e.agentId !== undefined`) は最初に通す**
- 書き換えは `next({ ...e, effort })` の形にする。書き換えは 1 ステップだけ効く
- 書き換えは 1 ステップだけ効くので、ターン全体を変えるには、毎ステップ書き換える。ターンの決定は `turn.start` で `$.state` に置き、`turnId` で照らし合わせて、毎ステップ読む。`turnId` はターンの中で変わらないので、ほかのターンの値を取り違えず、再読み込みの後も同じ決定を使える

### `ui.render`

- 入力が変わるたび (StatusLine なら `text`、`isWorking`、`columns`、`maxRows`) と、読んだ `$.state` が書かれるたびに呼ばれる
- **描画の中では、`read($, atom)` で読んで値を組み立てるだけにする。** 書くのは別のイベントから行う (描画の中の `$.state.set` は拒否される)。モデル、プロセス、ファイルを呼ばない
- StatusLine は `e.props.text` だけを書き換える。`text` は `null` になりうる。描かれる行数は `maxRows` (最大 5) で切られる
- ステータスの表示には `$.ui.status` ではなく `ui.render` を使う。`$.ui.status` は先頭にプラグイン名が付き、見た目を変えられない
- 設定で表示を切ったときは、`on("ui.render", ...)` の登録そのものをしない (`register` の中の分岐で登録を外してよい)

## 状態

- **`register` は、再読み込み (ファイルの保存、`userConfig` の変更) のたびに走り直し、モジュールの変数 (クロージャの `let`) は消える**
- **ターンをまたぐ値と、描画が読む値は `$.state` (`atom`) に置く。** 1 回のイベントの中だけで使う一時的な値は、関数の中の `const` にする
- `$.state` に置く値の型は `types/index.d.ts` の `PluginState` に書く。`claude plugin validate` が、コードの読み書きと照らし合わせる
- **値の形を変えたら、`shape` の名前も変える** (`Shaped<T>` で宣言し、`atom(ref, initial, { shape: "band-2" })`)。古いコードが書いた値は再読み込みの後も残るため。`shape` が変わると、新しいコードは古い値を「無い」として読む
- **上書きするだけなら `$.state.set` を使う。前の値から作るときは、必ず `update` を使う。** `$.state.get` は 1 回の dispatch の中で同じ時点を読むため、`next` の後に読み直しても、自分が書いた値は見えない。`get` の後に `set` すると、古い値を書き戻したり、並んで動く別の dispatch の書き込みを消したりする。`update` は版を見て書き、外れたら読み直す
- 値が変わったときだけ書く。書くと、読んでいる描画がやり直しになる
- 会話の記録に残る状態 (`lasts: "transcript"`) と `$.session.append` の `data` には、秘密を入れない。モデルが会話の記録を読めるため

## 設定 (`userConfig`)

- `options` は `register` の最初に 1 回だけ読む。値が変わると再読み込みされる
- **読んだところで形を確かめる** (`readConfig()`)。形の違う値は既定値に戻す
  - 自分のプロパティかを `Object.hasOwn` で確かめる
  - 数値は、`plugin.json` の `min`・`max` と同じ範囲と、整数かどうかをコードでも確かめる
  - 文字列は、前後の空白を除き、長さに上限を付ける
- `userConfig` の書き方は [Plugin manifest reference](https://code.claude.com/docs/en/plugins-reference#user-configuration) にある。秘密を受け取る設定には `sensitive: true` を付ける
- プロジェクト固有の値を入れない (`plugin/design.md`)。変えたい値は `userConfig` にする

## モデルの呼び出し (`$.model.complete`)

- **`timeoutMs` (正の整数) と `maxTokens` を必ず付ける。** 時間は hook の上限に数えられず、費用にも上限が無いため
- **中断の合図 (`{ signal: next.signal }`) を渡す。** 利用者が中断したら、呼び出しも止める
- 結果は `isAnswered` と `reason` (`api-error`、`empty-reply`、`aborted`) で分ける。API 側の失敗では例外にならない。送る前に拒まれたとき (使えないモデル、不正な値) だけ例外になるので、`try` も残す
- `schema` は、使えない環境 (Bedrock、Vertex など) では無視される。プロンプトの中にも答えの形を書き、返答は自分で確かめる
- **返答は外から来た値として扱う** (`security.md` の「別の解釈器に渡す文字列」)
  - 決まった値の中にあるかを確かめる
  - 表示やログに出す前に、制御文字を除き、短く切る
  - 被害の上限は、モデルに頼らない検査 (上限の設定など) で決める
- 送るプロンプトの区切り (タグ) を、会話の抜粋などの外の値で偽れないようにする
- 返答は短い形 (短い JSON) にする。時間は出力の長さでほぼ決まる
- 呼ぶ回数は、利用者の操作 1 回につき決まった数までにする

## 会話の履歴 (`$.session.messages`)

- 結果は `"deny" in r` で、読めたかを確かめる
- `last` で件数を絞る。各メッセージには、ツールの結果の全文も入るので、件数が多いと重い
- 会話の抜粋をモデルに送るときは、件数と文字数に上限を付け、ツールの入出力を送らない。送るデータを README に書く

## ログ

- `$.ui.log` の行は会話に出るが、モデルには送られない。debug log と、`-p` や SDK の出力には残る
- 毎ターン出す細かいログは `$.ui.log(text, { to: "debug" })` にする
- ログと表示に、プロンプトや会話の本文、秘密を出さない

## 使う能力

- **mod はサンドボックスに入っていない。** `$` を通して、ファイル、プロセス、通信、秘密 (環境変数、設定) を、利用者の権限で使える。呼び出しに利用者への許可は出ない
- **使う `$` の能力は最小にする。** プラグインの README に、使う能力と、送るデータ・送り先・費用を書く
- **使ってよい能力の一覧を `scripts/mod-capabilities.json` に、mod ごとに書く。** `scripts/check-mods.sh` が、`claude plugin validate --json` の `uses` (`calls`、`events`、`env`、`hosts`、`registers`) と照らし合わせ、一覧の外を使っていたら失敗にする。ほかのプラグインの `$.state` を読み書きしていても、validate の出力に知らないキーが出ても (形が変わったとして) 失敗にする
- 新しい能力を使うときは、一覧と README の「使う能力」を同じ PR で変える。レビューで、その能力が本当に要るかを見る
- `claude plugin validate` の `calls:` の行に、使っている能力が出る。審査の手がかりになるが、安全の境界ではない

## 性能

`performance.md` の、mod での当てはめ。

| 観点               | mod での決まり                                                                                    |
| ------------------ | ------------------------------------------------------------------------------------------------- |
| 起動               | 読み込みはセッションと再読み込みのたびに 1 回だけ。Python のような起動や import の費用は無い      |
| `$` の呼び出し     | 1 回 0.1 ms 前後。回数は気にしなくてよい                                                          |
| 頻度の高いイベント | `turn.step` と `ui.render`。対象外をすぐ通し、モデル・プロセス・ファイルを呼ばない                |
| 利用者が待つ経路   | `prompt.submit` の `next(e)` の前と、`turn.step` の最初のステップ。モデルを待つと、そのまま遅れる |
| モデルの呼び出し   | 時間は出力の長さで決まる。省ける場合は先に省き、`timeoutMs` と中断の合図を付ける                  |
| 正規表現と定数     | モジュールの最上位で 1 回だけ作る                                                                 |

## テスト

- 判定の本体は `tests/*.test.ts` で確かめる (`import { describe, expect, test } from 'claude-code/testing'`)
- **テストは、リポジトリ直下の `tests/` ではなく、プラグインの中の `tests/` に置く。** `claude plugin test` は、プラグインのフォルダの中の `*.test.ts` だけを流し、そのフォルダからプラグインを読み込むため。Python のテストを直下に置く理由は `python.md` の「テスト」にある
- Python の hook と同じく、変えるものと変えないものの両方、誤検知しやすい入力、壊れた設定、外から来た値の想定外の形を試す
- 正規表現を変えたら、最悪の入力で時間を測るテストを足す (`performance.md`)
- 足したテストが不具合を見つけられるかを、コードを一時的に壊して確かめる

## 検査

`scripts/check-mods.sh` が、`plugins/` の `.ts`・`.tsx` と、`plugins/*/hooks/hooks.json` に `modules` を書いたプラグインを検査する。TypeScript の書き方の検査 (Biome、prettier) は `typescript.md` の「静的検査」にある。

| 検査                     | 確かめること                                                                                      |
| ------------------------ | ------------------------------------------------------------------------------------------------- |
| biome lint               | TypeScript の書き方 (`typescript.md`)                                                             |
| prettier                 | 整形                                                                                              |
| `claude plugin validate` | マニフェスト、`userConfig`、hooks module の型。警告として出る型のエラー (`error TS`) も失敗にする |
| 使う能力                 | `validate --json` の `uses` が `scripts/mod-capabilities.json` の一覧の中にあるか                 |
| `claude plugin test`     | `tests/` の回帰テスト                                                                             |

| 場面                   | 呼び出し元                                                                                |
| ---------------------- | ----------------------------------------------------------------------------------------- |
| 手元で流す             | `scripts/check-mods.sh` を直接実行 (`claude`、`npx`、`jq` が要る)                         |
| `git commit` の前      | `.githooks/pre-commit` (`.ts`・`.tsx`、`hooks.json`、`plugin.json`、検査の設定を含むとき) |
| PR と `main` への push | CI (`.github/workflows/ci-mods.yaml`)                                                     |

- 1 つが失敗しても残りを流し、最後に失敗したものをまとめて表示する
- **`claude plugin validate` は、型のエラーを警告として出すだけで、終了コードは 0 のまま。** そのため `check-mods.sh` が `--json` の出力から `error TS` を拾って失敗にする。表示の文言 (`error TS<番号>`) は版で変わりうるので、Claude Code の版を上げるときに確かめる
- validate は、プラグインの `tsconfig.json` を読まない (エンジンの strict の設定で検査する)。`tsconfig.json` は手元のエディタと `tsc` のためのもの
- CI で使う Claude Code の版は `ci-mods.yaml` の `CLAUDE_CODE_VERSION` で固定する。mod の API は版で変わるため。版は Renovate が上げる (`github/dependencies.md`)
