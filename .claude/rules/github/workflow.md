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

## コミットの前の検査

`git commit` の前に、git の pre-commit フック (`.githooks/pre-commit`) が CI と同じ検査 (`scripts/check-python.sh`、mod を変えたときは `scripts/check-mods.sh`) を流す。
Python の検査は `.py`・`.md`・`pyproject.toml` を、mod の検査は `plugins/` の `.ts`・`.tsx`・`hooks.json`・`plugin.json` を含む commit だけで流す。

**clone したあとに 1 回だけ、フックを有効にする。** git はフックの場所をリポジトリに含めないため、clone ごとに必要になる。

```sh
git config core.hooksPath .githooks
```

- 有効になっているかは `git config --get core.hooksPath` で確かめる。`.githooks` と出なければ、上のコマンドを実行する
- 検査に失敗すると commit が止まる。表示された検査を直し、`git add` し直してから commit する
- **`git commit --no-verify` で検査を飛ばさない。** 直せない理由があるときは、commit せずにユーザーに伝える

## ブランチと PR

- `main` へ直接コミットしない。ブランチを切り、PR を出してマージする
- ブランチ名は `<type>/<内容>` (例: `feat/gh-flow-options`)
- PR のアサイニーは `tamaco489` にする
- コミットと PR の作成は、ユーザーに頼まれたときだけ行う。マージはユーザーが行う

## PR のレビュー

PR の会話のタブに `@claude` を含むコメントを書くと、Claude Code が PR をレビューし、結果をコメントで返す (`.github/workflows/claude-review.yaml`)。

- 動かせるのは、リポジトリの持ち主のコメントだけ
- 差分の行へのレビューコメントでは動かない。そのイベント (`pull_request_review_comment`) では PR の版の workflow が動き、同じリポジトリの枝の PR では秘密も渡るため (fork の PR には秘密が渡らない。`code/security.md`)
- fork の PR では動かない (action が拒む)
- レビューは `code-reviewer` と、言語に合わせて `python-reviewer` か `mod-reviewer` が行う。ファイルは変えない
- CI では、許可の一覧に無いものは拒否される (`code/security.md` の「CI の道具」)。そのため、手元のレビューと次が違う
  - 差分は `git diff main...HEAD` ではなく `gh pr diff` で読む
  - 検査のスクリプト (`scripts/check-python.sh`、`scripts/check-mods.sh`) は流さず、流していないと結果に書く。`tmp/` などにファイルを書いて試すこともしない
  - `.git/` の中と、作業ディレクトリの外は読めない
- 毎回の PR では動かない。Claude の利用枠 (サブスク) を使うので、レビューが欲しいときだけコメントする
- 認証には、secrets の `CLAUDE_CODE_OAUTH_TOKEN` (`claude setup-token` で作るトークン) を使う
