"""scripts/_vulns.py (脆弱性を調べるスクリプトが共有する部品) のテスト

OSV は呼ばない。OpenerDirector.open を、作った応答を返すものに差し替える。
応答の形が違うときに、0 件として扱わず ValueError にすること (脆弱性を見落とさないため)、
https でない URL を開かずリダイレクトも追わないこと、別のホストへのリダイレクトでトークンを送らないこと、
読む量に上限があること、OSV の文字列を Issue の本文に安全に書くこと、ロケールが ASCII でも落ちないことを確かめる。
"""

import http.client
import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.request
from http.client import HTTPMessage
from typing import Final
from unittest import mock

from _support import (
    ASCII_LOCALE_ENV,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    NPM_VULNS_SCRIPT,
    SCRIPTS_DIR,
    FakeResponse,
    NetworkFreeTestCase,
    load_script_module,
    run_python_code,
)

# スクリプトが import する _vulns と同じ名前で読み、同じモジュールにする (差し替えがスクリプトの側にも効く)
SHARED_MODULE: Final = "_vulns"
shared = load_script_module(SHARED_MODULE, SCRIPTS_DIR / "_vulns.py")
npm = load_script_module("check_npm_vulns", NPM_VULNS_SCRIPT)

PACKAGE_QUERY: Final = {"package": {"name": "prettier", "ecosystem": "npm"}, "version": "3.10.1"}
VULN: Final = {"id": "GHSA-xxxx-yyyy-zzzz", "aliases": ["CVE-2026-0001"], "summary": "概要"}
GITHUB_OUTPUT_ENV: Final = "GITHUB_OUTPUT"
ZWSP: Final = "\u200b"
# GitHub の Issue の本文の上限 (文字数)。コードの定数を使わず、GitHub の値をそのまま書く
GITHUB_BODY_LIMIT: Final = 65536
REDIRECT_FOUND: Final = 302
# リダイレクトのテストで送る、元の要求
REDIRECT_FROM: Final = "https://api.github.com/repos/a/b"
TOKEN_HEADER: Final = "Authorization"
# 単独の surrogate。JSON の "\\ud800" を読むとできる。UTF-8 では書けない
LONE_SURROGATE: Final = "\ud800"
# configure_output を呼んでから、日本語と単独の surrogate を書くスクリプト。引数は scripts/
CONFIGURED_OUTPUT_SCRIPT: Final = """
import sys

sys.path.insert(0, sys.argv[1])
import _vulns

_vulns.configure_output()
print("日本語 \\ud800")
print("エラー \\ud800", file=sys.stderr)
"""
# configure_output を呼ばずに日本語を書くスクリプト。ロケールが ASCII の環境が作れていれば落ちる (対照)
UNCONFIGURED_OUTPUT_SCRIPT: Final = """
print("日本語")
"""


