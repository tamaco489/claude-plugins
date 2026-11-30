#!/usr/bin/env python3
"""CI で使う Python (scripts/check-python.sh の MIN_PYTHON) に、既知の脆弱性があるかを調べる。

.github/workflows/python-vulns.yaml から週に 1 回呼ばれる。手元で直接流してもよい。
結果を Markdown で標準出力に書く。Issue を作る・閉じるのは workflow の側で、このスクリプトは結果を出すだけ。

手順:
  1. scripts/check-python.sh の MIN_PYTHON (例: 3.12.16) を読む
  2. GitHub の API で、python/cpython のタグ v<版> が指すコミットの SHA を引く
  3. OSV の API に、そのコミットで問い合わせる
     版の名前で問い合わせると、OSV がまだ知らない版でも 0 件が返り、「脆弱性が無い」と区別できないため
  4. 同じ脆弱性が別名 (CVE、PSF-、BIT-) で重複して返るので、CVE でまとめる
  5. 同じマイナー版 (3.12 系) の最新のパッチ版も同じように調べ、上げると直るものを示す

使い方:
  scripts/check-python-vulns.py

環境変数:
  GITHUB_TOKEN   あれば GitHub の API に付けて送る (付けないと API の回数の上限が低い)
  GITHUB_OUTPUT  あれば (GitHub Actions の中)、件数を vuln_count=<件数> の形で書く

終了コード: 0 は調べ終えた (脆弱性の有無は問わない)。1 は調べられなかった (通信の失敗、版が読めないなど)
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, NotRequired, TypedDict

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
CHECK_SCRIPT: Final = REPO_ROOT / "scripts" / "check-python.sh"

# MIN_PYTHON="3.12.16"
MIN_PYTHON_LINE: Final = re.compile(r'^MIN_PYTHON="(?P<version>[^"]+)"$', re.MULTILINE)
# 3.12.16 (パッチ版まで書いたもの)
PATCH_VERSION: Final = re.compile(r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")

CPYTHON_REPO: Final = "python/cpython"
GITHUB_API: Final = "https://api.github.com"
# このメディアタイプで commits の API を呼ぶと、本文がコミットの SHA だけになる
GITHUB_SHA_MEDIA_TYPE: Final = "application/vnd.github.sha"
GITHUB_JSON_MEDIA_TYPE: Final = "application/vnd.github+json"
TAG_PREFIX: Final = "v"
# refs/tags/v3.12.16 (rc やベータのタグは含めない)
RELEASE_TAG_REF: Final = re.compile(r"^refs/tags/v(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")

OSV_QUERY_URL: Final = "https://api.osv.dev/v1/query"
OSV_VULN_PAGE: Final = "https://osv.dev/vulnerability/"
CVE_PREFIX: Final = "CVE-"

HTTP_TIMEOUT_SECONDS: Final = 30
USER_AGENT: Final = "claude-plugins-python-vulns"
OUTPUT_KEY: Final = "vuln_count"

# GitHub の API に付けるトークンと、GitHub Actions の出力のファイルを渡す環境変数
GITHUB_TOKEN_ENV: Final = "GITHUB_TOKEN"
GITHUB_OUTPUT_ENV: Final = "GITHUB_OUTPUT"

# Markdown の表の列の区切り。概要の中にあれば、表が崩れないよう \ を付ける
MARKDOWN_TABLE_PIPE: Final = "|"
MARKDOWN_ESCAPED_PIPE: Final = "\\|"

# 終了コード: 0 は調べ終えた (脆弱性の有無は問わない)、1 は調べられなかった
EXIT_SUCCESS: Final = 0
EXIT_FAILURE: Final = 1


class GitRef(TypedDict):
    """GitHub の matching-refs の API が返す ref 1 件のうち、使うキー"""

    # refs/tags/v3.12.16
    ref: NotRequired[str]


class OsvQuery(TypedDict):
    """OSV の query の API に送る問い合わせ"""

    # 調べるコミットの SHA
    commit: str
    # 前の応答の next_page_token。2 ページ目以降だけ付ける
    page_token: NotRequired[str]


class OsvVulnerability(TypedDict):
    """OSV の API が返す脆弱性 1 件のうち、使うキー"""

    id: NotRequired[str]
    # 同じ脆弱性の別の ID (CVE-、PSF- など)
    aliases: NotRequired[list[str]]
    summary: NotRequired[str]
    details: NotRequired[str]


class OsvQueryResult(TypedDict):
    """OSV の query の API の応答のうち、使うキー"""

    vulns: NotRequired[list[OsvVulnerability]]
    # 続きのページがあるときだけ付く
    next_page_token: NotRequired[str]


@dataclass
class Vulnerability:
    """CVE でまとめた 1 件の脆弱性。ids は OSV が返した別名をすべて含む"""

    key: str
    summary: str
    ids: set[str] = field(default_factory=set)


def read_min_python() -> str:
    text = CHECK_SCRIPT.read_text()
    match = MIN_PYTHON_LINE.search(text)
    if match is None:
        raise ValueError(f"{CHECK_SCRIPT} に MIN_PYTHON の行が見つかりません")
    version = match.group("version")
    if PATCH_VERSION.match(version) is None:
        raise ValueError(f"MIN_PYTHON がパッチ版まで書かれていません: {version!r} (例: 3.12.16)")
    return version


def github_headers(accept: str) -> dict[str, str]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    token = os.environ.get(GITHUB_TOKEN_ENV)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def http_get(url: str, accept: str) -> bytes:
    request = urllib.request.Request(url, headers=github_headers(accept))
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        body: bytes = response.read()
        return body


def tag_commit_sha(version: str) -> str:
    tag = f"{TAG_PREFIX}{version}"
    url = f"{GITHUB_API}/repos/{CPYTHON_REPO}/commits/{tag}"
    try:
        return http_get(url, GITHUB_SHA_MEDIA_TYPE).decode().strip()
    except urllib.error.HTTPError as error:
        # 存在しないタグは 404 ではなく 422 が返るため、状態コードで分けずにタグ名を添えて伝える
        raise ValueError(f"{CPYTHON_REPO} のタグ {tag} を引けませんでした ({error})") from error


def latest_patch_version(version: str) -> str:
    """同じマイナー版の、リリース済みの最新のパッチ版を返す"""
    current = PATCH_VERSION.match(version)
    if current is None:
        raise ValueError(f"版の形式が読めません: {version!r}")
    major, minor = current.group("major"), current.group("minor")
    url = f"{GITHUB_API}/repos/{CPYTHON_REPO}/git/matching-refs/tags/{TAG_PREFIX}{major}.{minor}."
    refs: list[GitRef] = json.loads(http_get(url, GITHUB_JSON_MEDIA_TYPE))
    patches = [int(current.group("patch"))]
    for ref in refs:
        match = RELEASE_TAG_REF.match(ref.get("ref", ""))
        if not match or match.group("major") != major or match.group("minor") != minor:
            continue
        patches.append(int(match.group("patch")))
    return f"{major}.{minor}.{max(patches)}"


def query_osv(commit: str) -> list[OsvVulnerability]:
    vulns: list[OsvVulnerability] = []
    page_token: str | None = None
    while True:
        payload: OsvQuery = {"commit": commit}
        if page_token:
            payload["page_token"] = page_token
        request = urllib.request.Request(
            OSV_QUERY_URL,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            result: OsvQueryResult = json.loads(response.read())
        vulns.extend(result.get("vulns", []))
        page_token = result.get("next_page_token")
        if not page_token:
            return vulns


def first_line(text: str) -> str:
    """空でない最初の行を、前後の空白を外して返す。無ければ空文字列"""
    return next((stripped for stripped in map(str.strip, text.splitlines()) if stripped), "")


def group_by_cve(vulns: list[OsvVulnerability]) -> dict[str, Vulnerability]:
    """OSV の結果を CVE ごとにまとめる。CVE の別名が無いものは、OSV の ID をそのままキーにする"""
    grouped: dict[str, Vulnerability] = {}
    for vuln in vulns:
        vuln_id = vuln.get("id", "")
        names = {vuln_id, *vuln.get("aliases", [])}
        cves = sorted(name for name in names if name.startswith(CVE_PREFIX))
        key = cves[0] if cves else vuln_id
        summary = vuln.get("summary") or first_line(vuln.get("details", ""))
        entry = grouped.setdefault(key, Vulnerability(key=key, summary=summary))
        entry.ids.update(names)
        # 別名のほうには summary が無いことがあるため、あるほうを使う
        if not entry.summary:
            entry.summary = summary
    return grouped


def find_vulnerabilities(version: str) -> dict[str, Vulnerability]:
    return group_by_cve(query_osv(tag_commit_sha(version)))


def osv_link(vuln: Vulnerability) -> str:
    return f"[{vuln.key}]({OSV_VULN_PAGE}{vuln.key})"


def fix_status(key: str, latest: dict[str, Vulnerability], upgradable: bool) -> str:
    """最新のパッチ版に上げると、その脆弱性が直るかを表の文言で返す"""
    if not upgradable:
        return "最新のパッチ版を使っている"
    if key in latest:
        return "直らない"
    return "直る"


def closing_note(latest_version: str, upgradable: bool) -> str:
    """報告の最後に書く、次にすることの案内を返す"""
    if not upgradable:
        return "最新のパッチ版でも直っていない。修正版のリリースを待つ。"
    return (
        f"`{latest_version}` に上げると直るものがあれば、Renovate の PR を待つか、"
        "`.claude/rules/github/dependencies.md` の手順で上げる。"
    )


def render_markdown(
    version: str,
    current: dict[str, Vulnerability],
    latest_version: str,
    latest: dict[str, Vulnerability],
) -> str:
    lines = [
        "## CI の Python の既知の脆弱性",
        "",
        f"- 調べた版: `{version}` (`scripts/check-python.sh` の `MIN_PYTHON`)",
        f"- 件数: {len(current)} 件 (CVE でまとめた数)",
        f"- 同じマイナー版の最新のパッチ版: `{latest_version}` ({len(latest)} 件)",
        "",
    ]
    if not current:
        lines.append("既知の脆弱性はありません。")
        return "\n".join(lines) + "\n"

    upgradable = latest_version != version
    lines += [
        f"| 脆弱性 | 概要 | `{latest_version}` で直るか |",
        "| --- | --- | --- |",
    ]
    for key in sorted(current):
        vuln = current[key]
        summary = vuln.summary.replace(MARKDOWN_TABLE_PIPE, MARKDOWN_ESCAPED_PIPE)
        lines.append(f"| {osv_link(vuln)} | {summary} | {fix_status(key, latest, upgradable)} |")

    lines += ["", "別名 (同じ脆弱性の別の ID):", ""]
    for key in sorted(current):
        others = sorted(current[key].ids - {key})
        lines.append(f"- {key}: {', '.join(others) if others else 'なし'}")

    lines += ["", closing_note(latest_version, upgradable)]
    return "\n".join(lines) + "\n"


def write_github_output(count: int) -> None:
    output = os.environ.get(GITHUB_OUTPUT_ENV)
    # GitHub Actions の外では書かない
    if not output:
        return
    with Path(output).open("a") as file:
        file.write(f"{OUTPUT_KEY}={count}\n")


def main() -> int:
    try:
        version = read_min_python()
        current = find_vulnerabilities(version)
        latest_version = latest_patch_version(version)
        latest = current if latest_version == version else find_vulnerabilities(latest_version)
    except (OSError, ValueError, urllib.error.URLError) as error:
        # HTTPError と URLError は OSError の派生だが、意図が分かるように並べて書く
        print(f"脆弱性を調べられませんでした: {error}", file=sys.stderr)
        return EXIT_FAILURE

    sys.stdout.write(render_markdown(version, current, latest_version, latest))
    write_github_output(len(current))
    return EXIT_SUCCESS


if __name__ == "__main__":
    sys.exit(main())
