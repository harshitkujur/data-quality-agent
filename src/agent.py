# src/agent.py
import os
from typing import TypedDict, List

from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import StateGraph, END

from src.database import cost_context

load_dotenv()


class AgentState(TypedDict):
    failed_checks: List[dict]
    table_name: str
    git_context: str
    cost_context: str
    root_cause_analysis: str
    remediation_plan: str


# Groq-hosted Llama 3.3 70B for the reasoning steps
llm = ChatGroq(
    model="openai/gpt-oss-120b",  # llama-3.3-70b-versatile was removed from Groq (404 model_not_found)
    groq_api_key=os.getenv("GROQ_API_KEY"),
    temperature=0.0,
    max_retries=2,
)


def mock_git_context_retriever(table_name: str) -> str:
    """Simulated: recent changes to the services that generate this spend."""
    return (
        "Deploy #c41d9e by ml-platform@company.com at 02:40 AM:\n"
        "research-agent: raised max_retries 3 -> 50 on claude-opus calls, "
        "removed prompt caching, enabled unbounded tool-call loop on timeouts."
    )


def analyze_root_cause(state: AgentState) -> AgentState:
    table = state["table_name"]
    checks = state["failed_checks"]
    git_logs = mock_git_context_retriever(table)
    costs = cost_context()  # real numbers pulled from DuckDB

    prompt = f"""
    You are a FinOps / data reliability engineer conducting an incident root-cause analysis (RCA).

    Table: {table} (daily cloud and AI API spend: Anthropic, AWS, GCP, Azure)
    Failed quality checks: {checks}

    Cost movers from the warehouse:
    {costs}

    Recent upstream changes:
    {git_logs}

    Provide a concise synthesis:
    1. Root cause: is this a real cost event (spend actually rose) or a data defect
       (null, negative, duplicate or missing load)?
    2. Which provider / service / project is affected, and the approximate dollar impact.
    3. Which upstream change most likely triggered it, if any.
    """

    messages = [
        SystemMessage(content="You are an expert FinOps and data reliability engineer."),
        HumanMessage(content=prompt),
    ]
    response = llm.invoke(messages)

    return {
        **state,
        "git_context": git_logs,
        "cost_context": costs,
        "root_cause_analysis": response.content,
    }


def generate_remediation(state: AgentState) -> AgentState:
    rca = state["root_cause_analysis"]

    prompt = f"""
    Based on the following Root Cause Analysis, provide an actionable remediation plan:

    RCA:
    {rca}

    Draft a 3-step immediate action plan for the on-call engineer:
    1. Data action: quarantine / fix SQL for daily_costs, or "no data change, the spend is real".
    2. Cost containment: stop or limit the source (budget cap, rate limit, rollback, key rotation).
    3. Preventive rule: a new or tightened check or budget alert.
    """

    messages = [
        SystemMessage(content="You generate cloud-cost incident remediation plans."),
        HumanMessage(content=prompt),
    ]
    response = llm.invoke(messages)

    return {**state, "remediation_plan": response.content}


# Build LangGraph state machine
workflow = StateGraph(AgentState)

workflow.add_node("analyze_root_cause", analyze_root_cause)
workflow.add_node("generate_remediation", generate_remediation)

workflow.set_entry_point("analyze_root_cause")
workflow.add_edge("analyze_root_cause", "generate_remediation")
workflow.add_edge("generate_remediation", END)

agent_executor = workflow.compile()
