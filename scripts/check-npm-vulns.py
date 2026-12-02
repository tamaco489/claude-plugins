#!/usr/bin/env python3
"""CI で使う npm の道具 (Claude Code、Biome、prettier など) に、既知の脆弱性があるかを調べる。

.github/workflows/ から週に 1 回呼ばれる。手元で直接流してもよい (Issue は作らない。結果を出すだけ)。
結果を Markdown で標準出力に書く。Issue を作る・閉じるのは workflow の側。
調べられなかったとき (下の「止める」もの) も、その理由を Issue の本文にする Markdown で標準出力に書き
(_vulns.failure_report)、終了コード 1 で終わる。workflow は、それで Issue を作る・コメントする。
標準出力と標準エラーは、ロケールに頼らず UTF-8 で書く (_vulns.configure_output)。

調べる道具は、コードに書かず、版の変数の直前の行にある Renovate の注釈から読む。
道具を足すときは、注釈を付けて版の変数を書くだけでよく、このスクリプトは変えなくてよい。

  # renovate: datasource=npm depName=prettier          (scripts/*.sh)
  PRETTIER_VERSION="3.10.1"

  # renovate: datasource=npm depName=@anthropic-ai/claude-code   (.github/workflows/*.yaml、*.yml)
  CLAUDE_CODE_VERSION: 2.1.334

注釈は、Renovate (renovate.json の customManagers) が版を上げるものと同じ範囲で読む。
Renovate が上げない版を「調べた」と書かないよう、対象のファイルと正規表現を renovate.json とそろえている。
renovate.json の managerFilePatterns か matchStrings を変えたら、ANNOTATED_FILES と *_VERSION_ANNOTATION も変える。
  - 対象のファイル: scripts/*.sh (シェル)、.github/workflows/*.yaml と *.yml (YAML)
  - 注釈: `# renovate: datasource=<名前> depName=<名前>` のあとに ` versioning=<名前>` だけを書いてよい。
    ほかの語が続くと Renovate は読まない
  - 版の変数: 注釈の次の行 (間の空行と字下げは許す)。名前は大文字で始まり、大文字・数字・_ だけ
    シェルは NAME="版" (" で囲む)。YAML は NAME: 版 (: のあとに空白 1 つ。版をクォートで囲むと、
    クォートも版として読まれ、固定の版の形でないとして止める)

手順:
  1. ANNOTATED_FILES のファイルから、datasource=npm の注釈と、その次の行の版を読む
     datasource が npm でない注釈 (pypi、python-version) は対象外
  2. 道具ごとに、npm の registry で、固定した版が公開されているかを確かめる
     名前や版を書き誤ると、OSV は 0 件を返し、「脆弱性が無い」と区別できないため
  3. OSV の API に、パッケージの名前と版で問い合わせ、CVE でまとめる
  4. npm の latest の版も同じように調べる。latest が固定した版より新しい (semver 2.0 の順で比べる) ときだけ、
     上げると直るものを示す。prerelease を固定して latest より新しいときは、上げる先が無いとする

止める (終了コード 1 にする) もの:
  - datasource=npm の注釈が 1 つも無い
  - 行の頭 (字下げは許す) に書いた `# renovate: datasource=npm` の注釈を、Renovate の形で読めない
    (注釈の末尾に余計な語がある、次の行が版の変数でない、など)。Renovate が版を上げない書き誤りのため
  - 名前が npm のパッケージ名の形でない、版が semver 2.0 の固定の版 (1.2.3、1.2.3-beta.1) でない
    (^1.2 などの範囲、先頭が 0 の数 (01.2.3)、ビルドの情報 (+build) は不可)
  - registry に、その名前や版が無い。registry の latest の版が semver 2.0 の固定の版でない
  - 通信の失敗、応答の形の違い

出力は、Issue の本文の上限 (_vulns.GITHUB_BODY_LIMIT) に収まるよう、超えたら後ろを省く。

使い方:
  scripts/check-npm-vulns.py

環境変数:
  GITHUB_OUTPUT  あれば (GitHub Actions の中)、件数を vuln_count=<件数> の形で書く。件数は道具ごとの合計

終了コード: 0 は調べ終えた (脆弱性の有無は問わない)。1 は調べられなかった
"""

import re
import sys
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Final, NamedTuple

