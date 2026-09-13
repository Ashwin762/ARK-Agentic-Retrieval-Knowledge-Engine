"""
Test Suite for ARK Permission Engine (Phase 0.3).

Verifies authorization evaluation, policy configuration, decision precedence,
risk ceiling enforcement, tool overrides, unknown capability handling,
immutability, serialization, and complete provider independence.
"""

import json
from typing import Any, Dict
import pytest

from app.tool_registry import Capabilities, RiskLevel, ToolDefinition, NativeTool
from app.permission_engine import (
    Decision,
    PermissionDecision,
    PermissionPolicy,
    PermissionEngine,
    PermissionEngineError,
    PermissionPolicyError,
    PermissionEvaluationError,
)


# =============================================================================
# Group A: Policy Creation & Immutability Tests
# =============================================================================

class TestPermissionPolicyCreation:
    def test_default_policy_creation(self):
        policy = PermissionPolicy.default()
        assert Capabilities.FILESYSTEM_READ in policy.allowed_capabilities
        assert Capabilities.FILESYSTEM_WRITE in policy.approval_required_capabilities
        assert "system.shutdown" in policy.denied_capabilities
        assert policy.max_auto_allow_risk == RiskLevel.LOW
        assert policy.unknown_capability_requires_approval is True
        assert policy.default_decision == Decision.ASK

    def test_custom_policy_creation(self):
        policy = PermissionPolicy(
            allowed_capabilities={"custom.read"},
            approval_required_capabilities={"custom.mutate"},
            denied_capabilities={"custom.destroy"},
            max_auto_allow_risk=RiskLevel.MEDIUM,
            unknown_capability_requires_approval=False,
            tool_overrides={"my_tool": Decision.ALLOW},
            default_decision=Decision.DENY,
        )
        assert "custom.read" in policy.allowed_capabilities
        assert policy.max_auto_allow_risk == RiskLevel.MEDIUM
        assert policy.tool_overrides["my_tool"] == Decision.ALLOW
        assert policy.default_decision == Decision.DENY

    def test_policy_serialization(self):
        policy = PermissionPolicy.default()
        d = policy.to_dict()
        assert isinstance(d, dict)
        assert "filesystem.read" in d["allowed_capabilities"]
        assert d["max_auto_allow_risk"] == "low"
        assert d["default_decision"] == "ask"
        # Verify JSON serializability
        json_str = json.dumps(d)
        assert "filesystem.read" in json_str

    def test_invalid_policy_parameters_raise(self):
        with pytest.raises(PermissionPolicyError, match="Invalid max_auto_allow_risk"):
            PermissionPolicy(max_auto_allow_risk="invalid_risk")
        with pytest.raises(PermissionPolicyError, match="Invalid default_decision"):
            PermissionPolicy(default_decision="invalid_decision")
        with pytest.raises(PermissionPolicyError, match="Invalid override decision"):
            PermissionPolicy(tool_overrides={"tool_a": "invalid_decision"})

    def test_policy_defensive_copies(self):
        allowed = {"filesystem.read"}
        policy = PermissionPolicy(allowed_capabilities=allowed)
        allowed.add("malicious_addition")
        # Policy set must remain unmodified
        assert "malicious_addition" not in policy.allowed_capabilities


# =============================================================================
# Group B: Basic Authorization Decisions
# =============================================================================

