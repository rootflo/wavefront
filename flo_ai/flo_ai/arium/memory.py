import copy
from abc import ABC, abstractmethod
from typing import TypeVar, Generic, List, Dict, Optional, Any
from dataclasses import dataclass, field
from enum import Enum

from flo_ai.models import BaseMessage

# Define the generic type variable
T = TypeVar('T')


class StepStatus(Enum):
    """Status of a plan step"""

    PENDING = 'pending'
    IN_PROGRESS = 'in_progress'
    COMPLETED = 'completed'
    FAILED = 'failed'
    SKIPPED = 'skipped'


class MessageMemoryItem:
    def __init__(
        self,
        node: str,
        result: BaseMessage,
        occurrence: int = 0,
        retag: bool = True,
    ):
        """
        Args:
            node: Name of the node this result belongs to.
            result: The message itself.
            occurrence: Set by MessageMemory.add; how many times `node` has run.
            retag: Whether to overwrite an existing provenance tag on `result`.
                Pass False when the message is being *received* rather than
                produced — see below.
        """
        self.node: str = node
        self.occurrence: int = occurrence
        self.result: BaseMessage = self._tag(result, node, retag)

    @staticmethod
    def _tag(result: BaseMessage, node: str, retag: bool) -> BaseMessage:
        """Record the producing node on the message, returning what to store.

        The tag goes on the message itself, not just on this container, so that
        provenance survives being unwrapped from it. Arium hands nodes
        `[item.result for item in memory_items]`, and _flatten_results strips this
        wrapper whenever a sub-workflow or ForEach returns — a tag held only here
        would be lost in both cases. Downstream readers (e.g. the wavefront
        function-node adapter) use it to tell apart the outputs of several nodes
        selected by one input_filter.

        A message object is shared: passing a node's result into a sub-workflow
        puts the SAME BaseMessage into that sub-workflow's memory, and `run`
        hands its results back to the caller, who may feed them into another
        workflow. So reassigning a producer is done on a copy — the original
        keeps the tag whoever else holds it is relying on, and only this memory
        sees the new one. `retag=False` declines the reassignment altogether,
        marking an item that is merely receiving a message someone else made.
        """
        if not hasattr(result, 'metadata'):
            return result

        metadata = result.metadata or {}
        existing = metadata.get('node')

        if existing is None:
            # No producer to displace, so stamping in place loses nothing.
            result.metadata = {**metadata, 'node': node}
            return result

        if not retag or existing == node:
            return result

        tagged = copy.copy(result)
        tagged.metadata = {**metadata, 'node': node}
        # Still the same message to a revisited agent that holds the original.
        tagged._retagged_from = result._retagged_from or result
        return tagged

    def to_dict(self) -> Dict[str, Any]:
        return {
            'node': self.node,
            'occurrence': self.occurrence,
            'result': self.result,
        }


@dataclass
class PlanStep:
    """Represents a single step in an execution plan"""

    id: str
    description: str
    agent: str  # Which agent should execute this step
    dependencies: List[str] = field(default_factory=list)  # Step IDs this depends on
    status: StepStatus = StepStatus.PENDING
    result: Optional[str] = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionPlan:
    """Represents a complete execution plan"""

    id: str
    title: str
    description: str
    steps: List[PlanStep] = field(default_factory=list)
    created_by: str = 'planner'
    status: str = 'active'  # active, completed, failed, paused
    metadata: Dict[str, Any] = field(default_factory=dict)

    def get_next_steps(self) -> List[PlanStep]:
        """Get steps that are ready to execute (pending with no pending dependencies)"""
        next_steps = []
        for step in self.steps:
            if step.status == StepStatus.PENDING:
                # Check if all dependencies are completed
                if all(
                    (dep_step := self.get_step(dep_id)) is not None
                    and dep_step.status == StepStatus.COMPLETED
                    for dep_id in step.dependencies
                ):
                    next_steps.append(step)
        return next_steps

    def get_step(self, step_id: str) -> Optional[PlanStep]:
        """Get a step by ID"""
        for step in self.steps:
            if step.id == step_id:
                return step
        return None

    def mark_step_completed(self, step_id: str, result: str):
        """Mark a step as completed"""
        step = self.get_step(step_id)
        if step:
            step.status = StepStatus.COMPLETED
            step.result = result

    def mark_step_failed(self, step_id: str, error: str):
        """Mark a step as failed"""
        step = self.get_step(step_id)
        if step:
            step.status = StepStatus.FAILED
            step.error = error

    def is_completed(self) -> bool:
        """Check if all steps are completed"""
        return all(step.status == StepStatus.COMPLETED for step in self.steps)

    def has_failed_steps(self) -> bool:
        """Check if any steps have failed"""
        return any(step.status == StepStatus.FAILED for step in self.steps)


