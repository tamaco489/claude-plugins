"""scripts/check-python-vulns.py のうち、ネットワークを使わない部分のテスト

OSV と GitHub は呼ばない。応答の代わりに作ったデータを渡し、
CVE で重複をまとめる、直るかの判定、Markdown の組み立て、版の読み取り、全体の流れ (main) を確かめる。
外への通信を関数ごと差し替えるため、ここだけはモジュールを読み込んで関数を直接呼ぶ。
"""

import contextlib
import importlib.util
import io
import json
import os
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Final
from unittest import mock

from _support import EXIT_FAILURE, EXIT_SUCCESS, VULNS_SCRIPT, ProjectTestCase

# ファイル名にハイフンがあり import 文で読めないため、パスから読み込む
MODULE_NAME: Final = "check_python_vulns"

VERSION: Final = "3.12.16"
LATEST_VERSION: Final = "3.12.18"
COMMIT: Final = "0123456789abcdef0123456789abcdef01234567"
GITHUB_OUTPUT_ENV: Final = "GITHUB_OUTPUT"
# 脆弱性のリンクの始まり
OSV_PAGE: Final = "https://osv.dev/vulnerability/"

# OSV の応答の脆弱性。同じ CVE が PSF- と CVE- の 2 件で返り、別名の側にしか summary が無いことがある
PSF_VULN: Final = {"id": "PSF-2026-1", "aliases": ["CVE-2026-0001"], "details": "\n\n  詳細の 1 行目\n2 行目"}
CVE_VULN: Final = {"id": "CVE-2026-0001", "aliases": ["PSF-2026-1", "BIT-python-2026-1"], "summary": "概要 | 区切り"}
# CVE の別名が無いもの。OSV の ID をそのままキーにする
NO_CVE_VULN: Final = {"id": "PYSEC-2026-9", "summary": "CVE の無い脆弱性"}
# CVE の別名が 2 つあるもの。辞書順で最初の CVE をキーにする
TWO_CVE_VULN: Final = {"id": "PSF-2026-2", "aliases": ["CVE-2026-0003", "CVE-2026-0002"], "summary": "2 つの CVE"}


