from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


MAX_EXPECTED_ARTICLES = 20
MAX_ARTICLE_NAME_LENGTH = 500


def clean_expected_articles(value: Any) -> Optional[List[str]]:
    """Expected articles trimmed, without blanks or repeats; none left becomes null."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise ValueError('"expected_articles" must be a list of article titles or ids')
    names = list(dict.fromkeys(name.strip() for name in value if name.strip()))
    if len(names) > MAX_EXPECTED_ARTICLES:
        raise ValueError(f'"expected_articles" can hold at most {MAX_EXPECTED_ARTICLES} articles')
    if any(len(name) > MAX_ARTICLE_NAME_LENGTH for name in names):
        raise ValueError(f'an expected article can be at most {MAX_ARTICLE_NAME_LENGTH} characters long')
    return names or None


ExpectedArticles = Annotated[Optional[List[str]], BeforeValidator(clean_expected_articles)]


class TestCaseBase(BaseModel):
    input_data: Dict[str, Any] = Field(
        ...,
        description=(
            "Input payload passed to the workflow engine as input_data."
        ),
    )
    expected_output: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Expected output (string/JSON) for evaluators.",
    )
    expected_articles: ExpectedArticles = Field(
        default=None,
        description=(
            "Articles the knowledge search should find on this turn, each by title or id; "
            "finding any of them counts."
        ),
    )
    tags: Optional[List[str]] = Field(
        default=None, description="Optional labels, e.g. ['refund', 'es-ES']."
    )
    weight: Optional[float] = Field(
        default=None,
        description="Optional weight used when aggregating metrics.",
    )
    source_conversation_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Conversation this case was imported from. Cases sharing a value "
            "replay as one memory thread; null cases are independent."
        ),
    )
    turn_index: Optional[int] = Field(
        default=None,
        description="Position of this turn within its source conversation.",
    )


class TestCaseCreate(TestCaseBase):
    suite_id: Optional[UUID] = None


class TestCaseUpdate(BaseModel):
    input_data: Optional[Dict[str, Any]] = None
    expected_output: Optional[Dict[str, Any]] = None
    expected_articles: ExpectedArticles = None
    tags: Optional[List[str]] = None
    weight: Optional[float] = None


class TestCaseInDB(TestCaseBase):
    id: UUID
    suite_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestCase(TestCaseInDB):
    pass


# Upper bound on one multi-import, so a runaway selection cannot fan out into an
# unbounded number of transcript reads inside a single request.
MAX_IMPORT_CONVERSATIONS = 100


class ImportCasesFromConversationRequest(BaseModel):
    conversation_id: UUID
    replace: bool = False


class ImportCasesFromConversationsRequest(BaseModel):
    conversation_ids: List[UUID] = Field(
        ...,
        min_length=1,
        max_length=MAX_IMPORT_CONVERSATIONS,
        description="Conversations to import. Repeats are collapsed.",
    )
    replace: bool = False


class ImportedConversationResult(BaseModel):
    conversation_id: UUID
    # imported (new to the dataset), replaced (its turns were refreshed), failed.
    status: str
    turns: int = 0
    # Why the conversation failed, in one client-safe sentence.
    detail: Optional[str] = None


class ImportCasesFromConversationsResult(BaseModel):
    # Every turn created by this import, across all conversations.
    cases: List[TestCase] = Field(default_factory=list)
    # One entry per requested conversation, in the order they were requested.
    results: List[ImportedConversationResult] = Field(default_factory=list)
    imported: int = 0
    replaced: int = 0
    failed: int = 0


class DatasetFileResult(BaseModel):
    filename: str
    # ok (readable), failed, or evaluation_bundle (belongs to the evaluation import).
    status: str
    # What the file adds, after skipping conversations seen before.
    conversations: int = 0
    turns: int = 0
    # Skipped because the dataset already holds them.
    duplicates: int = 0
    # Already in the dataset; the file sets their expected articles.
    articles_updated: int = 0
    # Skipped because a file earlier in this import, or this one, already has them.
    repeated: int = 0
    # Positions in `files` of the files holding the first copies.
    repeated_from: List[int] = Field(default_factory=list)
    # Why the file cannot be imported, in client-safe sentences.
    errors: List[str] = Field(default_factory=list)


class ImportCasesFromFilesResult(BaseModel):
    # One entry per uploaded file, in upload order.
    files: List[DatasetFileResult] = Field(default_factory=list)
    conversations: int = 0
    turns: int = 0
    duplicates: int = 0
    articles_updated: int = 0
    repeated: int = 0
    failed_files: int = 0
    # Set when the import cannot go ahead as a whole, e.g. it adds too many turns.
    error: Optional[str] = None


class WriteQuestionsRequest(BaseModel):
    """Which knowledge base to write test questions from, and the model that writes them"""
    knowledge_base_id: UUID
    llm_provider_id: UUID
    sample_size: Optional[int] = Field(
        default=None, ge=1, description="Use this many articles, picked at random; all of them when not set."
    )


class WriteQuestionsEstimate(BaseModel):
    """What a run would ask of the model"""
    articles: int
    writing_calls: int
    judging_calls_at_most: int


class WriteQuestionsStatus(BaseModel):
    """The run in progress on a dataset, else its last run's outcome"""
    status: str
    run_id: Optional[str] = None
    knowledge_base_id: Optional[str] = None
    articles_total: int = 0
    articles_done: int = 0
    articles_failed: int = 0
    messages_added: int = 0
    messages_dropped: int = 0
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    error: Optional[str] = None
    started: Optional[bool] = Field(
        default=None,
        description="On a start only: whether this request started the run; false when another run held the dataset.",
    )