from _vulns import (
    OsvVulnerability,
    Vulnerability,
    alias_lines,
    configure_output,
    failure_report,
    fetch_json,
    fit_issue_body,
    group_by_cve,
    osv_link,
    query_osv,
    table_cell,
    write_github_output,
)

REPO_ROOT: Final = Path(__file__).resolve().parent.parent

# Renovate の matchStrings と同じ正規表現 (renovate.json)。名前付きの組の書き方 (?P<...>) だけを Python に合わせ、
# 使わない組 (versioning) には名前を付けない。re.ASCII は、Renovate が使う RE2 の \s と \S (ASCII だけ) に合わせるため
# シェルの版の [^"]+ は改行もまたぐ (Renovate と同じ)。改行を含む値は固定の版ではないので、validate で止まる
#
# # renovate: datasource=npm depName=@biomejs/biome
# BIOME_VERSION="2.6.9"
SHELL_VERSION_ANNOTATION: Final = re.compile(
    r"# renovate: datasource=(?P<datasource>\S+) depName=(?P<name>\S+)(?: versioning=\S+)?\n"
    r'\s*(?P<variable>[A-Z][A-Z0-9_]*)="(?P<version>[^"]+)"',
    re.ASCII,
)
#   # renovate: datasource=npm depName=@anthropic-ai/claude-code
#   CLAUDE_CODE_VERSION: 2.1.334
YAML_VERSION_ANNOTATION: Final = re.compile(
    r"# renovate: datasource=(?P<datasource>\S+) depName=(?P<name>\S+)(?: versioning=\S+)?\n"
    r"\s*(?P<variable>[A-Z][A-Z0-9_]*): (?P<version>\S+)",
    re.ASCII,
)
# 行の頭 (字下げは許す) の npm の注釈。Renovate の形で読めなければ、書き誤りとして止める
# 文字列の中の注釈 (echo "# renovate: ...") は、書いた人が版を上げるつもりのものではないので対象にしない
#   # renovate: datasource=npm depName=prettier extra   (末尾に余計な語。Renovate は読まない)
NPM_ANNOTATION_LINE: Final = re.compile(r"[ \t]*(?P<annotation># renovate: datasource=npm)(?:[ \t]|$)")
LINE_SEPARATOR: Final = "\n"
NPM_DATASOURCE: Final = "npm"
OSV_ECOSYSTEM: Final = "npm"

# prettier、@anthropic-ai/claude-code (npm のパッケージ名。URL に入れるので、使える文字を絞る)
NPM_PACKAGE_NAME: Final = re.compile(r"(?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*")
# 2.1.334、1.0.0-beta.1 (固定の版。^1.2 や latest のような範囲やタグは調べられない)
# 名前と版は fullmatch で使う。$ は末尾の改行の前でも一致するため。\d は全角などの数字にも一致するので [0-9] で書く
# 数の先頭の 0 と、空の識別子 (1.0.0-a..b) は parse_semver が確かめる (semver 2.0 の 2 と 9)
EXACT_VERSION: Final = re.compile(r"(?P<core>[0-9]+\.[0-9]+\.[0-9]+)(?:-(?P<prerelease>[0-9A-Za-z.-]+))?")
# 版の数と、prerelease の識別子の区切り
VERSION_SEPARATOR: Final = "."
ZERO: Final = "0"
# リリース版と prerelease の版の順 (同じ番号なら、リリース版のほうが新しい。semver 2.0 の 11.3)
PRERELEASE_RANK: Final = 0
RELEASE_RANK: Final = 1
# prerelease の識別子の種類の順 (数だけのものは、文字を含むものより前。semver 2.0 の 11.4.3)
NUMERIC_ID_RANK: Final = 0
ALPHANUMERIC_ID_RANK: Final = 1

NPM_REGISTRY: Final = "https://registry.npmjs.org/"
# スコープの @ は URL にそのまま書き、/ は %2F にする (@anthropic-ai%2Fclaude-code)
NPM_NAME_SAFE_CHARS: Final = "@"
# registry の、最新の版を指す dist-tag
LATEST_TAG: Final = "latest"
REGISTRY_VERSION_KEY: Final = "version"

# 調べられなかったときの報告の見出し
FAILURE_TITLE: Final = "CI の npm の道具の脆弱性を調べられなかった"

# 終了コード: 0 は調べ終えた (脆弱性の有無は問わない)、1 は調べられなかった
EXIT_SUCCESS: Final = 0
EXIT_FAILURE: Final = 1


