"""scripts/check-npm-vulns.py のうち、ネットワークを使わない部分のテスト

npm の registry と OSV は呼ばない。応答の代わりに作ったデータを渡し、
注釈の読み取り (Renovate と同じ範囲か)、名前と版の形の確かめ、版の比べ方 (semver)、registry の応答の確かめ、
直るかの判定、Markdown の組み立て、全体の流れ (main) を確かめる。注釈を読む正規表現の時間は test_performance.py で測る。
外への通信を関数ごと差し替えるため、モジュールを読み込んで関数を直接呼ぶ。
"""

import contextlib
import http.client
import io
import itertools
import json
import os
import unittest
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Final, NamedTuple
from unittest import mock

from _support import (
    ASCII_LOCALE_ENV,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    NPM_VULNS_SCRIPT,
    REPO_ROOT,
    TRUNCATED_REASON,
    FakeResponse,
    NetworkFreeTestCase,
    TruncatedResponse,
    load_script_module,
    run_script_main,
)

npm = load_script_module("check_npm_vulns", NPM_VULNS_SCRIPT)

GITHUB_OUTPUT_ENV: Final = "GITHUB_OUTPUT"
# GitHub の Issue の本文の上限 (文字数)。コードの定数を使わず、GitHub の値をそのまま書く
GITHUB_BODY_LIMIT: Final = 65536
OSV_PAGE: Final = "https://osv.dev/vulnerability/"

SHELL_SCRIPT: Final = """#!/usr/bin/env bash
# renovate: datasource=pypi depName=ruff
RUFF_VERSION="0.17.6"
# renovate: datasource=npm depName=@biomejs/biome
BIOME_VERSION="2.6.9"
echo "# renovate: datasource=npm depName=not-an-annotation"
# renovate: datasource=npm depName=prettier
PRETTIER_VERSION="3.10.1"
"""
WORKFLOW: Final = """env:
  # renovate: datasource=npm depName=@anthropic-ai/claude-code
  CLAUDE_CODE_VERSION: 2.1.334
  # renovate: datasource=npm depName=prettier versioning=npm
  OTHER_VERSION: 3.10.1
"""
NPM_ANNOTATION: Final = "# renovate: datasource=npm depName=prettier"
UNREADABLE: Final = "Renovate が読めない形の注釈"
# latest に上げる先が無いときの、直るかの列の文言
NOT_UPGRADABLE: Final = "`latest` と同じか新しい版を使っている"

VULN: Final = {"id": "GHSA-aaaa-bbbb-cccc", "aliases": ["CVE-2026-0001"], "summary": "概要 | 区切り\n2 行目"}
NO_CVE_VULN: Final = {"id": "GHSA-dddd-eeee-ffff", "summary": "CVE の無い脆弱性"}

TOOL_NAME: Final = "@anthropic-ai/claude-code"
VERSION: Final = "2.1.334"
LATEST_VERSION: Final = "2.1.400"
SOURCE: Final = "`.github/workflows/ci-mods.yaml` の `CLAUDE_CODE_VERSION`"

# 調べられなかったときの報告の見出し
FAILURE_HEADING: Final = "## CI の npm の道具の脆弱性を調べられなかった\n"
# main の、注釈の読み取りと registry・OSV の呼び出しを差し替えるコード (run_script_main に渡す)
MAIN_FAKES: Final = """
script.read_tools = lambda root: [script.NpmTool("prettier", "3.10.1", ("`x`",))]
script.check_tool = lambda tool: script.ToolReport(
    tool, script.group_by_cve([{"id": "GHSA-1", "summary": "概要 \\ud800"}]), "3.10.1", {}, upgradable=False
)
"""


class CheckResult(NamedTuple):
    """check_tool の結果のうち確かめるものと、OSV に問い合わせた版"""

    current: dict[str, object]
    latest: dict[str, object]
    upgradable: bool
    queried: list[str]


def make_tool(version: str = VERSION) -> object:
    return npm.NpmTool(TOOL_NAME, version, (SOURCE,))


def parse_shell(text: str) -> list[tuple[str, str, str]]:
    return [(a.name, a.version, a.variable) for a in npm.parse_annotations("x.sh", text, npm.SHELL_VERSION_ANNOTATION)]


def parse_yaml(text: str) -> list[tuple[str, str, str]]:
    return [(a.name, a.version, a.variable) for a in npm.parse_annotations("x.yaml", text, npm.YAML_VERSION_ANNOTATION)]


