# claude-plugins

English | [日本語](README.ja.md)

A Claude Code plugin marketplace by tamaco489.

## Plugins

| Plugin                                                        | Description                                                                                      |
| ------------------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| [gh-flow](../plugins/gh-flow/README.md)                       | Hooks that enforce commit, Issue, and PR conventions, and skills to create them                  |
| [aws-guard](../plugins/aws-guard/README.md)                   | Hooks that stop Claude from running operations that change AWS                                   |
| [effort-router](../plugins/effort-router/README.md)           | A mod that picks the main conversation's reasoning effort for each turn, keeping the model fixed |
| [multi-session-flow](../plugins/multi-session-flow/README.md) | Skills that split roles across several sessions to carry work from an Issue to a PR              |

The plugin documents are written in Japanese.

## Installation

After adding the marketplace, install **only the plugins you use**. The plugins are independent, and each works on its own.

```text
/plugin marketplace add tamaco489/claude-plugins
/plugin install <plugin>@tamaco489
```

For example, to use only gh-flow, run `/plugin install gh-flow@tamaco489`.

To pin them in a project, add the following to that project's `.claude/settings.json`. List only the plugins you use in `enabledPlugins` (the example enables all of them).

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

## Updating

Auto-update is off by default for self-hosted marketplaces. Turn it on in the Marketplaces tab of `/plugin`, or update manually.

```sh
claude plugin marketplace update tamaco489
claude plugin update <plugin>@tamaco489
```

Run `claude plugin update` for each plugin you have installed.
