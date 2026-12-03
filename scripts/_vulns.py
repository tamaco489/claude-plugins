"""CI の道具の脆弱性を調べるスクリプトが共有する部品。直接は実行しない

scripts/check-python-vulns.py (CI の Python) と scripts/check-npm-vulns.py (CI の npm の道具) から import する。
スクリプトを直接実行すると、Python がスクリプトのディレクトリ (scripts/) を sys.path に足すので、
そのまま import できる。

持っているもの:
  - https だけを開く通信 (open_url)。https でない URL は開かず、https でない URL へのリダイレクトも追わない
    別のホストへのリダイレクトは、Authorization (GitHub のトークン) を外して追う。本文は MAX_RESPONSE_BYTES まで読み、
    超えたら ValueError
  - OSV の query の API への問い合わせ (続きのページも読む)。応答の形を確かめ、違えば ValueError
  - npm の registry の API からの JSON の取得
  - OSV の結果を CVE でまとめる処理と、Markdown の表に書くための小さな部品
  - Issue の本文を GitHub の上限に収める処理
  - GitHub Actions の出力 (GITHUB_OUTPUT) への件数の書き込み
  - 標準出力と標準エラーを、ロケールに頼らず UTF-8 で書けるようにする処理 (configure_output)
  - 調べられなかったとして扱う例外の一覧 (FETCH_ERRORS)
  - 調べられなかったときの、Issue の本文にする報告 (failure_report) と、標準エラーに書く 1 行 (failure_log_line)
    標準エラーに書く 1 行は、外から来た値 (URL、版、応答) を含みうるので、切り詰めてから repr で書く。
    制御文字 (ESC など) を Actions のログにそのまま出さないため

OSV から来た文字列 (概要、ID) は、Issue の本文 (GitHub の Markdown) に入る。markdown_text で、次のようにして書く:
  - HTML (< > &) はエスケープする。<!-- で本文の残りが隠れる、タグで見た目が崩れる、などを防ぐ
  - [ ] はエスケープし、リンクや画像の記法にしない。URL がそのまま書いてあれば、GitHub が自動でリンクにする
  - | はエスケープし、表を崩さない
  - @ と # の後にゼロ幅スペースを入れる。@名前 で人やチームに通知が飛ぶ、#番号 でこのリポジトリの Issue に
    参照が付く、のを防ぐ
  - 概要と ID は、改行や空白の並びを 1 つの空白にまとめる (single_line)。表の行や箇条書きを崩さない
  - 概要は MAX_SUMMARY_CHARS 文字で切り詰める
"""

import html
import http.client
import io
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.client import HTTPMessage
from pathlib import Path
from typing import IO, Final, NotRequired, TypedDict, TypeGuard

OSV_QUERY_URL: Final = "https://api.osv.dev/v1/query"
OSV_VULN_PAGE: Final = "https://osv.dev/vulnerability/"
CVE_PREFIX: Final = "CVE-"
# OSV の query の API の応答のキー (形を確かめる前の辞書から読むため、名前を付ける)
OSV_VULNS_KEY: Final = "vulns"
OSV_NEXT_PAGE_KEY: Final = "next_page_token"
# 続きのページを読む上限。応答が壊れて next_page_token が続いても、止まるようにする
MAX_OSV_PAGES: Final = 100

HTTP_TIMEOUT_SECONDS: Final = 30
# 開いてよい URL の始まり。file: などを開かないよう、送る前に確かめる
HTTPS_PREFIX: Final = "https://"
USER_AGENT: Final = "claude-plugins-vulns"
# 応答の本文を読む量の上限 (バイト)。応答が壊れて際限なく続いても、メモリを使い切らないようにする
# OSV は結果をページに分けて返すので、1 回の応答はこれよりずっと小さい
MAX_RESPONSE_BYTES: Final = 32 * 1024 * 1024
# 別のホストへリダイレクトするときに外す、要求のヘッダー (urllib はヘッダーの名前を capitalize して持つ)
AUTHORIZATION_HEADER: Final = "Authorization"
JSON_CONTENT_TYPE: Final = "application/json"

# GitHub Actions の出力のファイルを渡す環境変数と、件数を書くキー
GITHUB_OUTPUT_ENV: Final = "GITHUB_OUTPUT"
OUTPUT_KEY: Final = "vuln_count"

