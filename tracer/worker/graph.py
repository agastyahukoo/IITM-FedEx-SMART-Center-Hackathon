from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langgraph.graph import END, START, StateGraph
from sqlalchemy.exc import OperationalError

from tracer.common.logging import get_logger
from tracer.db.queue import LeaseLost
from tracer.domain.base import Verdict
from tracer.worker.context import RunContext
from tracer.worker.deps import Deps
from tracer.worker.privacy import fault
from tracer.worker.stages.diagnose import diagnose
from tracer.worker.stages.investigate import investigate
from tracer.worker.stages.observe import observe
from tracer.worker.stages.prepare import prepare
from tracer.worker.stages.recommend import recommend
from tracer.worker.state import WorkflowState

Commit = Callable[[str, WorkflowState], None]


@dataclass
class GraphState:
    state: WorkflowState


log = get_logger("worker.graph")
STOPS = (LeaseLost, OperationalError)

AFTER_FAULT = {"observe": "prepare", "investigate": "diagnose", "diagnose": "prepare"}


def without_stage(state: WorkflowState, name: str, error: Exception) -> WorkflowState:
    note = f"the {name} stage could not be completed ({type(error).__name__}); the package rests on what was read before it"
    state.gap(note)
    state.mark_degraded(note)
    if name == "observe":
        state.verdict, state.verdict_reason = Verdict.inconclusive, "the signal could not be checked"
    state.next_stage = AFTER_FAULT[name]
    return state


def route(graph_state: GraphState) -> str:
    target = graph_state.state.next_stage
    return "recommend" if target == "prepare" else target


def build_graph(ctx: RunContext, deps: Deps, commit: Commit) -> Any:
    def node(
        name: str, step: Callable[[WorkflowState], Awaitable[WorkflowState]]
    ) -> Callable[[GraphState], Awaitable[GraphState]]:
        async def run_node(graph_state: GraphState) -> GraphState:
            before = graph_state.state.model_copy(deep=True) if name in AFTER_FAULT else None
            try:
                state = await step(graph_state.state)
            except STOPS:
                raise
            except Exception as error:
                if before is None:
                    raise
                log.error("stage failed", stage=name, run_id=before.run_id, **fault(error))
                state = without_stage(before, name, error)
            state.handles = list(ctx.book.handles.values())
            commit(name, state)
            return GraphState(state)

        return run_node

    async def recommend_step(state: WorkflowState) -> WorkflowState:
        return await recommend(ctx, state, deps)

    async def prepare_step(state: WorkflowState) -> WorkflowState:
        await prepare(ctx, state, deps)
        state.next_stage = "done"
        return state

    graph: Any = StateGraph(GraphState)
    graph.add_node("observe", node("observe", lambda s: observe(ctx, s)))
    graph.add_node("investigate", node("investigate", lambda s: investigate(ctx, s, deps)))
    graph.add_node("diagnose", node("diagnose", lambda s: diagnose(ctx, s, deps)))
    graph.add_node("recommend", node("recommend", recommend_step))
    graph.add_node("prepare", node("prepare", prepare_step))
    graph.add_conditional_edges(START, route, ["observe", "investigate", "diagnose", "recommend", "prepare"])
    graph.add_conditional_edges("observe", route, ["investigate", "recommend"])
    graph.add_conditional_edges("investigate", route, ["investigate", "diagnose"])
    graph.add_conditional_edges("diagnose", route, ["investigate", "recommend"])
    graph.add_edge("recommend", "prepare")
    graph.add_edge("prepare", END)
    return graph.compile()
