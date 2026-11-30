# Python の書き方

このリポジトリで Python を書くときの決まり。初めてこのリポジトリを触る人 (エージェントを含む) が、このファイルだけを読んで正しく書けることを目指している。

> [!IMPORTANT]
> 最低限、次の 5 つは必ず守る。理由と詳細は後の節にある。
>
> 1. **標準ライブラリだけを使う。** `pip install` が要るパッケージ (requests、PyYAML など) は使わない
> 2. **Python 3.12 で動く書き方にする。** 3.13 以降で入った構文や標準ライブラリの機能は使わない
> 3. **hook の標準出力 (stdout) には、判定結果の JSON 以外を書かない。** デバッグの `print()` も書かない
> 4. **hook は、想定外の入力で例外を出して落ちない。** 読めない入力は「通す」にする
> 5. **書いたら、`scripts/check-python.sh` と動作確認を通す** (「静的検査」「動作確認」の節)

## このリポジトリの Python は何か

このリポジトリは Claude Code のプラグインを配るもので、Python は次の 2 か所にだけある。

| 種類                   | 置き場所                                            | 誰が実行するか                                                               |
| ---------------------- | --------------------------------------------------- | ---------------------------------------------------------------------------- |
| hook のスクリプト      | `plugins/<プラグイン>/hooks/*.py`                   | Claude Code。ツールを実行する前後などに、`hooks.json` の設定に従って起動する |
| スキルの補助スクリプト | `plugins/<プラグイン>/skills/<スキル>/scripts/*.py` | Claude。スキルの手順 (`SKILL.md`) の中で Bash から実行する                   |

どちらも、**プラグインを入れた利用者の環境の `python3`** で動く。このリポジトリの手元の環境で動くわけではない。
そのため、利用者の環境に何が入っているかを前提にできない。これが「標準ライブラリだけ」「3.12 で動く」の理由になっている。

このほかに、リポジトリの CI だけで使うスクリプトが `scripts/` にある (`scripts/check-python-vulns.py`)。利用者の環境では動かないが、同じ決まり (標準ライブラリだけ、3.12 で動く) で書き、同じ静的検査を通す。

## 実行環境

### Python のバージョン

- **3.12 で動く書き方にする。** 3.12 より新しい版で入った機能は使わない
  - 例: 3.13 で入った標準ライブラリの関数、3.14 で入った構文 (テンプレート文字列 `t"..."` など)
- 3.12 までにある書き方は使ってよい。むしろ積極的に使う
  - 例: `X | None` の型注釈、`match` 文、`list[str]` のような組み込み型の型注釈
- バージョンは `pyproject.toml` (ruff の `target-version`、mypy の `python_version`) と、`scripts/check-python.sh` の `MIN_PYTHON` で決めている。**3.12 をやめるときは 3 か所を一緒に変える**
  - `pyproject.toml` はマイナー版まで (`py312`、`3.12`)、`MIN_PYTHON` はパッチ版まで (`3.12.16`) 書く。`MIN_PYTHON` は CI で実際に動かす版を決めるため
  - `MIN_PYTHON` のパッチ版は Renovate が上げる。3.12 系の中だけで上げ、マイナー版は上げない (`github/dependencies.md`)

### 依存パッケージ

- **標準ライブラリだけを使う。** プラグインには、依存パッケージを入れる仕組みが無い
- よく使う標準ライブラリ: `json` (入出力)、`re` (検査)、`shlex` (シェルのコマンドの分解)、`pathlib` (パス)、`subprocess` (`git` などの実行)、`os` (環境変数)
- YAML や TOML を読む必要があるときは、外部パッケージを使わずに済む形 (JSON など) にできないかを先に考える。TOML の読み取りだけなら標準の `tomllib` が使える

### ファイルの形

| 項目                         | 決まり                                                                                                       |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------ |
| 1 行目 (shebang)             | `#!/usr/bin/env python3`。直接実行するスクリプトには必ず書く                                                 |
| 実行権限                     | 直接実行するスクリプトは `chmod +x` する。git のモードが `100755` になる。CI が確かめる                      |
| 直接実行するファイルの名前   | ハイフン区切り (`check-pr.py`、`read-labels.py`)。import されない                                            |
| 共有する部品のファイルの名前 | `_` で始め、アンダースコア区切り (`_github_rules.py`)。import して使い、直接は実行しない。実行権限も付けない |
| 文字コード                   | UTF-8。日本語のコメントと文言をそのまま書いてよい                                                            |

- **部品をほかのプラグインと共有しない。** プラグインはインストール時に 1 つずつコピーされるため、別のプラグインのファイルは import できない (`plugin/design.md`)
- 同じプラグインの中で共有するときは、`hooks/` に `_` で始まるファイルを置く。スキルのスクリプトから使うときは、`sys.path` に `hooks/` を足してから import する (`read-labels.py` が例)

