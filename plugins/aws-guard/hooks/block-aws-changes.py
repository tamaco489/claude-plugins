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
    - bash -c / sh -c に渡した文字列は、中身も同じように調べる
"""

import bisect
import io
import json
import os
import re
import shlex
import sys
from pathlib import Path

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

# boto3 (AWS MCP の run_script) で通す操作
BOTO3_ALLOW_PREFIXES = ("Describe", "List", "Get", "Head", "BatchGet", "Lookup", "Search", "Filter")
BOTO3_ALLOW_EXACT = {"Scan", "Query"}
BOTO3_OPERATION = re.compile(r"operation_name\s*=\s*(['\"])(\w+)\1")
# run_script で通す aws_mcp のヘルパ (探すだけのもの)
AWS_MCP_ALLOW = {"search_functions"}

PREFIX_COMMANDS = {"env", "sudo", "time", "nohup", "command", "exec", "xargs"}
SEPARATORS = set(";&|()")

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


def heredoc_spans(command: str) -> list[tuple[int, int]]:
    """heredoc として取り除く範囲 (開始の <<EOF と、本文から終わりの行の改行まで) を、位置の順に返す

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

    spans: list[tuple[int, int]] = []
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
            spans.append((offset + start.start(), offset + start.end()))
            # 終わりの行は、その後ろの改行まで除く
            spans.append((line_starts[body_line], line_starts[end_line] + len(lines[end_line]) + 1))
            body_line = end_line + 1
        # 本文と終わりの行は命令ではないので、開始を探さずに飛ばす
        number = body_line
    # 同じ行に開始が 2 つあると、2 つ目の開始は 1 つ目の本文より前にあるため、位置の順に並べ直す
    return sorted(spans)


def strip_heredocs(command):
    """heredoc の開始 (<<EOF) と本文、終わりの行を取り除く (開始の行の残りは残す)"""
    pieces: list[str] = []
    pos = 0
    for start, end in heredoc_spans(command):
        pieces.append(command[pos:start])
        pos = end
    pieces.append(command[pos:])
    return "".join(pieces)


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
            ch = ";"
        out.append(ch)
    return "".join(out)


def split_segments(command):
    """クォートを考えて字句に分け、区切りの記号ごとに字句の並びを返す"""
    text = newlines_to_separators(strip_heredocs(command))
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


def strip_prefix(tokens):
    """環境変数の代入 (A=b) と、env や sudo などの前置きを外す"""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok) or tok in PREFIX_COMMANDS:
            i += 1
            continue
        break
    return tokens[i:]


def non_flags(tokens):
    return [t for t in tokens if not t.startswith("-")]


def check_terraform(cmd, args):
    words = non_flags(args)
    if not words:
        return None
    if words[0] in TERRAFORM_DENY:
        return f"{cmd} {words[0]}"
    if words[0] == "state" and len(words) > 1 and words[1] in TERRAFORM_STATE_DENY:
        return f"{cmd} state {words[1]}"
    return None


def check_subcommand(cmd, args, deny):
    words = non_flags(args)
    if words and words[0] in deny:
        return f"{cmd} {words[0]}"
    return None


def check_just(args, recipes):
    for word in non_flags(args):
        recipe = word.split("::")[-1]
        if recipe in recipes:
            return f"just {word}"
    return None


def check_aws(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        opt = args[i]
        i += 1
        if "=" not in opt and opt not in AWS_BOOL_OPTIONS and i < len(args) and not args[i].startswith("-"):
            i += 1
    rest = args[i:]
    if len(rest) < 2:
        return None
    service, operation = rest[0], rest[1]
    if operation in AWS_ALLOW_EXACT or operation.startswith(AWS_ALLOW_PREFIXES):
        return None
    if operation in AWS_ALLOW_BY_SERVICE.get(service, set()):
        return None
    if service == "ecr" and operation == "get-login-password":
        return None
    if service == "sts" and operation.startswith("get-"):
        return None
    return f"aws {service} {operation}"


def check_segment(tokens, config, depth=0):
    tokens = strip_prefix(tokens)
    if not tokens:
        return None
    cmd = tokens[0].rsplit("/", 1)[-1]
    args = tokens[1:]

    if cmd in ("bash", "sh", "zsh") and "-c" in args:
        idx = args.index("-c")
        if idx + 1 < len(args) and depth < 3:
            return check_command(args[idx + 1], config, depth + 1)
    if cmd in TERRAFORM_COMMANDS:
        return check_terraform(cmd, args)
    if cmd == "cdk":
        return check_subcommand(cmd, args, CDK_DENY)
    if cmd == "sam":
        return check_subcommand(cmd, args, SAM_DENY)
    if cmd == "just":
        return check_just(args, config["just"])
    if cmd in config["scripts"]:
        return tokens[0]
    if cmd == "docker" and "push" in args[:2]:
        return "docker push"
    if cmd == "aws":
        return check_aws(args)
    return None


def check_command(command, config, depth=0):
    for segment in split_segments(command):
        found = check_segment(segment, config, depth)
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