class ParseOsvResultTest(NetworkFreeTestCase):
    def test_valid(self) -> None:
        cases: tuple[tuple[object, object], ...] = (
            ({}, {"vulns": []}),
            ({"vulns": [VULN]}, {"vulns": [VULN]}),
            ({"vulns": [{}], "next_page_token": "t"}, {"vulns": [{}], "next_page_token": "t"}),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(shared.parse_osv_result(value), expected)

    def test_invalid(self) -> None:
        """形の違う応答は、0 件として通さずに ValueError にする"""
        cases: tuple[object, ...] = (
            [],
            None,
            "vulns",
            {"vulns": {}},
            {"vulns": None},
            {"vulns": ["GHSA-1"]},
            {"vulns": [{"id": 1}]},
            {"vulns": [{"summary": ["a"]}]},
            {"vulns": [{"details": None}]},
            {"vulns": [{"aliases": "CVE-2026-0001"}]},
            {"vulns": [{"aliases": [1]}]},
            {"vulns": [], "next_page_token": 2},
        )
        for value in cases:
            with self.subTest(value=value), self.assertRaises(ValueError):
                shared.parse_osv_result(value)


class QueryOsvTest(NetworkFreeTestCase):
    def test_package_pages(self) -> None:
        """パッケージと版の問い合わせでも、続きのページを読む"""
        pages = [
            FakeResponse({"vulns": [VULN], "next_page_token": "page-2"}),
            FakeResponse({"vulns": [{"id": "GHSA-2"}]}),
        ]
        fake = mock.Mock(side_effect=pages)
        with mock.patch.object(urllib.request.OpenerDirector, "open", fake):
            self.assertEqual(shared.query_osv(PACKAGE_QUERY), [VULN, {"id": "GHSA-2"}])
        queries = [json.loads(call.args[0].data) for call in fake.call_args_list]
        self.assertEqual(queries, [PACKAGE_QUERY, {**PACKAGE_QUERY, "page_token": "page-2"}])
        self.assertEqual(fake.call_args.args[0].full_url, shared.OSV_QUERY_URL)

    def test_too_many_pages(self) -> None:
        """next_page_token が終わらない応答でも、上限で止める"""
        endless = mock.Mock(side_effect=lambda *args, **kwargs: FakeResponse({"next_page_token": "again"}))
        with (
            mock.patch.object(urllib.request.OpenerDirector, "open", endless),
            self.assertRaisesRegex(ValueError, "ページ"),
        ):
            shared.query_osv(PACKAGE_QUERY)
        self.assertEqual(endless.call_count, shared.MAX_OSV_PAGES)

    def test_invalid_response(self) -> None:
        with (
            mock.patch.object(urllib.request.OpenerDirector, "open", mock.Mock(return_value=FakeResponse([]))),
            self.assertRaises(ValueError),
        ):
            shared.query_osv(PACKAGE_QUERY)


class TextTest(NetworkFreeTestCase):
    def test_first_line(self) -> None:
        cases = (("\n  \n  a  \nb", "a"), ("", ""), ("\n\n", ""))
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(shared.first_line(text), expected)

    def test_table_cell(self) -> None:
        """改行や | で Markdown の表が崩れず、HTML、リンク、通知、参照として読まれないようにする"""
        cases = (
            ("a | b", "a \\| b"),
            ("1 行目\n2 行目", "1 行目 2 行目"),
            ("末尾の空白  ", "末尾の空白"),
            ("", ""),
            ("<!-- 残りを隠す", "&lt;!-- 残りを隠す"),
            ("<img src=x> & <b>", "&lt;img src=x&gt; &amp; &lt;b&gt;"),
            ("[click](https://example.com)", "\\[click\\](https://example.com)"),
            ("![img](https://example.com/a.png)", "!\\[img\\](https://example.com/a.png)"),
            ("cc @octocat and @org/team", f"cc @{ZWSP}octocat and @{ZWSP}org/team"),
            ("fixes #12 and owner/repo#3", f"fixes #{ZWSP}12 and owner/repo#{ZWSP}3"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(shared.table_cell(text), expected)

    def test_table_cell_length(self) -> None:
        """長い概要は、印を含めて上限の文字数に切り詰める。エスケープは切り詰めた後なので、途中で切れない"""
        limit = shared.MAX_SUMMARY_CHARS
        cases = (
            ("a" * limit, "a" * limit),
            ("a" * (limit + 1), "a" * (limit - 1) + "…"),
            ("あ" * (limit * 10), "あ" * (limit - 1) + "…"),
            ("&" * (limit + 1), "&amp;" * (limit - 1) + "…"),
        )
        for text, expected in cases:
            with self.subTest(length=len(text), first=text[0]):
                self.assertEqual(shared.table_cell(text), expected)

    def test_osv_link(self) -> None:
        """ID はリンクの文字と URL の両方で、Markdown を崩さないようにする"""
        cases = (
            ("CVE-2026-0001", "[CVE-2026-0001](https://osv.dev/vulnerability/CVE-2026-0001)"),
            (
                "x](https://evil) @a",
                f"[x\\](https://evil) @{ZWSP}a](https://osv.dev/vulnerability/x%5D%28https%3A%2F%2Fevil%29%20%40a)",
            ),
        )
        for key, expected in cases:
            with self.subTest(key=key):
                self.assertEqual(shared.osv_link(shared.Vulnerability(key=key, summary="")), expected)

    def test_alias_lines(self) -> None:
        grouped = shared.group_by_cve([VULN, {"id": "GHSA-solo"}, {"id": "GHSA-@x", "aliases": ["<b>"]}])
        self.assertEqual(
            shared.alias_lines(grouped),
            ["- CVE-2026-0001: GHSA-xxxx-yyyy-zzzz", f"- GHSA-@{ZWSP}x: &lt;b&gt;", "- GHSA-solo: なし"],
        )

    def test_ids_on_one_line(self) -> None:
        """ID の改行や空白の並びは 1 つの空白にまとめ、箇条書きやリンクの行を崩さない"""
        grouped = shared.group_by_cve([{"id": "GHSA-a\n- 偽の行", "aliases": ["CVE-2026-0009", "PSF-\r\n\t 1  "]}])
        self.assertEqual(shared.alias_lines(grouped), ["- CVE-2026-0009: GHSA-a - 偽の行, PSF- 1"])
        link = shared.osv_link(shared.Vulnerability(key="GHSA-a\n\n| x |", summary=""))
        self.assertEqual(link, "[GHSA-a \\| x \\|](https://osv.dev/vulnerability/GHSA-a%0A%0A%7C%20x%20%7C)")
        for line in (*shared.alias_lines(grouped), link):
            with self.subTest(line=line):
                self.assertNotIn("\n", line)
                self.assertNotIn("\r", line)


class FailureReportTest(NetworkFreeTestCase):
    def test_reasons(self) -> None:
        """理由は行ごとにエスケープした箇条書きにし、見出しを付ける"""
        error = ValueError("x.sh:3: 読めない注釈です: '<!-- @team #1'\n  注釈の末尾は depName=<名前>\n\n")
        report = shared.failure_report("調べられなかった", error)
        self.assertTrue(report.startswith("## 調べられなかった\n"), report)
        self.assertIn(f"- x.sh:3: 読めない注釈です: '&lt;!-- @{ZWSP}team #{ZWSP}1'\n", report)
        self.assertIn("- 注釈の末尾は depName=&lt;名前&gt;\n", report)
        self.assertTrue(report.endswith("&gt;\n"), report)

    def test_empty_reason(self) -> None:
        """文言が空の例外は、型の名前を添えて、何が起きたかが分かるようにする"""
        cases = (
            (ValueError(""), f"- ValueError: {shared.NO_REASON}\n"),
            (http.client.RemoteDisconnected(""), f"- RemoteDisconnected: {shared.NO_REASON}\n"),
            (ValueError(" \n\n"), f"- ValueError: {shared.NO_REASON}\n"),
        )
        for error, expected in cases:
            with self.subTest(error=error):
                self.assertTrue(shared.failure_report("t", error).endswith(f"理由:\n\n{expected}"))

    def test_long_reason(self) -> None:
        """理由が長くても、Issue の本文の上限に収める"""
        report = shared.failure_report("t", ValueError("あ\n" * GITHUB_BODY_LIMIT))
        self.assertLessEqual(len(report.encode()), GITHUB_BODY_LIMIT)
        self.assertTrue(report.endswith(shared.TRUNCATED_NOTE))


class FailureLogLineTest(NetworkFreeTestCase):
    def test_escape(self) -> None:
        """理由の制御文字 (ESC、BEL) と改行はエスケープし、1 行で書く"""
        line = shared.failure_log_line(ValueError("a\x1b[31mb\nc\rd\x07"))
        self.assertEqual(line, "脆弱性を調べられませんでした: ValueError: 'a\\x1b[31mb\\nc\\rd\\x07'")
        for control in ("\x1b", "\n", "\r", "\x07"):
            self.assertNotIn(control, line)

    def test_japanese_and_surrogate(self) -> None:
        """日本語はそのまま書き、UTF-8 で書けない単独の surrogate はエスケープする"""
        line = shared.failure_log_line(OSError(f"読めない {LONE_SURROGATE}"))
        self.assertEqual(line, "脆弱性を調べられませんでした: OSError: '読めない \\ud800'")
        line.encode("utf-8")

    def test_empty_reason(self) -> None:
        """文言が空でも、例外の型の名前で何が起きたかが分かる"""
        line = shared.failure_log_line(http.client.RemoteDisconnected(""))
        self.assertEqual(line, "脆弱性を調べられませんでした: RemoteDisconnected: ''")

    def test_long_reason(self) -> None:
        """長い理由は切り詰めてから書く"""
        line = shared.failure_log_line(ValueError("あ" * 100_000))
        expected = "あ" * (shared.MAX_LOG_REASON_CHARS - 1) + shared.ELLIPSIS
        self.assertEqual(line, f"脆弱性を調べられませんでした: ValueError: {expected!r}")


class FetchErrorsTest(NetworkFreeTestCase):
    def test_fetch_errors(self) -> None:
        """応答が途中で切れた・状態の行が読めない (OSError の派生でない) も、調べられなかったとして捕まえる"""
        errors = (
            http.client.IncompleteRead(b"x", 1),
            http.client.BadStatusLine("x"),
            urllib.error.URLError("x"),
            json.JSONDecodeError("x", "", 0),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                self.assertIsInstance(error, shared.FETCH_ERRORS)


class FitIssueBodyTest(NetworkFreeTestCase):
    def test_short(self) -> None:
        """上限に収まる本文は、そのまま返す"""
        text = "あ" * (GITHUB_BODY_LIMIT // 3)
        self.assertEqual(shared.fit_issue_body(text), text)
        self.assertEqual(shared.fit_issue_body(""), "")

    def test_long(self) -> None:
        """上限を超えたら、行の単位で後ろを省き、省いたことを書く。日本語は UTF-8 のバイト数で数える"""
        line = "| 行 | " + "あ" * 50 + " |\n"
        text = line * 2000
        fitted = shared.fit_issue_body(text)
        self.assertLessEqual(len(fitted.encode()), GITHUB_BODY_LIMIT)
        self.assertTrue(fitted.endswith(shared.TRUNCATED_NOTE))
        body = fitted.removesuffix(shared.TRUNCATED_NOTE)
        # 行の途中では切らない
        self.assertEqual(body, line * (len(body) // len(line)))
        self.assertGreater(len(body), 0)

    def test_limit(self) -> None:
        """上限ちょうどは省かず、1 バイト超えたら省く"""
        text = "a\n" * 500
        size = len(text.encode())
        self.assertEqual(shared.fit_issue_body(text, limit=size), text)
        fitted = shared.fit_issue_body(text, limit=size - 1)
        self.assertLessEqual(len(fitted.encode()), size - 1)
        self.assertTrue(fitted.endswith(shared.TRUNCATED_NOTE))

    def test_lone_surrogate(self) -> None:
        """UTF-8 で書けない文字があっても落ちず、標準出力に書く形 (\\ud800) の大きさで数える"""
        text = f"a{LONE_SURROGATE}\n" * 1000
        written = len(text.encode("utf-8", "backslashreplace"))
        self.assertEqual(shared.fit_issue_body(text, limit=written), text)
        fitted = shared.fit_issue_body(text, limit=written - 1)
        self.assertLessEqual(len(fitted.encode("utf-8", "backslashreplace")), written - 1)

    def test_one_long_line(self) -> None:
        """1 行だけで上限を超えても、上限に収める"""
        fitted = shared.fit_issue_body("a" * (GITHUB_BODY_LIMIT * 2))
        self.assertEqual(fitted, shared.TRUNCATED_NOTE)


class OpenUrlTest(NetworkFreeTestCase):
    def test_not_https(self) -> None:
        """https:// でない URL (file: など) は、送る前に止める"""
        for url in ("file:///etc/passwd", "http://registry.npmjs.org/prettier"):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "https://"):
                shared.fetch_json(url)

    def test_response_url(self) -> None:
        """応答の URL (リダイレクトの後) が https でなければ、本文を使わない"""
        cases = (("https://registry.npmjs.org/x", True), ("http://registry.npmjs.org/x", False))
        for url, allowed in cases:
            fake = mock.Mock(return_value=FakeResponse({"version": "1.0.0"}, url=url))
            with self.subTest(url=url), mock.patch.object(urllib.request.OpenerDirector, "open", fake):
                if allowed:
                    self.assertEqual(shared.fetch_json("https://registry.npmjs.org/x"), {"version": "1.0.0"})
                    continue
                with self.assertRaisesRegex(ValueError, "https://"):
                    shared.fetch_json("https://registry.npmjs.org/x")

    def followed_request(self, location: str) -> urllib.request.Request:
        """https の要求に、location へのリダイレクトが返ったとき、リダイレクトの handler が追う先の要求を返す

        元の要求にはトークン (Authorization) を付ける。追う先を開く (parent.open) ところは、通信しないよう差し替える。
        """
        handler = shared.HttpsOnlyRedirectHandler()
        handler.parent = mock.Mock()
        handler.parent.open.side_effect = lambda request, timeout=None: request
        headers = HTTPMessage()
        headers["location"] = location
        request = urllib.request.Request(REDIRECT_FROM, headers={TOKEN_HEADER: "Bearer secret"})
        # OpenerDirector.open が要求に付ける値。追う先を開くときに使われる
        request.timeout = shared.HTTP_TIMEOUT_SECONDS
        followed: object = handler.http_error_302(request, io.BytesIO(b""), REDIRECT_FOUND, "Found", headers)
        if not isinstance(followed, urllib.request.Request):
            self.fail(f"リダイレクトを追いませんでした: {followed!r}")
        return followed

    def redirect(self, location: str) -> str:
        """リダイレクトの handler が追う先の URL を返す"""
        return self.followed_request(location).full_url

    def test_redirect_to_http(self) -> None:
        """http へのリダイレクトは、追う前に止める (トークンを http で送らない)"""
        for location in ("http://example.com/x", "ftp://example.com/x", "HTTP://api.github.com/x"):
            with self.subTest(location=location):
                with self.assertRaisesRegex(urllib.error.HTTPError, "リダイレクト") as caught:
                    self.redirect(location)
                # HTTPError は応答 (fp) を持つ。閉じないと、捨てるときに ResourceWarning が出る (3.14 以降)
                caught.exception.close()

    def test_redirect_to_https(self) -> None:
        """https へのリダイレクトと、相対の URL (元が https) は追う"""
        cases = (
            ("https://api.github.com/repositories/1", "https://api.github.com/repositories/1"),
            ("/repositories/1", "https://api.github.com/repositories/1"),
        )
        for location, expected in cases:
            with self.subTest(location=location):
                self.assertEqual(self.redirect(location), expected)

    def test_redirect_authorization(self) -> None:
        """同じホスト (大文字と小文字は区別しない) へはトークンを付けたまま、別のホストやポートへは外して追う"""
        cases = (
            ("https://api.github.com/repositories/1", True),
            ("/repositories/1", True),
            ("https://API.GitHub.com/repositories/1", True),
            ("https://codeload.github.com/a/b", False),
            ("https://api.github.com:8443/repositories/1", False),
            ("https://api.github.com.evil.example/x", False),
            ("https://evil.example/@api.github.com/x", False),
        )
        for location, kept in cases:
            with self.subTest(location=location):
                self.assertEqual(self.followed_request(location).has_header(TOKEN_HEADER), kept)

    def test_read_limit(self) -> None:
        """本文は上限まで読む。上限を超えたら、途中までの本文を使わずに ValueError にする"""
        limit = 16
        url = "https://registry.npmjs.org/x"
        cases = ((b"x" * limit, True), (b"x" * (limit + 1), False), (b"x" * (limit * 100), False))
        for body, allowed in cases:
            fake = mock.Mock(return_value=FakeResponse(body, url=url))
            with (
                self.subTest(size=len(body)),
                mock.patch.object(shared, "MAX_RESPONSE_BYTES", limit),
                mock.patch.object(urllib.request.OpenerDirector, "open", fake),
            ):
                if allowed:
                    self.assertEqual(shared.open_url(urllib.request.Request(url)), body)
                    continue
                with self.assertRaisesRegex(ValueError, "バイトを超えました"):
                    shared.open_url(urllib.request.Request(url))

    def test_opener_uses_handler(self) -> None:
        """open_url は、https 以外へのリダイレクトを止める handler を入れた opener で送る"""
        opened: list[urllib.request.OpenerDirector] = []

        def record(self: urllib.request.OpenerDirector, request: object, timeout: object = None) -> FakeResponse:
            opened.append(self)
            return FakeResponse({})

        with mock.patch.object(urllib.request.OpenerDirector, "open", record):
            shared.fetch_json("https://registry.npmjs.org/x")
        [opener] = opened
        # handlers は OpenerDirector の型 (typeshed) に書かれていない属性なので、getattr で読む
        handlers = [type(handler) for handler in getattr(opener, "handlers", [])]
        self.assertIn(shared.HttpsOnlyRedirectHandler, handlers)
        self.assertNotIn(urllib.request.HTTPRedirectHandler, handlers)


class SharedModuleTest(NetworkFreeTestCase):
    def test_same_module_as_scripts(self) -> None:
        """テストの部品は、スクリプトが import する _vulns と同じもので、差し替えがスクリプトの側にも効く"""
        self.assertIs(shared, sys.modules[SHARED_MODULE])
        fake = mock.Mock(return_value=b'{"version": "1.0.0"}')
        with mock.patch.object(shared, "open_url", fake):
            self.assertEqual(npm.registry_version("prettier", "1.0.0"), "1.0.0")
        fake.assert_called_once()


class ConfigureOutputTest(NetworkFreeTestCase):
    def test_ascii_locale(self) -> None:
        """ロケールが ASCII でも、日本語を UTF-8 で書き、UTF-8 で書けない文字でも落ちない"""
        run = run_python_code(CONFIGURED_OUTPUT_SCRIPT, [str(SCRIPTS_DIR)], env=ASCII_LOCALE_ENV)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertEqual(run.stdout, "日本語 \\ud800\n")
        self.assertEqual(run.stderr, "エラー \\ud800\n")

    def test_ascii_locale_without_configure(self) -> None:
        """対照: configure_output を呼ばなければ、同じ環境で日本語を書けずに落ちる (環境が ASCII になっている)"""
        run = run_python_code(UNCONFIGURED_OUTPUT_SCRIPT, [], env=ASCII_LOCALE_ENV)
        self.assertEqual(run.returncode, EXIT_FAILURE, run.stderr)
        self.assertIn("UnicodeEncodeError", run.stderr)


class GithubOutputTest(NetworkFreeTestCase):
    def test_append(self) -> None:
        output = self.make_project() / "output"
        output.write_text("before=1\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {GITHUB_OUTPUT_ENV: str(output)}):
            shared.write_github_output(3)
        self.assertEqual(output.read_text(encoding="utf-8"), "before=1\nvuln_count=3\n")


if __name__ == "__main__":
    unittest.main()
