defmodule SymphonyElixir.FeedbackGate do
  @moduledoc "Project a revision-bound human verdict onto an already checked workflow."

  @spec project(map(), map()) :: map()
  def project(plan, %{"feedback" => feedback}) do
    with %{reports: reports, timeline: [_, first | _]} when is_list(reports) <- plan,
         %{"revision" => rev, "state" => state, "destination" => destination, "preview" => preview} <- feedback,
         true <- is_integer(rev) and rev in 1..4,
         true <- valid_destination?(destination, plan.timeline),
         true <- is_list(preview) and length(preview) <= 12 and Enum.all?(preview, &valid_sample?/1) do
      details = %{revision: rev, state: state, preview: Enum.map(preview, &Map.take(&1, ~w(label value color)))}
      gate_plan(Map.put(plan, :feedback, details), first.stage, destination)
    else
      _ -> %{status: "blocked"}
    end
  end

  def project(plan, _), do: plan

  defp valid_destination?(destination, timeline) do
    is_binary(destination) and byte_size(destination) in 1..120 and
      Enum.all?(timeline, &(&1.stage != destination))
  end

  defp valid_sample?(%{"color" => color, "label" => label, "value" => value})
       when is_binary(color) and is_binary(label) and is_binary(value) do
    byte_size(label) <= 32 and byte_size(value) <= 32 and Regex.match?(~r/\A#[0-9a-fA-F]{6}\z/, color)
  end

  defp valid_sample?(_), do: false

  defp gate_plan(%{feedback: %{state: "working"}, status: status} = plan, _, _)
       when status in ["work", "move"], do: plan

  defp gate_plan(%{feedback: %{state: state}, status: "human"} = plan, first, destination) do
    case state do
      "waiting" -> plan
      "clarify" -> %{plan | status: "clarify"}
      "revise" when plan.feedback.revision < 4 -> %{plan | status: "revise", target: first}
      "approve" -> %{plan | status: "approve", target: destination}
      _ -> %{status: "blocked"}
    end
  end

  defp gate_plan(%{feedback: %{state: "accepted"}, current: destination} = plan, _, destination)
       when length(plan.receipts) == length(plan.timeline) - 1 do
    %{plan | status: "accepted", target: nil}
  end

  defp gate_plan(_, _, _), do: %{status: "blocked"}
end
