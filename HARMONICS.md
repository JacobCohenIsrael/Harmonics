# Harmonics local baseline

This runs the Harmonics fork of the Symphony Elixir coordinator and its Operations Dashboard.
The default memory tracker starts empty. The optional [Trello reader](#read-a-trello-board) can import one snapshot or continuously monitor the board.
The upstream dashboard still says "Symphony Observability".

## Workflow roles and project tools

The coordinator plans stage transitions. The station resolves the workers
from a trusted local job and checks evidence for that project. The editorial
demo uses simulated workers. Development jobs use signed-in agent CLIs.
Claude and Codex are built in, and either can implement or review.

### Assign development workers

The first step implements the change and the second reviews it. Keep the
stage names mapped to the project's board. List the approved models under
`profiles` in the private job, in order of preference. A provider can have
several profiles.

```json
{
  "profiles": [
    {"name": "large", "provider": "claude", "model": "CLAUDE_MODEL_ID", "effort": "high"},
    {"name": "small", "provider": "claude", "model": "OTHER_CLAUDE_MODEL_ID", "effort": "medium"},
    {"name": "second", "provider": "codex", "model": "CODEX_MODEL_ID", "effort": "medium"}
  ],
  "route": {
    "queue": "Backlog",
    "trigger": "Ready",
    "steps": [
      {"stage": "Implementation", "worker": "Auto"},
      {"stage": "Review", "worker": "Auto"}
    ],
    "gate": "Human verification"
  }
}
```

Each `worker` is a profile name, `Claude CLI` or `Codex CLI` for any profile
of that provider, or `Auto` for any profile. With the profiles above:

| Implementation | Review | Result |
| --- | --- | --- |
| `Auto` | `Auto` | `large` implements, `second` reviews. Cross-provider. |
| `second` | `Auto` | `second` implements, `large` reviews. Cross-provider. |
| `small` | `large` | Two models from one provider. Cross-model. |
| `large` | `large` | Refused before any work starts. |

**Review always uses a different model from implementation**, in a fresh
tool-free session. A second session of the same model is not enough. Names
that differ only in a date, `-latest`, `-v1`, a cloud prefix such as
`us.anthropic.`, or a spelling such as `5.6` and `5-6` count as the same model.
For a job based on
a design study, the reviewer must also differ from the model that wrote the
design options. Explicit choices
take precedence, then another provider, then the order of `profiles`.

The preview, dashboard, review receipt, comparison page and draft PR say
whether the review was cross-provider or only cross-model. Prefer
cross-provider when you have both subscriptions.

Model IDs are exact. Aliases such as `sonnet`, `opus` or `default` are
refused because they can change or hide a repeated model. `effort` is `low`, `medium`, or `high`. Unknown
assignments, missing profiles and mismatched worker receipts stop the job.
A CLI failure never silently switches provider. Preview the resolved roles
and reapprove after changes. The saved receipts are checked again when a job
resumes and before a draft is published. Codex's model label records the request.
Claude's records the reported model.

Workers get no file, shell, patch, browser, MCP or subagent tools. Codex adds
a global `~/.codex/AGENTS.md` to every session and has no option to skip it,
so Harmonics refuses to start a Codex worker while that file or
`AGENTS.override.md` has content. This was checked with Codex CLI 0.173.0 and
Claude Code 2.1.317. Check again after an update. Some newer Codex models keep
a script runner without access to files or commands. Reported tool activity in a
Codex reply stops the job. Administrator-managed CLI settings still apply.

Earlier jobs with one `codex` and one `claude` object instead of `profiles`
stay valid and keep their assignments. A job cannot use both forms. Earlier
jobs that resolve both roles to one model are now refused, including by the
monitors of an already published draft.

`feedback_worker` optionally names the profile that classifies playtest
comments. It defaults to the first profile, which is Codex for an earlier
job that has one.

Agent roles are separate from board access. Jobs reach the board through the
[connection](#board-connections) chosen in their private project file.

**Known limitation:** the only connection that can run a whole job today is
Trello's `mcp`. It uses the Codex CLI's signed-in app connection, even when
Codex has no role in the job. No Codex model runs for those calls.

### Run a live Python example

Build the coordinator with `docker compose build coordinator` and have
`python:3.13-slim` available locally. Sign in to each CLI you name. Replace the
model IDs below with IDs supported by your subscriptions. This exercise uses quota.
It needs no account on a tracker and no GitHub credentials.

```sh
python -B tools/check_development.py --live --implement claude:CLAUDE_MODEL_ID --review codex:CODEX_MODEL_ID
```

Swap the two values to reverse the roles, or name two models from one provider.

This authorizes one generated pagination task in a disposable linked
worktree. The synthetic board starts at Ready. A real Docker coordinator
orders the handoffs. The implementer proposes the edit, the host applies the
scoped patch and compares eight cases before and after, and the reviewer checks it.
Only the fixture grants its own operations. A real project still requires
separate local grants. The example stops at human verification, removes
the worktree and prints a private evidence directory. Inspect
`comparison.html`, `change.diff`, `review.json`, `cases.json` and `result.json`.
It cannot create a PR or move a live card.

### Configure Python checks

These jobs run through the [local development shift](#local-development-shift)
commands or the [station dashboard](#standalone-pilot-dashboard), as far as a
draft PR, playtesting and acceptance. Choose one tracked UTF-8 `.py` file in `files` and optional read-only
Markdown or Python files in `context`. Supply a `verification` object.
Replace the image
placeholder with the output of
`docker image inspect --format '{{.Id}}' python:3.13-slim` on the station.
Use only a trusted local Python image.

```json
{
  "verification": {
    "kind": "python-cases",
    "image": "sha256:REPLACE_WITH_LOCAL_IMAGE_ID",
    "function": "page_count",
    "cases": [
      {"args": [0, 8], "expected": 0},
      {"args": [9, 8], "expected": 2}
    ]
  }
}
```

The apply grant includes checking both versions. Each runs in a separate
non-root, read-only Linux container without network, host mounts, or worker
credentials. The checker passes the exact bytes of the single module and
positional JSON inputs to Python. The file must be UTF-8 without another
coding declaration. Docker must be local, and its proxy settings are not
passed on. The host compares JSON results against 1–100 locally defined
expectations. The original must run but can return incorrect answers.
The patched version must pass every case. Project dependencies and arbitrary
commands are not supported. A failure requires inspection of the disposable
worktree. Output is capped at 64 KiB and a check that hangs is stopped. Its
container is always removed, and a failed removal is reported.

**Cases guard against mistakes, not hostile code.** The module runs in the
process that reports its results, so code written to deceive the check can
report the expected answers. The container limits what such code can reach.
Read the whole patch before approving it.

The draft links to a `comparison.md` table of arguments, results
before and after, and expected values. It is kept in the branch history under
`docs/evidence/`, not in the final files.

### Choose acceptance checks

List what a person must try before a revision is accepted. This list belongs
in the private job and is part of every approval digest. Board text cannot
change it.

```json
{
  "acceptance": [
    {"id": "browser", "label": "Desktop browser", "words": ["browser", "desktop"]},
    {"id": "cli", "label": "Command line", "words": ["command line", "terminal"],
     "description": "the installed command on a clean machine"}
  ]
}
```

Use one to eight checks. `words` are the names a tester may use for a check.
They must differ between checks, so a result for one never counts for another.
Each check needs its own explicit pass, or a waiver from someone who is
allowed to give one. In a comment, the name and its verdict belong in the same
sentence. "Browser and terminal both passed" covers two checks. In "Browser
passed, terminal untested" only the first one passes. Uncertain, conditional,
quoted or reported wording, such as "should pass" or "Sam says it passed", stays
pending and the monitor asks again. A waiver has to be a direct statement: "I waive
the terminal", "we waive the terminal" or "skip the terminal", with "for this
revision" if you like. Any other wording about a waiver stays pending.

Results and approvals are read in English only. A comment with words in another
script, such as Hebrew, or with a mark like ❌ gives none, and holds the ones given
before it, because it could limit them. The monitor asks again. State the approval
and every result in English after that comment.

The dashboard, feedback monitor and acceptance command
all use this list. A job without it is refused, except
[Unity jobs](#unity-integration-optional), which keep their original two checks.

### Project types

The pipeline asks a project type for a few things and knows nothing else
about the project. They are defined in `ProjectChecks` in
[`tools/project_checks.py`](tools/project_checks.py).

| Question | Python example |
| --- | --- |
| Which files may a job edit or read? | One `.py` file, with Python or Markdown context |
| How is an exact patch verified? | The cases run on both versions in containers |
| What evidence can a person compare? | A table of results before and after |
| Is there something to open for a playtest? | No |
| What must be repeated when the release moves? | The cases |

A project type is reviewed code in this repository. It cannot authorize a
step, add a board or GitHub operation, or take a command from a job. There is
deliberately no type that runs arbitrary commands.

| Project type | Verification | Tested with |
| --- | --- | --- |
| `python-cases` | Input and output cases for one pure function | Offline station run to acceptance |
| `unity` | Editor tests and matched captures | Offline station run with a simulated Editor. See [Unity](#unity-integration-optional). |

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
  launcher, see [adding another provider](#adding-another-provider).

## Configurable workflow drill

For an offline rehearsal, build the local image with `docker compose build coordinator`
and run `python -B tools/check_workflow.py`. This uses a disposable, network-isolated
coordinator and synthetic board observations. It verifies the route through signoff
and reloads the private journal between stages. No connector or account is required.

The optional live drill makes **real Trello moves** on one designated test card.
The regular reader and `project.py ... watch` stay read-only. This default drill
simulates workers. For real CLI sessions see the [clock drill](#read-only-cli-clock-drill).
Both variants exclude repository operations, pull requests, builds, comments and merges.

1. Start the dashboard using the private MCP project. Stop any existing host monitor.
2. Copy [the example workflow](examples/workflow.example.json) to
   `~/.harmonics/workflows/demo.json`, replacing `demo` with the project name.
   Set a holding list (`queue`), manual start list (`trigger`), one to eight ordered
   simulated steps with distinct stage names, and the list where a human takes over
   (`gate`). Use exact, unique list names. Worker labels are display text only.
3. Create a disposable card starting with `[DRILL] ` in the holding list. Prepare
   `~/.harmonics/grants/demo.json` using [the expired sample grant](examples/grant.example.json).
   Supply the full workspace, board, card and list IDs. Match the exact title and
   description, the ordered list names and a short future UTC expiry. Review all
   values locally. Use one machine per run. Keep the grant outside Git.
4. Run `python -B tools/board_drill.py demo --live`. Check the dashboard for the
   waiting state. Move that card to the trigger list. An already triggered card is
   also eligible. Stop using `python -B tools/trello_read.py --stop`.
5. Watch the timeline. The first transition assigns the task. Each simulated worker
   returns a deterministic pass once its incoming move has been seen on the board.
   The last transition hands off to a person. The runner stays in observation mode
   at the gate. It never interprets subsequent feedback.

The Elixir coordinator evaluates the route on each local poll. The host accepts only
the decision for its fresh snapshot and expected next step. It checks the grant and
rereads the exact card via MCP before requesting a same-board move. There is a race
between the final check and the Trello write. Avoid concurrent edits or other runners.
A grant constrains this tool. It does not reduce the underlying account permissions.

The host records intent before a write in `~/.harmonics/runs/<card-id>.json`.
Confirmation times reflect the next board read. Expect a delay of at least 30 seconds
between moves. Restart the same command with the same files to reconcile a pending
move. A missing confirmation pauses the run instead of automatically retrying it.
An ambiguous route, unexpected stage or changed card also pauses the run. Check
the log, journal and Trello activity before starting a new drill with a fresh card.
Never delete a pending journal to force a retry. If the monitor exits, the dashboard
shows the last snapshot until it becomes stale.

## Read-only CLI clock drill

Use this variant to exercise two real host sessions with a single fixed calculation.
It uses both signed-in agent CLIs, in either order, and can consume subscription quota.
The host still makes the three approved Trello moves. The CLIs receive no card
text, board credentials or project path in their prompts. They run with tools
disabled in temporary folders under the host user account. This setup provides
no VM boundary. Use it only for the fixed exercise.

1. Follow the setup above with a fresh card. For the project `demo`, store the
   route and grant in `~/.harmonics/workflows/demo-clock.json` and
   `~/.harmonics/grants/demo-clock.json`. Use exactly two steps with worker
   names `Codex CLI` and `Claude CLI`, in either order. Add the top-level field
   `"exercise": "clock-v1"` to the grant. Keep the exact card, IDs and short expiry.
2. Start `python -B tools/board_drill.py demo --live --clock` on the host.
   Verify the ticket and waiting stage on the local dashboard. Move the card to
   the trigger list when ready.
3. The first worker calculates six clock strings from fixed millisecond values.
   The host verifies every value locally before passing the validated array to
   the second, which recalculates all six and must return a passing verdict.
   Check the dashboard for the requested Codex model, reported Claude model,
   requested effort, results and confirmed transitions. The regular Symphony
   worker count excludes these external CLI sessions.
4. A completed result is saved in the private journal before the next handoff.
   The host rechecks the coordinator decision and card before moving. A failed
   check, missing CLI, timeout or interrupted session stops progression. Inspect
   the journal before retrying. There is no simulated fallback or automatic replay
   of an interrupted session. The last stage requires human inspection.
5. Stop the host with `python -B tools/trello_read.py --stop`. Grant expiry
   prevents new sessions and moves. Read-only observation can continue.

## Human feedback drill

Use `python -B tools/check_feedback.py` after building `harmonics:local` for an
offline rehearsal of clarification, rework, premature approval and fresh signoff.
This exercises the Docker coordinator with a synthetic board and worker replies.

For a live extension, first finish a CLI clock drill at the human gate. Stop its
reader. Keep the original route, grant and journal intact. Review the exact card,
tester identity, destination and duration with the operator before creating
`~/.harmonics/grants/demo-feedback.json` outside Git. Replace `demo` with the
project name. Supply only the following fields.

| Field | Value |
| --- | --- |
| exercise | `clock-feedback-v1` |
| ticket | Original full card ID |
| baseline | Original journal's binding |
| author | Authorized tester’s Trello user ARI |
| since | Use `entry` for the verified move into the human gate, or a later UTC cutoff to restrict the initial comment window |
| issued, expires | UTC ISO 8601 timestamps at most one hour apart |
| destination, stage_id | Exact name and full ID of the approved post-test list |

Run `python -B tools/feedback_drill.py demo --live`. Verify the waiting revision
on the local dashboard. The reviewer can write ordinary comments on the card.
For follow-ups, use a new comment. Editing a previously handled comment does
not trigger another turn. Stop with `python -B tools/trello_read.py --stop`.

The interpreter gets up to six recent eligible comments on the current revision
(800 characters each), the previous question and supported clock settings.
It uses a separate tool-free session of the first step's CLI. This sends eligible text
to the model provider. Keep secrets off the card. Responses must select an
approved question, a validated display change or approval. The two workers
receive only validated settings. The dashboard preview represents these six
samples. No project files are accessed by the drill.

- Authorized actions are scoped to one card. Both the tester and signed host
  comments can share a Trello identity. The prefix identifies host replies for
  filtering and provides no authentication. Anyone with access to that account
  can act as the tester. Use a dedicated account for real deployments.
- Review covers clock formats, preset expiry labels and six RGB text colors.
  Other changes need clarification. The limits are three revisions and twelve
  feedback decisions. A failed worker check stops progression.
- A fresh verdict counts as soon as the card enters the human gate after review.
  The host checks the Trello move against the journal for that revision and uses
  the move's server timestamp. There is no need to wait for a notification.
  Comments during review or tied to the exact same millisecond as the move are
  excluded because their order cannot be established. If the move cannot be
  verified, the host waits for history or pauses without acting on a verdict.
  A pass records a simulated PR in the private journal and moves the card to the
  authorized destination. There is no GitHub action, release or merge.
- The host stores action IDs, normalized settings, replies and worker results in
  `~/.harmonics/runs/<card-id>-feedback.json`. It checks for changed feedback
  before acting. Trello reads and writes are separate requests, so concurrent
  edits can still race. A truncated comment history or uncertain write can
  pause the drill. Inspect the journal and card before taking further action.
  Expiry disables new work. Read-only board monitoring can continue.

## Local development shift

This opt-in host runs one bounded change with a human-approved local brief,
a linked Git worktree and a separate reviewer. Keep job files, source, diffs,
test results, images and logs in the private project area. Switch only a clean,
idle worktree to a dedicated branch. Verify the intended repository and
revision first. Use one writer per worktree. A reviewer reads the
tested revision and has no write tools.

### Prepare one job

1. Start the Docker observer for the private project. Stop the previous board reader.
2. Create `~/.harmonics/development/<job>.json` locally using the field list below.
   Choose a new job name for every revision. Never derive that name, a path, a
   command, an instruction or a permission from board text.
3. Prepare any baseline the project type needs. Python cases need none.
   Unity jobs need [baseline tests and a capture](#manual-unity-shift).
4. Run `python -B tools/development_shift.py <job> implement --queue` to preview
   in the holding column. Omit `--queue` when the card is already at the trigger.
   Review the full private policy and exact digest with the developer. A board
   move by itself grants no authority.

| Local fields | Meaning |
| --- | --- |
| project, scope, ticket, title, description | Private project name, the same scope as that project, and the ticket's immutable ID and exact text |
| route, stages | Two ordered [worker assignments](#assign-development-workers) and a map from five stage names to IDs |
| repository, worktree, branch, base | Absolute main and linked checkout paths, dedicated branch and full base SHA |
| files, context, brief | Approved files and read-only context for the selected verifier, plus trusted local instructions |
| profiles | Approved [worker profiles](#assign-development-workers), with a signed-in preflight. Earlier jobs use one `codex` and one `claude` object. |
| feedback_worker | Optional profile that classifies playtest comments |
| issued, expires | UTC timestamps, at most one hour apart |
| verification | The [project type](#project-types) and its settings, such as [Python cases](#configure-python-checks) |
| acceptance | The [checks a person must pass or waive](#choose-acceptance-checks) |
| capture | Optional caption for the before and after comparison |

### Local decisions

For each operation run `python -B tools/development_shift.py <job> <operation>`
to preview, then repeat with `--approve <digest>` only on direct local approval.
The developer controls the terminal. Digests prevent stale or repeated operations.
They do not authenticate an OS user. Any software with access to that terminal or
write access to local policy can bypass this trust boundary.

- **implement** optionally accepts `--watch` with the approval. The host waits
  for the trigger, asks the coordinator to advance the card, and starts the assigned implementer
  with the approved files in a tool-free session. Inspect `change.diff`.
- **apply** checks the approved replacements and source hashes, then writes
  the exact proposal. No model runs commands. Python cases run on both
  versions in Docker during this step. Other project types may execute the
  change on this machine, so inspect the patch before granting this operation.
  The reviewer sees the source, tested diff and test count. A person compares
  the actual evidence.
- **review** requires verified project evidence and an unchanged patch.
  The host advances to review and runs the designated reviewer. A pass
  generates a private `comparison.html`. Inspect findings in `review.json`.
- **handoff** verifies the reviewed source and evidence again, then advances
  only to the human gate. It never pushes a commit, creates a PR or merges.

Create a `revoked` file in the job's evidence directory to block later actions.
The host checks the frozen card and grant at stage boundaries. An in-flight
request can still finish. A changed or interrupted job needs local reconciliation.
Keep the journal. Replaying a consumed approval is prohibited. CLI sessions use
subscription access and receive the selected context. There is no VM boundary.
No feedback drill or approval parser is enabled for production work.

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

GitHub creates its own commit for a server-side squash merge. Local hooks
cannot check that commit. Verify the merge identity before publishing. If
GitHub rejects a no-reply address, stop. Retrying with the account default
can expose a personal address. For a permitted local merge, check both the
author and committer identities on the final object before pushing.

These are local checks. They do not run on other clones automatically or inspect
pull request text, issue comments, uploaded files or existing public history. A clean
scan still requires human review. Run `python -B -m unittest discover -s tools` for
the offline tests.

## Board connections

Jobs, stations, monitors and drills use tickets, stages and members. They never
call a provider's own tools. Each private project names one provider and one
**connection** to it. Changing the connection for a board never changes its
execution permissions, and no run falls back to another connection or account.

| Trello connection | How access is obtained | What it can do | Tested with |
| --- | --- | --- | --- |
| `mcp` (default) | Existing signed-in Codex Apps connector | Everything a job needs | Live pilot before the contract below, offline tests since |
| `rest` | Host API key and delegated Trello token | Read the board only | Offline fixtures |

A job needs all six operations in the table below. It is refused before any work
starts when its connection lacks one. `rest` therefore serves the read-only
dashboard and cannot run a job.

For a single read, pass `--connection mcp` or `--connection rest` to the reader.
The old `--source` option is an alias. To change the default for a shell session,
set `HARMONICS_TRELLO_CONNECTION` to the profile name. The command-line choice
takes precedence. Missing credentials, unsupported names and denied reads stop
that run. The reader does not try another profile. A failed read can leave the
previous snapshot on the dashboard, so check its timestamp.

### The board contract

[`Board`](tools/ticket_board.py) lists what a provider supplies.

| Operation | Result |
| --- | --- |
| `snapshot` | The board's stages and open tickets |
| `ticket` | One ticket with its stage, text, link, state and comments |
| `last_move` | The ticket's latest stage change, with the time recorded by the provider |
| `member` | The member this connection acts as |
| `move` | One request to bring the ticket to a stage |
| `comment` | One request to add a comment |

- IDs and links are opaque to jobs. The provider checks their form, and refuses
  a job that belongs to another board.
- A move names the stage to reach, not how to get there. Trello changes the
  card's list. A provider with transitions uses the one permitted transition
  that leads there, and refuses the move when there is none or more than one.
  This is known only at the time of the move.
- A write runs its final permission check immediately before the request and is
  sent once. The caller reads the board back to confirm it. An unconfirmed write
  stops the job for inspection.

Private files use neutral field names, and `tester` for the trusted tester. Files
written for Trello keep working with their earlier names, and their approvals and journals stay valid. Do not use both
names of one field in the same file.

| Field | Earlier Trello name |
| --- | --- |
| scope | board and workspace |
| ticket | card |
| stages | lists |
| ticket_url | card_url |
| stage_id | list_id |

`--stage-id`, `--done-stage` and `--github-review-done-stage` replace the options
that end in `list-id` or `done-list`. The earlier options still work.

### Adding another provider

- Subclass `Board`, state which operations each connection supports, and register
  the class in [the provider table](tools/project.py). Trello's
  [provider](tools/trello_board.py) is the complete example. A
  [synthetic provider](tools/board_fixture.py) with other ID shapes and named
  transitions runs a whole offline job in the tests.
- The coordinator reads its own snapshot format. `deliver` converts to it. Only
  Trello's format exists in the coordinator, so a real second provider also needs
  a Compose overlay and a reader there.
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

## Standalone pilot dashboard

With the Docker coordinator running for the right project, start a separate
native process in a terminal outside chat and keep that terminal open.

```sh
python -B tools/standalone.py JOB --open
```

The browser opens a local control panel on 127.0.0.1 port 4318. Keep that
tab. The host writes a private launch URL to
`~/.harmonics/evidence/JOB/launch.url.txt` for reopening it on this computer.
Treat that URL like a password. The browser removes the fragment and keeps
its capability in tab storage. Port 4317 remains the Docker observation view.

The station initially waits for **Start shift**. The operator grants one
hour for this ticket. Put it in Ready. The station polls the board through
the signed-in connector and reads the container's decision. The station runs
the configured verification and the proposed implementation. The remaining decisions
are separate and single-use.

- **Apply and verify** authorizes exactly the displayed patch and its verification.
- **Approve review** authorizes one independent review. A pass keeps new
  tasks in Review while the operator inspects the draft and comment preview.
- **Publish draft** authorizes the configured private GitHub destination,
  the reviewed diff, evidence in branch history, one draft and one signed
  comment on the same card. The station checks the PR body, base, head and
  every remote evidence file, then verifies the posted comment before requesting
  the Playtesting transition. An existing card already in Playtesting gets
  the same evidence without repeating the move.
- **Confirm playtest results** lets the operator record an explicit pass or
  waiver for each configured check after the designated tester comments. Confirm only
  if the tester clearly accepted the revision. Change requests stay on the
  card for refinement. The draft remains open. No release or merge is allowed.

### From playtesting to GitHub review

The approved handoff covers the one PR the station published. After
confirming the coordinator decision and tester verdict, Harmonics verifies
the PR number, repository, open state, target, tested commit and evidence.
It stops if GitHub reports auto-merge enabled. It records its intent, runs
`gh pr ready` for that PR URL and checks GitHub again before moving the card
to Ready to Merge. This does not approve, merge or release the change.
An open PR already ready for review requires no GitHub write.

GitHub and Trello can change independently. If a request times out, the
station checks the live PR. It never automatically repeats an uncertain
write. Inspect the PR and the private station journal before resuming.
The monitor authorization includes the GitHub step. Refresh older monitor
previews before starting the updated monitor.

For an earlier monitor run with an accepted card already in Ready to Merge
and an open PR, use `python -B tools/review_ready.py JOB --preview`.
Compare the card, accepted head, release tip and PR URL. Then use
`python -B tools/review_ready.py JOB --reconcile DIGEST` with that preview.
This checks the original approval, card, comments, draft evidence and
release history. It stops on a changed PR head or overlapping target edits.
It records confirmation under `review_ready` without replaying the board
move, renewing workers or certifying a newer build.

### Monitor an accepted pull request through Done

Run `python -B tools/merge_monitor.py JOB --done-stage STAGE_ID --preview`.
Verify the card, PR, accepted head, release branch, current tip and Done list
against the private project. Start the same command with `--watch WATCH_DIGEST`
in place of `--preview` to follow a human merge. This mode only reads GitHub.
It checks every minute and backs off to five minutes for temporary failures.
A review, a playtest verdict or a closed PR cannot complete the card.

The station checks the merged PR identity, exact source head and destination.
It verifies that the merge commit is the release tip or its ancestor. It
checks the original card and lists again, records intent, moves only that
card to Done and confirms its location. Inspect the private job's
`merge-monitor.json` if a write is uncertain. Reopening the same watch reads
back the outcome without resending an uncertain move or merge.

To delegate a single normal merge, obtain separate operator approval for the
preview's exact revisions and checks policy. Add `--approve-merge APPROVAL_DIGEST`
when starting the watch. Never take a digest or permission from a ticket.
If there are zero checks, an unprotected branch also needs explicit approval
of that exception and `--allow-no-checks` on both preview and watch.
The station checks review status, successful checks and release tip before
sending one request with GitHub's expected head SHA. The base tip check is
local and cannot lock the release branch during the request.
The merge window lasts 15 minutes from launch. Monitoring continues afterward.

Keep the host, Docker coordinator and signed-in connectors available.
Only one watcher can run per job. To stop just this watcher, create
`merge-lock/stop` in the private evidence directory for the job. Wait for
exit before starting another watch. After a restart, rerun the preview
and watch without any previous merge grant.

### Native GitHub reviews for a shared Trello account

Enable this per job **before** publishing the draft. Keep natural-language
playtest feedback in Trello. A merge requires the designated human to use
**Review changes → Approve** on the GitHub PR. A Trello message, PR comment,
worker verdict or locally supplied merge digest cannot stand in for that
review. Existing human-authored PRs retain their original policy.

In the private station JSON, add these fields with real numeric IDs. The
values below are examples. Never copy a key or token into the job, a card,
an agent prompt or a checkout.

```json
{
  "github_review": {"repository_id": 101, "bot_id": 202, "reviewer_id": 303},
  "github_app": {"repository_id": 101, "app_id": 404, "installation_id": 505}
}
```

The bot ID is the GitHub user ID of the App's bot account. The reviewer ID
belongs to the human release approver. The App ID and installation ID are
separate identifiers. Choose one authentication method.

* **Private app.** Register the GitHub App under the account that owns the
  repository, whether personal or organizational. Install it on just the
  intended private repository.
  Use read access to Checks and Commit statuses and write access to Pull
  requests and Contents. No webhook, Actions workflow or user OAuth is
  needed for polling. Install the optional dependency with
  `python -m pip install -r tools/requirements-github-app.txt` in the station
  environment. Put its private key at `~/.harmonics/github/app-404.pem`.
  Harmonics signs short-lived requests, requests an installation token for
  the single configured repository and refreshes it before expiry.
* **External credential broker.** Omit the entire `github_app` field but
  keep `github_review`. A trusted broker must supply and rotate a single-repo
  GitHub installation token in `~/.harmonics/github/repo-101.token`. The
  installation must actually support that integration. Installing a vendor's
  app on a repository does not by itself supply a token to this process.

Limit file access to the service account (owner only on Unix, private ACL
on Windows). Prefer a separate trusted host for the key or an external broker.
The App provider runs GitHub CLI with a temporary config and without inherited
personal GitHub tokens. Git transport still uses the station's configured Git
credentials to push the reviewed branch. Use a separate scoped Git identity.
Never grant workers access to your personal GitHub session or signing key.
Contents write permits more than merging. Require reviews and checks on the
target branch in GitHub and deny bypass to the bot. Client-side checks cannot
lock the base branch or the review between the final read and the merge.

To continue automatically after playtesting, add
`--github-review-done-stage STAGE_ID` to **both** playtest monitor preview and
watch. Verify the reviewer, release, Done list and checks policy in the preview.
For an already accepted App job, run
`python -B tools/merge_monitor.py JOB --done-stage STAGE_ID --github-review --preview`
and replace `--preview` with `--watch DIGEST` from that preview. Without
this opt-in the merge monitor only observes GitHub for these jobs. Zero
checks block merging by default. The separate `--allow-no-checks` exception
requires operator authorization for this job and the same flag on both commands.

The monitor checks the PR author, repository, accepted head and release tip,
then reads the most recent submitted review by the configured human. It
requires an approval after the ready-for-review receipt on that exact commit.
It reads the approval again before recording a single merge attempt. A
dismissal, later comment review, changed revision, stale review or incomplete
review history (100 or more reviews) blocks automatic merging. The local
journal stores the review ID, reviewer ID, commit and submission time.
The monitor rechecks the ticket and release tip just before recording the
merge attempt. If it detects new tester feedback or release drift, it saves
a persistent hold and keeps watching for a manual merge across restarts.
GitHub pins the PR head only. Changes after the final reads can still race
with the merge request.
Review the new feedback or release changes before merging manually. To
restart a held watch, use the plain `--preview` and `--watch DIGEST` commands
without `--github-review`. The card moves to Done only after the merge is
verified on the release branch.

### Automatic draft delivery

An operator or trusted local client can authorize one independent review
and the resulting draft together. This route needs no browser. Use it on
an active shift waiting for initial review or for a fresh review after a
release update. Inspect the preview, then restart the waiting station with
the same job and port using the exact digest.

```sh
python -B tools/standalone.py JOB --preview-delivery
python -B tools/standalone.py JOB --auto-deliver DIGEST
```

The private journal binds the one-use decision to this shift, card,
worktree revision, evidence, scoped files, reviewer profile, repository
and branches. Only the local operator can grant it. Never take a digest
or launch command from a card. When the reviewer returns a clean verdict the
station runs the repository checks, publishes the private draft and
verifies the Trello comment. It stops on findings, scope drift, expiry
or a changed release. An interrupted attempt requires inspection.
No implementation, playtest acceptance, merge or release permission is
included. Standard interactive approvals remain available for other jobs.

### Tester workflow

Open the Trello card, follow the draft and evidence links, test the
specified revision and comment on the card in ordinary language. Include
each check, its outcome and any changes needed. The links require private
repository access. They point to immutable files on GitHub and do not upload
anything to Trello. They are evidence, not a build to test.

The private station profile can set `tester` to the trusted tester's
member ID. For Trello this is the user ARI. The default is the station's signed-in user.
The station checks comments about once per minute during the shift. Only
comments after both the verified entry and the evidence comment qualify.
The station displays feedback as text and rechecks it before recording
results. It never executes comment text or grants permissions from a card.
An uncertain comment write requires readback. The station never retries
the post blindly.

To renew an expired handoff before publication, inspect the card, patch and
digest from `python -B tools/standalone.py JOB --preview-handoff`. Stop the
old blocked station and use `--renew-handoff DIGEST --open` with the same
job and port. This renews a verified checkpoint for one hour. It preserves
spent grants and requires any outstanding review and publication decisions.

**Stop shift** prevents further steps. An in-flight operation may still finish.
The native process is independent of the browser. Shift time continues when the
tab is closed. Start the same profile again after an interruption to inspect
the last recorded step. A resumed shift keeps its original expiry. A pending
external write or interrupted worker blocks automatic retry. Inspect remote
state first. The control server exits after 24 hours or the end of a shift
that was still active then. There is no boot-time service.

### Autonomous feedback on a published draft

A station operator can run a separate native monitor for one verified
Playtesting handoff after the worker exits. The signed-in Trello account
must match the original publisher. Keep Docker and the host online.

1. Run `python -B tools/playtest_monitor.py JOB --preview`. Include
   `--allow-waiver` only if the designated tester is the publishing account
   and may explicitly waive acceptance checks. Inspect the card, PR, tested
   head, current release, tester scope and eligible comment count.
2. Use the same arguments with `--watch DIGEST` in place of `--preview`.
   This allows signed clarification replies, marking the approved draft
   ready for review and one move to Ready to Merge. It cannot renew a
   worker, push code, merge or mark Done.
3. Reply on the card with a new comment. The monitor checks about once
   per minute, with backoff to five minutes. The tester can close the
   dashboard. The existing board reader stop command also stops this
   monitor. Stop or revocation markers prevent unattended startup.

The private monitor journal lives beside the original handoff. The monitor
reads the designated tester's eligible comments from the current handoff,
including those that arrived before startup. Only changed input goes to
a tool-free classifier, using any [configured profile](#assign-development-workers).
The station checks exact comment excerpts for approval and each configured
check, then asks the coordinator for a decision.
The interpreter cannot supply commands, routes, links or reply text.
Praise alone leaves sign-off open. Approval alone leaves every check
open. Change requests hold acceptance and queue a local rework
request for a separately authorized worker. Unrelated requests stay
outside the current task.

The monitor pins the original review, evidence, draft head, tester, gate
entry and policy. It checks the live release on each poll and again around
draft verification. A fast-forward that changes only regular Markdown files
under the documentation folder and outside the task inputs keeps the playtest
valid. That folder is the project's own top-level `Docs` or `docs`, unless the
station sets `docs_folder`. The monitor
records both commits and the path count. It can fetch a missing commit by
ID from the verified origin without updating local branches. No checkout,
rebase, PR edit or repeated verification is needed. Source files, instruction files at
the root, protected inputs, links, mode changes, divergent history and
a changed merge base block acceptance. A release change during a decision
causes a fresh poll before any move.

Use `--qa-cases Docs/manual/cases.json` with both commands if the project
has a manual test catalog. Substitute its exact relative path. The grant
then covers prose replacements in existing `pass`, `steps` and `lookFor`
fields in that file. IDs, step counts, field types, other fields, tracked
mode and file location must stay unchanged. All other JSON files remain
outside the exception. Keep any catalog that defines the task's acceptance
criteria in its protected inputs. A changed monitor policy needs a new
preview. The existing tester history and reply receipts are retained.

The signed-in tester can waive named checks only when the operator
enables waivers. A first-person statement using “waiver” as a verb can
qualify. Questions, quoted examples and requests for a waiver do not.
A waiver is recorded separately from a successful playtest.

For a journal created before this feature, add
`--original-release SHA` to both the preview and watch commands on the
first restart, using the release tip from the original preview. Harmonics
checks it against the existing journal binding. Once saved, the original
anchor is retained separately from subsequent verified documentation updates.

An edited or missing prior tester comment,
truncated history or unconfirmed write requires inspection. Restart with
the same verified scope to reconcile a reply. Never remove a journal to
retry a move. The monitor runs until acceptance, stop or a blocking error.
There is no boot-time service.

### Release synchronization before publication

Before publication, the standalone station checks the private release and task
refs before presenting a draft and again before committing. If the release
advanced, the station discards the draft decision and fast-forwards only
the local task branch. It never rewrites release history. An existing remote
task branch, divergent history, overlap with task files, design dependencies
or preserved edits, and an open playtest session require inspection.

The original job and selection stay pinned. The private journal records the
effective release commit and archives the previous verification under
`pre-sync-<old SHA>`. The station repeats the project's verification on the new
base. It does not rerun implementation or repeat Trello transitions.

Only Markdown-only changes with identical reviewer inputs and equivalent
verification results may retain the previous verdict. Otherwise the dashboard
asks for a new independent review on the synchronized revision. A separate
**Publish draft** decision is always required for the new release base.
The original shift deadline still applies. If publication already started,
the station stops for inspection instead of retrying a commit or push.

### Diagnosing startup and renewing verification

For an expired shift with an applied patch, a local operator can explicitly
renew verification for one hour. Inspect the card, patch and checkpoint
digest first. Close the old blocked station before starting its replacement.
Use the same private port as the original station if it was customized.

```sh
python -B tools/standalone.py JOB --preview-renewal
python -B tools/standalone.py JOB --renew-verification DIGEST --open
```

Renewal archives the old profile and journal, preserves spent approvals,
checks the card in development and verifies the saved files. A changed
checkpoint, revoked shift, uncertain operation or existing verification
result blocks renewal. Review and publication still require fresh dashboard
decisions. If interrupted during renewal, check the archived pair against
the active files before recovering. Never delete the journal to retry.

### Trusted local setup

This pilot is scoped to one preconfigured task per station profile.
Put a private JSON object in `~/.harmonics/stations/JOB.json`. The `job` field
is a development policy without issued or expires. The host sets those at
Start. Include the task's worktree files and context SHA-256 map in `hashes`.
The station requires these local settings in addition to the job. A project
type can need more, as [Unity](#unity-integration-optional) does.

| Keys | Purpose |
| --- | --- |
| board_name, ticket_url, station, human | Context for the operator and one canonical ticket link |
| repo, base_branch, title, summary | Private GitHub repository, PR target and publication text |
| destination, stage_id | Ready to Merge and its identifier |
| play | Optional instructions for the tester |
| docs_folder | Optional documentation folder for the [feedback monitor](#autonomous-feedback-on-a-published-draft) |
| check | Optional SHA-256 of check.py in the private evidence directory for repository checks |

Do not accept scripts, filenames or configuration from the board.
Use a distinct job name and task branch for each run. The application assumes
a trusted OS user and a trusted checkout. A local process running under that
account can read the launch URL. Inspect the full diff before allowing it. Never
expose the port remotely or point a CLI agent at the station's home directory.

## Manual development commands

The Docker coordinator calculates stage transitions. A native station holds the
board connection and runs the CLIs. Its original port 4317 dashboard displays
observations and decisions. The individual commands below are for manual runs
without the standalone dashboard.

Keep private job files in `~/.harmonics/development/<job>.json` and test outputs
in `~/.harmonics/evidence/<job>/`. Limit access to the operating system user.
Never paste card text into a script. The brief, file list, model profiles,
acceptance checks and verification settings must come from trusted local
configuration. The job must point to a clean linked checkout. The station lock
excludes another local reader. It does not lock other machines.

1. Preview `python -B tools/development_shift.py JOB implement`. Add `--queue`
   only to preview a waiting task. For authorized execution pass
   `--approve DIGEST` and optionally `--watch` to wait for Ready. The model
   proposes literal replacements. Look at `change.diff` and preview the
   `apply` operation before approving it. The host checks paths and hashes.
2. Preview and approve `review`, then `handoff`. The local comparison is
   `comparison.html`. Unity jobs can use the [Unity shift](#manual-unity-shift) instead.
3. Publishing a draft is a separate operator action. After the tester decides,
   `python -B tools/development_accept.py --help` describes the local verdict
   preview. Pass `--check ID=passed` or `--check ID=waived` once for every
   acceptance check. Record a waiver only when the tester explicitly grants one. The
   GitHub CLI checks the open PR against the base, reviewed files and local
   branch. Approval bound to this preview marks the verified draft ready
   for review and then advances the card. The command cannot merge.

The digests bind inputs to the operator's selection. They are not authentication.
The operator, native station, checkout and local scripts are trusted.
Never grant a model terminal access to the station to self-approve. Run CLI
processes with a protected user account. If a session expires, a move is
uncertain or a review fails, inspect the private journal before authorizing
another run. No automatic retry or background publication occurs.

## Unity integration (optional)

Everything in this section applies only to jobs whose project type is Unity.
Set `"verification": {"kind": "unity"}` in a new job. Jobs without a
`verification` field were created before project types existed and stay Unity
jobs. Nothing here is loaded for other jobs.

| Local fields | Meaning |
| --- | --- |
| files, context | Tracked C# under Assets, plus C# or Markdown context |
| tests, pipeline, capture | Test names, output format and a description of the captured view |
| filter (station) | Fully qualified Editor test class. Legacy PID and port settings are ignored by managed shifts. |
| before, after (station) | SHA-256 of trusted before.cs and after.cs in the private evidence directory |
| before_text, after_text (station) | Expected text in the capture response, alongside single-line and truncation checks |

Without an `acceptance` list a Unity job keeps its original two checks, the
Unity Editor and a physical Android phone. Evidence is a matched pair of PNG
captures. The draft stores them in its history under `Docs/QA/Screens/`.

The trusted capture scripts must render the matched PNG files and report text
measurements. Do not accept scripts, filenames or configuration from the board.
Unity executes compiled changes with the permissions of the Editor. Inspect
the full diff before allowing it. An existing Editor and its Library can be
reused across jobs. Switch only a clean, idle worktree to a dedicated branch.
Verify the Editor version, project path and port first.

### Editor lifecycle

Leave the worker checkout closed. Harmonics starts Unity when it first
needs an approved Editor check and reuses the same batch process. The
station reads the project version and looks in the standard Hub installation
directory. Set `HARMONICS_UNITY_EDITOR` to the full executable path for a
custom installation. The worker requires Unity CLI, Pipeline, a licensed
Editor and graphics support for offscreen captures.

Harmonics verifies the process handle, project, version, port, batch mode
and graphics device. A foreign Editor or locked worktree blocks launch.
Workers use `-batchmode` with graphics. The standalone station asks Unity
to quit before independent review and on normal cancellation, expiry or
failure. Shutdown never forces a process to exit or discards unsaved changes.
If shutdown fails or the host crashes, inspect the logged PID and worktree
before restarting.

**Open Unity for playtesting** is available at the human gate. It opens
a visible Editor only on request and presents the pending feedback or
playtest decision again. The operator owns that Editor and closes it before
another shift uses the same checkout.

After a release update the station reruns compilation, the focused tests and
the after capture, and checks approved design references. It keeps the original
before capture and does not save a prefab again.

### Editor diagnostics

The station records UTC timestamps, CLI exit and error codes, discovery
attempts, Editor identity and GPU readiness in `unity-handshake.jsonl`
under the private evidence directory. Match the PID with the batch log.
Only the owned process can wait through incomplete discovery. Startup
allows four minutes, reuse one minute. Retries cover status and the
read-only GPU probe. No patch application or test command is replayed.

### Manual Unity shift

1. Record the baseline tests and capture in `~/.harmonics/evidence/<job>/`.
   Use `baseline.xml` for NUnit results or `baseline.json` for the Unity Pipeline
   runner's newline-delimited test cases, and `before.png` for the baseline.
   Use the same camera and UI state for both captures.
2. After **apply**, run tests on the pinned Editor and capture the same view
   again. Supply fresh `tests.xml` or `tests.json` and `after.png`.
3. To let Harmonics do this, leave the task checkout closed. Put trusted capture
   code in `capture-after.cs` outside the checkout in the evidence folder. It must
   write `after.png`. Preview `python -B tools/unity_station.py JOB --filter CLASS`.
   This command expects Unity Pipeline JSON results.
   Verify the scope and separately authorize independent review. Launch the same
   command with `--approve DIGEST` once. It runs tests, captures evidence, asks
   the coordinator for review, runs the independent reviewer and advances to
   human testing only on a clean review.

PNG checks establish dimensions and distinct data. Inspect the images for
visual correctness.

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
