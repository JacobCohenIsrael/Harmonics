---
tracker:
  kind: trello
  active_states: []
  terminal_states: []
polling:
  interval_ms: 10000
workspace:
  root: /tmp/workspaces
agent:
  max_concurrent_agents: 1
codex:
  command: "/bin/false"
  thread_sandbox: read-only
  turn_sandbox_policy:
    type: readOnly
observability:
  dashboard_enabled: false
server:
  host: "0.0.0.0"
  port: 4000
---

Harmonics read-only board snapshot. No agent work is permitted.