class ParseAnnotationsTest(NetworkFreeTestCase):
    def test_shell_and_yaml(self) -> None:
        """npm の注釈だけを読み、シェルと YAML の両方の書き方から版を取る"""
        self.assertEqual(
            parse_shell(SHELL_SCRIPT),
            [("@biomejs/biome", "2.6.9", "BIOME_VERSION"), ("prettier", "3.10.1", "PRETTIER_VERSION")],
        )
        self.assertEqual(
            parse_yaml(WORKFLOW),
            [(TOOL_NAME, VERSION, "CLAUDE_CODE_VERSION"), ("prettier", "3.10.1", "OTHER_VERSION")],
        )

    def test_renovate_forms(self) -> None:
        """Renovate の正規表現が読む形は、すべて読む

        空行、字下げ、数字を含む名前、versioning、値の後ろの語、行の途中の注釈。
        """
        shell_cases = (
            (f'{NPM_ANNOTATION}\n\n  X2_VERSION="1.0.0"\n', "X2_VERSION"),
            (f'  {NPM_ANNOTATION} versioning=npm\nX_VERSION="1.0.0"  # 説明\n', "X_VERSION"),
            (f'echo ok {NPM_ANNOTATION}\nX_VERSION="1.0.0"\n', "X_VERSION"),
        )
        for text, variable in shell_cases:
            with self.subTest(text=text):
                self.assertEqual(parse_shell(text), [("prettier", "1.0.0", variable)])
        yaml_cases = (
            (f"  {NPM_ANNOTATION}\n\n  X_VERSION: 1.0.0\n", "X_VERSION"),
            (f"{NPM_ANNOTATION} versioning=npm\nV1_VERSION: 1.0.0 # 説明\n", "V1_VERSION"),
        )
        for text, variable in yaml_cases:
            with self.subTest(text=text):
                self.assertEqual(parse_yaml(text), [("prettier", "1.0.0", variable)])

    def test_yaml_quotes(self) -> None:
        """YAML の版をクォートで囲むと、Renovate と同じくクォートも版として読む (固定の版の形でないとして止まる)"""
        self.assertEqual(parse_yaml(f'{NPM_ANNOTATION}\nX_VERSION: "1.0.0"\n'), [("prettier", '"1.0.0"', "X_VERSION")])

    def test_not_annotated(self) -> None:
        """npm 以外の注釈と、注釈の無いファイル、文字列の中の注釈は、何も返さない"""
        cases = (
            "",
            "# renovate: datasource=pypi depName=mypy\nMYPY_VERSION=1\n",
            "# renovate: datasource=pypi depName=mypy extra\nmypy\n",
            "# renovate: datasource=npmx depName=x\n",
            'X_VERSION="1.0.0"\n',
            f'echo "{NPM_ANNOTATION}"\necho\n',
        )
        for text in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_shell(text), [])
                self.assertEqual(parse_yaml(text), [])

    def test_broken_shell(self) -> None:
        """行の頭の npm の注釈を、Renovate のシェルの形で読めなければ、見落とさないよう ValueError にする"""
        annotation = NPM_ANNOTATION + "\n"
        cases = (
            annotation,
            annotation + "\n",
            annotation + '# 説明\nPRETTIER_VERSION="3.10.1"\n',
            annotation + 'prettier_version="3.10.1"\n',
            annotation + 'Prettier_VERSION="3.10.1"\n',
            annotation + 'PRETTIER_VERSION=""\n',
            annotation + "PRETTIER_VERSION=3.10.1\n",
            annotation + "PRETTIER_VERSION: 3.10.1\n",
            f'{NPM_ANNOTATION} extra\nPRETTIER_VERSION="3.10.1"\n',
            f'{NPM_ANNOTATION} versioning=npm extra\nPRETTIER_VERSION="3.10.1"\n',
            f'{NPM_ANNOTATION}\r\nPRETTIER_VERSION="3.10.1"\r\n',
            '# renovate: datasource=npm\nPRETTIER_VERSION="3.10.1"\n',
            # 2 つ目の注釈だけが読めない
            f'{NPM_ANNOTATION}\nA_VERSION="1.0.0"\n{NPM_ANNOTATION}\nb_version="1.0.0"\n',
        )
        for text in cases:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, UNREADABLE):
                parse_shell(text)

    def test_broken_yaml(self) -> None:
        annotation = NPM_ANNOTATION + "\n"
        cases = (
            annotation + "PRETTIER_VERSION:\n",
            annotation + "PRETTIER_VERSION:3.10.1\n",
            annotation + "PRETTIER_VERSION:  3.10.1\n",
            annotation + 'PRETTIER_VERSION="3.10.1"\n',
            annotation + "prettier-version: 3.10.1\n",
        )
        for text in cases:
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, UNREADABLE):
                parse_yaml(text)

    def test_line_number(self) -> None:
        """止める理由に、読めない注釈の行の番号を書く"""
        text = f'{NPM_ANNOTATION}\nA_VERSION="1.0.0"\n\n  {NPM_ANNOTATION} extra\n'
        with self.assertRaisesRegex(ValueError, "x.sh:4: "):
            parse_shell(text)


