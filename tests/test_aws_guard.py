"""aws-guard の block-aws-changes.py のテスト

Bash のコマンドと AWS MCP の run_script のうち、AWS を変更する操作を止める (終了コード 2)。
読み取りと、文章の中の語 (コミットメッセージ、クォート、シェルに渡さないヒアドキュメント) は通す。
入れ子 (bash -c、eval、コマンド置換、find -exec、シェルに渡すヒアドキュメント) は 3 段まで調べる。
"""

import shlex
import unittest
from typing import Final

from _support import (
    ALLOW,
    AWS_GUARD_CONFIG_PATH,
    AWS_GUARD_HOOK,
    DENY,
    LONG_VALUE_CHARS,
    MAX_QUOTED_CHARS,
    MAX_TRUNCATED_OUTPUT_CHARS,
    TRUNCATED_MARK,
    ProjectTestCase,
    aws_guard_decision,
    bash_payload,
    run_hook,
    tool_payload,
)

# 止める文言の改行の数 (止めた操作の行と、依頼の行の末尾)
DENY_MESSAGE_NEWLINES: Final = 2

# 設定 (.claude/aws-guard.json) に関係なく止めるもの
DENY_COMMANDS: Final = (
    # terraform / tofu
    "terraform apply",
    "terraform apply -auto-approve",
    "terraform -chdir=infra apply",
    "terraform destroy",
    "terraform import aws_s3_bucket.b b",
    "terraform taint aws_instance.a",
    "terraform untaint aws_instance.a",
    "terraform force-unlock 1234",
    "tofu apply",
    "tofu destroy",
    "terraform state rm aws_instance.a",
    "terraform state mv a b",
    "terraform state push state.json",
    "terraform state replace-provider a b",
    "/usr/local/bin/terraform apply",
    # cdk / sam
    "cdk deploy",
    "cdk deploy --all",
    "cdk destroy",
    "cdk bootstrap",
    "sam deploy",
    "sam delete",
    "sam sync --watch",
    # docker push
    "docker push repo/app:1",
    "docker image push repo/app:1",
    # 値を取るグローバルオプション (とその値) を読み飛ばしてから push を見る
    "docker --context prod push img",
    "docker -c prod push img",
    "docker --context=prod push img",
    "docker -H tcp://h push img",
    "docker --host unix:///var/run/docker.sock image push img",
    "docker -l debug image push img",
    "docker --log-level=debug push img",
    "docker --config /tmp/cfg push img",
    "docker --tlsverify --tlscacert ca.pem --tlscert c.pem --tlskey k.pem -H tcp://h:2376 push img",
    "docker -D push img",
    # 長いオプションは、短いオプションの束として読まない (--experimental の末尾の l を -l と読むと push を見落とす)
    "docker --experimental push img",
    # 短いオプションの束。最後の -c が値を取るので、次の語が値になる。束の後ろのオプションも読み飛ばす
    "docker -Dc prod push img",
    "docker -Dl debug -c prod push img",
    "docker -Dcprod -l debug image push img",
    # aws CLI の読み取り以外
    "aws s3 rm s3://b/x",
    "aws s3 cp a s3://b/a",
    "aws ec2 terminate-instances --instance-ids i-1",
    "aws iam create-user --user-name x",
    "aws dynamodb put-item --table-name t --item {}",
    "aws --region us-east-1 s3 rm s3://b/x",
    "aws --profile dev --debug lambda update-function-code --function-name f",
    "aws --region=us-east-1 sqs purge-queue --queue-url u",
    # 区切りの後ろ
    "terraform plan && terraform apply",
    "terraform plan; terraform apply",
    "terraform plan | terraform apply",
    "terraform plan || terraform apply",
    "terraform plan & terraform apply",
    "(cd infra && terraform apply)",
    "terraform plan\nterraform apply",
    "echo ok\n\n  aws s3 rm s3://b/x",
    # バッククォートとダブルクォートの中の $(...)
    "echo `terraform apply`",
    'echo "`aws s3 rm s3://b/x`"',
    "echo `echo \\`terraform apply\\``",
    'echo "$(terraform apply)"',
    'echo "result: $(aws s3 rm s3://b/x | tee log)"',
    "echo $(terraform apply)",
    # eval
    "eval 'terraform apply'",
    'eval "aws s3 rm s3://b/x"',
    "eval terraform apply",
    "eval terraform 'apply'",
    # find の -exec / -execdir / -ok / -okdir
    "find . -name '*.tf' -exec terraform apply \\;",
    "find . -execdir aws s3 rm s3://b/{} \\;",
    "find . -ok terraform destroy ';'",
    'find . -okdir terraform destroy ";"',
    "find . -exec aws s3 rm s3://b/{} +",
    "find . -exec cat {} \\; -exec terraform apply \\;",
    # シェルに渡すヒアドキュメントとヒアストリング
    "bash <<EOF\nterraform apply\nEOF",
    "sh -s <<'EOF'\necho ok\naws s3 rm s3://b/x\nEOF",
    "zsh <<-EOF\n\tterraform apply\n\tEOF",
    'bash <<< "terraform apply"',
    "bash <<<'terraform apply'",
    'bash <<<"terraform apply"',
    # bash -c とまとめた形
    "bash -c 'terraform apply'",
    "bash -lc 'terraform apply'",
    'sh -ec "aws s3 rm s3://b/x"',
    "zsh -c 'cd infra && terraform apply'",
    "bash -c 'bash -c \"terraform apply\"'",
    # 前置き
    "AWS_PROFILE=dev terraform apply",
    "env AWS_PROFILE=dev terraform apply",
    "env -u AWS_PROFILE terraform apply",
    "/usr/bin/env terraform apply",
    "sudo terraform apply",
    "sudo -u root terraform apply",
    "sudo -- terraform apply",
    "timeout 10 terraform apply",
    "timeout -s KILL 10m terraform apply",
    "nice -n 5 terraform apply",
    "nohup terraform apply",
    "time terraform apply",
    "command terraform apply",
    "exec terraform apply",
    "xargs -n 1 aws s3 rm",
    "aws-vault exec prof -- terraform apply",
    "aws-vault exec prof terraform apply",
    "aws-vault exec --duration 1h prof -- aws s3 rm s3://b/x",
    "direnv exec . terraform apply",
    "direnv exec infra aws s3 rm s3://b/x",
    "timeout 10 sudo -u root env A=b terraform apply",
    # 終わりの行の無い << はヒアドキュメントではないので、後ろも調べる
    "cat <<EOF\nterraform apply",
    "echo '<<EOF' && terraform apply",
    # 終わりの行が EOFX は、EOF のヒアドキュメントを閉じない
    "cat <<EOF\nEOFX\nterraform plan\nEOF\nterraform apply",
)

