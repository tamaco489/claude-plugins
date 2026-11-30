#!/usr/bin/env python3
"""Issue が rules/issue.md の規約に沿うかを検査する PreToolUse フック

対象は GitHub MCP の issue_write (method: create) と、Bash の gh issue create。
規約違反なら permissionDecision: deny を返してやり直させる。

検査するのはタイトルの形式と、本文にテンプレートの見出しがあることの 2 点。
本文の中身の良し悪しは検査しない。
"""

import re
import sys
from typing import Final

from _github_rules import (
    ALLOW,
    BASH_TOOL,
    RULES_DIR,
    TEMPLATES_DIR,
    TYPE,
    TYPES,
    HookInput,
    Verdict,
    check_body,
    deny,
    emit,
    gh_args,
    gh_create_pattern,
    read_payload,
    text_value,
)

RULES: Final = f"規約: {RULES_DIR / 'issue.md'}, {TEMPLATES_DIR / 'ISSUE_TEMPLATE'}/"

# GitHub MCP の Issue を書き込むツールと、そのうち作成を表す method
ISSUE_WRITE_TOOL: Final = "mcp__github__issue_write"
CREATE_METHOD: Final = "create"

# コマンドの位置にある gh issue create
GH_ISSUE_CREATE: Final = gh_create_pattern("issue")

# メイン Issue: [main] [milestone-<番号>] <タイトル>
MAIN: Final = re.compile(r"^\[main\] \[(?:milestone-\d+|release)\] \S.*$")

# サブ Issue: [sub] [変更種別] <タイトル>
SUB: Final = re.compile(rf"^\[sub\] \[{TYPE}\] \S.*$")

# 単体 Issue: [変更種別] <タイトル>
SINGLE: Final = re.compile(rf"^\[{TYPE}\] \S.*$")

HEADINGS_MAIN: Final = ("## 目的", "## リリースブランチ", "## 完了条件")
HEADINGS_SCOPED: Final = ("## 概要", "## 作業ブランチ", "## やること", "## 完了条件")


def check_sub_issue(title: str, body: str | None) -> Verdict:
    """親のある Issue (サブ Issue) のタイトルと本文を検査する"""
    if not SUB.match(title):
        return deny(
            f"サブ Issue のタイトルが規約に合っていません: {title!r}\n"
            f"  形式: [sub] [変更種別] <タイトル>\n"
            f"  変更種別: {', '.join(TYPES)}",
            RULES,
        )
    return check_body(body, HEADINGS_SCOPED, RULES)


def check_issue(title: str, body: str | None, has_parent: bool) -> Verdict:
    """Issue のタイトルと本文を検査する。body が None なら本文は検査しない"""
    if has_parent:
        return check_sub_issue(title, body)

    if MAIN.match(title):
        return check_body(body, HEADINGS_MAIN, RULES)

    if SUB.match(title) or SINGLE.match(title):
        return check_body(body, HEADINGS_SCOPED, RULES)

    return deny(
        f"Issue のタイトルが規約に合っていません: {title!r}\n"
        f"  メイン: [main] [milestone-<番号>] <タイトル>\n"
        f"  サブ:   [sub] [変更種別] <タイトル>\n"
        f"  単体:   [変更種別] <タイトル>\n"
        f"  変更種別: {', '.join(TYPES)}",
        RULES,
    )


def check_issue_write(args: dict[str, object]) -> Verdict:
    """GitHub MCP の issue_write を検査する。作成 (method: create) だけが対象"""
    if args.get("method") != CREATE_METHOD:
        return ALLOW
    return check_issue(text_value(args, "title"), text_value(args, "body"), bool(args.get("parent_issue_number")))


def check_gh_issue_create(command: str) -> Verdict:
    """Bash のコマンドの gh issue create を検査する。無ければ通す"""
    values = gh_args(command, GH_ISSUE_CREATE)
    if values is None:
        return ALLOW
    return check_issue(values.title, values.body, has_parent=False)


def check(payload: HookInput) -> Verdict:
    """GitHub MCP の Issue の作成と、Bash の gh issue create を検査する"""
    tool = text_value(payload, "tool_name")
    args = payload.get("tool_input", {})
    if tool == ISSUE_WRITE_TOOL:
        return check_issue_write(args)
    if tool == BASH_TOOL:
        return check_gh_issue_create(text_value(args, "command"))
    return ALLOW


def main() -> int:
    payload = read_payload()
    return emit(ALLOW if payload is None else check(payload))


if __name__ == "__main__":
    sys.exit(main())
