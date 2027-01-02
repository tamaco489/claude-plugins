# claude-plugins

[English](README.md) | 日本語

tamaco489 の Claude Code プラグインのマーケットプレイス。

## プラグイン

| プラグイン                                                    | 内容                                                                         |
| ------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| [gh-flow](../plugins/gh-flow/README.md)                       | コミット・Issue・PR の規約の検査と、作成を進めるスキル                       |
| [aws-guard](../plugins/aws-guard/README.md)                   | AWS を変更する操作を Claude が実行しないように止める hooks                   |
| [effort-router](../plugins/effort-router/README.md)           | モデルは固定したまま、メインの会話のエフォートをターンごとに自動で決める mod |
| [multi-session-flow](../plugins/multi-session-flow/README.md) | 複数のセッションに役割を分け、Issue から PR までを続けて進めるスキル         |

## 導入

マーケットプレイスを追加したあと、**使うプラグインだけ**を入れる。プラグイン同士は独立していて、1 つだけでも動く。

```text
/plugin marketplace add tamaco489/claude-plugins
/plugin install <プラグイン名>@tamaco489
```

例えば gh-flow だけを使う場合は `/plugin install gh-flow@tamaco489` を実行する。

プロジェクトで固定する場合は、そのプロジェクトの `.claude/settings.json` に書く。`enabledPlugins` には使うプラグインだけを書く (例はすべてを使う場合)。

```json
{
  "extraKnownMarketplaces": {
    "tamaco489": {
      "source": {
        "source": "github",
        "repo": "tamaco489/claude-plugins"
      }
    }
  },
  "enabledPlugins": {
    "gh-flow@tamaco489": true,
    "aws-guard@tamaco489": true,
    "effort-router@tamaco489": true,
    "multi-session-flow@tamaco489": true
  }
}
```

## 更新

自作のマーケットプレイスは自動更新が既定で off になっている。`/plugin` の Marketplaces タブで有効にするか、手動で更新する。

```sh
claude plugin marketplace update tamaco489
claude plugin update <プラグイン名>@tamaco489
```

入れているプラグインごとに `claude plugin update` を実行する。
