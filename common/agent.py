"""公共的轻量 LLM agent，供切分脚本和查询服务共用。

调用方传入 system_prompt（决策规则、切分策略、输出结构等）和待处理原文 text，
本模块负责按 config.yaml 的 llm 配置调用 OpenAI 兼容接口。

不传 tools 时，行为与旧版一致：一次普通对话。传入 tools 后自动进入 ReAct 循环：
模型请求调用工具 → 本模块执行并回灌 Observation → 模型继续推理，直到给出最终回答。

示例：

    from common.agent import SimpleAgent, Tool, run_agent

    def search(keyword: str) -> str:
        \"\"\"按关键词检索原文。\"\"\"
        return "命中的原文片段……"

    agent = SimpleAgent(
        "先查资料再回答，不要编造。",
        tools=[Tool.from_callable(search)],
    )
    reply = agent.run("公司 2023 年营收是多少？")

    # 或函数式（不传 tools 时与旧行为一致）
    reply = run_agent(system_prompt, raw_text)
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_type_hints

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lite_rag.config import load_config, load_dotenv

log = logging.getLogger("common.agent")

_FENCE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_JSON_NUDGE = "请只输出合法 JSON，不要 Markdown 代码块以外的解释文字。"
_RETRY_SLEEP = 1.0

# 文本 ReAct 协议：兼容不支持原生 function calling 的 OpenAI 兼容接口。
_FINAL_ANSWER = re.compile(r"Final\s*Answer\s*[:：]\s*(.*)", re.IGNORECASE | re.DOTALL)
_ACTION = re.compile(r"^\s*Action\s*[:：]\s*([A-Za-z_][\w.\-]*)\s*$", re.IGNORECASE | re.MULTILINE)
_ACTION_INPUT = re.compile(
    r"^\s*Action\s*Input\s*[:：]\s*(.*?)"
    r"(?=^\s*(?:Observation|Final\s*Answer)\s*[:：]|\Z)",
    re.IGNORECASE | re.MULTILINE | re.DOTALL,
)
_TOOL_UNSUPPORTED_HINTS = ("tool", "function calling", "functions", "unsupported", "不支持")


class AgentError(RuntimeError):
    """调用大模型失败或返回无法解析。"""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True)
class Tool:
    """一个可被 ReAct 循环调用的工具。

    parameters 使用 JSON Schema 的 object 结构，例如：
        {"type": "object", "properties": {"keyword": {"type": "string"}}, "required": ["keyword"]}
    """

    name: str
    description: str
    func: Callable[..., Any]
    parameters: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("tool.name 不能为空")
        if not callable(self.func):
            raise ValueError(f"工具 {self.name} 的 func 必须可调用")
        parameters = dict(self.parameters or {})
        parameters.setdefault("type", "object")
        parameters.setdefault("properties", {})
        if parameters["type"] != "object":
            raise ValueError(f"工具 {self.name} 的 parameters.type 必须是 object")
        object.__setattr__(self, "name", self.name.strip())
        object.__setattr__(self, "parameters", parameters)

    @classmethod
    def from_callable(
        cls,
        func: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
    ) -> "Tool":
        """按函数签名和类型注解生成 JSON Schema。"""
        signature = inspect.signature(func)
        try:
            hints = get_type_hints(func)
        except Exception:  # 局部类型或无法解析的注解，退回原始注解
            hints = {}
        properties: dict[str, dict[str, str]] = {}
        required: list[str] = []
        for param in signature.parameters.values():
            if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            annotation = hints.get(param.name, param.annotation)
            properties[param.name] = {"type": _json_type(annotation)}
            if param.default is param.empty:
                required.append(param.name)
        parameters: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            parameters["required"] = required
        return cls(
            name=name or func.__name__,
            description=description if description is not None else (inspect.getdoc(func) or ""),
            func=func,
            parameters=parameters,
        )

    def schema(self) -> dict[str, Any]:
        """OpenAI 兼容接口的 tools 条目。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def invoke(self, arguments: Mapping[str, Any]) -> Any:
        """按已解析的参数执行工具。"""
        kwargs = dict(arguments)
        try:
            inspect.signature(self.func).bind(**kwargs)
        except TypeError as exc:
            params = [
                p
                for p in inspect.signature(self.func).parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            ]
            if len(params) == 1 and "input" in kwargs:
                return self.func(kwargs["input"])
            raise AgentError(f"工具 {self.name} 的参数不匹配: {kwargs}") from exc
        return self.func(**kwargs)


