#!/usr/bin/env python3
"""PR が rules/pr-description.md の規約に沿うかを検査する PreToolUse フック

対象は GitHub MCP の create_pull_request と、Bash の gh pr create。
規約違反なら permissionDecision: deny を返してやり直させる。

検査するのはブランチ名、タイトルの形式、base の向き、本文の見出しの 4 点。
本文の中身の良し悪しは検査しない。

プロジェクトの .claude/gh-flow.json で release_branch が false の場合は、
リリース PR とサブ PR の形式を拒否し、すべての PR を単体 PR の形式にさせる。
"""

import re
import sys
from pathlib import Path
from typing import Final

from _github_rules import (
    ALLOW,
    BASH_TOOL,
    BRANCH,
    RULES_DIR,
    SLUG,
    TEMPLATES_DIR,
    TYPE,
    HookInput,
    Verdict,
    check_body,
    current_branch,
    deny,
    emit,
    gh_args,
    gh_create_pattern,
    project_dir,
    read_payload,
    release_branch_enabled,
    text_value,
)

RULES: Final = f"規約: {RULES_DIR / 'pr-description.md'}, {TEMPLATES_DIR / 'PULL_REQUEST_TEMPLATE'}/"

# GitHub MCP の PR を作るツール
CREATE_PR_TOOL: Final = "mcp__github__create_pull_request"

# コマンドの位置にある gh pr create
GH_PR_CREATE: Final = gh_create_pattern("pr")

# リリースブランチの名前の始まり (release/main-issue-12/setup)
RELEASE_BRANCH_PREFIX: Final = "release/"
# サブ Issue の作業ブランチの名前に含まれる語 (feature/sub-issue-13/buf-init)
SUB_ISSUE_BRANCH_MARKER: Final = "sub-issue-"
# リリース PR の行き先で、サブ PR が直接マージしてはいけないブランチ
MAIN_BRANCH: Final = "main"

# リリース PR: [Release] [識別子] <タイトル>
RELEASE: Final = re.compile(rf"^\[Release\] \[{SLUG}\] \S.*$")
# サブ PR: [sub] [識別子] <タイトル>
SUB: Final = re.compile(rf"^\[sub\] \[{SLUG}\] \S.*$")
# 単体 PR: [issue-<番号>] [変更種別] <タイトル>
SINGLE: Final = re.compile(rf"^\[issue-\d+\] \[{TYPE}\] \S.*$")

HEADINGS_RELEASE: Final = ("## 目的", "## 対応範囲", "## サブイシュー", "## マージ前の確認事項")
HEADINGS_OTHER: Final = ("## 概要", "## 変更内容", "## 動作確認")


def check_release_pr(title: str, body: str | None, base: str) -> Verdict:
    """リリースブランチから main への PR (リリース PR) を検査する"""
    if not RELEASE.match(title):
        return deny(
            f"リリース PR のタイトルが規約に合っていません: {title!r}\n  形式: [Release] [識別子] <タイトル>",
            RULES,
        )
    if base and base != MAIN_BRANCH:
        return deny(f"リリース PR の base は main にしてください: {base!r}", RULES)
    return check_body(body, HEADINGS_RELEASE, RULES)


def check_sub_pr(title: str, body: str | None, base: str) -> Verdict:
    """サブ Issue のブランチからリリースブランチへの PR (サブ PR) を検査する"""
    if not SUB.match(title):
        return deny(
            f"サブ PR のタイトルが規約に合っていません: {title!r}\n"
            f"  形式: [sub] [識別子] <タイトル> (識別子はリリース PR と揃える)",
            RULES,
        )
    if base == MAIN_BRANCH:
        return deny("サブ PR の base はリリースブランチにしてください。main へ直接マージしない。", RULES)
    return check_body(body, HEADINGS_OTHER, RULES)


def check_single_pr(title: str, body: str | None) -> Verdict:
    """単体 Issue の PR を検査する"""
    if not SINGLE.match(title):
        return deny(
            f"PR のタイトルが規約に合っていません: {title!r}\n  形式: [issue-<番号>] [変更種別] <タイトル>",
            RULES,
        )
    return check_body(body, HEADINGS_OTHER, RULES)


def check_pr(title: str, body: str | None, head: str, base: str, root: Path) -> Verdict:
    """PR のブランチ名、タイトル、base、本文を検査する。body が None なら本文は検査しない"""
    if head and not BRANCH.match(head):
        return deny(
            f"ブランチ名が規約に合っていません: {head!r}\n"
            f"  形式: <種別>/<main-issue|sub-issue|issue>-<番号>/<内容>\n"
            f"  例: release/main-issue-12/setup, feature/sub-issue-13/buf-init",
            RULES,
        )

    is_release = head.startswith(RELEASE_BRANCH_PREFIX)
    is_sub = SUB_ISSUE_BRANCH_MARKER in head

    if (is_release or is_sub) and not release_branch_enabled(root):
        return deny(
            f"このプロジェクトはリリースブランチを使いません (.claude/gh-flow.json): {head!r}\n"
            f"  サブ Issue も単体 Issue と同じ形式にしてください。\n"
            f"  ブランチ: <種別>/issue-<サブ Issue の番号>/<内容> (base: main)\n"
            f"  タイトル: [issue-<番号>] [変更種別] <タイトル>",
            RULES,
        )

    if is_release:
        return check_release_pr(title, body, base)
    if is_sub:
        return check_sub_pr(title, body, base)
    return check_single_pr(title, body)


def check_create_pull_request(args: dict[str, object], root: Path) -> Verdict:
    """GitHub MCP の create_pull_request を検査する"""
    return check_pr(
        text_value(args, "title"),
        text_value(args, "body"),
        text_value(args, "head"),
        text_value(args, "base"),
        root,
    )


def check_gh_pr_create(command: str, root: Path) -> Verdict:
    """Bash のコマンドの gh pr create を検査する。無ければ通す"""
    values = gh_args(command, GH_PR_CREATE)
    if values is None:
        return ALLOW
    # --head が無ければ、gh と同じく今のブランチを使う
    return check_pr(values.title, values.body, values.head or current_branch(), values.base, root)


def check(payload: HookInput) -> Verdict:
    """GitHub MCP の PR の作成と、Bash の gh pr create を検査する"""
    tool = text_value(payload, "tool_name")
    args = payload.get("tool_input", {})
    if tool == CREATE_PR_TOOL:
        return check_create_pull_request(args, project_dir(payload))
    if tool == BASH_TOOL:
        return check_gh_pr_create(text_value(args, "command"), project_dir(payload))
    return ALLOW


def main() -> int:
    payload = read_payload()
    return emit(ALLOW if payload is None else check(payload))


if __name__ == "__main__":
    sys.exit(main())