# 通すもの (読み取りと、文章の中の語)
ALLOW_COMMANDS: Final = (
    "terraform plan",
    "terraform init -upgrade",
    "terraform fmt -recursive",
    "terraform validate",
    "terraform output -json",
    "terraform show",
    "terraform state list",
    "terraform state show aws_instance.a",
    "terraform -chdir=infra plan",
    "tofu plan",
    "tflint",
    "trivy config .",
    "cdk diff",
    "cdk synth",
    "sam build",
    "sam validate",
    "docker build -t app .",
    "docker images",
    "docker pull repo/app:1",
    # グローバルオプションの値が push という名前でも、サブコマンドは pull
    "docker --context push pull img",
    "docker -H tcp://h pull img",
    "docker -l debug image ls",
    "docker --config push build -t push .",
    # 束の途中の -c は、後ろの文字 (push) が値。サブコマンドは pull
    "docker -cpush pull img",
    # 束の途中の -c は、後ろの文字 (prod) が値で、次の語は値ではない。サブコマンドは image ls
    # (次の語も値として読み飛ばすと、ls push の push を docker push と取り違える)
    "docker -cprod image ls push",
    # SDK から直接 AWS を呼ぶ Python は、中身を調べない (README の「止められないもの」)
    "python3 -c \"import boto3; boto3.client('s3').delete_object(Bucket='b', Key='k')\"",
    "aws s3 ls",
    "aws s3 ls s3://b/",
    "aws ec2 describe-instances",
    "aws sts get-caller-identity",
    "aws --region us-east-1 ec2 describe-vpcs",
    "aws dynamodb scan --table-name t",
    "aws dynamodb query --table-name t",
    "aws logs tail /aws/lambda/f --follow",
    "aws help",
    "aws --version",
    "aws s3api head-object --bucket b --key k",
    "aws cloudformation wait stack-create-complete --stack-name s",
    # 読み取りの同じ形
    "eval 'terraform plan'",
    "bash -c 'terraform plan'",
    "bash -lc 'aws s3 ls'",
    "echo `terraform output -raw url`",
    'echo "$(aws sts get-caller-identity)"',
    "find . -name '*.tf' -exec cat {} \\;",
    "find . -exec terraform fmt {} +",
    "bash <<EOF\nterraform plan\nEOF",
    "bash <<< 'aws s3 ls'",
    "aws-vault exec prof -- aws s3 ls",
    "aws-vault exec prof -- terraform plan",
    "aws-vault list",
    "direnv exec . terraform plan",
    "timeout 10 terraform plan",
    "sudo -u root terraform plan",
    # 文章の中の語
    'git commit -m "terraform apply を止める"',
    "git commit -m 'aws s3 rm の説明' -m 'cdk deploy も'",
    "git commit -m 'use `terraform apply`'",
    "echo 'terraform apply'",
    'echo "terraform apply"',
    "echo terraform apply",
    "echo \\`terraform apply\\`",
    'echo "\\$(terraform apply)"',
    "echo '$(terraform apply)'",
    'grep -rn "aws s3 rm" .',
    "python3 -c \"print('terraform apply')\"",
    "cat <<EOF > notes.md\nterraform apply\naws s3 rm s3://b/x\nEOF",
    "cat <<'EOF' > notes.md\ndocker push app\nEOF\nterraform plan",
    "cat <<-EOF > notes.md\n\tterraform apply\n\tEOF",
    "gh pr create --title x --body 'terraform apply を止める'",
    # 中身が文字として書かれていないもの (判断できないので通す)
    'eval "$CMD"',
    'bash -c "$CMD"',
)

