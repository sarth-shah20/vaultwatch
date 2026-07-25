"""LiteLLM agent loop, tool isolation, and fail-open behavior."""
from __future__ import annotations

from fastapi.testclient import TestClient

from backend.app.agents.soc_analyst import (
    INSIDER_DOMAIN,
    TRANSACTION_DOMAIN,
    AgentChatReply,
    AnalystAgentConfig,
    DomainSOCAnalyst,
)
from backend.app.agents.tools import (
    SOCContextStore,
    build_insider_tools,
    build_transaction_tools,
)
from backend.app.core.case_store import CaseStore
from backend.app.main import create_app
from backend.app.shared.assessment_schema import RiskAssessmentTransport
from backend.app.shared.entities import (
    AccessDecision,
    AgentAnalysis,
    AgentEvidence,
    AgentRunStatus,
    AnalystVerdict,
    Case,
    IncidentStatus,
    Reason,
    RiskAssessment,
)


def _assessment(domain: str, score: float = 0.98) -> RiskAssessment:
    return RiskAssessment(
        assessment_id="agent-test-1",
        entity_id="E027",
        domain=domain,
        score=score,
        model_version="test-model",
        reasons=[Reason("large_deviation", domain, 0.9, "robust-z=30")],
    )


def _config() -> AnalystAgentConfig:
    return AnalystAgentConfig(model="test/provider-model", enabled=True, minimum_score=0.5)


def test_insider_agent_calls_context_tool_then_returns_structured_verdict() -> None:
    context = SOCContextStore(data={"entities": {"E027": {"hr_flag": "termination_notice"}}})
    store = CaseStore(":memory:")
    responses = [
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "lookup_entity_context",
                            "arguments": '{"entity_id":"E027"}',
                        },
                    }],
                },
            }],
        },
        {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": (
                        '{"verdict":"suspicious","confidence":0.91,'
                        '"summary":"Anomalous behavior coincides with an HR risk flag.",'
                        '"recommended_action":"step_up_auth",'
                        '"evidence":[{"source":"lookup_entity_context",'
                        '"finding":"Entity has a termination notice."}]}'
                    ),
                    "tool_calls": None,
                },
            }],
        },
    ]
    calls = []

    def completion_fn(**kwargs):
        calls.append(kwargs)
        return responses.pop(0)

    analyst = DomainSOCAnalyst(
        INSIDER_DOMAIN, _config(), build_insider_tools(context, store), completion_fn,
    )
    result = analyst.analyze(_assessment(INSIDER_DOMAIN), {"asset_id": "CORE-DB-01"})

    assert result.status is AgentRunStatus.COMPLETED
    assert result.verdict is AnalystVerdict.SUSPICIOUS
    assert result.recommended_action is AccessDecision.STEP_UP_AUTH
    assert result.tools_used == ["lookup_entity_context"]
    assert calls[1]["messages"][-1]["role"] == "tool"
    assert "termination_notice" in calls[1]["messages"][-1]["content"]


def test_domain_tool_sets_are_independent() -> None:
    context = SOCContextStore(data={})
    store = CaseStore(":memory:")
    insider_names = {tool.name for tool in build_insider_tools(context, store)}
    transaction_names = {tool.name for tool in build_transaction_tools(context, store)}

    assert "lookup_asset_context" in insider_names
    assert "lookup_asset_context" not in transaction_names
    assert "lookup_account_context" in transaction_names
    assert "lookup_account_context" not in insider_names


def test_case_history_tool_cannot_cross_domain_boundary() -> None:
    store = CaseStore(":memory:")
    store.seed([
        Case(
            case_id="PS1-old",
            entity_id="E027",
            domain=INSIDER_DOMAIN,
            score=0.9,
            assessment=_assessment(INSIDER_DOMAIN),
            access_decision=AccessDecision.REVOKE,
            status=IncidentStatus.NEW,
        ),
        Case(
            case_id="PS2-old",
            entity_id="E027",
            domain=TRANSACTION_DOMAIN,
            score=0.8,
            assessment=_assessment(TRANSACTION_DOMAIN),
            access_decision=AccessDecision.STEP_UP_AUTH,
            status=IncidentStatus.NEW,
        ),
    ])
    tools = build_transaction_tools(SOCContextStore(data={}), store)
    history = next(tool for tool in tools if tool.name == "get_recent_cases")

    result = history.handler(entity_id="E027")

    assert result["domain"] == TRANSACTION_DOMAIN
    assert [case["case_id"] for case in result["cases"]] == ["PS2-old"]


def test_litellm_failure_does_not_drop_detection() -> None:
    def completion_fn(**_kwargs):
        raise RuntimeError("provider unavailable")

    analyst = DomainSOCAnalyst(
        TRANSACTION_DOMAIN,
        _config(),
        build_transaction_tools(SOCContextStore(data={}), CaseStore(":memory:")),
        completion_fn,
    )
    assessment = _assessment(TRANSACTION_DOMAIN)
    result = analyst.analyze(assessment, {})

    assert result.status is AgentRunStatus.UNAVAILABLE
    assert result.verdict is AnalystVerdict.NEEDS_REVIEW
    assert "provider unavailable" in result.error
    # The detector object and score survive unchanged for normal case ingestion.
    assert assessment.score == 0.98


