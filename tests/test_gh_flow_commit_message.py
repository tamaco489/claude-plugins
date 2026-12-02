"""gh-flow のコミットメッセージの検査 (_commit_message.py) のテスト

Bash の git commit のメッセージを、プロジェクトのラベルの表 (labels.md) のスコープと照合して検査する。
止めるもの・通すもの・検査しないもの (メッセージを変えない commit、commit でないコマンド) を、表で確かめる。
"""

import unittest
from typing import Final

from _support import (
    ALLOW,
    COMMIT_CHECK,
    DENY,
    LABELS_PATH,
    WARN,
    ProjectTestCase,
    bash_payload,
    deny_reason,
    gh_flow_decision,
    gh_flow_output,
    run_check,
)

# 規約に合うメッセージ (subject と本文)
GOOD_SUBJECT: Final = "#12 feat: 検査を足す (repo)"
GOOD_BODY: Final = "何が問題だったか、どう変更したかを書く。"
GOOD: Final = f'-m "{GOOD_SUBJECT}" -m "{GOOD_BODY}"'

# git commit -m "$(cat <<'EOF' ... EOF\n)" の形で、message をヒアドキュメントで渡す
HEREDOC_COMMIT: Final = "git commit -m \"$(cat <<'EOF'\n{message}\nEOF\n)\""

# 規約に合うメッセージを渡す commit
ALLOW_CASES: Final = (
    f"git commit {GOOD}",
    f"git commit --message='{GOOD_SUBJECT}' --message '{GOOD_BODY}'",
    f'git commit -m "{GOOD_SUBJECT}\n\n{GOOD_BODY}\n\nCo-Authored-By: Claude <noreply@anthropic.com>"',
    f"git commit -am '{GOOD_SUBJECT}' -m '{GOOD_BODY}'",
    f"git --no-pager commit {GOOD}",
    f"git -C . commit {GOOD}",
    f'git -C "my dir" commit {GOOD}',
    f"git status && git commit {GOOD}",
    f"git add -A; git commit {GOOD} -- src",
    f"git commit {GOOD} \\\n  -- src",
    # git tag の -m は commit のメッセージではない
    f"git tag -m bad v1 && git commit {GOOD}",
    HEREDOC_COMMIT.format(message=f"{GOOD_SUBJECT}\n\n{GOOD_BODY}"),
    # <<- では、本文と終わりの行の先頭のタブを許す
    f"git commit -m \"$(cat <<-'EOF'\n\t{GOOD_SUBJECT}\n\n\t{GOOD_BODY}\n\tEOF\n)\"",
    # EOFX は終わりの行ではない (終わりと取り違えると本文が無くなって止まる)
    HEREDOC_COMMIT.format(message=f"{GOOD_SUBJECT}\nEOFX\n\n{GOOD_BODY}"),
    # 本文に bad な git commit を含むヒアドキュメントは、命令ではない
    f"cat <<'EOF' > notes.md\ngit commit -m bad\nEOF\ngit commit {GOOD}",
    # commit の後ろのコマンドのヒアドキュメントは、メッセージではない (本文の hello を subject と取り違えない)
    f"git commit {GOOD} && cat <<EOF > notes.txt\nhello\nEOF",
    f"git commit {GOOD}; cat <<'EOF' > notes.txt\nhello\nEOF",
    f"git commit {GOOD}\ncat <<EOF | tee notes.txt\nhello\nEOF",
    # -F - に渡すヒアドキュメントは、commit の引数の中なのでメッセージ
    f"git commit -F - <<'EOF'\n{GOOD_SUBJECT}\n\n{GOOD_BODY}\nEOF",
)

# 規約に合わない commit
DENY_CASES: Final = (
    "git commit -m bad",
    "git commit -m 'feat: 検査を足す' -m 本文",
    "git -C . commit -m bad",
    'git -C "my dir" commit -m bad',
    "git -c user.name=x commit -m bad",
    "git --git-dir=.git commit -m bad",
    "git --no-pager commit -m bad",
    # メッセージの中の -C や --no-edit は、検査しない形のオプションではない
    'git commit -m "-C HEAD を使う"',
    "git commit -m --no-edit",
    "git commit -m bad -m '--amend --no-edit'",
    # commit の前のほかのコマンドの -m は、commit のメッセージではない
    f"git tag -m '{GOOD_SUBJECT}' v1 && git commit -m bad",
    "git commit -am bad",
    "git commit -amfoo",
    "git commit --amend -m bad",
    "git commit --message=bad",
    "git commit -F- -m bad",
    "echo ok && git commit -m bad",
    "echo ok; git commit -m bad",
    "echo ok\ngit commit -m bad",
    "(git commit -m bad)",
    "git commit -m bad; echo ok",
    HEREDOC_COMMIT.format(message="bad"),
    f"git commit -m \"$(cat <<-'EOF'\n\tbad\n\n\t{GOOD_BODY}\n\tEOF\n)\"",
    # ヒアドキュメントの本文の後ろの、本物の commit
    f"cat <<'EOF' > notes.md\ngit commit {GOOD}\nEOF\ngit commit -m bad",
    # 後ろのコマンドに規約に合うヒアドキュメントがあっても、commit の -m を検査する
    f"git commit -m bad && cat <<'EOF' > notes.txt\n{GOOD_SUBJECT}\n\n{GOOD_BODY}\nEOF",
    "git commit -F - <<'EOF'\nbad\nEOF",
)

