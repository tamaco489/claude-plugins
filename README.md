# claude-plugins

tamaco489 の Claude Code プラグインのマーケットプレイス (private)。

## プラグイン

| プラグイン                               | 内容                                                       |
| ---------------------------------------- | ---------------------------------------------------------- |
| [gh-flow](plugins/gh-flow/README.md)     | コミット・Issue・PR の規約の検査と、作成を進めるスキル     |
| [aws-guard](plugins/aws-guard/README.md) | AWS を変更する操作を Claude が実行しないように止める hooks |

## 導入

private リポジトリなので、Claude Code は git の認証情報で clone する。先に gh の認証情報を git に設定する。

```sh
gh auth login
gh auth setup-git
```

fine-grained PAT を使う場合は、Repository access に `tamaco489/claude-plugins` を含め、Contents を Read にする。

```text
/plugin marketplace add tamaco489/claude-plugins
/plugin install gh-flow@tamaco489
/plugin install aws-guard@tamaco489
```

プロジェクトで固定する場合は、そのプロジェクトの `.claude/settings.json` に書く。

```json
{
  "extraKnownMarketplaces": {
    "tamaco489": {
      "source": { "source": "github", "repo": "tamaco489/claude-plugins" }
    }
  },
  "enabledPlugins": {
    "gh-flow@tamaco489": true,
    "aws-guard@tamaco489": true
  }
}
```

## 更新

自作のマーケットプレイスは自動更新が既定で off になっている。`/plugin` の Marketplaces タブで有効にするか、手動で更新する。

```sh
claude plugin marketplace update tamaco489
claude plugin update gh-flow@tamaco489
```

## 開発

ローカルのディレクトリを直接読み込んで試す。セッション中にファイルを変更したら `/reload-plugins` で反映する。

```sh
claude --plugin-dir ~/src/github.com/tamaco489/claude-plugins/plugins/gh-flow
```

マニフェストを検査する。

```sh
claude plugin validate .
claude plugin validate plugins/gh-flow
```

- プラグインは 1 つの関心に 1 つにし、`plugins/<名前>/` に置いて `marketplace.json` に追記する
- プラグイン同士でファイルを共有しない。インストール時はプラグイン単位でキャッシュにコピーされ、`../` で外を参照できないため
- hooks から直接実行するスクリプトは実行権限を付ける。コミットの前に `git ls-files -s plugins/<名前>/hooks` でモードが `100755` であることを確かめる

## コミットメッセージ

```text
<type>: <subject> (<スコープ>)
```

- type は gh-flow の [commit-types.md](plugins/gh-flow/rules/commit-types.md) に従う
- スコープはプラグイン名 (`gh-flow`) にする。リポジトリ全体に関わる変更 (README.md、marketplace.json) は `repo` にする
- Issue 番号は付けない
