from app.services.reply_summary import summarize_reply

EMPTY = {
    "status": None,
    "response_time_ms": None,
    "step_count": None,
    "slowest_step": None,
    "failed_steps": [],
    "tool_calls": [],
    "knowledge_articles": None,
}


def step(name, node_type, start, end=None, time_taken=None, status="success", **extra):
    return {
        "name": name,
        "type": node_type,
        "status": status,
        "startTime": start,
        "endTime": end,
        "time_taken": time_taken,
        **extra,
    }


def reply(steps, time_taken, run_started, status="success", failed_nodes=None, tool_events=None):
    return {
        "status": status,
        "failed_nodes": failed_nodes or [],
        "row_agent_response": {
            "state": {
                "time_taken": time_taken,
                "execution_start_time": run_started,
                "nodeExecutionStatus": steps,
            },
            "tool_events": tool_events or [],
        },
    }


def kb_search(start, *article_ids, status="success"):
    sources = [{"id": f"KB:1#{article_id}", "title": article_id} for article_id in article_ids]
    return step("Help centre", "knowledgeBaseNode", start, start + 5, 5, status=status, sources=sources)


class TestSummarizeReply:
    def test_a_turn_with_a_tool(self):
        steps = {
            "acc_in": step("Start", "chatInputNode", 1000, 1003, 3),
            "acc_agent": step("Shop Desk", "agentNode", 1005, 7187, 6182),
            "acc_ptool": step("order_lookup", "toolBuilderNode", 5000, 5375, 375),
            "acc_ptool_py": step("order_lookup step", "pythonCodeNode", 5010, 5367, 357),
            "acc_out": step("Finish", "chatOutputNode", 7190, 7194, 4),
        }
        tools = [{"tool_name": "order_lookup", "status": "succeeded", "input": {"id": 7}}]

        summary = summarize_reply(reply(steps, 6212, 999, tool_events=tools))

        assert summary == {
            "status": "success",
            "response_time_ms": 6212,
            "step_count": 5,
            "slowest_step": {"name": "Shop Desk", "ms": 6182},
            "failed_steps": [],
            "tool_calls": [{"name": "order_lookup", "status": "succeeded"}],
            "knowledge_articles": None,
        }

    def test_failed_steps_are_named_or_labelled_by_their_type(self):
        failed = [
            {"node_id": "n2", "name": "Order agent", "type": "agentNode", "error": "boom"},
            {"node_id": "n3", "name": "", "type": "apiToolNode", "error": "timeout"},
        ]

        summary = summarize_reply(reply({}, 900, 1000, status="partial", failed_nodes=failed))

        assert summary["status"] == "partial"
        assert summary["failed_steps"] == ["Order agent", "API Tool"]

    def test_a_failed_row_without_state(self):
        failed = [{"node_id": "guard", "name": "", "type": "", "error": "blocked"}]

        summary = summarize_reply({"status": "failed", "failed_nodes": failed, "row_agent_response": {}})

        assert summary == {**EMPTY, "status": "failed", "failed_steps": ["guard"]}

    def test_a_paused_turn_has_no_wait_and_skips_the_running_step(self):
        steps = {
            "acc_in": step("Start", "chatInputNode", 1000, 1006, 6),
            "acc_agent": step("Shop Desk", "agentNode", 1009, None, None, status="running"),
            "acc_returns": step("Returns", "subAgentNode", 2500, None, 7015),
        }

        summary = summarize_reply(reply(steps, 0, 998))

        assert summary["response_time_ms"] is None
        assert summary["slowest_step"] == {"name": "Returns", "ms": 7015}

    def test_a_resumed_turn_counts_only_this_runs_share_of_a_step(self):
        steps = {
            "acc_agent": step("Shop Desk", "agentNode", 21171, 47356, 26185),
            "acc_in": step("Start", "chatInputNode", 21162, 21168, 6),
            "acc_returns": step("Returns", "subAgentNode", 41696, None, 3631),
            "acc_out": step("Finish", "chatOutputNode", 47358, 47360, 2),
        }

        summary = summarize_reply(reply(steps, 1865, 45496))

        assert summary["slowest_step"] == {"name": "Shop Desk", "ms": 1860}

    def test_earlier_runs_of_a_re_run_step_are_not_counted(self):
        steps = {
            "n1": step("Router", "routerNode", 1000, 1010, 10),
            "n1_0": step("Router", "routerNode", 900, 2000, 1100),
        }

        summary = summarize_reply(reply(steps, 50, 800))

        assert summary["step_count"] == 1
        assert summary["slowest_step"] == {"name": "Router", "ms": 10}

    def test_articles_are_counted_once_over_searches_that_did_not_fail(self):
        steps = {
            "kb1": kb_search(1000, "a", "b"),
            "kb2": kb_search(2000, "b", "c"),
            "kb3": kb_search(3000, "d", status="failed"),
        }

        summary = summarize_reply(reply(steps, 100, 900))

        assert summary["knowledge_articles"] == 3

    def test_odd_shapes_give_an_empty_summary(self):
        odd = [
            None,
            "not a trace",
            {"row_agent_response": "x"},
            {"row_agent_response": {"state": {"nodeExecutionStatus": [], "time_taken": True}}},
        ]

        for agent_response in odd:
            assert summarize_reply(agent_response) == EMPTY