# OSV の概要を Issue に書くときの長さの上限 (文字数)。長い概要で表が読みにくくなるのと、本文が上限を超えるのを防ぐ
MAX_SUMMARY_CHARS: Final = 200
# 切り詰めたことを示す印
ELLIPSIS: Final = "…"
# @ や # の後に入れて、GitHub に通知や参照として読ませない文字
ZERO_WIDTH_SPACE: Final = "\u200b"
# HTML のエスケープの後に、Markdown の記法として読まれないよう置き換える文字。順に置き換える
# | は表の列の区切り、[ ] はリンクと画像、@ は人やチームへの通知、# は Issue と PR への参照
MARKDOWN_REPLACEMENTS: Final = (
    ("|", "\\|"),
    ("[", "\\["),
    ("]", "\\]"),
    ("@", f"@{ZERO_WIDTH_SPACE}"),
    ("#", f"#{ZERO_WIDTH_SPACE}"),
)
# リンクの URL に入れる ID のうち、エスケープしない文字 (無し。/ も %2F にする)
URL_SAFE_CHARS: Final = ""

# GitHub の Issue の本文とコメントの長さの上限。GitHub は文字数で数えるが、
# 数え方 (UTF-16 か、コードポイントか) が書かれていないので、それより必ず大きくなる UTF-8 のバイト数で収める
GITHUB_BODY_LIMIT: Final = 65536
BODY_ENCODING: Final = "utf-8"
# UTF-8 で書けない文字 (OSV の JSON の単独の surrogate) を、\ud800 の形で書く。
# 本文の大きさを数えるときも、標準出力に書くときも、同じ扱いにして、数えた大きさと書いた大きさをそろえる
BODY_ERRORS: Final = "backslashreplace"
# 上限に収めるために後ろを省いたとき、本文の最後に書く文言
TRUNCATED_NOTE: Final = (
    "\n(本文が GitHub の上限を超えるため、ここから後を省いた。全体は、手元でスクリプトを流して確かめる)\n"
)

# 調べられなかったときの報告 (failure_report) の文言
FAILURE_NOTE: Final = "脆弱性を調べられなかった。この週の結果は出ていない。理由を直すか、次の週の実行を待つ。"
# 例外の文言が空のときに、理由の代わりに書く文言
NO_REASON: Final = "(理由の文言が無い)"
# 調べられなかったときに、標準エラーに書く行の始まり
FAILURE_LOG_PREFIX: Final = "脆弱性を調べられませんでした"
# 標準エラーに書く理由の長さの上限 (repr でエスケープする前の文字数)。長い応答の文言でログを埋めないため
MAX_LOG_REASON_CHARS: Final = 500

# 調べられなかったとして扱う例外。main が捕まえ、failure_report で知らせる
#   - OSError: ファイルの読み書きと通信の失敗。urllib.error.URLError と HTTPError も、この派生
#   - ValueError: 応答や設定の形の違い。json.JSONDecodeError と UnicodeDecodeError も、この派生
#   - http.client.HTTPException: 応答が途中で切れた (IncompleteRead)、状態の行が読めない (BadStatusLine) など。
#     OSError の派生ではないので、別に書く
FETCH_ERRORS: Final = (OSError, ValueError, http.client.HTTPException)


class OsvPackage(TypedDict):
    """OSV に送る、パッケージの名前とエコシステム (npm など)"""

    name: str
    ecosystem: str


class OsvQuery(TypedDict):
    """OSV の query の API に送る問い合わせ。commit か、package と version のどちらかで問い合わせる"""

    # 調べるコミットの SHA (CI の Python)
    commit: NotRequired[str]
    # 調べるパッケージと版 (npm の道具)
    package: NotRequired[OsvPackage]
    version: NotRequired[str]
    # 前の応答の next_page_token。2 ページ目以降だけ付ける
    page_token: NotRequired[str]


class OsvVulnerability(TypedDict):
    """OSV の API が返す脆弱性 1 件のうち、使うキー"""

    id: NotRequired[str]
    # 同じ脆弱性の別の ID (CVE-、PSF-、GHSA- など)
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


# OSV の脆弱性のうち、文字列であるべきキー
OSV_TEXT_KEYS: Final = ("id", "summary", "details")
OSV_ALIASES_KEY: Final = "aliases"


def host_of(url: str) -> tuple[str | None, int | None]:
    """URL のホスト名 (小文字) とポートを返す。リダイレクトでホストが変わるかを比べるため"""
    parts = urllib.parse.urlsplit(url)
    return parts.hostname, parts.port


class HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """https:// でない URL へのリダイレクトを追わない。別のホストへは、Authorization を外して追う

    urllib の既定は http へのリダイレクトにも従い、要求のヘッダー (GitHub のトークンを含む) も付けて送る。
    応答を受け取ってから URL を確かめるのでは、送ったあとになるため、追う前に止める。
    別のホストへのリダイレクトは、トークンをそのホストに渡さないよう、Authorization を外す。
    止めずに外すのは、トークンが無くても読める先 (公開の API) へのリダイレクトなら、そのまま続けられるため。
    """

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        # newurl は、相対の URL を元の URL で補ったもの (http_error_302 が urljoin してから呼ぶ)
        if not newurl.startswith(HTTPS_PREFIX):
            raise urllib.error.HTTPError(
                newurl, code, f"https:// でない URL へのリダイレクトは追いません: {newurl!r}", headers, fp
            )
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        if host_of(newurl) == host_of(req.full_url):
            return redirected
        redirected.remove_header(AUTHORIZATION_HEADER)
        return redirected


