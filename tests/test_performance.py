"""以前に、入力の長さの 2 乗以上で遅かった入力 (数十〜数百 KB) が、極端に遅くならないことのテスト

hook は Bash を実行するたびに動くため、遅いと Claude の作業全体が止まる (aws-guard は 10 秒で打ち切られる)。
scripts/check-npm-vulns.py の、注釈と版の変数を読む正規表現もここで測る (読むのはリポジトリのファイルだが、
書き誤りで長い行ができても、週に 1 回の検査が止まらないようにする)。
環境で揺れても落ちないよう、比例しているかではなく、上限 (TIME_LIMIT_SECONDS) 以内に終わることだけを確かめる。
2 乗で遅くなる処理なら、この長さの入力では上限を大きく超える。
"""

import contextlib
import time
import unittest
from typing import Final

from _support import (
    AWS_GUARD_HOOK,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GH_FLOW_HOOK,
    LABELS_PATH,
    NPM_VULNS_SCRIPT,
    READ_LABELS_SCRIPT,
    ProjectTestCase,
    Run,
    aws_guard_decision,
    bash_payload,
    gh_flow_decision,
    load_script_module,
    run_hook,
    run_script,
)

npm_vulns = load_script_module("check_npm_vulns_performance", NPM_VULNS_SCRIPT)

# 1 回の実行 (プロセスの起動を含む) の上限 (秒)。通常は 0.1 秒ほどで終わる
TIME_LIMIT_SECONDS: Final = 5.0

# 繰り返しの回数。入力が数十〜数百 KB になるようにする
REPEAT: Final = 20_000
LONG_REPEAT: Final = 100_000
# 1 つの長い字句の長さ。字句を 1 文字ずつ文字列につなぐと 2 乗で遅くなるもの (shlex) を見つけるため、
# 入力を MB 単位にする (2 乗なら 2 MB で数十秒かかる)
HUGE_REPEAT: Final = 1_000_000
# gh-flow の、コマンドの引数の長い字句の長さ (2 乗なら 1 MB で十数秒かかる)
GH_FLOW_REPEAT: Final = 500_000

