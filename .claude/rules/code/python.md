# Python の書き方

このリポジトリで Python を書くときの決まり。初めてこのリポジトリを触る人 (エージェントを含む) が、このファイルだけを読んで正しく書けることを目指している。

> [!IMPORTANT]
> 最低限、次の 5 つは必ず守る。理由と詳細は後の節にある。
>
> 1. **標準ライブラリだけを使う。** `pip install` が要るパッケージ (requests、PyYAML など) は使わない
> 2. **Python 3.12 で動く書き方にする。** 3.13 以降で入った構文や標準ライブラリの機能は使わない
> 3. **hook の標準出力 (stdout) には、判定結果の JSON 以外を書かない。** デバッグの `print()` も書かない
> 4. **hook は、想定外の入力で例外を出して落ちない。** 読めない入力は「通す」にする
> 5. **書いたら、`tests/` にテストを足し、`scripts/check-python.sh` を通す** (「静的検査」「テスト」の節)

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
- よく使う標準ライブラリ: `json` (入出力)、`re` (検査)、`pathlib` (パス)、`subprocess` (`git` などの実行)、`os` (環境変数)
- YAML や TOML を読む必要があるときは、外部パッケージを使わずに済む形 (JSON など) にできないかを先に考える。TOML の読み取りだけなら標準の `tomllib` が使える

### ファイルの形

| 項目                         | 決まり                                                                                                            |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| 1 行目 (shebang)             | `#!/usr/bin/env python3`。直接実行するスクリプトには必ず書く                                                      |
| 実行権限                     | 直接実行するスクリプトは `chmod +x` する。git のモードが `100755` になる。CI が確かめる                           |
| 直接実行するファイルの名前   | ハイフン区切り (`block-aws-changes.py`、`read-labels.py`)。1 語なら区切りは要らない (`check.py`)。import されない |
| 共有する部品のファイルの名前 | `_` で始め、アンダースコア区切り (`_github_rules.py`)。import して使い、直接は実行しない。実行権限も付けない      |
| 文字コード                   | UTF-8。日本語のコメントと文言をそのまま書いてよい                                                                 |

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

### 構成と起動のしかた

**hook の入口のスクリプトは小さくし、検査の本体は `_` で始まるモジュールに置く。** 直接実行するスクリプトは毎回ソースから compile されるが、import されるモジュールは compile 済みのキャッシュ (`.pyc`) が効く。

| プラグイン | 入口                         | 本体                                                                                             |
| ---------- | ---------------------------- | ------------------------------------------------------------------------------------------------ |
| gh-flow    | `hooks/check.py`             | `_commit_message.py`、`_issue.py`、`_pr.py`、`_session_url.py` (共有の部品は `_github_rules.py`) |
| aws-guard  | `hooks/block-aws-changes.py` | `_aws_guard.py`                                                                                  |

- **1 つのプラグインの hook は、1 つの入口にまとめる。** hook はツールを実行するたびに起動し、Python の起動だけで約 12 ms かかる。gh-flow は、入口が入力を 1 回だけ読み、そのツールに関係する検査を順に流し、判定をまとめて 1 回だけ出す。ツールと検査の対応は、入口の名前付きの定数にする
- 止める理由が複数あれば、決まった順につないで 1 つの判定で返す
- **検査どうしを隔離する。** 1 つの検査が想定外の例外で落ちても、残りの検査を続ける (落ちた検査は通すとして扱い、stderr に書く)。ここだけは `except Exception` で捕まえ、`# noqa: BLE001` の同じ行に理由を書く
- **`hooks.json` では `python3 -E -s` で起動する** (`"command": "python3 -E -s \"${CLAUDE_PLUGIN_ROOT}/hooks/check.py\""`)。`-E` は `PYTHONPATH` などの `PYTHON*` の環境変数を、`-s` はユーザーの site-packages を無視し、hook が読むモジュールを差し替えられないようにする
- `-I` は使わない。スクリプトと同じディレクトリのモジュール (`_github_rules.py` など) を import できなくなるため
- `-E` で `PYTHONUTF8` や `PYTHONIOENCODING` も無視されるので、文字コードは自分で扱う (下の「落ちない書き方」)

### 出力 (判定の返し方)

**新しく書く hook は、判定を標準出力の JSON で返し、終了コードは 0 にする** (gh-flow の hook の形)。

**検査の関数は判定を「返す」だけにし、出力と終了は `main()` だけが行う。** 検査の途中で `sys.exit()` しない。
途中で抜けると、1 つのプロセスで複数の検査を順に呼べず、テストからも呼びにくくなる。gh-flow は次の形にしている (`_github_rules.py`)。

