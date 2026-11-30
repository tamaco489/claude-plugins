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
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_SCRIPT = REPO_ROOT / "scripts" / "check-python.sh"

# MIN_PYTHON="3.12.16"
MIN_PYTHON_LINE = re.compile(r'^MIN_PYTHON="(?P<version>[^"]+)"$', re.MULTILINE)
# 3.12.16 (パッチ版まで書いたもの)
PATCH_VERSION = re.compile(r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")

CPYTHON_REPO = "python/cpython"
GITHUB_API = "https://api.github.com"
# このメディアタイプで commits の API を呼ぶと、本文がコミットの SHA だけになる
GITHUB_SHA_MEDIA_TYPE = "application/vnd.github.sha"
GITHUB_JSON_MEDIA_TYPE = "application/vnd.github+json"
TAG_PREFIX = "v"
# refs/tags/v3.12.16 (rc やベータのタグは含めない)
RELEASE_TAG_REF = re.compile(r"^refs/tags/v(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")

OSV_QUERY_URL = "https://api.osv.dev/v1/query"
OSV_VULN_PAGE = "https://osv.dev/vulnerability/"
CVE_PREFIX = "CVE-"

HTTP_TIMEOUT_SECONDS = 30
USER_AGENT = "claude-plugins-python-vulns"
OUTPUT_KEY = "vuln_count"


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
    token = os.environ.get("GITHUB_TOKEN")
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
    refs: list[dict[str, Any]] = json.loads(http_get(url, GITHUB_JSON_MEDIA_TYPE))
    patches = [int(current.group("patch"))]
    for ref in refs:
        match = RELEASE_TAG_REF.match(ref.get("ref", ""))
        if match and match.group("major") == major and match.group("minor") == minor:
            patches.append(int(match.group("patch")))
    return f"{major}.{minor}.{max(patches)}"


def query_osv(commit: str) -> list[dict[str, Any]]:
    vulns: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        payload: dict[str, str] = {"commit": commit}
        if page_token:
            payload["page_token"] = page_token
        request = urllib.request.Request(
            OSV_QUERY_URL,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            result: dict[str, Any] = json.loads(response.read())
        vulns.extend(result.get("vulns", []))
        page_token = result.get("next_page_token")
        if not page_token:
            return vulns


def first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return ""


def group_by_cve(vulns: list[dict[str, Any]]) -> dict[str, Vulnerability]:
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
        if not upgradable:
            fixed = "最新のパッチ版を使っている"
        elif key in latest:
            fixed = "直らない"
        else:
            fixed = "直る"
        summary = vuln.summary.replace("|", "\\|")
        lines.append(f"| {osv_link(vuln)} | {summary} | {fixed} |")

    lines += ["", "別名 (同じ脆弱性の別の ID):", ""]
    for key in sorted(current):
        others = sorted(current[key].ids - {key})
        lines.append(f"- {key}: {', '.join(others) if others else 'なし'}")

    lines.append("")
    if upgradable:
        lines.append(
            f"`{latest_version}` に上げると直るものがあれば、Renovate の PR を待つか、"
            "`.claude/rules/github/dependencies.md` の手順で上げる。"
        )
    else:
        lines.append("最新のパッチ版でも直っていない。修正版のリリースを待つ。")
    return "\n".join(lines) + "\n"


def write_github_output(count: int) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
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
        return 1

    sys.stdout.write(render_markdown(version, current, latest_version, latest))
    write_github_output(len(current))
    return 0


if __name__ == "__main__":
    sys.exit(main())
