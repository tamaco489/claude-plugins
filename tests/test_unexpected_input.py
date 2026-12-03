"""すべての hook が、想定外の入力と、ロケールが UTF-8 でない環境で落ちないことのテスト

hook が例外で落ちると、Claude Code は止めるはずの操作を通してしまう。
読めない入力は、落ちずに「通す」(終了コード 0) にする。
ロケールが ASCII の環境でも、日本語の入力を読み、日本語の文言で止められる。
"""

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Final

from _support import (
    ALLOW,
    AWS_GUARD_CONFIG_PATH,
    AWS_GUARD_HOOK,
    DENY,
    EXIT_DENY,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GH_FLOW_CONFIG_PATH,
    GH_FLOW_DIR,
    GH_FLOW_HOOK,
    LABELS_PATH,
    LABELS_TABLE,
    READ_LABELS_SCRIPT,
    RUN_TIMEOUT_SECONDS,
    WARN,
    ProjectTestCase,
    Run,
    aws_guard_decision,
    bash_payload,
    child_env,
    deny_reason,
    encode_payload,
    gh_flow_decision,
    gh_flow_output,
    run_hook,
    run_script,
    tool_payload,
)

# 入れ子の深さ。json.loads が RecursionError を出す (Python の再帰の上限 1000 を十分に超える)
DEEP_JSON_DEPTH: Final = 200_000

# 標準入力に渡す、検査できない入力。どの hook でも通す
UNREADABLE_STDIN: Final[tuple[bytes, ...]] = (
    b"",
    b"not json",
    b"{",
    b"\xff\xfe\x00",
    b"[]",
    b"null",
    b"42",
    b'"Bash"',
    encode_payload({"tool_name": "Bash", "tool_input": "git commit -m bad"}),
    encode_payload({"tool_name": "Bash", "tool_input": ["terraform apply"]}),
    encode_payload({"tool_name": "Bash", "tool_input": None}),
    # 深く入れ子にした JSON。閉じていないものと、閉じたもの、辞書の値の中にあるもの
    b"[" * DEEP_JSON_DEPTH,
    b"[" * DEEP_JSON_DEPTH + b"]" * DEEP_JSON_DEPTH,
    b'{"tool_name": "Bash", "tool_input": {"command": ' + b"[" * DEEP_JSON_DEPTH + b"]" * DEEP_JSON_DEPTH + b"}}",
)

# 辞書だが、値が想定外の入力。落ちずに通す
ODD_PAYLOADS: Final[tuple[object, ...]] = (
    {},
    {"tool_name": "Bash"},
    {"tool_name": "Bash", "tool_input": {}},
    {"tool_name": "Bash", "tool_input": {"command": 123}},
    {"tool_name": "Bash", "tool_input": {"command": None}},
    {"tool_name": "Bash", "tool_input": {"command": ["terraform", "apply"]}},
    {"tool_name": 1, "tool_input": {"command": "terraform apply"}},
    {"tool_name": None, "tool_input": {"command": "terraform apply"}},
    {"tool_name": "mcp__github__issue_write", "tool_input": {"method": ["create"]}},
    {"tool_name": "mcp__aws__run_script", "tool_input": {"code": 123}},
    {"tool_name": "Bash", "tool_input": {"command": "echo ok"}, "cwd": 123},
)

# ロケールが ASCII の環境。macOS と Linux の両方で ASCII になるよう、C ロケールにして、
# Python が C ロケールを UTF-8 に読み替える仕組み (PEP 538 の locale coercion、PEP 540 の UTF-8 モード) を止める。
# en_US.US-ASCII は Linux に無いことがあり、無いと C ロケール扱いで UTF-8 に読み替えられてしまう
ASCII_LOCALE_ENV: Final = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
# PYTHONIOENCODING があると、入出力の文字コードがそれになる
ASCII_LOCALE_REMOVED: Final = ("PYTHONIOENCODING", "LC_CTYPE")
# 上の環境の、子のプロセスの文字コードを調べるスクリプト。1 行に 1 つずつ書く
ENCODING_PROBE: Final = (
    "import locale, sys\n"
    "print(sys.stdin.encoding, sys.stdout.encoding, sys.stderr.encoding, locale.getpreferredencoding(), sep='\\n')\n"
)
ENCODING_PROBE_PATH: Final = Path("encoding_probe.py")
# 文字コードの名前に含まれていてはいけない語 (utf-8、UTF8 など)
UTF_MARKER: Final = "utf"

# 辞書でない・JSON でない・UTF-8 でない・深く入れ子にした (json.loads が RecursionError を出す) 設定ファイル
BROKEN_CONFIGS: Final[tuple[str | bytes, ...]] = (
    "[]",
    '"x"',
    "null",
    "{broken",
    b"\xff\xfe",
    b'{"k": "\x80"}',
    "[" * DEEP_JSON_DEPTH,
    '{"k": ' + "[" * DEEP_JSON_DEPTH + "]" * DEEP_JSON_DEPTH + "}",
)