class ValidateTest(NetworkFreeTestCase):
    def annotation(self, name: str, version: str) -> object:
        return npm.Annotation(name=name, version=version, path="x", variable="X_VERSION")

    def test_valid(self) -> None:
        cases = (
            ("prettier", "3.10.1"),
            (TOOL_NAME, VERSION),
            ("@biomejs/biome", "2.0.0-beta.1"),
            ("prettier", "0.0.0-0"),
            ("prettier", "1.0.0-x-y.0a.-"),
        )
        for name, version in cases:
            with self.subTest(name=name, version=version):
                npm.validate(self.annotation(name, version))

    def test_invalid_name(self) -> None:
        cases = ("Prettier", "../prettier", "a/b", "@scope/a/b", "@scope", "pre tter", "prettier\n", "", "a?b")
        for name in cases:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "パッケージ名"):
                npm.validate(self.annotation(name, VERSION))

    def test_invalid_version(self) -> None:
        """範囲やタグは OSV に問い合わせられず、semver でない版は latest と比べられないので止める"""
        cases = (
            "^3.10.1",
            "~3.10.1",
            "3.10",
            "latest",
            "3.10.1+build",
            "3.10.1\n",
            "v3.10.1",
            "",
            ">=1.0.0",
            # semver 2.0 で使えない形 (先頭の 0、空の識別子、全角の数字)
            "03.10.1",
            "3.010.1",
            "3.10.01",
            "1.0.0-01",
            "1.0.0-a..b",
            "1.0.0-",
            "1.0.0-a.",
            "\uff11.0.0",
            # YAML の版をクォートで囲んだもの
            '"3.10.1"',
        )
        for version in cases:
            with self.subTest(version=version), self.assertRaisesRegex(ValueError, "固定の版"):
                npm.validate(self.annotation("prettier", version))