```python
class Verdict(NamedTuple):
    """hook の判定。どちらも None なら通す"""

    # 止める理由。Claude に渡る
    deny_reason: str | None = None
    # 止めずに、利用者に見せる補足
    system_message: str | None = None


ALLOW: Final = Verdict()


def check(payload: HookInput) -> Verdict:
    """入力を検査して判定を返す。出力はしない"""
    ...


def main() -> int:
    payload = read_payload()
    if payload is None:
        return emit(ALLOW)
    return emit(check(payload))
```

`emit()` が、判定を次の JSON にして stdout に書き、終了コード 0 を返す。

```python
# 止める (PreToolUse)
{
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": "止めた理由と、どう直せばよいか",
    }
}

# 通す
{}
```

- `json.dumps` には `ensure_ascii=False` を付ける。付けないと日本語が `\uXXXX` になり、Claude が読みにくい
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

**入力の形を、読んだところでまとめて確かめる。** 想定外の形なら、検査せずに通す。Claude の作業を、hook の不具合で止めないため。

- **標準入力が JSON として読めないときは、通す。** `json.JSONDecodeError` と `UnicodeDecodeError` を捕まえる
- **JSON を読んだら、辞書か・値が文字列かを `isinstance` で確かめる。** 入力の形を `TypedDict` で表していても、実行時には何も検査されない (下の「型注釈」)。stdin が `[]` や `null`、`tool_input` が文字列、`command` が数値でも落ちないようにする
- 文字列であるべき値が文字列でないときは、空文字列として扱う (`text_value()`)。キーが無いときと同じ扱いになる
- 辞書は `payload["tool_input"]` ではなく `payload.get("tool_input", {})` で読む。キーが無くても落ちない
- `shlex.split` は、閉じていないクォートで `ValueError` を出す。捕まえて、検査できないものとして扱う
- **通信しない。** hook はツールを実行するたびに動くため、遅いと Claude の作業全体が遅くなる

ファイルと設定:

- **ファイルは `encoding="utf-8"` を付けて読む。** 付けないとロケールの文字コードで読み、UTF-8 でない環境で日本語のファイルを読めずに落ちる
- ファイルを読むときは `OSError`、`UnicodeDecodeError`、`ValueError` (パスに NUL 文字があるとき) を捕まえる。設定ファイルが無いのは普通のことなので、既定値で続ける
- **設定ファイルの形が違うときも、既定値で続ける。** ただし、止めるための一覧 (aws-guard の `deny_just_recipes` など) は、壊れていても止める側に倒す。リストの中の文字列は生かし、文字列 1 つなら 1 件の一覧として扱う

文字コード:

- **標準入力は、ロケールに頼らず UTF-8 として読む** (`json.loads(sys.stdin.buffer.read())`。`json.loads` は bytes を受け付ける)
- **標準出力と標準エラーに日本語を書く前に、UTF-8 で書けるようにする** (`sys.stdout.reconfigure(encoding="utf-8")`)。ロケールが ASCII の環境では、日本語の判定を書くところで落ちる
- `reconfigure` の `errors` は、書く文言に何が入るかで選ぶ。既定の `strict` のままにしない

| 文言に入るもの                                          | `errors`           | 理由                                                                                                                                       |
| ------------------------------------------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------ |
| ファイルシステムから来た文字列 (`__file__`、引数、パス) | `surrogateescape`  | Linux でロケールが ASCII だと、日本語のパスは surrogate を含む文字列になる (PEP 383)。元のバイトを書き戻すので、日本語のまま出る (gh-flow) |
| 利用者の入力だけ                                        | `backslashreplace` | JSON の入力に単独の surrogate (`\ud800`) があっても落ちない。`surrogateescape` は U+DC80〜U+DCFF の外の surrogate で落ちる (aws-guard)     |

- 利用者の値を文言に入れるときは `{value!r}` で入れる。単独の surrogate もエスケープされ、出力が正しい UTF-8 のままになる
- macOS は、ロケールにかかわらずファイルシステムの文字コードが UTF-8 なので、この種の不具合は手元で再現しない。テストで、UTF-8 として正しくないバイト列や単独の surrogate を渡して確かめる

外部のコマンド (`subprocess`):

- 実行するコマンドは、`shutil.which()` で探した絶対パスで呼ぶ。見つからなければ、失敗したときと同じに扱う
- 引数はリストで渡し、`shell=True` を使わない
- `timeout` を付け、`check=False` を明記して終了コードで成否を見る。`OSError` と `subprocess.SubprocessError` を捕まえる。`hooks.json` の `timeout` (秒) を超えると hook ごと打ち切られる

