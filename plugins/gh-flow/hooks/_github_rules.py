"""hooks と sync-labels スキルが共有する規約の定義とヘルパ

このファイル自体はフックではない。プラグインの rules/ の規約をコードに写したもの。

検査の関数は判定 (Verdict) を返し、出力と終了は hook の入口 (check.py) の main() が emit() で 1 回だけ行う。
入口は、ツールに関係する複数の検査を 1 つのプロセスで順に呼び、判定を merge_verdicts でまとめる。
"""

import bisect
import io
import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from itertools import zip_longest
from pathlib import Path
from typing import Final, Literal, NamedTuple, NotRequired, TypedDict, TypeGuard

PLUGIN_ROOT: Final = Path(__file__).resolve().parent.parent
RULES_DIR: Final = PLUGIN_ROOT / "rules"
TEMPLATES_DIR: Final = PLUGIN_ROOT / "templates"

# プロジェクトごとのラベルの表。/gh-flow:setup が作成する
LABELS_PATH: Final = Path(".claude/rules/github/labels.md")

# プロジェクトごとの設定。/gh-flow:setup が作成する。無ければ既定値を使う
CONFIG_PATH: Final = Path(".claude/gh-flow.json")
# 設定のうち、リリースブランチ方式を使うかのキーと、設定が無いときの値
RELEASE_BRANCH_KEY: Final = "release_branch"
RELEASE_BRANCH_DEFAULT: Final = True

# プロジェクトのルートを Claude Code が渡す環境変数。無ければ入力の cwd、それも無ければカレントディレクトリ
PROJECT_DIR_ENV: Final = "CLAUDE_PROJECT_DIR"
CURRENT_DIR: Final = "."

# 標準出力と標準エラーの文字コード。ロケールが UTF-8 でない環境でも日本語を書けるようにする
OUTPUT_ENCODING: Final = "utf-8"
# 文字コードにできない文字の扱い。ロケールが ASCII の Linux では、日本語のパス (引数、__file__) が
# デコードできずに surrogate (U+DC80〜U+DCFF) の文字列になる (PEP 383)。surrogateescape は、それを
# 元のバイト列に戻して書く。既定の strict では UnicodeEncodeError で落ち、hook の判定が Claude Code に届かない
OUTPUT_ERRORS: Final = "surrogateescape"

# 文言に入れる外の値 (利用者のコマンドの語、例外の文言など) の長さの上限 (文字数)。
# repr で制御文字はエスケープできるが、巨大な値がそのまま端末や Claude の文脈を埋めないよう、先に切る
MAX_QUOTED_CHARS: Final = 200
# 上限で切ったことを示す、repr の後ろに付ける印
TRUNCATED_MARK: Final = "…"

# シェルのコマンドの文字列に現れない文字。入力から除き、検査が置く印 (_commit_message の HEREDOC_PLACEHOLDER) と
# 利用者の文字が重ならないようにする (aws-guard と同じ扱い)
NUL: Final = "\0"

# rules/commit-types.md。正規表現と案内の文言に、この順で並べる
TYPES: Final = ("feat", "fix", "docs", "refactor", "chore", "add", "remove", "test", "ci")

TYPE: Final = f"(?:{'|'.join(TYPES)})"
SLUG: Final = r"[a-z0-9][a-z0-9-]*"

# ブランチ名: <種別>/<main-issue|sub-issue|issue>-<番号>/<内容>
BRANCH: Final = re.compile(rf"^[a-z]+/(?:main-issue|sub-issue|issue)-\d+/{SLUG}$")

# 入力の tool_name のうち、Bash のコマンドを実行するツール
BASH_TOOL: Final = "Bash"

# hook は判定を JSON で返すため、止めるときも正常終了の終了コードで終わる
EXIT_SUCCESS: Final = 0

# 出力の JSON の permissionDecision に入れる、止めるときの値
PERMISSION_DENY: Final = "deny"
HOOK_EVENT_NAME: Final = "PreToolUse"

