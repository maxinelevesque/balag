# Install balag for an agent

Follow [install to first render](GETTING_STARTED.md) for the executable. The
workflow plugin supplies the same task guidance to several local agent clients.
It assumes `balag` is on the execution host's PATH or available through the
source checkout. It installs no system programs and makes no provider calls.
For new remote production handles, use the committed source-checkout installation
in the first-render guide: capture needs its engine scripts and Git source.

## Workflow plugin from a checkout

| Client | Install and discover |
|---|---|
| Codex CLI | Run `codex plugin marketplace add /absolute/path/to/balag`, then `codex plugin add balag@balag-tools`. In a new session, select the balag workflow skill. |
| Codex desktop | Open the trusted checkout, refresh or restart the client, select **balag tools** in the Plugins Directory, and install **balag**. Use the local execution surface. |
| Claude Code | Run `claude plugin marketplace add /absolute/path/to/balag` then `claude plugin install balag@balag-tools`. Reopen the session and invoke `/balag:balag-workflow`. For a one-session test, run `claude --plugin-dir /absolute/path/to/balag/plugins/balag`. |
| GitHub Copilot CLI | In a session, run `/plugin install /absolute/path/to/balag/plugins/balag`. The package uses the Agent Plugins format. |
| Grok Build editor (formerly Cursor) and legacy Cursor CLI | Copy the contents of `plugins/balag` into `~/.cursor/plugins/local/balag`, then reload and check **Customize**. Local imports must be allowed by the client. Grok Build Terminal UI uses `~/.grok/plugins/balag`. |

The repository contains the Codex and Claude local catalogs, a portable Agent
Plugins manifest and one shared workflow skill. Public directory listing and
local plugin installation are separate steps. See
[Codex packaging](https://developers.openai.com/plugins/build/plugins),
[Claude Code plugin distribution](https://code.claude.com/docs/en/plugins/publish),
[Copilot CLI plugin creation](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/plugins-creating)
and [Grok Build plugins](https://docs.grok.com/build/agents-window/plugins).

## Optional local MCP

Install the SDK extra into the same isolated tool environment or checkout:

```sh
uv tool install '/absolute/path/to/balag-1.0.0b1-py3-none-any.whl[mcp]'
# Source checkout alternative:
uv sync --locked --no-dev --extra mcp
```

Use the MCP adapter when an agent needs tool schemas for local read-only source
inspection. It exposes `workflow`, `lint`, and bounded `context` through
stdio. One trusted project directory is selected at process startup. Run it as
your user, with a project you would normally pass to the CLI. It provides no
shell, arbitrary path tool, writes, audio engine or remote transport. Select
another project by changing the launch configuration and restarting the server.

Replace both absolute paths below. For the checkout install the command path is
`/absolute/path/to/balag/.venv/bin/balag-mcp`.

```sh
# Codex CLI
codex mcp add balag -- /absolute/path/to/balag-mcp --project /absolute/path/to/song
codex mcp list

# Claude Code
claude mcp add --transport stdio balag -- /absolute/path/to/balag-mcp --project /absolute/path/to/song
claude mcp list
```

For a stdio host that uses an `mcpServers` object, merge this entry into the
host's configuration. This shape works for native Copilot configurations in
VS Code and is also the standard local Grok Build `mcp.json` layout.

```json
{
  "mcpServers": {
    "balag": {
      "type": "stdio",
      "command": "/absolute/path/to/balag-mcp",
      "args": ["--project", "/absolute/path/to/song"]
    }
  }
}
```

In a fresh session call `lint` and `context` with `bars` set to `1-4`.
Register on the machine that holds the selected project. Hosted-only
clients require a different connection model. This package is for local stdio.
See [Codex MCP](https://developers.openai.com/codex/mcp),
[Claude Code MCP](https://code.claude.com/docs/en/mcp),
[VS Code MCP](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)
and [Grok Build MCP](https://docs.grok.com/build/agents-window/mcp).
