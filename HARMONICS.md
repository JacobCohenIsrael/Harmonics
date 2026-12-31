# Harmonics local baseline

This runs the Harmonics fork of the Symphony Elixir coordinator and its Operations Dashboard.
The default memory tracker starts empty. The optional [Trello reader](#read-a-trello-board) can import one snapshot or continuously monitor the board.
The upstream dashboard still says "Symphony Observability".

## Verify a change

Run this from the repository root with Docker Desktop in Linux container mode.

```sh
docker build --target verify --no-cache-filter verify --progress plain .
```

Keep `--no-cache-filter verify` so each run refreshes the Hex audit and reruns the tests.
The image caches the toolchain and dependencies separately. The first build can take
several minutes. Verification leaves the running dashboard alone.

1. Docker fetches locked dependencies with `--check-locked`. The online `mix hex.audit`
   checks the full lockfile, including test dependencies. Any advisory, retirement or
   audit failure stops verification.
2. Docker disables networking and runs `make all` against the local package cache.
   It checks the lockfile, repeats the audit offline, builds the escript, checks formatting
   and public specs, runs strict Credo, exercises ExUnit with coverage, and runs Dialyzer.
3. A zero exit status means all gates passed. The upstream 100% coverage threshold only
   applies to modules in scope under `elixir/mix.exs`. Live provider tests are opt-in
   and skipped. This check does not authorize connecting a tracker or launching a real agent.

With the native toolchain, run `make all` from `elixir/` with current Hex and registry
access. Use `make audit` for just the advisory check. See [Hex audit](https://hex.hexdocs.pm/Mix.Tasks.Hex.Audit.html)
for scope and exit behavior. This check covers Hex dependencies, not the OS or proxy image.

## Start after verification

Run these commands from the repository root with Docker Compose 2.23.1 or later.

```sh
docker compose up --build -d --wait
docker compose ps
docker compose logs --tail 30 coordinator
```

With the pilot idle, run `pwsh -File ./Test-Local.ps1` (PowerShell 7+) for a read-only
smoke test of the containers, dashboard assets, scheduler, browser origin filter and
WebSocket handshake. This check is separate from the build and makes no board requests.

Visit [the local dashboard](http://127.0.0.1:4317/) and [scheduler state](http://127.0.0.1:4317/api/v1/state).
Expect zero running, retrying and blocked jobs. A POST to `/api/v1/refresh` requests a fresh
poll of the empty tracker. This only checks the coordinator. It does not exercise a worker.

To stop the local instance, run `docker compose down` from this directory.
The service has no auto-restart policy or persistent storage. Rebuild after editing
`WORKFLOW.local.md`, which is copied into the image at build time.

## Private projects

Harmonics can observe a board for any team. The host selects a project. The coordinator
only sees the configured tracker scope and sanitized observations. Neither the launcher
nor the dashboard requires a particular repository, engine or development workflow.
Trello is the first provider available through the project launcher.

Use Python 3.11 or newer. Copy [the synthetic example](examples/project.example.json)
to `~/.harmonics/projects/demo.json` **outside the checkout**. Replace the repeated
characters with the full board and workspace IDs. Choose a provider-supported connection.
Use a second file, such as `publishing.json`, for a different project. The name before
`.json` is the project argument. Use lowercase letters, digits, hyphens and underscores.

```sh
python -B tools/project.py demo check
python -B tools/project.py demo up
python -B tools/project.py demo watch
```

- `check` counts lists and cards without Docker. `up` builds and starts the local
  observation profile. `read` imports once and `watch` continuously imports.
- The dashboard serves one active project at a time. Before switching, stop the
  reader with `python -B tools/trello_read.py --stop`, wait for exit, and repeat
  the sequence for the other project. Changing projects resets the live snapshot.
- Project files accept only a provider, connection and validated scope. Keep keys,
  account sessions and other credentials in the host's existing sign-in or environment.
  Docker operators can see board and workspace IDs. Anyone with local dashboard access
  can see board data. Keep the dashboard private and never tunnel it to a public URL.
- Profiles, privacy rules and host logs stay under the user's home directory. This
  separation prevents accidental inclusion in this repository. It does not isolate
  them from other programs running as the same user.
- The lower-level commands below remain available for direct use. To extend the
  launcher, register a trusted validator, Compose overlay, reader and credential
  filtering function in [the provider table](tools/project.py).

## Before publishing

Run these steps once per trusted clone. Review the hook and scanner code before enabling it.

1. Install [Gitleaks](https://github.com/gitleaks/gitleaks/releases) on PATH or in
   `~/.harmonics/bin` (tested with 8.30.1). The hooks also require Python 3.11+.
2. Create `~/.harmonics/publication.json` outside Git. For example, use
   `{"deny":["fictional-client","internal.example.invalid"]}`. Include real private
   names, repository slugs, personal emails and any sensitive links or identifiers.
   An empty list is allowed. Scope values from every project file are included automatically.
   Do not put secrets in the list. Verify your author identity before committing.
3. Check `git config --get core.hooksPath` and any existing hooks first. If no hooks
   are installed, run `git config --local core.hooksPath .githooks`. Otherwise integrate
   the three checks with your existing hooks.
4. Review `git diff --cached` and run `git hook run pre-commit`. Use only synthetic
   fixtures in public examples and tests. Keep real screenshots, logs, exports,
   credentials and project configuration outside the checkout.

The pre-commit hook scans staged Git blobs, paths and identity. The commit-msg hook
checks the message. The pre-push hook checks outgoing branch names and every new
commit, including changes later reverted. For a new branch it uses the named remote's
locally known `main` as the public baseline. Fetch that branch first. The hooks
reject tags, non-regular files, binary content, files over 2 MB, batches over 32 MB,
ignored paths, possible tracker IDs and live board links. Gitleaks runs locally
against the content with its default rules. A missing policy or scanner blocks publication.

These are local checks. They do not run on other clones automatically or inspect
pull request text, issue comments, uploaded files or existing public history. A clean
scan still requires human review. Run `python -B -m unittest discover -s tools` for
the offline tests.

## Board connections

A host reader selects a **named connection**. Each connection pairs a read channel
with a function that maps that provider's response into a board snapshot.
The scheduler still only receives the snapshot. Changing the connection for a
board never changes its execution permissions.

| Trello profile | How access is obtained | Verification |
| --- | --- | --- |
| `mcp` (default) | Existing signed-in Codex Apps connector | Live pilot read |
| `rest` | Host API key and delegated Trello token | Offline fixtures |

For a single read, pass `--connection mcp` or `--connection rest` to the reader.
The old `--source` option is an alias. To change the default for a shell session,
set `HARMONICS_TRELLO_CONNECTION` to the profile name. The command-line choice
takes precedence. Missing credentials, unsupported names and denied reads stop
that run. The reader does not try another profile. A failed read can leave the
previous snapshot on the dashboard, so check its timestamp.

### Adding another provider

- [Board connections](tools/board_connections.py) supplies the signed-in MCP
  channel and HTTPS GET channel. Bind the allowed tool and action or HTTPS
  host in trusted code. The provider owns pagination, scope checks and decoding.
- [HTTP authentication](tools/board_auth.py) supplies Basic (username and secret),
  Bearer (existing access token) and OAuth key/token headers. Each supplier takes
  environment variable names and resolves the values when a request is made.
  Use only schemes the destination accepts. There is no OAuth login or token
  renewal service here.
- Register supported pairs in the provider's host reader. For example, if a
  provider accepts both Basic and Bearer at the same endpoint, keep one
  `fetch_issues` function and bind a different supplier for each profile.
  See the [offline two-profile test](tools/test_board_connections.py). Keep
  credentials out of command arguments, Docker, snapshots and board text.
- These profiles cover Harmonics host readers. The upstream Elixir integrations
  still use their own settings. A new board still needs a mapper for its data.

## Read a Trello board

The optional Trello profile runs the same coordinator in observation mode. The host reader
observes one board, with no model turn or resident worker. The dashboard shows the time of
that read in UTC. Moving a card, including moving it to Ready or Done, does not dispatch
an agent or remove a workspace. The default Compose command above returns to memory mode.

### First start or change of board

For the default profile use Python 3.11+, a signed-in Codex CLI with the Trello connector, and the full 24-character
IDs of the permitted board and workspace. The short link in a Trello URL is a different
identifier. Keep private IDs outside the repository. In PowerShell, from this checkout:

```powershell
$env:HARMONICS_TRELLO_BOARD_ID = '<board ID>'
$env:HARMONICS_TRELLO_WORKSPACE_ID = '<workspace ID>'
python -B tools/trello_read.py --check
docker compose -f compose.yaml -f compose.trello.yaml up --build -d --wait
python -B tools/trello_read.py
```

On macOS, set the same environment variables with `export` and use `python3`.
The check only counts lists and cards. The importer verifies the running scope before
fetching and again before publishing. Start a fresh profile to change scope.

### Refresh a running profile

```sh
python -B tools/trello_read.py
```

The reader gets the scope from the running container. It pages through open lists and
cards with the signed-in user's MCP authorization. Its only connector operation is
`trelloReadCard/list_by_board`. It rejects interactive requests, mismatched scopes,
incomplete pages and oversized imports. No authorization is copied into Docker. The
account's Trello permissions can be broader than this reader's single operation.

The host passes JSON on standard input and atomically replaces a snapshot on the
coordinator's private temporary filesystem. Only list and board names, card titles,
identifiers, links and capture time are needed. Treat the dashboard and API as private.
The coordinator reads the local snapshot every ten seconds. The dashboard refresh API
also rereads local data. Neither calls Trello. If a host read fails, the last snapshot
can remain visible. Check its timestamp. Restarting discards it. Run the reader again
after a restart.

### Monitor continuously

Run the monitor on the signed-in host from the Harmonics directory while the
Trello Compose profile is running. Use `python3` on macOS.

```sh
python -B tools/trello_read.py --watch --connection mcp
```

Watch [the dashboard](http://127.0.0.1:4317/) without reloading. The first
successful snapshot establishes a baseline. **Successful reads** counts imports
in this run. **Changes detected** counts snapshots that differ from the previous
successful import, excluding timestamps and monitor details. Several changes in
one poll count once. Open cards, titles, list membership, ordering and list names
are visible. Edits reverted between reads, descriptions and comments are outside
this view. The top-level Live badge describes the dashboard connection only.

The reader waits 30 seconds after each complete import. Allow additional time for
MCP startup, the read itself and the coordinator's ten-second local poll.
Timeouts, recognized throttling and temporary service errors back off to 60, 120,
240 and then 300 seconds. Success resets the delay. After 90 seconds without a
fresh capture the board shows **Stale**. Check host output if this persists.
A mismatched scope, rejected authorization, interaction request or disconnected
Docker profile can end the monitor. Investigate the cause before restarting.

Stop with Ctrl+C or run this from another shell under the same user.

```sh
python -B tools/trello_read.py --stop
```

An in-flight call can finish before exit. One publishing reader runs at a time
per OS user, using a file lock in `~/.harmonics/trello-reader`. Stop it before
switching profiles or taking a manual snapshot. Stopping leaves the latest
snapshot visible until the container stops. There is no login startup job.
Run the watch command again after reboot or Docker shutdown. The reader uses
the same read-only connector operation each cycle. No worker is started.

### Optional dedicated REST reader

To test without the Codex connector, supply `TRELLO_API_KEY` and `TRELLO_TOKEN` only
to the host process. Use a read-only token for an account invited only to this board.
Keep credentials out of Compose, images, workflows, command arguments and source control.
Run `python -B tools/trello_read.py --connection rest`. This sends one authenticated GET to
the configured board with nested open lists and cards. It fails on redirects, rate
limits, archived boards and oversized responses. The private pilot was verified with
MCP. The REST transport has fixture tests only.

Run `python -B -m unittest discover -s tools -v` separately for the offline host tests.
See [Trello authorization](https://developer.atlassian.com/cloud/trello/guides/rest-api/authorization/)
and [nested resources](https://developer.atlassian.com/cloud/trello/guides/rest-api/nested-resources/).

## Local scope

- The build downloads packages and checks the Harmonics Mix lockfile. The runtime has a
  read-only root filesystem and temporary storage under `/tmp`. No host paths are mounted in the coordinator.
- Only HAProxy publishes a port. It accepts the two local dashboard hostnames and forwards
  HTTP and WebSocket requests to the coordinator over a private Docker network.
- The CLI requires its preview acknowledgement. This image has no Codex or Claude CLI,
  fixes the agent command to `/bin/false` and omits the live workflow and hooks.
- Keep the unauthenticated dashboard on loopback. Review the Hex advisories reported
  during the build before adding external data, any credentials or live agents.
  Never put credentials in the workflow or Docker image.
- The earlier pilot is separate. No live board credentials or worker shifts are required.