## hook の書き方

### 入力

Claude Code は、hook の**標準入力 (stdin) に JSON を 1 つ**渡す。PreToolUse (ツールを実行する前) の場合、主に次のキーを使う。

| キー         | 中身                                                                               |
| ------------ | ---------------------------------------------------------------------------------- |
| `tool_name`  | 実行しようとしているツールの名前 (`Bash`、`mcp__github__create_pull_request` など) |
| `tool_input` | ツールに渡す引数。`Bash` なら `{"command": "..."}`                                 |
| `cwd`        | Claude Code の作業ディレクトリ                                                     |

- **プロジェクトのルートは、環境変数 `CLAUDE_PROJECT_DIR` を優先し、無ければ `cwd` を使う。** プロジェクト側の設定ファイル (`.claude/gh-flow.json` など) は、このルートからのパスで読む
- **プラグイン自身のファイル (規約、テンプレート) は、`Path(__file__).resolve()` から辿る。** 実行時のカレントディレクトリは利用者のプロジェクトなので、相対パスでは見つからない
- `hooks.json` の中では、プラグインのディレクトリを `${CLAUDE_PLUGIN_ROOT}` で書ける

### 出力 (判定の返し方)

**新しく書く hook は、判定を標準出力の JSON で返し、終了コードは 0 にする** (gh-flow の hook の形)。

```python
# 止める (PreToolUse)
print(
    json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "止めた理由と、どう直せばよいか",
            }
        },
        ensure_ascii=False,
    )
)
sys.exit(0)

# 通す
print(json.dumps({}))
sys.exit(0)
```

- `ensure_ascii=False` を付ける。付けないと日本語が `\uXXXX` になり、Claude が読みにくい
- **stdout は Claude Code が JSON として読む。** JSON 以外 (デバッグの `print()`、警告の文言) が混ざると、判定が読めなくなる。人に向けた補足が要るときは、JSON の `systemMessage` に入れる
- 調べた内容を残したいときは `print(..., file=sys.stderr)` を使う。stderr は判定に影響しない

終了コードで返す形もある。aws-guard の hook はこちらを使っていて、そのまま残してよい。

| 終了コード | 意味                                                                          |
| ---------- | ----------------------------------------------------------------------------- |
| 0          | 正常。stdout の JSON があれば読まれる                                         |
| 2          | 止める。stderr の文言が Claude に渡る                                         |
| それ以外   | hook のエラー。**ツールは止まらずに実行される** (stderr は利用者に表示される) |

最後の行が重要で、**hook が例外で落ちると、止めるはずの操作が通ってしまう。** 次の節の「落ちない」はそのため。

### 落ちない書き方

- **標準入力が JSON として読めないときは、通す。** `json.JSONDecodeError` を捕まえて「通す」を返す。Claude の作業を、hook の不具合で止めないため
- 辞書は `payload["tool_input"]` ではなく `payload.get("tool_input", {})` で読む。キーが無くても落ちない
- `shlex.split` は、閉じていないクォートで `ValueError` を出す。捕まえて、検査できないものとして扱う
- `subprocess.run` には `timeout` を付け、`OSError` と `subprocess.SubprocessError` を捕まえる。`hooks.json` の `timeout` (秒) を超えると hook ごと打ち切られる
- ファイルを読むときは `OSError` を捕まえる。設定ファイルが無いのは普通のことなので、既定値で続ける
- **通信しない。** hook はツールを実行するたびに動くため、遅いと Claude の作業全体が遅くなる

### 止めるときの文言

止めた理由 (`permissionDecisionReason`) は Claude が読み、それを見て直す。**Claude が 1 回で直せる文言にする。**

- 日本語で書く
- 次の 3 つを入れる: 何が規約に合わないか (実際の値を `{value!r}` で示す)、正しい形式と例、規約のファイルのパス
- 例 (gh-flow の `check-pr.py`):

```text
ブランチ名が規約に合っていません: 'feature/foo'
  形式: <種別>/<main-issue|sub-issue|issue>-<番号>/<内容>
  例: release/main-issue-12/setup, feature/sub-issue-13/buf-init

規約: <プラグイン>/rules/pr-description.md
```

### コマンドの文字列を検査するとき

`Bash` の `command` は、シェルのコマンドの文字列そのもの。単純な部分文字列の検索 (`"terraform apply" in command`) では誤検知する。

- コミットメッセージやヒアドキュメントの中に `terraform apply` という語が書かれているだけで止めてしまう
- `;`・`&&`・`|`・改行で区切られた、2 つ目以降のコマンドを見落とす

そのため、次の順で扱う (aws-guard の `block-aws-changes.py` と gh-flow の `_github_rules.py` が例)。

