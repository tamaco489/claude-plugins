# claude-plugins

tamaco489 の Claude Code プラグインのマーケットプレイス。使う人向けの説明は [docs/README.ja.md](docs/README.ja.md) にある。

> [!IMPORTANT]
>
> - **汎用的なものだけを置く。** 特定のプロジェクト固有の設定・ルール・値を入れない
> - **ここで定義しているプラグインを、このリポジトリでは有効にしない。** 試すときは `--plugin-dir` で一時的に読み込む

## 規約

規約は `.claude/rules/` に、責務ごとのサブディレクトリに分けて置く。新しい規約を足すときも、合うサブディレクトリに置き、この表に足す。

| ファイル                               | 内容                                                                  |
| -------------------------------------- | --------------------------------------------------------------------- |
| `.claude/rules/plugin/design.md`       | プラグインの作り方 (汎用に保つ、このリポジトリで有効にしない、構成)   |
| `.claude/rules/plugin/testing.md`      | プラグインの動作確認 (`--plugin-dir`、`claude plugin validate`)       |
| `.claude/rules/code/python.md`         | Python の書き方 (実行環境、hook の入出力、書き方、静的検査、テスト)   |
| `.claude/rules/code/mod.md`            | mod (TypeScript の hooks module) の書き方、テスト、検査               |
| `.claude/rules/docs/readme.md`         | ドキュメントの置き場所と言語 (`docs/` の README は日英を揃える)       |
| `.claude/rules/docs/markdown.md`       | Markdown の検査 (markdownlint-cli2、prettier)                         |
| `.claude/rules/github/workflow.md`     | コミットメッセージ、ブランチ、PR                                      |
| `.claude/rules/github/dependencies.md` | CI の道具の版 (Renovate、自動マージの条件) と Python の脆弱性の知らせ |

## エージェント

決まった種類の作業は、メインのセッションで書かずに `.claude/agents/` のエージェントに任せる。

| エージェント    | 任せる作業                                                                                   |
| --------------- | -------------------------------------------------------------------------------------------- |
| `python-author` | プラグインの Python (hooks のスクリプトと `hooks.json`、スキルの補助スクリプト) を書く・直す |
| `mod-author`    | プラグインの mod (TypeScript の hooks module) を書く・直す                                   |