# AWS MCP の run_script に渡す Python と、期待する結果
RUN_SCRIPT_TOOL: Final = "mcp__aws-mcp__run_script"
BOTO3_CASES: Final = (
    ("call_boto3(service_name='s3', operation_name='ListBuckets')", ALLOW),
    ('call_boto3(service_name="ec2", operation_name = "DescribeInstances")', ALLOW),
    ("call_boto3(service_name='dynamodb', operation_name='Scan')", ALLOW),
    ("call_boto3(service_name='dynamodb', operation_name='Query')", ALLOW),
    ("aws_mcp.search_functions('s3')", ALLOW),
    ("print('hello')", ALLOW),
    ("call_boto3(service_name='s3', operation_name='PutObject')", DENY),
    ("call_boto3(service_name='ec2', operation_name='TerminateInstances')", DENY),
    (
        "call_boto3(service_name='s3', operation_name='ListBuckets')\n"
        "call_boto3(service_name='s3', operation_name='DeleteBucket')",
        DENY,
    ),
    # operation_name を文字列で書いていないもの
    ("op = 'PutObject'\ncall_boto3(service_name='s3', operation_name=op)", DENY),
    ("call_boto3(**kwargs)", DENY),
    ("aws_mcp.call_aws('s3', 'rm')", DENY),
)

# run_script でも、AWS の MCP サーバでないものは見ない
OTHER_RUN_SCRIPT_TOOLS: Final = ("mcp__github__run_script", "mcp__python__run_script")
# サーバの名前に aws を含むもの (大文字と小文字は区別しない)
AWS_RUN_SCRIPT_TOOLS: Final = ("mcp__aws__run_script", "mcp__claude_ai_AWS_MCP_Server__run_script", RUN_SCRIPT_TOOL)

# 設定で止める just のレシピとスクリプト
CONFIG: Final = '{"deny_just_recipes": ["deploy", "apply"], "deny_scripts": ["deploy.sh"]}'
CONFIG_CASES: Final = (
    ("just deploy", DENY),
    ("just infra::deploy", DENY),
    ("just --dotenv-path .env apply", DENY),
    ("just build deploy", DENY),
    ("bash deploy.sh", DENY),
    ("sh scripts/deploy.sh", DENY),
    ("./scripts/deploy.sh", DENY),
    ("bash -x ./deploy.sh prod", DENY),
    ("timeout 60 ./deploy.sh", DENY),
    ("just build", ALLOW),
    ("just", ALLOW),
    ("bash build.sh", ALLOW),
    ("cat deploy.sh", ALLOW),
    ("git commit -m 'just deploy を止める'", ALLOW),
)

# 設定が一部壊れていても、生きている値で止める
PARTIAL_CONFIGS: Final = (
    '{"deny_just_recipes": ["deploy", 1]}',
    '{"deny_just_recipes": "deploy"}',
    '{"deny_just_recipes": ["deploy"], "deny_scripts": 1}',
    '{"deny_just_recipes": [null, {"x": 1}, "deploy"]}',
)

# 止める文言に入る、長い語を含むコマンドの前半。止めた操作は、これに長い語の先頭がつながった形になる
TRUNCATED_COMMAND_HEAD: Final = "aws s3 rm"

# 入れ子を調べる深さの上限。これより深い入れ子は調べずに通す
MAX_NESTED_DEPTH: Final = 3
# 落ちない・遅くならないことを確かめる、深い入れ子の段数
DEEP_NESTING: Final = 50


def nest_bash(command: str, depth: int) -> str:
    """command を bash -c で depth 段包む"""
    for _ in range(depth):
        command = f"bash -c {shlex.quote(command)}"
    return command


def nest_eval(command: str, depth: int) -> str:
    """command の前に eval を depth 個並べる (eval eval terraform apply は 2 段)"""
    return f"{'eval ' * depth}{command}"