# Upper bound on how many datasets one conversation can be added to at once.
MAX_CONVERSATION_SUITES = 50


class ConversationSuiteMembership(BaseModel):
    """One dataset, and what it already holds of a given conversation."""

    suite_id: UUID
    name: str
    description: Optional[str] = None
    # Turns of this conversation already in the dataset. 0 means not in it yet.
    turns: int = 0
    # When the conversation first joined this dataset, or null if it has not.
    added_at: Optional[datetime] = None


class AddConversationToSuitesRequest(BaseModel):
    suite_ids: List[UUID] = Field(
        ...,
        min_length=1,
        max_length=MAX_CONVERSATION_SUITES,
        description="Datasets to add the conversation to. Repeats are collapsed.",
    )


class ConversationSuiteImportResult(BaseModel):
    suite_id: UUID
    # imported (new to the dataset), replaced (its turns were refreshed), failed.
    status: str
    turns: int = 0
    # Why it failed, in one client-safe sentence.
    detail: Optional[str] = None


class AddConversationToSuitesResult(BaseModel):
    # One entry per requested dataset, in the order they were requested.
    results: List[ConversationSuiteImportResult] = Field(default_factory=list)
    imported: int = 0
    replaced: int = 0
    failed: int = 0


CATEGORY_MAX_LENGTH = 50