### 止めるときの文言

止めた理由 (`permissionDecisionReason`) は Claude が読み、それを見て直す。**Claude が 1 回で直せる文言にする。**

- 日本語で書く
- 次の 3 つを入れる: 何が規約に合わないか (実際の値を `{value!r}` で示す)、正しい形式と例、規約のファイルのパス
- 例 (gh-flow の `_pr.py`):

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

そのため、次の順で扱う (aws-guard の `_aws_guard.py` と gh-flow の `_github_rules.py` が例)。

1. ヒアドキュメントの本文を取り除く (下の「ヒアドキュメント」)
2. クォートを考えて字句に分ける (下の「字句の分け方」)
3. 区切り (`;` `&` `|` `(` `)` 改行) ごとに分け、それぞれの先頭のコマンドを見る
4. `env` `sudo` や `A=b` のような前置きを外す
5. ほかのコマンドの中で実行されるものは、中身を同じ手順で調べる (下の「中身も調べるもの」)

字句の分け方:

- **`shlex` を、長さに上限の無い入力にそのまま使わない。** `shlex` は字句を 1 文字ずつ文字列につなぐため、クォートの中の長い文字列で、処理時間が長さの 2 乗になる (480 KB で約 3 秒)
- 代わりに、shlex と同じ結果になる関数を使う。gh-flow は `_github_rules.split_shell_words()`、aws-guard は `_aws_guard.split_words()` (プラグイン同士でファイルを共有できないため、それぞれが持つ)。shlex と同じ結果であることは、`tests/` が全組み合わせとランダムな入力で確かめている

**shlex (と、それと同じ結果の関数) はシェルを完全には再現しない。** 結果を「シェルが実際に実行する内容」と同じとみなさない。

- `shlex.split("rm x; echo")` は `['rm', 'x;', 'echo']` になる。区切りの記号を分けるには、区切りの記号を渡す (`split_shell_words(text, punctuation_chars=...)`。shlex なら `punctuation_chars` と `whitespace_split = True` の併用)
- `$(...)`、バッククォート、`$'...'` は解釈しない。中身は自分で取り出す
- `commenters` の既定では、語の途中の `#` からもコメントとして読み捨てる。コミットメッセージの `#1` を消さないよう、`commenters = ""` にする

ヒアドキュメント:

- **正規表現で探さず、行ごとに探す。** 正規表現では、閉じていないヒアドキュメントが続く入力で処理時間が長さの 2 乗になった
- シェルの仕様どおりに扱う。開始の行の残り (`cat <<'EOF' > f` の `> f`) は命令として残す。`<<-` では終わりの行の先頭のタブを許す。終わりの行は区切りの語だけの行 (`EOFX` は終わりではない)
- 終わりの行が無いヒアドキュメントは、本文も命令として調べる。`<<` を取り違えたときに、後ろのコマンドを見逃さないため

中身も調べるもの (止めるための hook):

- `bash -c '...'` (`bash -lc` のようにまとめた形も)、`eval`、`find -exec` / `-execdir` / `-ok` / `-okdir`
- コマンド置換 (バッククォート、ダブルクォートの中の `$(...)`)
- シェルにヒアドキュメントやヒアストリングで渡す形 (`bash <<EOF`、`bash <<< "..."`)
- 後ろのコマンドを実行するだけの前置き (`timeout 10`、`nice -n 5`、`sudo -u root`、`aws-vault exec <profile> --` など)。値を取るオプションを読み飛ばす
- 入れ子は、名前付きの定数の深さまで追う。深い入れ子でも落ちず、遅くならないようにする
- **中身が見えないもの (`eval "$CMD"` など) を一律に止めない。** 誤検知が増えて使えなくなるため。止められない形は、プラグインの README に限界として書く

### 正規表現

**信頼できない入力 (コマンドの文字列、ファイル) に使う正規表現は、処理時間が入力の長さに比例するように書く。** Python の `re` には、マッチにタイムアウトを付ける機能が無い。

