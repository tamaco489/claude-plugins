# CI の道具の版と脆弱性

CI で使う道具の版は Renovate が自動で上げ、CI の Python と npm の道具の既知の脆弱性は、週に 1 回の workflow が知らせる。
プラグイン自体は標準ライブラリだけで動くため、依存パッケージは無い。ここで扱うのは CI の道具だけ。

## Renovate が上げるもの

設定は直下の `renovate.json` にある。

| 対象                                     | 置き場所                                                       | 版の書き方                                                         |
| ---------------------------------------- | -------------------------------------------------------------- | ------------------------------------------------------------------ |
| `actions/checkout`、`astral-sh/setup-uv` | `.github/workflows/*.yaml`                                     | SHA で固定し、版を行末のコメントに書く                             |
| `anthropics/claude-code-action`          | `.github/workflows/claude-review.yaml`                         | SHA で固定し、版を行末のコメントに書く                             |
| ruff、mypy                               | `scripts/check-python.sh` の `RUFF_VERSION`、`MYPY_VERSION`    | 直前の行に `# renovate:` の注釈                                    |
| CI の Python                             | `scripts/check-python.sh` の `MIN_PYTHON`                      | 直前の行に `# renovate:` の注釈                                    |
| CI の Claude Code (mod の検査)           | `.github/workflows/ci-mods.yaml` の `CLAUDE_CODE_VERSION`      | 直前の行に `# renovate:` の注釈                                    |
| Biome、prettier (mod の検査)             | `scripts/check-mods.sh` の `BIOME_VERSION`、`PRETTIER_VERSION` | 直前の行に `# renovate:` の注釈                                    |
| `biome.json` の `$schema` の版           | `biome.json`                                                   | Renovate の `customManagers:biomeVersions` が Biome の版にそろえる |

- `scripts/*.sh` と `.github/workflows/*.yaml` の版は、Renovate の customManagers (regex) で読む。読む範囲と形は `scripts/check-npm-vulns.py` とそろえてある。**版の変数を足すときは、直前の行に `# renovate: datasource=<datasource> depName=<名前>` を書く。** 注釈が無い変数は上げられない
- **Python は 3.12 系のパッチ版だけを上げる** (`allowedVersions`)。3.12 は「利用者の環境で動く最低の版」(`code/python.md`) で、上げるものではない
- action を足すときも、SHA で固定し、行末に `# v<版>` を書く。版のコメントが無い SHA は、Renovate が上げない
- VS Code で `renovate.json` を開くと、「スキーマを読み込めません。信頼されていません」と警告が出ることがある。VS Code のユーザー設定の `json.schemaDownload.trustedDomains` に `https://docs.renovatebot.com/` を `true` で足すと消える。エディタの設定なので、リポジトリには入れない (`biome.json` の同じ警告は `code/typescript.md` の「静的検査」)

## 自動でマージする条件

| 更新の種類                                            | 自動でマージするか                             |
| ----------------------------------------------------- | ---------------------------------------------- |
| パッチ版 (`3.12.16` → `3.12.17` など)                 | する                                           |
| action の SHA だけの更新 (タグの付け直し)             | する                                           |
| `anthropics/claude-code-action` の更新 (SHA だけでも) | しない。公開から 3 日待ち、PR を見てマージする |
| マイナー版以上 (ruff の `0.17` → `0.18` を含む)       | しない。PR を見てマージする                    |

- **CI の npm の道具 (Claude Code、Biome、prettier) は、公開から 3 日待ってから上げ、パッチ版でも自動でマージしない** (`minimumReleaseAge`、`automerge: false`)
  - npm のパッケージは install のときにスクリプト (`postinstall`) を実行しうる。悪い版が取り下げられる時間を取る
  - Biome と prettier は、CI だけでなく pre-commit で開発者の手元でも `npx` で取得して実行される
  - mod の検査 (`ci-mods`) は必須の検査ではないため、自動でマージすると `ci-mods` が落ちたまま `main` に入りうる。PR で `ci-mods` が通ったことを見てマージする
