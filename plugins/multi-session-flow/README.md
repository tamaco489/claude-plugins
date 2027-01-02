# multi-session-flow

複数の Claude Code のセッションに役割を分け、Issue から PR までを続けて進めるプラグイン。役割の型はプラグインが持ち、セッションの数と割り当てはプロジェクトごとに決める。

## 使い方

1. プラグインを導入する (導入の手順は [リポジトリの README](../../docs/README.ja.md) を参照)
2. `/multi-session-flow:setup` を実行し、設定をプロジェクトに置く
3. 同じフォルダで、セッションの数だけ Claude Code を起動する
4. セッションごとに `/rename <名前>` と `/multi-session-flow:join` を実行する
5. 指揮のセッションに、やりたいことを伝える

会話が要約されたあとや、設定を変えたあとは、`/multi-session-flow:join` をもう一度実行する。

## スキル

| スキル                      | 内容                                                       |
| --------------------------- | ---------------------------------------------------------- |
| `/multi-session-flow:setup` | 設定と受け渡しのディレクトリを置く。体制を変えるときも使う |
| `/multi-session-flow:join`  | このセッションの役割を読み込む                             |

## 既定の体制

| セッション      | 役割                     | すること                                        |
| --------------- | ------------------------ | ----------------------------------------------- |
| `main-session`  | `conductor`              | ユーザーとのやり取り、割り当て、CI の監視       |
| `sub-session-A` | `implementer`            | worktree で実装し、レビューが通ったら PR を作る |
| `sub-session-B` | `reviewer`、`researcher` | push の前のレビュー。空いた時間に次の実装の調査 |

流れとセッションの間の決まりは [rules/flow.md](rules/flow.md)、役割は [roles/](roles/) にある。

## カスタマイズ

`.claude/multi-session-flow.json` で、セッションと役割を決める。次は、実装を 2 つに増やし、調査を分けた例。

```json
{
  "merge": "user",
  "state_dir": "tmp/sessions",
  "sessions": {
    "main-session": { "roles": ["conductor"] },
    "sub-session-A": { "roles": ["implementer"] },
    "sub-session-B": { "roles": ["reviewer"] },
    "sub-session-C": { "roles": ["researcher"] },
    "sub-session-D": { "roles": ["implementer"] }
  }
}
```

| やりたいこと                     | 変える所                                                                     |
| -------------------------------- | ---------------------------------------------------------------------------- |
| セッションを増やす、減らす       | `sessions`                                                                   |
| 役割にプロジェクトの決まりを足す | `.claude/multi-session-flow/roles/<役割>.md` に、足すことだけを書く          |
| 新しい役割を作る                 | `.claude/multi-session-flow/roles/<新しい名前>.md` を置き、`sessions` で使う |
| 指揮のセッションにマージを任せる | `merge` を `conductor` にする                                                |

セッションの名前は、同じ端末のすべてのプロジェクトで共通になる。複数のプロジェクトで同時に使うときは、`<プロジェクト>-main` のように分ける。

## プロジェクト側に置かれるもの

| ファイル                             | 中身                                         | Git        |
| ------------------------------------ | -------------------------------------------- | ---------- |
| `.claude/multi-session-flow.json`    | セッションと役割、マージをだれが行うか       | 管理する   |
| `.claude/multi-session-flow/roles/`  | 役割への追記と、新しい役割                   | 管理する   |
| `tmp/sessions/` (`state_dir` の既定) | 進捗、指示、結果、レビュー、下書き、振り返り | 管理しない |

## 止められないもの

役割は文章での取り決めで、hook では止めない。守らせたい禁止事項は、プロジェクトの権限の設定 (`deny`) か hook でも止める。

## 必要なもの

- `git`、`gh`
- セッションどうしで連絡できる Claude Code (`SendMessage` と `ListAgents` が使えるもの)
