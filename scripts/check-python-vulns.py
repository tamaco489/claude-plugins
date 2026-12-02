#!/usr/bin/env python3
"""CI で使う Python (scripts/check-python.sh の MIN_PYTHON) に、既知の脆弱性があるかを調べる。

.github/workflows/python-vulns.yaml から週に 1 回呼ばれる。手元で直接流してもよい。
結果を Markdown で標準出力に書く。Issue を作る・閉じるのは workflow の側で、このスクリプトは結果を出すだけ。
調べられなかったときも、その理由を Issue の本文にする Markdown で標準出力に書き (_vulns.failure_report)、
終了コード 1 で終わる。workflow は、それで Issue を作る・コメントする。
標準出力と標準エラーは、ロケールに頼らず UTF-8 で書く (_vulns.configure_output)。
OSV への問い合わせと結果のまとめ方は、scripts/check-npm-vulns.py と共有する (scripts/_vulns.py)。

手順:
  1. scripts/check-python.sh の MIN_PYTHON (例: 3.12.16) を読む
  2. GitHub の API で、python/cpython のタグ v<版> が指すコミットの SHA を引く
  3. OSV の API に、そのコミットで問い合わせる
     版の名前で問い合わせると、OSV がまだ知らない版でも 0 件が返り、「脆弱性が無い」と区別できないため
  4. 同じ脆弱性が別名 (CVE、PSF-、BIT-) で重複して返るので、CVE でまとめる
  5. 同じマイナー版 (3.12 系) の最新のパッチ版も同じように調べ、上げると直るものを示す

出力は、Issue の本文の上限 (_vulns.GITHUB_BODY_LIMIT) に収まるよう、超えたら後ろを省く。
通信は https だけで、https でない URL へのリダイレクトは追わない (トークンを送らないため。_vulns.open_url)。
別のホストへのリダイレクトでは、トークン (Authorization) を外す。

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
from pathlib import Path
from typing import Final, NotRequired, TypedDict, TypeGuard

from _vulns import (
    OsvVulnerability,
    Vulnerability,
    alias_lines,
    configure_output,
    failure_report,
    fit_issue_body,
    group_by_cve,
    open_url,
    osv_link,
    table_cell,
    write_github_output,
)
from _vulns import query_osv as query_osv_api

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
CHECK_SCRIPT: Final = REPO_ROOT / "scripts" / "check-python.sh"

# MIN_PYTHON="3.12.16"
MIN_PYTHON_LINE: Final = re.compile(r'^MIN_PYTHON="(?P<version>[^"]+)"$', re.MULTILINE)
# 3.12.16 (パッチ版まで書いたもの)
# fullmatch で使う。$ は末尾の改行の前でも一致するため。re.ASCII は、\d を全角などの数字に一致させないため
# (int() はそれらの数字も読めてしまう)
PATCH_VERSION: Final = re.compile(r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)", re.ASCII)

CPYTHON_REPO: Final = "python/cpython"
GITHUB_API: Final = "https://api.github.com"
# このメディアタイプで commits の API を呼ぶと、本文がコミットの SHA だけになる
GITHUB_SHA_MEDIA_TYPE: Final = "application/vnd.github.sha"
GITHUB_JSON_MEDIA_TYPE: Final = "application/vnd.github+json"
TAG_PREFIX: Final = "v"
# refs/tags/v3.12.16 (rc やベータのタグは含めない)
# GitHub の応答から来る値なので、PATCH_VERSION と同じく fullmatch と re.ASCII で使う
RELEASE_TAG_REF: Final = re.compile(r"refs/tags/v(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)", re.ASCII)

# matching-refs の API の応答の、ref 1 件のうち使うキー
GIT_REF_KEY: Final = "ref"
USER_AGENT: Final = "claude-plugins-python-vulns"

# GitHub の API に付けるトークンを渡す環境変数
GITHUB_TOKEN_ENV: Final = "GITHUB_TOKEN"

# 調べられなかったときの報告の見出し
FAILURE_TITLE: Final = "CI の Python の脆弱性を調べられなかった"

# 終了コード: 0 は調べ終えた (脆弱性の有無は問わない)、1 は調べられなかった
EXIT_SUCCESS: Final = 0
EXIT_FAILURE: Final = 1


class GitRef(TypedDict):
    """GitHub の matching-refs の API が返す ref 1 件のうち、使うキー"""

    # refs/tags/v3.12.16
    ref: NotRequired[str]


def read_min_python() -> str:
    text = CHECK_SCRIPT.read_text(encoding="utf-8")
    match = MIN_PYTHON_LINE.search(text)
    if match is None:
        raise ValueError(f"{CHECK_SCRIPT} に MIN_PYTHON の行が見つかりません")
    version = match.group("version")
    if PATCH_VERSION.fullmatch(version) is None:
        raise ValueError(f"MIN_PYTHON がパッチ版まで書かれていません: {version!r} (例: 3.12.16)")
    return version


def github_headers(accept: str) -> dict[str, str]:
    headers = {"Accept": accept, "User-Agent": USER_AGENT}
    token = os.environ.get(GITHUB_TOKEN_ENV)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def http_get(url: str, accept: str) -> bytes:
    # S310: 変数の URL を渡すだけで出る。https:// で始まることは、送る前に open_url が確かめる
    request = urllib.request.Request(url, headers=github_headers(accept))  # noqa: S310
    return open_url(request)


def is_git_ref(value: object) -> TypeGuard[GitRef]:
    return isinstance(value, dict) and isinstance(value.get(GIT_REF_KEY, ""), str)


def parse_git_refs(value: object) -> list[GitRef]:
    """matching-refs の応答の形を確かめる。違えば、最新のパッチ版を見落とさないよう ValueError にする"""
    if not isinstance(value, list) or not all(is_git_ref(ref) for ref in value):
        raise ValueError(f"GitHub の matching-refs の応答の形が違います ({CPYTHON_REPO})")
    return value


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
    current = PATCH_VERSION.fullmatch(version)
    if current is None:
        raise ValueError(f"版の形式が読めません: {version!r}")
    major, minor = current.group("major"), current.group("minor")
    url = f"{GITHUB_API}/repos/{CPYTHON_REPO}/git/matching-refs/tags/{TAG_PREFIX}{major}.{minor}."
    refs = parse_git_refs(json.loads(http_get(url, GITHUB_JSON_MEDIA_TYPE)))
    patches = [int(current.group("patch"))]
    for ref in refs:
        match = RELEASE_TAG_REF.fullmatch(ref.get("ref", ""))
        if not match or match.group("major") != major or match.group("minor") != minor:
            continue
        patches.append(int(match.group("patch")))
    return f"{major}.{minor}.{max(patches)}"


def query_osv(commit: str) -> list[OsvVulnerability]:
    return query_osv_api({"commit": commit})


def find_vulnerabilities(version: str) -> dict[str, Vulnerability]:
    return group_by_cve(query_osv(tag_commit_sha(version)))


def fix_status(key: str, latest: dict[str, Vulnerability], *, upgradable: bool) -> str:
    """最新のパッチ版に上げると、その脆弱性が直るかを表の文言で返す"""
    if not upgradable:
        return "最新のパッチ版を使っている"
    if key in latest:
        return "直らない"
    return "直る"


def closing_note(latest_version: str, *, upgradable: bool) -> str:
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

    # latest_patch_version は今の版以上を返すので、違えば新しい
    upgradable = latest_version != version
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

    lines += ["", closing_note(latest_version, upgradable=upgradable)]
    return "\n".join(lines) + "\n"


def main() -> int:
    configure_output()
    try:
        version = read_min_python()
        current = find_vulnerabilities(version)
        latest_version = latest_patch_version(version)
        latest = current if latest_version == version else find_vulnerabilities(latest_version)
    except (OSError, ValueError, urllib.error.URLError) as error:
        # HTTPError と URLError は OSError の派生だが、意図が分かるように並べて書く
        print(f"脆弱性を調べられませんでした: {error}", file=sys.stderr)
        sys.stdout.write(failure_report(FAILURE_TITLE, error))
        return EXIT_FAILURE

    sys.stdout.write(fit_issue_body(render_markdown(version, current, latest_version, latest)))
    write_github_output(len(current))
    return EXIT_SUCCESS


if __name__ == "__main__":
    sys.exit(main())
