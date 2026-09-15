"""
ARK Execution Boundary — authorized execution gateway for tools.

Enforces the mandatory execution pipeline:
  1. Validate execution request shape.
  2. Resolve tool from Tool Registry.
  3. Obtain ToolDefinition.
  4. Run the tool's optional pre_permission_check, if it declares one --
     an independent hard gate that runs BEFORE the Permission Engine ever
     sees the request. A refusal here is unconditional: no Permission
     Engine decision is made and no approval is ever created, so no
     approval (forged, replayed, or genuine-but-reused) can reach a
     request this step refuses. Defaults to a no-op for every tool that
     doesn't declare one -- zero behavior change for tools without it.
  5. Evaluate authorization using Permission Engine.
  6. Refuse execution if decision != ALLOW.
  7. Execute ONLY through ToolRegistry.invoke() or ToolRegistry.invoke_async().
  8. Normalize ToolResult into structured ExecutionResult.
  9. Record safe execution metadata (zero secrets).

Architectural Boundary:
  - The ONLY authorized gateway for agent tool invocations.
  - Contains NO autonomous loops, planning, LLM calls, or provider logic.
  - NEVER directly calls tool handlers, MCP transports, or arbitrary callables.
  - NEVER executes shell commands or subprocesses.
"""

from typing import Any, Dict, List, Optional, Union
import time
import uuid

from app.tool_registry import (
    ToolRegistry,
    ToolResult,
    ToolDefinition,
    ToolNotFoundError,
    ToolValidationError,
    ToolRegistryError,
)
from app.permission_engine import (
    PermissionEngine,
    PermissionDecision,
    Decision,
    PermissionEngineError,
)


# =============================================================================
# 1. Error Hierarchy
# =============================================================================

class ExecutionBoundaryError(Exception):
    """Base exception for execution boundary operations."""
    pass


class ExecutionRequestError(ExecutionBoundaryError):
    """Raised when an execution request is malformed or invalid."""
    pass


class ExecutionInfrastructureError(ExecutionBoundaryError):
    """Raised when the boundary encounters an internal infrastructure setup failure."""
    pass


# =============================================================================
# 2. Request & Result Models
# =============================================================================

def _generate_request_id() -> str:
    """Generates a safe, locally unique request identifier."""
    return f"req_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"


class ExecutionRequest:
    """
    Structured, validated request for a single tool invocation.
    """
    def __init__(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
    ):
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ExecutionRequestError("tool_name must be a non-empty string.")

        self.tool_name = tool_name.strip()
        self.arguments = arguments if arguments is not None else {}
        if not isinstance(self.arguments, dict):
            raise ExecutionRequestError(f"arguments must be a dictionary, got '{type(self.arguments).__name__}'.")

        self.context = context if context is not None else {}
        if not isinstance(self.context, dict):
            raise ExecutionRequestError(f"context must be a dictionary, got '{type(self.context).__name__}'.")

        self.request_id = str(request_id).strip() if request_id else _generate_request_id()

    def to_dict(self) -> Dict[str, Any]:
        """Returns JSON-serializable dictionary representation of the request."""
        return {
            "tool_name": self.tool_name,
            "arguments": self.arguments,
            "context": self.context,
            "request_id": self.request_id,
        }

    def __repr__(self) -> str:
        return f"<ExecutionRequest tool='{self.tool_name}' req_id='{self.request_id}'>"


