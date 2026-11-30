#!/usr/bin/env python3
"""AWS を変更する操作を、Claude が実行しないように止める PreToolUse フック

止めるもの (Bash)
    - terraform / tofu: apply / destroy / import / taint / untaint / force-unlock
    - terraform / tofu の state: rm / mv / push / replace-provider
    - cdk: deploy / destroy / bootstrap、sam: deploy / delete / sync
    - docker push
    - aws CLI のうち、読み取り (describe / list / get など) 以外の操作
    - プロジェクトの設定 (.claude/aws-guard.json) で指定した just のレシピとスクリプト

止めるもの (AWS MCP の run_script)
    - call_boto3 の operation_name が読み取り (Describe / List / Get など) 以外のもの
    - operation_name を文字列で書いていないもの (中身を確かめられないため)

通すもの
    - terraform の init / plan / fmt / validate / output / show / state list など、tflint、trivy
    - aws CLI と boto3 の読み取り

コマンドは ; && || | ( ) 改行 で区切り、区切りごとに先頭のコマンドを見る
    - heredoc の本文と、クォートの中の文字は区切りとして扱わない (文章の中の語を、コマンドと取り違えないため)
    - heredoc の本文は、開始の次の行から、区切りの語だけの行 (<<- なら先頭のタブを許す) の手前まで。
      終わりの行が無いものは heredoc として扱わず、中も調べる
    - env / sudo / timeout / nice / aws-vault exec / direnv exec などの前置きは、
      オプションとその値、timeout の時間、aws-vault のプロファイル、direnv のディレクトリを読み飛ばして外す

次の中身も、コマンドとして同じように調べる (入れ子は MAX_NESTED_DEPTH 段まで)
    - bash / sh / zsh の -c (-lc などのまとめた形を含む) に渡した文字列
    - bash / sh / zsh に -c 無しで渡した heredoc の本文とヒアストリング (<<< の後ろ)
    - バッククォートのコマンド置換 (クォートの外とダブルクォートの中)、ダブルクォートの中の $(...)
    - eval の引数をつないだ文字列
    - find の -exec / -execdir / -ok / -okdir から ; か + までのコマンド
    - bash / sh / zsh に渡したスクリプトのファイル名 (設定の deny_scripts と比べる)

中身を文字として書いていないもの (eval "$CMD" など) は、判断できないので通す
"""

import bisect
import io
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import NamedTuple

CONFIG_PATH = Path(".claude/aws-guard.json")

TERRAFORM_COMMANDS = {"terraform", "tofu"}
TERRAFORM_DENY = {"apply", "destroy", "import", "taint", "untaint", "force-unlock"}
TERRAFORM_STATE_DENY = {"rm", "mv", "push", "replace-provider"}
CDK_DENY = {"deploy", "destroy", "bootstrap"}
SAM_DENY = {"deploy", "delete", "sync"}

# aws CLI で通す操作 (読み取りだけ)
AWS_ALLOW_PREFIXES = ("describe-", "list-", "get-", "head-", "batch-get-", "lookup-", "search-", "filter-")
AWS_ALLOW_EXACT = {"help", "wait", "tail", "ls"}
# サービスごとに通す、上の決まりに当てはまらない読み取りの操作
AWS_ALLOW_BY_SERVICE = {"dynamodb": {"scan", "query"}}
# 値を取らない aws のグローバルオプション
AWS_BOOL_OPTIONS = {"--debug", "--no-verify-ssl", "--no-paginate", "--no-sign-request", "--no-cli-pager", "--version"}
# aws <サービス> <操作> の、サービスと操作の 2 語。これより少なければ操作を呼んでいない (aws help など)
AWS_MIN_SUBCOMMAND_WORDS = 2

# boto3 (AWS MCP の run_script) で通す操作
BOTO3_ALLOW_PREFIXES = ("Describe", "List", "Get", "Head", "BatchGet", "Lookup", "Search", "Filter")
BOTO3_ALLOW_EXACT = {"Scan", "Query"}
BOTO3_OPERATION = re.compile(r"operation_name\s*=\s*(['\"])(\w+)\1")
# run_script で通す aws_mcp のヘルパ (探すだけのもの)
AWS_MCP_ALLOW = {"search_functions"}