# メッセージを変えない、またはエディタで書くため検査しない commit
SKIP_CASES: Final = (
    "git commit",
    "git commit --amend",
    "git commit --amend --no-edit",
    "git commit --no-edit",
    "git commit -C HEAD",
    "git commit -c HEAD",
    "git commit --reuse-message=HEAD",
    "git commit --fixup HEAD",
    "git commit --fixup=HEAD",
    "git commit --squash HEAD",
    "git commit -m bad --fixup HEAD",
)

# commit でないコマンド (文字列の中に git commit を含むだけ)
NOT_COMMIT_CASES: Final = (
    'git log --grep "git commit"',
    'echo "git commit -m bad"',
    "echo 'git commit -m bad'",
    "git commit-tree HEAD^{tree} -m bad",
    "mygit commit -m bad",
    "cat <<'EOF' > f\ngit commit -m bad\nEOF",
    "cat <<EOF > f\n  git commit -m bad\nEOF",
)

# subject の文字数の目安 (rules/commit-subject.md)。これを超えると systemMessage で知らせる
MAX_SUBJECT_LEN: Final = 50


class CommitMessageTest(ProjectTestCase):
    """ラベルの表を置いたプロジェクトで、コミットのコマンドを検査する"""

    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def decision(self, command: str) -> str:
        return gh_flow_decision(run_check(COMMIT_CHECK, bash_payload(command), project=self.project))

    def reason(self, command: str) -> str:
        reason = deny_reason(gh_flow_output(run_check(COMMIT_CHECK, bash_payload(command), project=self.project)))
        if reason is None:
            self.fail(f"止まっていません: {command!r}")
        return reason

    def test_table(self) -> None:
        tables = (
            (ALLOW_CASES, ALLOW),
            (DENY_CASES, DENY),
            (SKIP_CASES, ALLOW),
            (NOT_COMMIT_CASES, ALLOW),
        )
        for commands, expected in tables:
            for command in commands:
                with self.subTest(command=command):
                    self.assertEqual(self.decision(command), expected)

    def test_reasons(self) -> None:
        """止める理由に、何が合わないかが書かれる"""
        cases = (
            # 本文が無い
            (f"git commit -m '{GOOD_SUBJECT}'", "本文がありません"),
            (f"git commit -m '{GOOD_SUBJECT}' -m 'Co-Authored-By: Claude <noreply@anthropic.com>'", "本文がありません"),
            # labels.md に無いスコープ
            (f"git commit -m '#12 feat: 検査を足す (unknown)' -m '{GOOD_BODY}'", "スコープ 'unknown'"),
            # 末尾の句点
            (f"git commit -m '#12 feat: 検査を足す。 (repo)' -m '{GOOD_BODY}'", "句点"),
            (f"git commit -m '#12 feat: add check. (repo)' -m '{GOOD_BODY}'", "句点"),
            # 未定義の type
            (f"git commit -m '#12 feature: 検査を足す (repo)' -m '{GOOD_BODY}'", "subject が規約に合っていません"),
            # Issue 番号が無い
            (f"git commit -m 'feat: 検査を足す (repo)' -m '{GOOD_BODY}'", "subject が規約に合っていません"),
            ("git commit -m ''", "コミットメッセージが空です"),
        )
        for command, expected in cases:
            with self.subTest(command=command):
                self.assertIn(expected, self.reason(command))

    def test_scope_directory_hint(self) -> None:
        """ラベルに無いスコープと同じ名前のディレクトリが直下にあれば、ラベルの追加を案内する"""
        (self.project / "api").mkdir()
        reason = self.reason(f"git commit -m '#12 feat: 検査を足す (api)' -m '{GOOD_BODY}'")
        self.assertIn("直下に api/ があります", reason)

    def test_long_subject(self) -> None:
        """subject が長いときは通すが、systemMessage で知らせる"""
        subject = f"#12 feat: {'あ' * MAX_SUBJECT_LEN} (repo)"
        command = f"git commit -m '{subject}' -m '{GOOD_BODY}'"
        run = run_check(COMMIT_CHECK, bash_payload(command), project=self.project)
        self.assertEqual(gh_flow_decision(run), WARN)
        self.assertIn(f"{len(subject)} 文字", str(gh_flow_output(run)["systemMessage"]))


class CommitMessageWithoutLabelsTest(ProjectTestCase):
    """ラベルの表が無い・読めないプロジェクト"""

    def run_commit(self, project_labels: str | bytes | None) -> str:
        project = self.make_project()
        if project_labels is not None:
            self.write_file(project, LABELS_PATH, project_labels)
        command = f"git commit {GOOD}"
        reason = deny_reason(gh_flow_output(run_check(COMMIT_CHECK, bash_payload(command), project=project)))
        if reason is None:
            self.fail("止まっていません")
        return reason

    def test_missing_labels(self) -> None:
        self.assertIn("/gh-flow:setup", self.run_commit(None))

    def test_unreadable_labels(self) -> None:
        cases: tuple[str | bytes, ...] = ("表の無いファイル\n", b"\xff\xfe\x00 not utf-8")
        for labels in cases:
            with self.subTest(labels=labels):
                self.assertIn("ラベルの表を読み取れませんでした", self.run_commit(labels))


if __name__ == "__main__":
    unittest.main()
