"""aws-guard の PreToolUse フックの本体: AWS を変更する操作を、Claude が実行しないように止める

hook の入口 (block-aws-changes.py) が import して main() を呼ぶ。入口を小さくし、本体をこのモジュールに置くのは、
import されるモジュールはバイトコード (.pyc) が使われ、毎回ソースからコンパイルしなくて済むため。
何を止めて何を通すかは、block-aws-changes.py の docstring に書いてある。

入力が JSON として読めない、または想定外の形なら、検査せずに通す。
止めるときは、止めた操作と、ユーザーに実行を依頼することを stderr に書き、終了コード 2 を返す。
"""

import bisect
import io
import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Final, NamedTuple, NotRequired, TypedDict, TypeGuard

CONFIG_PATH: Final = Path(".claude/aws-guard.json")
# 設定のキー: 止める just のレシピ、止めるスクリプトのファイル名
CONFIG_JUST_RECIPES_KEY: Final = "deny_just_recipes"
CONFIG_SCRIPTS_KEY: Final = "deny_scripts"

# プロジェクトのルートを Claude Code が渡す環境変数。無ければ入力の cwd、それも無ければカレントディレクトリ
PROJECT_DIR_ENV: Final = "CLAUDE_PROJECT_DIR"
CURRENT_DIR: Final = "."

# 標準出力と標準エラーの文字コード。ロケールが UTF-8 でない環境でも日本語を書けるようにする
OUTPUT_ENCODING: Final = "utf-8"
# 文字コードにできない文字の扱い。止める文言には、入力の JSON から来た利用者のコマンドの語が入り、
# そこに単独の surrogate (\ud800 など) があると、既定の strict では UnicodeEncodeError で落ちて、
# 止めるはずの操作が通る。
# gh-flow は日本語のパスを元のバイト列に戻す surrogateescape を使うが、こちらの文言にはファイルシステムから来た
# 文字列 (パス、引数) が入らず、surrogateescape では U+DC80〜U+DCFF の外の surrogate で落ちるため、
# どの surrogate も \udcff のような文字にして書く backslashreplace にする
OUTPUT_ERRORS: Final = "backslashreplace"

# 文言に入れる外の値 (利用者のコマンドの語、例外の文言など) の長さの上限 (文字数)。
# repr で制御文字はエスケープできるが、巨大な値がそのまま端末や Claude の文脈を埋めないよう、先に切る
MAX_QUOTED_CHARS: Final = 200
# 上限で切ったことを示す、repr の後ろに付ける印
TRUNCATED_MARK: Final = "…"

# 入力の tool_name: Bash のコマンドを実行するツールと、AWS MCP の Python を実行するツール (mcp__<サーバ>__run_script)
BASH_TOOL: Final = "Bash"
RUN_SCRIPT_TOOL_SUFFIX: Final = "run_script"
# run_script のうち、AWS の MCP サーバのもの (サーバの名前に aws を含む。大文字と小文字は区別しない)
AWS_TOOL_MARKER: Final = "aws"

# 終了コード: 通すときは 0、止めるときは 2 (stderr の文言が Claude に渡る)
EXIT_ALLOW: Final = 0
EXIT_DENY: Final = 2

TERRAFORM_COMMANDS: Final = frozenset({"terraform", "tofu"})
TERRAFORM_DENY: Final = frozenset({"apply", "destroy", "import", "taint", "untaint", "force-unlock"})
TERRAFORM_STATE_DENY: Final = frozenset({"rm", "mv", "push", "replace-provider"})
CDK_DENY: Final = frozenset({"deploy", "destroy", "bootstrap"})
SAM_DENY: Final = frozenset({"deploy", "delete", "sync"})

# aws CLI で通す操作 (読み取りだけ)
AWS_ALLOW_PREFIXES: Final = ("describe-", "list-", "get-", "head-", "batch-get-", "lookup-", "search-", "filter-")
AWS_ALLOW_EXACT: Final = frozenset({"help", "wait", "tail", "ls"})
# サービスごとに通す、上の決まりに当てはまらない読み取りの操作
AWS_ALLOW_BY_SERVICE: Final[dict[str, frozenset[str]]] = {"dynamodb": frozenset({"scan", "query"})}
# 値を取らない aws のグローバルオプション
AWS_BOOL_OPTIONS: Final = frozenset(
    {"--debug", "--no-verify-ssl", "--no-paginate", "--no-sign-request", "--no-cli-pager", "--version"}
)
# aws <サービス> <操作> の、サービスと操作の 2 語。これより少なければ操作を呼んでいない (aws help など)
AWS_MIN_SUBCOMMAND_WORDS: Final = 2

# boto3 (AWS MCP の run_script) で通す操作
BOTO3_ALLOW_PREFIXES: Final = ("Describe", "List", "Get", "Head", "BatchGet", "Lookup", "Search", "Filter")
BOTO3_ALLOW_EXACT: Final = frozenset({"Scan", "Query"})
# run_script で AWS の API を呼ぶ関数
BOTO3_CALL: Final = "call_boto3"
# operation_name="PutObject" / operation_name = 'ListBuckets'。2 つ目のグループが操作の名前
BOTO3_OPERATION: Final = re.compile(r"operation_name\s*=\s*(['\"])(\w+)\1")
BOTO3_OPERATION_GROUP: Final = 2
# aws_mcp.search_functions(...)。1 つ目のグループがヘルパの名前
AWS_MCP_HELPER: Final = re.compile(r"aws_mcp\.(\w+)")
# run_script で通す aws_mcp のヘルパ (探すだけのもの)
AWS_MCP_ALLOW: Final = frozenset({"search_functions"})