class ReadToolsTest(NetworkFreeTestCase):
    def test_repository(self) -> None:
        """このリポジトリの注釈から、CI の npm の道具を読める"""
        names = {tool.name for tool in npm.read_tools(REPO_ROOT)}
        self.assertLessEqual({TOOL_NAME, "@biomejs/biome", "prettier"}, names)

    def test_merge(self) -> None:
        """同じ名前と版はまとめ、版の違うものは別に調べる。.yml も読む"""
        root = self.make_project()
        self.write_file(root, Path("scripts/check.sh"), SHELL_SCRIPT)
        self.write_file(root, Path(".github/workflows/ci.yml"), WORKFLOW.replace(": 3.10.1", ": 3.11.0"))
        self.write_file(root, Path(".github/workflows/other.yaml"), WORKFLOW)
        # 対象外の場所の注釈は読まない
        self.write_file(root, Path("docs/note.sh"), '# renovate: datasource=npm depName=zzz\nZ_VERSION="1.0.0"\n')
        tools = npm.read_tools(root)
        self.assertEqual(
            [(tool.name, tool.version) for tool in tools],
            [
                (TOOL_NAME, VERSION),
                ("@biomejs/biome", "2.6.9"),
                ("prettier", "3.10.1"),
                ("prettier", "3.11.0"),
            ],
        )
        self.assertEqual(
            tools[0].sources,
            (
                "`.github/workflows/ci.yml` の `CLAUDE_CODE_VERSION`",
                "`.github/workflows/other.yaml` の `CLAUDE_CODE_VERSION`",
            ),
        )

    def test_form_per_file(self) -> None:
        """シェルのファイルはシェルの形だけ、workflow は YAML の形だけを読む (Renovate の managerFilePatterns と同じ)"""
        cases = (
            (Path("scripts/check.sh"), f"{NPM_ANNOTATION}\nX_VERSION: 1.0.0\n"),
            (Path(".github/workflows/ci.yaml"), f'{NPM_ANNOTATION}\nX_VERSION="1.0.0"\n'),
            (Path(".github/workflows/ci.yml"), f'{NPM_ANNOTATION}\nX_VERSION="1.0.0"\n'),
        )
        for path, text in cases:
            root = self.make_project()
            self.write_file(root, path, text)
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, f"{path.as_posix()}:1: {UNREADABLE}"):
                npm.read_tools(root)

    def test_no_annotations(self) -> None:
        """注釈が 1 つも無ければ、0 件ではなく調べられなかったとする"""
        root = self.make_project()
        self.write_file(root, Path("scripts/check.sh"), '# renovate: datasource=pypi depName=ruff\nRUFF="1"\n')
        with self.assertRaisesRegex(ValueError, "注釈が見つかりません"):
            npm.read_tools(root)

    def test_invalid_values(self) -> None:
        root = self.make_project()
        self.write_file(root, Path("scripts/check.sh"), SHELL_SCRIPT.replace('"3.10.1"', '"^3.10.1"'))
        with self.assertRaisesRegex(ValueError, "scripts/check.sh の PRETTIER_VERSION"):
            npm.read_tools(root)

    def test_not_utf8(self) -> None:
        root = self.make_project()
        self.write_file(root, Path("scripts/check.sh"), b"\xff\xfe")
        with self.assertRaises(ValueError):
            npm.read_tools(root)


class RegistryTest(NetworkFreeTestCase):
    def test_url(self) -> None:
        """スコープの / は %2F にし、版やタグもエスケープする"""
        self.assertEqual(
            npm.registry_url(TOOL_NAME, VERSION), "https://registry.npmjs.org/@anthropic-ai%2Fclaude-code/2.1.334"
        )
        self.assertEqual(npm.registry_url("prettier", "latest"), "https://registry.npmjs.org/prettier/latest")

    def test_version(self) -> None:
        fake = mock.Mock(return_value=FakeResponse({"name": TOOL_NAME, "version": LATEST_VERSION}))
        with mock.patch.object(urllib.request.OpenerDirector, "open", fake):
            self.assertEqual(npm.registry_version(TOOL_NAME, "latest"), LATEST_VERSION)
        self.assertTrue(fake.call_args.args[0].full_url.startswith("https://registry.npmjs.org/"))

    def test_invalid_response(self) -> None:
        cases: tuple[object, ...] = (
            [],
            {},
            {"version": 1},
            {"version": "latest"},
            {"version": "1.0.0\n"},
            {"version": "01.0.0"},
            {"version": "1.0.0+build"},
        )
        for body in cases:
            fake = mock.Mock(return_value=FakeResponse(body))
            with (
                self.subTest(body=body),
                mock.patch.object(urllib.request.OpenerDirector, "open", fake),
                self.assertRaises(ValueError),
            ):
                npm.registry_version("prettier", "latest")

    def test_not_found(self) -> None:
        """名前や版を書き誤ったら (registry が 404 を返したら)、調べられなかったとする"""
        error = urllib.error.HTTPError("https://registry.npmjs.org/x", 404, "Not Found", None, None)  # type: ignore[arg-type]  # 本文の無い応答を作るため、ヘッダーと本文に None を渡す
        with (
            mock.patch.object(urllib.request.OpenerDirector, "open", mock.Mock(side_effect=error)),
            self.assertRaisesRegex(ValueError, "prettier@9.9.9"),
        ):
            npm.registry_version("prettier", "9.9.9")

    def test_ensure_published(self) -> None:
        with mock.patch.object(npm, "registry_version", lambda name, ref: ref):
            npm.ensure_published(make_tool())
        with (
            mock.patch.object(npm, "registry_version", lambda name, ref: LATEST_VERSION),
            self.assertRaisesRegex(ValueError, "別の版"),
        ):
            npm.ensure_published(make_tool())