# 複数の検査の判定をまとめるとき、止める理由と補足をつなぐ区切り (検査ごとに段落を分ける)
VERDICT_SEPARATOR: Final = "\n\n"

# 本文に残っていてはいけない、テンプレートのコメントの始まり
TEMPLATE_COMMENT_START: Final = "<!--"

# コマンドの文字列の改行。行に分けるとき、行の長さに足す 1 文字
NEWLINE: Final = "\n"

# コマンドの中の位置 (開始, 終了)。終了は含まない
type Span = tuple[int, int]


class HookInput(TypedDict):
    """Claude Code が PreToolUse の hook に渡す JSON のうち、使うキー

    実行時には検査されないため、値は text_value で型を確かめてから読む。
    tool_input が辞書であることだけは read_payload で確かめる。
    """

    tool_name: NotRequired[str]
    # ツールに渡す引数。ツールごとに形が違うので、値は使う側で確かめる
    tool_input: NotRequired[dict[str, object]]
    cwd: NotRequired[str]


class Verdict(NamedTuple):
    """検査の判定。止める理由も補足も無ければ通す

    1 つの検査は、どちらか一方だけを持つ。複数の検査の判定を merge_verdicts でまとめると、両方を持つことがある。
    """

    # 止める理由。Claude が読んで直せるよう、規約の案内まで含める。None なら止めない
    deny_reason: str | None = None
    # 利用者に見せる補足 (systemMessage)。止めるかどうかには関わらない
    system_message: str | None = None


ALLOW: Final = Verdict()


def quote_value(value: str) -> str:
    """文言に入れる外の値を、MAX_QUOTED_CHARS 文字で切ってから repr にする (制御文字もエスケープする)

    aws-guard の _aws_guard.quote_value と同じもの (プラグイン同士でファイルを共有できないため、それぞれが持つ)。
    """
    if len(value) <= MAX_QUOTED_CHARS:
        return repr(value)
    return f"{value[:MAX_QUOTED_CHARS]!r}{TRUNCATED_MARK}"


def deny(reason: str, rules: str) -> Verdict:
    """止める判定を、理由と規約の案内から作る"""
    return Verdict(deny_reason=f"{reason}\n\n{rules}")


def merge_verdicts(verdicts: Iterable[Verdict]) -> Verdict:
    """複数の検査の判定を 1 つにまとめる。止める理由と補足は、それぞれ渡した順につなぐ

    別々の hook のプロセスで検査していたときに、Claude Code がそれぞれの判定を受け取っていたのと同じく、
    どれか 1 つでも止めれば止め、すべての理由と補足を残す。
    """
    reasons: list[str] = []
    messages: list[str] = []
    for verdict in verdicts:
        if verdict.deny_reason is not None:
            reasons.append(verdict.deny_reason)
        if verdict.system_message is not None:
            messages.append(verdict.system_message)
    return Verdict(
        deny_reason=VERDICT_SEPARATOR.join(reasons) if reasons else None,
        system_message=VERDICT_SEPARATOR.join(messages) if messages else None,
    )


def hook_output(verdict: Verdict) -> dict[str, object]:
    """判定を、Claude Code が読む出力の JSON の形にする。通すだけなら空の辞書

    systemMessage は、どのフックの出力にも書ける共通のキーなので、止めるときも補足があれば一緒に書く。
    """
    output: dict[str, object] = {}
    if verdict.deny_reason is not None:
        output["hookSpecificOutput"] = {
            "hookEventName": HOOK_EVENT_NAME,
            "permissionDecision": PERMISSION_DENY,
            "permissionDecisionReason": verdict.deny_reason,
        }
    if verdict.system_message is not None:
        output["systemMessage"] = verdict.system_message
    return output


def emit(verdict: Verdict) -> int:
    """判定を JSON にして標準出力に書き、hook の終了コードを返す"""
    print(json.dumps(hook_output(verdict), ensure_ascii=False))
    return EXIT_SUCCESS


