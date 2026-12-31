FROM elixir:1.19.5-otp-28-slim@sha256:597474ac81f0d0bfa4d67546c2591a033315a2b9e6ab2f1a22824af9c913066a AS base
ENV ERL_FLAGS="+S 2:2"

FROM base AS dependencies
WORKDIR /src
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates make gcc libc6-dev
RUN mix local.hex --force && mix local.rebar --force
COPY elixir/mix.exs elixir/mix.lock ./
COPY elixir/config/ config/
RUN mix deps.get --only dev --check-locked && mix deps.compile

FROM dependencies AS build
COPY elixir/lib/ lib/
COPY elixir/priv/ priv/
RUN mix build

# Cache the test toolchain separately from application source.
FROM dependencies AS checks
RUN apt-get update && apt-get install -y --no-install-recommends git g++ cmake
RUN mix deps.get --check-locked && MIX_ENV=test mix deps.compile
COPY elixir/lib/ lib/
COPY elixir/priv/ priv/
COPY elixir/.formatter.exs elixir/Makefile elixir/WORKFLOW.md ./
COPY elixir/test/ test/
# Run with --no-cache-filter verify to refresh the audit and execute every check.
FROM checks AS verify
RUN mix hex.audit
RUN --network=none HEX_OFFLINE=1 make all

FROM base
WORKDIR /app
COPY --from=build /src/bin/symphony /app/symphony
COPY WORKFLOW.local.md /app/WORKFLOW.md
COPY WORKFLOW.trello.md /app/WORKFLOW.trello.md
ENV HOME=/tmp
USER 10001:10001
EXPOSE 4000
# This upstream escript requires an explicit acknowledgement even in memory mode.
# The image contains no agent binaries. The workflow disables execution as well.
ENTRYPOINT ["/app/symphony", "--i-understand-that-this-will-be-running-without-the-usual-guardrails", "--logs-root", "/tmp/log"]
CMD ["/app/WORKFLOW.md"]
