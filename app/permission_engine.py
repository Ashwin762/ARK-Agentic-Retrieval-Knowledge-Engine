"""
ARK Permission Engine — provider-independent authorization and policy evaluation layer.

Evaluates whether requested tool invocations are ALLOWED, REQUIRE USER APPROVAL (ASK),
or are DENIED based on capability allowlists, risk thresholds, and tool overrides.

Architectural Boundary:
- Evaluates authorization ONLY.
- Does NOT execute tools.
- Does NOT prompt the user or handle interactive consent UI.
- Does NOT trust arbitrary context flags.
"""

from enum import Enum
from typing import Any, Dict, List, Optional, Set, Union
import copy

import logging

from app import policy_floor
from app.tool_registry import Capabilities, RiskLevel, ToolDefinition


# =============================================================================
# 1. Decision Enum & Risk Ranking
# =============================================================================

class Decision(str, Enum):
    """Permission evaluation decision outcomes."""
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


# Numeric ordering of risk levels for strict threshold comparison
_RISK_RANK: Dict[RiskLevel, int] = {
    RiskLevel.LOW: 1,
    RiskLevel.MEDIUM: 2,
    RiskLevel.HIGH: 3,
    RiskLevel.CRITICAL: 4,
}


def _get_risk_rank(risk: Union[RiskLevel, str]) -> int:
    """Returns the numeric rank of a risk level (higher = more dangerous)."""
    if isinstance(risk, str):
        try:
            risk = RiskLevel(risk.lower())
        except ValueError:
            return 3  # Treat unrecognized risk strings conservatively as HIGH
    return _RISK_RANK.get(risk, 3)


# =============================================================================
# 2. Error Hierarchy
# =============================================================================

class PermissionEngineError(Exception):
    """Base exception for permission engine operations."""
    pass


class PermissionPolicyError(PermissionEngineError):
    """Raised when a permission policy is misconfigured or invalid."""
    pass


class PermissionEvaluationError(PermissionEngineError):
    """Raised when evaluation inputs are invalid."""
    pass


# =============================================================================
# 3. Decision Model
# =============================================================================