class AnnotatedFiles(NamedTuple):
    """注釈を探すファイル (リポジトリのルートからの glob) と、そのファイルの注釈と版の変数の正規表現"""

    pattern: str
    annotation: re.Pattern[str]


# 注釈を探すファイル。Renovate が版を上げるファイル (renovate.json の managerFilePatterns) と同じにする
ANNOTATED_FILES: Final = (
    AnnotatedFiles("scripts/*.sh", SHELL_VERSION_ANNOTATION),
    AnnotatedFiles(".github/workflows/*.yaml", YAML_VERSION_ANNOTATION),
    AnnotatedFiles(".github/workflows/*.yml", YAML_VERSION_ANNOTATION),
)

# 数を、桁数と数字の並びで表す。先頭に 0 が無ければ、この順で比べると数の大小と一致する。
# int にしないのは、int の桁数の上限 (4300 桁) で ValueError にならないようにするため
type Numeral = tuple[int, str]
# prerelease の識別子 1 つ。種類の順、数、文字の並びの順で比べる
type PrereleaseId = tuple[int, Numeral, str]


class Semver(NamedTuple):
    """semver 2.0 の版。この組のまま比べると、semver の優先順位 (11) と一致する"""

    major: Numeral
    minor: Numeral
    patch: Numeral
    release: int
    prerelease: tuple[PrereleaseId, ...]


class Annotation(NamedTuple):
    """注釈 1 つと、その次の行の版の変数"""

    name: str
    version: str
    # 注釈のあるファイル (リポジトリのルートからのパス) と、版の変数の名前
    path: str
    variable: str


class NpmTool(NamedTuple):
    """調べる道具 1 つ。同じ名前と版が複数の場所にあれば、1 つにまとめる"""

    name: str
    version: str
    # 版を書いた場所 ("`scripts/check-mods.sh` の `PRETTIER_VERSION`")
    sources: tuple[str, ...]


class ToolReport(NamedTuple):
    """道具 1 つを調べた結果"""

    tool: NpmTool
    current: dict[str, Vulnerability]
    latest_version: str
    latest: dict[str, Vulnerability]
    # latest が固定した版より新しく、上げる先があるか
    upgradable: bool


def numeral(digits: str) -> Numeral | None:
    """数字の並びを Numeral にする。先頭が 0 の 2 桁以上の数は semver では使えないので None"""
    if len(digits) > 1 and digits.startswith(ZERO):
        return None
    return len(digits), digits


def prerelease_id(identifier: str) -> PrereleaseId | None:
    """prerelease の識別子 1 つを、比べられる形にする。空や、先頭が 0 の数なら None"""
    if not identifier:
        return None
    if not identifier.isdigit():
        return ALPHANUMERIC_ID_RANK, (0, ""), identifier
    number = numeral(identifier)
    if number is None:
        return None
    return NUMERIC_ID_RANK, number, ""


def parse_semver(version: str) -> Semver | None:
    """semver 2.0 の固定の版 (ビルドの情報は不可) を読む。形が違えば None"""
    match = EXACT_VERSION.fullmatch(version)
    if match is None:
        return None
    numbers = [numeral(part) for part in match.group("core").split(VERSION_SEPARATOR)]
    major, minor, patch = numbers
    if major is None or minor is None or patch is None:
        return None
    prerelease = match.group("prerelease")
    if prerelease is None:
        return Semver(major, minor, patch, RELEASE_RANK, ())
    ids = [prerelease_id(part) for part in prerelease.split(VERSION_SEPARATOR)]
    valid_ids = [identifier for identifier in ids if identifier is not None]
    if len(valid_ids) != len(ids):
        return None
    return Semver(major, minor, patch, PRERELEASE_RANK, tuple(valid_ids))


def is_newer(candidate: str, base: str) -> bool:
    """candidate が base より新しい版か。どちらかが semver 2.0 の固定の版でなければ、比べられないので ValueError"""
    candidate_semver = parse_semver(candidate)
    base_semver = parse_semver(base)
    if candidate_semver is None or base_semver is None:
        raise ValueError(f"semver の版として比べられません: {candidate!r}, {base!r}")
    return candidate_semver > base_semver