1. ヒアドキュメントの本文を取り除く
2. `shlex` で、クォートを考えて字句に分ける
3. 区切り (`;` `&` `|` `(` `)` 改行) ごとに分け、それぞれの先頭のコマンドを見る
4. `env` `sudo` や `A=b` のような前置きを外す
5. `bash -c '...'` の中身は、同じ手順で調べる

## コードの書き方

### 構成

ファイルは、上から次の順に書く。

1. shebang
2. モジュールの docstring (下の「docstring とコメント」)
3. import (標準ライブラリだけ。ruff が順番を揃える)
4. 定数 (大文字のスネークケース。`TERRAFORM_DENY = {...}`)
5. 関数
6. `main()` と、末尾の `if __name__ == "__main__": sys.exit(main())`

- **検査の対象 (止めるコマンドの一覧、正規表現) は、ファイルの先頭の定数にまとめる。** 関数の中に埋め込まない。対象を足すときに 1 か所を見ればよいようにする
- 正規表現は定数として `re.compile` しておく。**直前のコメントに、一致させたい文字列の例を書く**

```python
# | `claude` | `#f49c51` | Claude Code の設定 (`CLAUDE.md`、`.claude/` 配下) |
LABEL_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`#([0-9a-fA-F]{6})`\s*\|\s*(.+?)\s*\|$")
```

- 関数は 1 つのことだけをする。`main()` は入力を読み、検査の関数を呼び、判定を返すだけにする
- 書き換えられるグローバル変数を持たない

### 分岐の書き方

**`elif` と `else` をできるだけ使わず、条件を反転した早期 return (ガード節) で書く。** 冗長になってもよい。

- 関数の頭に「対象外なら抜ける」を並べ、本筋の処理を浅いインデントに置く
- `return` の代わりに、ループの中では `continue` / `break`、異常なら `raise` で抜けてよい
- 分岐が続くときは、`elif` でつながず、独立した `if` を並べる

```python
# 良い例: 対象外を先に抜け、本筋を浅いインデントに置く
def check_terraform(cmd: str, args: list[str]) -> str | None:
    words = non_flags(args)
    if not words:
        return None
    if words[0] in TERRAFORM_DENY:
        return f"{cmd} {words[0]}"
    if words[0] != TERRAFORM_STATE:
        return None
    if len(words) < TERRAFORM_STATE_WORDS:
        return None
    if words[1] in TERRAFORM_STATE_DENY:
        return f"{cmd} {TERRAFORM_STATE} {words[1]}"
    return None


# 悪い例: elif と else で入れ子が深くなる
def check_terraform_nested(cmd: str, args: list[str]) -> str | None:
    words = non_flags(args)
    if words:
        if words[0] in TERRAFORM_DENY:
            return f"{cmd} {words[0]}"
        elif words[0] == TERRAFORM_STATE and len(words) > 1:
            if words[1] in TERRAFORM_STATE_DENY:
                return f"{cmd} {TERRAFORM_STATE} {words[1]}"
            else:
                return None
    else:
        return None
    return None
```

`elif` を独立した `if` に書き換えるときの注意。

- **前の分岐が `return` などで必ず抜けることを確かめる。** 抜けない分岐を独立した `if` にすると、両方の本体が実行されて動作が変わる。抜けない場合は、その部分を関数に切り出して `return` で抜ける形にする
- 同じ値で分岐するだけの連鎖 (コマンド名ごとに別の関数を呼ぶ、など) は、値から処理への対応を名前付きの定数の辞書にしてもよい。読みやすいほうを選ぶ
- 値を選ぶだけなら、条件式 (`x = a if cond else b`) のままでよい。無理に分けない

### 定数 (マジックナンバー・マジック文字列を使わない)

**意味の書かれていない数値や文字列を、コードの中に直接書かない。** 名前付きの定数にし、何を表すかのコメントを付ける。

- 比較や添字に使う数値 (`len(words) < 2`、`args[:2]`、`depth < 3`)、比較に使う文字列 (`"-c"`、`"--"`、`"release/"`)、コマンド名やオプション名のすべてが対象
- 定数はファイルの先頭にまとめる (上の「構成」)
- 何度も使わない値でも定数にする。名前が、その値が何を表すかの説明になる
- ruff の `PLR2004` が、比較に使う名前の無い数値を見つける。文字列やほかの使い方は見つけないので、書く人が気を付ける

```python
# 良い例
# シェルに文字列のコマンドを渡すオプション (bash -c '...')
SHELL_COMMAND_OPTION = "-c"
# bash -c の中の bash -c ... を追う深さの上限
MAX_NESTED_DEPTH = 3

# 悪い例
if "-c" in args and depth < 3:
    ...