class BaseMemory(ABC, Generic[T]):
    @abstractmethod
    def add(self, message: T) -> None:
        pass

    @abstractmethod
    def get(self, include_nodes: Optional[List[str]] = None) -> List[T]:
        pass

    # Plan management methods (optional - only implemented by memory classes that support plans)
    def add_plan(self, plan: ExecutionPlan):
        """Add an execution plan (override in subclasses that support plans)"""
        raise NotImplementedError('This memory type does not support plans')

    def get_current_plan(self) -> Optional[ExecutionPlan]:
        """Get the current active plan (override in subclasses that support plans)"""
        return None

    def update_plan(self, plan: ExecutionPlan):
        """Update an existing plan (override in subclasses that support plans)"""
        raise NotImplementedError('This memory type does not support plans')

    def get_plan(self, plan_id: str) -> Optional[ExecutionPlan]:
        """Get a plan by ID (override in subclasses that support plans)"""
        return None

    def forget_everything(self) -> None:
        """Empty the memory in place; Arium calls this after every run."""
        raise NotImplementedError(
            f'{type(self).__name__} does not implement forget_everything'
        )


class MessageMemory:
    def __init__(self):
        self.messages: List[MessageMemoryItem] = []
        self._node_occurrences: Dict[str, int] = {}

    def _next_occurrence(self, node: str) -> int:
        current = self._node_occurrences.get(node, 0) + 1
        self._node_occurrences[node] = current
        return current

    def add(self, message: MessageMemoryItem) -> None:
        # Update occurrence count for the node
        occurrence = self._next_occurrence(message.node)
        message.occurrence = occurrence
        self.messages.append(message)

    def get(self, include_nodes: Optional[List[str]] = None) -> List[MessageMemoryItem]:
        if not include_nodes:
            return self.messages
        include = set[str](include_nodes)
        return [m for m in self.messages if m.node in include]

    def forget_everything(self) -> None:
        # Rebound, not cleared: a finished run returns the old list.
        self.messages = []
        self._node_occurrences = {}


class PlanAwareMemory(BaseMemory[Dict[str, Any]]):
    """Enhanced memory that supports both messages and execution plans"""

    def __init__(self):
        self.messages: List[Dict[str, Any]] = []
        self.plans: Dict[str, ExecutionPlan] = {}
        self.current_plan_id: Optional[str] = None
        self._node_occurrences: Dict[str, int] = {}

    def add(self, message: Dict[str, Any]) -> None:
        self.messages.append(message)

    def get(self, include_nodes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """Get all messages"""
        if not include_nodes:
            return self.messages
        include = set(include_nodes)
        return [
            m for m in self.messages if isinstance(m, dict) and m.get('node') in include
        ]

    def forget_everything(self) -> None:
        # Rebound, not cleared: a finished run returns the old list.
        self.messages = []
        self.plans = {}
        self.current_plan_id = None
        self._node_occurrences = {}

    # Plan management methods
    def add_plan(self, plan: ExecutionPlan):
        """Add an execution plan and set it as current"""
        self.plans[plan.id] = plan
        self.current_plan_id = plan.id

    def get_current_plan(self) -> Optional[ExecutionPlan]:
        """Get the current active plan"""
        if self.current_plan_id and self.current_plan_id in self.plans:
            return self.plans[self.current_plan_id]
        return None

    def update_plan(self, plan: ExecutionPlan):
        """Update an existing plan"""
        if plan.id in self.plans:
            self.plans[plan.id] = plan
        else:
            raise ValueError(f'Plan {plan.id} not found in memory')

    def get_plan(self, plan_id: str) -> Optional[ExecutionPlan]:
        """Get a plan by ID"""
        return self.plans.get(plan_id)

    def set_current_plan(self, plan_id: str):
        """Set the current active plan"""
        if plan_id in self.plans:
            self.current_plan_id = plan_id
        else:
            raise ValueError(f'Plan {plan_id} not found in memory')

    def get_all_plans(self) -> List[ExecutionPlan]:
        """Get all plans"""
        return list(self.plans.values())

    def remove_plan(self, plan_id: str):
        """Remove a plan from memory"""
        if plan_id in self.plans:
            del self.plans[plan_id]
            if self.current_plan_id == plan_id:
                self.current_plan_id = None
