# gh-flow

コミット・Issue・PR の規約を hooks で検査し、作成をスキルで進めるプラグイン。

## 使い方

1. プラグインを導入する (導入の手順は [リポジトリの README](../../docs/README.ja.md) を参照)
2. `/gh-flow:setup` を実行し、ラベルの定義・テンプレート・CLAUDE.md の節をプロジェクトに置く
3. 直下に新しい領域 (コードを置くディレクトリ、`ci-*.yaml`、`cd-*.yaml`、`.vscode/`) を追加したら、`/gh-flow:setup` を再実行する。足りないラベルだけが提案される

## スキル

| スキル                           | 内容                                                                             |
| -------------------------------- | -------------------------------------------------------------------------------- |
| `/gh-flow:setup`                 | プロジェクトの状態を調べ、足りないラベル・テンプレート・CLAUDE.md の節を追加する |
| `/gh-flow:smart-commit`          | 差分をグループ化してコミットし、push と PR の作成まで行う                        |
| `/gh-flow:create-release-issues` | リリース単位のメイン Issue と、配下のサブ Issue を作成する                       |
| `/gh-flow:create-release-pr`     | リリースブランチを `main` へマージするリリース PR を作成する                     |
| `/gh-flow:sync-labels`           | labels.md のラベルの定義を GitHub のラベルに反映する                             |

## hooks

規約に合わない操作は PreToolUse で拒否し、やり直させる。

hook の入口は `hooks/check.py` の 1 本で、`python3 -E -s` で起動する。ツールに関係する検査だけを 1 つのプロセスで順に流し、1 つでも規約に合わなければ拒否する。拒否の理由が複数あれば、すべてをつないで返す。

| 検査 (`hooks/`)      | 検査する内容                                                            |
| -------------------- | ----------------------------------------------------------------------- |
| `_commit_message.py` | コミットメッセージの subject の形式 (type・スコープ・長さ) と本文の有無 |
| `_issue.py`          | Issue のタイトルの形式と、本文にテンプレートの見出しがあること          |
| `_pr.py`             | PR のブランチ名、タイトルの形式、base の向き、本文の見出し              |
| `_session_url.py`    | コミット・Issue・PR に Claude のセッション URL が含まれていないこと     |

- `_session_url.py` は、`--body-file` などで渡したファイルも見る。通常のファイルだけを、先頭の 1 MiB まで読む (デバイスや名前付きパイプは読まない)

| ツール                                                                                   | 流す検査                                      |
| ---------------------------------------------------------------------------------------- | --------------------------------------------- |
| `Bash`                                                                                   | コミットメッセージ、Issue、PR、セッション URL |
| `mcp__github__issue_write`                                                               | Issue、セッション URL                         |
| `mcp__github__create_pull_request`                                                       | PR、セッション URL                            |
| そのほかの `mcp__github__*`、Mermaid Chart の `create_pr` / `create_issue` / `push_file` | セッション URL                                |

### 止められないもの

- `_session_url.py` は、渡したファイルの先頭の 1 MiB より後ろを見ない。1 MiB より後ろにあるセッション URL と、1 MiB の境目で途切れる URL は見落とす
- hook が `hooks.json` の `timeout` (10 秒) を超えると、Claude Code は hook を打ち切り、ツールは止まらずに実行される ([Claude Code の hooks の Timeouts](https://code.claude.com/docs/en/hooks#timeouts))
- `_commit_message.py` は、ヒアドキュメントの開始 (`<<EOF`) を、クォートを見ずに探す。`-m` のメッセージに `<<EOF` のような文字列を書き、後ろのコマンドに同じ区切りの語のヒアドキュメントがあると、その本文をメッセージと取り違えることがある
- `_commit_message.py` は、ヒアストリングやパイプで標準入力に渡したメッセージ (`git commit -F - <<< 'bad'`、`echo bad | git commit -F -`) と、ファイルで渡したメッセージ (`-F m.txt`) を検査しない
- `_commit_message.py` は、git commit より前のヒアドキュメントからパイプで渡したメッセージ (`cat <<EOF | git commit -F -`) を検査しない
- `_commit_message.py` は、1 つの `-m` にヒアドキュメントと地の文を混ぜた形 (`-m "bad $(cat <<'EOF' ...)"`) では、値の全体をヒアドキュメントの本文として検査する (地の文は見ない)

## プロジェクト側に置かれるもの

| ファイル                                                   | 中身                                                               |
| ---------------------------------------------------------- | ------------------------------------------------------------------ |
| `.claude/gh-flow.json`                                     | 進め方の設定。`release_branch: false` でリリースブランチを使わない |
| `.claude/rules/github/labels.md`                           | そのプロジェクトのラベルの表。hooks と skills が実行時に読む       |
| `.github/ISSUE_TEMPLATE/` `.github/PULL_REQUEST_TEMPLATE/` | プラグインのテンプレートのコピー。GitHub の Web UI で使う          |
| `CLAUDE.md` の 1 節                                        | gh-flow の規約とスキルを使うことの案内                             |

## 進め方の選択

複数の PR にまたがる作業は、メイン Issue とサブ Issue に分ける。サブ PR の行き先は `.claude/gh-flow.json` で選ぶ。

| `release_branch`        | サブ PR の行き先                                       |
| ----------------------- | ------------------------------------------------------ |
| `true` または設定が無い | リリースブランチ。最後にリリース PR で `main` へ入れる |
| `false`                 | `main` へ直接。リリース PR は使わない                  |

詳細は [rules/issue.md](rules/issue.md) を参照。push したあとの CI の監視と、作業用のコピー (git worktree) の片付けは [rules/after-push.md](rules/after-push.md) に従う。

規約とテンプレートの原本はプラグインの `rules/` と `templates/` にある。hooks が検査する見出しとテンプレートを揃えるため、プロジェクト側のテンプレートは直接編集しない。

## 必要なもの

- `python3` (hooks の実行)
- `git`、`gh` (スキルの実行)
