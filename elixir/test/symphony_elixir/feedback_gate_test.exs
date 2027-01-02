defmodule SymphonyElixir.FeedbackGateTest do
  use ExUnit.Case, async: true
  alias SymphonyElixir.FeedbackGate

  @plan %{
    reports: [%{}],
    status: "human",
    target: nil,
    current: "Test",
    timeline: [%{stage: "Start"}, %{stage: "Work"}, %{stage: "Test"}],
    receipts: ["a", "b"]
  }
  @sample %{"label" => "Sample", "value" => "Example", "color" => "#fff000", "private" => true}
  @feedback %{"revision" => 1, "destination" => "Accepted", "preview" => [@sample]}

  defp project(state, plan \\ @plan, changes \\ %{}) do
    FeedbackGate.project(plan, %{"feedback" => @feedback |> Map.merge(changes) |> Map.put("state", state)})
  end

  test "human decisions only apply at the gate" do
    assert %{status: "human", feedback: %{preview: [item]}} = project("waiting")
    refute Map.has_key?(item, "private")
    assert %{status: "clarify", target: nil} = project("clarify")
    assert %{status: "revise", target: "Work"} = project("revise")
    assert %{status: "approve", target: "Accepted"} = project("approve")
    assert %{status: "accepted", target: nil} = project("accepted", %{@plan | current: "Accepted", status: "blocked"})
    assert %{status: "work"} = project("working", %{@plan | status: "work"})
    assert %{status: "blocked"} = project("approve", %{@plan | status: "work"})
    assert %{status: "blocked"} = project("accepted")
    assert %{status: "blocked"} = project("revise", @plan, %{"revision" => 4})
    assert %{status: "blocked"} = project("waiting", %{@plan | reports: nil})

    for patch <- [%{"destination" => "Work"}, %{"preview" => [nil]}, %{"preview" => [%{@sample | "color" => "url(x)"}]}] do
      assert %{status: "blocked"} = project("waiting", @plan, patch)
    end
  end
end
