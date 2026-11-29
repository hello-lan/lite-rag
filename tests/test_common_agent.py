"""公共 agent 模块：JSON 回复解析、参数校验和 ReAct 循环。不访问网络。"""

from __future__ import annotations

import unittest
from unittest import mock

import common.agent as agent_mod
from common.agent import AgentError, ReActAgent, SimpleAgent, Tool, parse_json_reply, run_agent


class ParseJsonReplyTests(unittest.TestCase):
    def test_bare_json(self) -> None:
        self.assertEqual(parse_json_reply('{"a": 1}'), {"a": 1})

    def test_fenced_json(self) -> None:
        reply = '```json\n{"pairs": ["问一", "问二"]}\n```'
        self.assertEqual(parse_json_reply(reply), {"pairs": ["问一", "问二"]})

    def test_json_with_surrounding_prose(self) -> None:
        reply = '切分结果如下：\n{"ok": true}\n以上。'
        self.assertEqual(parse_json_reply(reply), {"ok": True})

    def test_array_reply(self) -> None:
        self.assertEqual(parse_json_reply("```\n[\"甲\", \"乙\"]\n```"), ["甲", "乙"])

    def test_empty_reply_raises(self) -> None:
        with self.assertRaises(AgentError):
            parse_json_reply("   ")

    def test_unparseable_reply_raises(self) -> None:
        with self.assertRaises(AgentError):
            parse_json_reply("这里没有任何 JSON")


class SimpleAgentTests(unittest.TestCase):
    def test_blank_system_prompt_rejected(self) -> None:
        with self.assertRaises(ValueError):
            SimpleAgent("   ")

    def test_run_agent_blank_prompt_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run_agent("", "正文")

    def test_without_tools_is_single_turn(self) -> None:
        agent = SimpleAgent("规则", cfg={}, retries=0)
        with mock.patch.object(agent_mod, "_chat", return_value="回答") as fake:
            self.assertEqual(agent.run("正文"), "回答")
        fake.assert_called_once()


class ReActAgentTests(unittest.TestCase):
    def test_native_tool_call_loop(self) -> None:
        calls: list[tuple[int, int]] = []

        def add(a: int, b: int) -> int:
            calls.append((a, b))
            return a + b

        agent = ReActAgent(
            "需要计算时调用工具。",
            tools=[Tool.from_callable(add, description="加法")],
            cfg={},
            retries=0,
        )
        replies = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "add", "arguments": '{"a": 2, "b": 3}'},
                    }
                ],
            },
            {"role": "assistant", "content": "结果是 5"},
        ]
        requests: list[list[dict]] = []

        def fake_chat(**kwargs):
            requests.append(list(kwargs["messages"]))
            return replies.pop(0)

        with mock.patch.object(agent_mod, "_chat_messages", side_effect=fake_chat):
            result = agent.run("2 + 3 等于多少？")

        self.assertEqual(result, "结果是 5")
        self.assertEqual(calls, [(2, 3)])
        self.assertEqual(len(agent.last_trace), 1)
        self.assertEqual(agent.last_trace[0].tool, "add")
        self.assertFalse(agent.last_trace[0].failed)
        self.assertEqual(
            [m for m in requests[1] if m.get("role") == "tool"][0]["content"],
            "5",
        )

    def test_text_react_protocol_loop(self) -> None:
        def echo(text: str) -> str:
            return f"回声:{text}"

        agent = ReActAgent(
            "需要时调用工具。",
            tools=[Tool.from_callable(echo, description="原样返回")],
            tool_mode="text",
            cfg={},
            retries=0,
        )
        replies = [
            {
                "role": "assistant",
                "content": 'Thought: 需要工具\nAction: echo\nAction Input: {"text": "你好"}',
            },
            {"role": "assistant", "content": "Final Answer: 回声:你好"},
        ]
        requests: list[list[dict]] = []

        def fake_chat(**kwargs):
            requests.append(list(kwargs["messages"]))
            return replies.pop(0)

        with mock.patch.object(agent_mod, "_chat_messages", side_effect=fake_chat):
            result = agent.run("复述：你好")

        self.assertEqual(result, "回声:你好")
        self.assertEqual(requests[0][0]["role"], "user")
        self.assertEqual(requests[1][-1]["role"], "user")
        self.assertTrue(requests[1][-1]["content"].startswith("Observation: 回声:你好"))

    def test_tool_error_is_fed_back(self) -> None:
        def boom() -> str:
            raise RuntimeError("坏了")

        agent = ReActAgent(
            "需要时调用工具。",
            tools=[Tool.from_callable(boom, description="总是失败")],
            cfg={},
            retries=0,
        )
        replies = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "boom", "arguments": "{}"},
                    }
                ],
            },
            {"role": "assistant", "content": "工具不可用，我直接回答。"},
        ]
        requests: list[list[dict]] = []

        def fake_chat(**kwargs):
            requests.append(list(kwargs["messages"]))
            return replies.pop(0)

        with mock.patch.object(agent_mod, "_chat_messages", side_effect=fake_chat):
            result = agent.run("试一下")

        self.assertEqual(result, "工具不可用，我直接回答。")
        self.assertTrue(agent.last_trace[0].failed)
        observation = [m for m in requests[1] if m.get("role") == "tool"][0]["content"]
        self.assertIn("执行失败", observation)

    def test_max_steps_raises(self) -> None:
        agent = ReActAgent(
            "需要时调用工具。",
            tools=[Tool.from_callable(lambda: "ok", name="noop", description="空操作")],
            max_steps=2,
            cfg={},
            retries=0,
        )
        reply = {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "noop", "arguments": "{}"},
                }
            ],
        }
        with mock.patch.object(agent_mod, "_chat_messages", return_value=reply):
            with self.assertRaises(AgentError):
                agent.run("循环")

    def test_run_json_nudges_with_previous_reply(self) -> None:
        agent = ReActAgent(
            "需要时调用工具。",
            tools=[Tool.from_callable(lambda: "ok", name="noop", description="空操作")],
            cfg={},
            retries=0,
        )
        with mock.patch.object(
            agent_mod, "_chat_messages", return_value={"role": "assistant", "content": "结论是 5"}
        ):
            with mock.patch.object(
                agent_mod, "_chat", return_value='{"answer": 5}'
            ) as fake_chat:
                result = agent.run_json("问题")

        self.assertEqual(result, {"answer": 5})
        self.assertIn("结论是 5", fake_chat.call_args.kwargs["text"])


if __name__ == "__main__":
    unittest.main()