# Bash のコマンドとして渡す、遅くなりやすい入力
SLOW_COMMANDS: Final = {
    # 閉じていないヒアドキュメントの開始が続く (開始ごとに後ろの行を読み直すと 2 乗)
    "unclosed heredocs": "cat <<EOF\n" * REPEAT,
    "unclosed heredocs with different words": "".join(f"cat <<EOF{i}\n" for i in range(REPEAT)),
    "unclosed heredocs on one line": "cat <<EOF " * REPEAT,
    # 空行が続く (行の先頭の空白に改行を含めると、改行ごとに残りを読み直す)
    "empty lines": "\n" * LONG_REPEAT,
    "blank lines": " \n" * LONG_REPEAT,
    # git の前置オプションの読み方が組み合わせで増える
    "git -C -C": f"git {'-C ' * REPEAT}commit -m bad",
    "git -C -C without commit": f"git {'-C ' * REPEAT}",
    "git -c -c": f"git {'-c ' * REPEAT}x",
    # ( ごとに後ろを読み直す
    "(git -a": "(git -a" * REPEAT,
    "git commit with many words": f"git commit -m bad {'a ' * LONG_REPEAT}",
    # commit の後ろのコマンドに、ヒアドキュメントが続く (commit の引数の中かを、ヒアドキュメントごとに調べ直さない)
    "heredocs after git commit": "git commit -m bad && " + "cat <<EOF > f\nhello\nEOF\n" * REPEAT,
    "heredoc placeholders in git commit": "git commit -m bad " + "<<EOF " * REPEAT + "\n" + "EOF\n" * REPEAT,
    # 行の継続 (行末の \) が続く論理行に、ヒアドキュメントの開始が並ぶ (継続ごとに論理行を読み直さない)
    "line continuations": "\\\n" * LONG_REPEAT,
    "heredocs on continued lines": "cat <<EOF \\\n" * REPEAT + "EOF\n" * REPEAT,
    "unclosed heredocs on continued lines": "git commit -m bad <<EOF \\\n" * REPEAT,
    "long backslash run before newline": "cat <<EOF " + "\\" * (HUGE_REPEAT + 1) + "\nEOF\n",
    # aws-guard: docker のグローバルオプションが続く
    "docker global options": "docker " + "-H h " * LONG_REPEAT + "push img",
    # aws-guard: 閉じていないコマンド置換と、括弧・バッククォート・クォートの連続
    "unclosed $( in double quotes": f'echo "{"$(" * REPEAT}',
    "unclosed backtick": "`" * (REPEAT * 2 + 1),
    "unclosed backticks with text": "a` " * REPEAT,
    "parentheses": "(" * LONG_REPEAT,
    "nested substitutions": f"{'echo "$(' * REPEAT}terraform plan{')"' * REPEAT}",
    "backslashes": "\\" * LONG_REPEAT,
    "unclosed quote": f"echo '{'a' * LONG_REPEAT}",
    # aws-guard: クォートの中の長い字句 (改行や \x が続く)。字句を 1 文字ずつ文字列につなぐと 2 乗
    "newlines in single quotes": "echo '" + "\n" * HUGE_REPEAT + "'",
    "newlines in double quotes": 'echo "' + "\n" * HUGE_REPEAT + '"',
    "backslash-x in single quotes": "echo '" + "\\x" * HUGE_REPEAT + "'",
    "backslash-x in double quotes": 'echo "' + "\\x" * HUGE_REPEAT + '"',
    "backslash-x without quotes": "echo " + "\\x" * HUGE_REPEAT,
    # gh-flow: 検査するコマンドの引数の長い字句 (コミットメッセージ、PR の本文、gh pr comment の本文)
    "long commit message": "git commit -m '" + "\\x" * GH_FLOW_REPEAT + "'",
    "long commit message with newlines": 'git commit -m "' + "\n" * GH_FLOW_REPEAT + '"',
    "long gh pr create body": "gh pr create --title t --head feature/issue-1/x --body '" + "\\x" * GH_FLOW_REPEAT + "'",
    "long gh issue create body": "gh issue create --title t --body '" + "\\x" * GH_FLOW_REPEAT + "'",
    "long gh pr comment body": "gh pr comment 1 --body '" + "\\x" * GH_FLOW_REPEAT + "'",
    # 入れ子と前置きの連続
    "eval chain": "eval " * REPEAT + "terraform apply",
    "bash -c chain": "bash -c " * REPEAT,
    "find -exec chain": "find . -exec " * REPEAT,
    "prefix chain": "timeout 10 sudo -u root env A=b " * REPEAT + "terraform plan",
    "heredoc to shell": "bash <<EOF\n" + "echo ok\n" * REPEAT + "EOF",
    "separators": "terraform plan; " * REPEAT,
}

# ラベルの表の、空白だらけの行 (正規表現で空白を外すと、空白の数の 2 乗で一致を試す)
SLOW_LABEL_LINES: Final = {
    "spaces before the end": "| `repo` | `#ffffff` |" + " " * LONG_REPEAT + "x",
    "spaces without the end": "| `repo` | `#ffffff` | x" + " " * LONG_REPEAT + "x",
    "spaces between pipes": "|" + " " * LONG_REPEAT + "|",
    "many short rows": "| `repo` | `#ffffff` |   |\n" * REPEAT,
}