- 入れ子の量指定子 (`(a+)+`)、重なる選択肢 (`(a|aa)+`)、重なる量指定子の並び (`\s*(.+?)\s*`) を避ける
- 改行をまたぐ `\s*` が、区切りの直後に続く形を避ける (`[^\S\n]*` で改行を除く)
- 必要なら、3.11 からの possessive 量指定子 (`*+`) や atomic group (`(?>...)`) を使う
- 正規表現で書くと遅くなるもの (ヒアドキュメントなど) は、行ごとの処理にする
- 書いたら、最悪の入力 (閉じていない記号や空白を何万回も並べる) で時間を測るテストを足す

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
# 説明の列の前後の空白は、正規表現ではなく呼び出し側の .strip() で外す (処理時間を長さに比例させるため)
LABEL_ROW: Final = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`#([0-9a-fA-F]{6})`\s*\|(.+)\|$")
```

- 関数は 1 つのことだけをする。`main()` は入力を読み、検査の関数を呼び、判定を出すだけにする
- 書き換えられるグローバル変数を持たない
- import はファイルの先頭に書く。**例外として、まれにしか使わず import が重いモジュール** (gh-flow の `subprocess` と `shutil` は合わせて約 3 ms) は、使う関数の中で import してよい。hook はツールを実行するたびに起動するため。そうした箇所には、理由をコメントで書く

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
- **ただし、条件式の片方が `None` や素通しで、実質が「対象外なら抜ける」になっているものは、早期 return にする**

```python
# 値を選ぶだけ: 条件式のままでよい
return value if isinstance(value, str) else ""


# 実質は早期 return: ガード節にする
def check_shell_command(command: str | None, config: Config) -> str | None:
    if command is None:
        return None
    return check_nested_command(command, config)