def tidy_category(value: Any, *, clearing: bool = False) -> Optional[str]:
    """A category with its spaces tidied; empty means none, or on an update, clear it."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("A category is text.")
    tidy = " ".join(value.split())
    if len(tidy) > CATEGORY_MAX_LENGTH:
        raise ValueError(f"A category is at most {CATEGORY_MAX_LENGTH} characters.")
    if not tidy:
        return "" if clearing else None
    return tidy


# A category wherever one comes in: spaces tidied and its length checked.
Category = Annotated[Optional[str], BeforeValidator(tidy_category)]
# On an update "" stays, which clears it.
ClearableCategory = Annotated[Optional[str], BeforeValidator(lambda value: tidy_category(value, clearing=True))]


class TestSuiteBase(BaseModel):
    name: str
    description: Optional[str] = None
    category: Category = Field(default=None, description="Its category, shared with evaluations.")
    workflow_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Optional default workflow used when a run does not specify "
            "workflow_id."
        ),
    )
    default_input_metadata: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Metadata merged into each test case input_data before execution."
        ),
    )


class TestSuiteCreate(TestSuiteBase):
    pass


class TestSuiteUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: ClearableCategory = Field(default=None, description='"" clears it.')
    workflow_id: Optional[UUID] = None
    default_input_metadata: Optional[Dict[str, Any]] = None


class TestSuiteInDB(TestSuiteBase):
    id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestSuite(TestSuiteInDB):
    pass


class TestResultMetrics(BaseModel):
    # technique_key -> {score, passed, comment}
    # A check that could not run has no score; it is neither a pass nor a fail.
    score: float | bool | None = None
    passed: bool
    error: bool = False
    not_evaluated: bool = False
    comment: Optional[str] = None
    # Human-readable expected vs observed values, shown on the result card for the
    # methods that genuinely have them (e.g. route/action). None when not applicable.
    expected: Optional[str] = None
    actual: Optional[str] = None
    # Pass threshold for scored methods (NLI, Provenance, LLM Judge), shown by the score.
    threshold: Optional[float] = None
    # Per-rule breakdown for tool_used (and future multi-rule techniques).
    details: Optional[List[Dict[str, Any]]] = None


class TestResultBase(BaseModel):
    run_id: UUID
    case_id: UUID
    actual_output: Optional[Dict[str, Any]] = None
    execution_trace: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Optional full workflow execution / agent logs payload stored for "
            "debugging and traceability."
        ),
    )
    metrics: Optional[Dict[str, TestResultMetrics]] = None
    error: Optional[str] = None
    status: Optional[str] = Field(
        default=None,
        description=(
            "scored | execution_failed | scoring_failed | skipped. Null for "
            "results recorded before statuses were introduced."
        ),
    )


class TestResultInDB(TestResultBase):
    id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestResult(TestResultInDB):
    pass


class TestToolRuleResult(BaseModel):
    """One rule outcome for a scope unit (turn or conversation), for any
    rule-based technique: tool_used, route_taken or action_taken."""

    id: UUID
    run_id: UUID
    technique: str = Field(default="tool_used", description="tool_used | route_taken | action_taken")
    rule_id: str
    scope: str
    case_id: Optional[UUID] = None
    source_conversation_id: Optional[UUID] = None
    status: str = Field(description="passed | failed | not_evaluated")
    score: Optional[float] = None
    details: Optional[Dict[str, Any]] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestRunBase(BaseModel):
    suite_id: UUID
    workflow_id: UUID
    status: str = Field(
        default="queued",
        description="queued | running | completed | failed",
    )
    techniques: List[str] = Field(
        default_factory=list,
        description="Identifiers of selected evaluation techniques.",
    )
    summary_metrics: Optional[Dict[str, Any]] = None
    progress: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "conversations_done, conversations_total, turns_done and turns_total, "
            "updated after each turn. Null until the run starts."
        ),
    )


class TestRunCreate(BaseModel):
    techniques: List[str]
    technique_configs: Optional[Dict[str, Dict[str, Any]]] = Field(
        default=None,
        description=(
            "Optional per-technique configuration map. "
            "Example: {'nli_eval': {'min_entail_score': 0.6}}"
        ),
    )
    workflow_id: Optional[UUID] = Field(
        default=None,
        description="Optional workflow override for this run. "
        "If not provided, the suite's workflow_id will be used.",
    )
    input_metadata: Optional[Dict[str, Any]] = Field(
        default=None,
        description=(
            "Optional extra input metadata merged into each test case "
            "input_data at execution time."
        ),
    )


class TestRunInDB(TestRunBase):
    id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestRun(TestRunInDB):
    # Display metadata of the workflow version the run executed; populated on
    # read paths, None on the create response.
    workflow_name: Optional[str] = None
    workflow_version: Optional[str] = None


class ConversationCounts(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    not_evaluated: int = 0


class RunTurnResult(BaseModel):
    """One turn of a run: what the customer said, what was expected, what the agent replied, and how it was graded."""

    case_id: UUID
    number: int = Field(description="Position in its conversation, from 1.")
    message: str = ""
    expected: Optional[str] = None
    reply: Optional[str] = None
    verdict: str = Field(description="passed | failed | not_evaluated")
    reason: Optional[str] = Field(default=None, description="Why the turn crashed or was not evaluated.")
    status: Optional[str] = Field(default=None, description="The stored result's status; None when there is none.")
    metrics: Dict[str, TestResultMetrics] = Field(default_factory=dict)
    rules: List[TestToolRuleResult] = Field(default_factory=list)
    has_trace: bool = False
    in_dataset: bool = Field(default=True, description="False when the turn was removed from the dataset after the run.")


class RunConversationResult(BaseModel):
    key: str
    verdict: str = Field(description="passed | failed | not_evaluated")
    turns: List[RunTurnResult]
    rules: List[TestToolRuleResult] = Field(default_factory=list, description="Checks on the whole conversation.")


class RunConversations(BaseModel):
    """A run's results by conversation, in the order the run played them."""

    run_id: UUID
    counts: ConversationCounts
    conversations: List[RunConversationResult]
    other_rules: List[TestToolRuleResult] = Field(
        default_factory=list, description="Checks whose conversation is not in this run."
    )
    rules_pending: bool = Field(
        default=False,
        description="The run has checks or rules that are graded when it ends, and it has not ended well yet.",
    )


