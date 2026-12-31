---
tracker:
  kind: memory
  active_states: ["Ready", "In Development", "Review"]
  terminal_states: ["Done"]
polling:
  interval_ms: 30000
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

Harmonics local smoke test. No agent work is permitted.
