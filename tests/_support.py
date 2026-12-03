"""テストが共有する部品: hook とスクリプトを別のプロセスで実行し、判定を読む

hook は実際の使われ方と同じく、入力の JSON を標準入力に渡して別のプロセスで実行し、
終了コード・stdout・stderr で判定を確かめる (外から見た振る舞いのテスト)。

テストから import _support で読む。unittest の discover は、-t で渡したディレクトリ (tests/) を sys.path に足すため。
ファイル名が test で始まらないので、このファイル自体はテストとして集められない。
"""

import http.client
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Final, NamedTuple
from unittest import mock

REPO_ROOT: Final = Path(__file__).resolve().parent.parent

GH_FLOW_DIR: Final = REPO_ROOT / "plugins" / "gh-flow"
GH_FLOW_HOOKS_DIR: Final = GH_FLOW_DIR / "hooks"
# gh-flow の hook の入口。ツールに関係する検査をまとめて流す
GH_FLOW_HOOK: Final = GH_FLOW_HOOKS_DIR / "check.py"
READ_LABELS_SCRIPT: Final = GH_FLOW_DIR / "skills" / "sync-labels" / "scripts" / "read-labels.py"

# gh-flow の検査のモジュール。run_check で、入口を通さずに 1 つだけ流す
COMMIT_CHECK: Final = "_commit_message"
ISSUE_CHECK: Final = "_issue"
PR_CHECK: Final = "_pr"
SESSION_URL_CHECK: Final = "_session_url"

# 検査のモジュールを 1 つだけ、入口と同じ入出力 (read_payload で読み、emit で書く) で流すスクリプト。
# 引数は、モジュールを置いたディレクトリ (hooks/) とモジュールの名前
SINGLE_CHECK_SCRIPT: Final = """
import importlib
import sys

sys.path.insert(0, sys.argv[1])
from _github_rules import ALLOW, emit, read_payload

check = importlib.import_module(sys.argv[2]).check
payload = read_payload()
if payload is None:
    sys.exit(emit(ALLOW))
sys.exit(emit(check(payload)))
"""
# python の、文字列をスクリプトとして実行するオプション
PYTHON_COMMAND_OPTION: Final = "-c"
# python の、標準入力からスクリプトを読む引数
PYTHON_STDIN_SCRIPT: Final = "-"

AWS_GUARD_DIR: Final = REPO_ROOT / "plugins" / "aws-guard"
AWS_GUARD_HOOKS_DIR: Final = AWS_GUARD_DIR / "hooks"
AWS_GUARD_HOOK: Final = AWS_GUARD_HOOKS_DIR / "block-aws-changes.py"

# プラグインの hook の設定
HOOKS_JSON_PATH: Final = Path("hooks") / "hooks.json"

# CI の道具の脆弱性を調べるスクリプトと、それらが共有する部品 (_vulns.py) を置いたディレクトリ
SCRIPTS_DIR: Final = REPO_ROOT / "scripts"
VULNS_SCRIPT: Final = SCRIPTS_DIR / "check-python-vulns.py"
NPM_VULNS_SCRIPT: Final = SCRIPTS_DIR / "check-npm-vulns.py"

# scripts/ のスクリプトを読み込み、通信を止めてから、差し替えのコード (run_script_main の fakes) を流すスクリプト。
# 引数は scripts/ とスクリプトのパス。読み込んだモジュールは script という名前で、fakes の中から使える
SCRIPT_MAIN_RUNNER: Final = """
import importlib.util
import sys
import urllib.request

sys.path.insert(0, sys.argv[1])


def refuse_network(*args, **kwargs):
    raise AssertionError("通信しようとしました")


urllib.request.OpenerDirector.open = refuse_network
spec = importlib.util.spec_from_file_location("script", sys.argv[2])
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)
"""
SCRIPT_MAIN_CALL: Final = "\nsys.exit(script.main())\n"
# ロケールが ASCII の環境を作る環境変数。標準出力と標準エラーが ASCII になる
ASCII_LOCALE_ENV: Final = {"LC_ALL": "C", "LANG": "C", "PYTHONIOENCODING": "ascii", "PYTHONUTF8": "0"}

# プロジェクトのルートを hook に渡す環境変数
PROJECT_DIR_ENV: Final = "CLAUDE_PROJECT_DIR"
# 親のプロセス (pre-commit) が git に渡す環境変数。テストの git や hook が、このリポジトリの index を触らないよう外す
GIT_ENV_PREFIX: Final = "GIT_"