def check_body(body: str | None, headings: tuple[str, ...], rules: str) -> Verdict:
    """本文にテンプレートの見出しが揃っているかを見る"""
    # --body-file 指定などで本文を読めない場合は検査しない
    if body is None:
        return ALLOW

    if not body:
        return deny("本文が空です。テンプレートに従って書いてください。", rules)

    if TEMPLATE_COMMENT_START in body:
        return deny("本文にテンプレートのコメント (<!-- -->) が残っています。削除してください。", rules)

    missing = [heading for heading in headings if heading not in body]
    if missing:
        return deny(
            f"本文に必要な見出しがありません: {', '.join(missing)}\n  テンプレートの見出し構成のまま埋めてください。",
            rules,
        )
    return ALLOW


def text_value(values: Mapping[str, object], key: str) -> str:
    """文字列であるべき値を返す。無い、または文字列でない場合は空文字列にする"""
    value = values.get(key, "")
    return value if isinstance(value, str) else ""


def shell_command(tool_input: Mapping[str, object]) -> str:
    """Bash のツールの入力のコマンドを返す。無い、または文字列でない場合は空文字列

    シェルは NUL を含む文字列を受け取れないので、NUL を除いても意味は変わらない。
    除かないと、`git\\0 commit` のように NUL をはさんだコマンドを見落とし、検査が置く印と取り違えうる。
    """
    return text_value(tool_input, "command").replace(NUL, "")


def project_dir(payload: HookInput) -> Path:
    """フックを実行したプロジェクトのルートを返す"""
    return Path(os.environ.get(PROJECT_DIR_ENV) or text_value(payload, "cwd") or CURRENT_DIR)


def release_branch_enabled(root: Path) -> bool:
    """リリースブランチ方式を使うかを返す (rules/issue.md の「2 つの進め方」)

    設定が無い、または読めない場合は既定の True を返す。
    """
    try:
        config = json.loads((root / CONFIG_PATH).read_text(encoding="utf-8"))
    # RecursionError: 深く入れ子にした JSON。ValueError の仲間ではないので、別に捕まえる
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return RELEASE_BRANCH_DEFAULT
    # 辞書でない設定は、無い場合と同じに扱う
    if not isinstance(config, dict):
        return RELEASE_BRANCH_DEFAULT
    return config.get(RELEASE_BRANCH_KEY, RELEASE_BRANCH_DEFAULT) is not False


class Label(NamedTuple):
    """labels.md の表の 1 行"""

    name: str
    # # を外した小文字の 6 桁
    color: str
    # 表の「対象スコープ」の文言
    description: str


# | `claude` | `#f49c51` | Claude Code の設定 (`CLAUDE.md`、`.claude/` 配下) |
# 説明の列は前後の空白を含めて取り、read_labels で外す。正規表現で空白を外すと、
# 空白が続く行で一致を試す回数が行の長さの 2 乗に増えるため
LABEL_ROW: Final = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*`#([0-9a-fA-F]{6})`\s*\|(.+)\|$")


def read_labels(path: Path) -> list[Label]:
    """labels.md の表の行を返す

    説明は表の「対象スコープ」の文言をそのまま返す。
    読めない (UTF-8 でないなど) 場合は、表が無い場合と同じく空のリストを返す。
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    rows = (LABEL_ROW.match(line) for line in text.splitlines())
    return [
        Label(name=name, color=color.lower(), description=description.strip())
        for name, color, description in (row.groups() for row in rows if row)
    ]


def use_utf8_output() -> None:
    """ロケールが UTF-8 でない環境でも日本語を書けるよう、標準出力と標準エラーを UTF-8 にする

    ファイルシステムの文字コードでデコードできなかった日本語のパスは、元のバイト列 (UTF-8) のまま書く。
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding=OUTPUT_ENCODING, errors=OUTPUT_ERRORS)


def is_hook_input(value: object) -> TypeGuard[HookInput]:
    """検査できる形の入力かを返す (辞書で、tool_input があれば辞書)"""
    return isinstance(value, dict) and isinstance(value.get("tool_input", {}), dict)