# 日本語を含む、規約に合わないコミット
JAPANESE_BAD_COMMIT: Final = "git commit -m '#1 feat: 日本語の件名 (未定義)' -m '本文を書く。'"

# 単独の surrogate。入力の JSON に \u エスケープで書けば、Claude Code からも届きうる。
# U+DC80〜U+DCFF の内 (surrogateescape でバイトに戻せる) と外 (戻せない) の両方を試す
LONE_SURROGATES: Final = ("\ud800", "\udcff")
# aws-guard が止めるコマンド。service の名前に surrogate を入れ、止める文言に入るようにする
AWS_DENY_WITH_SURROGATE: Final = "aws s3{} rm s3://bucket/key"
# gh-flow が通し、systemMessage で知らせるコミット (subject が長い)。subject に surrogate を入れる
LONG_SUBJECT_TEXT: Final = "あ" * 60
GH_FLOW_LONG_COMMIT: Final = "git commit -m '#1 feat: {}{} (repo)' -m '本文を書く。'"

# ファイルシステムの文字コードでデコードできない引数 (「存」の UTF-8 と、UTF-8 にも ASCII にも無いバイト)。
# Python は surrogate (U+DC80〜U+DCFF) の文字列にする (PEP 383)。ロケールが ASCII の Linux で日本語のパスを
# 渡したときと同じ状況を、ファイルシステムの文字コードが常に UTF-8 の macOS でも作るために使う
UNDECODABLE_ARG: Final = b"\xe5\xad\x98\xff.md"
# 落ちたときに stderr に出る語
TRACEBACK_MARKER: Final = b"Traceback"

# 日本語を含むブランチ名。gh-flow は gh pr create に --head が無ければ、git から今のブランチ名を読む
JAPANESE_BRANCH: Final = "feature/issue-1/日本語"
# --head を付けない gh pr create
PR_WITHOUT_HEAD: Final = "gh pr create --title x --body y"
# 一時的なリポジトリの git の設定。署名と、このリポジトリの pre-commit を使わない
GIT_ISOLATION: Final = ("-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null")
GIT_IDENTITY: Final = ("-c", "user.name=test", "-c", "user.email=test@example.com")

# 日本語の名前のディレクトリ。プラグインをここに置き、ロケールが ASCII の Linux で __file__ を surrogate にする
JAPANESE_DIR_NAME: Final = "日本語のディレクトリ"
# コピーしないもの (テストの実行で作られるキャッシュ)
COPY_IGNORED: Final = ("__pycache__",)
# プラグインの中の hook の入口
GH_FLOW_HOOK_PATH: Final = GH_FLOW_HOOK.relative_to(GH_FLOW_DIR)


class UnreadableInputTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def test_gh_flow(self) -> None:
        for stdin in UNREADABLE_STDIN:
            with self.subTest(stdin=stdin):
                run = run_script(GH_FLOW_HOOK, stdin, project=self.project)
                self.assertEqual(gh_flow_decision(run), ALLOW)
        for payload in ODD_PAYLOADS:
            with self.subTest(payload=payload):
                run = run_hook(GH_FLOW_HOOK, payload, project=self.project)
                self.assertEqual(gh_flow_decision(run), ALLOW)

    def test_aws_guard(self) -> None:
        for stdin in UNREADABLE_STDIN:
            with self.subTest(stdin=stdin):
                self.assertEqual(aws_guard_decision(run_script(AWS_GUARD_HOOK, stdin, project=self.project)), ALLOW)
        for payload in ODD_PAYLOADS:
            with self.subTest(payload=payload):
                self.assertEqual(aws_guard_decision(run_hook(AWS_GUARD_HOOK, payload, project=self.project)), ALLOW)