def nest_substitution(command: str, depth: int) -> str:
    """command をダブルクォートの中の $(...) で depth 段包む"""
    for _ in range(depth):
        command = f'echo "$({command})"'
    return command


class AwsGuardTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_project()

    def decision(self, payload: dict[str, object]) -> str:
        return aws_guard_decision(run_hook(AWS_GUARD_HOOK, payload, project=self.project))

    def assert_commands(self, commands: tuple[str, ...], expected: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_deny(self) -> None:
        self.assert_commands(DENY_COMMANDS, DENY)

    def test_allow(self) -> None:
        self.assert_commands(ALLOW_COMMANDS, ALLOW)

    def test_deny_message(self) -> None:
        """止める文言に、止めた操作と、ユーザーに依頼することが書かれる"""
        run = run_hook(AWS_GUARD_HOOK, bash_payload("cd infra && terraform apply"), project=self.project)
        self.assertIn("terraform apply", run.stderr)
        self.assertIn("ユーザー", run.stderr)

    def test_deny_message_escapes_value(self) -> None:
        """止める文言の、利用者のコマンドから来た値は、制御文字 (ESC、改行) をエスケープして書く"""
        run = run_hook(AWS_GUARD_HOOK, bash_payload('aws s3 "rm\x1b[31mX\nY"'), project=self.project)
        self.assertEqual(aws_guard_decision(run), DENY)
        self.assertNotIn("\x1b", run.stderr)
        self.assertIn("rm\\x1b[31mX\\nY", run.stderr)
        # 文言の改行は、決まった 2 行の間の 1 つと末尾だけ (値の改行がそのまま出ていない)
        self.assertEqual(run.stderr.count("\n"), DENY_MESSAGE_NEWLINES)

    def test_deny_message_truncates_value(self) -> None:
        """止める文言の、利用者のコマンドから来た値は、上限の長さで切ってから書く"""
        run = run_hook(
            AWS_GUARD_HOOK, bash_payload(f"{TRUNCATED_COMMAND_HEAD}{'x' * LONG_VALUE_CHARS}"), project=self.project
        )
        self.assertEqual(aws_guard_decision(run), DENY)
        self.assertLess(len(run.stderr), MAX_TRUNCATED_OUTPUT_CHARS)
        shown = f"{TRUNCATED_COMMAND_HEAD}{'x' * (MAX_QUOTED_CHARS - len(TRUNCATED_COMMAND_HEAD))}"
        self.assertIn(f"{shown!r}{TRUNCATED_MARK}", run.stderr)

    def test_boto3(self) -> None:
        for code, expected in BOTO3_CASES:
            with self.subTest(code=code):
                self.assertEqual(self.decision(tool_payload(RUN_SCRIPT_TOOL, {"code": code})), expected)

    def test_run_script_tools(self) -> None:
        code = "call_boto3(service_name='s3', operation_name='PutObject')"
        for tool in AWS_RUN_SCRIPT_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool_payload(tool, {"code": code})), DENY)
        for tool in OTHER_RUN_SCRIPT_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(self.decision(tool_payload(tool, {"code": code})), ALLOW)

    def test_other_tools(self) -> None:
        """Bash と run_script のほかのツールは見ない"""
        payload = tool_payload("Write", {"command": "terraform apply", "content": "terraform apply"})
        self.assertEqual(self.decision(payload), ALLOW)

    def test_config(self) -> None:
        self.write_file(self.project, AWS_GUARD_CONFIG_PATH, CONFIG)
        for command, expected in CONFIG_CASES:
            with self.subTest(command=command):
                self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_without_config(self) -> None:
        """設定が無ければ、just のレシピとスクリプトは止めない"""
        self.assert_commands(("just deploy", "bash deploy.sh", "./deploy.sh"), ALLOW)

    def test_partial_config(self) -> None:
        for config in PARTIAL_CONFIGS:
            with self.subTest(config=config):
                self.write_file(self.project, AWS_GUARD_CONFIG_PATH, config)
                self.assertEqual(self.decision(bash_payload("just deploy")), DENY)

    def test_nesting_limit(self) -> None:
        """入れ子は 3 段まで調べ、4 段目からは調べずに通す"""
        for nest in (nest_bash, nest_eval, nest_substitution):
            for depth, expected in ((MAX_NESTED_DEPTH, DENY), (MAX_NESTED_DEPTH + 1, ALLOW)):
                command = nest("terraform apply", depth)
                with self.subTest(command=command):
                    self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_deep_nesting(self) -> None:
        """深い入れ子でも落ちずに通す"""
        for nest in (nest_eval, nest_substitution):
            command = nest("terraform apply", DEEP_NESTING)
            with self.subTest(nest=nest.__name__):
                self.assertEqual(self.decision(bash_payload(command)), ALLOW)


if __name__ == "__main__":
    unittest.main()
