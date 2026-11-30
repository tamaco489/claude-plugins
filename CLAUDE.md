# claude-plugins

tamaco489 の Claude Code プラグインのマーケットプレイス。使う人向けの説明は [docs/README.ja.md](docs/README.ja.md) にある。

## このリポジトリの方針

> [!IMPORTANT]
> **このリポジトリには、どのプロジェクトでも使える汎用的なものだけを置く。** 特定のプロジェクト固有の設定・ルール・値 (ラベル名、レシピ名、スクリプト名、CI の確認項目など) を入れない。

- プロジェクトごとに違うものは、プロジェクト側の設定ファイル (`.claude/gh-flow.json` など) か規約 (`CLAUDE.md`、`.claude/rules/`) で受け取る形にする
- プロジェクトでの運用をプラグインに取り込むときは、固有の値が残っていないかを確かめてから入れる。例やサンプルの値も、一般的な名前に置き換える

## 開発

ローカルのディレクトリを直接読み込んで試す。セッション中にファイルを変更したら `/reload-plugins` で反映する。

```sh
claude --plugin-dir ~/src/github.com/tamaco489/claude-plugins/plugins/<名前>
```

マニフェストを検査する。

```sh
claude plugin validate .
claude plugin validate plugins/<名前>
```

- プラグインは 1 つの関心に 1 つにし、`plugins/<名前>/` に置いて `marketplace.json` に追記する。`docs/README.md` と `docs/README.ja.md` のプラグインの表にも足す
- プラグイン同士でファイルを共有しない。インストール時はプラグイン単位でキャッシュにコピーされ、`../` で外を参照できないため
- hooks から直接実行するスクリプトは実行権限を付ける。コミットの前に `git ls-files -s plugins/<名前>/hooks` でモードが `100755` であることを確かめる

## ドキュメント

- `docs/README.md` (英語) と `docs/README.ja.md` (日本語) は、内容を揃えて両方を更新する
- プラグインの README (`plugins/<名前>/README.md`) は日本語だけで書く

## コミットメッセージ

```text
<type>: <subject> (<スコープ>)
```

- type は gh-flow の [commit-types.md](plugins/gh-flow/rules/commit-types.md) に従う
- スコープはプラグイン名 (`gh-flow`、`aws-guard`) にする。リポジトリ全体に関わる変更 (`CLAUDE.md`、`docs/`、`marketplace.json`) は `repo` にする
- Issue 番号は付けない