def read_payload() -> HookInput | None:
    """標準入力の JSON を読む。読めない、または想定外の形の場合は None (検査できないので通す)

    標準入力はバイト列のまま UTF-8 として読み、標準出力と標準エラーも UTF-8 にする。
    """
    use_utf8_output()
    try:
        payload = json.loads(sys.stdin.buffer.read())
    # RecursionError: [ を何十万も並べたような、深く入れ子にした JSON
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        return None
    return payload if is_hook_input(payload) else None


# split_shell_words で字句に分けるときの状態 (shlex.shlex の read_token の状態と同じ)。このほか、
# クォートの中ではそのクォートの文字、バックスラッシュの直後はバックスラッシュを状態にする
LEX_SPACE: Final = " "
LEX_WORD: Final = "a"
LEX_PUNCTUATION: Final = "c"
LEX_BACKSLASH: Final = "\\"
LEX_QUOTES: Final = frozenset({"'", '"'})
# バックスラッシュが次の文字を外すクォート。シングルクォートの中のバックスラッシュは、ただの文字
LEX_ESCAPED_QUOTES: Final = frozenset({'"'})
# shlex.split と同じ、字句の間の空白 (shlex.shlex の既定)
SHELL_WHITESPACE: Final = " \t\r\n"


def skip_line(text: str, pos: int) -> int:
    """pos から行の終わりまで (改行を含む) を読み飛ばし、次の行の先頭の位置を返す。改行が無ければ文字列の長さ"""
    end = text.find(NEWLINE, pos)
    return len(text) if end < 0 else end + len(NEWLINE)


def split_shell_words(
    text: str,
    *,
    punctuation_chars: str = "",
    whitespace: str = SHELL_WHITESPACE,
    commenters: str = "",
) -> list[str]:
    """クォートを考えて、シェルの字句に分ける

    shlex.shlex(text, posix=True, punctuation_chars=punctuation_chars) に whitespace_split = True を付け、
    whitespace と commenters を設定したものと、同じ字句を返し、同じ入力で ValueError を出す
    (閉じていないクォート、最後の文字がバックスラッシュ)。既定の引数では shlex.split(text) と同じになる。
    shlex は字句を 1 文字ずつ文字列につなぐため、長い字句 (クォートの中の長い本文など) で、
    時間が字句の長さの 2 乗に増える。ここでは文字をリストに集め、時間を入力の長さに比例させる。
    punctuation_chars の文字の並びは、1 つの字句にする。
    """
    punctuation = frozenset(punctuation_chars)
    spaces = frozenset(whitespace)
    comments = frozenset(commenters)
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
                if ch in spaces:
                    if chars or quoted:
                        break
                    continue
                if ch in comments:
                    pos = skip_line(text, pos)
                    continue
                if ch == LEX_BACKSLASH:
                    escaped_state = LEX_WORD
                    state = LEX_BACKSLASH
                    continue
                if ch in punctuation:
                    chars = [ch]
                    state = LEX_PUNCTUATION
                    continue
                if ch in LEX_QUOTES:
                    state = ch
                    continue
                chars = [ch]
                state = LEX_WORD
                continue
            if state in LEX_QUOTES:
                quoted = True
                if not ch:
                    raise ValueError("No closing quotation")
                if ch == state:
                    state = LEX_WORD
                    continue
                if ch == LEX_BACKSLASH and state in LEX_ESCAPED_QUOTES:
                    escaped_state = state
                    state = LEX_BACKSLASH
                    continue
                chars.append(ch)
                continue
            if state == LEX_BACKSLASH:
                if not ch:
                    raise ValueError("No escaped character")
                # クォートの中では、クォートとバックスラッシュだけを外す。ほかの文字の前のバックスラッシュは残す
                if escaped_state in LEX_QUOTES and ch not in {LEX_BACKSLASH, escaped_state}:
                    chars.append(LEX_BACKSLASH)
                chars.append(ch)
                state = escaped_state
                continue
            # ここからは語の中 (LEX_WORD) か、区切りの記号の並びの中 (LEX_PUNCTUATION)
            if not ch:
                state = None
                break
            if ch in spaces:
                state = LEX_SPACE
                if chars or quoted:
                    break
                continue
            if ch in comments:
                pos = skip_line(text, pos)
                state = LEX_SPACE
                if chars or quoted:
                    break
                continue
            if state == LEX_PUNCTUATION:
                if ch in punctuation:
                    chars.append(ch)
                    continue
                # 区切りの記号でない文字は、次の字句の始まりとして読み直す
                pos -= 1
                state = LEX_SPACE
                break
            if ch in LEX_QUOTES:
                state = ch
                continue
            if ch == LEX_BACKSLASH:
                escaped_state = LEX_WORD
                state = LEX_BACKSLASH
                continue
            if ch not in punctuation:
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