def open_url(request: urllib.request.Request) -> bytes:
    """要求を送って本文を返す

    https:// で始まらない URL は開かず、https:// でない URL へのリダイレクトも追わない。
    別のホストへのリダイレクトでは Authorization を外す。本文が MAX_RESPONSE_BYTES を超えたら ValueError にする。
    """
    if not request.full_url.startswith(HTTPS_PREFIX):
        raise ValueError(f"https:// で始まらない URL は開きません: {request.full_url!r}")
    opener = urllib.request.build_opener(HttpsOnlyRedirectHandler)
    with opener.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        # リダイレクトの後の URL も確かめる。ほかの handler が URL を変えても、https 以外の応答を使わない
        final_url: str = response.geturl()
        if not final_url.startswith(HTTPS_PREFIX):
            raise ValueError(f"https:// でない URL から応答が返りました: {final_url!r}")
        # 上限を 1 バイト超えて読み、超えたかを確かめる (上限ちょうどの本文を、超えたと取り違えない)
        body: bytes = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError(f"応答の本文が {MAX_RESPONSE_BYTES} バイトを超えました: {final_url!r}")
        return body


def fetch_json(url: str) -> object:
    """GET で JSON を取ってくる。形は呼び出し側が確かめる"""
    headers = {"Accept": JSON_CONTENT_TYPE, "User-Agent": USER_AGENT}
    # S310: 変数の URL を渡すだけで出る。https:// で始まることは、送る前に open_url が確かめる
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    result: object = json.loads(open_url(request))
    return result


def is_osv_vulnerability(value: object) -> TypeGuard[OsvVulnerability]:
    if not isinstance(value, dict):
        return False
    if any(not isinstance(value.get(key, ""), str) for key in OSV_TEXT_KEYS):
        return False
    aliases = value.get(OSV_ALIASES_KEY, [])
    return isinstance(aliases, list) and all(isinstance(alias, str) for alias in aliases)


def parse_osv_result(value: object) -> OsvQueryResult:
    """OSV の応答の形を確かめる。違えば、脆弱性を見落とさないよう、調べられなかったとして ValueError にする"""
    if not isinstance(value, dict):
        raise ValueError(f"OSV の応答が辞書ではありません: {type(value).__name__}")
    vulns = value.get(OSV_VULNS_KEY, [])
    if not isinstance(vulns, list) or not all(is_osv_vulnerability(vuln) for vuln in vulns):
        raise ValueError(f"OSV の応答の {OSV_VULNS_KEY} の形が違います")
    # 型の付いた辞書 (TypedDict) のキーは mypy が確かめるので、文字列のまま書く
    result: OsvQueryResult = {"vulns": vulns}
    token = value.get(OSV_NEXT_PAGE_KEY)
    if token is None:
        return result
    if not isinstance(token, str):
        raise ValueError(f"OSV の応答の {OSV_NEXT_PAGE_KEY} が文字列ではありません")
    result["next_page_token"] = token
    return result


def query_osv(query: OsvQuery) -> list[OsvVulnerability]:
    """OSV に問い合わせ、続きのページも読んで、脆弱性をすべて返す"""
    vulns: list[OsvVulnerability] = []
    page_token: str | None = None
    for _ in range(MAX_OSV_PAGES):
        payload: OsvQuery = {**query}
        if page_token:
            payload["page_token"] = page_token
        request = urllib.request.Request(
            OSV_QUERY_URL,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": JSON_CONTENT_TYPE, "User-Agent": USER_AGENT},
            method="POST",
        )
        result = parse_osv_result(json.loads(open_url(request)))
        vulns.extend(result.get("vulns", []))
        page_token = result.get("next_page_token")
        if not page_token:
            return vulns
    raise ValueError(f"OSV の応答のページが {MAX_OSV_PAGES} を超えました")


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


def markdown_text(text: str) -> str:
    """外から来た文字列を、Markdown の地の文として書ける形にする (モジュールの docstring)"""
    escaped = html.escape(text, quote=False)
    for target, replacement in MARKDOWN_REPLACEMENTS:
        escaped = escaped.replace(target, replacement)
    return escaped


def truncate(text: str, limit: int) -> str:
    """limit 文字を超えたら、印を含めて limit 文字に切り詰める

    Python の文字列はコードポイントで数えるので、文字の途中では切れない。
    """
    if len(text) <= limit:
        return text
    return text[: limit - len(ELLIPSIS)] + ELLIPSIS


