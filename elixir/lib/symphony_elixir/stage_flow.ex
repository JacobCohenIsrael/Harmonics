defmodule SymphonyElixir.StageFlow do
  @moduledoc """
  Pure planner for a single authorized drill. Each step needs a confirmed
  previous handoff and a fresh matching observation. The host owns write access.
  """

  @spec plan(map() | nil, [map()]) :: map() | nil
  def plan(nil, _issues), do: nil

  def plan(%{"ticket" => ticket, "sample" => sample} = input, issues) do
    if label?(ticket) and label?(sample) do
      input |> build_plan(issues) |> Map.merge(%{ticket: ticket, sample: sample})
    else
      %{status: "blocked"}
    end
  end

  def plan(_, _), do: %{status: "blocked"}

  defp build_plan(
         %{
           "ticket" => ticket,
           "queue" => queue,
           "trigger" => trigger,
           "steps" => steps,
           "gate" => gate,
           "receipts" => receipts,
           "halted" => halted
         } = input,
         issues
       )
       when is_list(steps) and length(steps) in 1..8 and is_list(receipts) and is_boolean(halted) do
    with true <- Enum.all?(steps, &valid_step?/1),
         stages = [trigger | Enum.map(steps, & &1["stage"])] ++ [gate],
         true <- valid_route?([queue | stages], receipts),
         {:ok, reports} <- reports(Map.get(input, "reports", :simulation), steps, length(receipts)),
         [%{state: current}] <- Enum.filter(issues, &(&1.identifier == ticket)) do
      index = length(receipts)
      workers = ["Coordinator" | Enum.map(steps, & &1["worker"])] ++ ["Human"]
      timeline = Enum.zip_with(stages, workers, &%{stage: &1, actor: &2})
      {status, target} = decide(halted, current, queue, stages, index, reports)

      %{
        status: status,
        current: current,
        target: target,
        actor: Enum.at(workers, index),
        timeline: timeline,
        reports: reports,
        receipts: receipts
      }
      |> SymphonyElixir.FeedbackGate.project(input)
    else
      _ -> %{status: "blocked"}
    end
  end

  defp build_plan(_, _), do: %{status: "blocked"}

  defp valid_step?(%{"stage" => _, "worker" => worker}), do: label?(worker)
  defp valid_step?(_), do: false

  defp valid_route?(names, receipts) do
    Enum.all?(names, &label?/1) and Enum.uniq(names) == names and
      length(receipts) <= length(names) - 2 and Enum.all?(receipts, &timestamp?/1)
  end

  defp label?(text), do: is_binary(text) and byte_size(text) in 1..120 and String.trim(text) != ""
  defp timestamp?(text), do: is_binary(text) and match?({:ok, _, 0}, DateTime.from_iso8601(text))

  defp reports(:simulation, _, _), do: {:ok, nil}

  defp reports(items, steps, index) when is_list(items) and length(items) <= length(steps) do
    count = length(items)

    if count in max(0, index - 1)..index and Enum.all?(Enum.zip(items, steps), &verified?/1) do
      {:ok, Enum.map(items, &Map.take(&1, ~w(actor model basis effort finished summary)))}
    else
      :invalid
    end
  end

  defp reports(_, _, _), do: :invalid

  defp verified?({%{"actor" => actor, "result" => "pass", "finished" => at} = report, %{"worker" => actor}}) do
    timestamp?(at) and Enum.all?(~w(model basis effort summary), &label?(report[&1]))
  end

  defp verified?(_), do: false

  defp decide(halted, current, queue, stages, index, reports) do
    cond do
      halted -> {"blocked", nil}
      index == 0 and current == queue -> {"waiting", nil}
      current != Enum.at(stages, index) -> {"blocked", nil}
      index == length(stages) - 1 -> {"human", nil}
      is_list(reports) and length(reports) < index -> {"work", nil}
      true -> {"move", Enum.at(stages, index + 1)}
    end
  end
end
