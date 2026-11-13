"""AI review of a merge request before a human sees it, on your own model."""

import json
import re

from .httpclient import request_json

PROMPT = """You are reviewing a merge request a coding agent opened for ticket {key} before a human sees it. Be strict but fair: request changes only for real problems (does not meet the acceptance criteria, broken or unsafe code, secrets, pushes outside the ticket's scope, missing tests the repo expects).{rules}

TICKET:
{ticket}

CI pipeline: {pipe}.

DIFF:
{diff}

Reply ONLY JSON: {{"verdict": "approve" | "changes", "summary": "<2-4 sentences for the human reviewer: what it does, risks, what to check>", "problems": ["<concrete change needed>", ...]}}"""


def extract_json(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def ask(cfg, prompt):
    """One completion against the user's endpoint: Anthropic Messages API or OpenAI-compatible (LiteLLM)."""
    if not (cfg.review_api_key and cfg.review_model):
        raise RuntimeError("review model or key not configured (board.review.model / API key)")
    if cfg.review_format == "openai":
        base = (cfg.review_base_url or "https://api.openai.com/v1").rstrip("/")
        j = request_json(
            "POST",
            f"{base}/chat/completions",
            {"Authorization": f"Bearer {cfg.review_api_key}"},
            {"model": cfg.review_model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 3000},
            timeout=120,
        )
        return j["choices"][0]["message"]["content"] or ""
    base = (cfg.review_base_url or "https://api.anthropic.com").rstrip("/")
    j = request_json(
        "POST",
        f"{base}/v1/messages",
        {"x-api-key": cfg.review_api_key, "anthropic-version": "2023-06-01"},
        {"model": cfg.review_model, "max_tokens": 3000, "messages": [{"role": "user", "content": prompt}]},
        timeout=120,
    )
    return "".join(b.get("text", "") for b in j.get("content", []))


def review(cfg, key, ticket, pipe, diff):
    """-> {verdict: approve|changes|unreviewed, summary, problems}. A review that did not happen is never an approval."""
    if not cfg.review_enabled:
        return {"verdict": "unreviewed", "summary": "AI review is switched off. It has only passed CI: review it fully yourself.", "problems": []}
    try:
        rules = f"\nAdditional rules:\n{cfg.review_rules}" if cfg.review_rules else ""
        out = ask(cfg, PROMPT.format(key=key, rules=rules, ticket=ticket, pipe=pipe, diff=(diff or "(empty)")[:40_000]))
        v = extract_json(out) or {}
        if v.get("verdict") in ("approve", "changes"):
            v["problems"] = [str(p) for p in v.get("problems") or []][:8]
            return v
        return {"verdict": "unreviewed", "summary": "The reviewer gave no usable verdict. It has only passed CI: review it fully yourself.", "problems": []}
    except Exception as e:
        return {
            "verdict": "unreviewed",
            "summary": f"The AI review could NOT run ({str(e)[:120]}). It has only passed CI: review it fully yourself.",
            "problems": [],
        }
