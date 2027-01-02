# Harmonics

Harmonics takes a task from **Trello** through implementation with **Codex**,
independent review with **Claude**, and human playtesting. It publishes a
draft **GitHub** pull request with before-and-after evidence so a tester can
see what changed and give feedback from the card.

Once you start a worker shift, you can close the chat. Harmonics tracks the
handoffs while the coordinator and local station are running.

Harmonics is an experimental fork of [OpenAI Symphony](https://github.com/openai/symphony).
It adds configurable stages, a local worker station, and a playtesting step
that connects a board card to a specific pull request.

[Try the demo](#try-the-demo) · [Runbook](HARMONICS.md) · [Private project setup](HARMONICS.md#private-projects) · [Verification](HARMONICS.md#verify-a-change)

## Follow one task

Suppose a tester reports that a HUD label is hard to read on a phone.
The team can follow that fix from the board to the release branch.

```mermaid
flowchart LR
    A[Ready] --> B[In Development] --> C[Review] --> D[Playtesting]
    D --> E[Ready to Merge] --> F[Done]
    D -. Authorized rework .-> B
```

1. **Start the work.** The operator authorizes one card, a worktree, and a set
   of files. Moving that card to Ready triggers pickup during the shift.
2. **Check the change.** Codex proposes the patch. With permission, the station
   applies it, runs focused Unity tests, and captures the same HUD before and
   after. Claude independently reviews the tested change.
3. **Playtest from Trello.** After a clean review and authorized publication,
   the station posts the draft PR and comparison links on the card. A tester
   can write “The label still clips on the right.” The feedback monitor can
   ask for clarification or hold acceptance for a newly authorized revision.
4. **Review on GitHub.** Once the required playtests pass or receive explicit
   waivers, Harmonics marks the draft ready for review and moves the card to
   Ready to Merge. Playtest approval alone cannot authorize a merge.
5. **Confirm delivery.** The merge monitor moves the card to Done only after
   verifying that the merge commit is on the configured target branch.

The stage names above belong to the Unity pilot. The [example workflow](examples/workflow.example.json)
uses an editorial process with a writer, an editor, and a human signoff.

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
AI subscriptions, or Unity.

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
| [Board reader](HARMONICS.md#board-connections) | Host | Observes one Trello project through MCP or the read-only REST adapter. |
| [Worker station](HARMONICS.md#standalone-pilot-dashboard) | Host | Enforces local permissions, runs the CLIs and Unity, and records evidence. |
| [Feedback monitor](HARMONICS.md#autonomous-feedback-on-a-published-draft) | Host | Checks the designated tester's comments against the current revision. |
| [Merge monitor](HARMONICS.md#monitor-an-accepted-pull-request-through-done) | Host | Verifies GitHub state before completing the card. |

Start with a [read-only project](HARMONICS.md#private-projects). Trello is the
first board supported by the project launcher. The [live Unity workflow](HARMONICS.md#trusted-local-setup)
requires a separate station profile for each task, a licensed Editor with
graphics support, and trusted project-specific tests and capture scripts.

**Pilot status.** The Unity workflow has been exercised with live Trello cards,
local workers, and GitHub PRs. The optional [GitHub App approval path](HARMONICS.md#native-github-reviews-for-a-shared-trello-account)
has offline test coverage and still needs a live installation test.

> [!IMPORTANT]
> Moving a card to Ready cannot grant new permissions. The native station and
> Unity run with the host user's access. Keep the host online during a shift,
> keep both dashboards local, and store profiles, credentials, and evidence
> outside the checkout. Harmonics stores private job data under `~/.harmonics/`. Review the
> [publication safeguards](HARMONICS.md#before-publishing) before pushing.

## Upstream and license

See the [Symphony specification](SPEC.md) and [Elixir implementation guide](elixir/README.md)
for the upstream architecture. Harmonics retains the [Apache 2.0 license](LICENSE)
and [OpenAI copyright notice](NOTICE).