- **`anthropics/claude-code-action` は、SHA だけの更新やパッチ版でも自動でマージせず、公開から 3 日待ってから上げる** (`minimumReleaseAge`、`automerge: false`)
  - Claude の秘密 (`CLAUDE_CODE_OAUTH_TOKEN`) と、コメントを書ける `GITHUB_TOKEN` を受け取るため。悪い版が入ると秘密が漏れうる
  - PR では、許可の扱い (既定の permission mode、`.git/config` へのトークンの書き方、`claude_args` の並び) が変わっていないかを見る (`code/security.md` の「CI の道具」)
  - `renovate.json` では、自動でマージする規則より後ろに置く。後ろの規則が勝つため
- 自動でマージするのは、必須の検査 (`ci-python`) が通ってから。**ブランチ保護で `ci-python` を必須にしていないと、検査を待たずにマージされる**
- `ci-python` は必須の検査なので、変更したファイルで絞らず、すべての PR で走らせる。絞ると、対象外のファイルだけを変える PR が検査待ちのままマージできなくなる
- ruff は 0.x のため、マイナー版でも挙動が変わることがある。自動でマージしない
- PR のタイトルとコミットメッセージは `ci: update dependency <名前> to <版> (repo)` の形になる (`github/workflow.md` の形式に合わせている)
- 自動でマージしない更新と、保留中の更新は、Renovate が作る Issue「Dependency Dashboard」に一覧が出る

## Python の脆弱性の知らせ

`.github/workflows/python-vulns.yaml` が、毎週月曜 09:00 (日本時間) に `scripts/check-python-vulns.py` を流す。Actions の画面から手動でも流せる。

- `MIN_PYTHON` の版のタグ (`python/cpython` の `v<版>`) のコミットで、OSV に既知の脆弱性を問い合わせる
- 脆弱性があれば、ラベル `python-vulns` の Issue を作る。既にあれば本文を更新し、無くなったら閉じる
- Issue の本文には、調べた版、件数、CVE ごとの概要と OSV のリンク、最新のパッチ版で直るかが書いてある

手元で流すときは、次のコマンドを使う。

```sh
scripts/check-python-vulns.py
```

### Issue が来たら

| 「直るか」の列 | すること                                                                          |
| -------------- | --------------------------------------------------------------------------------- |
| 直る           | 最新のパッチ版に上げる。Renovate の PR があればマージし、無ければ下の手順で上げる |
| 直らない       | 3.12 系の修正版を待つ。CI で使うだけなので、影響が無いかを概要で確かめる          |

## npm の道具の脆弱性の知らせ

`.github/workflows/npm-vulns.yaml` が、毎週月曜 09:10 (日本時間) に `scripts/check-npm-vulns.py` を流す。Actions の画面から手動でも流せる。

- 対象は、`scripts/*.sh` と `.github/workflows/` の、`# renovate: datasource=npm depName=<名前>` の注釈を付けた版の変数 (今は Claude Code、Biome、prettier)。**道具を足すときは、注釈を付ければ、スクリプトを変えずに対象に入る**
- 固定した版と npm の `latest` の版を、OSV に問い合わせる。名前や版の書き誤りで「0 件」にならないよう、先に npm の registry に版があるかを確かめる
- 脆弱性があれば、ラベル `npm-vulns` の Issue を作る。既にあれば本文を更新し、無くなったら閉じる (Python の Issue とは分ける)
- Issue の本文には、道具ごとの版、件数、CVE ごとの概要と OSV のリンク、`latest` に上げると直るかが書いてある
- OSV への問い合わせなどの共通の部品は `scripts/_vulns.py` にあり、`check-python-vulns.py` と共有する

手元で流すときは、次のコマンドを使う。

```sh
scripts/check-npm-vulns.py
```

Issue が来たら、「直るか」が「直る」の道具は、版を上げる (Renovate の PR があればマージし、無ければ版の変数を書き換える)。直らないものは、CI の中だけで使う道具なので、影響が無いかを概要で確かめて修正版を待つ。

## Python の版を上げる手順

Renovate の PR を待たずに上げるときの手順。

1. `scripts/check-python.sh` の `MIN_PYTHON` を、3.12 系の新しいパッチ版にする (例: `3.12.17`)
2. `scripts/check-python.sh` を流し、`compile on Python <版>` が通ることを確かめる (uv がその版を取れるか)
3. `scripts/check-python-vulns.py` を流し、件数を確かめる
4. `pyproject.toml` の `target-version` (`py312`) と `python_version` (`3.12`) は変えない。パッチ版は書かない
