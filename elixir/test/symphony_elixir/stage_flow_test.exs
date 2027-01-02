defmodule SymphonyElixir.StageFlowTest do
  use ExUnit.Case, async: true

  alias SymphonyElixir.StageFlow

  @time "2026-01-02T03:04:05Z"
  @input %{
    "ticket" => "Test0001",
    "sample" => "sample1",
    "queue" => "Queue",
    "trigger" => "Selected",
    "steps" => [%{"stage" => "Draft", "worker" => "Writer"}, %{"stage" => "Proof", "worker" => "Editor"}],
    "gate" => "Signoff",
    "receipts" => [],
    "halted" => false
  }

  defp plan(state, count) do
    input = Map.put(@input, "receipts", List.duplicate(@time, count))
    StageFlow.plan(input, [%{identifier: "unrelated", state: "Selected"}, %{identifier: "Test0001", state: state}])
  end

  test "a custom route advances only after confirmed handoffs and ends with a person" do
    assert nil == StageFlow.plan(nil, [])
    assert %{status: "waiting", target: nil} = plan("Queue", 0)
    assert %{status: "move", actor: "Coordinator", target: "Draft"} = plan("Selected", 0)
    assert %{status: "move", actor: "Writer", target: "Proof"} = plan("Draft", 1)
    assert %{status: "move", actor: "Editor", target: "Signoff"} = plan("Proof", 2)
    assert %{status: "human", actor: "Human", target: nil} = plan("Signoff", 3)
    assert %{status: "blocked", target: nil} = plan("Selected", 2)
    assert %{status: "blocked", target: nil} = plan("Signoff", 1)
  end

  test "invalid, ambiguous, missing and stopped flows never direct a move" do
    item = %{identifier: "Test0001", state: "Selected"}
    assert %{status: "blocked"} = StageFlow.plan(@input, [])
    assert %{status: "blocked"} = StageFlow.plan(@input, [item, item])

    for patch <- [
          %{"halted" => true},
          %{"gate" => "Selected"},
          %{"steps" => []},
          %{"steps" => [nil]},
          %{"queue" => ""},
          %{"receipts" => ["invalid"]},
          %{"receipts" => List.duplicate(@time, 4)}
        ] do
      assert %{status: "blocked"} = StageFlow.plan(Map.merge(@input, patch), [item])
    end
  end

  test "blocked plans retain only valid correlation fields even when feedback is rejected" do
    issues = [%{identifier: "Test0001", state: "Selected"}]
    blocked = %{status: "blocked", ticket: "Test0001", sample: "sample1"}
    assert blocked == StageFlow.plan(@input, [])
    assert blocked == StageFlow.plan(Map.delete(@input, "steps"), issues)
    assert blocked == StageFlow.plan(Map.put(@input, "feedback", %{}), issues)
    assert %{status: "blocked"} == StageFlow.plan(%{@input | "sample" => nil}, issues)
    assert %{status: "blocked"} == StageFlow.plan(%{}, issues)
  end

  test "live steps require a successful receipt from the assigned worker before moving" do
    report = %{
      "actor" => "Writer",
      "result" => "pass",
      "finished" => @time,
      "model" => "test",
      "basis" => "requested",
      "effort" => "low",
      "summary" => "Verified",
      "raw" => "hidden"
    }

    input = Map.merge(@input, %{"receipts" => [@time], "reports" => []})
    item = [%{identifier: "Test0001", state: "Draft"}]
    assert %{status: "work", target: nil} = StageFlow.plan(input, item)
    assert %{status: "move", target: "Proof", reports: [safe]} = StageFlow.plan(%{input | "reports" => [report]}, item)
    refute Map.has_key?(safe, "raw")

    for invalid <- [nil, [%{}], [%{report | "actor" => "Editor"}], [%{report | "result" => "fail"}], [report, report]] do
      assert %{status: "blocked"} = StageFlow.plan(%{input | "reports" => invalid}, item)
    end

    assert %{status: "blocked"} = StageFlow.plan(%{input | "receipts" => [@time, @time]}, item)
  end
end