# 1 回の実行を待つ上限 (秒)。hook が止まらなくなったとき、テスト全体を止めないため
RUN_TIMEOUT_SECONDS: Final = 60

# hook の終了コード: 0 は通す (gh-flow は止めるときも 0 で、判定は stdout の JSON)、2 は止める (aws-guard)
EXIT_SUCCESS: Final = 0
EXIT_FAILURE: Final = 1
EXIT_DENY: Final = 2

# 判定の種類。表の期待する結果に書く
ALLOW: Final = "allow"
DENY: Final = "deny"
# 通すが、systemMessage で補足を見せる (gh-flow のコミットメッセージの subject が長いとき)
WARN: Final = "warn"

# hook の入力の tool_name
BASH_TOOL: Final = "Bash"

# aws-guard が止めるときの、stderr の文言に含まれる語
AWS_GUARD_MARKER: Final = "aws-guard"

# 止める文言に入れる外の値を切る長さ (文字数) と、切ったことを示す、repr の後ろの印。
# gh-flow の _github_rules.quote_value と aws-guard の _aws_guard.quote_value の両方がこの値を使う
MAX_QUOTED_CHARS: Final = 200
TRUNCATED_MARK: Final = "…"
# 切ることを確かめるために渡す、長い値の長さ (文字数)
LONG_VALUE_CHARS: Final = 100_000
# 長い値を渡したときの、文言の全体の長さの上限 (値を切った分と、決まった文言の分。大きめに取る)
MAX_TRUNCATED_OUTPUT_CHARS: Final = 1_000

# プロジェクトに置く、gh-flow のラベルの表と設定、aws-guard の設定
LABELS_PATH: Final = Path(".claude/rules/github/labels.md")
GH_FLOW_CONFIG_PATH: Final = Path(".claude/gh-flow.json")
AWS_GUARD_CONFIG_PATH: Final = Path(".claude/aws-guard.json")

# テストのラベルの表。スコープの候補は repo、claude、docs
LABELS_TABLE: Final = """# ラベル

| ラベル   | 色        | 対象スコープ                                  |
| -------- | --------- | --------------------------------------------- |
| `repo`   | `#0E8A16` | リポジトリ全体 (`docs/` 配下)                 |
| `claude` | `#f49c51` | Claude Code の設定 (`CLAUDE.md`、`.claude/`) |
| `docs`   | `#0075ca` | ドキュメント                                  |
"""


class Run(NamedTuple):
    """別のプロセスで実行した結果"""

    returncode: int
    stdout: str
    stderr: str
    # 実行にかかった時間 (秒)。プロセスの起動を含む
    elapsed: float