_JSON_TYPES: dict[Any, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}
_JSON_TYPE_NAMES: dict[str, str] = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "list": "array",
    "dict": "object",
}


def _json_type(annotation: Any) -> str:
    if annotation is inspect.Parameter.empty:
        return "string"
    if isinstance(annotation, str):
        # 模块启用了 from __future__ import annotations 时，注解是字符串。
        name = annotation.strip().strip("'\"")
        return _JSON_TYPE_NAMES.get(name, "string")
    return _JSON_TYPES.get(annotation, "string")


@dataclass(frozen=True)
class _LLMSettings:
    llm: dict[str, Any]
    api_key: str
    model: str
    temperature: float
    timeout: float


@dataclass
class AgentStep:
    """一次工具调用，供调用方排查 ReAct 过程。"""

    index: int
    thought: str = ""
    tool: str | None = None
    arguments: Any = None
    observation: str | None = None
    failed: bool = False


def _resolve_llm(cfg: dict | None = None) -> dict:
    load_dotenv()
    cfg = cfg if cfg is not None else load_config()
    llm = cfg.get("llm")
    if not isinstance(llm, dict):
        raise AgentError("config.yaml 缺少 llm 配置")
    for key in ("base_url", "api_key_env", "model"):
        if not llm.get(key):
            raise AgentError(f"config.yaml 缺少 llm.{key}")
    return llm


def _resolve_settings(
    cfg: dict | None,
    temperature: float | None,
    timeout: float | None,
    model: str | None,
) -> _LLMSettings:
    llm = _resolve_llm(cfg)
    env_name = llm["api_key_env"]
    api_key = os.environ.get(env_name, "").strip()
    if not api_key:
        raise AgentError(f"未设置环境变量 {env_name}，无法调用大模型")
    return _LLMSettings(
        llm=llm,
        api_key=api_key,
        model=model or llm["model"],
        temperature=float(llm.get("temperature", 0.1) if temperature is None else temperature),
        timeout=float(llm.get("timeout", 120) if timeout is None else timeout),
    )


def _is_retryable_http(code: int) -> bool:
    return code == 429 or code >= 500


def _error_is_retryable(exc: AgentError) -> bool:
    if exc.retryable is not None:
        return exc.retryable
    msg = str(exc)
    if "无法连接" in msg:
        return True
    match = re.search(r"大模型接口返回\s*(\d{3})", msg)
    return bool(match and _is_retryable_http(int(match.group(1))))


