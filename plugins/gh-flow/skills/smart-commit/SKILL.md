---
name: smart-commit
description: "git の差分を適切な粒度でグループ化し、コミットメッセージを生成してコミット・push・PR 作成まで行うスキル。「コミットして」「変更をコミットして push して」「PR 作成して」などのリクエストでトリガーする。"
---

# Smart Commit — 差分グループ化・自動コミットスキル

## 処理ステップ概要

| Step | 内容                   | 概要                                                             |
| ---- | ---------------------- | ---------------------------------------------------------------- |
| 1    | 差分の取得             | `git status` / `git diff` で変更ファイルを把握する               |
| 2    | ブランチ確認           | 現在のブランチから PR の base とテンプレートを決める             |
| 3    | グループ化             | 変更ファイルを機能・ディレクトリ・変更種別で適切にグループ化する |
| 4    | コミットメッセージ生成 | 規約に従い各グループのコミットメッセージを生成する               |
| 5    | コミット実行           | グループ単位で `git add` → `git commit` を順に実行する           |
| 6    | push                   | Bash の `git push` で現在のブランチを push する                  |
| 7    | PR 確認・作成 (任意)   | 既存 PR を確認し、なければテンプレートに従って作成する           |
| 8    | CI の監視              | PR があれば、バックグラウンドのエージェントに CI を監視させる    |
| 9    | 結果報告               | コミット数・push 結果・PR URL をユーザーに報告する               |

## 制約事項

> [!IMPORTANT]
>
> - **コミットは必ず 1 グループずつ順番に実行する** (並列実行禁止)
> - `.env` やシークレットを含む可能性があるファイルはコミット前にユーザーに確認する
> - **`main` へ直接コミット・push しない**

- コミットメッセージは `${CLAUDE_PLUGIN_ROOT}/rules/commit-types.md` と `${CLAUDE_PLUGIN_ROOT}/rules/commit-subject.md` に従う
- PR のタイトル・本文は `${CLAUDE_PLUGIN_ROOT}/rules/pr-description.md` に従い、本文は `${CLAUDE_PLUGIN_ROOT}/templates/PULL_REQUEST_TEMPLATE/` のテンプレートを埋める
- push には GitHub MCP の `push_files` ではなく Bash の `git push` を使う
- PR 作成は GitHub MCP (`create_pull_request`) を使う
- **PR には GitHub のラベルを付ける。** 実際に変更した領域すべてを選ぶ。複数で構わない (プロジェクトの `.claude/rules/github/labels.md`)

---

## 各ステップの詳細

### Step 1: 差分の取得

以下のコマンドで変更状況を把握する。

```bash
git status
git diff --stat HEAD
```

- 未追跡ファイル・変更済みファイル・削除済みファイルをすべて把握する
- 変更がない場合はスキルを中断してユーザーに報告する

### Step 2: ブランチ確認

```bash
git branch --show-current
```

現在のブランチから、PR の base と使うテンプレートを決める。

| 現在のブランチ           | PR の base       | テンプレート |
| ------------------------ | ---------------- | ------------ |
| `feature/sub-issue-N/…`  | リリースブランチ | `sub.md`     |
| `chore/issue-N/…` など   | `main`           | `single.md`  |
| `release/main-issue-N/…` | —                | —            |
| `main`                   | —                | —            |

**プロジェクトの `.claude/gh-flow.json` で `release_branch` が `false` なら、リリースブランチを使わない** (`${CLAUDE_PLUGIN_ROOT}/rules/issue.md`)。

```bash
cat .claude/gh-flow.json 2>/dev/null
```

- サブ Issue の作業も `<種別>/issue-<サブ Issue の番号>/…` のブランチで行い、base は `main`、テンプレートは `single.md` にする
- `sub-issue-` や `release/` のブランチにいる場合は、ブランチ名が規約に合わないことを伝え、切り直すかをユーザーに確認する

- **`main` の場合**: 「現在 `main` ブランチです。作業ブランチを切りますか？」と確認する。直接コミットはしない
- **リリースブランチの場合**: コミットと push は行うが、**PR は作成しない。** リリース PR は `/gh-flow:create-release-pr` スキルの担当 (`${CLAUDE_PLUGIN_ROOT}/rules/pr-description.md`)
- サブブランチの場合、base にするリリースブランチを次で探し、複数あるか見つからない場合はユーザーに確認する

```bash
git branch -r --list 'origin/release/*'
```

### Step 3: グループ化

変更ファイルを以下の優先順位でグループ化する。

**グループ化の基準:**

| 優先度 | 基準                   | 例                                       |
| ------ | ---------------------- | ---------------------------------------- |
| 1      | 論理的なまとまり       | 新機能 1 つ、バグ修正 1 つ、など目的単位 |
| 2      | ディレクトリのまとまり | `.claude/rules/` 配下の変更をまとめる    |
| 3      | 変更種別のまとまり     | 設定ファイル群、ドキュメント群など       |