# コマンドの位置: 文字列の先頭か、シェルの区切り (; & | ( 改行) の直後。その後の空白は飛ばす
# 空白に改行を含めない。改行が続く入力で、改行ごとに残りの改行を読み直さないようにするため
# (改行の直後は、区切りの改行から一致を始め直せる)
COMMAND_START: Final = r"(?:^|[;&|(]|\n)[^\S\n]*"

# 値を取る git の前置オプション (`git -C <dir> commit`)。値と合わせて 2 語で読み飛ばす
# 正規表現の選択肢に、この順で並べるためタプルにする (frozenset は並びが実行ごとに変わる)
GIT_VALUE_OPTIONS: Final = ("-C", "-c", "--git-dir", "--work-tree", "--namespace")
GIT_VALUE_OPTION: Final = f"(?:{'|'.join(GIT_VALUE_OPTIONS)})"

# 前置オプションの値: "my dir" / 'my dir' / dir
# - で始まる語は値にしない。`-C -C -C ...` が値と 1 語のオプションのどちらとしても読めると、
# 読み方の組み合わせを試して、時間が語の数の指数で増えるため
# クォートの外の区切り (; & | ( )) を含めない。シェルでも語の区切りになる。含めると `(git -a(git -a...` のような
# 入力で、( ごとに後ろを読み直して、時間が入力の長さの 2 乗に増えるため
GIT_OPTION_VALUE: Final = r"""(?:"[^"]*"|'[^']*'|[^\s"'();&|-][^\s;&|()]*)"""

# そのほかの前置オプション (1 語): -p / --no-pager / --git-dir=.git。区切りを含めない理由は上と同じ
GIT_FLAG_OPTION: Final = r"-[^\s;&|()]+"

# git の後ろの前置オプションの並び: `-C "my dir" ` / `--no-pager `
GIT_OPTIONS: Final = rf"(?:{GIT_VALUE_OPTION}\s+{GIT_OPTION_VALUE}\s+|{GIT_FLAG_OPTION}\s+)*"

# ヒアドキュメントの開始: <<EOF、<< EOF、<<'EOF'、<<"EOF"、<<\EOF、<<-EOF (<<< はヒアストリングなので含めない)
# 1 つ目のグループは <<- の -、2 つ目は区切りの語 (クォートを外す前)
HEREDOC_START: Final = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|\"[^\"\n]*\"|\\.|[^\s;&|()<>'\"\\])+)")
HEREDOC_DASH_GROUP: Final = 1
HEREDOC_WORD_GROUP: Final = 2

# 区切りの語の部品: 'EOF' / "EOF" / \E / EOF。どれか 1 つのグループだけが一致する
HEREDOC_WORD_PART: Final = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"|\\(.)|([^'\"\\]+)")

# <<- のとき、終わりの行の先頭で許される文字
HEREDOC_DASH_INDENT: Final = "\t"
# 行の継続 (行末の \)。2 つ続く \\ は 1 文字のバックスラッシュなので、行末に奇数個あるときだけ次の行に続く
LINE_CONTINUATION_CHAR: Final = "\\"
ESCAPED_BACKSLASH_CHARS: Final = 2