```

### 型注釈

- **関数の引数と戻り値には型注釈を付ける。** mypy が検査する
- 3.12 の書き方を使う: `list[str]`、`dict[str, Any]`、`X | None`。`typing.List` や `Optional[X]` は使わない
- **`sys.exit()` で終わり、戻ってこない関数には `-> NoReturn` を付ける** (`allow()`、`deny()` など)。付けないと、その後の行で mypy が「`None` かもしれない」と誤って指摘する
- 空のリストや辞書を作るときは、中身の型を書く: `segments: list[list[str]] = []`

### パスと文字列

- パスは `pathlib.Path` で扱う (`os.path` は使わない)。import は `from pathlib import Path` にする
- 文字列の組み立ては f-string を使う (`%` や `.format()` は使わない)
- ファイルの読み書きは `Path.read_text()` / `write_text()` を使う

### docstring とコメント

- **ファイルの先頭の docstring に、そのスクリプトの全体を書く。** 読んだ人が、コードを読まずに何をするかが分かるようにする
  - 何を検査するか、何を止めて何を通すか、どこから呼ばれるか、使い方 (スキルのスクリプトなら引数)
  - 例は `plugins/aws-guard/hooks/block-aws-changes.py` の先頭
- コメントと docstring は日本語で書く
- **コメントには「なぜそうするか」を書く。** 「何をしているか」はコードを読めば分かるので書かない
  - 良い例: `# ヒアドキュメントの中身は命令ではないので除く`
  - 悪い例: `# リストに追加する`
- 既存のコードの文体 (「〜する」の常体) に合わせる

## 静的検査

**検査は `scripts/check-python.sh` 1 本にまとめてある。** 同じスクリプトを、次の 3 つの場面で使う。設定は直下の `pyproject.toml` にある。

| 場面                   | 呼び出し元                                    |
| ---------------------- | --------------------------------------------- |
| 手元で流す             | `scripts/check-python.sh` を直接実行          |
| `git commit` の前      | `.githooks/pre-commit` (`github/workflow.md`) |
| PR と `main` への push | CI (`.github/workflows/ci-python.yaml`)       |

検査するのは次の 5 つ。1 つが失敗しても残りを流し、最後に失敗したものをまとめて表示する。

| 検査                       | 確かめること                                                 |
| -------------------------- | ------------------------------------------------------------ |
| ruff check                 | lint (ルールは `pyproject.toml`)                             |
| ruff format                | 整形。ずれていたら `uvx ruff@<版> format .` で直す           |
| mypy                       | 型                                                           |
| Python 3.12 でのコンパイル | 3.13 以降の構文を使っていないか                              |
| hook の実行権限            | `plugins/*/hooks/` の、`_` で始まらない `.py` が `100755` か |

- **ruff format は、Markdown の中の Python のコード例 (言語を `python` と書いたコードブロック) も整形の対象にする。** 規約やドキュメントにコード例を書いたときも、同じ検査を通す
- コンパイルと実行権限の検査は、git が知っているファイル (`git ls-files`) だけを見る。新しく作ったファイルは、`git add` してから流す
- `# noqa` や `# type: ignore` で指摘を黙らせない。直せない理由があるときだけ使い、同じ行にその理由をコメントで書く
- **ruff と mypy の版は `scripts/check-python.sh` の先頭だけで持つ。** 版は Renovate が上げる。手で上げるときも、そこだけを変える (`github/dependencies.md`)

## 動作確認

hook は、Claude Code を起動しなくても確かめられる。**入力の JSON を標準入力に渡して、直接実行する。**

```sh
echo '{"tool_name": "Bash", "cwd": "/tmp", "tool_input": {"command": "terraform apply"}}' \
  | plugins/aws-guard/hooks/block-aws-changes.py
echo "終了コード: $?"
```

- **止めるべきものと、通すべきものの両方を試す。** 止めるものだけを試すと、何でも止めてしまう hook を見逃す
- 誤検知しやすい入力も試す: コミットメッセージやヒアドキュメントの中の語、クォートの中の語、`;` や `&&` でつないだ 2 つ目のコマンド
- プロジェクトの設定ファイルで動きが変わる hook は、設定が無い場合・ある場合の両方を試す
- 試す件数が多いときは、入力と期待する結果の表を Python で書いて、まとめて流す。その表は作業用の一時ディレクトリに置き、リポジトリには入れない
- `echo` で JSON を作ると、シェルによっては `\n` が改行に変わって JSON が壊れる。改行を含む入力は Python の `json.dumps` で作る

## 既存のコードについて

既存のコードには、この規約より前に書かれた部分がある (例: `import pathlib` と `from pathlib import Path` が混ざっている、判定の返し方が 2 通りある)。

- **新しく書くコードは、この規約に従う**
- 既存のコードを、頼まれていないのに規約に合わせて書き直さない。直すのは、そのファイルを別の理由で変更するときに、変更する箇所の周りだけにする
