"""Structured Pydantic schemas for LangGraph agent outputs."""

from typing import List, Literal

from pydantic import BaseModel, Field


class DebtIssue(BaseModel):
    """Single diagnosed architectural or code-quality issue."""

    severity: Literal["critical", "high", "medium", "low"] = "medium"
    category: str = Field(
        description="Category such as complexity, documentation, security, modularity, error_handling"
    )
    file_path: str = Field(description="Relative path to the affected file")
    line_number: int = Field(default=1, ge=1)
    title: str = Field(description="Concise issue headline")
    description: str = Field(description="Technical explanation of the defect or debt")
    recommendation: str = Field(description="Actionable remediation guidance")


class AnalystOutput(BaseModel):
    """Structured technical debt audit produced by the Analyst Agent."""

    health_score: int = Field(ge=0, le=100, description="Overall codebase health score (0-100)")
    target_file_path: str = Field(
        description="Most critical relative file path selected for autonomous refactoring"
    )
    summary_markdown: str = Field(
        description="Executive architectural audit formatted in clean Markdown"
    )
    issues: List[DebtIssue] = Field(default_factory=list)
    refactoring_plan: List[str] = Field(
        default_factory=list,
        description="Ordered engineering steps the Developer Agent should execute",
    )


class DeveloperOutput(BaseModel):
    """Structured refactored source output produced by the Developer Agent."""

    target_file_path: str
    output_filename: str
    refactored_code: str
    change_summary: str


class ReviewerOutput(BaseModel):
    """Verification verdict produced by the Reviewer Agent."""

    approved: bool
    review_score: int = Field(ge=0, le=100)
    feedback: str
    blocking_issues: List[str] = Field(default_factory=list)
