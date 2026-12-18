"""
trace.py v0.2 — 执行追踪契约（可观测性基建）

Paladin 执行从黑盒变透明：每一步记录 {step, tool, args, result, duration_ms, status}，
synthesize 环节汇总为执行树。零依赖，纯数据契约。

v0.2：补上进程内全局 tracer（get_trace），修复 6 处调用
`from paladin.core.trace import get_trace` 却不存在、被 try/except 吞掉导致
审计/门控自校准永远降级的幻觉。TraceTree.add 写入时自动 flush 到全局 hub。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from datetime import datetime


@dataclass
class TraceNode:
    """单步执行追踪"""
    step: int                  # 步骤序号
    tool: str                  # 工具名
    args: Dict[str, Any] = field(default_factory=dict)   # 输入快照
    result: Any = None         # 输出快照
    duration_ms: float = 0.0   # 耗时
    status: str = "ok"         # ok | fail
    error: Optional[str] = None  # 失败原因（失败时填充）
    context_delta: str = ""    # 上下文变化描述（为什么失败/关键变化）
    ts: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class TraceTree:
    """完整执行树：一次 execute(plan) 的所有步骤"""
    plan_mode: str = ""        # chain | parallel | branch
    nodes: List[TraceNode] = field(default_factory=list)
    started_at: str = field(default_factory=lambda: datetime.now().isoformat())
    finished_at: str = ""

    def add(self, node: TraceNode) -> None:
        self.nodes.append(node)
        # v0.2: 自动流入全局可观测面，让 get_trace().query() 能查到执行事件。
        get_trace().flush_node(node, self)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_mode": self.plan_mode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "total_steps": len(self.nodes),
            "failed_steps": sum(1 for n in self.nodes if n.status == "fail"),
            "total_duration_ms": round(sum(n.duration_ms for n in self.nodes), 2),
            "nodes": [
                {
                    "step": n.step, "tool": n.tool, "args": n.args,
                    "result": str(n.result)[:200], "duration_ms": n.duration_ms,
                    "status": n.status, "error": n.error, "context_delta": n.context_delta,
                }
                for n in self.nodes
            ],
        }


class TraceHub:
    """进程内全局可观测面：收集 TraceTree 节点，供审计/门控/仲裁查询。

    单例（get_trace）。零依赖、不落盘——轨迹落盘由 verify-trace.jsonl 另行负责，
    这里只服务运行中的执行树查询。所有方法对空状态安全，调用方无需判空。
    """

    def __init__(self) -> None:
        self._events: List[Dict[str, Any]] = []

    def flush_node(self, node: TraceNode, tree: Optional[TraceTree] = None) -> None:
        """接收 TraceTree.add 流入的节点，转成可查询事件 dict。"""
        self._events.append({
            "trace_id": getattr(tree, "started_at", "") or datetime.now().isoformat(),
            "agent": getattr(tree, "plan_mode", "") or "executor",
            "event": node.tool,
            "tool": node.tool,
            "zone": getattr(tree, "plan_mode", ""),
            "status": node.status,
            "decision": "allow" if node.status == "ok" else "deny",
            "outcome": {"status": "success" if node.status == "ok" else "failure"},
            "error": node.error,
            "result": node.result,
            "duration_ms": node.duration_ms,
            "ts": node.ts,
        })

    def record(self, event: Dict[str, Any]) -> None:
        """通用事件写入口（供不经 TraceTree 的调用方直接记录）。"""
        self._events.append(dict(event))

    def inject(self, **kwargs: Any) -> None:
        """benchmarks/trinity_demo 用：标记一次可观测性注入。"""
        self.record({"event": "inject", "decision": "allow",
                     "outcome": {"status": "success"}, **kwargs})

    def query(self, limit: Optional[int] = None, trace_id: Optional[str] = None,
              agent: Optional[str] = None, **_: Any) -> List[Dict[str, Any]]:
        """按 trace_id / agent 过滤，返回最近 limit 条（最新在前）。"""
        rows = self._events
        if trace_id is not None:
            rows = [e for e in rows if e.get("trace_id") == trace_id]
        if agent is not None:
            rows = [e for e in rows if e.get("agent") == agent]
        rows = list(reversed(rows))
        return rows[:limit] if limit is not None else rows

    def get_stats(self) -> Dict[str, Any]:
        by_agent: Dict[str, int] = {}
        by_decision: Dict[str, int] = {}
        for e in self._events:
            agent = str(e.get("agent") or "unknown")
            decision = str(e.get("decision") or "unknown")
            by_agent[agent] = by_agent.get(agent, 0) + 1
            by_decision[decision] = by_decision.get(decision, 0) + 1
        return {"total_events": len(self._events), "by_agent": by_agent,
                "by_decision": by_decision}

    def clear(self) -> None:
        """测试/重置用。"""
        self._events.clear()


_HUB: Optional[TraceHub] = None


def get_trace() -> TraceHub:
    """返回进程内全局 tracer 单例（存在性核验：本函数确实定义于此模块）。"""
    global _HUB
    if _HUB is None:
        _HUB = TraceHub()
    return _HUB
