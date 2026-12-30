from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


CONTRACT_VERSION = "careerloop-ui-mvp-2026-12-30"


@dataclass(frozen=True)
class WorkItem:
    title: str
    subtitle: str
    meta: str
    url: str
    status: str = ""
    status_tone: str = "neutral"


@dataclass(frozen=True)
class NextStep:
    eyebrow: str
    title: str
    description: str
    label: str
    url: str
    secondary_label: str = ""
    secondary_url: str = ""


@dataclass(frozen=True)
class Metric:
    value: str
    label: str
    note: str = ""


@dataclass(frozen=True)
class WorkspaceSummary:
    mode: str
    account_name: str
    headline: str
    next_step: NextStep
    metrics: list[Metric] = field(default_factory=list)
    resumes: list[WorkItem] = field(default_factory=list)
    jobs: list[WorkItem] = field(default_factory=list)
    facts: list[WorkItem] = field(default_factory=list)
    modules: list[dict[str, Any]] = field(default_factory=list)
    boundary_note: str = ""


@dataclass(frozen=True)
class ConsentView:
    id: str
    receiver: str
    purpose: str
    scope: str
    status: str
    status_tone: str
    granted_at: str
    manage_url: str = ""
    action_label: str = ""


@dataclass(frozen=True)
class AccountView:
    mode: str
    account_name: str
    headline: str
    email: str
    joined_at: str
    metrics: list[Metric] = field(default_factory=list)
    consent_items: list[ConsentView] = field(default_factory=list)
    model_configured: bool = False
    model_note: str = ""
    deletion_note: str = ""
    settings_url: str = ""
    demo_account: bool = False


@runtime_checkable
class WorkspaceProvider(Protocol):
    def summary(self) -> WorkspaceSummary: ...

    def account(self) -> AccountView: ...