class RunTurnTrace(BaseModel):
    execution_trace: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# TestEvaluation
# ---------------------------------------------------------------------------

class BatchRunsRequest(BaseModel):
    ids: List[str] = Field(
        ...,
        description="List of test run UUIDs to fetch.",
    )


class EvaluationRunRequest(BaseModel):
    """Options for starting a single evaluation run."""

    target_workflow_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Run against this workflow version instead of the evaluation's own. "
            "Must be a version of the same workflow (same agent)."
        ),
    )


class RunWorkflowEvaluationsRequest(BaseModel):
    """Options for the workflow-wide Run all."""

    target_workflow_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Run every evaluation against this workflow version instead of its "
            "own. Must be a version of the same workflow (same agent)."
        ),
    )
    category: Optional[str] = Field(
        default=None, description="Only the evaluations in this category, whatever its case."
    )
    uncategorized: bool = Field(default=False, description="Only the evaluations without a category.")

    @field_validator("category", mode="before")
    @classmethod
    def _tidy_category(cls, value: Any) -> Optional[str]:
        tidy = tidy_category(value)
        # Blank text would widen Run all to every evaluation, which leaving it out already asks for.
        if value is not None and tidy is None:
            raise ValueError("A category can't be blank. Leave it out to run every evaluation.")
        return tidy

    @model_validator(mode="after")
    def _one_filter(self) -> "RunWorkflowEvaluationsRequest":
        if self.category and self.uncategorized:
            raise ValueError("Ask for a category or for no category, not both.")
        return self


class StartedEvaluationRun(BaseModel):
    """Outcome of starting one evaluation in a batch/workflow run.

    ``run_id``/``suite_id`` are unset and ``error`` is populated when the
    evaluation could not be queued (``status == "failed_to_start"``).
    """

    evaluation_id: UUID
    run_id: Optional[UUID] = None
    suite_id: Optional[UUID] = None
    status: str
    error: Optional[str] = None


class TestEvaluationBase(BaseModel):
    name: str
    description: Optional[str] = None
    category: Category = Field(default=None, description="Its category, shared with datasets.")
    suite_id: UUID
    workflow_id: Optional[UUID] = None
    techniques: List[str] = Field(default_factory=list)
    technique_configs: Optional[Dict[str, Any]] = None
    input_metadata: Optional[Dict[str, Any]] = None