NPM_ANNOTATION: Final = "# renovate: datasource=npm depName=prettier"
# 注釈と版の変数の正規表現 (Renovate と同じもの) と、読めない注釈を探す処理が遅くなりやすい入力
# (空白や区切りの長い並び、閉じていないクォート)。どれも版の変数として読めず ValueError になるか、何も読まない
SLOW_ANNOTATIONS: Final = {
    "spaces after depName": f'{NPM_ANNOTATION}{" " * LONG_REPEAT}x\nX_VERSION="1.0.0"',
    "spaces in datasource": f"# renovate: datasource={'a' * LONG_REPEAT} \n" * 2,
    "long depName without newline": f"{NPM_ANNOTATION}{'a' * LONG_REPEAT}",
    "unclosed shell quote": f'{NPM_ANNOTATION}\nX_VERSION="{"1" * LONG_REPEAT}',
    "many unclosed shell quotes": f'{NPM_ANNOTATION}\nX_VERSION="1\n' * REPEAT,
    "unclosed shell quotes without the end": f'{NPM_ANNOTATION}\nX_VERSION="' + f"1\n{NPM_ANNOTATION}\n" * REPEAT,
    "yaml spaces": f"{NPM_ANNOTATION}\nX_VERSION:{' ' * LONG_REPEAT}1{' ' * LONG_REPEAT}2",
    "long variable": f"{NPM_ANNOTATION}\n{'A' * LONG_REPEAT}",
    "blank lines after annotation": f"{NPM_ANNOTATION}" + "\n \t" * LONG_REPEAT,
    "annotations on one line": f"{NPM_ANNOTATION} " * REPEAT,
    "many annotations": f"{NPM_ANNOTATION}\n" * LONG_REPEAT,
    "spaces before annotation": " " * LONG_REPEAT + "#",
}

# 規約に合うコミット。ラベルの表を読むところまで進ませる
GOOD_COMMIT: Final = "git commit -m '#1 feat: 検査を足す (repo)' -m '本文'"


class PerformanceTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def assert_fast(self, name: str, result: Run) -> None:
        self.assertLess(result.elapsed, TIME_LIMIT_SECONDS, f"{name}: {result.elapsed:.2f} 秒")

    def test_gh_flow(self) -> None:
        for name, command in SLOW_COMMANDS.items():
            with self.subTest(name=name):
                result = run_hook(GH_FLOW_HOOK, bash_payload(command), project=self.project)
                # 落ちていない (判定を読める) ことも確かめる
                gh_flow_decision(result)
                self.assert_fast(name, result)

    def test_aws_guard(self) -> None:
        for name, command in SLOW_COMMANDS.items():
            with self.subTest(name=name):
                result = run_hook(AWS_GUARD_HOOK, bash_payload(command), project=self.project)
                aws_guard_decision(result)
                self.assert_fast(name, result)

    def test_labels(self) -> None:
        """空白だらけの行を含むラベルの表を、コミットの hook と read-labels.py が読む"""
        for name, line in SLOW_LABEL_LINES.items():
            labels = self.write_file(self.project, LABELS_PATH, f"| `repo` | `#ffffff` | x |\n{line}\n")
            with self.subTest(hook=GH_FLOW_HOOK.name, name=name):
                result = run_hook(GH_FLOW_HOOK, bash_payload(GOOD_COMMIT), project=self.project)
                gh_flow_decision(result)
                self.assert_fast(name, result)
            with self.subTest(script=READ_LABELS_SCRIPT.name, name=name):
                result = run_script(READ_LABELS_SCRIPT, args=[str(labels)], cwd=self.project)
                self.assertIn(result.returncode, (EXIT_SUCCESS, EXIT_FAILURE), result.stderr)
                self.assert_fast(name, result)


class NpmAnnotationPerformanceTest(unittest.TestCase):
    def test_slow_inputs(self) -> None:
        """注釈と版の変数を読む処理が、長い入力で極端に遅くならない (シェルと YAML の両方の形で読む)"""
        patterns = {"shell": npm_vulns.SHELL_VERSION_ANNOTATION, "yaml": npm_vulns.YAML_VERSION_ANNOTATION}
        for name, text in SLOW_ANNOTATIONS.items():
            for form, pattern in patterns.items():
                with self.subTest(name=name, form=form):
                    start = time.perf_counter()
                    with contextlib.suppress(ValueError):
                        npm_vulns.parse_annotations("x", text, pattern)
                    elapsed = time.perf_counter() - start
                    self.assertLess(elapsed, TIME_LIMIT_SECONDS, f"{name} ({form}): {elapsed:.2f} 秒")


if __name__ == "__main__":
    unittest.main()
