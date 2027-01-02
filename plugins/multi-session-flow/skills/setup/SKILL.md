---
name: setup
description: "複数のセッションの体制 (セッションの数、名前、役割、マージをだれが行うか) を、既定から変えるスキル。結果は Git で管理しない tmp/sessions/ に置く。「セッションを増やして」「役割を変えて」「マルチセッションの体制を変えて」などのリクエストでトリガーする。既定の体制のまま使うなら要らない。"
---

# Setup — 体制の変更

## 制約事項

- **ファイルの変更は、内容を提示して承認を得てから行う**
- 書くのは、メインのフォルダ (`git worktree list` の先頭) の `tmp/sessions/` だけにする。例外は、Step 3 の `.git/info/exclude`
- コミットも、ほかのセッションへの連絡もしない

## Step 1: 今の体制

`tmp/sessions/config.json` を読む。なければ、既定の `${CLAUDE_PLUGIN_ROOT}/templates/config.json` を読む。中身を見せ、変えたい所を聞く。すでに頼まれていれば聞かない。

変える所がなければ、`setup` は要らず、`/multi-session-flow:join` だけで始められると伝えて終わる。

## Step 2: 案

| 項目       | 値                                                                           |
| ---------- | ---------------------------------------------------------------------------- |
| `merge`    | `user` か `conductor`                                                        |
| `sessions` | セッションの名前と `roles` の対応。名前は `/rename` で付けるものと同じにする |

役割に足すことや、新しい役割があれば、`tmp/sessions/roles/<役割>.md` の案も作る。プラグインと同じ名前なら追記、ない名前なら新しい役割として読まれる。追記には、足すことと変えることだけを書く。

書く前に、次を確かめる。合わなければ書かずに伝える。

- `merge` が `conductor` なら、プロジェクトの規約がユーザーのマージを求めていない
- `conductor` は、ちょうど 1 つのセッションにある
- 1 つのセッションが `implementer` と `reviewer` を兼ねていない。自分の実装を自分でレビューすることになるため
- 役割の名前は英小文字、数字、`-` だけで、プラグインの `roles/` か `tmp/sessions/roles/` にファイルがある
- 名前は、同じ端末のほかのプロジェクトのセッションと重ならない。同時に使うなら、`<プロジェクト>-main` のように分ける

## Step 3: 書く

1. `git check-ignore -q tmp/sessions/x` を確かめる。対象外になっていなければ、`.git/info/exclude` に `/tmp/sessions/` を足す
2. `tmp/sessions/config.json` と、あれば `tmp/sessions/roles/` を書く

## Step 4: 報告

- 変えた所
- 次にやること: セッションごとに `/rename <名前>` のあと `/multi-session-flow:join` を実行する。参加済みのセッションも、もう一度 `join` する