def load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(MODULE_NAME, VULNS_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"読み込めません: {VULNS_SCRIPT}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vulns = load_module()


class FakeResponse:
    """urlopen が返す応答の代わり。with で使い、read で本文を返す"""

    def __init__(self, body: object) -> None:
        self.body = json.dumps(body).encode()

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


def refuse_network(*args: object, **kwargs: object) -> None:
    """テストの中で、差し替えていない通信が呼ばれたら失敗にする"""
    raise AssertionError(f"テストの中で通信しようとしました: {args}")


class VulnsTestCase(ProjectTestCase):
    def setUp(self) -> None:
        # 差し替え忘れで本当に通信しないよう、urlopen を常に失敗させる
        self.enterContext(mock.patch.object(urllib.request, "urlopen", refuse_network))


class GroupByCveTest(VulnsTestCase):
    def test_merge_aliases(self) -> None:
        grouped = vulns.group_by_cve([PSF_VULN, CVE_VULN, NO_CVE_VULN, TWO_CVE_VULN])
        self.assertEqual(sorted(grouped), ["CVE-2026-0001", "CVE-2026-0002", "PYSEC-2026-9"])
        merged = grouped["CVE-2026-0001"]
        self.assertEqual(merged.ids, {"PSF-2026-1", "CVE-2026-0001", "BIT-python-2026-1"})
        # 先に来た PSF- には summary が無いので、details の空でない最初の行を使う
        self.assertEqual(merged.summary, "詳細の 1 行目")
        self.assertEqual(grouped["PYSEC-2026-9"].ids, {"PYSEC-2026-9"})

    def test_summary_from_alias(self) -> None:
        """先に来たものに summary も details も無ければ、後の別名の summary を使う"""
        grouped = vulns.group_by_cve([{"id": "PSF-2026-1", "aliases": ["CVE-2026-0001"]}, CVE_VULN])
        self.assertEqual(grouped["CVE-2026-0001"].summary, CVE_VULN["summary"])

    def test_missing_keys(self) -> None:
        grouped = vulns.group_by_cve([{}])
        self.assertEqual(list(grouped), [""])
        self.assertEqual(grouped[""].summary, "")

    def test_first_line(self) -> None:
        cases = (("\n  \n  a  \nb", "a"), ("", ""), ("\n\n", ""))
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(vulns.first_line(text), expected)


class FixStatusTest(VulnsTestCase):
    def test_fix_status(self) -> None:
        latest = vulns.group_by_cve([CVE_VULN])
        cases = (
            ("CVE-2026-0001", True, "直らない"),
            ("CVE-2026-0002", True, "直る"),
            ("CVE-2026-0001", False, "最新のパッチ版を使っている"),
            ("CVE-2026-0002", False, "最新のパッチ版を使っている"),
        )
        for key, upgradable, expected in cases:
            with self.subTest(key=key, upgradable=upgradable):
                self.assertEqual(vulns.fix_status(key, latest, upgradable), expected)

    def test_closing_note(self) -> None:
        self.assertIn(LATEST_VERSION, vulns.closing_note(LATEST_VERSION, True))
        self.assertIn("修正版のリリースを待つ", vulns.closing_note(VERSION, False))


class RenderMarkdownTest(VulnsTestCase):
    def test_no_vulnerabilities(self) -> None:
        text = vulns.render_markdown(VERSION, {}, LATEST_VERSION, {})
        self.assertIn(f"`{VERSION}`", text)
        self.assertIn("件数: 0 件", text)
        self.assertIn("既知の脆弱性はありません。", text)
        self.assertNotIn("| --- |", text)

    def test_table(self) -> None:
        current = vulns.group_by_cve([CVE_VULN, PSF_VULN, NO_CVE_VULN])
        latest = vulns.group_by_cve([NO_CVE_VULN])
        text = vulns.render_markdown(VERSION, current, LATEST_VERSION, latest)
        self.assertIn("件数: 2 件", text)
        self.assertIn(f"`{LATEST_VERSION}` (1 件)", text)
        self.assertIn(f"| 脆弱性 | 概要 | `{LATEST_VERSION}` で直るか |", text)
        # 概要の | は表が崩れないようにエスケープする
        self.assertIn(f"| [CVE-2026-0001]({OSV_PAGE}CVE-2026-0001) | 概要 \\| 区切り | 直る |", text)
        self.assertIn(f"| [PYSEC-2026-9]({OSV_PAGE}PYSEC-2026-9) | CVE の無い脆弱性 | 直らない |", text)
        self.assertIn("- CVE-2026-0001: BIT-python-2026-1, PSF-2026-1", text)
        self.assertIn("- PYSEC-2026-9: なし", text)
        self.assertIn("Renovate", text)
        self.assertTrue(text.endswith("\n"))

    def test_latest_version(self) -> None:
        """最新のパッチ版を使っているときは、直るかの列と最後の案内が変わる"""
        current = vulns.group_by_cve([CVE_VULN])
        text = vulns.render_markdown(VERSION, current, VERSION, current)
        self.assertIn("| 最新のパッチ版を使っている |", text)
        self.assertIn("修正版のリリースを待つ", text)


class ReadVersionTest(VulnsTestCase):
    def test_repository_script(self) -> None:
        """リポジトリの scripts/check-python.sh から、パッチ版まで書いた版を読める"""
        self.assertRegex(vulns.read_min_python(), r"^3\.12\.\d+$")

    def test_invalid(self) -> None:
        cases = (
            ("#!/usr/bin/env bash\n", "見つかりません"),
            ('MIN_PYTHON="3.12"\n', "パッチ版"),
            ('MIN_PYTHON="3.12.x"\n', "パッチ版"),
            ('  MIN_PYTHON="3.12.16"\n', "見つかりません"),
        )
        project = self.make_project()
        for text, message in cases:
            with self.subTest(text=text):
                script = self.write_file(project, Path("check-python.sh"), text)
                with mock.patch.object(vulns, "CHECK_SCRIPT", script), self.assertRaisesRegex(ValueError, message):
                    vulns.read_min_python()

    def test_latest_patch_version(self) -> None:
        """同じマイナー版のリリースのタグだけから、最新のパッチ版を選ぶ"""
        refs = [
            {"ref": "refs/tags/v3.12.9"},
            {"ref": "refs/tags/v3.12.18"},
            {"ref": "refs/tags/v3.12.19rc1"},
            {"ref": "refs/tags/v3.12.100b1"},
            {"ref": "refs/tags/v3.13.0"},
            {"ref": "refs/tags/v3.1.200"},
            {"ref": "refs/heads/v3.12.99"},
            {},
        ]
        fake = mock.Mock(return_value=json.dumps(refs).encode())
        with mock.patch.object(vulns, "http_get", fake):
            self.assertEqual(vulns.latest_patch_version(VERSION), LATEST_VERSION)
        url = fake.call_args.args[0]
        self.assertTrue(url.endswith("/git/matching-refs/tags/v3.12."), url)

    def test_latest_is_current(self) -> None:
        """新しいタグが無ければ、今の版を返す"""
        with mock.patch.object(vulns, "http_get", mock.Mock(return_value=b"[]")):
            self.assertEqual(vulns.latest_patch_version(VERSION), VERSION)


class QueryOsvTest(VulnsTestCase):
    def test_pages(self) -> None:
        """next_page_token があれば、続きのページも問い合わせる"""
        pages = [
            FakeResponse({"vulns": [PSF_VULN], "next_page_token": "page-2"}),
            FakeResponse({"vulns": [CVE_VULN]}),
        ]
        fake = mock.Mock(side_effect=pages)
        with mock.patch.object(urllib.request, "urlopen", fake):
            self.assertEqual(vulns.query_osv(COMMIT), [PSF_VULN, CVE_VULN])
        queries = [json.loads(call.args[0].data) for call in fake.call_args_list]
        self.assertEqual(queries, [{"commit": COMMIT}, {"commit": COMMIT, "page_token": "page-2"}])

    def test_empty(self) -> None:
        with mock.patch.object(urllib.request, "urlopen", mock.Mock(return_value=FakeResponse({}))):
            self.assertEqual(vulns.query_osv(COMMIT), [])


class MainTest(VulnsTestCase):
    def run_main(self, query: Callable[[str], list[object]], latest: str) -> tuple[int, str, str]:
        """GitHub と OSV の呼び出しを差し替えて main を流し、終了コードと stdout、stderr を返す

        tag_commit_sha は版をそのまま返すので、query は版を受け取って OSV の応答の脆弱性を返す。
        """
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(vulns, "tag_commit_sha", lambda version: version),
            mock.patch.object(vulns, "query_osv", query),
            mock.patch.object(vulns, "latest_patch_version", lambda version: latest),
            mock.patch.object(vulns, "read_min_python", lambda: VERSION),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = vulns.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_github_output(self) -> None:
        """GITHUB_OUTPUT があれば、件数を書き足す"""
        output = self.make_project() / "output"
        osv: dict[str, list[object]] = {VERSION: [PSF_VULN, CVE_VULN, NO_CVE_VULN], LATEST_VERSION: [NO_CVE_VULN]}
        with mock.patch.dict(os.environ, {GITHUB_OUTPUT_ENV: str(output)}):
            code, stdout, _ = self.run_main(osv.__getitem__, LATEST_VERSION)
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("件数: 2 件", stdout)
        self.assertEqual(output.read_text(), "vuln_count=2\n")

    def test_without_github_output(self) -> None:
        env = {key: value for key, value in os.environ.items() if key != GITHUB_OUTPUT_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            code, stdout, _ = self.run_main({VERSION: []}.__getitem__, VERSION)
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("既知の脆弱性はありません。", stdout)

    def test_network_error(self) -> None:
        """通信に失敗したら、終了コード 1 で理由を stderr に書く"""

        def fail(commit: str) -> list[object]:
            raise urllib.error.URLError("接続できない")

        code, stdout, stderr = self.run_main(fail, VERSION)
        self.assertEqual(code, EXIT_FAILURE)
        self.assertEqual(stdout, "")
        self.assertIn("脆弱性を調べられませんでした", stderr)


if __name__ == "__main__":
    unittest.main()
