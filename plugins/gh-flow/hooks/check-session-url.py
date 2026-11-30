#!/usr/bin/env python3
"""GitHub に書き込む操作とコミットに Claude のセッション URL が含まれていないかを検査する PreToolUse フック

対象は Bash の git commit / gh pr / gh issue / gh api と、GitHub に書き込む MCP のツール。
コマンド本体 (ヒアドキュメントを含む) に加え、--body-file / -F / --file= / -F body=@ で渡したファイルの中身も見る。
コマンド置換・リダイレクト・パイプで渡した本文や、cd した先の相対パスは追わない。
含まれていれば permissionDecision: deny を返してやり直させる。
"""

import json
import re
import shlex
import sys
from itertools import zip_longest
from pathlib import Path
from typing import Final

from _github_rules import (
    ALLOW,
    COMMAND_START,
    GIT_OPTIONS,
    HookInput,
    Verdict,
    emit,
    read_payload,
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
        tokens = shlex.split(command)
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
    """ファイルに text が含まれるかを返す。読めないファイルは含まないものとする"""
    try:
        return text in Path(path).expanduser().read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return False


def check(payload: HookInput) -> Verdict:
    """GitHub に書き込む MCP のツールの引数と、Bash の git commit / gh のコマンドと渡したファイルを検査する"""
    tool = text_value(payload, "tool_name")
    tool_input = payload.get("tool_input", {})

    if tool.startswith(GITHUB_MCP_PREFIX) or tool in OTHER_GITHUB_TOOLS:
        return FOUND if SESSION_URL in json.dumps(tool_input, ensure_ascii=False) else ALLOW

    command = text_value(tool_input, "command")
    if not TARGET.search(command):
        return ALLOW

    if SESSION_URL in command or any(file_contains(path, SESSION_URL) for path in referenced_files(command)):
        return FOUND
    return ALLOW


def main() -> int:
    payload = read_payload()
    return emit(ALLOW if payload is None else check(payload))


if __name__ == "__main__":
    sys.exit(main())
