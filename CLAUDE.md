# claude-plugins

tamaco489 の Claude Code プラグインのマーケットプレイス。使う人向けの説明は [docs/README.ja.md](docs/README.ja.md) にある。

> [!IMPORTANT]
>
> - **汎用的なものだけを置く。** 特定のプロジェクト固有の設定・ルール・値を入れない
> - **ここで定義しているプラグインを、このリポジトリでは有効にしない。** 試すときは `--plugin-dir` で一時的に読み込む

## 規約

規約は `.claude/rules/` に、責務ごとのサブディレクトリに分けて置く。新しい規約を足すときも、合うサブディレクトリに置き、この表に足す。

| ファイル                               | 内容                                                                             |
| -------------------------------------- | -------------------------------------------------------------------------------- |
| `.claude/rules/plugin/design.md`       | プラグインの作り方 (汎用に保つ、このリポジトリで有効にしない、構成)              |
| `.claude/rules/plugin/testing.md`      | プラグインの動作確認 (`--plugin-dir`、`claude plugin validate`)                  |
| `.claude/rules/code/common.md`         | 言語を問わない書き方 (分岐、定数、関数と状態、構成、コメント)                    |
| `.claude/rules/code/security.md`       | 言語を問わないセキュリティ (外から来た値、正規表現、外部のコマンド、送るデータ)  |
| `.claude/rules/code/performance.md`    | 言語を問わない性能 (呼ばれる頻度、利用者が待つ経路、入力の長さ)                  |
| `.claude/rules/code/python.md`         | Python 固有の書き方 (実行環境、hook の入出力、型、静的検査、テスト)              |
| `.claude/rules/code/typescript.md`     | TypeScript 固有の書き方 (型、書き方、外から来た値、文字コード)                   |
| `.claude/rules/code/mod.md`            | mod (TypeScript の hooks module) の API、テスト、検査                            |
| `.claude/rules/docs/readme.md`         | ドキュメントの置き場所と言語 (`docs/` の README は日英を揃える)                  |
| `.claude/rules/docs/markdown.md`       | Markdown の検査 (markdownlint-cli2、prettier)                                    |
| `.claude/rules/github/workflow.md`     | コミットメッセージ、ブランチ、PR                                                 |
| `.claude/rules/github/dependencies.md` | CI の道具の版 (Renovate、自動マージの条件) と Python・npm の道具の脆弱性の知らせ |

## エージェント

決まった種類の作業は、メインのセッションで書かずに `.claude/agents/` のエージェントに任せる。

| エージェント      | 任せる作業                                                                                   |
| ----------------- | -------------------------------------------------------------------------------------------- |
| `python-author`   | プラグインの Python (hooks のスクリプトと `hooks.json`、スキルの補助スクリプト) を書く・直す |
| `mod-author`      | プラグインの mod (TypeScript の hooks module) を書く・直す                                   |
| `code-reviewer`   | 言語を問わない観点 (分岐、定数、セキュリティ、性能) でコードをレビューする                   |
| `python-reviewer` | Python 固有の観点でレビューする                                                              |
| `mod-reviewer`    | TypeScript と mod の API の観点でレビューする                                                |

コードを変えたら、書く側のエージェントの後に、`code-reviewer` と、言語に合わせて `python-reviewer` か `mod-reviewer` でレビューする。レビューのエージェントはファイルを変えず、指摘を返すだけにする。指摘を直すのは書く側のエージェント。