class PermissionDecision:
    """
    Structured, serializable authorization decision returned by the Permission Engine.
    """
    def __init__(
        self,
        decision: Union[Decision, str],
        reason: str,
        capability: str,
        tool_name: str,
        risk_level: Union[RiskLevel, str],
        requires_user_approval: Optional[bool] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        if isinstance(decision, str):
            try:
                self.decision = Decision(decision.lower())
            except ValueError:
                valid = [d.value for d in Decision]
                raise PermissionEvaluationError(f"Invalid decision '{decision}'. Must be one of {valid}.")
        elif isinstance(decision, Decision):
            self.decision = decision
        else:
            raise PermissionEvaluationError(f"Decision must be Decision enum or str, got '{type(decision).__name__}'.")

        self.reason = str(reason).strip()
        self.capability = str(capability).strip()
        self.tool_name = str(tool_name).strip()
        self.risk_level = risk_level.value if isinstance(risk_level, RiskLevel) else str(risk_level).lower()

        # By default, decision == ASK implies requires_user_approval = True
        if requires_user_approval is not None:
            self.requires_user_approval = bool(requires_user_approval)
        else:
            self.requires_user_approval = (self.decision == Decision.ASK)

        self.metadata = metadata or {}
        # Which layer produced this decision: "default", "user_policy",
        # "grant:<id>", "approval" or "floor:<rule>". Kept out of to_dict()
        # so existing serialized decisions are unchanged; the activity log
        # records it.
        self.decision_source = "default"
        # "click" when only an on-screen click may approve this ASK (set by
        # the floor: F1 capabilities and CRITICAL tools). Not in to_dict().
        self.required_channel: Optional[str] = None

    @property
    def is_allowed(self) -> bool:
        """Convenience check: True if tool invocation is directly allowed."""
        return self.decision == Decision.ALLOW

    @property
    def is_denied(self) -> bool:
        """Convenience check: True if tool invocation is denied."""
        return self.decision == Decision.DENY

    def to_dict(self) -> Dict[str, Any]:
        """Serializes decision for logging, audit, and agent consumption."""
        return {
            "decision": self.decision.value,
            "reason": self.reason,
            "capability": self.capability,
            "tool_name": self.tool_name,
            "risk_level": self.risk_level,
            "requires_user_approval": self.requires_user_approval,
            "metadata": self.metadata,
        }

    def __repr__(self) -> str:
        return (
            f"<PermissionDecision decision='{self.decision.value}' "
            f"tool='{self.tool_name}' capability='{self.capability}' "
            f"risk='{self.risk_level}' approval={self.requires_user_approval}>"
        )


# =============================================================================
# 4. Policy Model
# =============================================================================

class PermissionPolicy:
    """
    Configurable authorization policy defining capability sets, risk thresholds,
    and per-tool overrides. Implements defensive copies to prevent mutation during evaluation.
    """
    def __init__(
        self,
        allowed_capabilities: Optional[Union[Set[str], List[str]]] = None,
        approval_required_capabilities: Optional[Union[Set[str], List[str]]] = None,
        denied_capabilities: Optional[Union[Set[str], List[str]]] = None,
        max_auto_allow_risk: Union[RiskLevel, str] = RiskLevel.LOW,
        unknown_capability_requires_approval: bool = True,
        unknown_tool_requires_approval: bool = True,
        tool_overrides: Optional[Dict[str, Union[Decision, str]]] = None,
        default_decision: Union[Decision, str] = Decision.ASK,
    ):
        # Defensive set copies
        self.allowed_capabilities: Set[str] = set(allowed_capabilities) if allowed_capabilities else set()
        self.approval_required_capabilities: Set[str] = (
            set(approval_required_capabilities) if approval_required_capabilities else set()
        )
        self.denied_capabilities: Set[str] = set(denied_capabilities) if denied_capabilities else set()

        # Risk threshold validation
        if isinstance(max_auto_allow_risk, str):
            try:
                self.max_auto_allow_risk = RiskLevel(max_auto_allow_risk.lower())
            except ValueError:
                valid = [r.value for r in RiskLevel]
                raise PermissionPolicyError(f"Invalid max_auto_allow_risk '{max_auto_allow_risk}'. Must be one of {valid}.")
        elif isinstance(max_auto_allow_risk, RiskLevel):
            self.max_auto_allow_risk = max_auto_allow_risk
        else:
            raise PermissionPolicyError("max_auto_allow_risk must be a RiskLevel instance or string.")

        self.unknown_capability_requires_approval = bool(unknown_capability_requires_approval)
        self.unknown_tool_requires_approval = bool(unknown_tool_requires_approval)

        # Tool overrides validation and defensive copy
        self.tool_overrides: Dict[str, Decision] = {}
        if tool_overrides:
            if not isinstance(tool_overrides, dict):
                raise PermissionPolicyError("tool_overrides must be a dictionary of {tool_name: decision}.")
            for t_name, override_val in tool_overrides.items():
                if not isinstance(t_name, str) or not t_name.strip():
                    raise PermissionPolicyError("Tool override name must be a non-empty string.")
                if isinstance(override_val, str):
                    try:
                        self.tool_overrides[t_name.strip()] = Decision(override_val.lower())
                    except ValueError:
                        valid = [d.value for d in Decision]
                        raise PermissionPolicyError(
                            f"Invalid override decision '{override_val}' for tool '{t_name}'. Must be one of {valid}."
                        )
                elif isinstance(override_val, Decision):
                    self.tool_overrides[t_name.strip()] = override_val
                else:
                    raise PermissionPolicyError(f"Invalid override value for tool '{t_name}'.")

        # Default decision validation
        if isinstance(default_decision, str):
            try:
                self.default_decision = Decision(default_decision.lower())
            except ValueError:
                valid = [d.value for d in Decision]
                raise PermissionPolicyError(f"Invalid default_decision '{default_decision}'. Must be one of {valid}.")
        elif isinstance(default_decision, Decision):
            self.default_decision = default_decision
        else:
            raise PermissionPolicyError("default_decision must be a Decision instance or string.")

    @classmethod
    def default(cls) -> "PermissionPolicy":
        """
        Constructs the standard secure default ARK permission policy:
        - Read-only filesystem and graph capabilities are automatically allowed (up to LOW risk).
          These are deterministic, structural reads that return existing data verbatim
          (directory listings, file contents, graph entity/neighbor lookups) -- nothing
          is synthesized and no external LLM call is made.
        - Mutations, code execution, MCP invocations, code analysis, document
          Q&A, and document discovery all require user approval. DOCUMENT_QA
          (app.doc_mode.ask_document(), via the ask_document tool) sits here
          rather than in allowed_capabilities even though it cannot mutate
          anything, for the same reason CODE_ANALYZE does: it runs real LLM
          calls (routing, planning, generation, evaluation, sometimes
          reflection) to synthesize new text grounded in document content,
          which is categorically different from a passive, deterministic read
          like KNOWLEDGE_GRAPH_READ -- so it is not auto-ALLOWed just because
          it happens to be read-only. DOCUMENT_DISCOVERY (the
          discover_and_answer tool) is gated separately from DOCUMENT_QA, not
          folded into it: ask_document only ever reads a document a human
          already explicitly caused to be processed, while discover_and_answer
          has the agent itself choose which file to open from an entire
          human-approved watched directory -- a materially broader trust
          level that deserves its own capability and its own approval prompt,
          not to silently ride along with DOCUMENT_QA if that capability's
          tier is ever revisited later. WEB_SEARCH (the search_web tool) is
          gated too, for a reason distinct from every capability above it:
          those all read from a source that is either fixed and local
          (the sandbox, ask_document's already-loaded document) or bounded
          and human-pre-approved at the folder level (discover_and_answer's
          watched directories) -- WEB_SEARCH reaches the live, unbounded
          public internet, a source nobody pre-approved even loosely, whose
          content ARK does not control and cannot predict, and which is
          fetched into the LLM's context (a real prompt-injection surface
          no local-only capability has).
        - AUDIO_QA (the transcribe_and_answer_audio tool) is gated for the
          same reason DOCUMENT_QA is: app.audio_mode.ask_about_audio()
          runs a real LLM call to synthesize an answer grounded in a
          transcript, not a passive read. It is its own capability, not
          folded into DOCUMENT_QA, because audio and documents are
          genuinely different content sources with different pipelines --
          the same reasoning that keeps DOCUMENT_DISCOVERY and WEB_SEARCH
          each in their own capability too. risk_level is LOW at the tool
          (see build_transcribe_and_answer_audio_tool()'s own docstring),
          the same ceiling as DOCUMENT_QA -- nothing on disk or in the
          environment can be changed by it -- but note its `audio_path`
          argument is planner-filled from goal text, not a verified
          human file-picker selection like a real upload would be; the
          tool's own pre_permission_check (reusing app.path_safety's
          hard-exclusion layer) is what keeps that LOW honest, not this
          policy tier alone.
        - AUDIO_DISCOVERY (the discover_and_answer_audio tool) is gated
          for the SAME core reason DOCUMENT_DISCOVERY is -- not because it
          copies that tier, but because the same structural factor is
          genuinely present: the agent itself selects which audio file to
          open from an entire human-approved watched directory (config/
          watched_dirs.json's "watched_audio_directories"), rather than
          transcribing a file the request already named. That is a wider
          trust surface than AUDIO_QA's bounded single-file shape, the
          same "agent-chosen vs. request-named" line that separates
          DOCUMENT_DISCOVERY from DOCUMENT_QA above. It is its own
          capability, not folded into AUDIO_QA or DOCUMENT_DISCOVERY, for
          the same "don't blur a distinct trust boundary into an existing
          capability" principle applied throughout this policy. risk_level
          is MEDIUM at the tool (see build_discover_and_answer_audio_
          tool()'s own docstring for the full comparison against both
          AUDIO_QA and DOCUMENT_DISCOVERY) -- bounded to a pre-approved
          watched directory, so not HIGH, but a directory-wide agent
          selection, so not LOW either. One real difference from
          DOCUMENT_DISCOVERY was considered and found not to move the
          tier: app.audio_mode.transcribe_audio()/ask_about_audio() write
          no persistent state anywhere (transcripts are returned to the
          caller only), unlike DOCUMENT_DISCOVERY's process_document(),
          which writes to retriever.py's vector store and graph_store.py's
          knowledge graph -- but DOCUMENT_DISCOVERY's MEDIUM was reasoned
          from directory-wide selection, not persistence, so that
          difference doesn't change AUDIO_DISCOVERY's own tier.
        - DESKTOP_READ (the list_open_applications tool) is gated for a
          DIFFERENT reason than every capability above it: it makes no
          LLM call at all, it returns raw window-title/process-name data,
          no synthesis. What disqualifies it from allowed_capabilities is
          the property FILESYSTEM_READ/KNOWLEDGE_GRAPH_READ have that it
          doesn't: a bounded, pre-approved surface. This tool's surface
          is the whole live desktop, system-wide, with zero human
          curation of what's in scope before the agent can see it -- the
          same structural gap that keeps DOCUMENT_DISCOVERY and
          FILESYSTEM_READ_UNRESTRICTED ask/opt-in-gated regardless of
          their own separate reasons. risk_level is MEDIUM at the tool
          (see build_list_open_applications_tool()'s own docstring) --
          not LOW (no bounded/pre-approved source), not HIGH (a window
          title is shallow metadata, not the full arbitrary file content
          FILESYSTEM_READ_UNRESTRICTED can expose) -- for a third reason
          distinct from DOCUMENT_DISCOVERY's and WEB_SEARCH's own MEDIUM:
          unbounded, unpre-approved exposure of the user's live personal/
          professional context, confirmed real during design review (a
          real document's filename and a real conversation's topic, both
          visible from window titles alone). No pre_permission_check:
          there is no path-based hard-exclusion concept for a full-
          desktop snapshot -- the ASK gate itself, a human reviewing the
          exact request before any snapshot is taken, is the real
          safety mechanism here, not a heuristic content filter.
        - DESKTOP_LAUNCH_APP (the launch_application tool) is ARK's first
          real OS-level ACTION capability -- every capability above it
          reads, synthesizes, or writes only within ARK's own sandbox or
          an already-approved watched source; this one causes the OS to
          start a real, independently-running process. Gated here for a
          reason distinct from every capability above it: not "the agent
          chooses from a bounded set" (DOCUMENT_DISCOVERY/AUDIO_DISCOVERY
          already established that alone only earns MEDIUM), but "what
          happens after the choice succeeds" -- a live process on the
          user's real desktop, with the full privileges of the logged-in
          Windows session, persisting until a human closes it. risk_level
          is CRITICAL at the tool (see build_launch_application_tool()'s
          own docstring for the full reasoning against DOCUMENT_
          DISCOVERY, PYTHON_EXECUTE, and FILESYSTEM_READ_UNRESTRICTED,
          none of which this tier was copied from) -- the first real use
          of RiskLevel.CRITICAL in this policy, chosen specifically so
          this capability can never be auto-allowed by ANY future policy
          configuration (PermissionEngine.evaluate()'s own Step 3 forces
          ASK for CRITICAL regardless of max_auto_allow_risk), not merely
          by today's default. Bounded by TWO independent gates before any
          launch is attempted: a human-edited, no-agent-writer allowlist
          (config/launchable_apps.json, same principle as watched_dirs_
          config.py) naming the closed set of apps that may ever launch,
          and a SEPARATE hard-coded denylist (app.desktop_launch_safety,
          NOT a reuse of app.path_safety's roots -- those roots are
          exactly where legitimate launchable apps live) of dangerous
          executable identities that stays refused even if a human
          mistakenly allowlists one. No arguments/parameters reach the
          launched process in this slice, eliminating injection as a
          concern entirely; no further control, reading, or interaction
          with what launches is possible, structurally proven (see tests/
          test_launch_app_no_control_capability.py's AST-based scan,
          same methodology as desktop_awareness's own).
        - FILESYSTEM_READ_UNRESTRICTED and FILESYSTEM_WRITE_UNRESTRICTED are
          the highest-risk capabilities in this policy: real access outside
          ARK's own sandbox, to the rest of the local disk. Their tools are
          structurally absent unless the ARK_ALLOW_FULL_DISK_ACCESS
          environment variable is set (see tool_registry.register_default_
          tools()) -- not merely denied by default, simply never registered,
          so there is no capability for this policy to even classify unless
          an operator has opted in. When opted in: READ is ask-gated at
          HIGH -- non-destructive, but a real, much larger confidentiality
          surface than any other ask-gated capability, and a genuine
          legitimate use exists, so DENY would make the capability pointless
          to have built. WRITE is denied outright, not merely ask-gated,
          same tier as FILESYSTEM_DELETE: overwriting an arbitrary real file
          system-wide is comparably destructive (no ARK-side undo/versioning
          exists for a file outside its own sandbox), and unlike
          write_sandbox_file, there is no disposable-folder backstop here --
          the blast radius is the whole disk minus a short, hard-coded
          exclusion list (see app.path_safety), which is also checked as an
          entirely separate, independent layer BEFORE this policy is ever
          evaluated, not a substitute for this DENY.
        - Destructive system actions -- OS-level (shutdown/reboot/format) and
          filesystem deletion (irreversible, unlike write, which can be undone
          by writing again) -- are explicitly denied outright, never merely
          ask-gated.
        - Unknown capabilities require approval.
        - Phase 2 daily skills (see docs/SIRI_ROADMAP.md section 3's full
          classification table): ASSISTANT_REMINDER_READ, ASSISTANT_NOTES_READ
          (deterministic reads of ARK's own bounded local JSON stores, the
          same "bounded + pre-approved" shape as FILESYSTEM_READ/
          KNOWLEDGE_GRAPH_READ) join allowed_capabilities at LOW. Every
          Phase 2 WRITE/state-change capability (ASSISTANT_REMINDER_WRITE,
          ASSISTANT_NOTES_WRITE, SYSTEM_VOLUME_CONTROL,
          SYSTEM_BRIGHTNESS_CONTROL, DESKTOP_OPEN_URL, DESKTOP_CLIPBOARD_WRITE,
          FILESYSTEM_SEARCH_CONTENTS) joins approval_required_capabilities at
          MEDIUM, per the floor stated in this phase's own brief ("anything
          that changes system state is at least MEDIUM/ASK"; FILESYSTEM_
          SEARCH_CONTENTS is a READ, not a write, but joins this tier anyway
          because reading file CONTENT -- not just a name -- is the same
          "content crosses the trust boundary" reasoning that keeps
          FILESYSTEM_READ_UNRESTRICTED's read side ask-gated too).
          DESKTOP_CLIPBOARD_READ and DESKTOP_SCREEN_READ join approval_
          required_capabilities at HIGH -- both can expose arbitrary live
          secrets/content with zero pre-approval of what's actually there,
          the same reasoning already applied to FILESYSTEM_READ_UNRESTRICTED;
          both tools are ALSO structurally unregistered unless their own
          ARK_ALLOW_CLIPBOARD_READ/ARK_ALLOW_SCREEN_READ flag is set (see
          app.tool_registry.register_default_tools()), so this policy entry
          only ever matters once an operator has already opted in.
          DESKTOP_OPEN_URL is HIGH, not CRITICAL, matching the reasoning in
          build_open_url_tool()'s own docstring: the URL argument reaches
          the opened browser (unlike launch_application, where no argument
          reaches the launched process), but it opens the user's own
          default browser, never an arbitrary executable, and is hard-
          gated by app.open_url_safety's https-only + private-IP-range
          pre_permission_check before this policy is ever consulted.
        """
        return cls(
            allowed_capabilities={
                Capabilities.FILESYSTEM_READ,
                Capabilities.FILESYSTEM_SEARCH,
                Capabilities.FILESYSTEM_LIST,
                Capabilities.KNOWLEDGE_GRAPH_READ,
                Capabilities.ASSISTANT_REMINDER_READ,
                Capabilities.ASSISTANT_NOTES_READ,
                Capabilities.SYSTEM_CLOCK_READ,  # M13: get_time / get_date
            },
            approval_required_capabilities={
                Capabilities.FILESYSTEM_WRITE,
                Capabilities.PYTHON_EXECUTE,
                Capabilities.CODE_ANALYZE,
                Capabilities.MCP_INVOKE,
                Capabilities.DOCUMENT_QA,
                Capabilities.DOCUMENT_DISCOVERY,
                Capabilities.WEB_SEARCH,
                Capabilities.AUDIO_QA,
                Capabilities.AUDIO_DISCOVERY,
                Capabilities.DESKTOP_READ,
                Capabilities.DESKTOP_LAUNCH_APP,
                Capabilities.DESKTOP_LAUNCH_KNOWN_APP,  # M13: launch_known_application (LOW, still ASK)
                Capabilities.SYSTEM_MEDIA_CONTROL,      # M13: media_play_pause / media_next / media_prev
                Capabilities.DESKTOP_UI_QUERY,
                Capabilities.DESKTOP_INPUT,
                Capabilities.BROWSER_CONTROL,
                Capabilities.FILESYSTEM_READ_UNRESTRICTED,
                Capabilities.ASSISTANT_REMINDER_WRITE,
                Capabilities.ASSISTANT_NOTES_WRITE,
                Capabilities.SYSTEM_VOLUME_CONTROL,
                Capabilities.SYSTEM_BRIGHTNESS_CONTROL,
                Capabilities.DESKTOP_OPEN_URL,
                Capabilities.FILESYSTEM_SEARCH_CONTENTS,
                Capabilities.DESKTOP_CLIPBOARD_WRITE,
                Capabilities.DESKTOP_CLIPBOARD_READ,
                Capabilities.DESKTOP_SCREEN_READ,
            },
            denied_capabilities={
                "system.shutdown",
                "system.reboot",
                "system.format",
                Capabilities.FILESYSTEM_DELETE,
                Capabilities.FILESYSTEM_WRITE_UNRESTRICTED,
            },
            max_auto_allow_risk=RiskLevel.LOW,
            unknown_capability_requires_approval=True,
            unknown_tool_requires_approval=True,
            default_decision=Decision.ASK,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Returns JSON-serializable dictionary representation of policy configuration."""
        return {
            "allowed_capabilities": sorted(list(self.allowed_capabilities)),
            "approval_required_capabilities": sorted(list(self.approval_required_capabilities)),
            "denied_capabilities": sorted(list(self.denied_capabilities)),
            "max_auto_allow_risk": self.max_auto_allow_risk.value,
            "unknown_capability_requires_approval": self.unknown_capability_requires_approval,
            "unknown_tool_requires_approval": self.unknown_tool_requires_approval,
            "tool_overrides": {k: v.value for k, v in self.tool_overrides.items()},
            "default_decision": self.default_decision.value,
        }

    def __repr__(self) -> str:
        return (
            f"<PermissionPolicy allowed={len(self.allowed_capabilities)} "
            f"approval={len(self.approval_required_capabilities)} "
            f"denied={len(self.denied_capabilities)} "
            f"max_risk='{self.max_auto_allow_risk.value}'>"
        )


# =============================================================================
# 5. Permission Engine
# =============================================================================

class PermissionEngine:
    """
    Evaluates tool invocation authorization against a PermissionPolicy.
    Evaluation is completely local, deterministic, and does NOT execute tools.
    """
    def __init__(
        self,
        policy: Optional[PermissionPolicy] = None,
        approval_manager: Optional[Any] = None,
        user_policy: Optional[Any] = None,
    ):
        self._policy = copy.deepcopy(policy) if policy is not None else PermissionPolicy.default()
        self._approval_manager = approval_manager
        # The user's policy layer (app.user_policy): a callable
        # (tool_definition, arguments, context) -> ("allow"|"ask"|"deny", source)
        # or None. None (the default, and every existing caller) means no
        # user layer: decisions are exactly the default policy's.
        self._user_policy = user_policy

    @property
    def policy(self) -> PermissionPolicy:
        """Returns a defensive copy of the current policy."""
        return copy.deepcopy(self._policy)

    @property
    def approval_manager(self) -> Optional[Any]:
        return self._approval_manager

    def evaluate(
        self,
        tool_definition: ToolDefinition,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> PermissionDecision:
        """
        Evaluates authorization for a requested tool invocation.
        If the policy decision is ASK and a valid, unexpired approval artifact matching
        the exact action identity is provided in context, the decision transitions to ALLOW.
        Policy DENY decisions can NEVER be overridden by approval.
        """
        base_decision = self._evaluate_policy(tool_definition=tool_definition, arguments=arguments, context=context)

        # Approvals only satisfy ASK decisions; they NEVER override DENY
        if base_decision.decision == Decision.ASK and context and isinstance(context, dict):
            approval_id = context.get("approval_id")
            task_id = context.get("task_id", "")
            if approval_id and self._approval_manager is not None:
                is_valid, validation_reason = self._approval_manager.validate_approval(
                    approval_id=str(approval_id),
                    task_id=str(task_id),
                    tool_name=tool_definition.name,
                    capability=tool_definition.capability,
                    risk_level=tool_definition.risk_level,
                    arguments=arguments,
                )
                if is_valid:
                    approved = PermissionDecision(
                        decision=Decision.ALLOW,
                        reason=f"Explicit user approval verified for approval '{approval_id}'.",
                        capability=tool_definition.capability,
                        tool_name=tool_definition.name,
                        risk_level=tool_definition.risk_level,
                        requires_user_approval=False,
                        metadata={"approval_id": approval_id, "approved_by_user": True},
                    )
                    approved.decision_source = "approval"
                    return approved
                else:
                    return PermissionDecision(
                        decision=Decision.ASK,
                        reason=f"{base_decision.reason} (Provided approval invalid: {validation_reason})",
                        capability=tool_definition.capability,
                        tool_name=tool_definition.name,
                        risk_level=tool_definition.risk_level,
                        requires_user_approval=True,
                        metadata={"approval_id": approval_id, "approval_validation_error": validation_reason},
                    )

        return base_decision

    def _evaluate_policy(
        self,
        tool_definition: ToolDefinition,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> PermissionDecision:
        """
        Evaluates authorization in three layers:
          0. The floor (app.policy_floor.floor_decision): DENY ends evaluation;
             ASK(click) is applied last as a minimum. Nothing below can loosen it.
          1. The default policy (steps 1-9 in _evaluate_default_policy).
          2. The user's policy, if this engine has one: Deny/Ask can tighten
             anything; Allow only turns a default ASK into ALLOW, and never
             when the floor has a rule for this tool (F1/F2/F3). Scope, risk
             ceiling and taint checks live in app.user_policy.
        The result is never looser than the floor's minimum (stricter()).
        """
        if not isinstance(tool_definition, ToolDefinition):
            raise PermissionEvaluationError(
                f"Expected ToolDefinition instance, got '{type(tool_definition).__name__}'."
            )
        safe_arguments = arguments if isinstance(arguments, dict) else {}
        safe_context = context if isinstance(context, dict) else {}

        # Step 0: the floor.
        floor = policy_floor.floor_decision(tool_definition, safe_arguments, safe_context)
        if floor is not None and floor.decision == policy_floor.DENY:
            return self._floor_to_decision(floor, tool_definition)

        decision = self._evaluate_default_policy(tool_definition=tool_definition, arguments=arguments, context=context)

        # The user's layer. It fails closed: if it raises, the result is at
        # least ASK, never a default ALLOW.
        if self._user_policy is not None and decision.decision != Decision.DENY:
            try:
                user = self._user_policy(tool_definition, safe_arguments, safe_context)
            except Exception as e:
                _log.warning("user permission layer failed for %s (%s); asking instead",
                             tool_definition.name, type(e).__name__)
                user = ("ask", "user_policy_error")
            if user is not None:
                decision = self._apply_user_decision(decision, user, tool_definition, floor)

        if floor is not None:
            # On a tie the floor's decision wins, so it keeps
            # required_channel="click" and decision_source="floor:<rule>".
            decision = stricter(self._floor_to_decision(floor, tool_definition), decision)
        return decision

    def _floor_to_decision(self, floor: "policy_floor.FloorRule", tool_definition: ToolDefinition) -> PermissionDecision:
        is_deny = floor.decision == policy_floor.DENY
        result = PermissionDecision(
            decision=Decision.DENY if is_deny else Decision.ASK,
            reason=floor.reason,
            capability=tool_definition.capability,
            tool_name=tool_definition.name,
            risk_level=tool_definition.risk_level,
            requires_user_approval=not is_deny,
        )
        result.decision_source = f"floor:{floor.rule}"
        result.required_channel = floor.required_channel
        return result

    def _apply_user_decision(self, base: PermissionDecision, user: Any, tool_definition: ToolDefinition,
                             floor: Optional["policy_floor.FloorRule"]) -> PermissionDecision:
        try:
            user_decision, source = user
        except (TypeError, ValueError):
            return base
        if user_decision == "deny":
            result = PermissionDecision(
                decision=Decision.DENY,
                reason=f"'{tool_definition.capability}' is turned off in your ARK permission settings.",
                capability=tool_definition.capability,
                tool_name=tool_definition.name,
                risk_level=tool_definition.risk_level,
            )
            result.decision_source = str(source)
            return result
        if user_decision == "ask":
            if base.decision != Decision.ALLOW:
                if source == "user_policy_error" and base.decision == Decision.ASK:
                    base.decision_source = "user_policy_error"
                return base
            result = PermissionDecision(
                decision=Decision.ASK,
                reason=f"Your ARK permission settings ask before '{tool_definition.capability}'.",
                capability=tool_definition.capability,
                tool_name=tool_definition.name,
                risk_level=tool_definition.risk_level,
                requires_user_approval=True,
            )
            result.decision_source = str(source)
            return result
        if user_decision == "allow":
            if (base.decision != Decision.ASK or floor is not None
                    or policy_floor.is_floor_capability(tool_definition.capability)
                    or _get_risk_rank(tool_definition.risk_level) >= _RISK_RANK[RiskLevel.CRITICAL]):
                return base
            result = PermissionDecision(
                decision=Decision.ALLOW,
                reason=f"Allowed by your ARK permission settings ({source}).",
                capability=tool_definition.capability,
                tool_name=tool_definition.name,
                risk_level=tool_definition.risk_level,
                requires_user_approval=False,
            )
            result.decision_source = str(source)
            return result
        return base

    def _evaluate_default_policy(
        self,
        tool_definition: ToolDefinition,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> PermissionDecision:
        """
        Evaluates authorization for a requested tool invocation.
        Precedence:
          1. Explicit tool DENY override
          2. Explicit capability DENY
          3. CRITICAL risk protection (never automatically allowed)
          4. Explicit tool ASK override
          5. Explicit capability ASK / approval requirement
          6. Explicit tool ALLOW override (checked against risk ceiling)
          7. Allowed capability (checked against risk ceiling)
          8. Unknown capability policy (ASK or DENY)
          9. Default policy decision
        """
        if not isinstance(tool_definition, ToolDefinition):
            raise PermissionEvaluationError(
                f"Expected ToolDefinition instance, got '{type(tool_definition).__name__}'."
            )

        tool_name = tool_definition.name
        capability = tool_definition.capability
        risk_level = tool_definition.risk_level
        tool_risk_rank = _get_risk_rank(risk_level)
        max_allow_rank = _get_risk_rank(self._policy.max_auto_allow_risk)

        # ---------------------------------------------------------------------
        # Precedence Step 1: Explicit tool DENY override
        # ---------------------------------------------------------------------
        if tool_name in self._policy.tool_overrides:
            override = self._policy.tool_overrides[tool_name]
            if override == Decision.DENY:
                return PermissionDecision(
                    decision=Decision.DENY,
                    reason=f"Tool '{tool_name}' is explicitly denied by policy override.",
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                )

        # ---------------------------------------------------------------------
        # Precedence Step 2: Explicit capability DENY
        # ---------------------------------------------------------------------
        if capability in self._policy.denied_capabilities:
            return PermissionDecision(
                decision=Decision.DENY,
                reason=f"Capability '{capability}' is explicitly denied by policy.",
                capability=capability,
                tool_name=tool_name,
                risk_level=risk_level,
            )

        # ---------------------------------------------------------------------
        # Precedence Step 3: CRITICAL risk protection
        # CRITICAL tools must never be automatically allowed under any policy.
        # ---------------------------------------------------------------------
        if risk_level == RiskLevel.CRITICAL:
            return PermissionDecision(
                decision=Decision.ASK,
                reason=(
                    f"Tool '{tool_name}' carries CRITICAL risk and cannot be automatically "
                    "allowed; requires explicit user approval."
                ),
                capability=capability,
                tool_name=tool_name,
                risk_level=risk_level,
                requires_user_approval=True,
            )

        # ---------------------------------------------------------------------
        # Precedence Step 4: Explicit tool ASK override
        # ---------------------------------------------------------------------
        if tool_name in self._policy.tool_overrides:
            override = self._policy.tool_overrides[tool_name]
            if override == Decision.ASK:
                return PermissionDecision(
                    decision=Decision.ASK,
                    reason=f"Tool '{tool_name}' is explicitly configured to require user approval.",
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=True,
                )

        # ---------------------------------------------------------------------
        # Precedence Step 5: Explicit tool ALLOW override (with risk ceiling check)
        # ---------------------------------------------------------------------
        if tool_name in self._policy.tool_overrides:
            override = self._policy.tool_overrides[tool_name]
            if override == Decision.ALLOW:
                if tool_risk_rank <= max_allow_rank:
                    return PermissionDecision(
                        decision=Decision.ALLOW,
                        reason=f"Tool '{tool_name}' is explicitly allowed by policy override.",
                        capability=capability,
                        tool_name=tool_name,
                        risk_level=risk_level,
                        requires_user_approval=False,
                    )
                else:
                    return PermissionDecision(
                        decision=Decision.ASK,
                        reason=(
                            f"Tool '{tool_name}' has an ALLOW override, but its risk level "
                            f"'{risk_level.value}' exceeds max_auto_allow_risk '{self._policy.max_auto_allow_risk.value}'."
                        ),
                        capability=capability,
                        tool_name=tool_name,
                        risk_level=risk_level,
                        requires_user_approval=True,
                    )

        # ---------------------------------------------------------------------
        # Precedence Step 6: Explicit capability ASK / approval requirement
        # ---------------------------------------------------------------------
        if capability in self._policy.approval_required_capabilities:
            return PermissionDecision(
                decision=Decision.ASK,
                reason=f"Capability '{capability}' requires user approval by policy.",
                capability=capability,
                tool_name=tool_name,
                risk_level=risk_level,
                requires_user_approval=True,
            )

        # ---------------------------------------------------------------------
        # Precedence Step 7: Allowed capability (with risk ceiling check)
        # ---------------------------------------------------------------------
        if capability in self._policy.allowed_capabilities:
            if tool_risk_rank <= max_allow_rank:
                return PermissionDecision(
                    decision=Decision.ALLOW,
                    reason=(
                        f"Capability '{capability}' is allowed by policy and risk level "
                        f"'{risk_level.value}' is within auto-allow threshold '{self._policy.max_auto_allow_risk.value}'."
                    ),
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=False,
                )
            else:
                return PermissionDecision(
                    decision=Decision.ASK,
                    reason=(
                        f"Capability '{capability}' is allowed, but tool '{tool_name}' risk level "
                        f"'{risk_level.value}' exceeds max_auto_allow_risk '{self._policy.max_auto_allow_risk.value}'."
                    ),
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=True,
                )

        # ---------------------------------------------------------------------
        # Precedence Step 8: Unknown capability policy
        # ---------------------------------------------------------------------
        is_known_cap = (
            capability in self._policy.allowed_capabilities
            or capability in self._policy.approval_required_capabilities
            or capability in self._policy.denied_capabilities
        )
        if not is_known_cap:
            if self._policy.unknown_capability_requires_approval:
                return PermissionDecision(
                    decision=Decision.ASK,
                    reason=f"Capability '{capability}' is unrecognized by policy and requires user approval by default.",
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=True,
                )
            else:
                return PermissionDecision(
                    decision=Decision.DENY,
                    reason=f"Capability '{capability}' is unrecognized and denied by default policy.",
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                )

        # ---------------------------------------------------------------------
        # Precedence Step 9: Default decision fallback
        # ---------------------------------------------------------------------
        default_dec = self._policy.default_decision
        if default_dec == Decision.ALLOW:
            if tool_risk_rank <= max_allow_rank:
                return PermissionDecision(
                    decision=Decision.ALLOW,
                    reason=f"Tool '{tool_name}' is allowed by default policy fallback.",
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=False,
                )
            else:
                return PermissionDecision(
                    decision=Decision.ASK,
                    reason=(
                        f"Default policy is ALLOW, but tool '{tool_name}' risk level "
                        f"'{risk_level.value}' exceeds max_auto_allow_risk '{self._policy.max_auto_allow_risk.value}'."
                    ),
                    capability=capability,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    requires_user_approval=True,
                )
        elif default_dec == Decision.ASK:
            return PermissionDecision(
                decision=Decision.ASK,
                reason=f"Tool '{tool_name}' requires user approval according to default policy.",
                capability=capability,
                tool_name=tool_name,
                risk_level=risk_level,
                requires_user_approval=True,
            )
        else:
            return PermissionDecision(
                decision=Decision.DENY,
                reason=f"Tool '{tool_name}' is denied according to default policy.",
                capability=capability,
                tool_name=tool_name,
                risk_level=risk_level,
            )

    def evaluate_batch(
        self,
        tool_definitions: List[ToolDefinition],
        context: Optional[Dict[str, Any]] = None,
    ) -> List[PermissionDecision]:
        """
        Evaluates a list of ToolDefinition instances in deterministic order without tool execution.
        """
        if not isinstance(tool_definitions, list):
            raise PermissionEvaluationError("evaluate_batch requires a list of ToolDefinition objects.")

        decisions: List[PermissionDecision] = []
        for defn in tool_definitions:
            decisions.append(self.evaluate(defn, context=context))
        return decisions


_log = logging.getLogger("ark.permission_engine")
_STRICTNESS = {Decision.ALLOW: 0, Decision.ASK: 1, Decision.DENY: 2}


def stricter(a: PermissionDecision, b: PermissionDecision) -> PermissionDecision:
    """The stricter of two decisions: DENY > ASK > ALLOW. On a tie the first
    one is kept unchanged; the engine passes the floor's decision first so a
    tie keeps the floor's required_channel and decision_source."""
    return b if _STRICTNESS[b.decision] > _STRICTNESS[a.decision] else a