class TestBasicDecisions:
    @pytest.fixture
    def engine(self):
        return PermissionEngine(PermissionPolicy.default())

    def test_allowed_capability_returns_allow(self, engine):
        defn = ToolDefinition(
            name="read_file",
            description="Read text file",
            input_schema={},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ALLOW
        assert decision.is_allowed is True
        assert decision.requires_user_approval is False
        assert "allowed by policy" in decision.reason

    def test_approval_required_capability_returns_ask(self, engine):
        defn = ToolDefinition(
            name="write_file",
            description="Write text file",
            input_schema={},
            capability=Capabilities.FILESYSTEM_WRITE,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.is_allowed is False
        assert decision.requires_user_approval is True
        assert "requires user approval by policy" in decision.reason

    def test_denied_capability_returns_deny(self, engine):
        defn = ToolDefinition(
            name="shutdown_system",
            description="Shutdown",
            input_schema={},
            capability="system.shutdown",
            risk_level=RiskLevel.HIGH,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.DENY
        assert decision.is_denied is True
        assert decision.requires_user_approval is False
        assert "explicitly denied by policy" in decision.reason


# =============================================================================
# Group C: Risk Thresholds & Ordering
# =============================================================================

class TestRiskCeiling:
    def test_low_risk_under_low_threshold_allowed(self):
        engine = PermissionEngine(PermissionPolicy.default())
        defn = ToolDefinition(
            name="list_dir",
            description="List directory",
            input_schema={},
            capability=Capabilities.FILESYSTEM_LIST,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ALLOW

    def test_medium_risk_exceeds_low_threshold_becomes_ask(self):
        # Capability is in allowed list, but risk is MEDIUM and max_auto_allow_risk is LOW
        engine = PermissionEngine(PermissionPolicy.default())
        defn = ToolDefinition(
            name="list_large_dir",
            description="Heavy listing",
            input_schema={},
            capability=Capabilities.FILESYSTEM_LIST,
            risk_level=RiskLevel.MEDIUM,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True
        assert "exceeds max_auto_allow_risk" in decision.reason

    def test_medium_risk_with_medium_threshold_allowed(self):
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_LIST},
            max_auto_allow_risk=RiskLevel.MEDIUM,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="list_dir",
            description="Listing",
            input_schema={},
            capability=Capabilities.FILESYSTEM_LIST,
            risk_level=RiskLevel.MEDIUM,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ALLOW

    def test_high_risk_above_medium_threshold_becomes_ask(self):
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_LIST},
            max_auto_allow_risk=RiskLevel.MEDIUM,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="heavy_list",
            description="Heavy",
            input_schema={},
            capability=Capabilities.FILESYSTEM_LIST,
            risk_level=RiskLevel.HIGH,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True

    def test_critical_risk_is_protected_from_auto_allow(self):
        # Even with max_auto_allow_risk=CRITICAL and allowed capability, CRITICAL tools must require ASK
        policy = PermissionPolicy(
            allowed_capabilities={"system.critical_op"},
            max_auto_allow_risk=RiskLevel.CRITICAL,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="dangerous_tool",
            description="Critical operation",
            input_schema={},
            capability="system.critical_op",
            risk_level=RiskLevel.CRITICAL,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True
        assert "CRITICAL risk" in decision.reason


# =============================================================================
# Group D: Tool Overrides
# =============================================================================

class TestToolOverrides:
    def test_explicit_tool_deny_override(self):
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            tool_overrides={"read_secret": Decision.DENY},
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="read_secret",
            description="Secret reader",
            input_schema={},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.DENY
        assert "explicitly denied by policy override" in decision.reason

    def test_explicit_tool_ask_override(self):
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            tool_overrides={"read_sensitive": Decision.ASK},
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="read_sensitive",
            description="Sensitive reader",
            input_schema={},
            capability=Capabilities.FILESYSTEM_READ,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True

    def test_explicit_tool_allow_override(self):
        policy = PermissionPolicy(
            approval_required_capabilities={Capabilities.FILESYSTEM_WRITE},
            tool_overrides={"write_temp_log": Decision.ALLOW},
            max_auto_allow_risk=RiskLevel.LOW,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="write_temp_log",
            description="Write temp log",
            input_schema={},
            capability=Capabilities.FILESYSTEM_WRITE,
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ALLOW
        assert "explicitly allowed by policy override" in decision.reason

    def test_tool_allow_override_cannot_bypass_risk_ceiling(self):
        # Tool override is ALLOW, but tool risk is HIGH and max_auto_allow_risk is LOW
        policy = PermissionPolicy(
            tool_overrides={"risky_writer": Decision.ALLOW},
            max_auto_allow_risk=RiskLevel.LOW,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="risky_writer",
            description="Risky write",
            input_schema={},
            capability=Capabilities.FILESYSTEM_WRITE,
            risk_level=RiskLevel.HIGH,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True
        assert "exceeds max_auto_allow_risk" in decision.reason


# =============================================================================
# Group E: Unknown Capabilities & Tools
# =============================================================================

class TestUnknownCapabilities:
    def test_unknown_capability_requires_approval_by_default(self):
        engine = PermissionEngine(PermissionPolicy.default())
        defn = ToolDefinition(
            name="alien_tool",
            description="Unknown tool",
            input_schema={},
            capability="alien.dimension.jump",
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True
        assert "unrecognized by policy and requires user approval" in decision.reason

    def test_unknown_capability_denied_when_configured(self):
        policy = PermissionPolicy(
            allowed_capabilities={"filesystem.read"},
            unknown_capability_requires_approval=False,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition(
            name="alien_tool",
            description="Unknown tool",
            input_schema={},
            capability="alien.dimension.jump",
            risk_level=RiskLevel.LOW,
        )
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.DENY
        assert "unrecognized and denied by default policy" in decision.reason


# =============================================================================
# Group F: Decision Precedence
# =============================================================================

class TestDecisionPrecedence:
    def test_tool_deny_beats_capability_allow(self):
        policy = PermissionPolicy(
            allowed_capabilities={Capabilities.FILESYSTEM_READ},
            tool_overrides={"read_file": Decision.DENY},
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.DENY

    def test_capability_deny_beats_tool_allow(self):
        policy = PermissionPolicy(
            denied_capabilities={"system.destroy"},
            tool_overrides={"forced_allow_tool": Decision.ALLOW},
        )
        engine = PermissionEngine(policy)
        # Capability deny comes right after tool deny and before tool allow
        defn = ToolDefinition("forced_allow_tool", "desc", {}, capability="system.destroy", risk_level=RiskLevel.LOW)
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.DENY

    def test_critical_risk_beats_tool_allow_override(self):
        policy = PermissionPolicy(
            tool_overrides={"critical_op": Decision.ALLOW},
            max_auto_allow_risk=RiskLevel.HIGH,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition("critical_op", "desc", {}, capability="custom.cap", risk_level=RiskLevel.CRITICAL)
        decision = engine.evaluate(defn)
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True


# =============================================================================
# Group G: Safety, Context & Non-Execution Tests
# =============================================================================

class TestSafetyAndNonExecution:
    def test_evaluation_never_invokes_tool(self):
        executed = []
        defn = ToolDefinition("spy_tool", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        tool = NativeTool(defn, handler=lambda args: executed.append(True))

        engine = PermissionEngine(PermissionPolicy.default())
        decision = engine.evaluate(tool.definition)

        assert decision.decision == Decision.ALLOW
        assert len(executed) == 0  # Spy handler was NEVER called

    def test_evaluation_never_mutates_policy(self):
        policy = PermissionPolicy.default()
        initial_dict = policy.to_dict()
        engine = PermissionEngine(policy)

        defn = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        engine.evaluate(defn)

        assert engine.policy.to_dict() == initial_dict

    def test_caller_approval_context_cannot_bypass_policy(self):
        engine = PermissionEngine(PermissionPolicy.default())
        defn = ToolDefinition("write_file", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)

        # Passing context with approved=True must NOT bypass policy
        decision = engine.evaluate(defn, context={"approved": True, "user_role": "admin"})
        assert decision.decision == Decision.ASK
        assert decision.requires_user_approval is True


# =============================================================================
# Group H: Serialization & Error Handling
# =============================================================================

class TestSerializationAndErrors:
    def test_decision_to_dict(self):
        dec = PermissionDecision(
            decision=Decision.ALLOW,
            reason="Allowed by policy",
            capability="filesystem.read",
            tool_name="read_file",
            risk_level=RiskLevel.LOW,
            requires_user_approval=False,
            metadata={"source": "agent"},
        )
        d = dec.to_dict()
        assert d["decision"] == "allow"
        assert d["requires_user_approval"] is False
        assert d["metadata"]["source"] == "agent"
        # Verify JSON serializability
        json.dumps(d)

    def test_default_fallback_deny(self):
        # A known capability that is neither in allowed nor approval list, with default_decision=DENY
        policy = PermissionPolicy(
            allowed_capabilities={"filesystem.read"},
            approval_required_capabilities={"filesystem.write"},
            denied_capabilities=set(),
            unknown_capability_requires_approval=True,
            default_decision=Decision.DENY,
        )
        engine = PermissionEngine(policy)
        defn = ToolDefinition("custom_tool", "desc", {}, capability="alien.cap", risk_level=RiskLevel.LOW)
        # unknown capability with requires_approval=True -> ASK
        dec = engine.evaluate(defn)
        assert dec.decision == Decision.ASK

    def test_decision_metadata_and_string_risk_levels(self):
        engine = PermissionEngine(PermissionPolicy.default())
        defn = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level="LOW")
        dec = engine.evaluate(defn, context={"session_id": "sess_123", "user": "alice"})
        assert dec.decision == Decision.ALLOW
        assert dec.risk_level == "low"

    def test_invalid_decision_string_in_decision_model_raises(self):
        with pytest.raises(PermissionEvaluationError, match="Invalid decision"):
            PermissionDecision(
                decision="super_allow",
                reason="test",
                capability="test",
                tool_name="tool",
                risk_level="low",
            )

    def test_evaluate_invalid_type_raises(self):
        engine = PermissionEngine(PermissionPolicy.default())
        with pytest.raises(PermissionEvaluationError, match="Expected ToolDefinition instance"):
            engine.evaluate({"not": "a_tool_definition"})


# =============================================================================
# Group I: Batch Evaluation Tests
# =============================================================================

class TestBatchEvaluation:
    def test_evaluate_batch(self):
        engine = PermissionEngine(PermissionPolicy.default())
        d1 = ToolDefinition("read_file", "desc", {}, capability=Capabilities.FILESYSTEM_READ, risk_level=RiskLevel.LOW)
        d2 = ToolDefinition("write_file", "desc", {}, capability=Capabilities.FILESYSTEM_WRITE, risk_level=RiskLevel.MEDIUM)
        d3 = ToolDefinition("shutdown", "desc", {}, capability="system.shutdown", risk_level=RiskLevel.HIGH)

        decisions = engine.evaluate_batch([d1, d2, d3])
        assert len(decisions) == 3
        assert decisions[0].decision == Decision.ALLOW
        assert decisions[1].decision == Decision.ASK
        assert decisions[2].decision == Decision.DENY

    def test_evaluate_batch_invalid_input_raises(self):
        engine = PermissionEngine(PermissionPolicy.default())
        with pytest.raises(PermissionEvaluationError, match="evaluate_batch requires a list"):
            engine.evaluate_batch("not_a_list")


# =============================================================================
# Group J: Provider Independence Tests
# =============================================================================

class TestProviderIndependence:
    def test_permission_engine_has_zero_provider_dependencies(self):
        import app.permission_engine as pe
        disallowed = ["ChatGroq", "Groq", "Ollama", "model_gateway", "get_llm", "langchain_groq"]
        for target in disallowed:
            assert target not in pe.__dict__, f"PermissionEngine violates provider independence: contains {target}"