def line_offsets(text: str) -> list[tuple[int, int, str]]:
    """行ごとに、行の番号 (1 から)、ファイルの頭からの位置、行の中身を返す"""
    offsets: list[tuple[int, int, str]] = []
    start = 0
    for number, line in enumerate(text.split(LINE_SEPARATOR), start=1):
        offsets.append((number, start, line))
        start += len(line) + len(LINE_SEPARATOR)
    return offsets


def unreadable_annotation(path: str, text: str, read_at: set[int]) -> str | None:
    """行の頭の npm の注釈のうち、Renovate の形で読めなかったものを、止める理由にして返す。無ければ None"""
    for number, start, line in line_offsets(text):
        match = NPM_ANNOTATION_LINE.match(line)
        if match is None:
            continue
        if start + match.start("annotation") in read_at:
            continue
        return (
            f"{path}:{number}: Renovate が読めない形の注釈です: {line.strip()!r}\n"
            "  注釈の末尾は depName=<名前> か versioning=<名前> にし、次の行に版の変数"
            ' (NAME="1.2.3" か NAME: 1.2.3) を書く'
        )
    return None


def parse_annotations(path: str, text: str, pattern: re.Pattern[str]) -> list[Annotation]:
    """ファイルの中身から、datasource=npm の注釈と版を、Renovate と同じ正規表現で読む

    行の頭の npm の注釈を読めなければ、Renovate も版を上げないので ValueError にする。
    """
    annotations: list[Annotation] = []
    # Renovate の形で読めた注釈の位置。datasource を問わず記録し、npm でない注釈を書き誤りとしない
    read_at: set[int] = set()
    for match in pattern.finditer(text):
        read_at.add(match.start())
        if match.group("datasource") != NPM_DATASOURCE:
            continue
        annotations.append(
            Annotation(
                name=match.group("name"),
                version=match.group("version"),
                path=path,
                variable=match.group("variable"),
            )
        )
    reason = unreadable_annotation(path, text, read_at)
    if reason is not None:
        raise ValueError(reason)
    return annotations


def validate(annotation: Annotation) -> None:
    """名前と版の形を確かめる

    名前は URL に入れるため。版は、範囲では OSV に問い合わせられず、semver でなければ latest と比べられないため。
    """
    where = f"{annotation.path} の {annotation.variable}"
    if NPM_PACKAGE_NAME.fullmatch(annotation.name) is None:
        raise ValueError(f"{where}: npm のパッケージ名の形ではありません: {annotation.name!r}")
    if parse_semver(annotation.version) is None:
        raise ValueError(f"{where}: 固定の版 (例: 1.2.3) ではありません: {annotation.version!r}")


def merge_tools(annotations: list[Annotation]) -> list[NpmTool]:
    """同じ名前と版をまとめ、名前と版の順 (出どころも名前の順) に並べる。版の違うものは別の道具として両方を調べる"""
    sources: dict[tuple[str, str], list[str]] = {}
    for annotation in annotations:
        source = f"`{annotation.path}` の `{annotation.variable}`"
        sources.setdefault((annotation.name, annotation.version), []).append(source)
    return [NpmTool(name, version, tuple(sorted(found))) for (name, version), found in sorted(sources.items())]


def read_tools(root: Path) -> list[NpmTool]:
    annotations: list[Annotation] = []
    for files in ANNOTATED_FILES:
        for file in sorted(root.glob(files.pattern)):
            path = file.relative_to(root).as_posix()
            annotations += parse_annotations(path, file.read_text(encoding="utf-8"), files.annotation)
    if not annotations:
        patterns = ", ".join(files.pattern for files in ANNOTATED_FILES)
        raise ValueError(f"datasource={NPM_DATASOURCE} の注釈が見つかりません ({patterns})")
    for annotation in annotations:
        validate(annotation)
    return merge_tools(annotations)


def registry_url(name: str, ref: str) -> str:
    return f"{NPM_REGISTRY}{urllib.parse.quote(name, safe=NPM_NAME_SAFE_CHARS)}/{urllib.parse.quote(ref, safe='')}"


def registry_version(name: str, ref: str) -> str:
    """registry に、名前と版 (または dist-tag) を引き、その版を返す。無ければ ValueError"""
    try:
        result = fetch_json(registry_url(name, ref))
    except urllib.error.HTTPError as error:
        raise ValueError(f"npm の registry で {name}@{ref} を引けませんでした ({error})") from error
    if not isinstance(result, dict):
        raise ValueError(f"npm の registry の {name}@{ref} の応答が辞書ではありません")
    version = result.get(REGISTRY_VERSION_KEY)
    if not isinstance(version, str) or parse_semver(version) is None:
        raise ValueError(f"npm の registry の {name}@{ref} の版が読めません: {version!r}")
    return version


