# Harmonics

Harmonics coordinates work between people and AI agents. It follows a task
from a board, tracks who owns each step, and records the evidence a person
needs to review the result. It is not tied to one AI provider, programming
language or type of project. Once a shift starts, you can close the chat.
The coordinator and worker station keep running.

Harmonics is an experimental fork of [OpenAI Symphony](https://github.com/openai/symphony).

[Try the demo](#try-the-demo) · [Runbook](HARMONICS.md) · [Private project setup](HARMONICS.md#private-projects) · [Verification](HARMONICS.md#verify-a-change)

## Roles and stages

A project defines its stages, the work at each stage, and where a person
takes over. For example, the [included editorial workflow](examples/workflow.example.json)
sends a draft to an editor and waits for a human to sign off.

```mermaid
flowchart LR
    A[Intake] --> B[Selected] --> C[Draft] --> D[Proof] --> E[Signoff]
```

In a software workflow, **implementation and review are roles**. Any
configured agent can take either one. The two built-in agent CLIs, Claude
and Codex, work in both directions. Review always uses a fresh session and
**a different model**. Automatic assignment prefers a model from another
provider, then another model from the same provider. Harmonics refuses a
job that would let a model review its own work.

Each project supplies its own checks. A [live Python example](HARMONICS.md#run-a-live-python-example)
asks one agent to fix a pagination bug and another to review the patch.
You choose which. It compares function outputs before and after in isolated containers.
Other project types plug in through the same [adapter](HARMONICS.md#project-types).
An optional [Unity integration](HARMONICS.md#unity-integration-optional) is included.

## Follow a software change

Suppose a tester reports that the last page of a list is missing. The team
can follow the fix from Trello to GitHub.

1. **Start the work.** An operator authorizes a card, a worktree, and the
   files the worker may edit. Moving the card to Ready triggers pickup.
2. **Check the change.** The implementation agent proposes a patch. With
   permission, the station applies it, runs the project checks, and records
   the results before and after. A separate reviewer checks that revision.
3. **Collect feedback.** After review and authorized publication, a tester
   opens the draft PR and comparison from the card. A comment like “Page 3
   is still empty in the browser” can prompt clarification or pause acceptance
   until a new revision is authorized.
4. **Request GitHub review.** The job lists its acceptance checks, such as a
   browser and a command line. Once each one passes or receives an explicit
   waiver, the draft becomes ready for review and the card moves to Ready
   to Merge. Accepting the change in Trello grants no merge permission.
5. **Confirm delivery.** The merge monitor moves the card to Done only after
   verifying the merge on the configured target branch.

## Try the demo

Use **Python 3.11+**, **Docker** with Linux containers, and **Docker Compose 2.23.1+**.
From the repository root, build the coordinator and run both drills.

```sh
docker compose build coordinator
python -B tools/check_workflow.py
python -B tools/check_feedback.py
```

The build downloads dependencies. Each drill then runs the real coordinator
in a disposable container with networking disabled. Board events and worker
responses are simulated. You don't need a Trello account, GitHub credentials,
AI subscriptions, or a project toolchain.

The first drill prints each handoff and reloads the saved history between
stages. The second exercises clarification, rework, a fresh review, and a
new approval. Look for this final line in the terminal.

```text
Verified clarification, rework, independent review, fresh approval and simulated PR.
```

To explore the **local dashboard** separately, start the default profile.

```sh
docker compose up --build -d --wait
```

Open [the dashboard](http://127.0.0.1:4317/) or inspect [the state API](http://127.0.0.1:4317/api/v1/state).
The dashboard retains the **Symphony Observability** title. It starts empty
because the drills use separate containers. Stop it with `docker compose down`.

## Connect a project

| Component | Where it runs | What it does |
| --- | --- | --- |
| [Coordinator](elixir/lib/symphony_elixir/stage_flow.ex) | Docker | Reads board snapshots, proposes the next step, and displays progress. |
| [Board reader](HARMONICS.md#board-connections) | Host | Observes one project through its chosen connection. Trello is the first provider. |
| [Worker station](HARMONICS.md#standalone-pilot-dashboard) | Host | Checks permissions, launches workers, runs project checks, and records evidence. |
| [Feedback monitor](HARMONICS.md#autonomous-feedback-on-a-published-draft) | Host | Checks the designated tester's comments against the current revision. |
| [Merge monitor](HARMONICS.md#monitor-an-accepted-pull-request-through-done) | Host | Verifies GitHub state before completing the card. |

Start with a [read-only project](HARMONICS.md#private-projects). Trello is the
first board supported by the project launcher. See the [station setup](HARMONICS.md#trusted-local-setup)
for the private settings of a job.
The [GitHub App approval path](HARMONICS.md#native-github-reviews-for-a-shared-trello-account)
has offline coverage and still needs a live installation test.

> [!IMPORTANT]
> Moving a card to Ready cannot grant new permissions. The native station and
> project tools run with the host user's access. Keep the host online during a shift,
> keep both dashboards local, and store profiles, credentials, and evidence
> outside the checkout. Harmonics stores private job data under `~/.harmonics/`. Review the
> [publication safeguards](HARMONICS.md#before-publishing) before pushing.

## Upstream and license

See the [Symphony specification](SPEC.md) and [Elixir implementation guide](elixir/README.md)
for the upstream architecture. Harmonics retains the [Apache 2.0 license](LICENSE)
and [OpenAI copyright notice](NOTICE).
