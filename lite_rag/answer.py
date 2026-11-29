"""把命中的 chunk 交给公共 agent，生成回答。"""

from __future__ import annotations

from common.agent import AgentError, SimpleAgent
from lite_rag.meta import source_label


def build_context(hits: list[dict]) -> str:
    blocks = []
    for hit in hits:
        blocks.append(
            f"[{hit['rank']}] 来源：{source_label(hit)}（chunk #{hit['chunk_idx']}）\n{hit['chunk_text']}"
        )
    return "\n\n".join(blocks)


def generate_answer(cfg: dict, question: str, hits: list[dict]) -> str:
    if not hits:
        return "没有检索到可用材料，无法生成回答。"
    llm = cfg["llm"]
    agent = SimpleAgent(
        llm.get("system_prompt") or "只根据材料回答。",
        cfg=cfg,
        temperature=float(llm.get("temperature", 0.1)),
        timeout=float(llm.get("timeout", 120)),
        retries=0,
    )
    try:
        return agent.run(f"材料：\n{build_context(hits)}\n\n问题：{question}")
    except AgentError as exc:
        # 接口层把 SystemExit 转成 502，和旧的 urllib 实现保持一致。
        raise SystemExit(str(exc)) from exc