class BrokenConfigTest(ProjectTestCase):
    """設定ファイルが辞書でない・UTF-8 でないときは、無いときと同じに扱う"""

    def test_gh_flow(self) -> None:
        payload = tool_payload(
            "mcp__github__create_pull_request",
            {
                "title": "[Release] [setup] 初期設定",
                "head": "release/main-issue-12/setup",
                "base": "main",
                "body": "## 目的\n## 対応範囲\n## サブイシュー\n## マージ前の確認事項",
            },
        )
        for config in BROKEN_CONFIGS:
            with self.subTest(config=config):
                project = self.make_project()
                self.write_file(project, GH_FLOW_CONFIG_PATH, config)
                self.assertEqual(gh_flow_decision(run_hook(GH_FLOW_HOOK, payload, project=project)), ALLOW)

    def test_aws_guard(self) -> None:
        """壊れた設定では just のレシピを止めないが、設定に関係なく止めるものは止める"""
        for config in BROKEN_CONFIGS:
            with self.subTest(config=config):
                project = self.make_project()
                self.write_file(project, AWS_GUARD_CONFIG_PATH, config)
                just = run_hook(AWS_GUARD_HOOK, bash_payload("just deploy"), project=project)
                self.assertEqual(aws_guard_decision(just), ALLOW)
                apply = run_hook(AWS_GUARD_HOOK, bash_payload("terraform apply"), project=project)
                self.assertEqual(aws_guard_decision(apply), DENY)

    def test_unreadable_labels(self) -> None:
        """ラベルの表が UTF-8 でなくても落ちず、読めないことを理由に止める"""
        project = self.make_project()
        self.write_file(project, LABELS_PATH, b"\xff\xfe| `repo` | `#ffffff` | x |")
        output = gh_flow_output(run_hook(GH_FLOW_HOOK, bash_payload(JAPANESE_BAD_COMMIT), project=project))
        self.assertIn("読み取れませんでした", deny_reason(output) or "")