def ensure_published(tool: NpmTool) -> None:
    published = registry_version(tool.name, tool.version)
    if published != tool.version:
        raise ValueError(f"npm の registry の {tool.name}@{tool.version} が、別の版 {published!r} を返しました")


def query_package(name: str, version: str) -> list[OsvVulnerability]:
    return query_osv({"package": {"name": name, "ecosystem": OSV_ECOSYSTEM}, "version": version})


def find_vulnerabilities(name: str, version: str) -> dict[str, Vulnerability]:
    return group_by_cve(query_package(name, version))


def check_tool(tool: NpmTool) -> ToolReport:
    ensure_published(tool)
    current = find_vulnerabilities(tool.name, tool.version)
    latest_version = registry_version(tool.name, LATEST_TAG)
    upgradable = is_newer(latest_version, tool.version)
    if latest_version == tool.version:
        return ToolReport(tool, current, latest_version, current, upgradable=upgradable)
    latest = find_vulnerabilities(tool.name, latest_version)
    return ToolReport(tool, current, latest_version, latest, upgradable=upgradable)


def fix_status(key: str, latest: dict[str, Vulnerability], *, upgradable: bool) -> str:
    """latest の版に上げると、その脆弱性が直るかを表の文言で返す"""
    if not upgradable:
        return f"`{LATEST_TAG}` と同じか新しい版を使っている"
    if key in latest:
        return "直らない"
    return "直る"


def closing_note(latest_version: str, *, upgradable: bool) -> str:
    """道具ごとの最後に書く、次にすることの案内を返す"""
    if not upgradable:
        return f"`{LATEST_TAG}` と同じか新しい版でも直っていない。修正版のリリースを待つ。"
    return f"`{latest_version}` に上げると直るものがあれば、Renovate の PR を待つか、注釈の付いた版の変数を手で上げる。"


def render_tool(report: ToolReport) -> list[str]:
    tool, current, latest_version, latest, upgradable = report
    lines = [
        f"### `{tool.name}`",
        "",
        f"- 調べた版: `{tool.version}` ({', '.join(tool.sources)})",
        f"- 件数: {len(current)} 件 (CVE でまとめた数)",
        f"- npm の `{LATEST_TAG}` の版: `{latest_version}` ({len(latest)} 件)",
        "",
    ]
    if not current:
        return [*lines, "既知の脆弱性はありません。"]

    lines += [
        f"| 脆弱性 | 概要 | `{latest_version}` で直るか |",
        "| --- | --- | --- |",
    ]
    for key in sorted(current):
        vuln = current[key]
        lines.append(
            f"| {osv_link(vuln)} | {table_cell(vuln.summary)} | {fix_status(key, latest, upgradable=upgradable)} |"
        )
    lines += ["", "別名 (同じ脆弱性の別の ID):", "", *alias_lines(current)]
    return [*lines, "", closing_note(latest_version, upgradable=upgradable)]


def total_count(reports: list[ToolReport]) -> int:
    return sum(len(report.current) for report in reports)


def render_markdown(reports: list[ToolReport]) -> str:
    lines = [
        "## CI の npm の道具の既知の脆弱性",
        "",
        f"- 調べた道具: {len(reports)} 個 (`# renovate: datasource={NPM_DATASOURCE}` の注釈を付けた版の変数)",
        f"- 件数: {total_count(reports)} 件 (道具ごとに CVE でまとめた数の合計)",
    ]
    for report in reports:
        lines += ["", *render_tool(report)]
    return "\n".join(lines) + "\n"


def main() -> int:
    configure_output()
    try:
        reports = [check_tool(tool) for tool in read_tools(REPO_ROOT)]
    except (OSError, ValueError, urllib.error.URLError) as error:
        # HTTPError と URLError は OSError の派生だが、意図が分かるように並べて書く
        print(f"脆弱性を調べられませんでした: {error}", file=sys.stderr)
        sys.stdout.write(failure_report(FAILURE_TITLE, error))
        return EXIT_FAILURE

    sys.stdout.write(fit_issue_body(render_markdown(reports)))
    write_github_output(total_count(reports))
    return EXIT_SUCCESS


if __name__ == "__main__":
    sys.exit(main())
