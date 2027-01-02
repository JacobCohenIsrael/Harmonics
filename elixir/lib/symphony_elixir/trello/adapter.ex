defmodule SymphonyElixir.Trello.Adapter do
  @moduledoc """
  Reads one scoped, open-card snapshot supplied by the host. All cards are
  observations. No tools, commands or secrets cross the tracker boundary.
  """
  @behaviour SymphonyElixir.Tracker

  alias SymphonyElixir.Config
  alias SymphonyElixir.Tracker.Issue

  @id ~r/\A[0-9a-f]{24}\z/
  @short_link ~r/\A[a-zA-Z0-9]{8}\z/

  @impl true
  @spec secret_environment_names(map()) :: [String.t()]
  def secret_environment_names(_settings), do: ["TRELLO_API_KEY", "TRELLO_TOKEN", "TRELLO_API_TOKEN"]

  @impl true
  @spec validate_config(map()) :: :ok | {:error, atom()}
  def validate_config(settings) do
    if matches?(board_id(settings), @id), do: :ok, else: {:error, :invalid_trello_board_id}
  end

  @impl true
  @spec read_only_snapshot(map()) :: {:ok, map()} | {:error, atom()}
  def read_only_snapshot(settings) do
    path = Application.get_env(:symphony_elixir, :trello_snapshot_path, "/tmp/trello-board.json")

    with :ok <- validate_config(settings),
         {:ok, json} when byte_size(json) <= 2_000_000 <- File.read(path),
         {:ok, board} <- Jason.decode(json) do
      normalize(board, board_id(settings))
    else
      {:error, :enoent} -> {:error, :no_snapshot}
      _ -> {:error, :invalid_snapshot}
    end
  end

  @impl true
  @spec fetch_issues_by_states([String.t()]) :: {:ok, [Issue.t()]} | {:error, atom()}
  def fetch_issues_by_states(states) do
    wanted = MapSet.new(states, &String.downcase/1)
    select_issues(&MapSet.member?(wanted, String.downcase(&1.state)))
  end

  @impl true
  @spec fetch_issues_by_ids([String.t()]) :: {:ok, [Issue.t()]} | {:error, atom()}
  def fetch_issues_by_ids(ids) do
    wanted = MapSet.new(ids)
    select_issues(&MapSet.member?(wanted, &1.id))
  end

  defp select_issues(predicate) do
    with {:ok, board} <- read_only_snapshot(Config.settings!().tracker) do
      {:ok, Enum.filter(board.issues, predicate)}
    end
  end

  defp board_id(settings), do: settings.provider["board_id"] || System.get_env("HARMONICS_TRELLO_BOARD_ID")

  defp normalize(%{"id" => id, "name" => name, "lists" => lists, "cards" => cards, "captured_at" => at} = snapshot, id)
       when is_list(lists) and is_list(cards) and is_binary(at) do
    with true <- title?(name) and Enum.all?(lists, &valid_list?/1),
         {:ok, captured, 0} <- DateTime.from_iso8601(at),
         names = Map.new(lists, &{&1["id"], &1["name"]}),
         true <- map_size(names) == length(lists) and Enum.all?(cards, &valid_card?(&1, id, names)),
         true <- Enum.uniq_by(cards, & &1["id"]) == cards and Enum.uniq_by(cards, & &1["shortLink"]) == cards do
      counts = Enum.frequencies_by(cards, & &1["idList"])
      columns = Enum.map(lists, &%{name: &1["name"], count: Map.get(counts, &1["id"], 0)})
      board = %{name: name, captured_at: DateTime.to_iso8601(captured), columns: columns, issues: Enum.map(cards, &issue(&1, names)), monitor: monitor(snapshot["monitor"])}
      {:ok, Map.put(board, :flow_input, snapshot["simulation"])}
    else
      _ -> {:error, :invalid_snapshot}
    end
  end

  defp normalize(_, _), do: {:error, :invalid_snapshot}

  defp monitor(%{"connection" => source, "reads" => reads, "changes" => changes, "interval" => interval})
       when source in ["mcp", "rest"] and interval in 30..3600 and is_integer(reads) and reads > 0 and
              is_integer(changes) and changes >= 0 and changes < reads do
    %{connection: source, reads: reads, changes: changes, interval: interval}
  end

  defp monitor(_), do: nil

  defp valid_list?(%{"id" => id, "name" => name}), do: matches?(id, @id) and title?(name)
  defp valid_list?(_), do: false

  defp valid_card?(%{"idBoard" => board, "idList" => list, "id" => id, "name" => name, "shortLink" => link, "closed" => false}, board, names) do
    matches?(id, @id) and matches?(link, @short_link) and title?(name) and Map.has_key?(names, list)
  end

  defp valid_card?(_, _, _), do: false

  defp matches?(value, pattern), do: is_binary(value) and Regex.match?(pattern, value)
  defp title?(value), do: is_binary(value) and String.trim(value) != ""

  defp issue(card, names) do
    %Issue{
      id: card["id"],
      identifier: card["shortLink"],
      title: card["name"],
      state: names[card["idList"]],
      url: "https://trello.com/c/" <> card["shortLink"],
      dispatchable: false
    }
  end
end