def child_env(project: Path | None, overrides: Mapping[str, str] | None, removed: Sequence[str]) -> dict[str, str]:
    """子のプロセスに渡す環境変数を作る

    Claude Code の中や pre-commit から流しても結果が変わらないよう、
    CLAUDE_PROJECT_DIR と GIT_ で始まるものは引き継がない。
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key != PROJECT_DIR_ENV and not key.startswith(GIT_ENV_PREFIX) and key not in removed
    }
    if project is not None:
        env[PROJECT_DIR_ENV] = str(project)
    env.update(overrides or {})
    return env


def run_process(
    argv: Sequence[str],
    stdin: bytes = b"",
    *,
    project: Path | None = None,
    env: Mapping[str, str] | None = None,
    removed_env: Sequence[str] = (),
    cwd: Path | None = None,
) -> Run:
    """コマンドを別のプロセスで実行する

    カレントディレクトリは、指定が無ければプロジェクトのルート (実際の hook と同じく、利用者のプロジェクト)。
    """
    start = time.perf_counter()
    completed = subprocess.run(
        list(argv),
        input=stdin,
        capture_output=True,
        env=child_env(project, env, removed_env),
        cwd=cwd or project,
        timeout=RUN_TIMEOUT_SECONDS,
        # 終了コードは呼び出し側で確かめる
        check=False,
    )
    elapsed = time.perf_counter() - start
    return Run(
        returncode=completed.returncode,
        # 出力は UTF-8 のはず。違えば例外になり、テストが落ちる
        stdout=completed.stdout.decode("utf-8"),
        stderr=completed.stderr.decode("utf-8"),
        elapsed=elapsed,
    )


def run_script(
    script: Path,
    stdin: bytes = b"",
    *,
    project: Path | None = None,
    args: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    removed_env: Sequence[str] = (),
    cwd: Path | None = None,
) -> Run:
    """スクリプトを、テストを流している Python (CI と同じ MIN_PYTHON) の別のプロセスで実行する"""
    argv = [sys.executable, str(script), *args]
    return run_process(argv, stdin, project=project, env=env, removed_env=removed_env, cwd=cwd)


def run_python_code(code: str, args: Sequence[str], *, env: Mapping[str, str] | None = None) -> Run:
    """Python のコードを、標準入力から読ませて別のプロセスで流す

    -c の引数で渡さないのは、Linux でロケールが ASCII のとき、引数の日本語が surrogate になり、
    Python がコマンドを読めずに落ちるため (macOS は引数を常に UTF-8 で読むので、手元では再現しない)。
    標準入力から読むコードは、ロケールに関係なく UTF-8 のソースとして読まれる。
    """
    argv = [sys.executable, PYTHON_STDIN_SCRIPT, *args]
    return run_process(argv, code.encode("utf-8"), env=env, cwd=SCRIPTS_DIR)


def run_script_main(script: Path, fakes: str, *, env: Mapping[str, str] | None = None) -> Run:
    """scripts/ のスクリプトの main を、別のプロセスで流す

    通信は止め、fakes (script のモジュールの関数を差し替える Python のコード) を流してから main を呼ぶ。
    ロケールなど、プロセスの外の条件で振る舞いが変わるものを確かめるため。
    """
    code = SCRIPT_MAIN_RUNNER + fakes + SCRIPT_MAIN_CALL
    return run_python_code(code, [str(SCRIPTS_DIR), str(script)], env=env)


def encode_payload(payload: object) -> bytes:
    """hook の入力を、Claude Code と同じく UTF-8 の JSON にする"""
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def run_hook(
    script: Path,
    payload: object,
    *,
    project: Path | None = None,
    env: Mapping[str, str] | None = None,
    removed_env: Sequence[str] = (),
    cwd: Path | None = None,
) -> Run:
    """hook に入力の JSON を標準入力で渡して実行する"""
    return run_script(script, encode_payload(payload), project=project, env=env, removed_env=removed_env, cwd=cwd)


def run_check(
    module: str,
    payload: object,
    *,
    project: Path | None = None,
    cwd: Path | None = None,
) -> Run:
    """gh-flow の検査のモジュールを 1 つだけ、入口 (check.py) と同じ入出力で、別のプロセスで流す

    入口は、ツールに関係する検査をすべて流して判定をつなぐ。検査ごとの規約を確かめるテストは、こちらで 1 つだけ流す。
    """
    argv = [sys.executable, PYTHON_COMMAND_OPTION, SINGLE_CHECK_SCRIPT, str(GH_FLOW_HOOKS_DIR), module]
    return run_process(argv, encode_payload(payload), project=project, cwd=cwd)


def tool_payload(tool: str, tool_input: object) -> dict[str, object]:
    """PreToolUse の hook の入力を作る"""
    return {"tool_name": tool, "tool_input": tool_input}


def bash_payload(command: str) -> dict[str, object]:
    """Bash のツールの入力を作る"""
    return tool_payload(BASH_TOOL, {"command": command})


def gh_flow_output(run: Run) -> dict[str, object]:
    """gh-flow の hook の出力の JSON を読む。終了コードが 0 でない・JSON でない・stderr があるときは失敗にする"""
    if run.returncode != EXIT_SUCCESS or run.stderr:
        raise AssertionError(f"hook が正常に終わっていません: {run.returncode} {run.stderr!r}")
    output = json.loads(run.stdout)
    if not isinstance(output, dict):
        raise AssertionError(f"出力が JSON の辞書ではありません: {run.stdout!r}")
    return output


def deny_reason(output: Mapping[str, object]) -> str | None:
    """gh-flow の出力から、止める理由を返す。止めていなければ None"""
    specific = output.get("hookSpecificOutput")
    if not isinstance(specific, dict) or specific.get("permissionDecision") != DENY:
        return None
    reason = specific.get("permissionDecisionReason")
    return reason if isinstance(reason, str) else ""


def gh_flow_decision(run: Run) -> str:
    """gh-flow の hook の判定 (ALLOW、DENY、WARN) を返す"""
    output = gh_flow_output(run)
    if deny_reason(output) is not None:
        return DENY
    if "systemMessage" in output:
        return WARN
    if output:
        raise AssertionError(f"想定外の出力です: {run.stdout!r}")
    return ALLOW


def aws_guard_decision(run: Run) -> str:
    """aws-guard の hook の判定 (ALLOW、DENY) を返す。止めるのは終了コード 2 と stderr の文言"""
    if run.returncode == EXIT_SUCCESS and not run.stdout and not run.stderr:
        return ALLOW
    if run.returncode == EXIT_DENY and AWS_GUARD_MARKER in run.stderr:
        return DENY
    raise AssertionError(f"想定外の結果です: {run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}")


class ProjectTestCase(unittest.TestCase):
    """テストごとに、一時的なプロジェクトのルートを作るテスト"""

    def make_project(self) -> Path:
        """空のプロジェクトのルートを作る。テストが終わると消える"""
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write_file(self, root: Path, path: Path, content: str | bytes) -> Path:
        """プロジェクトにファイルを置く。親のディレクトリも作る"""
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
            return target
        target.write_text(content, encoding="utf-8")
        return target

    def make_labeled_project(self) -> Path:
        """gh-flow のラベルの表を置いたプロジェクトを作る"""
        root = self.make_project()
        self.write_file(root, LABELS_PATH, LABELS_TABLE)
        return root


def load_script_module(name: str, script: Path) -> ModuleType:
    """scripts/ のスクリプトを、モジュールとして読み込む

    ファイル名にハイフンがあり import 文で読めないため、パスから読み込む。
    スクリプトは同じディレクトリの部品 (_vulns.py) を import するので、直接実行したときと同じく sys.path に足す。

    読み込んだモジュールは sys.modules に name で入れ、同じ name で 2 回目に呼ばれたら同じものを返す。
    部品 (_vulns.py) を name="_vulns" で読むと、スクリプトが import する _vulns と同じものになり、
    テストが部品の関数や定数を差し替えると、スクリプトの側にも効く。
    """
    loaded = sys.modules.get(name)
    if loaded is not None:
        if Path(getattr(loaded, "__file__", "")).resolve() != script.resolve():
            raise ImportError(f"{name} は別のファイルとして読み込み済みです: {loaded!r}")
        return loaded
    if str(SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(SCRIPTS_DIR))
    spec = importlib.util.spec_from_file_location(name, script)
    if spec is None or spec.loader is None:
        raise ImportError(f"読み込めません: {script}")
    module = importlib.util.module_from_spec(spec)
    # 実行する前に入れる (importlib のドキュメントの、ファイルから読み込む手順と同じ)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


# FakeResponse が、応答の URL (リダイレクトの後の URL) として返す既定の値
FAKE_RESPONSE_URL: Final = "https://example.invalid/"


class FakeResponse:
    """OpenerDirector.open が返す応答の代わり。with で使い、read で本文を、geturl で応答の URL を返す"""

    def __init__(self, body: object, url: str = FAKE_RESPONSE_URL) -> None:
        # bytes はそのまま本文にする (JSON でない本文や、決まった大きさの本文を作るため)
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.url = url

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            return self.body
        return self.body[:size]

    def geturl(self) -> str:
        return self.url


# 途中で切れた応答の、読めた部分と、残りのバイト数
TRUNCATED_PARTIAL: Final = b'{"vu'
TRUNCATED_REMAINING: Final = 100
# TruncatedResponse が出す例外の文言。テストの期待値は、ここから組み立てる
TRUNCATED_REASON: Final = str(http.client.IncompleteRead(TRUNCATED_PARTIAL, TRUNCATED_REMAINING))


class TruncatedResponse(FakeResponse):
    """本文が途中で切れた応答。read で http.client.IncompleteRead を出す (接続が途中で切れたとき)"""

    def __init__(self) -> None:
        super().__init__(TRUNCATED_PARTIAL)

    def read(self, size: int = -1) -> bytes:
        raise http.client.IncompleteRead(TRUNCATED_PARTIAL, TRUNCATED_REMAINING)


def refuse_network(*args: object, **kwargs: object) -> None:
    """テストの中で、差し替えていない通信が呼ばれたら失敗にする"""
    raise AssertionError(f"テストの中で通信しようとしました: {args}")


class NetworkFreeTestCase(ProjectTestCase):
    """通信しないテスト。差し替え忘れで本当に通信しないよう、通信を常に失敗させる

    urlopen も、build_opener で作った opener も、OpenerDirector.open で送るので、そこを差し替える。
    応答を作るテストも、OpenerDirector.open を差し替える (self を受けない Mock なので、args[0] が要求になる)。
    """

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(urllib.request.OpenerDirector, "open", refuse_network))