class CheckToolTest(NetworkFreeTestCase):
    def test_query(self) -> None:
        """OSV には、npm のエコシステムで名前と版を問い合わせる"""
        fake = mock.Mock(return_value=FakeResponse({"vulns": [VULN]}))
        with mock.patch.object(urllib.request.OpenerDirector, "open", fake):
            self.assertEqual(npm.query_package(TOOL_NAME, VERSION), [VULN])
        self.assertEqual(
            json.loads(fake.call_args.args[0].data),
            {"package": {"name": TOOL_NAME, "ecosystem": "npm"}, "version": VERSION},
        )

    def run_check(self, latest: str, version: str = VERSION) -> CheckResult:
        """registry と OSV を差し替えて check_tool を流し、結果と、OSV に問い合わせた版を返す

        registry には、固定した版が公開されているか (書き誤りでないか) と、latest の版の 2 つを引くこと。
        """
        queried: list[str] = []
        looked_up: list[str] = []

        def query(name: str, queried_version: str) -> list[object]:
            queried.append(queried_version)
            return [VULN, NO_CVE_VULN] if queried_version == version else [NO_CVE_VULN]

        def version_of(name: str, ref: str) -> str:
            looked_up.append(ref)
            return latest if ref == npm.LATEST_TAG else ref

        with (
            mock.patch.object(npm, "registry_version", version_of),
            mock.patch.object(npm, "query_package", query),
        ):
            report = npm.check_tool(make_tool(version))
        self.assertEqual(looked_up, [version, npm.LATEST_TAG])
        return CheckResult(report.current, report.latest, report.upgradable, queried)

    def test_latest_differs(self) -> None:
        report = self.run_check(LATEST_VERSION)
        self.assertEqual(report.queried, [VERSION, LATEST_VERSION])
        self.assertEqual(sorted(report.current), ["CVE-2026-0001", "GHSA-dddd-eeee-ffff"])
        self.assertEqual(sorted(report.latest), ["GHSA-dddd-eeee-ffff"])
        self.assertTrue(report.upgradable)

    def test_latest_is_current(self) -> None:
        """latest が今の版と同じなら、OSV に 2 回問い合わせず、上げる先が無いとする"""
        report = self.run_check(VERSION)
        self.assertEqual(report.queried, [VERSION])
        self.assertIs(report.latest, report.current)
        self.assertFalse(report.upgradable)

    def test_latest_is_older(self) -> None:
        """latest より新しい版 (prerelease など) を固定していたら、latest に上げると直る、とは書かない"""
        cases = ("2.2.0-beta.1", "3.0.0", "2.1.401")
        for version in cases:
            with self.subTest(version=version):
                report = self.run_check(LATEST_VERSION, version)
                self.assertEqual(report.queried, [version, LATEST_VERSION])
                self.assertFalse(report.upgradable)

    def test_latest_is_newer_than_prerelease(self) -> None:
        """同じ番号の prerelease を固定していたら、リリース版の latest は新しい"""
        report = self.run_check("2.2.0", "2.2.0-rc.1")
        self.assertTrue(report.upgradable)

    def test_latest_not_comparable(self) -> None:
        """latest が semver の版として比べられなければ、直るかを決めず、調べられなかったとする"""
        with self.assertRaisesRegex(ValueError, "比べられません"):
            self.run_check("2.1.400.1")


class SemverTest(NetworkFreeTestCase):
    def test_order(self) -> None:
        """semver 2.0 の 11 の例の順 (前のほうが古い) と、数を桁で比べること"""
        ordered = (
            "0.9.99",
            "1.0.0-0",
            "1.0.0-2",
            "1.0.0-10",
            "1.0.0-alpha",
            "1.0.0-alpha.1",
            "1.0.0-alpha.beta",
            "1.0.0-beta",
            "1.0.0-beta.2",
            "1.0.0-beta.11",
            "1.0.0-rc.1",
            "1.0.0",
            "1.2.0",
            "1.10.0",
            "2.0.0",
            "10.0.0",
            "1" + "0" * 5000 + ".0.0",
        )
        for older, newer in itertools.pairwise(ordered):
            with self.subTest(older=older[:20], newer=newer[:20]):
                self.assertTrue(npm.is_newer(newer, older))
                self.assertFalse(npm.is_newer(older, newer))
                self.assertFalse(npm.is_newer(newer, newer))

    def test_not_comparable(self) -> None:
        """semver 2.0 の固定の版でなければ、どちらの側でも ValueError にする"""
        cases = ("1.0", "1.0.0+build", "01.0.0", "1.0.0-01", "1.0.0-a..b", "latest", "")
        for version in cases:
            with self.subTest(version=version):
                with self.assertRaisesRegex(ValueError, "比べられません"):
                    npm.is_newer(version, VERSION)
                with self.assertRaisesRegex(ValueError, "比べられません"):
                    npm.is_newer(VERSION, version)