def single_line(text: str) -> str:
    """改行と空白の並びを 1 つの空白にまとめ、前後の空白を外す。表の行や箇条書きの行が切れないようにする"""
    return " ".join(text.split())


def id_text(vuln_id: str) -> str:
    """OSV の ID を、Markdown の 1 行の中に書ける形にする"""
    return markdown_text(single_line(vuln_id))


def osv_link(vuln: Vulnerability) -> str:
    # URL はエスケープで改行も %0A になり行が切れないので、ID をそのまま入れる (OSV の ID と同じものを指すため)
    url = f"{OSV_VULN_PAGE}{urllib.parse.quote(vuln.key, safe=URL_SAFE_CHARS)}"
    return f"[{id_text(vuln.key)}]({url})"


def table_cell(text: str) -> str:
    """概要を Markdown の表のセルに入れる文字列にする

    改行があると表の行が切れるので、空白の並びを 1 つの空白にまとめる。
    エスケープで印が増える前に切り詰め、エスケープの途中 (&amp; など) で切らないようにする。
    """
    return markdown_text(truncate(single_line(text), MAX_SUMMARY_CHARS))


def alias_lines(vulns: dict[str, Vulnerability]) -> list[str]:
    """脆弱性ごとの別名 (同じ脆弱性の別の ID) を、Markdown の箇条書きの行にする"""
    lines: list[str] = []
    for key in sorted(vulns):
        others = sorted(vulns[key].ids - {key})
        names = ", ".join(map(id_text, others)) if others else "なし"
        lines.append(f"- {id_text(key)}: {names}")
    return lines


def failure_report(title: str, error: Exception) -> str:
    """調べられなかったことを、Issue の本文にする Markdown で返す

    workflow が、この本文で Issue を作る・コメントする。
    理由は外から来た値 (URL、版) を含むので、行ごとにエスケープする。
    文言が空の例外 (RemoteDisconnected("") など) は、何が起きたかが分かるよう、例外の型の名前を添える。
    型の名前はコードから来るので、エスケープしない。
    """
    reasons = [markdown_text(line) for line in map(single_line, str(error).splitlines()) if line]
    no_reason = f"{type(error).__name__}: {NO_REASON}"
    lines = [
        f"## {title}",
        "",
        FAILURE_NOTE,
        "",
        "理由:",
        "",
        *(f"- {reason}" for reason in reasons or [no_reason]),
    ]
    return fit_issue_body("\n".join(lines) + "\n")


def failure_log_line(error: Exception) -> str:
    """調べられなかったことを、標準エラーに書く 1 行にする

    理由は外から来た値を含みうるので、MAX_LOG_REASON_CHARS 文字に切り詰めてから repr で書く。
    repr は制御文字と改行をエスケープするので、端末やログの表示を崩さない。
    例外の型の名前はコードから来るので、そのまま書く (文言が空でも、何が起きたかが分かるように)。
    """
    reason = truncate(str(error), MAX_LOG_REASON_CHARS)
    return f"{FAILURE_LOG_PREFIX}: {type(error).__name__}: {reason!r}"


def encoded_size(text: str) -> int:
    return len(text.encode(BODY_ENCODING, BODY_ERRORS))


def fit_issue_body(text: str, limit: int = GITHUB_BODY_LIMIT) -> str:
    """Issue の本文を limit バイトに収める。超えたら行の単位で後ろを省き、省いたことを書き足す

    行の途中で切ると、表やリンクが崩れるため、行の単位で切る。
    """
    if encoded_size(text) <= limit:
        return text
    budget = limit - encoded_size(TRUNCATED_NOTE)
    kept: list[str] = []
    used = 0
    for line in text.splitlines(keepends=True):
        size = encoded_size(line)
        if used + size > budget:
            break
        kept.append(line)
        used += size
    return "".join(kept) + TRUNCATED_NOTE


def write_github_output(count: int) -> None:
    output = os.environ.get(GITHUB_OUTPUT_ENV)
    # GitHub Actions の外では書かない
    if not output:
        return
    with Path(output).open("a", encoding="utf-8") as file:
        file.write(f"{OUTPUT_KEY}={count}\n")


def configure_output() -> None:
    """標準出力と標準エラーを、ロケールに頼らず UTF-8 で書けるようにする

    ロケールが ASCII の環境では、日本語の報告を書くところで落ちるため。
    書けない文字 (OSV の JSON の単独の surrogate) は、落ちずに \\ud800 の形で書く (BODY_ERRORS)。
    """
    for stream in (sys.stdout, sys.stderr):
        # テストが io.StringIO に差し替えたときなど、reconfigure を持たないものは、そのまま使う
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding=BODY_ENCODING, errors=BODY_ERRORS)
