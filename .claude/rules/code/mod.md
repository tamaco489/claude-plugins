# mod (TypeScript の hooks module) の書き方

Claude Code の mod は、TypeScript で書く hooks module を持つプラグイン。Python の hook (`code/python.md`) では届かないところ (モデルへのリクエストの書き換え、ステータスラインの描画など) に使う。
仕組みは公式の [Mods overview](https://code.claude.com/docs/en/mods) にある。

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
- 同じプラグインのファイルは `import ... from './policy.ts'` のように拡張子まで書く。`claude plugin validate` は拡張子についての警告 (TS5097) を出すが、読み込みには影響しない
- `.claude-plugin/types/` は、Claude Code が mod を読み込んだときに型の宣言を置く場所。版ごとに変わるので、git には入れない (`.gitignore`)
  - clone したばかりのときは無いので、エディタが `claude-code` や `claude-code/testing` を見つけられない。対話のセッションで 1 回読み込むと置かれる (`claude --plugin-dir plugins/<名前>`)
  - `claude -p` では置かれない。`claude plugin validate` と `claude plugin test` は、この型が無くても動く
- API の型と説明は、`plugin-authoring` スキルを読み込むと書き出される `claude-code.d.ts` にある。使う関数やイベントは、そこで確かめてから書く

## 書き方

- **落ちても利用者の作業を止めない。** 判定に失敗したら何も変えずに通す。止める必要の無い hook (`prompt.submit` など) には `.catch` を付け、`next(e)` を返す
- **設定 (`userConfig`) は、読んだところで形を確かめる。** 形の違う値は既定値に戻す (`readConfig()`)。`userConfig` の書き方は [Plugin manifest reference](https://code.claude.com/docs/en/plugins-reference#user-configuration) にある
- プロジェクト固有の値を入れない (`plugin/design.md`)。変えたい値は `userConfig` にする
- 定数・コメント・分岐の書き方は、Python と同じ考えに従う (`code/python.md` の「定数」「分岐の書き方」「docstring とコメント」)。コメントは日本語で「なぜ」を書く
- **ログは、プロンプトが会話に入った後に書く。** `prompt.submit` で `next(e)` の前に `$.ui.log` を書くと、プロンプトより上に置かれて見落としやすい
- ステータスの表示には `$.ui.status` ではなく `ui.render` を使う。`$.ui.status` は先頭に「⚠ <プラグイン名>:」が付き、見た目を変えられない

## テスト

- 判定の本体は `tests/*.test.ts` で確かめる (`import { describe, expect, test } from 'claude-code/testing'`)
- **テストは、リポジトリ直下の `tests/` ではなく、プラグインの中の `tests/` に置く。** `claude plugin test` は、プラグインのフォルダの中の `*.test.ts` だけを流し、そのフォルダからプラグインを読み込むため。Python のテストが直下にあるのは、hook を別のプロセスで起動し、共有の部品 (`tests/_support.py`) を使う作りだから
- Python の hook と同じく、変えるものと変えないものの両方、誤検知しやすい入力、壊れた設定を試す
- 足したテストが不具合を見つけられるかを、コードを一時的に壊して確かめる

## 検査

`scripts/check-mods.sh` が、`plugins/*/hooks/hooks.json` に `modules` を書いたプラグインを検査する。

| 検査                     | 確かめること                                  |
| ------------------------ | --------------------------------------------- |
| `claude plugin validate` | マニフェスト、`userConfig`、hooks module の型 |
| `claude plugin test`     | `tests/` の回帰テスト                         |

| 場面                   | 呼び出し元                                            |
| ---------------------- | ----------------------------------------------------- |
| 手元で流す             | `scripts/check-mods.sh` を直接実行                    |
| `git commit` の前      | `.githooks/pre-commit` (`.ts`・`.tsx` などを含むとき) |
| PR と `main` への push | CI (`.github/workflows/ci-mods.yaml`)                 |

- CI で使う Claude Code の版は `ci-mods.yaml` の `CLAUDE_CODE_VERSION` で固定する。mod の API は版で変わるため。版は Renovate が上げる (`github/dependencies.md`)