def test_case_chat_is_grounded_in_saved_assessment_context() -> None:
    captured = {}

    def completion_fn(**kwargs):
        captured.update(kwargs)
        return {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "The model flagged unusual velocity; verify the beneficiary first.",
                },
            }],
        }

    assessment = _assessment(TRANSACTION_DOMAIN)
    assessment.event_context = {"destination_account_id": "DEST-9"}
    analyst = DomainSOCAnalyst(
        TRANSACTION_DOMAIN,
        _config(),
        build_transaction_tools(SOCContextStore(data={}), CaseStore(":memory:")),
        completion_fn,
    )
    result = analyst.chat(
        assessment,
        "What should I verify?",
        [{"role": "user", "content": "Summarize this case."}],
    )

    assert "verify the beneficiary" in result.content
    assert result.model == "test/provider-model"
    serialized_messages = str(captured["messages"])
    assert "DEST-9" in serialized_messages
    assert "What should I verify?" in serialized_messages


def test_agent_analysis_round_trips_through_assessment_transport() -> None:
    context = SOCContextStore(data={})

    def completion_fn(**_kwargs):
        return {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": (
                        '{"verdict":"needs_review","confidence":0.6,'
                        '"summary":"No external context was available.",'
                        '"recommended_action":"throttle","evidence":[]}'
                    ),
                },
            }],
        }

    assessment = _assessment(TRANSACTION_DOMAIN)
    assessment.agent_analysis = DomainSOCAnalyst(
        TRANSACTION_DOMAIN,
        _config(),
        build_transaction_tools(context, CaseStore(":memory:")),
        completion_fn,
    ).analyze(assessment, {})

    restored = RiskAssessmentTransport.from_entity(assessment).to_entity()
    assert restored.agent_analysis is not None
    assert restored.agent_analysis.status is AgentRunStatus.COMPLETED
    assert restored.agent_analysis.model == "test/provider-model"


def test_transaction_endpoint_persists_agent_analysis() -> None:
    class Scorer:
        source = "fraudcom"
        threshold = 0.5

        def score_purchase(self, _purchase, entity_id=None, top_k=3):
            return RiskAssessment(
                assessment_id="fraudcom-agent-e2e",
                entity_id=entity_id or "unknown",
                domain=TRANSACTION_DOMAIN,
                score=0.88,
                model_version="fraudcom-xgb-v1",
                reasons=[Reason("velocity_1h", TRANSACTION_DOMAIN, 0.8, "12 transactions")],
            )

    class Pipeline:
        def analyze(self, _assessment, event_context=None):
            assert event_context["destination_account_id"] == "DEST-9"
            assert event_context["data_source"] == "fraudcom"
            return AgentAnalysis(
                status=AgentRunStatus.COMPLETED,
                agent_name="transaction-fraud-soc-agent",
                model="test/provider-model",
                verdict=AnalystVerdict.SUSPICIOUS,
                confidence=0.87,
                summary="New high-risk beneficiary and elevated velocity.",
                recommended_action=AccessDecision.STEP_UP_AUTH,
                evidence=[AgentEvidence("lookup_account_context", "Beneficiary is one day old.")],
                tools_used=["lookup_account_context"],
            )

        def chat(self, assessment, message, history=()):
            assert assessment.event_context["destination_account_id"] == "DEST-9"
            assert message == "Why was this escalated?"
            return AgentChatReply(
                content="The score crossed the step-up threshold and the beneficiary is new.",
                tools_used=["lookup_account_context"],
                model="test/provider-model",
            )

    app = create_app(
        case_store=CaseStore(":memory:"),
        seed=False,
        ingestion_api_key="agent-key",
        fraud_scorer=Scorer(),
        analyst_pipeline=Pipeline(),
    )
    client = TestClient(app)
    response = client.post(
        "/ingest/transaction",
        headers={"X-Ingestion-API-Key": "agent-key"},
        json={
            "purchase_value": 250.0,
            "age": 33,
            "purchase_time": "2015-01-01T00:05:00Z",
            "entity_id": "E027",
            "context": {"destination_account_id": "DEST-9"},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["agent_analysis"]["status"] == "completed"
    case = client.get(f"/cases/{body['affected_case_ids'][0]}").json()
    assert case["assessment"]["agent_analysis"]["verdict"] == "suspicious"
    assert case["assessment"]["event_context"]["destination_account_id"] == "DEST-9"
    assert case["access_decision"] == "step_up_auth"

    chat = client.post(
        f"/cases/{body['affected_case_ids'][0]}/agent/chat",
        json={"message": "Why was this escalated?", "history": []},
    )
    assert chat.status_code == 200
    assert "step-up threshold" in chat.json()["reply"]
    assert chat.json()["tools_used"] == ["lookup_account_context"]
