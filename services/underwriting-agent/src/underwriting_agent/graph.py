"""
LangGraph workflow definition for the underwriting agent.

Graph topology:
  START
    → intake_validator
        → error_handler (validation_failed / ofac_hit / ofac_service_down)
        → document_retriever
            → risk_scorer
                → rule_validator
                    → error_handler (rules_engine_unavailable)
                    → synthesizer
                        → error_handler (llm_failed)
                        → human_review_router
                            → human_review_wait → END (pending_human_review)
                            → output_formatter → END (completed)
    error_handler → END (always terminal)

MAX_ITERATIONS guard: any conditional edge that can re-enter the graph
checks iteration_count. After MAX_ITERATIONS the workflow is terminated.

Tool clients and db_engine are injected via functools.partial at graph
construction time so each compiled graph is bound to specific client instances.
This avoids global state and makes the graph testable with mock clients.
"""

from __future__ import annotations

import functools
from typing import Literal

from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncEngine

from underwriting_agent.config import AgentSettings
from underwriting_agent.nodes.document_retriever import document_retriever_node
from underwriting_agent.nodes.error_handler import error_handler_node
from underwriting_agent.nodes.human_review_router import human_review_router_node
from underwriting_agent.nodes.human_review_wait import human_review_wait_node
from underwriting_agent.nodes.intake_validator import intake_validator_node
from underwriting_agent.nodes.output_formatter import output_formatter_node
from underwriting_agent.nodes.risk_scorer import risk_scorer_node
from underwriting_agent.nodes.rule_validator import rule_validator_node
from underwriting_agent.nodes.synthesizer import synthesizer_node
from underwriting_agent.tools.fraud_detection import FinancialReviewClient
from underwriting_agent.tools.ofac import OFACClient
from underwriting_agent.tools.policy_history import LifePolicyHistoryClient
from underwriting_agent.tools.retrieval_client import RetrievalClient
from underwriting_agent.tools.risk_profile import HealthProfileClient, MIBClient, RxCheckClient
from underwriting_agent.tools.rules_validation import RulesValidationClient
from underwriting_shared.state import UnderwritingState


# ── Conditional edge functions ────────────────────────────────────────────────

def _route_after_intake(state: UnderwritingState) -> Literal["document_retriever", "error_handler"]:
    if state.get("failure_node"):
        return "error_handler"
    return "document_retriever"


def _route_after_rule_validator(state: UnderwritingState) -> Literal["synthesizer", "error_handler"]:
    if state.get("failure_node") == "rule_validator":
        return "error_handler"
    return "synthesizer"


def _route_after_synthesizer(state: UnderwritingState) -> Literal["human_review_router", "error_handler"]:
    if state.get("failure_node") == "synthesizer":
        return "error_handler"
    return "human_review_router"


def _route_after_human_review_router(
    state: UnderwritingState,
) -> Literal["human_review_wait", "output_formatter"]:
    if state.get("human_review_required"):
        return "human_review_wait"
    return "output_formatter"


def _route_after_error_handler(state: UnderwritingState) -> Literal[END]:  # type: ignore[valid-type]
    # error_handler is always terminal in Phase 3.
    # MAX_ITERATIONS guard is enforced here: after incrementing, always END.
    return END


# ── Graph builder ─────────────────────────────────────────────────────────────

def build_graph(
    settings: AgentSettings,
    db_engine: AsyncEngine,
    ofac_client: OFACClient,
    retrieval_client: RetrievalClient,
    mib_client: MIBClient,
    rx_check_client: RxCheckClient,
    health_profile_client: HealthProfileClient,
    financial_review_client: FinancialReviewClient,
    life_history_client: LifePolicyHistoryClient,
    rules_client: RulesValidationClient,
) -> StateGraph:
    """
    Builds and returns a compiled LangGraph StateGraph.

    All tool clients and the db_engine are bound to nodes via functools.partial.
    This makes the graph fully testable: pass in mock clients during tests.
    """
    graph = StateGraph(UnderwritingState)

    # ── Register nodes (with tool/engine injection) ───────────────────────────
    graph.add_node(
        "intake_validator",
        functools.partial(intake_validator_node, ofac_client=ofac_client),
    )
    graph.add_node(
        "document_retriever",
        functools.partial(document_retriever_node, retrieval_client=retrieval_client, settings=settings),
    )
    graph.add_node(
        "risk_scorer",
        functools.partial(
            risk_scorer_node,
            mib_client=mib_client,
            rx_check_client=rx_check_client,
            health_profile_client=health_profile_client,
            financial_review_client=financial_review_client,
            life_history_client=life_history_client,
        ),
    )
    graph.add_node(
        "rule_validator",
        functools.partial(rule_validator_node, rules_client=rules_client),
    )
    graph.add_node(
        "synthesizer",
        functools.partial(synthesizer_node, settings=settings),
    )
    graph.add_node(
        "human_review_router",
        functools.partial(human_review_router_node, settings=settings),
    )
    graph.add_node(
        "human_review_wait",
        functools.partial(human_review_wait_node, db_engine=db_engine),
    )
    graph.add_node(
        "output_formatter",
        functools.partial(output_formatter_node, db_engine=db_engine),
    )
    graph.add_node(
        "error_handler",
        functools.partial(error_handler_node, db_engine=db_engine),
    )

    # ── Edges ─────────────────────────────────────────────────────────────────
    graph.add_edge(START, "intake_validator")

    graph.add_conditional_edges(
        "intake_validator",
        _route_after_intake,
        {"document_retriever": "document_retriever", "error_handler": "error_handler"},
    )

    # document_retriever → risk_scorer (always; degraded state is handled inside the node)
    graph.add_edge("document_retriever", "risk_scorer")

    # risk_scorer → rule_validator (always; degraded scores noted in state)
    graph.add_edge("risk_scorer", "rule_validator")

    graph.add_conditional_edges(
        "rule_validator",
        _route_after_rule_validator,
        {"synthesizer": "synthesizer", "error_handler": "error_handler"},
    )

    graph.add_conditional_edges(
        "synthesizer",
        _route_after_synthesizer,
        {"human_review_router": "human_review_router", "error_handler": "error_handler"},
    )

    graph.add_conditional_edges(
        "human_review_router",
        _route_after_human_review_router,
        {"human_review_wait": "human_review_wait", "output_formatter": "output_formatter"},
    )

    graph.add_edge("human_review_wait", END)
    graph.add_edge("output_formatter", END)

    graph.add_conditional_edges(
        "error_handler",
        _route_after_error_handler,
        {END: END},
    )

    return graph