class AsciiLocaleTest(ProjectTestCase):
    """ロケールが ASCII の環境で、日本語の入力を読み、日本語で止める"""

    def setUp(self) -> None:
        self.project = self.make_labeled_project()
        # テストの前提: この環境で、子のプロセスの入出力とロケールの文字コードが、本当に UTF-8 でなくなること。
        # なっていなければ、ASCII の環境を確かめないまま通ってしまうので、理由を出して飛ばす
        probe = self.write_file(self.project, ENCODING_PROBE_PATH, ENCODING_PROBE)
        run = run_script(probe, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED, cwd=self.project)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        encodings = run.stdout.split()
        if not encodings or any(UTF_MARKER in encoding.lower() for encoding in encodings):
            self.skipTest(f"この環境ではロケールを ASCII にできません: {encodings}")

    def run_ascii(self, hook: Path, hook_payload: object) -> tuple[int, str, str]:
        run = run_hook(hook, hook_payload, project=self.project, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED)
        return run.returncode, run.stdout, run.stderr

    def test_gh_flow(self) -> None:
        cases: tuple[tuple[object, str], ...] = (
            (bash_payload(JAPANESE_BAD_COMMIT), "スコープ '未定義'"),
            (bash_payload("gh issue create --title 日本語 --body 本文"), "タイトルが規約に合っていません"),
            (
                tool_payload("mcp__github__create_pull_request", {"title": "日本語", "head": "feature/issue-1/x"}),
                "'日本語'",
            ),
            (bash_payload("gh pr comment 1 --body '見て claude.ai/code/session_x'"), "セッション"),
        )
        for payload, expected in cases:
            with self.subTest(payload=payload):
                returncode, stdout, stderr = self.run_ascii(GH_FLOW_HOOK, payload)
                self.assertEqual((returncode, stderr), (EXIT_SUCCESS, ""))
                output = json.loads(stdout)
                self.assertIn(expected, deny_reason(output) or "")

    def test_gh_flow_allow(self) -> None:
        command = "git commit -m '#1 feat: 日本語の件名 (repo)' -m '本文を書く。'"
        self.assertEqual(self.run_ascii(GH_FLOW_HOOK, bash_payload(command)), (EXIT_SUCCESS, "{}\n", ""))

    def test_aws_guard(self) -> None:
        returncode, stdout, stderr = self.run_ascii(AWS_GUARD_HOOK, bash_payload("echo 日本語 && terraform apply"))
        self.assertEqual(returncode, EXIT_DENY)
        self.assertEqual(stdout, "")
        self.assertIn("AWS を変更する操作", stderr)
        allow = self.run_ascii(AWS_GUARD_HOOK, bash_payload("echo 日本語 && terraform plan"))
        self.assertEqual(allow, (EXIT_SUCCESS, "", ""))

    def test_read_labels(self) -> None:
        self.write_file(self.project, LABELS_PATH, LABELS_TABLE)
        run = run_script(READ_LABELS_SCRIPT, cwd=self.project, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertIn("ドキュメント", run.stdout)
        failed = run_script(
            READ_LABELS_SCRIPT,
            args=["存在しない.md"],
            cwd=self.project,
            env=ASCII_LOCALE_ENV,
            removed_env=ASCII_LOCALE_REMOVED,
        )
        self.assertEqual(failed.returncode, EXIT_FAILURE)
        self.assertIn("存在しない.md", failed.stderr)

    def test_gh_flow_japanese_branch(self) -> None:
        """git の出力 (日本語のブランチ名) を、ロケールに頼らず UTF-8 で読み、検査が落ちずに止める"""
        git = shutil.which("git")
        if git is None:
            self.skipTest("git がありません")
        env = child_env(self.project, None, ())
        for args in (
            ("init", "--quiet", f"--initial-branch={JAPANESE_BRANCH}"),
            (*GIT_IDENTITY, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", "init"),
        ):
            subprocess.run([git, *GIT_ISOLATION, *args], cwd=self.project, env=env, check=True)
        returncode, stdout, stderr = self.run_ascii(GH_FLOW_HOOK, bash_payload(PR_WITHOUT_HEAD))
        self.assertEqual((returncode, stderr), (EXIT_SUCCESS, ""))
        self.assertIn(repr(JAPANESE_BRANCH), deny_reason(json.loads(stdout)) or "")

    def test_gh_flow_in_japanese_dir(self) -> None:
        """日本語のディレクトリに入れたプラグインでも、止める文言に規約のパスを書ける

        ロケールが ASCII の Linux では、__file__ から作る規約のパスが surrogate の文字列になる。
        ファイルシステムの文字コードが常に UTF-8 の macOS では、surrogate にならないので、この状況は作れない
        """
        plugin = self.make_project() / JAPANESE_DIR_NAME / GH_FLOW_DIR.name
        shutil.copytree(GH_FLOW_DIR, plugin, ignore=shutil.ignore_patterns(*COPY_IGNORED))
        returncode, stdout, stderr = self.run_ascii(plugin / GH_FLOW_HOOK_PATH, bash_payload(JAPANESE_BAD_COMMIT))
        self.assertEqual((returncode, stderr), (EXIT_SUCCESS, ""))
        self.assertIn(f"{JAPANESE_DIR_NAME}/{GH_FLOW_DIR.name}/rules/", deny_reason(json.loads(stdout)) or "")


class LoneSurrogateTest(ProjectTestCase):
    """入力の JSON に単独の surrogate があっても落ちず、出力が正しい UTF-8 のまま判定を返す"""

    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def run_surrogate(self, hook: Path, command: str) -> Run:
        # ensure_ascii=True で \u エスケープにする。単独の surrogate は UTF-8 にできないため
        stdin = json.dumps(bash_payload(command)).encode("ascii")
        # run_script は stdout と stderr を厳密に UTF-8 として読むので、正しくない UTF-8 ならここで落ちる
        return run_script(hook, stdin, project=self.project)

    def test_aws_guard(self) -> None:
        for surrogate in LONE_SURROGATES:
            with self.subTest(surrogate=surrogate):
                run = self.run_surrogate(AWS_GUARD_HOOK, AWS_DENY_WITH_SURROGATE.format(surrogate))
                self.assertEqual(aws_guard_decision(run), DENY)
                self.assertIn(surrogate.encode("unicode_escape").decode("ascii"), run.stderr)

    def test_gh_flow(self) -> None:
        for surrogate in LONE_SURROGATES:
            with self.subTest(surrogate=surrogate):
                run = self.run_surrogate(GH_FLOW_HOOK, GH_FLOW_LONG_COMMIT.format(LONG_SUBJECT_TEXT, surrogate))
                self.assertEqual(gh_flow_decision(run), WARN)
                message = str(gh_flow_output(run).get("systemMessage"))
                self.assertIn(repr(surrogate)[1:-1], message)


class UndecodableArgumentTest(ProjectTestCase):
    """ファイルシステムの文字コードでデコードできない引数でも落ちず、元のバイト列のまま文言に書く"""

    def run_read_labels(self, env: dict[str, str], removed_env: tuple[str, ...]) -> subprocess.CompletedProcess[bytes]:
        # 引数をバイト列で渡し、出力もバイト列で比べる (UTF-8 でないバイトが、そのまま書き戻されるため)
        return subprocess.run(
            [sys.executable, str(READ_LABELS_SCRIPT), UNDECODABLE_ARG],
            capture_output=True,
            env=child_env(None, env, removed_env),
            cwd=self.make_project(),
            timeout=RUN_TIMEOUT_SECONDS,
            check=False,
        )

    def test_read_labels(self) -> None:
        # ロケールが UTF-8 の環境と ASCII の環境の両方で確かめる
        for env, removed_env in (({}, ()), (ASCII_LOCALE_ENV, ASCII_LOCALE_REMOVED)):
            with self.subTest(env=env):
                run = self.run_read_labels(env, removed_env)
                self.assertNotIn(TRACEBACK_MARKER, run.stderr)
                self.assertEqual(run.returncode, EXIT_FAILURE, run.stderr)
                self.assertIn(UNDECODABLE_ARG, run.stderr)
                self.assertIn("定義ファイルが見つかりません".encode(), run.stderr)


if __name__ == "__main__":
    unittest.main()