class TestEvaluationCreate(TestEvaluationBase):
    pass


class TestEvaluationUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    category: ClearableCategory = Field(default=None, description='"" clears it.')
    suite_id: Optional[UUID] = None
    workflow_id: Optional[UUID] = None
    techniques: Optional[List[str]] = None
    technique_configs: Optional[Dict[str, Any]] = None
    input_metadata: Optional[Dict[str, Any]] = None


class TestEvaluationInDB(TestEvaluationBase):
    id: UUID
    run_ids: List[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class TestEvaluation(TestEvaluationInDB):
    pass


class ChecksPreviewRequest(BaseModel):
    """Evaluations whose older methods to read as checks."""

    evaluation_ids: List[UUID] = Field(default_factory=list, max_length=200)


class ChecksPreviewResult(BaseModel):
    """Those with older methods, as checks; nothing is saved."""

    evaluations: List[TestEvaluation] = Field(default_factory=list)


class EvaluationToolInfo(BaseModel):
    """A tool an agent can call, from the workflow graph. ``id`` matches tool events."""

    id: str
    name: str
    label: str
    type: str


class EvaluationAgentInfo(BaseModel):
    id: str
    label: str
    type: str
    workflow_path: List[str] = Field(default_factory=list)
    tools: List[EvaluationToolInfo] = Field(default_factory=list)


class EvaluationRouterBranch(BaseModel):
    """One selectable branch of a router node, with the node it routes to."""

    value: str
    destination: Optional[str] = None
    # Display name of the branch when the value is opaque (a Switch case id).
    label: Optional[str] = None


class EvaluationRouterInfo(BaseModel):
    id: str
    label: str
    type: Optional[str] = None
    workflow_path: List[str] = Field(default_factory=list)
    branches: List[EvaluationRouterBranch] = Field(default_factory=list)


class EvaluationActionNodeInfo(BaseModel):
    id: str
    label: str
    type: str
    workflow_path: List[str] = Field(default_factory=list)


class EvaluationStateKeyInfo(BaseModel):
    """A value the workflow remembers: a stateful Chat Input field or a key Set State writes."""

    key: str
    source: str
    node_label: str
    workflow_path: List[str] = Field(default_factory=list)


class EvaluationToolCatalog(BaseModel):
    """Agents/tools, routers and executable nodes for a workflow (incl. nested), for the UI."""

    workflow_id: UUID
    agents: List[EvaluationAgentInfo] = Field(default_factory=list)
    routers: List[EvaluationRouterInfo] = Field(default_factory=list)
    action_nodes: List[EvaluationActionNodeInfo] = Field(default_factory=list)
    state_keys: List[EvaluationStateKeyInfo] = Field(default_factory=list)


class WorkflowEvaluationSummary(BaseModel):
    """One overview row: a workflow (or the unassigned bucket) and its eval count.

    ``health`` is the mean accuracy across the workflow's evaluations whose latest
    run has finished, counting failed runs as 0; ``None`` when none have finished.
    ``finished_count`` is how many evaluations contributed to ``health``.
    ``any_running`` is true when any evaluation's latest run is queued or running.
    """

    workflow_id: Optional[UUID] = None
    eval_count: int
    health: Optional[float] = None
    finished_count: int = 0
    any_running: bool = False


class PaginatedEvaluations(BaseModel):
    """One page of a workflow's evaluations.

    ``total`` is the count for the current search; ``total_unfiltered`` is the
    workflow's full evaluation count (ignoring search), so the header can show
    "N of M". ``any_running`` reflects the whole workflow (across all pages), not
    just this page, so the client can block a duplicate "Run all".
    """

    items: List[TestEvaluationInDB] = Field(default_factory=list)
    total: int
    total_unfiltered: int
    page: int
    page_size: int
    any_running: bool = False
