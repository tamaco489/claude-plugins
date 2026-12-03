"""GitHub に書き込む操作とコミットに Claude のセッション URL が含まれていないかの検査

対象は Bash の git commit / gh pr / gh issue / gh api と、GitHub に書き込む MCP のツール (is_github_write_tool)。
hook の入口 (check.py) が、これらのツールのときに呼ぶ。判定 (Verdict) を返すだけで、出力はしない。
コマンド本体 (ヒアドキュメントを含む) に加え、--body-file / -F / --file= / -F body=@ で渡したファイルの中身も見る。
コマンド置換・リダイレクト・パイプで渡した本文や、cd した先の相対パスは追わない。
ファイルは通常のファイルだけを、先頭の MAX_FILE_BYTES バイトまで読む (デバイスや FIFO で hook が止まらないため)。
含まれていれば止める判定を返し、やり直させる。
"""

import json
import re
from itertools import zip_longest
from pathlib import Path
from typing import Final

from _github_rules import (
    ALLOW,
    COMMAND_START,
    GIT_OPTIONS,
    HookInput,
    Verdict,
    shell_command,
    split_shell_words,
    text_value,
)

# 含まれていてはいけない、Claude のセッション URL の部分
SESSION_URL: Final = "claude.ai/code/session"

FOUND: Final = Verdict(
    deny_reason=(
        "Claude のセッション URL (claude.ai/code/session_...) が含まれています。\n"
        "コミットメッセージにも Issue・PR の本文とコメントにも書かないでください。\n"
        "PR 本文の末尾は 🤖 Generated with [Claude Code](https://claude.com/claude-code) "
        "の 1 行だけにします。"
    )
)

# コマンドの位置 (先頭か、; & | ( 改行 の直後) にある git commit / gh pr / gh issue / gh api
# git の前置オプション (-C dir、--no-pager など) は読み飛ばす
TARGET: Final = re.compile(rf"{COMMAND_START}(?:git\s+{GIT_OPTIONS}commit\b|gh\s+(?:pr|issue|api)\b)")

# 値がそのままファイルのパスになるフラグ
PATH_FLAGS: Final = frozenset({"--body-file", "--input", "--file"})

# gh pr / gh issue / git commit では -F がファイル、gh api の -F / --field は key=value か key=@path
FIELD_FLAGS: Final = frozenset({"-F", "--field"})

# フラグと値をつなぐ記号 (--body-file=path、-F key=value)
OPTION_VALUE_SEPARATOR: Final = "="
# gh api の -F で、値をファイルから読む書き方 (body=@path)
FIELD_FILE_SEPARATOR: Final = "=@"
# 標準入力を表すパス。中身はここでは読めない
STDIN_PATH: Final = "-"
# 渡したファイルから読む上限 (バイト)。大きなファイルを全部読んで hook を遅くしないため。
# GitHub の本文の上限 (65536 文字。UTF-8 で 4 バイトの文字だけでも 256 KiB) より大きく取る
MAX_FILE_BYTES: Final = 1024 * 1024

# GitHub MCP のツールの名前の始まり
GITHUB_MCP_PREFIX: Final = "mcp__github__"
# GitHub MCP 以外で GitHub に書き込む MCP のツール
OTHER_GITHUB_TOOLS: Final = frozenset(
    {
        "mcp__claude_ai_Mermaid_Chart__create_pr",
        "mcp__claude_ai_Mermaid_Chart__create_issue",
        "mcp__claude_ai_Mermaid_Chart__push_file",
    }
)


def referenced_files(command: str) -> list[str]:
    """コマンドに渡されたファイルのパスを取り出す"""
    try:
        tokens = split_shell_words(command)
    except ValueError:
        return []

    paths: list[str] = []
    # 語と、その次の語 (最後の語では None) の組で読む
    for token, value in zip_longest(tokens, tokens[1:]):
        # --body-file=path
        flag, sep, inline = token.partition(OPTION_VALUE_SEPARATOR)
        if flag in PATH_FLAGS and sep:
            paths.append(inline)
            continue
        # 値の無い、最後の語
        if value is None:
            continue
        # --body-file path
        if token in PATH_FLAGS:
            paths.append(value)
            continue
        if token not in FIELD_FLAGS:
            continue
        # gh api の -F body=@path
        if FIELD_FILE_SEPARATOR in value:
            _, _, path = value.partition(FIELD_FILE_SEPARATOR)
            paths.append(path)
            continue
        # gh pr / gh issue / git commit の -F path (gh api の -F key=value は除く)
        if OPTION_VALUE_SEPARATOR not in value:
            paths.append(value)
    return [path for path in paths if path != STDIN_PATH]


def file_contains(path: str, text: str) -> bool:
    """ファイルの先頭 MAX_FILE_BYTES バイトに text が含まれるかを返す

    通常のファイルでないもの (/dev/zero のようなデバイス、FIFO、ディレクトリ) と、読めないファイルは
    含まないものとする。デバイスは読み終わらず、FIFO は書く側が現れるまで開くところで止まるため。
    UTF-8 として正しくないファイルも、バイト列のまま探す。
    """
    try:
        file = Path(path).expanduser()
        if not file.is_file():
            return False
        with file.open("rb") as stream:
            return text.encode("utf-8") in stream.read(MAX_FILE_BYTES)
    except (OSError, ValueError):
        return False


def is_github_write_tool(tool: str) -> bool:
    """GitHub に書き込む MCP のツール (引数の全体を検査するもの) かを返す"""
    return tool.startswith(GITHUB_MCP_PREFIX) or tool in OTHER_GITHUB_TOOLS


def check(payload: HookInput) -> Verdict:
    """GitHub に書き込む MCP のツールの引数と、Bash の git commit / gh のコマンドと渡したファイルを検査する"""
    tool = text_value(payload, "tool_name")
    tool_input = payload.get("tool_input", {})

    if is_github_write_tool(tool):
        return FOUND if SESSION_URL in json.dumps(tool_input, ensure_ascii=False) else ALLOW

    command = shell_command(tool_input)
    if not TARGET.search(command):
        return ALLOW

    if SESSION_URL in command or any(file_contains(path, SESSION_URL) for path in referenced_files(command)):
        return FOUND
    return ALLOW