CDK_COMMAND = "cdk"
SAM_COMMAND = "sam"
JUST_COMMAND = "just"
AWS_COMMAND = "aws"
DOCKER_COMMAND = "docker"
DOCKER_PUSH = "push"
# docker push と docker image push の両方で push を見つけるため、docker の後ろの先頭の 2 語を見る
DOCKER_PUSH_WORDS = 2
# terraform state rm などの state
TERRAFORM_STATE = "state"
# just のモジュールとレシピの区切り (infra::apply)
JUST_MODULE_SEPARATOR = "::"


class Prefix(NamedTuple):
    """後ろのコマンドを実行するだけの前置き (sudo、timeout など) の引数の形"""

    # 次の字句を値として取るオプション (-u root の -u)。--user=root や -n5 のように値を付けた形は 1 つの字句になる
    value_options: frozenset[str] = frozenset()
    # オプションの後ろ、コマンドの前に置く引数の数 (timeout 10 terraform apply の 10)
    operands: int = 0
    # 後ろのコマンドを実行するサブコマンド (aws-vault exec の exec)。空なら無い。
    # ほかのサブコマンド (aws-vault list) は、後ろのコマンドを実行しないので前置きとして扱わない
    subcommand: str = ""


PREFIX_COMMANDS: dict[str, Prefix] = {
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
END_OF_OPTIONS = "--"
# 環境変数の代入 (AWS_PROFILE=dev terraform apply の AWS_PROFILE=dev)
ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SEPARATORS = set(";&|()")

# 入れ子 (bash -c、eval、コマンド置換、シェルに渡す heredoc、find -exec) を調べる深さの上限。
# これより深いものは調べずに通す (入れ子を重ねた入力で、時間がかからないようにするため)
MAX_NESTED_DEPTH = 3

# 中身をコマンドとして実行するシェル
SHELL_COMMANDS = {"bash", "sh", "zsh"}
# 文字列をコマンドとして実行させるシェルのオプション。-c と、-lc / -ec のようにまとめた形
SHELL_COMMAND_OPTION = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
# ヒアストリング: bash <<< "terraform apply"、bash <<<"terraform apply"
HERESTRING = "<<<"
EVAL_COMMAND = "eval"
FIND_COMMAND = "find"
# find で、後ろのコマンドを実行するアクション
FIND_EXEC_ACTIONS = {"-exec", "-execdir", "-ok", "-okdir"}
# find のコマンドの終わりを、区切りの ; と区別するための印。NUL は入力から除くので、入力の文字と重ならない
FIND_TERMINATOR_MARKER = "\x00find-end\x00"
# find -exec の終わり: \; ';' ";" (区切りの ; と区別できるよう、字句に分ける前に印に置き換える)
FIND_TERMINATOR = re.compile(r"(?<=\s)(?:\\;|';'|\";\")(?=\s|$)")
FIND_TERMINATORS = {FIND_TERMINATOR_MARKER, ";", "+"}

# コマンド置換の中で、バックスラッシュを外す文字 (`echo \`ls\`` の \` など)
BACKTICK_ESCAPE = re.compile(r"\\([$`\\])")
# ダブルクォートの中のコマンド置換の始まり: "$(terraform apply)"
DOLLAR_PAREN = "$("

# heredoc の開始 (<<EOF) を置き換える印。字句に分けた後で、どの本文かを引けるよう番号を入れる。
# NUL はシェルのコマンドの文字列に現れないため入力から除き、入力の文字と重ならないようにする
NUL = "\x00"
HEREDOC_MARKER = "\x00heredoc{index}\x00"
# 上の印の字句。1 つ目のグループが本文の番号
HEREDOC_MARKER_TOKEN = re.compile(r"\x00heredoc(\d+)\x00")

# heredoc の開始: <<EOF、<< EOF、<<'EOF'、<<"EOF"、<<\EOF、<<-EOF (<<< はヒアストリングなので含めない)
# 1 つ目のグループは <<- の -、2 つ目は区切りの語 (クォートを外す前)
HEREDOC_START = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|()<>'\"\\])+)")
# 区切りの語の部品: 'EOF' / "EOF" / \E / EOF。どれか 1 つのグループだけが一致する
HEREDOC_WORD_PART = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|\\(.)|([^'\"\\]+)")
# <<- のとき、終わりの行の先頭で許される文字
HEREDOC_DASH_INDENT = "\t"


def load_config(payload):
    """プロジェクトの設定を読む。無い、または読めない場合は空の設定を返す"""
    cwd = payload.get("cwd")
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or (cwd if isinstance(cwd, str) else "") or ".")
    try:
        config = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {"just": set(), "scripts": set()}
    # 辞書でない設定は、無い場合と同じに扱う
    if not isinstance(config, dict):
        return {"just": set(), "scripts": set()}
    return {
        "just": string_set(config.get("deny_just_recipes", [])),
        "scripts": string_set(config.get("deny_scripts", [])),
    }


def string_set(value):
    """設定の一覧を集合にする

    止めるものが減らないよう、壊れた設定からも使える文字列は残す。
    文字列 1 つはその 1 つの一覧とし、リストは文字列の要素だけを使う。それ以外は空にする。
    """
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def heredoc_delimiter(word: str) -> str:
    """<<'EOF' や <<E"O"F の語から、シェルと同じくクォートとバックスラッシュを外した区切りの語を返す"""
    return "".join(part.group(part.lastindex or 0) for part in HEREDOC_WORD_PART.finditer(word))


class Heredoc(NamedTuple):
    """入力の中の heredoc 1 つの位置"""

    # 開始 (<<EOF) の範囲
    operator: tuple[int, int]
    # 本文の範囲 (終わりの行を含まない)
    body: tuple[int, int]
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
    lines = command.split("\n")
    line_starts = [0]
    for line in lines[:-1]:
        line_starts.append(line_starts[-1] + len(line) + 1)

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
            candidates = (dash_lines if start.group(1) else exact_lines).get(heredoc_delimiter(start.group(2)), [])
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
                    end=line_starts[end_line] + len(lines[end_line]) + 1,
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
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "`":
            return i
        i += 1
    return -1


def paren_end(text: str, start: int) -> int:
    """start から、$( を閉じる ) の位置を返す。無ければ -1

    中のクォートの中の括弧と、バックスラッシュを付けた括弧は数えない。
    """
    depth = 1
    quote = ""
    i = start
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = ""
        elif ch == "\\":
            i += 1
        elif quote:
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def take_substitutions(text: str) -> tuple[str, list[str]]:
    """コマンド置換を取り出し、取り出した後の文字列と、それぞれの中身を返す

    取り出すのは、クォートの外とダブルクォートの中のバッククォート (`...`) と、ダブルクォートの中の $(...)。
    クォートの外の $(...) は、( ) が区切りなのでそのまま調べられる。
    シングルクォートの中と、バックスラッシュを付けたものは文字なので取り出さない。
    """
    outer: list[str] = []
    inner: list[str] = []
    quote = ""
    # 閉じていない $( が続く入力で、毎回入力の最後まで探して時間が 2 乗に増えないよう、1 度失敗したら探さない
    paren_failed = False
    i = 0
    while i < len(text):
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = ""
        elif ch == "\\":
            outer.append(text[i : i + 2])
            i += 2
            continue
        elif ch == "`":
            end = backtick_end(text, i + 1)
            if end >= 0:
                inner.append(BACKTICK_ESCAPE.sub(r"\1", text[i + 1 : end]))
                i = end + 1
                continue
        elif quote:
            if ch == quote:
                quote = ""
            elif not paren_failed and text.startswith(DOLLAR_PAREN, i):
                end = paren_end(text, i + len(DOLLAR_PAREN))
                if end >= 0:
                    inner.append(text[i + len(DOLLAR_PAREN) : end])
                    i = end + 1
                    continue
                paren_failed = True
        elif ch in ("'", '"'):
            quote = ch
        outer.append(ch)
        i += 1
    return "".join(outer), inner


def newlines_to_separators(command):
    """クォートの外にある改行だけを ; に置き換える (クォートの中の改行は文字列の一部のため残す)"""
    out = []
    quote = None
    escaped = False
    for ch in command:
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == "\n":
            out.append(";")
            continue
        out.append(ch)
    return "".join(out)


def split_segments(text):
    """クォートを考えて字句に分け、区切りの記号ごとに字句の並びを返す (heredoc は取り除いた後の文字列を渡す)"""
    text = newlines_to_separators(FIND_TERMINATOR.sub(FIND_TERMINATOR_MARKER, text))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = text.split()

    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok and set(tok) <= SEPARATORS:
            segments.append(current)
            current = []
            continue
        current.append(tok)
    segments.append(current)
    return [s for s in segments if s]


def command_name(token: str) -> str:
    """/usr/bin/env のようなパスから、コマンドの名前 (env) を返す"""
    return token.rsplit("/", 1)[-1]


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
        if not options_ended and token.startswith("-"):
            index += 1
            if token == END_OF_OPTIONS:
                options_ended = True
            elif token in prefix.value_options:
                index += 1
            continue
        if not expected:
            break
        word = expected.pop(0)
        if word is not None and token != word:
            return None
        index += 1
    return min(index, len(tokens))


def strip_prefix(tokens):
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


def non_flags(tokens):
    return [t for t in tokens if not t.startswith("-")]


def check_terraform(cmd, args):
    words = non_flags(args)
    if not words:
        return None
    if words[0] in TERRAFORM_DENY:
        return f"{cmd} {words[0]}"
    if words[0] == TERRAFORM_STATE and len(words) > 1 and words[1] in TERRAFORM_STATE_DENY:
        return f"{cmd} {TERRAFORM_STATE} {words[1]}"
    return None


def check_subcommand(cmd, args, deny):
    words = non_flags(args)
    if words and words[0] in deny:
        return f"{cmd} {words[0]}"
    return None


def check_just(args, recipes):
    for word in non_flags(args):
        recipe = word.split(JUST_MODULE_SEPARATOR)[-1]
        if recipe in recipes:
            return f"{JUST_COMMAND} {word}"
    return None


def check_aws(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        opt = args[i]
        i += 1
        if "=" not in opt and opt not in AWS_BOOL_OPTIONS and i < len(args) and not args[i].startswith("-"):
            i += 1
    rest = args[i:]
    if len(rest) < AWS_MIN_SUBCOMMAND_WORDS:
        return None
    service, operation = rest[0], rest[1]
    if operation in AWS_ALLOW_EXACT or operation.startswith(AWS_ALLOW_PREFIXES):
        return None
    if operation in AWS_ALLOW_BY_SERVICE.get(service, set()):
        return None
    return f"{AWS_COMMAND} {service} {operation}"


def check_nested_command(command: str, config, depth: int, heredocs: list[str]) -> str | None:
    """入れ子の文字列 (bash -c、eval、コマンド置換、シェルに渡す heredoc) を、1 段深くして調べる"""
    if depth >= MAX_NESTED_DEPTH:
        return None
    return check_command(command, config, depth + 1, heredocs)


def check_shell(args: list[str], config, depth: int, heredocs: list[str]) -> str | None:
    """bash / sh / zsh の、-c の文字列、標準入力に渡す heredoc とヒアストリング、スクリプトのファイル名を調べる"""
    for index, arg in enumerate(args):
        if SHELL_COMMAND_OPTION.fullmatch(arg):
            # -c の後ろの、オプションでない最初の引数が実行する文字列。標準入力は命令として読まない
            command = next((a for a in args[index + 1 :] if not a.startswith("-")), None)
            return None if command is None else check_nested_command(command, config, depth, heredocs)

    for index, arg in enumerate(args):
        if command_name(arg) in config["scripts"]:
            return arg
        body = None
        marker = HEREDOC_MARKER_TOKEN.fullmatch(arg)
        if marker and int(marker.group(1)) < len(heredocs):
            body = heredocs[int(marker.group(1))]
        elif arg == HERESTRING and index + 1 < len(args):
            body = args[index + 1]
        elif arg.startswith(HERESTRING):
            body = arg[len(HERESTRING) :]
        if body is not None:
            found = check_nested_command(body, config, depth, heredocs)
            if found:
                return found
    return None


def find_exec_commands(args: list[str]) -> list[list[str]]:
    """find の引数から、-exec などで実行するコマンドの字句の並びを返す (終わりが無ければ最後まで)"""
    commands: list[list[str]] = []
    current: list[str] | None = None
    for arg in args:
        if current is None:
            if arg in FIND_EXEC_ACTIONS:
                current = []
        elif arg in FIND_TERMINATORS:
            commands.append(current)
            current = None
        else:
            current.append(arg)
    if current:
        commands.append(current)
    return commands


def check_find(args: list[str], config, depth: int, heredocs: list[str]) -> str | None:
    """find の -exec / -execdir / -ok / -okdir で実行するコマンドを、1 段深くして調べる"""
    if depth >= MAX_NESTED_DEPTH:
        return None
    for tokens in find_exec_commands(args):
        found = check_segment(tokens, config, depth + 1, heredocs)
        if found:
            return found
    return None


def check_segment(tokens, config, depth: int, heredocs: list[str]) -> str | None:
    tokens = strip_prefix(tokens)
    if not tokens:
        return None
    cmd = command_name(tokens[0])
    args = tokens[1:]

    if cmd in SHELL_COMMANDS:
        return check_shell(args, config, depth, heredocs)
    if cmd == EVAL_COMMAND:
        # eval は引数を空白でつないで、コマンドとして読み直す
        return check_nested_command(" ".join(args), config, depth, heredocs)
    if cmd == FIND_COMMAND:
        return check_find(args, config, depth, heredocs)
    if cmd in TERRAFORM_COMMANDS:
        return check_terraform(cmd, args)
    if cmd == CDK_COMMAND:
        return check_subcommand(cmd, args, CDK_DENY)
    if cmd == SAM_COMMAND:
        return check_subcommand(cmd, args, SAM_DENY)
    if cmd == JUST_COMMAND:
        return check_just(args, config["just"])
    if cmd in config["scripts"]:
        return tokens[0]
    if cmd == DOCKER_COMMAND and DOCKER_PUSH in args[:DOCKER_PUSH_WORDS]:
        return f"{DOCKER_COMMAND} {DOCKER_PUSH}"
    if cmd == AWS_COMMAND:
        return check_aws(args)
    return None


def check_command(command: str, config, depth: int = 0, heredocs: list[str] | None = None) -> str | None:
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


def check_boto3(code):
    """AWS MCP の run_script に渡す Python を調べる"""
    for name in re.findall(r"aws_mcp\.(\w+)", code):
        if name not in AWS_MCP_ALLOW:
            return f"aws_mcp.{name} (中身を確かめられないヘルパ)"

    if "call_boto3" not in code:
        return None
    operations = [m.group(2) for m in BOTO3_OPERATION.finditer(code)]
    if not operations:
        return "call_boto3 (operation_name を文字列で書いていないため、読み取りか確かめられない)"
    for op in operations:
        if op not in BOTO3_ALLOW_EXACT and not op.startswith(BOTO3_ALLOW_PREFIXES):
            return f"call_boto3 {op}"
    return None


def main():
    # ロケールが UTF-8 でない環境でも日本語を読み書きできるよう、入出力を UTF-8 にする
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        payload = json.loads(sys.stdin.buffer.read())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return 0
    # 想定外の形の入力は検査できないので通す
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input", {}), dict):
        return 0
    tool = payload.get("tool_name", "")
    if not isinstance(tool, str):
        tool = ""
    tool_input = payload.get("tool_input", {})
    command = tool_input.get("command", "")
    code = tool_input.get("code", "")

    if tool == "Bash":
        found = check_command(command if isinstance(command, str) else "", load_config(payload))
    elif tool.endswith("run_script") and "aws" in tool.lower():
        found = check_boto3(code if isinstance(code, str) else "")
    else:
        return 0

    if not found:
        return 0
    print(
        f"AWS を変更する操作は、ユーザーだけが実行する決まりです (aws-guard): {found}\n"
        "実行するコマンドをユーザーに伝え、実行を依頼してください。",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
