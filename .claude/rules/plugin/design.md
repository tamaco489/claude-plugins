# プラグインの作り方

## 汎用的なものだけを置く

> [!IMPORTANT]
> **このリポジトリには、どのプロジェクトでも使える汎用的なものだけを置く。** 特定のプロジェクト固有の設定・ルール・値 (ラベル名、レシピ名、スクリプト名、CI の確認項目など) を入れない。

- プロジェクトごとに違うものは、プロジェクト側の設定ファイル (`.claude/gh-flow.json` など) か規約 (`CLAUDE.md`、`.claude/rules/`) で受け取る形にする
- プロジェクトでの運用をプラグインに取り込むときは、固有の値が残っていないかを確かめてから入れる。例やサンプルの値も、一般的な名前に置き換える

## このリポジトリでは、ここのプラグインを有効にしない

> [!IMPORTANT]
> **このリポジトリで定義しているプラグインを、このリポジトリ自身では有効にしない。** `.claude/settings.json` の `enabledPlugins` で無効にしてある。`/plugin install` で入れたり、`true` に戻したりしない。

- プラグインは、利用するプロジェクトの規約を前提にしている。このリポジトリの規約 (`github/workflow.md`) とは合わず、例えば gh-flow の hook は Issue 番号の無いコミットを拒否する
- 開発中のプラグインが自分の編集を止めると、壊れたときに直せなくなる
- 動作を試すときは、`--plugin-dir` で一時的に読み込む (`plugin/testing.md`)

### 例外: effort-router

effort-router だけは、個人の設定 (`.claude/settings.local.json`。git の対象外) で有効にしてよい。

- 作業を止める hook を持たない (エフォートを書き換え、ステータスラインに表示するだけ)。このリポジトリの規約と合わずに編集を止める、ということが起きない
- 判定に失敗したときは何も変えないので、壊れても編集は続けられる
- 入れるときは `claude plugin install effort-router@tamaco489 --scope local` を使う。`.claude/settings.json` (共有の設定) の `false` は変えない

## 構成

- プラグインは 1 つの関心に 1 つにし、`plugins/<名前>/` に置く
- 追加したら、`.claude-plugin/marketplace.json` と、`docs/README.md`・`docs/README.ja.md` のプラグインの表に足す
- **プラグイン同士でファイルを共有しない。** インストール時はプラグイン単位でキャッシュにコピーされ、`../` で外を参照できないため
- コードは、言語を問わない規約 (`code/common.md`・`code/security.md`・`code/performance.md`) に従う
- hooks とスキルのスクリプトを Python で書くときは、さらに `code/python.md` に従う
- mod (TypeScript の hooks module) を書くときは、さらに `code/typescript.md` と `code/mod.md` に従う
- プラグインの README (`plugins/<名前>/README.md`) は日本語だけで書く