class RenderTest(NetworkFreeTestCase):
    def report(self, latest_version: str, current: list[object], latest: list[object]) -> object:
        upgradable = npm.is_newer(latest_version, VERSION)
        return npm.ToolReport(
            make_tool(), npm.group_by_cve(current), latest_version, npm.group_by_cve(latest), upgradable=upgradable
        )

    def test_fix_status(self) -> None:
        latest = npm.group_by_cve([VULN])
        cases = (
            ("CVE-2026-0001", True, "直らない"),
            ("CVE-2026-0002", True, "直る"),
            ("CVE-2026-0001", False, NOT_UPGRADABLE),
            ("CVE-2026-0002", False, NOT_UPGRADABLE),
        )
        for key, upgradable, expected in cases:
            with self.subTest(key=key, upgradable=upgradable):
                self.assertEqual(npm.fix_status(key, latest, upgradable=upgradable), expected)

    def test_closing_note(self) -> None:
        self.assertIn(LATEST_VERSION, npm.closing_note(LATEST_VERSION, upgradable=True))
        self.assertIn("修正版のリリースを待つ", npm.closing_note(VERSION, upgradable=False))

    def test_older_latest(self) -> None:
        """固定した版が latest より新しければ、直るとは書かない"""
        report = npm.ToolReport(
            make_tool("2.2.0-beta.1"), npm.group_by_cve([VULN]), LATEST_VERSION, {}, upgradable=False
        )
        text = npm.render_markdown([report])
        self.assertNotIn("| 直る |", text)
        self.assertIn(f"| {NOT_UPGRADABLE} |", text)
        self.assertIn("修正版のリリースを待つ", text)

    def test_no_vulnerabilities(self) -> None:
        text = npm.render_markdown([self.report(VERSION, [], [])])
        self.assertIn("- 調べた道具: 1 個", text)
        self.assertIn("- 件数: 0 件 (道具ごと", text)
        self.assertIn(f"### `{TOOL_NAME}`", text)
        self.assertIn(f"- 調べた版: `{VERSION}` ({SOURCE})", text)
        self.assertIn("既知の脆弱性はありません。", text)
        self.assertNotIn("| --- |", text)

    def test_table(self) -> None:
        reports = [
            self.report(LATEST_VERSION, [VULN, NO_CVE_VULN], [NO_CVE_VULN]),
            self.report(VERSION, [VULN], [VULN]),
        ]
        text = npm.render_markdown(reports)
        self.assertIn("- 件数: 3 件 (道具ごと", text)
        self.assertIn(f"- npm の `latest` の版: `{LATEST_VERSION}` (1 件)", text)
        self.assertIn(f"| 脆弱性 | 概要 | `{LATEST_VERSION}` で直るか |", text)
        # 概要の | と改行で、表が崩れないようにする
        self.assertIn(f"| [CVE-2026-0001]({OSV_PAGE}CVE-2026-0001) | 概要 \\| 区切り 2 行目 | 直る |", text)
        self.assertIn(f"| [GHSA-dddd-eeee-ffff]({OSV_PAGE}GHSA-dddd-eeee-ffff) | CVE の無い脆弱性 | 直らない |", text)
        self.assertIn("- CVE-2026-0001: GHSA-aaaa-bbbb-cccc", text)
        self.assertIn("Renovate", text)
        self.assertIn(f"| {NOT_UPGRADABLE} |", text)
        self.assertIn("修正版のリリースを待つ", text)
        self.assertTrue(text.endswith("\n"))


