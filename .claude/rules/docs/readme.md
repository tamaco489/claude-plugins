# ドキュメント

| ファイル                      | 読む人                              | 言語       |
| ----------------------------- | ----------------------------------- | ---------- |
| `docs/README.md`              | プラグインを使う人                  | 英語       |
| `docs/README.ja.md`           | プラグインを使う人                  | 日本語     |
| `plugins/<名前>/README.md`    | プラグインを使う人                  | 日本語だけ |
| `CLAUDE.md`、`.claude/rules/` | このリポジトリを開発する人 (Claude) | 日本語だけ |

- `docs/README.md` と `docs/README.ja.md` は、内容を揃えて両方を更新する
- README には、使う人向けのこと (プラグインの一覧、導入、更新) だけを書く。開発の決まりは `.claude/rules/` に書く (`docs/markdown.md` の検査も通す)
- 直下には README を置かない。GitHub は `docs/README.md` をリポジトリのトップに表示する
