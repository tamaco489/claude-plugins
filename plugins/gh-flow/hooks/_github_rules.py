"""hooks と sync-labels スキルが共有する規約の定義とヘルパ

このファイル自体はフックではない。プラグインの rules/ の規約をコードに写したもの。
"""

import io
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, NoReturn

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
RULES_DIR = PLUGIN_ROOT / "rules"
TEMPLATES_DIR = PLUGIN_ROOT / "templates"

# プロジェクトごとのラベルの表。/gh-flow:setup が作成する
LABELS_PATH = Path(".claude/rules/github/labels.md")

# プロジェクトごとの設定。/gh-flow:setup が作成する。無ければ既定値を使う
CONFIG_PATH = Path(".claude/gh-flow.json")

# rules/commit-types.md
TYPES = ["feat", "fix", "docs", "refactor", "chore", "add", "remove", "test", "ci"]

TYPE = f"(?:{'|'.join(TYPES)})"
SLUG = r"[a-z0-9][a-z0-9-]*"

# ブランチ名: <種別>/<main-issue|sub-issue|issue>-<番号>/<内容>
BRANCH = re.compile(rf"^[a-z]+/(?:main-issue|sub-issue|issue)-\d+/{SLUG}$")


def allow() -> NoReturn:
    print(json.dumps({}))
    sys.exit(0)


def deny(reason: str, rules: str) -> NoReturn:
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": f"{reason}\n\n{rules}",
                }
            },
            ensure_ascii=False,
        )
    )
    sys.exit(0)


def check_body(body, headings: list[str], rules: str):
    """本文にテンプレートの見出しが揃っているかを見る"""
    # --body-file 指定などで本文を読めない場合は検査しない
    if body is None:
        return

    if not body:
        deny("本文が空です。テンプレートに従って書いてください。", rules)

    if "<!--" in body:
        deny("本文にテンプレートのコメント (<!-- -->) が残っています。削除してください。", rules)

    missing = [h for h in headings if h not in body]
    if missing:
        deny(
            "本文に必要な見出しがありません: " + ", ".join(missing) + "\n"
            "  テンプレートの見出し構成のまま埋めてください。",
            rules,
        )


def project_dir(payload: dict) -> Path:
    """フックを実行したプロジェクトのルートを返す"""
    cwd = payload.get("cwd")
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or (cwd if isinstance(cwd, str) else "") or ".")


def release_branch_enabled(root: Path) -> bool:
    """リリースブランチ方式を使うかを返す (rules/issue.md の「2 つの進め方」)

    設定が無い、または読めない場合は既定の True を返す。
    """
    try:
        config = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return True
    # 辞書でない設定は、無い場合と同じに扱う
    if not isinstance(config, dict):
        return True
    return config.get("release_branch", True) is not False


# | `claude` | `#f49c51` | Claude Code の設定 (`CLAUDE.md`、`.claude/` 配下) |
LABEL_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`#([0-9a-fA-F]{6})`\s*\|\s*(.+?)\s*\|$")


def read_labels(path: Path) -> list[dict]:
    """labels.md の表の行を {"name", "color", "description"} にして返す

    色は # を外した小文字の 6 桁、説明は表の「対象スコープ」の文言をそのまま返す。
    読めない (UTF-8 でないなど) 場合は、表が無い場合と同じく空のリストを返す。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    labels = []
    for line in text.splitlines():
        matched = LABEL_ROW.match(line)
        if matched:
            labels.append(
                {
                    "name": matched.group(1),
                    "color": matched.group(2).lower(),
                    "description": matched.group(3),
                }
            )
    return labels


def load_payload() -> tuple[str, dict]:
    tool, args, _ = load_payload_with_root()
    return tool, args


def read_payload() -> Any:
    """標準入力の JSON を読む。読めない場合は通す

    ロケールが UTF-8 でない環境でも日本語を読み書きできるよう、入出力を UTF-8 にする。
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        return json.loads(sys.stdin.buffer.read())
    except (json.JSONDecodeError, UnicodeDecodeError):
        allow()


def load_payload_with_root() -> tuple[str, dict, Path]:
    payload = read_payload()
    # 想定外の形の入力は検査できないので通す
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input", {}), dict):
        allow()
    return text_value(payload, "tool_name"), payload.get("tool_input", {}), project_dir(payload)


def text_value(values: dict, key: str) -> str:
    """文字列であるべき値を返す。無い、または文字列でない場合は空文字列にする"""
    value = values.get(key, "")
    return value if isinstance(value, str) else ""


HEREDOC = re.compile(r"<<-?\s*'?\"?(\w+)'?\"?\n(.*?)\n\1", re.DOTALL)


def gh_args(command: str, subcommand: str) -> dict | None:
    """gh <subcommand> create の引数を取り出す。対象外なら None"""
    # ヒアドキュメントの中身は命令ではないので除く。そのうえでコマンドの位置にあるものだけを対象にする
    bodies = [match.span(2) for match in HEREDOC.finditer(command)]
    pattern = re.compile(rf"(?:^|[;&|(]|\n)\s*gh\s+{subcommand}\s+create\b")
    start = None
    for match in pattern.finditer(command):
        # 一致は直前の区切り文字から始まるため、gh 自体の位置で判定する
        pos = match.start() + match.group(0).index("gh")
        if not any(begin <= pos < end for begin, end in bodies):
            start = pos
            break
    if start is None:
        return None

    # 同じコマンドに複数のヒアドキュメントがある場合に備え、gh より前は読まない
    try:
        tokens = shlex.split(command[start:])
    except ValueError:
        return None

    values: dict[str, Any] = {}
    flags = {"--title": "title", "--body": "body", "--base": "base", "--head": "head"}
    for i, token in enumerate(tokens):
        if token in flags and i + 1 < len(tokens):
            values[flags[token]] = tokens[i + 1]
        elif token == "--body-file":
            values["body_file"] = True
    return values


def current_branch() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""
