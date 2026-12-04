"""Configuration: environment variables only (the chart's ConfigMap and Secret provide them)."""

import os


def _int(env, k, d):
    try:
        return int(env.get(k) or d)
    except ValueError:
        return d


class Config:
    def __init__(self, env=None):
        e = os.environ if env is None else env
        self.db = e.get("BOARD_DB", "/data/board.db")
        self.port = _int(e, "BOARD_PORT", 8080)
        self.poll_seconds = _int(e, "BOARD_POLL_SECONDS", 60)
        self.admin_token = e.get("BOARD_ADMIN_TOKEN", "").strip()
        # With no BOARD_ADMIN_TOKEN, the board seeds its root token into this Secret on first start
        # (board.rootToken.mode=generate) and reads it back on every later start.
        self.root_token_secret = e.get("BOARD_ROOT_TOKEN_SECRET", "").strip()
        self.ui = e.get("BOARD_UI", "1") == "1"
        self.omnigent_url = e.get("OMNIGENT_URL", "http://omnigent")
        self.act_as = e.get("OMNIGENT_ACT_AS", "").strip()
        self.auth_mode = e.get("OMNIGENT_AUTH_MODE", "header")
        self.auth_header = e.get("OMNIGENT_AUTH_HEADER", "X-Forwarded-Email")
        self.session_secret = e.get("OMNIGENT_SESSION_SECRET", "").strip()
        self.agent_url = e.get("BOARD_AGENT_URL", "http://omnigent-sandbox-gw/board")
        self.git_provider = e.get("BOARD_GIT_PROVIDER", "gitlab")
        self.git_web = e.get("BOARD_GIT_WEB", "").strip()
        self.git_api = e.get("BOARD_GIT_API", "").strip()
        self.git_token = e.get("BOARD_GIT_TOKEN", "").strip()
        self.reviewer = e.get("BOARD_REVIEWER", "").strip()
        self.repo_allow = e.get("BOARD_REPO_ALLOW", "")
        self.repo_deny = e.get("BOARD_REPO_DENY", "")
        self.branch_prefix = e.get("BOARD_BRANCH_PREFIX", "feature/")
        # Harness for tickets that do not name one, and the LiteLLM model opencode runs with
        # (the runner image's opencode.json declares it from the same value).
        self.default_harness = e.get("BOARD_DEFAULT_HARNESS", "claude").strip() or "claude"
        # provider/model; a bare name is taken as a LiteLLM alias (litellm/<name>).
        m = e.get("BOARD_OPENCODE_MODEL", "").strip()
        self.opencode_model = m if not m or "/" in m else f"litellm/{m}"
        self.review_enabled = e.get("BOARD_REVIEW_ENABLED", "1") == "1"
        self.review_format = e.get("BOARD_REVIEW_FORMAT", "anthropic")
        self.review_base_url = e.get("BOARD_REVIEW_BASE_URL", "").strip()
        self.review_api_key = e.get("BOARD_REVIEW_API_KEY", "").strip()
        self.review_model = e.get("BOARD_REVIEW_MODEL", "").strip()
        self.review_rules = e.get("BOARD_REVIEW_RULES", "").strip()
        self.automerge = e.get("BOARD_AUTOMERGE", "0") == "1"
        self.gate_argo = e.get("BOARD_AUTOMERGE_GATE_ARGO", "0") == "1"
        self.argo_ns = e.get("BOARD_ARGO_NAMESPACE", "argocd")
        self.deploy_checks = e.get("BOARD_DEPLOY_CHECKS", "{}")
        self.deploy_wait_ms = _int(e, "BOARD_DEPLOY_WAIT_MS", 30 * 60_000)
        self.post_merge_ignore = [s.strip() for s in e.get("BOARD_POST_MERGE_IGNORE_JOBS", "").split(",") if s.strip()]
        self.post_merge_wait_ms = _int(e, "BOARD_POST_MERGE_WAIT_MS", 30 * 60_000)
        self.notify_webhook = e.get("BOARD_NOTIFY_WEBHOOK", "").strip()
        self.max_attempts = _int(e, "BOARD_MAX_ATTEMPTS", 3)
        self.max_running = _int(e, "BOARD_MAX_RUNNING", 2)
        self.per_repo = _int(e, "BOARD_PER_REPO", 1)
        self.max_cost_usd = _int(e, "BOARD_MAX_COST_USD", 5)
        self.run_timeout_ms = _int(e, "BOARD_RUN_TIMEOUT_MS", 180 * 60_000)
        self.start_timeout_ms = _int(e, "BOARD_START_TIMEOUT_MS", 20 * 60_000)
        self.claim_stale_ms = _int(e, "BOARD_CLAIM_STALE_MS", 120_000)
        self.ci_wait_ms = _int(e, "BOARD_CI_WAIT_MS", 60 * 60_000)
        self.max_infra_retries = _int(e, "BOARD_MAX_INFRA_RETRIES", 6)
        self.backoff_scale = float(e.get("BOARD_BACKOFF_SCALE") or 1)
