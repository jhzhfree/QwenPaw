import { clearAuthToken, getApiToken, getApiUrl } from "../config";
import { responseErrorMessage } from "../error";
import { ApiError } from "../request";
import { addRouterBasename } from "../../utils/navigationMode";

export interface HubUser {
  user_id: string;
  username: string;
  auth_source?: "local" | "ad";
  role: "admin" | "user";
  disabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface HubOARequest {
  request_key: string;
  order_id: string;
  action: "COMPLETE" | "RETURN";
  expected_version: number;
  created_at: string;
  retry_of?: string;
  successor_key?: string;
}

export interface HubKnowledgeBase {
  id: string;
  name: string;
  description: string;
}

export type HubProjectResources = Record<"knowledge" | "jira" | "gitlab" | "oa", string[]>;

export interface HubEnterpriseProject {
  id: string;
  name: string;
  resources: HubProjectResources;
}

export interface HubProjectUpdate {
  name: string;
  resources: HubProjectResources;
  member_ids: string[];
  active: boolean;
  revision: number;
}

export type HubAdminProject = HubEnterpriseProject &
  HubProjectUpdate & { connection_matches: boolean; updated_at: string };

export interface HubProjectSession {
  id: string;
  title: string;
  agent_id: string;
  created_at: string;
  skill?: HubProjectSkillRef;
}

export const projectSkillOperations = [
  "knowledge", "jira", "jira/projects", "jira/search", "oa", "gitlab/project",
  "gitlab/merge-requests", "gitlab/merge-request", "gitlab/pipelines",
] as const;

export type HubSkillOperation = (typeof projectSkillOperations)[number];

export interface HubProjectSkillChoice {
  id: string;
  version: number;
}

export type HubProjectSkillRef = HubProjectSkillChoice & { name: string };
export type HubProjectSkill = HubProjectSkillRef & {
  description: string;
  operations: HubSkillOperation[];
};

export interface HubSkillDefinition {
  name: string;
  description: string;
  instructions: string;
  operations: HubSkillOperation[];
}

export interface HubSkillCatalogItem {
  id: string;
  name: string;
  revision: number;
  updated_at: string;
}

export interface HubSkillVersion {
  name: string;
  version: number;
  published_at: string;
  withdrawn_at: string | null;
}

export interface HubSkillVersions {
  items: HubSkillVersion[];
  next_before: number | null;
}

export interface HubSkillDetail {
  id: string;
  revision: number;
  draft: HubSkillDefinition;
  versions: HubSkillVersions;
  grants: { project_id: string; project_name: string; version: number | null }[];
}

export type HubSkillGrant =
  | { mode: "fixed"; version: number }
  | { mode: "latest" | "disabled" };

export interface HubProjectReceipt {
  query_id: string;
  status: number;
  duration_ms: number;
  created_at: string;
}

export interface HubProjectNote {
  text: string;
  revision: number;
}

export interface HubProjectHistoryItem {
  id: string;
  created_at: string;
  expires_at: string;
}

export interface HubProjectHistoryAnswer {
  question: string;
  answer: string;
}

export interface HubProjectBinding {
  projectId: string;
  sessionId: string;
}

export type DeliveryRole = "leader" | "product" | "engineering" | "qa";
export type DeliverySpecialistRole = Exclude<DeliveryRole, "leader">;
export type DeliveryKind = "delivery" | "quality" | "product" | "coordination";
export type DeliveryAction = "assign" | "start" | "block" | "complete" | "rework" | "reopen_approval";
export type DeliveryMessageKind = "discussion" | "question" | "feedback" | "reply";
export type DeliveryEvidenceField = "reference" | "commit" | "sha256" | "target";

export interface DeliveryMember {
  user_id: string;
  username: string;
  roles: DeliveryRole[];
}

export interface DeliveryTeam {
  revision: number;
  members: DeliveryMember[];
}

export interface DeliveryBoardPage {
  items: DeliveryWorkItem[];
  more: boolean;
  user_id: string;
  roles: DeliveryRole[];
  allowed_kinds: DeliveryKind[];
}

export interface DeliveryWorkItem {
  work_id: string;
  kind: DeliveryKind;
  title: string;
  updated_at: string;
  total_steps: number;
  done_steps: number;
  blocked_steps: number;
  unread_mentions?: number;
}

export interface DeliveryInput {
  kind: DeliveryKind;
  title: string;
  brief: string;
  repository?: string;
  target?: string;
  request_id: string;
}

export interface DeliveryEvidence {
  summary: string;
  reference?: string;
  commit?: string;
  sha256?: string;
  target?: string;
  release?: DeliveryRelease;
  gitlab?: {
    run_id: string;
    asset_id: string;
    approval_id: string;
    branch: string;
    pipeline_id: string | null;
    verified_at: string;
  };
}

export interface DeliveryRelease {
  repository: string;
  target: string;
  commit: string | null;
  sha256: string | null;
  package_reference: string | null;
  backup_reference: string | null;
  test_report: string | null;
  test_environment: string | null;
  executor_id: string | null;
  unit_tests_reference?: string;
  test_deployment_reference?: string;
}

export interface DeliveryStage {
  key: string;
  role: DeliveryRole;
  state: "waiting" | "active" | "blocked" | "done";
  requires: string[];
  assignee_id: string | null;
  completed_by: string | null;
  result: DeliveryEvidence | null;
  ready: boolean;
  actions: DeliveryAction[];
  evidence_fields: DeliveryEvidenceField[];
  gitlab_evidence_mode?: DeliveryTestMode | null;
}

export interface DeliverySubtask {
  subtask_id: string;
  role: DeliverySpecialistRole;
  assignee_id: string | null;
  source_revision: number;
  depends_on: string | null;
  state: "queued" | "running" | "blocked" | "delivered";
  reason: string | null;
  updated_at: string;
}

export type DeliveryTestMode = "change" | "verify";
export interface DeliveryTestRunInput {
  request_id: string;
  mode: DeliveryTestMode;
  asset_id: string;
  instruction: string;
  file_path?: string;
  first_line?: number;
  source_run?: string;
}

export interface DeliveryTestRun {
  run_id: string;
  subtask_id: string;
  mode: DeliveryTestMode;
  asset_id: string;
  source_run: string | null;
  file_path: string | null;
  first_line: number | null;
  state: "preparing" | "submit" | "approval" | "pipeline" | "succeeded" | "failed" | "blocked";
  approval_id: string | null;
  approval_gateway?: "eac";
  prior_approval_id?: string;
  observe_only?: boolean;
  can_migrate?: boolean;
  can_reconcile?: boolean;
  legacy_archive?: {
    captured_at: string;
    approval_id: string | null;
    approval_state: string;
    receipt: { branch: string; commit: string; pipeline_id?: string } | null;
    outcome: ArchiveOutcome | null;
    reviewed_at: string | null;
  };
  reason: string | null;
  updated_at: string;
  evidence: {
    approval_state?: string;
    branch?: string;
    commit?: string;
    pipeline_id?: string;
    monitor_gateway?: "legacy" | "eac";
    manual_outcome?: ArchiveOutcome;
    unit_state?: string;
    deploy_state?: string;
    environment?: string;
    artifacts?: { name: string; job_id: string; url?: string }[];
  };
}

export interface DeliveryEvent {
  revision: number;
  kind: "created" | "file" | "bot" | "bot_reminder" | "subtask" | "test_run" | DeliveryMessageKind | DeliveryAction;
  actor_id: string;
  actor_name: string;
  stage_key: string | null;
  reply_to: number | null;
  text: string | null;
  detail: {
    assignee_id?: string | null;
    reset?: string[];
    reference?: string;
    gitlab?: DeliveryEvidence["gitlab"];
    mentions?: Pick<DeliveryMember, "user_id" | "username">[];
    mentions_bot?: boolean;
    agents?: DeliverySpecialistRole[];
    delegated?: boolean;
    subtask?: DeliverySubtask;
    test_run?: DeliveryTestRun;
    subtask_counts?: Partial<Record<DeliverySubtask["state"], number>>;
    deliverable?: string | null;
    command?: "status" | "blocked" | "report" | "report_full" | "help";
    done?: number;
    total?: number;
    blocked?: string[];
  };
  attachment?: { name: string; size: number };
  created_at: string;
}

export interface DeliveryEvents {
  items: DeliveryEvent[];
  next_before: number | null;
  more_after?: boolean;
}

export interface DeliveryDetail {
  work_id: string;
  kind: DeliveryKind;
  title: string;
  brief: string;
  repository: string | null;
  target: string | null;
  revision: number;
  stages: DeliveryStage[];
  team: DeliveryMember[];
  release: DeliveryRelease | null;
  approval_needs_review: boolean;
}

export interface HubKnowledgePreset {
  preset_id: string;
  name: string;
  bases: string[];
  top_k: number;
  is_default: boolean;
}

export interface HubKnowledgePresetScope {
  mode: "selected" | "automatic";
  available: HubKnowledgeBase[];
  unavailable_count: number;
  catalog_count: number;
}

export interface HubKnowledgePlan {
  selected: HubKnowledgeBase[];
  omitted: number;
  mode: "automatic" | "selected" | "fixed";
}

export interface HubKnowledgeExcerpt {
  content: string;
  truncated: boolean;
  title?: string;
  source_name?: string;
  page_no?: number;
  evidence_code?: string;
}

export interface HubKnowledgeExcerpts extends HubKnowledgePlan {
  query_id?: string;
  results: { base: HubKnowledgeBase; chunks: HubKnowledgeExcerpt[] }[];
  unavailable: string[];
  failures?: {
    base_id: string;
    status: number;
    reason: "access_denied" | "rate_limited" | "unavailable";
  }[];
}

export type HubJiraWindow = 7 | 30 | 90;

export interface HubJiraIssue {
  issue_key: string;
  summary: string;
  status: string;
  issue_type: string;
}

export interface HubJiraBookmark {
  issue_key: string;
  created_at: string;
  query_granted: boolean | null;
}

export type HubJiraBookmarkState = "readable" | "unavailable" | "unconfirmed";

export interface HubJiraPage {
  asset_id: string;
  start_at: number;
  issues: HubJiraIssue[];
  has_more: boolean;
}

export type HubOARequestState =
  | "PENDING"
  | "APPROVED"
  | "REJECTED"
  | "EXECUTING"
  | "SUCCEEDED"
  | "UNKNOWN"
  | "RECONCILED"
  | "EXPIRED"
  | "STALE"
  | "WITHDRAWN"
  | "CANCELLED"
  | "FAILED"
  | "UNAVAILABLE"
  | "CHECK_FAILED";

export type HubOARequestStatus = {
  state: HubOARequestState;
  expires_at?: string;
};

export type HubOAFollowUpBucket =
  | "ready"
  | "waiting"
  | "attention"
  | "finished"
  | "unconfirmed";

export interface HubOAFollowUp {
  items: (HubOARequestStatus & {
    request_key: string;
    order_id?: string;
    bucket: HubOAFollowUpBucket;
    reason?: "stale_receipt" | "not_applied";
    deadline?: "overdue" | "within_24h" | "later" | "unknown";
  })[];
  counts: Record<HubOAFollowUpBucket, number>;
  observed_at: string;
  next_cursor: string | null;
}

export type HubOATimelineEvent = {
  event:
    | "SUBMITTED"
    | "APPROVED"
    | "REJECTED"
    | "EXECUTION_STARTED"
    | "RECEIPT_RECORDED"
    | "OUTCOME_UNKNOWN"
    | "RECONCILIATION_REQUESTED"
    | "RECONCILED_APPLIED"
    | "RECONCILED_NOT_APPLIED"
    | "WITHDRAWN";
  at: string;
};

export interface HubRuntime {
  runtime_id: string;
  tenant_id: string;
  owner_user_id: string;
  owner_username: string | null;
  owner_role: HubUser["role"] | null;
  provisioner: string;
  host: string;
  port: number;
  state: "created" | "starting" | "running" | "stopped" | "failed";
  desired_state: "created" | "running" | "stopped";
  start_policy: "owner_allowed" | "admin_only";
  endpoint: string;
  security_level: string;
  metadata?: {
    docker?: {
      image: string;
      pull_policy: "always" | "if_not_present" | "never";
      image_id?: string;
      image_digests?: string[];
      container_id?: string;
      boundary_mode?: "token" | "loopback_only";
    };
    [key: string]: unknown;
  };
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface HubCredential {
  scope: string;
  name: string;
  created_at: string;
  updated_at: string;
}

export interface HubPage<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
  pages: number;
}

export interface HubListParams {
  page?: number;
  pageSize?: number;
  query?: string;
}

export interface HubRuntimeListParams extends HubListParams {
  state?: HubRuntime["state"];
  provisioner?: string;
  owner?: string;
  owner_id?: string;
}

export interface HubUserListParams extends HubListParams {
  role?: HubUser["role"];
  disabled?: boolean;
}

export interface HubCredentialListParams extends HubListParams {
  scope?: string;
}

export interface HubAuditEvent {
  event_id: string;
  actor_user_id: string;
  actor_username: string;
  action: string;
  resource_type: string;
  resource_id: string;
  outcome: string;
  detail: Record<string, unknown>;
  created_at: string;
}

export type HubEnterpriseService =
  | "directory"
  | "knowledge"
  | "jira"
  | "oa"
  | "gitlab";

export type HubEmployeeEnterpriseService = Exclude<
  HubEnterpriseService,
  "directory"
>;

export type HubOAGateway = "legacy" | "eac";

export type LegacyArchiveService = "oa" | "gitlab";
export type ArchiveOutcome = "APPLIED" | "NOT_APPLIED";
export interface LegacyArchivePage {
  total: number;
  captured: number;
  sealed: number;
  pending_review: number;
  next_cursor: number | null;
  items: {
    sequence: number;
    request_key: string;
    asset: string;
    approval?: { id?: string | null; state: string };
    sealed_at: string | null;
    needs_review: number | null;
    outcome: ArchiveOutcome | null;
    evidence_reference: string | null;
  }[];
}

export interface HubEnterpriseCheck<
  Service extends HubEnterpriseService = HubEnterpriseService,
> {
  checked_at: string;
  auth_source: "ad" | "local";
  query_enabled: boolean;
  checks: Partial<
    Record<
      Service,
      {
        status:
          | "ready"
          | "partial"
          | "not_configured"
          | "not_granted"
          | "access_denied"
          | "rate_limited"
          | "timeout"
          | "unavailable";
        base_count?: number;
        project_count?: number;
        visible_tools?: string[];
      }
    >
  >;
}

export type HubConsoleQuerySource =
  | "knowledge_console"
  | "jira_console"
  | "oa_console"
  | "gitlab_console";

export interface HubGitLabGrant {
  project_id: string;
  summary: boolean;
  merge_requests: boolean;
  merge_detail?: boolean;
  pipelines?: boolean;
}

export interface HubGitLabFavorite {
  project_id: string;
  created_at: string;
  status: "available" | "not_granted" | "unconfirmed";
}

export interface HubGitLabProject {
  asset_id: string;
  name: string;
  path: string;
  default_branch: string;
  archived: boolean;
}

export type HubGitLabState = "opened" | "closed" | "merged" | "all";

export interface HubGitLabPage {
  asset_id: string;
  page: number;
  has_more: boolean;
  merge_requests: {
    iid: string;
    title: string;
    state: Exclude<HubGitLabState, "all"> | "locked";
    updated_at: string;
  }[];
}

export type HubGitLabMergeDetail = HubGitLabPage["merge_requests"][number] & {
  asset_id: string;
  source_branch: string;
  target_branch: string;
  draft: boolean;
};

export const gitlabPipelineStatuses = [
  "created",
  "waiting_for_resource",
  "preparing",
  "pending",
  "running",
  "success",
  "failed",
  "canceled",
  "skipped",
  "manual",
  "scheduled",
] as const;
export type HubGitLabPipelineStatus = (typeof gitlabPipelineStatuses)[number];

export interface HubGitLabPipelinePage {
  asset_id: string;
  page: number;
  has_more: boolean;
  pipelines: {
    id: string;
    ref: string;
    status: HubGitLabPipelineStatus;
    updated_at: string;
  }[];
}

export type DeliveryGitLabView = "merge_requests" | "pipelines";
export type DeliveryGitLabActivity = {
  repository: string;
  observed_at: string;
} & (
  | { view: "merge_requests"; activity: HubGitLabPage }
  | { view: "pipelines"; activity: HubGitLabPipelinePage }
);

export interface HubEnterpriseQuerySummary {
  query_id: string;
  created_at: string;
  status: number | null;
  source?: HubConsoleQuerySource;
  failed_reads?: number;
}

export type HubSupportService = "general" | HubEmployeeEnterpriseService;
export type HubSupportReason =
  | "access"
  | "unavailable"
  | "incorrect_result"
  | "other";
export type HubSupportState = "open" | "assigned" | "resolved" | "withdrawn";
export type HubSupportResolution =
  | "restored"
  | "policy_explained"
  | "duplicate"
  | "closed";
export type HubSupportPrompt =
  | "confirm_restored"
  | "retry_query"
  | "check_access";
export type HubSupportAnswer =
  | "confirmed"
  | "still_affected"
  | "unable_to_check";
export type HubSupportAction =
  | "claim"
  | "release"
  | "resolve"
  | "withdraw"
  | "reopen"
  | "handoff"
  | "request_followup"
  | "answer_followup"
  | "cancel_followup"
  | "remind_followup";

export interface HubSupportTransition {
  action: Exclude<HubSupportAction, "remind_followup">;
  resolution?: HubSupportResolution;
  assignee_id?: string;
  prompt?: HubSupportPrompt;
  answer?: HubSupportAnswer;
}

export interface HubSupportCase {
  case_id: string;
  service: HubSupportService;
  reason: HubSupportReason;
  state: HubSupportState;
  query_id: string | null;
  resolution: HubSupportResolution | null;
  revision: number;
  created_at: string;
  updated_at: string;
  owner_username?: string;
  assignee_username?: string | null;
  assigned_to_me?: boolean;
  needs_reply?: boolean;
  reply_requested_at?: string | null;
  reminder?: {
    status: "ready" | "waiting" | "limit" | "unavailable";
    sent: number;
    last_sent_at: string | null;
    next_at: string | null;
  };
}

export interface HubSupportCaseDetail extends HubSupportCase {
  events: {
    revision: number;
    action: "create" | HubSupportAction;
    actor_role: "admin" | "employee";
    resolution: HubSupportResolution | null;
    occurred_at: string;
    prompt?: HubSupportPrompt;
    answer?: HubSupportAnswer;
  }[];
  followup?: {
    request_revision: number;
    prompt: HubSupportPrompt;
    answer: HubSupportAnswer | null;
    status: "pending" | "answered" | "closed";
    requested_at: string;
  } | null;
}

export interface HubSupportFilters {
  service?: HubSupportService;
  reason?: HubSupportReason;
  state?: HubSupportState;
  assignment?: "mine" | "unassigned";
  since?: string;
  until?: string;
  needs_reply?: boolean;
  order?: "newest" | "oldest_reply";
  min_reply_hours?: number;
  reminder_ready?: boolean;
}

export interface HubSupportView {
  view_id: string;
  name: string;
  revision: number;
  filters: HubSupportFilters;
  created_at: string;
  updated_at: string;
}

export interface HubSupportNotice {
  notification_id: number;
  case_id: string;
  revision: number;
  read_at: string | null;
  action: HubSupportAction;
  occurred_at: string;
}

export interface HubSupportInbox {
  items: HubSupportNotice[];
  next_before: number | null;
  unread: number;
}

export interface HubSupportSummary {
  from_date: string;
  through_date: string;
  observed_at: string;
  total: number;
  by_state: Record<HubSupportState, number>;
  by_service: Record<HubSupportService, number>;
  by_reason: Record<HubSupportReason, number>;
  attention: Record<
    "unassigned_active" | "active_at_least_24h" | "active_at_least_72h",
    number
  >;
  mean_resolution_minutes: number | null;
  workflow?: {
    requested: number;
    answered: number;
    pending: number;
    closed: number;
    handoffs: number;
    mean_reply_minutes: number | null;
  };
  reply_backlog?: {
    at_least_24h: number;
    at_least_72h: number;
  };
  reminders?: { sent: number; ready: number; at_limit: number };
  days: { date: string; total: number }[];
}

export interface HubAccessCheckItem {
  status:
    | "ready"
    | "partial"
    | "not_configured"
    | "not_granted"
    | "access_denied"
    | "rate_limited"
    | "timeout"
    | "unavailable";
  count?: number;
}

interface HubAccessSnapshot {
  checked_at: string;
  checks: Partial<Record<HubEmployeeEnterpriseService, HubAccessCheckItem>>;
}

export interface HubAccessComparison {
  current: HubAccessSnapshot | null;
  previous: HubAccessSnapshot | null;
  changes: {
    service: HubEmployeeEnterpriseService;
    before: HubAccessCheckItem | null;
    after: HubAccessCheckItem | null;
  }[];
}

export interface HubEnterpriseHistoryFilters {
  source?: HubConsoleQuerySource | "assistant";
  outcome?: "success" | "error";
  since?: string;
  until?: string;
  service?: HubEmployeeEnterpriseService;
  read_errors?: boolean;
}

interface HubTrafficCounts {
  total: number;
  failed: number;
}

export interface HubEnterpriseTraffic {
  since: string;
  until: string;
  observed_at: string;
  queries: HubTrafficCounts;
  sources: Partial<
    Record<HubConsoleQuerySource | "assistant" | "other", HubTrafficCounts>
  >;
  services: Partial<Record<HubEmployeeEnterpriseService, HubTrafficCounts>>;
  days: ({ date: string } & HubTrafficCounts)[];
}

export interface HubEnterpriseQueryReceipt extends HubEnterpriseQuerySummary {
  reads: { service: HubEmployeeEnterpriseService; status: number }[];
}

export interface HubEnterpriseQueryDiagnostics
  extends HubEnterpriseQuerySummary {
  actor_username: string;
  phase:
    | "admission"
    | "runtime_start"
    | "forward"
    | "runtime_response"
    | "session_recheck"
    | "completed"
    | null;
  duration_ms: number | null;
  reads: (HubEnterpriseQueryReceipt["reads"][number] & {
    created_at: string;
    duration_ms: number | null;
  })[];
}

export interface HubOverview {
  runtime_counts: Record<HubRuntime["state"], number>;
  total_runtimes: number;
  total_users: number;
  runtime_available: boolean;
  host: {
    cpu_percent: number;
    memory_percent: number;
    disk_percent: number;
    memory_used: number;
    memory_total: number;
    memory_available: number;
    disk_used: number;
    disk_total: number;
    disk_free: number;
    disk_path: string;
  };
  recent_events: HubAuditEvent[];
}

export interface HubProvisionerStatus {
  available: boolean;
  reason?: string | null;
  security_level: string;
}

export interface HubHealth {
  status: "ok" | "degraded";
  mode: "hub";
  default_provisioner: string;
  runtime_available: boolean;
  enterprise_integrations?: boolean;
  runtime_state: HubRuntime["state"] | null;
  runtime_desired_state: HubRuntime["desired_state"] | null;
  runtime_start_policy: HubRuntime["start_policy"] | null;
  runtime_last_error: string | null;
  provisioner_statuses: Record<string, HubProvisionerStatus>;
}

export interface HubRuntimeCapacity {
  max_running_runtimes: number | null;
}

export interface HubRateLimitConfig {
  enabled: boolean;
  max_attempts: number;
  window_seconds: number;
  block_seconds: number;
}

export interface HubConfig {
  version: 1;
  control_plane: {
    public_base_url: string | null;
    registration: {
      mode: "open" | "invite" | "closed";
      default_role: "user";
    };
    security: {
      ip_blacklist: string[];
      trusted_proxy_ips: string[];
      login_rate_limit: HubRateLimitConfig;
      registration_rate_limit: HubRateLimitConfig;
    };
    proxy: {
      max_request_size_mb: number;
      request_idle_timeout_seconds: number;
      response_header_timeout_seconds: number;
      connect_timeout_seconds: number;
      websocket_max_message_size_mb: number;
    };
  };
  runtime: {
    provisioner: "local" | "docker";
    docker: HubDockerConfig;
  };
  capacity: HubRuntimeCapacity;
}

export interface HubDockerConfig {
  source: "docker_hub" | "aliyun_acr" | "custom";
  image: string;
  pull_policy: "always" | "if_not_present" | "never";
  cpu_limit: number | null;
  memory_limit_mb: number | null;
  pids_limit: number | null;
  shm_size_mb: number;
}

export interface HubDockerImage {
  reference: string;
  image_id: string;
  short_id: string;
  digests: string[];
  size: number;
  created?: string | null;
  downloaded: boolean;
}

export interface HubOfficialDockerImage {
  source: "docker_hub" | "aliyun_acr";
  reference: string;
  tag: string;
  downloaded: boolean;
}

export interface HubDockerImageCatalog {
  available: boolean;
  reason?: string | null;
  sources: Record<"docker_hub" | "aliyun_acr", string>;
  official_images: HubOfficialDockerImage[];
  local_images: HubDockerImage[];
  policy: HubDockerConfig;
}

export interface HubDockerImagePull {
  pull_id: string;
  reference: string;
  status: "queued" | "pulling" | "completed" | "failed";
  progress: number;
  message: string;
  error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface HubSettings {
  config: HubConfig;
  revision: number;
  updated_at: string;
  available_provisioners: string[];
}

function queryIdHeader(onQueryId?: (id: string) => void) {
  if (!onQueryId) return undefined;
  return (headers: Headers) => {
    const id = headers.get("X-QwenPaw-Enterprise-Query-Id");
    if (id) onQueryId(id);
  };
}

async function request<T>(
  path: string,
  init?: RequestInit,
  onHeaders?: (headers: Headers) => void,
  read?: (response: Response) => Promise<T>,
): Promise<T> {
  const token = getApiToken();
  const response = await fetch(getApiUrl(path), {
    ...init,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
      ...init?.headers,
    },
  });
  onHeaders?.(response.headers);
  if (response.status === 401) {
    clearAuthToken();
    window.location.assign(
      addRouterBasename(window.location.pathname, "/login"),
    );
    throw new ApiError(401, "Authentication expired");
  }
  if (!response.ok) {
    throw new ApiError(
      response.status,
      await responseErrorMessage(
        response,
        `Request failed with ${response.status}`,
      ),
    );
  }
  if (response.status === 204) return undefined as T;
  return read ? read(response) : response.json();
}

function listPath<T extends HubListParams>(path: string, params: T): string {
  const query = new URLSearchParams();
  if (params.page) query.set("page", String(params.page));
  if (params.pageSize) query.set("page_size", String(params.pageSize));
  if (params.query?.trim()) query.set("q", params.query.trim());
  Object.entries(params).forEach(([key, value]) => {
    if (["page", "pageSize", "query"].includes(key)) return;
    if (value !== undefined && value !== "") {
      query.set(key, String(value));
    }
  });
  const suffix = query.toString();
  return suffix ? `${path}?${suffix}` : path;
}

function supportCasesPath(admin: boolean, id?: string) {
  const base = admin
    ? "/hub/admin/enterprise/support-cases"
    : "/hub/enterprise/me/support-cases";
  return id ? `${base}/${encodeURIComponent(id)}` : base;
}

function supportInboxPath(admin: boolean) {
  return admin
    ? "/hub/admin/enterprise/support-inbox"
    : "/hub/enterprise/me/support-inbox";
}

function supportViewsPath(admin: boolean) {
  return admin
    ? "/hub/admin/enterprise/support-views"
    : "/hub/enterprise/me/support-views";
}

const projectPath = "/hub/enterprise/projects";
const adminProjectPath = "/hub/admin/enterprise/projects";
const adminSkillPath = "/hub/admin/enterprise/project-skills";

function projectSkillPath(id: string) {
  return `${adminSkillPath}/${encodeURIComponent(id)}`;
}

function projectSessionsPath(projectId: string) {
  return `${projectPath}/${encodeURIComponent(projectId)}/sessions`;
}

function projectSessionPath({ projectId, sessionId }: HubProjectBinding) {
  return `${projectSessionsPath(projectId)}/${encodeURIComponent(sessionId)}`;
}

function projectHistoryPath(binding: HubProjectBinding, id?: string) {
  const base = `${projectSessionPath(binding)}/history`;
  return id ? `${base}/${encodeURIComponent(id)}` : base;
}

function projectDeliveryPath(project: string) {
  return `${projectPath}/${encodeURIComponent(project)}/delivery`;
}

function deliveryWorkPath(project: string, work: string) {
  return `${projectDeliveryPath(project)}/work/${encodeURIComponent(work)}`;
}

export const hubApi = {
  getHealth: () => request<HubHealth>("/hub/healthz"),
  enterpriseSettings: () =>
    request<{
      knowledge: boolean;
      jira: boolean;
      jira_browse_url?: string;
      jira_bookmark_import_enabled?: boolean;
      gitlab?: boolean;
      gitlab_browse_url?: string | null;
      gitlab_favorite_import_enabled?: boolean;
      oa: boolean;
      oa_read_only?: boolean;
      oa_history_gateway?: HubOAGateway;
      legacy_archive_services?: LegacyArchiveService[];
      legacy_gateway_offline?: boolean;
      eac_oa_processing_enabled?: boolean;
      oa_submit_only_enabled?: boolean;
      oa_withdrawal_enabled?: boolean;
      oa_timeline_enabled?: boolean;
      oa_reconciliation_request_enabled?: boolean;
      chat_tools_enabled?: boolean;
      chat_model_managed?: boolean;
      project_workspaces_enabled?: boolean;
      project_history_enabled?: boolean;
      project_history_retention_days?: number;
      project_skills_enabled?: boolean;
      project_delivery_enabled?: boolean;
      project_delivery_gitlab_execution_enabled?: boolean;
      client_id: string;
      issuer: string;
    }>("/hub/enterprise"),
  legacyArchive: (service: LegacyArchiveService, after = 0, reviewOnly = false) =>
    request<LegacyArchivePage>(
      `/hub/admin/enterprise/legacy-archive/${service}?after=${after}&review_only=${reviewOnly}`,
    ),
  collectLegacyArchive: (service: LegacyArchiveService, after: number) =>
    request<{ processed: number; next_cursor: number | null }>(
      `/hub/admin/enterprise/legacy-archive/${service}/collect?after=${after}`,
      { method: "POST" },
    ),
  reconcileLegacyArchive: (
    service: LegacyArchiveService,
    sequence: number,
    body: { outcome: ArchiveOutcome; evidence_reference: string },
  ) =>
    request<{ outcome: ArchiveOutcome; reviewed_at: string }>(
      `/hub/admin/enterprise/legacy-archive/${service}/${sequence}/reconcile`,
      { method: "POST", body: JSON.stringify(body) },
    ),
  enterpriseProjects: () =>
    request<{ items: HubEnterpriseProject[] }>(projectPath),
  deliveryTeam: (project: string) =>
    request<DeliveryTeam>(
      `${adminProjectPath}/${encodeURIComponent(project)}/delivery/team`,
    ),
  saveDeliveryTeam: (project: string, revision: number, members: Pick<DeliveryMember, "user_id" | "roles">[]) =>
    request<DeliveryTeam>(
      `${adminProjectPath}/${encodeURIComponent(project)}/delivery/team`,
      { method: "PUT", body: JSON.stringify({ revision, members }) },
    ),
  deliveryWork: (project: string, page: number, mine: boolean) =>
    request<DeliveryBoardPage>(`${projectDeliveryPath(project)}/work?page=${page}&mine=${mine}`),
  deliveryDetail: (project: string, work: string) => request<DeliveryDetail>(deliveryWorkPath(project, work)),
  deliveryGitLabActivity: (
    project: string, work: string, asset: string, view: DeliveryGitLabView,
    onQueryId?: (id: string) => void,
  ) => request<DeliveryGitLabActivity>(
    `${deliveryWorkPath(project, work)}/gitlab/${encodeURIComponent(asset)}?view=${view}`,
    undefined, queryIdHeader(onQueryId),
  ),
  createDeliveryWork: (project: string, input: DeliveryInput) =>
    request<DeliveryDetail>(`${projectDeliveryPath(project)}/work`, { method: "POST", body: JSON.stringify(input) }),
  advanceDeliveryStage: (
    project: string, work: string, stage: string,
    input: {
      revision: number;
      action: DeliveryAction;
      assignee_id?: string | null;
      result?: Omit<DeliveryEvidence, "release" | "gitlab">;
      gitlab_run_id?: string;
    },
  ) => request<DeliveryDetail>(`${deliveryWorkPath(project, work)}/stages/${encodeURIComponent(stage)}`, {
    method: "POST", body: JSON.stringify(input),
  }),
  deliveryEvents: (project: string, work: string, before?: number) =>
    request<DeliveryEvents>(`${deliveryWorkPath(project, work)}/events${before === undefined ? "" : `?before=${before}`}`),
  deliveryNewEvents: (project: string, work: string, after: number, signal?: AbortSignal) =>
    request<DeliveryEvents>(`${deliveryWorkPath(project, work)}/events?after=${after}`, { signal }),
  sendDeliveryMessage: (
    project: string, work: string, input: {
      kind: DeliveryMessageKind; text: string; reply_to?: number;
      mentions?: string[]; notify_bot?: boolean; request_id?: string;
      agents?: DeliverySpecialistRole[]; delegate?: boolean;
    },
  ) => request<void>(`${deliveryWorkPath(project, work)}/messages`, {
    method: "POST", body: JSON.stringify(input),
  }),
  deliverySubtasks: (project: string, work: string) =>
    request<{ items: DeliverySubtask[] }>(`${deliveryWorkPath(project, work)}/group/subtasks`),
  deliveryTestRuns: (project: string, work: string, signal?: AbortSignal) =>
    request<{ items: DeliveryTestRun[] }>(`${deliveryWorkPath(project, work)}/group/test-runs`, { signal }),
  deliveryTestReceipt: (project: string, work: string, runId: string) =>
    request<DeliveryTestRun>(
      `${deliveryWorkPath(project, work)}/group/test-runs/${encodeURIComponent(runId)}/receipt`,
    ),
  startDeliveryTestRun: (project: string, work: string, input: DeliveryTestRunInput) =>
    request<DeliveryTestRun>(`${deliveryWorkPath(project, work)}/group/test-runs`, {
      method: "POST", body: JSON.stringify(input),
    }),
  recoverDeliveryTestRun: (project: string, work: string, runId: string, action: "migrate" | "reconcile") =>
    request<DeliveryTestRun>(`${deliveryWorkPath(project, work)}/group/test-runs/${encodeURIComponent(runId)}/${action}`, {
      method: "POST",
    }),
  readDeliveryGroup: (project: string, work: string, through: number) =>
    request<void>(`${deliveryWorkPath(project, work)}/group/read`, {
      method: "PUT", body: JSON.stringify({ through }),
    }),
  uploadDeliveryFile: (project: string, work: string, file: File, id: string) => {
    const query = new URLSearchParams({ filename: file.name, request_id: id });
    return request<void>(`${deliveryWorkPath(project, work)}/group/files?${query}`, {
      method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
    });
  },
  downloadDeliveryFile: (project: string, work: string, sequence: number) =>
    request<Blob>(`${deliveryWorkPath(project, work)}/group/files/${sequence}`, undefined, undefined, (response) => response.blob()),
  adminEnterpriseProjects: () =>
    request<{ items: HubAdminProject[] }>(adminProjectPath),
  saveEnterpriseProject: (projectId: string | undefined, input: HubProjectUpdate) =>
    request<HubAdminProject>(
      projectId ? `${adminProjectPath}/${encodeURIComponent(projectId)}` : adminProjectPath,
      { method: projectId ? "PUT" : "POST", body: JSON.stringify(input) },
    ),
  enterpriseProjectSessions: (projectId: string) =>
    request<{ items: HubProjectSession[] }>(projectSessionsPath(projectId)),
  enterpriseProjectSkills: (projectId: string) =>
    request<{ items: HubProjectSkill[] }>(`${projectPath}/${encodeURIComponent(projectId)}/skills`),
  createEnterpriseProjectSession: (
    projectId: string,
    input: Pick<HubProjectSession, "title" | "agent_id"> & { skill?: HubProjectSkillChoice },
  ) => request<HubProjectSession>(projectSessionsPath(projectId), {
    method: "POST", body: JSON.stringify(input),
  }),
  deleteEnterpriseProjectSession: (binding: HubProjectBinding) =>
    request<void>(projectSessionPath(binding), { method: "DELETE" }),
  enterpriseProjectReceipts: (binding: HubProjectBinding) =>
    request<{ items: HubProjectReceipt[] }>(`${projectSessionPath(binding)}/receipts`),
  enterpriseProjectHistory: (binding: HubProjectBinding, signal: AbortSignal) =>
    request<{ items: HubProjectHistoryItem[] }>(projectHistoryPath(binding), { signal }),
  enterpriseProjectHistoryAnswer: (binding: HubProjectBinding, id: string, signal: AbortSignal) =>
    request<HubProjectHistoryAnswer>(projectHistoryPath(binding, id), { signal }),
  deleteEnterpriseProjectHistoryAnswer: (binding: HubProjectBinding, id: string) =>
    request<void>(projectHistoryPath(binding, id), { method: "DELETE" }),
  enterpriseProjectNote: (binding: HubProjectBinding) =>
    request<HubProjectNote>(`${projectSessionPath(binding)}/note`),
  saveEnterpriseProjectNote: (binding: HubProjectBinding, note: HubProjectNote) =>
    request<HubProjectNote>(`${projectSessionPath(binding)}/note`, {
      method: "PUT", body: JSON.stringify(note),
    }),
  adminProjectSkills: () => request<{ items: HubSkillCatalogItem[] }>(adminSkillPath),
  adminProjectSkill: (id: string) => request<HubSkillDetail>(projectSkillPath(id)),
  saveProjectSkill: (id: string | undefined, revision: number, definition: HubSkillDefinition) =>
    request<HubSkillDetail>(id ? `${projectSkillPath(id)}/draft` : adminSkillPath, {
      method: id ? "PUT" : "POST", body: JSON.stringify({ revision, definition }),
    }),
  publishProjectSkill: (id: string, revision: number) =>
    request<HubSkillDetail>(`${projectSkillPath(id)}/publish`, {
      method: "POST", body: JSON.stringify({ revision }),
    }),
  projectSkillVersions: (id: string, before: number) =>
    request<HubSkillVersions>(`${projectSkillPath(id)}/versions?before=${before}`),
  inspectProjectSkillVersion: (id: string, version: number) =>
    request<Omit<HubSkillVersion, "name"> & { definition: HubSkillDefinition }>(
      `${projectSkillPath(id)}/versions/${version}`,
    ),
  changeProjectSkillVersion: (
    id: string, version: number, action: "copy-to-draft" | "withdraw", revision: number,
  ) => request<HubSkillDetail>(`${projectSkillPath(id)}/versions/${version}/${action}`, {
    method: "POST", body: JSON.stringify({ revision }),
  }),
  grantProjectSkill: (id: string, project: string, revision: number, grant: HubSkillGrant) =>
    request<HubSkillDetail>(`${projectSkillPath(id)}/projects/${encodeURIComponent(project)}`, {
      method: "PUT", body: JSON.stringify({ revision, ...grant }),
    }),
  enterpriseCheck: () =>
    request<HubEnterpriseCheck>("/hub/admin/enterprise/check", {
      method: "POST",
    }),
  enterpriseQueryDiagnostics: (id: string) =>
    request<HubEnterpriseQueryDiagnostics>(
      `/hub/admin/enterprise/queries/${encodeURIComponent(id)}`,
    ),
  enterpriseTraffic: (days: number) =>
    request<HubEnterpriseTraffic>(`/hub/admin/enterprise/traffic?days=${days}`),
  supportCases: (
    admin: boolean,
    filters: HubSupportFilters,
    before?: string,
  ) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(filters)) {
      if (value !== undefined && value !== "") params.set(key, String(value));
    }
    if (before) params.set("before", before);
    return request<{ items: HubSupportCase[]; next_before: string | null }>(
      `${supportCasesPath(admin)}?${params}`,
    );
  },
  supportCase: (admin: boolean, id: string) =>
    request<HubSupportCaseDetail>(supportCasesPath(admin, id)),
  supportViews: (admin: boolean) =>
    request<{ items: HubSupportView[] }>(supportViewsPath(admin)),
  saveSupportView: (
    admin: boolean,
    id: string,
    input: Pick<HubSupportView, "name" | "revision" | "filters">,
  ) =>
    request<HubSupportView>(
      `${supportViewsPath(admin)}/${encodeURIComponent(id)}`,
      {
        method: "PUT",
        body: JSON.stringify(input),
      },
    ),
  deleteSupportView: (admin: boolean, id: string, revision: number) =>
    request<void>(
      `${supportViewsPath(admin)}/${encodeURIComponent(
        id,
      )}?revision=${revision}`,
      {
        method: "DELETE",
      },
    ),
  supportCaseReceipt: (admin: boolean, id: string) =>
    request<HubEnterpriseQueryReceipt>(
      `${supportCasesPath(admin, id)}/receipt`,
    ),
  createSupportCase: (input: {
    case_id: string;
    service: HubSupportService;
    reason: HubSupportReason;
    query_id?: string;
  }) =>
    request<HubSupportCase>(supportCasesPath(false), {
      method: "POST",
      body: JSON.stringify(input),
    }),
  updateSupportCase: (
    admin: boolean,
    id: string,
    input: HubSupportTransition & { revision: number },
  ) =>
    request<HubSupportCase>(`${supportCasesPath(admin, id)}/transition`, {
      method: "POST",
      body: JSON.stringify(input),
    }),
  downloadSupportCase: (id: string) =>
    request<{
      format: string;
      exported_at: string;
      case: HubSupportCaseDetail;
    }>(`${supportCasesPath(false, id)}/download`),
  supportSummary: (days: number) =>
    request<HubSupportSummary>(
      `${supportCasesPath(true)}/summary?days=${days}`,
    ),
  supportAssignees: (query: string) =>
    request<{ items: { user_id: string; username: string }[] }>(
      `${supportCasesPath(true)}/assignees?${new URLSearchParams({
        q: query,
      })}`,
    ),
  sendSupportReminders: (
    items: Pick<HubSupportCase, "case_id" | "revision">[],
  ) =>
    request<{ sent: number }>(`${supportCasesPath(true)}/reminders`, {
      method: "POST",
      body: JSON.stringify({ items }),
    }),
  supportInbox: (admin: boolean, unreadOnly: boolean, before?: number) => {
    const params = new URLSearchParams({ unread_only: String(unreadOnly) });
    if (before !== undefined) params.set("before", String(before));
    return request<HubSupportInbox>(`${supportInboxPath(admin)}?${params}`);
  },
  acknowledgeSupportNotices: (admin: boolean, ids: number[]) =>
    request<{ updated: number; unread: number }>(
      `${supportInboxPath(admin)}/read`,
      {
        method: "POST",
        body: JSON.stringify({ ids }),
      },
    ),
  myAccessSnapshots: () =>
    request<HubAccessComparison>("/hub/enterprise/me/check-snapshots"),
  captureAccessSnapshot: () =>
    request<HubAccessComparison>("/hub/enterprise/me/check-snapshots", {
      method: "POST",
    }),
  clearAccessSnapshots: () =>
    request<void>("/hub/enterprise/me/check-snapshots", { method: "DELETE" }),
  myEnterpriseCheck: () =>
    request<HubEnterpriseCheck<HubEmployeeEnterpriseService>>(
      "/hub/enterprise/me/check",
      { method: "POST" },
    ),
  myEnterpriseQueries: (source?: "knowledge_console") =>
    request<{ items: HubEnterpriseQuerySummary[] }>(
      `/hub/enterprise/me/queries${source ? "?source=knowledge_console" : ""}`,
    ),
  enterpriseQueryHistory: (
    filters: HubEnterpriseHistoryFilters,
    before?: string,
  ) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(filters)) {
      if (value) query.set(key, String(value));
    }
    if (before) query.set("before", before);
    return request<{
      items: HubEnterpriseQuerySummary[];
      next_before: string | null;
    }>(`/hub/enterprise/me/query-history?${query}`);
  },
  myEnterpriseQuery: (id: string) =>
    request<HubEnterpriseQueryReceipt>(
      `/hub/enterprise/me/queries/${encodeURIComponent(id)}`,
    ),
  downloadEnterpriseQuery: (id: string) =>
    request<HubEnterpriseQueryReceipt>(
      `/hub/enterprise/me/queries/${encodeURIComponent(id)}/download`,
    ),
  exportEnterpriseReceipts: (ids: string[]) =>
    request<{
      format: "qwenpaw.enterprise.receipts.v1";
      exported_at: string;
      items: HubEnterpriseQueryReceipt[];
    }>("/hub/enterprise/me/query-receipts/export", {
      method: "POST",
      body: JSON.stringify({ query_ids: ids }),
    }),
  enterpriseQuery: (
    agentId: string,
    question: string,
    signal: AbortSignal,
    onQueryId: (id: string) => void,
    binding?: HubProjectBinding,
    archive?: true,
  ) =>
    request<{ answer: string }>(
      binding
        ? `/console/enterprise-query?${new URLSearchParams({
            project_id: binding.projectId,
            project_session_id: binding.sessionId,
            ...(archive ? { archive: "true" } : {}),
          })}`
        : "/console/enterprise-query",
      {
        method: "POST",
        body: JSON.stringify({ agent_id: agentId, question }),
        signal,
      },
      queryIdHeader(onQueryId),
    ),
  enterpriseKnowledgeBases: () =>
    request<HubKnowledgeBase[]>("/hub/enterprise/knowledge/bases"),
  knowledgePresets: () =>
    request<{ items: HubKnowledgePreset[] }>(
      "/hub/enterprise/knowledge/presets",
    ),
  createKnowledgePreset: (name: string, bases: string[], topK: number) =>
    request<HubKnowledgePreset>("/hub/enterprise/knowledge/presets", {
      method: "POST",
      body: JSON.stringify({ name, bases, top_k: topK }),
    }),
  applyKnowledgePreset: (id: string) =>
    request<HubKnowledgePreset & { libraries: HubKnowledgeBase[] }>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}/apply`,
      { method: "POST" },
    ),
  inspectKnowledgePresetScope: (id: string) =>
    request<HubKnowledgePresetScope>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}/scope`,
    ),
  replaceKnowledgePresetScope: (id: string, bases: string[], topK: number) =>
    request<HubKnowledgePreset>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}/scope`,
      { method: "PUT", body: JSON.stringify({ bases, top_k: topK }) },
    ),
  renameKnowledgePreset: (id: string, name: string) =>
    request<HubKnowledgePreset>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ name }),
      },
    ),
  setDefaultKnowledgePreset: (id: string, enabled: boolean) =>
    request<HubKnowledgePreset>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}/default`,
      {
        method: "PUT",
        body: JSON.stringify({ enabled }),
      },
    ),
  removeKnowledgePreset: (id: string) =>
    request<void>(
      `/hub/enterprise/knowledge/presets/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    ),
  enterpriseKnowledgeCatalog: (query: string, offset = 0) =>
    request<{
      items: HubKnowledgeBase[];
      total: number;
      next_offset: number | null;
    }>(
      `/hub/enterprise/knowledge/catalog?${new URLSearchParams({
        q: query,
        offset: String(offset),
      })}`,
    ),
  enterpriseKnowledgeSearch: (question: string, base?: string) =>
    request<{
      results: {
        base: { id: string; name: string };
        chunks: Record<string, unknown>[];
      }[];
      unavailable: string[];
    }>("/hub/enterprise/knowledge/search", {
      method: "POST",
      body: JSON.stringify({ question, base }),
    }),
  enterpriseKnowledgePlan: (
    question: string,
    bases?: string[],
    topK?: number,
  ) =>
    request<HubKnowledgePlan>("/hub/enterprise/knowledge/plan", {
      method: "POST",
      body: JSON.stringify({ question, bases, top_k: topK }),
    }),
  enterpriseKnowledgeExcerpts: (
    question: string,
    bases?: string[],
    topK?: number,
  ) =>
    request<HubKnowledgeExcerpts>("/hub/enterprise/knowledge/excerpts", {
      method: "POST",
      body: JSON.stringify({ question, bases, top_k: topK }),
    }),
  downloadKnowledgeExcerpts: (
    question: string,
    bases: string[],
    topK: number,
  ) =>
    request<HubKnowledgeExcerpts & { query_id: string }>(
      "/hub/enterprise/knowledge/excerpts/download",
      {
        method: "POST",
        body: JSON.stringify({ question, bases, top_k: topK }),
      },
    ),
  enterpriseJiraProjects: () =>
    request<
      { key: string; query: boolean; recent: boolean; search?: boolean }[]
    >("/hub/enterprise/jira/projects"),
  importJiraBookmarks: () =>
    request<{ added: number; unconfirmed: number }>(
      "/hub/enterprise/jira/bookmarks/import",
      { method: "POST" },
    ),
  enterpriseGitLabGrants: () =>
    request<HubGitLabGrant[]>("/hub/enterprise/gitlab/projects"),
  enterpriseGitLabFavorites: () =>
    request<{ items: HubGitLabFavorite[] }>("/hub/enterprise/gitlab/favorites"),
  importGitLabFavorites: () =>
    request<{ added: number }>("/hub/enterprise/gitlab/favorites/import", {
      method: "POST",
    }),
  enterpriseGitLabSaveFavorite: (id: string) =>
    request<void>(
      `/hub/enterprise/gitlab/favorites/${encodeURIComponent(id)}`,
      { method: "PUT" },
    ),
  enterpriseGitLabOpenFavorite: (id: string) =>
    request<HubGitLabGrant>(
      `/hub/enterprise/gitlab/favorites/${encodeURIComponent(id)}/open`,
      { method: "POST" },
    ),
  enterpriseGitLabDeleteFavorite: (id: string) =>
    request<void>(
      `/hub/enterprise/gitlab/favorites/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    ),
  enterpriseGitLabProject: (id: string, onQueryId: (id: string) => void) =>
    request<HubGitLabProject>(
      `/hub/enterprise/gitlab/projects/${encodeURIComponent(id)}`,
      undefined,
      queryIdHeader(onQueryId),
    ),
  enterpriseGitLabMergeRequests: (
    project: string,
    page: number,
    state: HubGitLabState,
    onQueryId: (id: string) => void,
  ) =>
    request<HubGitLabPage>(
      "/hub/enterprise/gitlab/merge-requests",
      { method: "POST", body: JSON.stringify({ project, page, state }) },
      queryIdHeader(onQueryId),
    ),
  enterpriseGitLabMergeDetail: (
    project: string,
    iid: string,
    onQueryId: (id: string) => void,
  ) =>
    request<HubGitLabMergeDetail>(
      `/hub/enterprise/gitlab/projects/${encodeURIComponent(
        project,
      )}/merge-requests/${encodeURIComponent(iid)}`,
      undefined,
      queryIdHeader(onQueryId),
    ),
  enterpriseGitLabPipelines: (
    project: string,
    page: number,
    filters: { status?: HubGitLabPipelineStatus; ref?: string },
    onQueryId: (id: string) => void,
  ) =>
    request<HubGitLabPipelinePage>(
      "/hub/enterprise/gitlab/pipelines",
      { method: "POST", body: JSON.stringify({ project, page, ...filters }) },
      queryIdHeader(onQueryId),
    ),
  jiraBookmarks: (project?: string) =>
    request<{ items: HubJiraBookmark[] }>(
      `/hub/enterprise/jira/bookmarks${
        project ? `?project=${encodeURIComponent(project)}` : ""
      }`,
    ),
  saveJiraBookmark: (key: string) =>
    request<void>(`/hub/enterprise/jira/bookmarks/${encodeURIComponent(key)}`, {
      method: "PUT",
    }),
  openJiraBookmark: (key: string) =>
    request<HubJiraIssue>(
      `/hub/enterprise/jira/bookmarks/${encodeURIComponent(key)}/open`,
      { method: "POST" },
    ),
  removeJiraBookmark: (key: string) =>
    request<void>(`/hub/enterprise/jira/bookmarks/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }),
  enterpriseJiraQuery: (
    project: string,
    issue?: string,
    onQueryId?: (id: string) => void,
  ) =>
    request<Record<string, unknown>>(
      "/hub/enterprise/jira/query",
      {
        method: "POST",
        body: JSON.stringify({ project, issue: issue || undefined }),
      },
      queryIdHeader(onQueryId),
    ),
  enterpriseJiraSearch: (
    project: string,
    startAt: number,
    days?: HubJiraWindow,
    onQueryId?: (id: string) => void,
  ) =>
    request<HubJiraPage>(
      "/hub/enterprise/jira/search",
      {
        method: "POST",
        body: JSON.stringify({
          project,
          start_at: startAt,
          updated_within_days: days,
        }),
      },
      queryIdHeader(onQueryId),
    ),
  enterpriseWorkOrder: (id: string, onQueryId?: (id: string) => void) =>
    request<Record<string, unknown>>(
      `/hub/enterprise/oa/work-orders/${encodeURIComponent(id)}`,
      undefined,
      queryIdHeader(onQueryId),
    ),
  enterpriseDecision: (
    id: string,
    input: {
      action: "COMPLETE" | "RETURN";
      expected_version: number;
      comment: string;
      request_key: string;
    },
  ) =>
    request<Record<string, unknown>>(
      `/hub/enterprise/oa/work-orders/${encodeURIComponent(id)}/decisions`,
      { method: "POST", body: JSON.stringify(input) },
    ),
  enterpriseDecisionStatus: (key: string, gateway?: HubOAGateway) =>
    request<Record<string, unknown>>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}${gateway ? `?gateway=${gateway}` : ""}`,
    ),
  enterpriseOARequestMetadata: (key: string, gateway?: HubOAGateway) =>
    request<HubOARequest>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/metadata${gateway ? `?gateway=${gateway}` : ""}`,
    ),
  enterpriseOAStatusReceipt: (key: string, includeTimeline = false, gateway?: HubOAGateway) => {
    const params = new URLSearchParams();
    if (includeTimeline) params.set("include_timeline", "true");
    if (gateway) params.set("gateway", gateway);
    const query = params.toString();
    return request<Record<string, unknown>>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/status-receipt${query ? `?${query}` : ""}`,
    );
  },
  enterpriseOARequests: (before?: string, orderId?: string, gateway?: HubOAGateway) => {
    const params = new URLSearchParams();
    if (before) params.set("before", before);
    if (orderId) params.set("order_id", orderId);
    if (gateway) params.set("gateway", gateway);
    const query = params.toString();
    return request<{ items: HubOARequest[]; next_cursor: string | null }>(
      `/hub/enterprise/oa/requests${query ? `?${query}` : ""}`,
    );
  },
  enterpriseOARequestStatuses: (keys: string[], gateway?: HubOAGateway) =>
    request<{ items: ({ request_key: string } & HubOARequestStatus)[] }>(
      `/hub/enterprise/oa/requests/statuses${gateway ? `?gateway=${gateway}` : ""}`,
      {
        method: "POST",
        body: JSON.stringify({ request_keys: keys, include_deadline: true }),
      },
    ),
  enterpriseOAFollowUp: (before?: string, orderId?: string, gateway?: HubOAGateway) => {
    const params = new URLSearchParams();
    if (before) params.set("before", before);
    if (orderId) params.set("order_id", orderId);
    if (gateway) params.set("gateway", gateway);
    const query = params.toString();
    return request<HubOAFollowUp>(
      `/hub/enterprise/oa/requests/follow-up${query ? `?${query}` : ""}`,
    );
  },
  enterpriseCreateOARequest: (
    body: Pick<
      HubOARequest,
      "order_id" | "action" | "expected_version" | "request_key"
    > & { comment: string; retry_of?: string },
  ) =>
    request<Record<string, unknown>>("/hub/enterprise/oa/requests", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  enterpriseResumeOARequest: (key: string) =>
    request<Record<string, unknown>>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/resume`,
      { method: "POST" },
    ),
  enterpriseResubmitOARequest: (key: string) =>
    request<Record<string, unknown> & { state: HubOARequestState }>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/resubmit`,
      { method: "POST" },
    ),
  enterpriseWithdrawOARequest: (key: string) =>
    request<Record<string, unknown> & { state: "WITHDRAWN" }>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/withdraw`,
      { method: "POST" },
    ),
  enterpriseOARequestTimeline: (key: string, gateway?: HubOAGateway) =>
    request<{ events: HubOATimelineEvent[] }>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(key)}/timeline${gateway ? `?gateway=${gateway}` : ""}`,
    ),
  enterpriseRequestOAReconciliation: (key: string) =>
    request<{
      id: string;
      state: "UNKNOWN" | "EXECUTING" | "SUCCEEDED" | "RECONCILED";
      reconciliation_requested_at: string;
      reconciliation: "APPLIED" | "NOT_APPLIED" | null;
    }>(
      `/hub/enterprise/oa/requests/${encodeURIComponent(
        key,
      )}/request-reconciliation`,
      {
        method: "POST",
      },
    ),
  me: () => request<HubUser>("/hub/me"),
  changePassword: (newPassword: string) =>
    request<HubUser>("/hub/me/password", {
      method: "POST",
      body: JSON.stringify({ new_password: newPassword }),
    }),
  restartOwnRuntime: () =>
    request<HubRuntime>("/hub/me/runtime/restart", {
      method: "POST",
    }),
  listRuntimes: (params: HubRuntimeListParams = {}) =>
    request<HubPage<HubRuntime>>(listPath("/hub/runtimes", params)),
  createRuntime: (runtimeId: string, autoStart = false) =>
    request<HubRuntime>("/hub/runtimes", {
      method: "POST",
      body: JSON.stringify({ runtime_id: runtimeId, auto_start: autoStart }),
    }),
  startRuntime: (runtimeId: string) =>
    request<HubRuntime>(`/hub/runtimes/${runtimeId}/start`, {
      method: "POST",
    }),
  stopRuntime: (runtimeId: string) =>
    request<HubRuntime>(`/hub/runtimes/${runtimeId}/stop`, {
      method: "POST",
    }),
  rebuildRuntime: (runtimeId: string) =>
    request<HubRuntime>(`/hub/runtimes/${runtimeId}/rebuild`, {
      method: "POST",
    }),
  disableRuntime: (runtimeId: string) =>
    request<HubRuntime>(`/hub/runtimes/${runtimeId}/disable`, {
      method: "POST",
    }),
  deleteRuntime: (runtimeId: string) =>
    request<void>(`/hub/runtimes/${runtimeId}`, { method: "DELETE" }),
  listUsers: (params: HubUserListParams = {}) =>
    request<HubPage<HubUser>>(listPath("/hub/admin/users", params)),
  createUser: (account: {
    username: string;
    role: HubUser["role"];
    password: string;
  }) =>
    request<HubUser>("/hub/admin/users", {
      method: "POST",
      body: JSON.stringify(account),
    }),
  updateUser: (
    userId: string,
    patch: Partial<Pick<HubUser, "role" | "disabled">>,
  ) =>
    request<HubUser>(`/hub/admin/users/${userId}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  getSettings: () => request<HubSettings>("/hub/admin/settings"),
  updateSettings: (revision: number, config: HubConfig) =>
    request<HubSettings>("/hub/admin/settings", {
      method: "PUT",
      body: JSON.stringify({ revision, config }),
    }),
  getDockerImages: () => request<HubDockerImageCatalog>("/hub/images"),
  listDockerImagePulls: () =>
    request<HubDockerImagePull[]>("/hub/images/pulls"),
  pullDockerImage: (reference: string) =>
    request<HubDockerImagePull>("/hub/images/pulls", {
      method: "POST",
      body: JSON.stringify({ reference }),
    }),
  listCredentials: (params: HubCredentialListParams = {}) =>
    request<HubPage<HubCredential>>(listPath("/hub/credentials", params)),
  putCredential: (scope: string, name: string, value: string) =>
    request<void>("/hub/credentials", {
      method: "PUT",
      body: JSON.stringify({ scope, name, value }),
    }),
  deleteCredential: (scope: string, name: string) =>
    request<void>(
      `/hub/credentials/${encodeURIComponent(scope)}/${encodeURIComponent(
        name,
      )}`,
      { method: "DELETE" },
    ),
  checkJiraBookmarks: (keys: string[]) =>
    request<{ items: { issue_key: string; state: HubJiraBookmarkState }[] }>(
      "/hub/enterprise/jira/bookmarks/check",
      { method: "POST", body: JSON.stringify({ issue_keys: keys }) },
    ),
  removeJiraBookmarks: (keys: string[]) =>
    request<void>("/hub/enterprise/jira/bookmarks/remove", {
      method: "POST",
      body: JSON.stringify({ issue_keys: keys }),
    }),
  getOverview: () => request<HubOverview>("/hub/admin/overview"),
  listAuditEvents: (params: HubListParams & { action?: string } = {}) =>
    request<HubPage<HubAuditEvent>>(listPath("/hub/admin/audit", params)),
};