**グループ化のルール:**

- 1 コミットに含めるファイルは「同じ目的・同じ文脈」のものに限る
- 関係のないファイルを 1 つのコミットに混在させない
- 1 ファイルのみの変更でもそのままグループ単体でコミットしてよい

グループ化の結果をユーザーに提示し、問題がなければ Step 4 へ進む。

**提示フォーマット:**

```text
以下のグループでコミットします。よろしいですか？

[グループ 1] #12 docs: README に開発環境の起動手順を追記 (repo)
  - README.md

[グループ 2] #12 chore: Claude Code で許可するコマンドを追加 (claude)
  - .claude/settings.json
```

### Step 4: コミットメッセージ生成

`${CLAUDE_PLUGIN_ROOT}/rules/commit-subject.md` の形式でメッセージを生成する。

```text
#<Issue 番号> <type>: <subject> (<スコープ>)

<本文>
```

- **Issue 番号と本文は必須。** 対応する Issue が無い場合は先に Issue を作成する
- 本文は「何が問題だったか → どう変更したか」の順で書く
- type は `${CLAUDE_PLUGIN_ROOT}/rules/commit-types.md`、スコープはプロジェクトの `.claude/rules/github/labels.md` から選ぶ。選び方は `${CLAUDE_PLUGIN_ROOT}/rules/labels.md` に従う

> [!NOTE]
>
> 規約に合わないメッセージは、このプラグインの PreToolUse フック (`hooks/check.py` が流す `_commit_message.py`) が拒否する。
> 拒否されたら書き直して再実行する。

### Step 5: コミット実行

グループ単位で順番にコミットする。

```bash
git add <対象ファイル...>
git commit -m "$(cat <<'MSG'
#<Issue 番号> <type>: <subject> (<スコープ>)

<本文>
MSG
)"
```

**注意事項:**

> [!IMPORTANT]
>
> - `git add -A` や `git add .` は使わず、ファイルを明示的に指定する
> - コミット前に `.env` やシークレットらしいファイルが含まれている場合はユーザーに確認する

### Step 6: push

全コミット完了後、Bash で push する。

```bash
git push origin <current-branch>
```

作業ブランチの初回 push では `-u` を付ける。

> [!NOTE]
>
> force push は行わない。

### Step 7: PR 確認・作成 (任意)

push 完了後、GitHub MCP (`list_pull_requests`) で現在のブランチの PR が既に存在するか確認する。

```text
既存 PR あり → PR の URL をユーザーに報告して終了 (新規作成しない)
既存 PR なし → 「PR を作成しますか？ (y/n)」とユーザーに確認する
```

**No** の場合は Step 8 を飛ばして Step 9 へ進む。

**Yes** の場合は GitHub MCP (`create_pull_request`) で PR を作成する。

- base は Step 2 で決めたブランチにする
- タイトルは `${CLAUDE_PLUGIN_ROOT}/rules/pr-description.md` の 3 形式から、ブランチに対応するものを選ぶ
- 本文は Step 2 で決めたテンプレートを読み、その見出し構成のまま埋める。埋められない項目とコメント (`<!-- -->`) は削除する
- `create_pull_request` はラベルとアサイニーを受け取らないため、作成後に `gh pr edit <番号> --add-label "<ラベル>,<ラベル>" --add-assignee "@me"` で付ける。
  **Step 1 で把握した変更ファイルのパスから領域を割り出す。** 対応する Issue のラベルより、実際に変更した範囲を優先する
- **GitHub 上に無いラベルを渡すとエラーになる。** その場合は `/gh-flow:sync-labels` スキルで同期してからやり直す
- 本文の「関連 Issue」には `Closes #<Issue の番号>` を書く。リリースブランチを使わないプロジェクトでは、サブ Issue の番号を書く
- PR の URL と付けたラベルをユーザーに報告する

### Step 8: CI の監視

**PR がある (既存、または Step 7 で作成した) なら、毎回 CI の監視を始める。** 手順は `${CLAUDE_PLUGIN_ROOT}/rules/after-push.md` に従う。

- Agent ツールでバックグラウンドのエージェントを起動し、監視を待たずに Step 9 へ進む
- プロジェクトの `CLAUDE.md` と `.claude/rules/` に CI の確認項目があれば、エージェントへの依頼に含める
- 結果が届いたらユーザーに伝える

**このスキルを作業用のコピー (`.claude/worktrees/`) の中で実行した場合は、** 報告を受け取ったメインのセッションが、`after-push.md` の手順で作業用のコピーを片付ける。

### Step 9: 結果報告

以下をユーザーに報告する。

- 作成したコミット数とその一覧 (hash・メッセージ)
- push 先のブランチ名
- PR URL (作成した場合のみ)
- CI の監視を始めたか
- エラーが発生した場合はその内容と原因
