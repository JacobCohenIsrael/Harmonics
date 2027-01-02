defmodule SymphonyElixir.Trello.AdapterTest do
  use SymphonyElixir.TestSupport

  alias SymphonyElixir.Trello.Adapter
  alias SymphonyElixirWeb.Presenter

  @board String.duplicate("a", 24)
  @list String.duplicate("b", 24)
  @card String.duplicate("c", 24)
  @other String.duplicate("d", 24)

  setup do
    path = Path.join(Path.dirname(Workflow.workflow_file_path()), "board.json")
    Application.put_env(:symphony_elixir, :trello_snapshot_path, path)
    previous = System.get_env("HARMONICS_TRELLO_BOARD_ID")
    System.put_env("HARMONICS_TRELLO_BOARD_ID", @board)

    on_exit(fn ->
      Application.delete_env(:symphony_elixir, :trello_snapshot_path)
      restore_env("HARMONICS_TRELLO_BOARD_ID", previous)
    end)

    write_workflow_file!(Workflow.workflow_file_path(),
      tracker_kind: "trello",
      tracker_active_states: ["Ready"],
      tracker_terminal_states: ["Done"],
      workspace_root: Path.join(Path.dirname(path), "work")
    )

    %{path: path, settings: Config.settings!().tracker}
  end

  defp snapshot do
    %{
      "id" => @board,
      "name" => "Test board",
      "captured_at" => "2026-01-02T03:04:05Z",
      "lists" => [%{"name" => "Ready", "id" => @list}, %{"name" => "Done", "id" => @other}],
      "cards" => [
        %{
          "id" => @card,
          "idBoard" => @board,
          "idList" => @list,
          "shortLink" => "AbCd1234",
          "closed" => false,
          "name" => "<script>untrusted</script>",
          "description" => "PRIVATE_DESCRIPTION",
          "url" => "javascript:alert(1)"
        }
      ]
    }
  end

  test "provider is observation only, without agent tools or dispatch", %{settings: settings, path: path} do
    assert Tracker.observer(settings) == Adapter
    assert Tracker.observer(%{kind: "memory"}) == nil
    assert Tracker.observer(%{kind: "unknown"}) == nil
    assert :ok = Tracker.validate_config(settings)
    assert %{tool_specs: [], secret_environment_names: secrets} = Tracker.bind_agent_tools()
    assert "TRELLO_TOKEN" in secrets
    assert {:error, :no_snapshot} = Tracker.fetch_issues_by_ids([@card])
    File.write!(path, Jason.encode!(snapshot()))
    assert {:ok, [issue]} = Tracker.fetch_issues_by_states(["READY"])
    assert {:ok, [^issue]} = Tracker.fetch_issues_by_ids([@card])
    assert {:ok, []} = Tracker.fetch_issues_by_states(["Done"])
    assert {:ok, []} = Tracker.fetch_issues_by_ids([@other])
    assert issue.url == "https://trello.com/c/AbCd1234"
    assert issue.description == nil
    refute Issue.routable?(issue, [])
    assert {:ok, %{columns: [%{name: "Ready", count: 1}, %{name: "Done", count: 0}]}} = Adapter.read_only_snapshot(settings)
  end

  test "rejects unscoped, incomplete, cross-board, archived and duplicate input", %{settings: settings, path: path} do
    assert {:error, :invalid_trello_board_id} = Adapter.validate_config(%{provider: %{"board_id" => " "}})
    File.write!(path, "bad json")
    assert {:error, :invalid_snapshot} = Adapter.read_only_snapshot(settings)
    board = snapshot()
    [card] = board["cards"]

    for invalid <- [
          %{},
          %{board | "id" => @other},
          %{board | "captured_at" => "bad"},
          %{board | "lists" => [nil]},
          %{board | "lists" => board["lists"] ++ board["lists"]},
          %{board | "cards" => [card, card]},
          %{board | "cards" => [%{card | "idBoard" => @other}]},
          %{board | "cards" => [%{card | "closed" => true}]},
          %{board | "cards" => [%{card | "idList" => @other <> "9"}]},
          %{board | "cards" => [%{card | "shortLink" => "../other"}]}
        ] do
      File.write!(path, Jason.encode!(invalid))
      assert {:error, :invalid_snapshot} = Adapter.read_only_snapshot(settings)
    end
  end

  test "polls never dispatch or clean up and invalid reads remove old board data", %{path: path} do
    [card] = snapshot()["cards"]
    done = %{card | "id" => @other, "idList" => @other, "shortLink" => "Done1234"}
    workspace = Path.join(Config.settings!().workspace.root, "Done1234")
    File.mkdir_p!(workspace)
    File.write!(path, Jason.encode!(%{snapshot() | "cards" => [card, done]}))
    pid = start_supervised!({Orchestrator, name: __MODULE__.Observer})
    send(pid, :run_poll_cycle)
    payload = Presenter.state_payload(__MODULE__.Observer, 5_000)
    assert payload.board.status == "read_only"
    assert [%{state: "Ready"}, %{state: "Done"}] = payload.board.issues
    assert payload.counts == %{running: 0, blocked: 0, retrying: 0}
    assert File.dir?(workspace)
    refute File.exists?(Path.join(Config.settings!().workspace.root, "AbCd1234"))
    refute Jason.encode!(payload) =~ "PRIVATE_DESCRIPTION"
    assert is_nil(payload.board.monitor)
    assert is_nil(payload.board.flow)

    simulation = %{
      "ticket" => "AbCd1234",
      "sample" => "s1",
      "queue" => "Intake",
      "trigger" => "Ready",
      "steps" => [%{"stage" => "Draft", "worker" => "Writer"}],
      "gate" => "Signoff",
      "receipts" => [],
      "halted" => false
    }

    File.write!(path, Jason.encode!(Map.put(snapshot(), "simulation", simulation)))
    send(pid, :run_poll_cycle)
    assert %{board: %{flow: %{target: "Draft", actor: "Coordinator"}}} = Presenter.state_payload(__MODULE__.Observer, 5_000)

    monitor = %{"connection" => "mcp", "reads" => 2, "changes" => 1, "interval" => 30, "extra" => "PRIVATE_MONITOR"}
    updated = snapshot() |> Map.put("monitor", monitor) |> Map.put("cards", [%{card | "idList" => @other}])
    File.write!(path, Jason.encode!(updated))
    send(pid, :run_poll_cycle)
    refreshed = Presenter.state_payload(__MODULE__.Observer, 5_000)
    assert refreshed.board.monitor == %{connection: "mcp", reads: 2, changes: 1, interval: 30}
    assert [%{state: "Done"}] = refreshed.board.issues
    assert refreshed.counts == payload.counts
    refute Jason.encode!(refreshed) =~ "PRIVATE_MONITOR"
    File.write!(path, "{}")
    send(pid, :run_poll_cycle)
    assert %{board: %{status: "unavailable"}} = Presenter.state_payload(__MODULE__.Observer, 5_000)
  end
end