class MainTest(NetworkFreeTestCase):
    def run_main(self, check: Callable[[object], object]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        tools = [make_tool(), npm.NpmTool("prettier", "3.10.1", ("x",))]
        with (
            mock.patch.object(npm, "read_tools", lambda root: tools),
            mock.patch.object(npm, "check_tool", check),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = npm.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_github_output(self) -> None:
        """GITHUB_OUTPUT に、道具ごとの件数の合計を書く"""
        output = self.make_project() / "output"
        current = npm.group_by_cve([VULN, NO_CVE_VULN])

        def check(tool: object) -> object:
            return npm.ToolReport(tool, current, LATEST_VERSION, {}, upgradable=True)

        with mock.patch.dict(os.environ, {GITHUB_OUTPUT_ENV: str(output)}):
            code, stdout, _ = self.run_main(check)
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertIn("- 件数: 4 件", stdout)
        self.assertEqual(output.read_text(encoding="utf-8"), "vuln_count=4\n")

    def test_issue_body_limit(self) -> None:
        """脆弱性が多くても、出力を Issue の本文の上限に収める"""
        many = [{"id": f"GHSA-{index:04d}", "summary": "長い概要 " * 100} for index in range(1000)]
        current = npm.group_by_cve(many)

        def check(tool: object) -> object:
            return npm.ToolReport(tool, current, LATEST_VERSION, {}, upgradable=True)

        code, stdout, _ = self.run_main(check)
        self.assertEqual(code, EXIT_SUCCESS)
        self.assertLessEqual(len(stdout.encode()), GITHUB_BODY_LIMIT)
        self.assertIn("ここから後を省いた", stdout)
        self.assertTrue(stdout.startswith("## CI の npm の道具の既知の脆弱性\n"))

    def test_failures(self) -> None:
        """通信や registry の失敗は、終了コード 1 で理由を stderr に書き、結果を出さない"""
        errors = (
            urllib.error.URLError("接続できない"),
            ValueError("npm の registry で prettier@9.9.9 を引けませんでした"),
            OSError("読めない"),
            http.client.IncompleteRead(b"x", 1),
        )
        for error in errors:

            def fail(tool: object, error: Exception = error) -> object:
                raise error

            with self.subTest(error=error):
                code, stdout, stderr = self.run_main(fail)
                self.assertEqual(code, EXIT_FAILURE)
                self.assertTrue(stdout.startswith(FAILURE_HEADING), stdout)
                self.assertNotIn("件数", stdout)
                self.assertIn("脆弱性を調べられませんでした", stderr)

    def test_incomplete_read(self) -> None:
        """registry の応答が途中で切れても (IncompleteRead)、トレースバックで落ちずに報告を書く"""
        # 差し替える前の、道具を調べる関数 (通信は OpenerDirector.open の差し替えで止める)
        check_tool = npm.check_tool
        fake = mock.Mock(return_value=TruncatedResponse())
        with mock.patch.object(urllib.request.OpenerDirector, "open", fake):
            code, stdout, stderr = self.run_main(check_tool)
        self.assertEqual(code, EXIT_FAILURE)
        self.assertTrue(stdout.startswith(FAILURE_HEADING), stdout)
        self.assertIn(f"- {TRUNCATED_REASON}\n", stdout)
        self.assertEqual(stderr, f"脆弱性を調べられませんでした: IncompleteRead: {TRUNCATED_REASON!r}\n")

    def test_control_characters(self) -> None:
        """理由の制御文字 (ESC) は、標準エラーにそのまま書かない"""

        def fail(tool: object) -> object:
            raise ValueError("\x1b[2J消す\n2 行目")

        code, _, stderr = self.run_main(fail)
        self.assertEqual(code, EXIT_FAILURE)
        self.assertEqual(stderr, "脆弱性を調べられませんでした: ValueError: '\\x1b[2J消す\\n2 行目'\n")

    def test_read_error(self) -> None:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(npm, "REPO_ROOT", self.make_project()),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(npm.main(), EXIT_FAILURE)
        self.assertIn("注釈が見つかりません", stderr.getvalue())
        # 注釈の書き誤りも、Issue で知らせる報告にする
        self.assertTrue(stdout.getvalue().startswith(FAILURE_HEADING), stdout.getvalue())
        self.assertIn("- datasource=npm の注釈が見つかりません", stdout.getvalue())


class LocaleTest(unittest.TestCase):
    """ロケールが ASCII の環境でも、日本語の報告を UTF-8 で書く (別のプロセスで流す)"""

    def test_report(self) -> None:
        run = run_script_main(NPM_VULNS_SCRIPT, MAIN_FAKES, env=ASCII_LOCALE_ENV)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertIn("## CI の npm の道具の既知の脆弱性\n", run.stdout)
        self.assertIn("概要 \\ud800", run.stdout)


if __name__ == "__main__":
    unittest.main()
