# claude-plugins

tamaco489 の Claude Code プラグインのマーケットプレイス。使う人向けの説明は [docs/README.ja.md](docs/README.ja.md) にある。

> [!IMPORTANT]
>
> - **汎用的なものだけを置く。** 特定のプロジェクト固有の設定・ルール・値を入れない
> - **ここで定義しているプラグインを、このリポジトリでは有効にしない。** 試すときは `--plugin-dir` で一時的に読み込む

## 規約

| ファイル                       | 内容                                                                |
| ------------------------------ | ------------------------------------------------------------------- |
| `.claude/rules/plugins.md`     | プラグインの作り方 (汎用に保つ、このリポジトリで有効にしない、構成) |
| `.claude/rules/development.md` | 動作確認と検査 (`--plugin-dir`、`claude plugin validate`、lint)     |
| `.claude/rules/docs.md`        | ドキュメントの置き場所と言語 (`docs/` の README は日英を揃える)     |
| `.claude/rules/git.md`         | コミットメッセージ、ブランチ、PR                                    |
