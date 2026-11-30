"""hooks と sync-labels スキルが共有する規約の定義とヘルパ

このファイル自体はフックではない。プラグインの rules/ の規約をコードに写したもの。
"""

import bisect
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, NamedTuple, NoReturn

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
# 説明の列は前後の空白を含めて取り、read_labels で外す。正規表現で空白を外すと、
# 空白が続く行で一致を試す回数が行の長さの 2 乗に増えるため
LABEL_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`#([0-9a-fA-F]{6})`\s*\|(.+)\|$")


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
                    "description": matched.group(3).strip(),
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


# コマンドの位置: 文字列の先頭か、シェルの区切り (; & | ( 改行) の直後。その後の空白は飛ばす
# 空白に改行を含めない。改行が続く入力で、改行ごとに残りの改行を読み直さないようにするため
# (改行の直後は、区切りの改行から一致を始め直せる)
COMMAND_START = r"(?:^|[;&|(]|\n)[^\S\n]*"

# ヒアドキュメントの開始: <<EOF、<< EOF、<<'EOF'、<<"EOF"、<<\EOF、<<-EOF (<<< はヒアストリングなので含めない)
# 1 つ目のグループは <<- の -、2 つ目は区切りの語 (クォートを外す前)
HEREDOC_START = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|()<>'\"\\])+)")

# 区切りの語の部品: 'EOF' / "EOF" / \E / EOF。どれか 1 つのグループだけが一致する
HEREDOC_WORD_PART = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|\\(.)|([^'\"\\]+)")

# <<- のとき、終わりの行の先頭で許される文字
HEREDOC_DASH_INDENT = "\t"


class Heredoc(NamedTuple):
    """コマンドの中のヒアドキュメント 1 つの位置 (コマンドの文字列の添字)"""

    # <<'EOF' の部分
    operator: tuple[int, int]
    # 本文。最後の行の改行は含めない
    body: tuple[int, int]
    # 終わりの行 (EOF) の末尾。直後の改行は含めない
    end: int


def heredoc_delimiter(word: str) -> str:
    """<<'EOF' や <<E"O"F の語から、シェルと同じくクォートとバックスラッシュを外した区切りの語を返す"""
    return "".join(part.group(part.lastindex or 0) for part in HEREDOC_WORD_PART.finditer(word))


def find_heredocs(command: str) -> list[Heredoc]:
    """コマンドの中のヒアドキュメントを、現れる順に返す

    シェルと同じく、本文は開始の行の次の行から、区切りの語だけの行の手前まで。
    <<- のときは、終わりの行の先頭のタブを許す。同じ行に開始が複数あれば、本文は順に続く。
    本文の中の << は、ヒアドキュメントの開始として扱わない。
    終わりの行が無いもの (シェルでは入力の最後までが本文になる) は、ヒアドキュメントとして扱わない。
    << がクォートの中の文字などで、ヒアドキュメントでない場合に、後ろのコマンドを本文と取り違えないため。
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
            body_start = line_starts[body_line]
            body_end = line_starts[end_line] - 1 if end_line > body_line else body_start
            offset = line_starts[number]
            heredocs.append(
                Heredoc(
                    operator=(offset + start.start(), offset + start.end()),
                    body=(body_start, body_end),
                    end=line_starts[end_line] + len(lines[end_line]),
                )
            )
            body_line = end_line + 1
        # 本文と終わりの行は命令ではないので、開始を探さずに飛ばす
        number = body_line
    return heredocs


def in_heredoc_body(pos: int, heredocs: list[Heredoc]) -> bool:
    """pos がヒアドキュメントの本文の中かを返す (heredocs は find_heredocs が返した順のもの)"""
    # 本文は重ならずに順に並ぶため、pos より前で始まる最後の本文だけを見ればよい
    index = bisect.bisect_right(heredocs, pos, key=lambda heredoc: heredoc.body[0]) - 1
    return index >= 0 and pos < heredocs[index].body[1]


# gh pr create / gh issue create が受け取る、値を取るオプションと、gh_args が返す辞書のキー
GH_VALUE_FLAGS = {"--title": "title", "--body": "body", "--base": "base", "--head": "head"}

# 本文をファイルで渡すオプション。中身はここでは読めない
GH_BODY_FILE_FLAG = "--body-file"

# 今のブランチ名を調べるのに使う
GIT_COMMAND = "git"
# git の応答を待つ上限 (秒)。hook は Bash を実行するたびに動くので、長く待たせない
GIT_TIMEOUT_SECONDS = 5


def gh_args(command: str, subcommand: str) -> dict | None:
    """gh <subcommand> create の引数を取り出す。対象外なら None"""
    # ヒアドキュメントの中身は命令ではないので除く。そのうえでコマンドの位置にあるものだけを対象にする
    heredocs = find_heredocs(command)
    pattern = re.compile(rf"{COMMAND_START}(?P<gh>gh\s+{subcommand}\s+create\b)")
    start = None
    for match in pattern.finditer(command):
        # 一致は直前の区切り文字から始まるため、gh 自体の位置で判定する
        pos = match.start("gh")
        if not in_heredoc_body(pos, heredocs):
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
    for i, token in enumerate(tokens):
        if token in GH_VALUE_FLAGS and i + 1 < len(tokens):
            values[GH_VALUE_FLAGS[token]] = tokens[i + 1]
        elif token == GH_BODY_FILE_FLAG:
            values["body_file"] = True
    return values


def current_branch() -> str:
    # PATH の検索をシェルや subprocess に任せず、見つけた絶対パスで呼ぶ
    git = shutil.which(GIT_COMMAND)
    if git is None:
        return ""
    try:
        out = subprocess.run(
            [git, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            # 失敗は例外にせず、下の returncode で見る
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""
