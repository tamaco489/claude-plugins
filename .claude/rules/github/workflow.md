# コミットと PR

## コミットメッセージ

```text
<type>: <subject> (<スコープ>)

<本文>
```

- type は gh-flow の [commit-types.md](../../../plugins/gh-flow/rules/commit-types.md) に従う
- スコープはプラグイン名 (`gh-flow`、`aws-guard`) にする。リポジトリ全体に関わる変更 (`CLAUDE.md`、`.claude/`、`docs/`、`marketplace.json`) は `repo` にする
- **Issue 番号は付けない。** このリポジトリは Issue を使わない
- 本文は「何が問題だったか → どう変更したか」の順で書く
- 関係のない変更を 1 つのコミットに混ぜない。1 つのファイルに複数の変更が混ざっていても、内容ごとに分ける

## ブランチと PR

- `main` へ直接コミットしない。ブランチを切り、PR を出してマージする
- ブランチ名は `<type>/<内容>` (例: `feat/gh-flow-options`)
- PR のアサイニーは `tamaco489` にする
- コミットと PR の作成は、ユーザーに頼まれたときだけ行う。マージはユーザーが行う
