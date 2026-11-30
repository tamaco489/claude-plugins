## GitHub の運用 (gh-flow)

コミット・Issue・PR は gh-flow プラグインの規約に従う。規約は gh-flow のスキルが実行時に読み込む。

| 作業                      | スキル                           |
| ------------------------- | -------------------------------- |
| コミットから PR まで      | `/gh-flow:smart-commit`          |
| メイン Issue とサブ Issue | `/gh-flow:create-release-issues` |
| リリース PR               | `/gh-flow:create-release-pr`     |
| ラベルの GitHub への反映  | `/gh-flow:sync-labels`           |

- 規約に合わない操作は gh-flow の hooks が拒否する
- ラベルの一覧は `.claude/rules/github/labels.md` に置く
- リリースブランチを使うかは `.claude/gh-flow.json` の `release_branch` で決める。`false` ならリリース PR は使わない
- PR のブランチに push したら、毎回バックグラウンドのエージェントに CI を監視させる。サブエージェントが作業用のコピー (`.claude/worktrees/`) で PR を作ったら、報告を受けたあとに片付ける (gh-flow の `rules/after-push.md`)
- 直下に新しい領域 (ディレクトリ、CI、CD) を追加したら `/gh-flow:setup` を実行する