class Heredoc(NamedTuple):
    """コマンドの中のヒアドキュメント 1 つの位置 (コマンドの文字列の添字)"""

    # <<'EOF' の部分
    operator: Span
    # 本文。最後の行の改行は含めない
    body: Span
    # 終わりの行 (EOF) の末尾。直後の改行は含めない
    end: int


def heredoc_delimiter(word: str) -> str:
    """<<'EOF' や <<E"O"F の語から、シェルと同じくクォートとバックスラッシュを外した区切りの語を返す"""
    return "".join(part.group(part.lastindex or 0) for part in HEREDOC_WORD_PART.finditer(word))


def find_heredocs(command: str) -> list[Heredoc]:
    """コマンドの中のヒアドキュメントを、現れる順に返す

    シェルと同じく、本文は開始の行の次の行から、区切りの語だけの行の手前まで。
    開始の行が行の継続 (行末のバックスラッシュ) で終わるときは、継続した行の後ろの行から本文が始まる。
    継続した行にある開始も数える。
    <<- のときは、終わりの行の先頭のタブを許す。同じ行に開始が複数あれば、本文は順に続く。
    本文の中の << は、ヒアドキュメントの開始として扱わない。
    終わりの行が無いもの (シェルでは入力の最後までが本文になる) は、ヒアドキュメントとして扱わない。
    << がクォートの中の文字などで、ヒアドキュメントでない場合に、後ろのコマンドを本文と取り違えないため。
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
        # 継続した行をまとめた 1 つの論理行。本文は、その最後の行の次の行から始まる
        last = logical_line_end(lines, number)
        body_line = last + 1
        for physical in range(number, last + 1):
            for start in HEREDOC_START.finditer(lines[physical]):
                lookup = dash_lines if start.group(HEREDOC_DASH_GROUP) else exact_lines
                candidates = lookup.get(heredoc_delimiter(start.group(HEREDOC_WORD_GROUP)), [])
                index = bisect.bisect_left(candidates, body_line)
                if index == len(candidates):
                    continue
                end_line = candidates[index]
                body_start = line_starts[body_line]
                body_end = line_starts[end_line] - len(NEWLINE) if end_line > body_line else body_start
                offset = line_starts[physical]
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


def continues_line(line: str) -> bool:
    """行が行の継続 (行末に奇数個のバックスラッシュ) で終わるかを返す"""
    trailing = len(line) - len(line.rstrip(LINE_CONTINUATION_CHAR))
    return trailing % ESCAPED_BACKSLASH_CHARS != 0


def logical_line_end(lines: list[str], number: int) -> int:
    """number の行から始まる論理行 (行の継続でつながった行) の、最後の行の番号を返す"""
    last = number
    while last + 1 < len(lines) and continues_line(lines[last]):
        last += 1
    return last


def in_heredoc_body(pos: int, heredocs: list[Heredoc]) -> bool:
    """pos がヒアドキュメントの本文の中かを返す (heredocs は find_heredocs が返した順のもの)"""
    # 本文は重ならずに順に並ぶため、pos より前で始まる最後の本文だけを見ればよい
    index = bisect.bisect_right(heredocs, pos, key=lambda heredoc: heredoc.body[0]) - 1
    return index >= 0 and pos < heredocs[index].body[1]


# gh の、作成の操作を持つサブコマンド (gh pr create、gh issue create)
type GhSubcommand = Literal["pr", "issue"]
# gh_create_pattern の正規表現で、gh の位置を取るグループの名前
GH_GROUP: Final = "gh"

# gh pr create / gh issue create が受け取る、値を取るオプション
GH_TITLE_FLAG: Final = "--title"
GH_BODY_FLAG: Final = "--body"
GH_BASE_FLAG: Final = "--base"
GH_HEAD_FLAG: Final = "--head"
GH_VALUE_FLAGS: Final = frozenset({GH_TITLE_FLAG, GH_BODY_FLAG, GH_BASE_FLAG, GH_HEAD_FLAG})

# 本文をファイルで渡すオプション。中身はここでは読めない
GH_BODY_FILE_FLAG: Final = "--body-file"


class GhCreateArgs(NamedTuple):
    """gh pr create / gh issue create の引数。指定が無いものは空文字列"""

    title: str
    # --body-file で渡したときは、中身を読めないので None
    body: str | None
    base: str
    head: str


def gh_create_pattern(subcommand: GhSubcommand) -> re.Pattern[str]:
    """コマンドの位置にある gh <subcommand> create を探す正規表現を返す。gh の位置を GH_GROUP のグループで取る"""
    # gh pr create --title x / ; gh issue create
    return re.compile(rf"{COMMAND_START}(?P<{GH_GROUP}>gh\s+{subcommand}\s+create\b)")


def gh_args(command: str, pattern: re.Pattern[str]) -> GhCreateArgs | None:
    """gh <subcommand> create の引数を取り出す。対象外なら None

    pattern は gh_create_pattern で作ったもの。
    """
    # ヒアドキュメントの中身は命令ではないので除く。そのうえでコマンドの位置にあるものだけを対象にする
    heredocs = find_heredocs(command)
    # 一致は直前の区切り文字から始まるため、gh 自体の位置で判定する
    positions = (match.start(GH_GROUP) for match in pattern.finditer(command))
    start = next((pos for pos in positions if not in_heredoc_body(pos, heredocs)), None)
    if start is None:
        return None

    # 同じコマンドに複数のヒアドキュメントがある場合に備え、gh より前は読まない
    try:
        tokens = split_shell_words(command[start:])
    except ValueError:
        return None

    # 同じオプションが複数あれば、後ろのものを使う
    values: dict[str, str] = {}
    body_file = False
    # 語と、その次の語 (最後の語では None) の組で読む
    for token, following in zip_longest(tokens, tokens[1:]):
        if token == GH_BODY_FILE_FLAG:
            body_file = True
        # GH_BODY_FILE_FLAG は GH_VALUE_FLAGS に含まれないため、上と両方に当てはまることは無い
        if token in GH_VALUE_FLAGS and following is not None:
            values[token] = following
    return GhCreateArgs(
        title=values.get(GH_TITLE_FLAG, ""),
        body=None if body_file else values.get(GH_BODY_FLAG, ""),
        base=values.get(GH_BASE_FLAG, ""),
        head=values.get(GH_HEAD_FLAG, ""),
    )


# 今のブランチ名を調べるのに使う
GIT_COMMAND: Final = "git"
GIT_CURRENT_BRANCH_ARGS: Final = ("rev-parse", "--abbrev-ref", "HEAD")
# git の応答を待つ上限 (秒)。hook は Bash を実行するたびに動くので、長く待たせない
GIT_TIMEOUT_SECONDS: Final = 5
# git の出力の文字コード。ロケールに頼らず UTF-8 で読み、正しくないバイトは surrogate にして落ちないようにする
GIT_OUTPUT_ENCODING: Final = "utf-8"
GIT_OUTPUT_ERRORS: Final = "surrogateescape"


def current_branch() -> str:
    """今のブランチ名を返す。調べられない場合は空文字列"""
    # subprocess と shutil の import は、合わせて数 ms かかる。使うのは gh pr create で --head が無いときだけなので、
    # hook が動くたびに払わないよう、ここで import する
    import shutil
    import subprocess

    # PATH の検索をシェルや subprocess に任せず、見つけた絶対パスで呼ぶ
    git = shutil.which(GIT_COMMAND)
    if git is None:
        return ""
    try:
        out = subprocess.run(
            [git, *GIT_CURRENT_BRANCH_ARGS],
            capture_output=True,
            encoding=GIT_OUTPUT_ENCODING,
            errors=GIT_OUTPUT_ERRORS,
            timeout=GIT_TIMEOUT_SECONDS,
            # 失敗は例外にせず、下の returncode で見る
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == EXIT_SUCCESS else ""
