from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.agent.llm import LLMProvider
from app.agent.nodes import make_nodes
from app.agent.state import TicketState


def _route_after_policy(state: TicketState) -> str:
    if state["gate_decision"].decision == "allow_execute":
        return "execute"
    return "reply"


def build_graph(db: Session, llm: LLMProvider):
    """Build and compile the Phase 2 duplicate-charge LangGraph workflow."""
    nodes = make_nodes(db, llm)
    graph = StateGraph(TicketState)

    graph.add_node("classify", nodes["classify"])
    graph.add_node("lookup_payments", nodes["lookup_payments"])
    graph.add_node("propose", nodes["propose"])
    graph.add_node("check_policy", nodes["check_policy"])
    graph.add_node("execute", nodes["execute"])
    graph.add_node("verify", nodes["verify"])
    graph.add_node("reply", nodes["reply"])

    graph.add_edge(START, "classify")
    graph.add_edge("classify", "lookup_payments")
    graph.add_edge("lookup_payments", "propose")
    graph.add_edge("propose", "check_policy")
    graph.add_conditional_edges(
        "check_policy",
        _route_after_policy,
        {"execute": "execute", "reply": "reply"},
    )
    graph.add_edge("execute", "verify")
    graph.add_edge("verify", "reply")
    graph.add_edge("reply", END)

    return graph.compile()