CDK_COMMAND: Final = "cdk"
SAM_COMMAND: Final = "sam"
JUST_COMMAND: Final = "just"
AWS_COMMAND: Final = "aws"
DOCKER_COMMAND: Final = "docker"
DOCKER_PUSH: Final = "push"
# docker push と docker image push の両方で push を見つけるため、グローバルオプションの後ろの先頭の 2 語を見る
DOCKER_PUSH_WORDS: Final = 2
# 値を取る docker のグローバルオプション (docker --context prod push の --context)。値の語も読み飛ばす。
# https://docs.docker.com/reference/cli/docker/ の Options で確かめた。値を取らないものは -D、--debug、--tls、
# --tlsverify。知らないオプションは 1 語として読み飛ばす (値の語が残っても、push は先頭の 2 語の中に入る)
DOCKER_VALUE_OPTIONS: Final = frozenset(
    {"--config", "-c", "--context", "-H", "--host", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey"}
)
# 上の値を取るオプションのうち、1 文字のもの (-c、-H、-l) の文字。短いオプションの束 (-Dc) の中で探す
DOCKER_VALUE_SHORT_CHARS: Final = frozenset("cHl")
# docker の長いオプションの始まり。これで始まらない `-Dc` は、短いオプションの束 (-D -c) として読む
DOCKER_LONG_OPTION_PREFIX: Final = "--"
# オプションの語だけのときと、値の語も合わせたときの、読み飛ばす語の数
DOCKER_OPTION_WORDS: Final = 1
DOCKER_OPTION_WITH_VALUE_WORDS: Final = 2
# terraform state rm などの state
TERRAFORM_STATE: Final = "state"
# just のモジュールとレシピの区切り (infra::apply)
JUST_MODULE_SEPARATOR: Final = "::"
# オプションの始まりと、オプションと値をつなぐ記号 (--region=x)
OPTION_PREFIX: Final = "-"
OPTION_VALUE_SEPARATOR: Final = "="
# /usr/bin/env のようなパスの区切り
PATH_SEPARATOR: Final = "/"


class Prefix(NamedTuple):
    """後ろのコマンドを実行するだけの前置き (sudo、timeout など) の引数の形"""

    # 次の字句を値として取るオプション (-u root の -u)。--user=root や -n5 のように値を付けた形は 1 つの字句になる
    value_options: frozenset[str] = frozenset()
    # オプションの後ろ、コマンドの前に置く引数の数 (timeout 10 terraform apply の 10)
    operands: int = 0
    # 後ろのコマンドを実行するサブコマンド (aws-vault exec の exec)。空なら無い。
    # ほかのサブコマンド (aws-vault list) は、後ろのコマンドを実行しないので前置きとして扱わない
    subcommand: str = ""


PREFIX_COMMANDS: Final[dict[str, Prefix]] = {
    "env": Prefix(frozenset({"-u", "--unset", "-C", "--chdir"})),
    "sudo": Prefix(
        frozenset(
            {"-u", "--user", "-g", "--group", "-h", "--host", "-p", "--prompt", "-C", "--close-from", "-D", "--chdir"}
            | {"-r", "--role", "-t", "--type", "-T", "--command-timeout", "-U", "--other-user", "-R", "--chroot"}
        )
    ),
    "doas": Prefix(frozenset({"-u", "-C"})),
    "time": Prefix(frozenset({"-f", "--format", "-o", "--output"})),
    "nohup": Prefix(),
    "command": Prefix(),
    "builtin": Prefix(),
    "exec": Prefix(frozenset({"-a"})),
    "xargs": Prefix(
        frozenset(
            {"-I", "-L", "-n", "--max-args", "-P", "--max-procs", "-s", "--max-chars", "-d", "--delimiter"}
            | {"-E", "-a", "--arg-file", "--process-slot-var"}
        )
    ),
    "nice": Prefix(frozenset({"-n", "--adjustment"})),
    "timeout": Prefix(frozenset({"-s", "--signal", "-k", "--kill-after"}), operands=1),
    "stdbuf": Prefix(frozenset({"-i", "--input", "-o", "--output", "-e", "--error"})),
    "caffeinate": Prefix(frozenset({"-t", "-w"})),
    "ionice": Prefix(frozenset({"-c", "--class", "-n", "--classdata"})),
    "setsid": Prefix(),
    # aws-vault exec <profile> [--] <コマンド>。値を取るオプションは、exec のもの (--duration、--region、
    # --mfa-token) と全体のもの (--backend など)。https://github.com/99designs/aws-vault の
    # cli/exec.go と cli/global.go で確かめた
    "aws-vault": Prefix(
        frozenset({"-d", "--duration", "--region", "-t", "--mfa-token", "--backend", "--prompt", "--keychain"})
        | frozenset({"--secret-service-collection", "--pass-dir", "--pass-cmd", "--pass-prefix", "--file-dir"}),
        operands=1,
        subcommand="exec",
    ),
    # direnv exec <dir> <コマンド>
    "direnv": Prefix(operands=1, subcommand="exec"),
}
# 前置きのオプションの終わり (sudo -- terraform apply)
END_OF_OPTIONS: Final = "--"
# 環境変数の代入 (AWS_PROFILE=dev terraform apply の AWS_PROFILE=dev)
ASSIGNMENT: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# コマンドの区切りの記号。字句に分けるとき、これらだけからなる字句を区切りとして扱う
SEPARATOR_CHARS: Final = ";&|()"
SEPARATORS: Final = frozenset(SEPARATOR_CHARS)
# クォートの外の改行を置き換える、コマンドの区切り
COMMAND_SEPARATOR: Final = ";"
NEWLINE: Final = "\n"

# シェルの文字列で意味を持つ文字
BACKSLASH: Final = "\\"
BACKTICK: Final = "`"
SINGLE_QUOTE: Final = "'"
DOUBLE_QUOTE: Final = '"'
QUOTES: Final = frozenset({SINGLE_QUOTE, DOUBLE_QUOTE})
OPEN_PAREN: Final = "("
CLOSE_PAREN: Final = ")"
# バックスラッシュと、それが外す 1 文字の長さ。2 文字まとめて読み飛ばす
ESCAPE_LENGTH: Final = 2

# split_words で字句に分けるときの状態 (shlex.shlex の read_token の状態と同じ)。このほか、
# クォートの中ではそのクォートの文字 (SINGLE_QUOTE / DOUBLE_QUOTE)、バックスラッシュの直後は BACKSLASH を状態にする
LEX_SPACE: Final = " "
LEX_WORD: Final = "a"
LEX_PUNCTUATION: Final = "c"
# shlex.shlex の既定の、字句の間の空白と、コメントの始まり
LEX_WHITESPACE: Final = frozenset(" \t\r\n")
LEX_COMMENT_START: Final = "#"
# バックスラッシュが次の文字を外すクォート。シングルクォートの中のバックスラッシュは、ただの文字
LEX_ESCAPED_QUOTES: Final = frozenset({DOUBLE_QUOTE})

# 入れ子 (bash -c、eval、コマンド置換、シェルに渡す heredoc、find -exec) を調べる深さの上限。
# これより深いものは調べずに通す (入れ子を重ねた入力で、時間がかからないようにするため)
MAX_NESTED_DEPTH: Final = 3

# 中身をコマンドとして実行するシェル
SHELL_COMMANDS: Final = frozenset({"bash", "sh", "zsh"})
# 文字列をコマンドとして実行させるシェルのオプション。-c と、-lc / -ec のようにまとめた形
SHELL_COMMAND_OPTION: Final = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
# ヒアストリング: bash <<< "terraform apply"、bash <<<"terraform apply"
HERESTRING: Final = "<<<"
EVAL_COMMAND: Final = "eval"
# eval が引数をつなぐ文字
EVAL_ARG_SEPARATOR: Final = " "
FIND_COMMAND: Final = "find"
# find で、後ろのコマンドを実行するアクション
FIND_EXEC_ACTIONS: Final = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
# find のコマンドの終わりを、区切りの ; と区別するための印。NUL は入力から除くので、入力の文字と重ならない
FIND_TERMINATOR_MARKER: Final = "\x00find-end\x00"
# find -exec の終わり: \; ';' ";" (区切りの ; と区別できるよう、字句に分ける前に印に置き換える)
FIND_TERMINATOR: Final = re.compile(r"(?<=\s)(?:\\;|';'|\";\")(?=\s|$)")
FIND_TERMINATORS: Final = frozenset({FIND_TERMINATOR_MARKER, ";", "+"})

# コマンド置換の中で、バックスラッシュを外す文字 (`echo \`ls\`` の \` など)
BACKTICK_ESCAPE: Final = re.compile(r"\\([$`\\])")
# ダブルクォートの中のコマンド置換の始まり: "$(terraform apply)"
DOLLAR_PAREN: Final = "$("

# heredoc の開始 (<<EOF) を置き換える印。字句に分けた後で、どの本文かを引けるよう番号を入れる。
# NUL はシェルのコマンドの文字列に現れないため入力から除き、入力の文字と重ならないようにする
NUL: Final = "\x00"
HEREDOC_MARKER: Final = "\x00heredoc{index}\x00"
# 上の印の字句。1 つ目のグループが本文の番号
HEREDOC_MARKER_TOKEN: Final = re.compile(r"\x00heredoc(\d+)\x00")
HEREDOC_MARKER_INDEX_GROUP: Final = 1

# heredoc の開始: <<EOF、<< EOF、<<'EOF'、<<"EOF"、<<\EOF、<<-EOF (<<< はヒアストリングなので含めない)
# 1 つ目のグループは <<- の -、2 つ目は区切りの語 (クォートを外す前)
HEREDOC_START: Final = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|()<>'\"\\])+)")
HEREDOC_DASH_GROUP: Final = 1
HEREDOC_WORD_GROUP: Final = 2
# 区切りの語の部品: 'EOF' / "EOF" / \E / EOF。どれか 1 つのグループだけが一致する
HEREDOC_WORD_PART: Final = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|\\(.)|([^'\"\\]+)")
# <<- のとき、終わりの行の先頭で許される文字
HEREDOC_DASH_INDENT: Final = "\t"

# 入力の中の位置 (開始, 終了)。終了は含まない
type Span = tuple[int, int]


class HookInput(TypedDict):
    """Claude Code が PreToolUse の hook に渡す JSON のうち、使うキー

    実行時には検査されないため、値は text_value で型を確かめてから読む。
    tool_input が辞書であることだけは read_payload で確かめる。
    """

    tool_name: NotRequired[str]
    # ツールに渡す引数。Bash は command、run_script は code を使う
    tool_input: NotRequired[dict[str, object]]
    cwd: NotRequired[str]


class Config(NamedTuple):
    """プロジェクトの設定 (.claude/aws-guard.json)"""

    # 止める just のレシピ (infra::deploy はモジュールを外した deploy と比べる)
    just_recipes: frozenset[str] = frozenset()
    # 止めるスクリプトのファイル名 (パスを外した名前と比べる)
    scripts: frozenset[str] = frozenset()


def text_value(values: Mapping[str, object], key: str) -> str:
    """文字列であるべき値を返す。無い、または文字列でない場合は空文字列にする"""
    value = values.get(key, "")
    return value if isinstance(value, str) else ""


def is_hook_input(value: object) -> TypeGuard[HookInput]:
    """検査できる形の入力かを返す (辞書で、tool_input があれば辞書)"""
    return isinstance(value, dict) and isinstance(value.get("tool_input", {}), dict)


def read_payload() -> HookInput | None:
    """標準入力の JSON を読む。読めない、または想定外の形の場合は None (検査できないので通す)

    ロケールが UTF-8 でない環境でも日本語を読み書きできるよう、入出力を UTF-8 にする。
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding=OUTPUT_ENCODING, errors=OUTPUT_ERRORS)
    try:
        payload = json.loads(sys.stdin.buffer.read())
    # RecursionError: [ を何十万も並べたような、深く入れ子にした JSON
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        return None
    return payload if is_hook_input(payload) else None


def project_dir(payload: HookInput) -> Path:
    """フックを実行したプロジェクトのルートを返す"""
    return Path(os.environ.get(PROJECT_DIR_ENV) or text_value(payload, "cwd") or CURRENT_DIR)


def load_config(root: Path) -> Config:
    """プロジェクトの設定を読む。無い、または読めない場合は空の設定を返す"""
    try:
        config = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
    # RecursionError: 深く入れ子にした JSON。ValueError の仲間ではないので、別に捕まえる。
    # 読めない設定は、JSON として壊れているときと同じく、設定が無いものとして扱う
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return Config()
    # 辞書でない設定は、無い場合と同じに扱う
    if not isinstance(config, dict):
        return Config()
    return Config(
        just_recipes=string_set(config.get(CONFIG_JUST_RECIPES_KEY, [])),
        scripts=string_set(config.get(CONFIG_SCRIPTS_KEY, [])),
    )


def string_set(value: object) -> frozenset[str]:
    """設定の一覧を集合にする

    止めるものが減らないよう、壊れた設定からも使える文字列は残す。
    文字列 1 つはその 1 つの一覧とし、リストは文字列の要素だけを使う。それ以外は空にする。
    """
    if isinstance(value, str):
        return frozenset({value})
    if isinstance(value, list):
        return frozenset(item for item in value if isinstance(item, str))
    return frozenset()


def heredoc_delimiter(word: str) -> str:
    """<<'EOF' や <<E"O"F の語から、シェルと同じくクォートとバックスラッシュを外した区切りの語を返す"""
    return "".join(part.group(part.lastindex or 0) for part in HEREDOC_WORD_PART.finditer(word))


class Heredoc(NamedTuple):
    """入力の中の heredoc 1 つの位置"""

    # 開始 (<<EOF) の範囲
    operator: Span
    # 本文の範囲 (終わりの行を含まない)
    body: Span
    # 終わりの行の、後ろの改行の次の位置
    end: int


def heredoc_spans(command: str) -> list[Heredoc]:
    """heredoc の開始と本文、終わりの行の位置を、見つけた順に返す

    シェルと同じく、本文は開始の行の次の行から、区切りの語だけの行の手前まで。
    <<- のときは、終わりの行の先頭のタブを許す。同じ行に開始が複数あれば、本文は順に続く。
    本文の中の << は、heredoc の開始として扱わない。
    終わりの行が無いもの (シェルでは入力の最後までが本文になる) は、heredoc として扱わない。
    << がクォートの中の文字などで heredoc でない場合に、後ろのコマンドを調べずに通さないため。
    """
    lines = command.split(NEWLINE)
    line_starts = [0]
    for line in lines[:-1]:
        line_starts.append(line_starts[-1] + len(line) + len(NEWLINE))

    # 行の中身ごとに、その行の番号を引けるようにする。開始ごとに後ろの行を読み直すと、
    # 閉じていない開始が続く入力で、時間が入力の長さの 2 乗に増えるため
    exact_lines: dict[str, list[int]] = {}
    dash_lines: dict[str, list[int]] = {}
    for number, line in enumerate(lines):
        exact_lines.setdefault(line, []).append(number)
        dash_lines.setdefault(line.lstrip(HEREDOC_DASH_INDENT), []).append(number)

    heredocs: list[Heredoc] = []
    number = 0
    while number < len(lines):
        body_line = number + 1
        for start in HEREDOC_START.finditer(lines[number]):
            lookup = dash_lines if start.group(HEREDOC_DASH_GROUP) else exact_lines
            candidates = lookup.get(heredoc_delimiter(start.group(HEREDOC_WORD_GROUP)), [])
            index = bisect.bisect_left(candidates, body_line)
            if index == len(candidates):
                continue
            end_line = candidates[index]
            offset = line_starts[number]
            heredocs.append(
                Heredoc(
                    operator=(offset + start.start(), offset + start.end()),
                    body=(line_starts[body_line], line_starts[end_line]),
                    # 終わりの行は、その後ろの改行まで除く
                    end=line_starts[end_line] + len(lines[end_line]) + len(NEWLINE),
                )
            )
            body_line = end_line + 1
        # 本文と終わりの行は命令ではないので、開始を探さずに飛ばす
        number = body_line
    return heredocs


def replace_heredocs(command: str, bodies: list[str]) -> str:
    """heredoc の開始 (<<EOF) を印 (HEREDOC_MARKER) に置き換え、本文と終わりの行を取り除く

    本文は bodies の後ろに足し、印にはその番号を入れる。開始の行の残りは残す。
    シェルに渡す heredoc の本文を、字句に分けた後で引けるようにするため。
    """
    edits: list[tuple[int, int, str]] = []
    for heredoc in heredoc_spans(command):
        marker = HEREDOC_MARKER.format(index=len(bodies))
        bodies.append(command[heredoc.body[0] : heredoc.body[1]])
        # 印が前後の文字とつながって 1 つの字句にならないよう、空白で挟む
        edits.append((*heredoc.operator, f" {marker} "))
        edits.append((heredoc.body[0], heredoc.end, ""))
    # 同じ行に開始が 2 つあると、2 つ目の開始は 1 つ目の本文より前にあるため、位置の順に並べ直す
    edits.sort()
    pieces: list[str] = []
    pos = 0
    for start, end, text in edits:
        pieces.append(command[pos:start])
        pieces.append(text)
        pos = end
    pieces.append(command[pos:])
    return "".join(pieces)


def backtick_end(text: str, start: int) -> int:
    """start から、バッククォートのコマンド置換を閉じる ` の位置を返す。無ければ -1

    シェルと同じく、バックスラッシュの付いていない最初の ` で閉じる (クォートは見ない)。
    """
    i = start
    while i < len(text):
        if text[i] == BACKSLASH:
            i += ESCAPE_LENGTH
            continue
        if text[i] == BACKTICK:
            return i
        i += 1
    return -1


def paren_end(text: str, start: int) -> int:
    """start から、$( を閉じる ) の位置を返す。無ければ -1

    中のクォートの中の括弧と、バックスラッシュを付けた括弧は数えない。
    """
    # start は $( の直後なので、括弧を 1 つ開いたところから数える
    depth = 1
    # 今いるクォート。クォートの外なら None
    quote: str | None = None
    # 直前の文字がバックスラッシュで、この文字が文字として扱われるか
    escaped = False
    # 閉じる括弧の手前までだけを読むよう、text[start:] を作らずに添字で回す
    for i in range(start, len(text)):
        ch = text[i]
        if escaped:
            escaped = False
            continue
        # シングルクォートの中のバックスラッシュは文字
        if ch == BACKSLASH and quote != SINGLE_QUOTE:
            escaped = True
            continue
        if quote is None and ch == OPEN_PAREN:
            depth += 1
            continue
        if quote is None and ch == CLOSE_PAREN:
            depth -= 1
            if depth == 0:
                return i
            continue
        # クォートの外でクォートを開き、同じクォートで閉じる (もう一方のクォートは中の文字)
        if quote is None and ch in QUOTES:
            quote = ch
            continue
        if ch == quote:
            quote = None
    return -1


def take_substitutions(text: str) -> tuple[str, list[str]]:
    """コマンド置換を取り出し、取り出した後の文字列と、それぞれの中身を返す

    取り出すのは、クォートの外とダブルクォートの中のバッククォート (`...`) と、ダブルクォートの中の $(...)。
    クォートの外の $(...) は、( ) が区切りなのでそのまま調べられる。
    シングルクォートの中と、バックスラッシュを付けたものは文字なので取り出さない。
    """
    outer: list[str] = []
    inner: list[str] = []
    # 今いるクォート。クォートの外なら None
    quote: str | None = None
    # 閉じていない $( が続く入力で、毎回入力の最後まで探して時間が 2 乗に増えないよう、1 度失敗したら探さない
    paren_failed = False
    i = 0
    while i < len(text):
        ch = text[i]
        # バックスラッシュと、それが外す文字は、そのまま残す (シングルクォートの中では、どちらもただの文字)
        if ch == BACKSLASH and quote != SINGLE_QUOTE:
            outer.append(text[i : i + ESCAPE_LENGTH])
            i += ESCAPE_LENGTH
            continue
        # バッククォートのコマンド置換。閉じていなければ、ただの文字として下で残す
        if ch == BACKTICK and quote != SINGLE_QUOTE and (end := backtick_end(text, i + 1)) >= 0:
            inner.append(BACKTICK_ESCAPE.sub(r"\1", text[i + 1 : end]))
            i = end + 1
            continue
        # ダブルクォートの中の $(...)
        if quote == DOUBLE_QUOTE and not paren_failed and text.startswith(DOLLAR_PAREN, i):
            end = paren_end(text, i + len(DOLLAR_PAREN))
            if end >= 0:
                inner.append(text[i + len(DOLLAR_PAREN) : end])
                i = end + 1
                continue
            paren_failed = True
        outer.append(ch)
        i += 1
        # クォートの外でクォートを開き、同じクォートで閉じる (もう一方のクォートは中の文字)
        if quote is None and ch in QUOTES:
            quote = ch
            continue
        if ch == quote:
            quote = None
    return "".join(outer), inner


def newlines_to_separators(command: str) -> str:
    """クォートの外にある改行だけを ; に置き換える (クォートの中の改行は文字列の一部のため残す)"""
    out: list[str] = []
    # 今いるクォート。クォートの外なら None
    quote: str | None = None
    # 直前の文字がバックスラッシュで、この文字が文字として扱われるか
    escaped = False
    for ch in command:
        if not escaped and quote is None and ch == NEWLINE:
            out.append(COMMAND_SEPARATOR)
            continue
        out.append(ch)
        if escaped:
            escaped = False
            continue
        # シングルクォートの中のバックスラッシュは文字
        if ch == BACKSLASH and quote != SINGLE_QUOTE:
            escaped = True
            continue
        # クォートの外でクォートを開き、同じクォートで閉じる (もう一方のクォートは中の文字)
        if quote is None and ch in QUOTES:
            quote = ch
            continue
        if ch == quote:
            quote = None
    return "".join(out)


def skip_line(text: str, pos: int) -> int:
    """pos から行の終わりまで (改行を含む) を読み飛ばし、次の行の先頭の位置を返す。改行が無ければ文字列の長さ"""
    end = text.find(NEWLINE, pos)
    return len(text) if end < 0 else end + len(NEWLINE)


def split_words(text: str) -> list[str]:
    """クォートを考えて字句に分ける。区切りの記号 (SEPARATOR_CHARS) の並びは、1 つの字句にする

    shlex.shlex(text, posix=True, punctuation_chars=SEPARATOR_CHARS) に whitespace_split = True を付けたものと、
    同じ字句を返し、同じ入力で ValueError を出す (閉じていないクォート、最後の文字がバックスラッシュ)。
    shlex は字句を 1 文字ずつ文字列につなぐため、長い字句 (クォートの中の長い文字列など) で、
    時間が字句の長さの 2 乗に増える。ここでは文字をリストに集め、時間を入力の長さに比例させる。
    shlex と同じく、# から行の終わりまでをコメントとして読み捨てる。
    """
    words: list[str] = []
    length = len(text)
    pos = 0
    # 状態。None は入力の終わり
    state: str | None = LEX_SPACE
    while state is not None:
        # 1 つの字句を読む
        chars: list[str] = []
        # 字句がクォートを含むか ('' のような空の字句も 1 つの字句にする)
        quoted = False
        # バックスラッシュの直後の文字を読んだ後に戻る状態
        escaped_state = LEX_SPACE
        while True:
            ch = text[pos] if pos < length else ""
            pos += 1
            if state == LEX_SPACE:
                if not ch:
                    state = None
                    break
                if ch in LEX_WHITESPACE:
                    if chars or quoted:
                        break
                    continue
                if ch == LEX_COMMENT_START:
                    pos = skip_line(text, pos)
                    continue
                if ch == BACKSLASH:
                    escaped_state = LEX_WORD
                    state = BACKSLASH
                    continue
                if ch in SEPARATORS:
                    chars = [ch]
                    state = LEX_PUNCTUATION
                    continue
                if ch in QUOTES:
                    state = ch
                    continue
                chars = [ch]
                state = LEX_WORD
                continue
            if state in QUOTES:
                quoted = True
                if not ch:
                    raise ValueError("No closing quotation")
                if ch == state:
                    state = LEX_WORD
                    continue
                if ch == BACKSLASH and state in LEX_ESCAPED_QUOTES:
                    escaped_state = state
                    state = BACKSLASH
                    continue
                chars.append(ch)
                continue
            if state == BACKSLASH:
                if not ch:
                    raise ValueError("No escaped character")
                # クォートの中では、クォートとバックスラッシュだけを外す。ほかの文字の前のバックスラッシュは残す
                if escaped_state in QUOTES and ch not in {BACKSLASH, escaped_state}:
                    chars.append(BACKSLASH)
                chars.append(ch)
                state = escaped_state
                continue
            # ここからは語の中 (LEX_WORD) か、区切りの記号の並びの中 (LEX_PUNCTUATION)
            if not ch:
                state = None
                break
            if ch in LEX_WHITESPACE:
                state = LEX_SPACE
                if chars or quoted:
                    break
                continue
            if ch == LEX_COMMENT_START:
                pos = skip_line(text, pos)
                state = LEX_SPACE
                if chars or quoted:
                    break
                continue
            if state == LEX_PUNCTUATION:
                if ch in SEPARATORS:
                    chars.append(ch)
                    continue
                # 区切りの記号でない文字は、次の字句の始まりとして読み直す
                pos -= 1
                state = LEX_SPACE
                break
            if ch in QUOTES:
                state = ch
                continue
            if ch == BACKSLASH:
                escaped_state = LEX_WORD
                state = BACKSLASH
                continue
            if ch not in SEPARATORS:
                chars.append(ch)
                continue
            # 語の後ろの区切りの記号は、次の字句の始まりとして読み直す
            pos -= 1
            state = LEX_SPACE
            if chars or quoted:
                break
        word = "".join(chars)
        # shlex と同じく、クォートを含まない空の字句は入力の終わりとして扱う
        if not word and not quoted:
            break
        words.append(word)
    return words


def split_segments(text: str) -> list[list[str]]:
    """クォートを考えて字句に分け、区切りの記号ごとに字句の並びを返す (heredoc は取り除いた後の文字列を渡す)"""
    text = newlines_to_separators(FIND_TERMINATOR.sub(FIND_TERMINATOR_MARKER, text))
    try:
        tokens = split_words(text)
    except ValueError:
        tokens = text.split()

    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok and SEPARATORS.issuperset(tok):
            segments.append(current)
            current = []
            continue
        current.append(tok)
    segments.append(current)
    return [segment for segment in segments if segment]


def command_name(token: str) -> str:
    """/usr/bin/env のようなパスから、コマンドの名前 (env) を返す"""
    _, _, name = token.rpartition(PATH_SEPARATOR)
    return name


def skip_prefix_arguments(tokens: list[str], index: int, prefix: Prefix) -> int | None:
    """前置きの後ろの、オプションとその値、サブコマンド、コマンドの前の引数を読み飛ばし、次の字句の位置を返す

    オプションは、引数の前後どちらにあっても読み飛ばす (aws-vault exec prof --no-session -- terraform apply)。
    サブコマンドが決まりと違うとき (aws-vault list) は、後ろのコマンドを実行しないので None を返す。
    """
    # 順に読み飛ばす語。サブコマンドはその文字と比べ、引数 (None) は何でもよい
    expected: list[str | None] = [prefix.subcommand] if prefix.subcommand else []
    expected += [None] * prefix.operands
    options_ended = False
    while index < len(tokens):
        token = tokens[index]
        if not options_ended and token.startswith(OPTION_PREFIX):
            index += 1
            if token == END_OF_OPTIONS:
                options_ended = True
                continue
            # 値を取るオプションは、値の語も読み飛ばす
            if token in prefix.value_options:
                index += 1
            continue
        if not expected:
            break
        word = expected.pop(0)
        if word is not None and token != word:
            return None
        index += 1
    return min(index, len(tokens))


def strip_prefix(tokens: list[str]) -> list[str]:
    """環境変数の代入 (A=b) と、env や sudo などの前置き (とそのオプション) を外す"""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if ASSIGNMENT.match(tok):
            i += 1
            continue
        prefix = PREFIX_COMMANDS.get(command_name(tok))
        if prefix is None:
            break
        skipped = skip_prefix_arguments(tokens, i + 1, prefix)
        if skipped is None:
            break
        i = skipped
    return tokens[i:]


def non_flags(tokens: list[str]) -> list[str]:
    """オプション (- で始まる語) を除いた語を返す"""
    return [token for token in tokens if not token.startswith(OPTION_PREFIX)]


def check_terraform(cmd: str, args: list[str]) -> str | None:
    words = non_flags(args)
    if not words:
        return None
    subcommand, *rest = words
    if subcommand in TERRAFORM_DENY:
        return f"{cmd} {subcommand}"
    if subcommand == TERRAFORM_STATE and rest and rest[0] in TERRAFORM_STATE_DENY:
        return f"{cmd} {TERRAFORM_STATE} {rest[0]}"
    return None


def check_subcommand(cmd: str, args: list[str], deny: frozenset[str]) -> str | None:
    words = non_flags(args)
    if words and words[0] in deny:
        return f"{cmd} {words[0]}"
    return None


def check_just(args: list[str], recipes: frozenset[str]) -> str | None:
    # infra::deploy は、モジュールを外したレシピの名前 (deploy) で比べる
    word = next((word for word in non_flags(args) if word.split(JUST_MODULE_SEPARATOR)[-1] in recipes), None)
    if word is None:
        return None
    return f"{JUST_COMMAND} {word}"


def docker_option_words(option: str) -> int:
    """docker のグローバルオプションの語 1 つについて、値の語も合わせて読み飛ばす語の数を返す

    --context=prod や -cprod のように値を付けた形は 1 語、--context prod は 2 語。
    短いオプションの束 (`-Dc prod`) は、値を取るものが束の最後にあるときだけ、次の語が値になる。
    束の途中にあれば、その後ろの文字が値になる (`-cDx` は -c の値が Dx)。
    """
    if OPTION_VALUE_SEPARATOR in option:
        return DOCKER_OPTION_WORDS
    if option in DOCKER_VALUE_OPTIONS:
        return DOCKER_OPTION_WITH_VALUE_WORDS
    if option.startswith(DOCKER_LONG_OPTION_PREFIX):
        return DOCKER_OPTION_WORDS
    cluster = option.removeprefix(OPTION_PREFIX)
    for index, char in enumerate(cluster):
        if char not in DOCKER_VALUE_SHORT_CHARS:
            continue
        # 値を取るものの後ろに文字があれば、それが値
        if index + 1 < len(cluster):
            return DOCKER_OPTION_WORDS
        return DOCKER_OPTION_WITH_VALUE_WORDS
    return DOCKER_OPTION_WORDS


def docker_subcommand(args: list[str]) -> list[str]:
    """docker のグローバルオプション (とその値) を読み飛ばし、サブコマンドからの語を返す"""
    i = 0
    while i < len(args) and args[i].startswith(OPTION_PREFIX):
        i += docker_option_words(args[i])
    return args[i:]


def check_docker(args: list[str]) -> str | None:
    """docker push / docker image push を、グローバルオプションの後ろで探す"""
    if DOCKER_PUSH not in docker_subcommand(args)[:DOCKER_PUSH_WORDS]:
        return None
    return f"{DOCKER_COMMAND} {DOCKER_PUSH}"


def check_aws(args: list[str]) -> str | None:
    i = 0
    while i < len(args) and args[i].startswith(OPTION_PREFIX):
        opt = args[i]
        i += 1
        if (
            OPTION_VALUE_SEPARATOR not in opt
            and opt not in AWS_BOOL_OPTIONS
            and i < len(args)
            and not args[i].startswith(OPTION_PREFIX)
        ):
            i += 1
    rest = args[i:]
    if len(rest) < AWS_MIN_SUBCOMMAND_WORDS:
        return None
    service, operation = rest[0], rest[1]
    if operation in AWS_ALLOW_EXACT or operation.startswith(AWS_ALLOW_PREFIXES):
        return None
    if operation in AWS_ALLOW_BY_SERVICE.get(service, frozenset()):
        return None
    return f"{AWS_COMMAND} {service} {operation}"


def check_nested_command(command: str, config: Config, depth: int, heredocs: list[str]) -> str | None:
    """入れ子の文字列 (bash -c、eval、コマンド置換、シェルに渡す heredoc) を、1 段深くして調べる"""
    if depth >= MAX_NESTED_DEPTH:
        return None
    return check_command(command, config, depth + 1, heredocs)


def check_shell(args: list[str], config: Config, depth: int, heredocs: list[str]) -> str | None:
    """bash / sh / zsh の、-c の文字列、標準入力に渡す heredoc とヒアストリング、スクリプトのファイル名を調べる"""
    for index, arg in enumerate(args):
        if SHELL_COMMAND_OPTION.fullmatch(arg):
            # -c の後ろの、オプションでない最初の引数が実行する文字列。標準入力は命令として読まない
            command = next((a for a in args[index + 1 :] if not a.startswith(OPTION_PREFIX)), None)
            if command is None:
                return None
            return check_nested_command(command, config, depth, heredocs)

    for index, arg in enumerate(args):
        if command_name(arg) in config.scripts:
            return arg
        body = shell_stdin(args, index, heredocs)
        if body is None:
            continue
        found = check_nested_command(body, config, depth, heredocs)
        if found:
            return found
    return None


def shell_stdin(args: list[str], index: int, heredocs: list[str]) -> str | None:
    """args[index] が、シェルの標準入力に渡す heredoc の印かヒアストリングなら、渡す中身を返す。違えば None"""
    arg = args[index]
    marker = HEREDOC_MARKER_TOKEN.fullmatch(arg)
    if marker and (body_index := int(marker.group(HEREDOC_MARKER_INDEX_GROUP))) < len(heredocs):
        return heredocs[body_index]
    # bash <<< "terraform apply"
    if arg == HERESTRING and index + 1 < len(args):
        return args[index + 1]
    # bash <<<"terraform apply"。<<< の後ろに何も無ければ空の文字列
    if arg.startswith(HERESTRING):
        return arg[len(HERESTRING) :]
    return None


def find_exec_commands(args: list[str]) -> list[list[str]]:
    """find の引数から、-exec などで実行するコマンドの字句の並びを返す (終わりが無ければ最後まで)"""
    commands: list[list[str]] = []
    current: list[str] | None = None
    for arg in args:
        # -exec などの前は、コマンドではない (検索の条件)
        if current is None:
            if arg in FIND_EXEC_ACTIONS:
                current = []
            continue
        if arg in FIND_TERMINATORS:
            commands.append(current)
            current = None
            continue
        current.append(arg)
    if current:
        commands.append(current)
    return commands


def check_find(args: list[str], config: Config, depth: int, heredocs: list[str]) -> str | None:
    """find の -exec / -execdir / -ok / -okdir で実行するコマンドを、1 段深くして調べる"""
    if depth >= MAX_NESTED_DEPTH:
        return None
    for tokens in find_exec_commands(args):
        found = check_segment(tokens, config, depth + 1, heredocs)
        if found:
            return found
    return None


def check_segment(tokens: list[str], config: Config, depth: int, heredocs: list[str]) -> str | None:
    tokens = strip_prefix(tokens)
    if not tokens:
        return None
    cmd = command_name(tokens[0])
    args = tokens[1:]

    if cmd in SHELL_COMMANDS:
        return check_shell(args, config, depth, heredocs)
    if cmd == EVAL_COMMAND:
        # eval は引数を空白でつないで、コマンドとして読み直す
        return check_nested_command(EVAL_ARG_SEPARATOR.join(args), config, depth, heredocs)
    if cmd == FIND_COMMAND:
        return check_find(args, config, depth, heredocs)
    if cmd in TERRAFORM_COMMANDS:
        return check_terraform(cmd, args)
    if cmd == CDK_COMMAND:
        return check_subcommand(cmd, args, CDK_DENY)
    if cmd == SAM_COMMAND:
        return check_subcommand(cmd, args, SAM_DENY)
    if cmd == JUST_COMMAND:
        return check_just(args, config.just_recipes)
    if cmd in config.scripts:
        return tokens[0]
    if cmd == DOCKER_COMMAND:
        return check_docker(args)
    if cmd == AWS_COMMAND:
        return check_aws(args)
    return None


def check_command(command: str, config: Config, depth: int = 0, heredocs: list[str] | None = None) -> str | None:
    """コマンドの文字列を調べ、止める操作があればその説明を返す

    heredocs は、入れ子を調べるときに外側の heredoc の本文を引き継ぐためのもの。外から呼ぶときは渡さない。
    """
    if heredocs is None:
        heredocs = []
        # heredoc と find の印を入力の文字と取り違えないよう、シェルの文字列に現れない NUL を除く
        command = command.replace(NUL, "")
    text, substitutions = take_substitutions(replace_heredocs(command, heredocs))
    for substitution in substitutions:
        found = check_nested_command(substitution, config, depth, heredocs)
        if found:
            return found
    for segment in split_segments(text):
        found = check_segment(segment, config, depth, heredocs)
        if found:
            return found
    return None


def is_boto3_read(operation: str) -> bool:
    """boto3 の操作が読み取りかを返す"""
    return operation in BOTO3_ALLOW_EXACT or operation.startswith(BOTO3_ALLOW_PREFIXES)


def check_boto3(code: str) -> str | None:
    """AWS MCP の run_script に渡す Python を調べる"""
    helper = next((name for name in AWS_MCP_HELPER.findall(code) if name not in AWS_MCP_ALLOW), None)
    if helper is not None:
        return f"aws_mcp.{helper} (中身を確かめられないヘルパ)"

    if BOTO3_CALL not in code:
        return None
    operations = [match.group(BOTO3_OPERATION_GROUP) for match in BOTO3_OPERATION.finditer(code)]
    if not operations:
        return f"{BOTO3_CALL} (operation_name を文字列で書いていないため、読み取りか確かめられない)"
    operation = next((operation for operation in operations if not is_boto3_read(operation)), None)
    if operation is None:
        return None
    return f"{BOTO3_CALL} {operation}"


def check(payload: HookInput) -> str | None:
    """止める操作があれば、その説明を返す"""
    tool = text_value(payload, "tool_name")
    tool_input = payload.get("tool_input", {})
    if tool == BASH_TOOL:
        return check_command(text_value(tool_input, "command"), load_config(project_dir(payload)))
    if tool.endswith(RUN_SCRIPT_TOOL_SUFFIX) and AWS_TOOL_MARKER in tool.lower():
        return check_boto3(text_value(tool_input, "code"))
    return None


def quote_value(value: str) -> str:
    """文言に入れる外の値を、MAX_QUOTED_CHARS 文字で切ってから repr にする (制御文字もエスケープする)

    gh-flow の _github_rules.quote_value と同じもの (プラグイン同士でファイルを共有できないため、それぞれが持つ)。
    """
    if len(value) <= MAX_QUOTED_CHARS:
        return repr(value)
    return f"{value[:MAX_QUOTED_CHARS]!r}{TRUNCATED_MARK}"


def main() -> int:
    payload = read_payload()
    if payload is None:
        return EXIT_ALLOW
    found = check(payload)
    if not found:
        return EXIT_ALLOW
    print(
        # 止めた操作には、利用者のコマンドの語 (ESC や改行を含み、長さに上限が無い) が入るため、切ってエスケープする
        f"AWS を変更する操作は、ユーザーだけが実行する決まりです (aws-guard): {quote_value(found)}\n"
        "実行するコマンドをユーザーに伝え、実行を依頼してください。",
        file=sys.stderr,
    )
    return EXIT_DENY