```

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

**型注釈 (型ヒント) は、mypy とエディタが読むためのもので、Python は実行時に検査しない。** 宣言した型と違う値が入っても、エラーにはならない。

- **すべての関数の引数と戻り値に型注釈を付ける。** mypy の `disallow_untyped_defs` などが、付いていない関数を止める
- 3.12 の書き方を使う: `list[str]`、`dict[str, object]`、`X | None`、型の別名は `type` 文。`typing.List` や `Optional[X]` は使わない
- 空のリストや辞書を作るときは、中身の型を書く: `segments: list[list[str]] = []`
- `Any` は、使わずに済むなら使わない。中身の分からない値は `object` で受け、`isinstance` で絞る

| 表したいもの                          | 使うもの                     | 例                                             |
| ------------------------------------- | ---------------------------- | ---------------------------------------------- |
| 入力の JSON の形                      | `TypedDict` と `NotRequired` | `HookInput`、OSV の応答                        |
| 小さな値の組 (判定、設定、ラベルの行) | `NamedTuple`                 | `Verdict`、`Label`、`Config`                   |
| 定数                                  | `Final`                      | `MAX_NESTED_DEPTH: Final = 3`                  |
| 定数の集合                            | `frozenset`                  | `TERRAFORM_DENY: Final = frozenset({...})`     |
| 決まった値のどれか                    | `Literal`                    | `Literal["allow", "deny"]`                     |
| 値が `TypedDict` の形かを確かめる関数 | `TypeGuard`                  | `is_hook_input(value) -> TypeGuard[HookInput]` |

- **`TypedDict` は実行時に検査されない。** JSON を読んだら、`isinstance` で辞書か・値が文字列かを確かめてから、その型として扱う (`TypeGuard` を返す関数にまとめる)
- 値の組に `dataclass` ではなく `NamedTuple` を使うのは、import が軽いため (`dataclasses` は約 6 ms、`typing` は hook がもともと import している)

### パスと文字列

- パスは `pathlib.Path` で扱う (`os.path` は使わない)。import は `from pathlib import Path` にする
- 文字列の組み立ては f-string を使う (`%` や `.format()` は使わない)
- ファイルの読み書きは `Path.read_text(encoding="utf-8")` / `write_text(..., encoding="utf-8")` を使う。`encoding` を必ず付ける (上の「落ちない書き方」)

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

検査するのは次の 6 つ。1 つが失敗しても残りを流し、最後に失敗したものをまとめて表示する。

| 検査                       | 確かめること                                                 |
| -------------------------- | ------------------------------------------------------------ |
| ruff check                 | lint (ルールは `pyproject.toml`)                             |
| ruff format                | 整形。ずれていたら `uvx ruff@<版> format .` で直す           |
| mypy                       | 型                                                           |
| Python 3.12 でのコンパイル | 3.13 以降の構文を使っていないか                              |
| hook の実行権限            | `plugins/*/hooks/` の、`_` で始まらない `.py` が `100755` か |
| テスト                     | `tests/` の回帰テスト (下の「テスト」)                       |

- **ruff format は、Markdown の中の Python のコード例 (言語を `python` と書いたコードブロック) も整形の対象にする。** 規約やドキュメントにコード例を書いたときも、同じ検査を通す
- コンパイルと実行権限の検査は、git が知っているファイル (`git ls-files`) だけを見る。新しく作ったファイルは、`git add` してから流す
- ruff のルールを外す (`ignore`) のは、誤検知だと確かめたものだけにする。`pyproject.toml` に、ルールごとの理由をコメントで書く
- `# noqa` や `# type: ignore` で指摘を黙らせない。直せない理由があるときだけ使い、同じ行にその理由をコメントで書く
- **ruff と mypy の版は `scripts/check-python.sh` の先頭だけで持つ。** 版は Renovate が上げる。手で上げるときも、そこだけを変える (`github/dependencies.md`)

## テスト

**hook とスクリプトの振る舞いは、`tests/` の回帰テストで確かめる。** 標準ライブラリの `unittest` で書き、`scripts/check-python.sh` の 6 つ目の検査として、pre-commit と CI で毎回流れる。
作業用の一時ディレクトリに確認の表を置く方法は、ディレクトリが消えると確認の手段を失うため、使わない。

- hook は、実際の使われ方と同じく、**入力の JSON を標準入力に渡して別のプロセスで実行し、終了コード・stdout・stderr で判定を確かめる** (外から見た振る舞いのテスト)。関数を直接呼ぶのは、外から確かめにくいもの (通信を差し替える必要があるもの、出力に出ない字句の分け方など) だけにする
- 共有の部品は `tests/_support.py` にある。hook の実行 (`run_hook`)、Bash の入力の組み立て (`bash_payload`)、判定の読み取り (`gh_flow_decision`、`aws_guard_decision`)、一時的なプロジェクト (`ProjectTestCase`。`CLAUDE_PROJECT_DIR` で渡す) を使う
- gh-flow の検査 1 つ分の振る舞いは `run_check` (入口と同じ読み書きで、その検査だけを流す) で確かめる。入口 (`check.py`) は、ツールと検査の対応、理由のつなぎ方、検査の隔離を確かめる。入口に向けると、ほかの検査の判定が混ざるため
- 止める・通すの表は、1 つのテストの中で `subTest` を使って回す
- テストは、プラグインが動く最低の版 (`MIN_PYTHON`) で流れる。手元で流すときも `scripts/check-python.sh` を使う
- **通信しない。** 通信する関数は、作った応答を返す関数に差し替える

コードを変えたら、次のテストを足す。

- **止めるべきものと、通すべきものの両方。** 止めるものだけを試すと、何でも止めてしまう hook を見逃す
- 誤検知しやすい入力: コミットメッセージやヒアドキュメントの中の語、クォートの中の語、`;` や `&&` でつないだ 2 つ目のコマンド、`bash -c` の中身
- 想定外の入力 (JSON でない、辞書でない、値が文字列でない) と、壊れた設定ファイル。落ちずに通すこと
- プロジェクトの設定ファイルで動きが変わる hook は、設定が無い場合・ある場合の両方
- 正規表現や文字列の処理を変えたら、最悪の入力で極端に遅くならないこと (`tests/test_performance.py`。環境で揺れても落ちないよう、上限は大きめに取る)
- 不具合を直したら、その不具合を再現する入力

**足したテストが、本当に不具合を見つけられるかを確かめる。** コードを一時的に壊してテストが落ちることを確かめ、元に戻す。戻したあと `git diff -- plugins` が空であることを確かめる。

手で 1 回だけ試すときは、入力の JSON を標準入力に渡して直接実行してもよい。

```sh
echo '{"tool_name": "Bash", "cwd": "/tmp", "tool_input": {"command": "terraform apply"}}' \
  | plugins/aws-guard/hooks/block-aws-changes.py
echo "終了コード: $?"
```

- `echo` で JSON を作ると、シェルによっては `\n` が改行に変わって JSON が壊れる。改行を含む入力は Python の `json.dumps` で作る

## 既存のコードについて

既存のコードは、この規約に合わせて書き直してある。判定の返し方だけは 2 通りあり、どちらも意図したもの。

| プラグイン | 判定の返し方                                  |
| ---------- | --------------------------------------------- |
| gh-flow    | stdout の JSON (`Verdict` を `emit()` で書く) |
| aws-guard  | 終了コード 2 と stderr                        |

- **新しく書くコードは、この規約に従う。** 新しい hook は gh-flow の形にする
- 既存のコードを、頼まれていないのに書き直さない。規約に合わない箇所を見つけたら、そのファイルを別の理由で変更するときに、変更する箇所の周りで直す