def _post_chat(
    *,
    messages: list[dict[str, Any]],
    settings: _LLMSettings,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
) -> dict[str, Any]:
    """发一次 /chat/completions，返回 assistant message（可能含 tool_calls）。"""
    payload: dict[str, Any] = {
        "model": settings.model,
        "temperature": settings.temperature,
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice or "auto"

    request = urllib.request.Request(
        settings.llm["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.timeout) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise AgentError(
            f"大模型接口返回 {exc.code}: {detail}",
            retryable=_is_retryable_http(exc.code),
            status_code=exc.code,
        ) from exc
    except urllib.error.URLError as exc:
        raise AgentError(f"无法连接大模型接口: {exc.reason}", retryable=True) from exc

    try:
        body = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AgentError(f"大模型返回了非 JSON 响应: {raw[:500]}") from exc

    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AgentError(f"大模型返回了无法识别的内容: {body}") from exc
    if not isinstance(message, dict):
        raise AgentError(f"大模型返回 message 不是对象: {body}")
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise AgentError(f"大模型返回 content 不是字符串: {body}")

    normalized = dict(message)
    normalized["role"] = "assistant"
    if normalized.get("content") is None:
        normalized["content"] = ""
    return normalized


def _chat_messages(
    *,
    messages: list[dict[str, Any]],
    system_prompt: str,
    cfg: dict | None = None,
    temperature: float | None = None,
    timeout: float | None = None,
    model: str | None = None,
    retries: int = 1,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
) -> dict[str, Any]:
    """发一轮对话，带瞬时错误重试，返回 assistant message。"""
    if not system_prompt or not system_prompt.strip():
        raise ValueError("system_prompt 不能为空")

    settings = _resolve_settings(cfg, temperature, timeout, model)
    full_messages = [
        {"role": "system", "content": system_prompt.strip()},
        *messages,
    ]
    attempts = max(1, int(retries) + 1)

    log.info(
        "LLM 请求 model=%s messages=%s tools=%s attempts=%s",
        settings.model,
        len(full_messages),
        len(tools or []),
        attempts,
    )

    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return _post_chat(
                messages=full_messages,
                settings=settings,
                tools=tools,
                tool_choice=tool_choice,
            )
        except AgentError as exc:
            last_error = exc
            if not _error_is_retryable(exc) or attempt + 1 >= attempts:
                raise
            log.warning(
                "LLM 瞬时失败，重试 %s/%s: %s",
                attempt + 1,
                attempts - 1,
                str(exc)[:200],
            )
            time.sleep(_RETRY_SLEEP)

    raise AgentError(f"大模型调用失败: {last_error}") from last_error


def _chat(
    *,
    system_prompt: str,
    text: str,
    cfg: dict | None = None,
    temperature: float | None = None,
    timeout: float | None = None,
    model: str | None = None,
    retries: int = 1,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
) -> str:
    """单轮调用：把 text 交给模型，返回文本内容。"""
    if text is None:
        raise ValueError("text 不能为 None")
    message = _chat_messages(
        messages=[{"role": "user", "content": text}],
        system_prompt=system_prompt,
        cfg=cfg,
        temperature=temperature,
        timeout=timeout,
        model=model,
        retries=retries,
        tools=tools,
        tool_choice=tool_choice,
    )
    return (message.get("content") or "").strip()


def _parse_tool_arguments(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AgentError(f"工具参数不是合法 JSON: {raw[:200]}") from exc
        if not isinstance(parsed, dict):
            raise AgentError(f"工具参数必须是 JSON 对象: {raw[:200]}")
        return parsed
    raise AgentError(f"无法识别的工具参数: {raw!r}")


def _parse_native_tool_calls(raw: Any) -> list[tuple[str, dict[str, Any], str]]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise AgentError(f"tool_calls 不是数组: {raw!r}")
    calls: list[tuple[str, dict[str, Any], str]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise AgentError(f"tool_calls 条目不是对象: {item!r}")
        function = item.get("function")
        if not isinstance(function, dict):
            raise AgentError(f"tool_calls 缺少 function: {item!r}")
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            raise AgentError(f"tool_calls 缺少工具名: {item!r}")
        calls.append(
            (
                name.strip(),
                _parse_tool_arguments(function.get("arguments")),
                str(item.get("id") or f"call_{index + 1}"),
            )
        )
    return calls


def _parse_text_action(content: str) -> tuple[str, str] | None:
    """解析文本 ReAct 的 Action / Action Input。"""
    action = _ACTION.search(content)
    if action is None:
        return None
    input_match = _ACTION_INPUT.search(content, action.end())
    return action.group(1), (input_match.group(1) if input_match else "")


def _parse_text_action_input(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {"input": text}
    return parsed if isinstance(parsed, dict) else {"input": parsed}


def _extract_final_answer(content: str) -> str | None:
    match = _FINAL_ANSWER.search(content)
    return match.group(1).strip() if match else None


def _assistant_echo(message: Mapping[str, Any]) -> dict[str, Any]:
    echo: dict[str, Any] = {
        "role": "assistant",
        "content": message.get("content") or "",
    }
    if message.get("tool_calls"):
        echo["tool_calls"] = message["tool_calls"]
    return echo


def _format_observation(value: Any, limit: int) -> str:
    if isinstance(value, str):
        text = value
    elif value is None:
        text = "null"
    elif isinstance(value, (dict, list, tuple, int, float, bool)):
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except TypeError:
            text = str(value)
    else:
        text = str(value)
    text = text.strip()
    total = len(text)
    if total > limit:
        text = text[:limit] + f"\n…（工具输出已截断，共 {total} 字符）"
    return text or "（工具没有返回内容）"


def _looks_like_tool_unsupported(exc: AgentError) -> bool:
    code = exc.status_code
    if code is not None and code not in {400, 404, 405, 422, 501}:
        return False
    message = str(exc).lower()
    return any(hint in message for hint in _TOOL_UNSUPPORTED_HINTS)


def parse_json_reply(reply: str) -> Any:
    """从模型回复中取出 JSON（支持裸 JSON 或 ```json 代码块）。"""
    text = reply.strip()
    if not text:
        raise AgentError("模型回复为空，无法解析 JSON")

    candidates = [text]
    fenced = _FENCE.search(text)
    if fenced:
        candidates.insert(0, fenced.group(1).strip())

    # 兜底：截取第一个 { 或 [ 到最后一个 } 或 ]
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])

    errors: list[Exception] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            return json.loads(candidate)
        except json.JSONDecodeError as exc:
            errors.append(exc)

    raise AgentError(f"无法从模型回复解析 JSON: {reply[:500]}") from (
        errors[-1] if errors else None
    )


class ReActAgent:
    """带工具调用循环的可复用 agent。

    - 不传 tools：退化为一次普通对话，与旧的 SimpleAgent 完全一致。
    - tools + tool_mode="native"：通过 OpenAI 兼容的 function calling 驱动循环。
    - tools + tool_mode="text"：通过 Thought/Action/Observation 文本协议驱动循环。
    - tools + tool_mode="auto"（默认）：优先原生调用；接口明确不支持时自动降到文本协议。
    """

    def __init__(
        self,
        system_prompt: str,
        *,
        tools: Sequence[Tool] | Mapping[str, Tool] | None = None,
        max_steps: int = 8,
        tool_mode: str = "auto",
        max_observation_chars: int = 4000,
        raise_on_tool_error: bool = False,
        cfg: dict | None = None,
        temperature: float | None = None,
        timeout: float | None = None,
        model: str | None = None,
        retries: int = 1,
    ) -> None:
        if not system_prompt or not system_prompt.strip():
            raise ValueError("system_prompt 不能为空")
        if max_steps < 1:
            raise ValueError("max_steps 必须大于等于 1")
        if tool_mode not in {"auto", "native", "text"}:
            raise ValueError("tool_mode 只能是 auto、native 或 text")
        if max_observation_chars < 1:
            raise ValueError("max_observation_chars 必须大于等于 1")

        self.system_prompt = system_prompt.strip()
        self.tools = self._normalize_tools(tools)
        self.max_steps = int(max_steps)
        self.tool_mode = tool_mode
        self.max_observation_chars = int(max_observation_chars)
        self.raise_on_tool_error = bool(raise_on_tool_error)
        self.cfg = cfg
        self.temperature = temperature
        self.timeout = timeout
        self.model = model
        self.retries = max(0, int(retries))
        self.last_trace: list[AgentStep] = []

    @staticmethod
    def _normalize_tools(
        tools: Sequence[Tool] | Mapping[str, Tool] | None,
    ) -> dict[str, Tool]:
        if not tools:
            return {}
        items = tools.values() if isinstance(tools, Mapping) else tools
        registry: dict[str, Tool] = {}
        for tool in items:
            if not isinstance(tool, Tool):
                raise ValueError(f"tools 里只能是 Tool 实例: {tool!r}")
            if tool.name in registry:
                raise ValueError(f"工具名重复: {tool.name}")
            registry[tool.name] = tool
        return registry

    def _call_kwargs(self) -> dict[str, Any]:
        return {
            "cfg": self.cfg,
            "temperature": self.temperature,
            "timeout": self.timeout,
            "model": self.model,
            "retries": self.retries,
        }

    def _native_schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self.tools.values()]

    def _text_system_prompt(self) -> str:
        catalog = "\n".join(
            f"- {tool.name}: {tool.description or '（无说明）'} "
            f"参数: {json.dumps(tool.parameters, ensure_ascii=False)}"
            for tool in self.tools.values()
        )
        return (
            f"{self.system_prompt}\n\n"
            f"你可以使用以下工具：\n{catalog}\n\n"
            "需要工具时严格按下面的格式输出，并且不要同时给出 Final Answer：\n"
            "Thought: 你的推理\n"
            "Action: 工具名\n"
            "Action Input: 一个 JSON 对象，键为工具参数\n\n"
            "收到 Observation 后继续推理。任务完成时输出：\n"
            "Final Answer: 最终答案"
        )

    def run(self, text: str) -> str:
        """把 text 交给模型；有工具时进入 ReAct 循环。"""
        if text is None:
            raise ValueError("text 不能为 None")
        self.last_trace = []
        if not self.tools:
            return _chat(system_prompt=self.system_prompt, text=text, **self._call_kwargs())
        return self._react_loop(text)

    def _react_loop(self, text: str) -> str:
        mode = self.tool_mode
        system_prompt = self._text_system_prompt() if mode == "text" else self.system_prompt
        native_tools = None if mode == "text" else self._native_schemas()
        messages: list[dict[str, Any]] = [{"role": "user", "content": text}]
        fallback_attempted = False
        last_content = ""

        for step in range(1, self.max_steps + 1):
            try:
                reply = _chat_messages(
                    messages=messages,
                    system_prompt=system_prompt,
                    tools=native_tools,
                    **self._call_kwargs(),
                )
            except AgentError as exc:
                if (
                    mode == "auto"
                    and native_tools
                    and not fallback_attempted
                    and _looks_like_tool_unsupported(exc)
                ):
                    log.warning(
                        "接口似乎不支持原生工具调用，改用文本 ReAct: %s",
                        str(exc)[:200],
                    )
                    mode = "text"
                    system_prompt = self._text_system_prompt()
                    native_tools = None
                    fallback_attempted = True
                    continue
                raise

            content = (reply.get("content") or "").strip()
            if content:
                last_content = content
            native_calls = _parse_native_tool_calls(reply.get("tool_calls"))
            messages.append(_assistant_echo(reply))

            if native_calls:
                for name, arguments, call_id in native_calls:
                    observation, failed = self._execute_tool(name, arguments)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": name,
                            "content": observation,
                        }
                    )
                    self.last_trace.append(
                        AgentStep(
                            index=step,
                            thought=content,
                            tool=name,
                            arguments=arguments,
                            observation=observation,
                            failed=failed,
                        )
                    )
                continue

            final = _extract_final_answer(content)
            if final is not None:
                return final

            action = _parse_text_action(content) if content else None
            if action is not None:
                name, raw_input = action
                try:
                    arguments = _parse_text_action_input(raw_input)
                except AgentError as exc:
                    arguments = raw_input
                    observation, failed = f"工具参数解析失败: {exc}", True
                else:
                    observation, failed = self._execute_tool(name, arguments)
                self.last_trace.append(
                    AgentStep(
                        index=step,
                        thought=content,
                        tool=name,
                        arguments=arguments,
                        observation=observation,
                        failed=failed,
                    )
                )
                messages.append({"role": "user", "content": f"Observation: {observation}"})
                continue

            if content:
                return content

            raise AgentError(f"第 {step} 步模型既没有内容也没有工具调用: {reply}")

        raise AgentError(
            f"ReAct 循环超过最大步数 {self.max_steps}，最后一条回复: {last_content[:500]}"
        )

    def _execute_tool(self, name: str, arguments: Mapping[str, Any]) -> tuple[str, bool]:
        tool = self.tools.get(name)
        if tool is None:
            observation = (
                f"工具 {name} 不存在，可用工具: {', '.join(self.tools) or '无'}"
            )
            if self.raise_on_tool_error:
                raise AgentError(observation)
            return observation, True

        try:
            result = tool.invoke(arguments)
        except AgentError as exc:
            if self.raise_on_tool_error:
                raise
            return _format_observation(f"工具 {name} 执行失败: {exc}", self.max_observation_chars), True
        except Exception as exc:  # 工具内部异常回灌给模型，让它自行纠正
            log.warning("工具 %s 执行异常: %s: %s", name, type(exc).__name__, exc)
            if self.raise_on_tool_error:
                raise
            detail = f"工具 {name} 执行失败: {type(exc).__name__}: {exc}"
            return _format_observation(detail, self.max_observation_chars), True

        return _format_observation(result, self.max_observation_chars), False

    def run_json(self, text: str) -> Any:
        """同 run，但把最终回复解析成 JSON；解析失败时再请求一次并附带 JSON 提醒。"""
        reply = self.run(text)
        try:
            return parse_json_reply(reply)
        except AgentError as first_exc:
            log.warning("JSON 解析失败，再请求一次: %s", str(first_exc)[:200])
            if self.tools:
                # 工具已经查过资料，直接把上一轮结论改写成 JSON，避免重跑整条链路。
                nudged = (
                    f"{text.rstrip()}\n\n---\n"
                    f"你上一次的回复是：\n{reply}\n\n"
                    f"{_JSON_NUDGE}"
                )
            else:
                nudged = (
                    f"{text.rstrip()}\n\n---\n{_JSON_NUDGE}"
                    if text
                    else _JSON_NUDGE
                )
            retry_prompt = f"{self.system_prompt}\n\n{_JSON_NUDGE}"
            reply2 = _chat(
                system_prompt=retry_prompt,
                text=nudged,
                **self._call_kwargs(),
            )
            try:
                return parse_json_reply(reply2)
            except AgentError as second_exc:
                log.warning("二次 JSON 仍失败，回复前缀: %s", reply2[:300])
                raise second_exc from first_exc


class SimpleAgent(ReActAgent):
    """兼容旧用法的 agent：不传 tools 时等同于一次普通对话。"""


def run_agent(
    system_prompt: str,
    text: str,
    *,
    cfg: dict | None = None,
    temperature: float | None = None,
    timeout: float | None = None,
    model: str | None = None,
    retries: int = 1,
    as_json: bool = False,
    tools: Sequence[Tool] | Mapping[str, Tool] | None = None,
    max_steps: int = 8,
    tool_mode: str = "auto",
) -> str | Any:
    """一次性调用：system_prompt 定义规则，text 为待切原文。

    不传 tools 时与旧行为一致；传 tools 时自动进入 ReAct 循环。
    as_json=True 时解析并返回 JSON 对象，否则返回模型原文。
    """
    agent = SimpleAgent(
        system_prompt,
        tools=tools,
        max_steps=max_steps,
        tool_mode=tool_mode,
        cfg=cfg,
        temperature=temperature,
        timeout=timeout,
        model=model,
        retries=retries,
    )
    return agent.run_json(text) if as_json else agent.run(text)