class ExecutionResult:
    """
    Structured, normalized result returned by the Execution Boundary.
    Wraps the underlying ToolResult and attaches authorization and execution metadata.
    """
    def __init__(
        self,
        success: bool,
        tool_name: str,
        request_id: str,
        output: Any = None,
        error: Optional[Union[Dict[str, Any], str]] = None,
        permission_decision: Optional[Union[PermissionDecision, Dict[str, Any]]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.success = bool(success)
        self.tool_name = str(tool_name)
        self.request_id = str(request_id)
        self.output = output

        if isinstance(error, str):
            self.error: Optional[Dict[str, Any]] = {"message": error, "type": "ExecutionError"}
        elif isinstance(error, dict):
            self.error = error
        else:
            self.error = None

        if isinstance(permission_decision, PermissionDecision):
            self.permission_decision: Optional[Dict[str, Any]] = permission_decision.to_dict()
        elif isinstance(permission_decision, dict):
            self.permission_decision = permission_decision
        else:
            self.permission_decision = None

        self.metadata = metadata or {}

    def to_dict(self) -> Dict[str, Any]:
        """Returns JSON-serializable dictionary representation of the execution result."""
        return {
            "success": self.success,
            "tool_name": self.tool_name,
            "request_id": self.request_id,
            "output": self.output,
            "error": self.error,
            "permission_decision": self.permission_decision,
            "metadata": self.metadata,
        }

    def __repr__(self) -> str:
        return f"<ExecutionResult tool='{self.tool_name}' success={self.success} req_id='{self.request_id}'>"


# =============================================================================
# 3. Execution Boundary
# =============================================================================

class ExecutionBoundary:
    """
    The central authorized execution gateway for tools in ARK.
    Mediates between request intent, authorization policy, and registry execution.
    """
    def __init__(
        self,
        registry: ToolRegistry,
        permission_engine: PermissionEngine,
        timeout: Optional[float] = None,
        approval_manager: Optional[Any] = None,
    ):
        if not isinstance(registry, ToolRegistry):
            raise ExecutionInfrastructureError(
                f"Expected ToolRegistry instance, got '{type(registry).__name__}'."
            )
        if not isinstance(permission_engine, PermissionEngine):
            raise ExecutionInfrastructureError(
                f"Expected PermissionEngine instance, got '{type(permission_engine).__name__}'."
            )

        self._registry = registry
        self._permission_engine = permission_engine
        self._timeout = timeout
        self._approval_manager = approval_manager

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    @property
    def permission_engine(self) -> PermissionEngine:
        return self._permission_engine

    @property
    def approval_manager(self) -> Optional[Any]:
        return self._approval_manager

    def execute_request(self, request: ExecutionRequest) -> ExecutionResult:
        """Executes a validated ExecutionRequest synchronously."""
        return self._execute_sync(request)

    async def execute_request_async(self, request: ExecutionRequest) -> ExecutionResult:
        """Executes a validated ExecutionRequest asynchronously."""
        return await self._execute_async(request)

    def execute(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
    ) -> ExecutionResult:
        """
        Primary synchronous tool execution entry point.
        """
        request = ExecutionRequest(
            tool_name=tool_name,
            arguments=arguments,
            context=context,
            request_id=request_id,
        )
        return self.execute_request(request)

    async def execute_async(
        self,
        tool_name: str,
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
        request_id: Optional[str] = None,
    ) -> ExecutionResult:
        """
        Primary asynchronous tool execution entry point.
        """
        request = ExecutionRequest(
            tool_name=tool_name,
            arguments=arguments,
            context=context,
            request_id=request_id,
        )
        return await self.execute_request_async(request)

    # -------------------------------------------------------------------------
    # Internal Pipeline Implementations
    # -------------------------------------------------------------------------

    def _execute_sync(self, request: ExecutionRequest) -> ExecutionResult:
        start_time = time.perf_counter()

        # Step 1: Tool Lookup from Registry
        try:
            tool = self._registry.get(request.tool_name)
        except ToolNotFoundError as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": "ToolNotFoundError"},
                permission_decision=None,
                metadata={"execution_time_seconds": elapsed, "status": "tool_not_found"},
            )

        tool_definition = tool.definition

        # Step 1.5: Hard Pre-Permission Check (independent of the Permission
        # Engine -- see ToolDefinition.pre_permission_check). Runs BEFORE any
        # PermissionEngine.evaluate() call, so a refusal here means no
        # Decision is ever produced and no approval is ever created for
        # this request -- nothing a forged or replayed approval could target.
        pre_check = tool_definition.pre_permission_check
        if pre_check is not None:
            try:
                hard_denied, hard_reason = pre_check(request.arguments or {})
            except Exception as e:
                hard_denied, hard_reason = True, f"pre_permission_check raised {type(e).__name__}: {e}"
            if hard_denied:
                elapsed = round(time.perf_counter() - start_time, 4)
                return ExecutionResult(
                    success=False,
                    tool_name=request.tool_name,
                    request_id=request.request_id,
                    output=None,
                    error={
                        "message": f"Action blocked by hard exclusion (checked before policy evaluation): {hard_reason}",
                        "type": "HardExclusionDenied",
                    },
                    permission_decision=None,
                    metadata={"execution_time_seconds": elapsed, "status": "hard_denied"},
                )

        # Step 2: Evaluate Permission
        decision = self._permission_engine.evaluate(
            tool_definition=tool_definition,
            arguments=request.arguments,
            context=request.context,
        )

        # Step 3: Enforce Permission Gate (NO ALLOW -> NO EXECUTE)
        if decision.decision != Decision.ALLOW:
            elapsed = round(time.perf_counter() - start_time, 4)
            err_type = (
                "PermissionDenied" if decision.decision == Decision.DENY else "PermissionApprovalRequired"
            )
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": f"Tool invocation blocked by policy: {decision.reason}", "type": err_type},
                permission_decision=decision,
                metadata={
                    "execution_time_seconds": elapsed,
                    "status": "permission_blocked",
                    "decision": decision.decision.value,
                    "requires_user_approval": decision.requires_user_approval,
                },
            )

        # Step 4: Atomic Approval Consumption (if approval token was used)
        if request.context and isinstance(request.context, dict):
            approval_id = request.context.get("approval_id")
            task_id = request.context.get("task_id", "")
            appr_mgr = self._approval_manager or getattr(self._permission_engine, "approval_manager", None)
            if approval_id and appr_mgr is not None:
                consumed, consume_reason = appr_mgr.consume_approval(
                    approval_id=str(approval_id),
                    task_id=str(task_id),
                    tool_name=request.tool_name,
                    capability=tool_definition.capability,
                    risk_level=tool_definition.risk_level,
                    arguments=request.arguments,
                )
                if not consumed:
                    elapsed = round(time.perf_counter() - start_time, 4)
                    return ExecutionResult(
                        success=False,
                        tool_name=request.tool_name,
                        request_id=request.request_id,
                        output=None,
                        error={"message": f"Approval consumption failed: {consume_reason}", "type": "ApprovalConsumptionError"},
                        permission_decision=decision,
                        metadata={"execution_time_seconds": elapsed, "status": "approval_consumption_failed"},
                    )

        # Step 5: Execute through Tool Registry abstraction ONLY
        try:
            tool_result = self._registry.invoke(request.tool_name, request.arguments)
        except ToolValidationError as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": "ToolValidationError"},
                permission_decision=decision,
                metadata={"execution_time_seconds": elapsed, "status": "validation_failed"},
            )
        except Exception as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": type(e).__name__},
                permission_decision=decision,
                metadata={"execution_time_seconds": elapsed, "status": "infrastructure_failed"},
            )

        # Step 5: Normalize and return ExecutionResult
        elapsed = round(time.perf_counter() - start_time, 4)
        merged_metadata = dict(tool_result.metadata)
        merged_metadata["execution_time_seconds"] = elapsed
        merged_metadata["status"] = "executed" if tool_result.success else "execution_failed"

        return ExecutionResult(
            success=tool_result.success,
            tool_name=request.tool_name,
            request_id=request.request_id,
            output=tool_result.output,
            error=tool_result.error,
            permission_decision=decision,
            metadata=merged_metadata,
        )

    async def _execute_async(self, request: ExecutionRequest) -> ExecutionResult:
        start_time = time.perf_counter()

        # Step 1: Tool Lookup from Registry
        try:
            tool = self._registry.get(request.tool_name)
        except ToolNotFoundError as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": "ToolNotFoundError"},
                permission_decision=None,
                metadata={"execution_time_seconds": elapsed, "status": "tool_not_found"},
            )

        tool_definition = tool.definition

        # Step 1.5: Hard Pre-Permission Check (independent of the Permission
        # Engine -- see ToolDefinition.pre_permission_check). Runs BEFORE any
        # PermissionEngine.evaluate() call, so a refusal here means no
        # Decision is ever produced and no approval is ever created for
        # this request -- nothing a forged or replayed approval could target.
        pre_check = tool_definition.pre_permission_check
        if pre_check is not None:
            try:
                hard_denied, hard_reason = pre_check(request.arguments or {})
            except Exception as e:
                hard_denied, hard_reason = True, f"pre_permission_check raised {type(e).__name__}: {e}"
            if hard_denied:
                elapsed = round(time.perf_counter() - start_time, 4)
                return ExecutionResult(
                    success=False,
                    tool_name=request.tool_name,
                    request_id=request.request_id,
                    output=None,
                    error={
                        "message": f"Action blocked by hard exclusion (checked before policy evaluation): {hard_reason}",
                        "type": "HardExclusionDenied",
                    },
                    permission_decision=None,
                    metadata={"execution_time_seconds": elapsed, "status": "hard_denied"},
                )

        # Step 2: Evaluate Permission
        decision = self._permission_engine.evaluate(
            tool_definition=tool_definition,
            arguments=request.arguments,
            context=request.context,
        )

        # Step 3: Enforce Permission Gate (NO ALLOW -> NO EXECUTE)
        if decision.decision != Decision.ALLOW:
            elapsed = round(time.perf_counter() - start_time, 4)
            err_type = (
                "PermissionDenied" if decision.decision == Decision.DENY else "PermissionApprovalRequired"
            )
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": f"Tool invocation blocked by policy: {decision.reason}", "type": err_type},
                permission_decision=decision,
                metadata={
                    "execution_time_seconds": elapsed,
                    "status": "permission_blocked",
                    "decision": decision.decision.value,
                    "requires_user_approval": decision.requires_user_approval,
                },
            )

        # Step 4: Atomic Approval Consumption (if approval token was used)
        if request.context and isinstance(request.context, dict):
            approval_id = request.context.get("approval_id")
            task_id = request.context.get("task_id", "")
            appr_mgr = self._approval_manager or getattr(self._permission_engine, "approval_manager", None)
            if approval_id and appr_mgr is not None:
                consumed, consume_reason = appr_mgr.consume_approval(
                    approval_id=str(approval_id),
                    task_id=str(task_id),
                    tool_name=request.tool_name,
                    capability=tool_definition.capability,
                    risk_level=tool_definition.risk_level,
                    arguments=request.arguments,
                )
                if not consumed:
                    elapsed = round(time.perf_counter() - start_time, 4)
                    return ExecutionResult(
                        success=False,
                        tool_name=request.tool_name,
                        request_id=request.request_id,
                        output=None,
                        error={"message": f"Approval consumption failed: {consume_reason}", "type": "ApprovalConsumptionError"},
                        permission_decision=decision,
                        metadata={"execution_time_seconds": elapsed, "status": "approval_consumption_failed"},
                    )

        # Step 5: Execute through Tool Registry abstraction ONLY
        try:
            tool_result = await self._registry.invoke_async(request.tool_name, request.arguments)
        except ToolValidationError as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": "ToolValidationError"},
                permission_decision=decision,
                metadata={"execution_time_seconds": elapsed, "status": "validation_failed"},
            )
        except Exception as e:
            elapsed = round(time.perf_counter() - start_time, 4)
            return ExecutionResult(
                success=False,
                tool_name=request.tool_name,
                request_id=request.request_id,
                output=None,
                error={"message": str(e), "type": type(e).__name__},
                permission_decision=decision,
                metadata={"execution_time_seconds": elapsed, "status": "infrastructure_failed"},
            )

        # Step 5: Normalize and return ExecutionResult
        elapsed = round(time.perf_counter() - start_time, 4)
        merged_metadata = dict(tool_result.metadata)
        merged_metadata["execution_time_seconds"] = elapsed
        merged_metadata["status"] = "executed" if tool_result.success else "execution_failed"

        return ExecutionResult(
            success=tool_result.success,
            tool_name=request.tool_name,
            request_id=request.request_id,
            output=tool_result.output,
            error=tool_result.error,
            permission_decision=decision,
            metadata=merged_metadata,
        )
