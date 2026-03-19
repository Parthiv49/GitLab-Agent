#!/usr/bin/env python3
"""
GitLab Tools — FastAPI Server (Enhanced)
Exposes every GitLab agent tool as a dedicated REST endpoint.
With enhanced query understanding and smart parameter handling.

Requirements:
    pip install fastapi uvicorn requests

Run:
    uvicorn gitlab_fastapi:app --host 0.0.0.0 --port 8000 --reload

Env vars:
    GITLAB_URL    = http://192.168.2.42
    GITLAB_TOKEN  = glpat-...
    OLLAMA_URL    = http://localhost:11434
    OLLAMA_MODEL  = llama3.1:8b
"""

import base64
import fnmatch
import json
import os
import random
import re
import threading as _thr
import time
import urllib.parse
from contextvars import ContextVar
from functools import wraps
from typing import Any, Dict, List, Optional, Union

import requests
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from pydantic import BaseModel, Field

# ── Per-request token: ContextVar (async) + threading.local (sync threadpool) ──
_request_token: ContextVar[str] = ContextVar("_request_token", default="")
_thread_token  = _thr.local()  # reliable for sync endpoints

# ════════════════════════════════════════════════════════════════════════════
#  PARAMETER ALIASES — alias → canonical  (matches reference CLI exactly)
# ════════════════════════════════════════════════════════════════════════════
PARAM_ALIASES = {
    # namespace / group
    "namespace_id":     "namespace",
    "group":            "namespace",
    "group_name":       "namespace",
    "group_path":       "namespace",
    "group_id":         "namespace",
    "in_group":         "namespace",
    "in_namespace":     "namespace",
    "owner":            "namespace",
    # project_id
    "project":          "project_id",
    "project_name":     "project_id",
    "repo":             "project_id",
    "repo_name":        "project_id",
    "repository":       "project_id",
    "repository_name":  "project_id",
    # issue_iid
    "issue":            "issue_iid",
    "issue_id":         "issue_iid",
    "issue_number":     "issue_iid",
    "iid":              "issue_iid",
    # mr_iid
    "mr":               "mr_iid",
    "mr_id":            "mr_iid",
    "merge_request_id": "mr_iid",
    "merge_request":    "mr_iid",
    "pr":               "mr_iid",
    "pr_id":            "mr_iid",
    # branch
    "branch_name":      "branch",
    "new_branch":       "branch",
    # commit_sha
    "commit":           "commit_sha",
    "sha":              "commit_sha",
    "commit_id":        "commit_sha",
    "commit_hash":      "commit_sha",
    # tag_name
    "tag":              "tag_name",
    # file_path
    "filename":         "file_path",
    "file":             "file_path",
    "filepath":         "file_path",
    # commit_message
    "msg":              "commit_message",
    "message":          "commit_message",
    "commit_msg":       "commit_message",
    # content
    "text":             "content",
    "body":             "content",
    "file_content":     "content",
    # url (webhooks)
    "hook_url":         "url",
    # query
    "search":           "query",
    "q":                "query",
    "find":             "query",
}

# ════════════════════════════════════════════════════════════════════════════
#  SMART DEFAULTS — (tool_name, param_name) → value_or_callable
#  Matches reference CLI exactly; callables receive the current params dict.
# ════════════════════════════════════════════════════════════════════════════
SMART_DEFAULTS = {
    ("create_or_update_file",  "content"):        "",
    ("create_or_update_file",  "commit_message"): lambda p: f"Add {p.get('file_path','file')}",
    ("delete_file",            "commit_message"): lambda p: f"Delete {p.get('file_path','file')}",
    ("create_branch",          "ref"):            "main",
    ("push_files",             "branch"):         "main",
    ("push_files",             "commit_message"): "Push files",
    ("delete_all_files",       "branch"):         "main",
    ("delete_all_files",       "commit_message"): "Delete all files",
    ("delete_files_by_pattern","branch"):         "main",
    ("list_all_files",         "branch"):         "main",
    ("list_all_files",         "path"):           "",
    ("list_commits",           "branch"):         "main",
    ("list_commits",           "per_page"):       20,
    ("get_file_contents",      "ref"):            "main",
    ("get_raw_file",           "ref"):            "main",
    ("get_file_blame",         "ref"):            "main",
    ("list_repository_tree",   "ref"):            "main",
    ("list_repository_tree",   "recursive"):      False,
    ("create_merge_request",   "target_branch"):  "main",
    ("trigger_pipeline",       "ref"):            "main",
    ("bulk_create_files",      "branch"):         "main",
    ("bulk_create_files",      "commit_message"): "Add files",
    ("clone_project_files",    "branch"):         "main",
    ("rename_file",            "branch"):         "main",
    ("copy_file",              "branch"):         "main",
    ("delete_all_branches_except", "keep_branch"):"main",
    ("create_repository",      "visibility"):     "private",
    ("create_repository",      "initialize_with_readme"): True,
    ("create_snippet",         "visibility"):     "private",
    ("add_member",             "access_level"):   30,
    ("create_label",           "color"):          "#428BCA",
    ("list_issues",            "state"):          "opened",
    ("list_merge_requests",    "state"):          "opened",
    ("list_pipelines",         "per_page"):       10,
}

# ════════════════════════════════════════════════════════════════════════════
#  TOOL NAME ALIASES — Map alternate/old names to canonical tool names
# ════════════════════════════════════════════════════════════════════════════
TOOL_NAME_ALIASES = {
    # File tools
    "list_files": "list_all_files",
    "list_file": "list_all_files",
    "list_repository_files": "list_all_files",
    "get_files": "list_all_files",
    "ls": "list_all_files",
    "list_tree": "list_repository_tree",
    "get_tree": "list_repository_tree",
    "tree": "list_repository_tree",
    "get_file": "get_file_contents",
    "read_file": "get_file_contents",
    "cat": "get_file_contents",
    "file_contents": "get_file_contents",
    "update_file": "create_or_update_file",
    "create_file": "create_or_update_file",
    "write_file": "create_or_update_file",
    "edit_file": "create_or_update_file",
    "remove_file": "delete_file",
    "rm": "delete_file",
    
    # Project tools
    "list_projects": "list_all_repos",
    "list_repos": "list_all_repos",
    "list_repositories": "list_all_repos",
    "get_all_projects": "list_all_repos",
    "search_projects": "search_repositories",
    "find_project": "search_repositories",
    "search_repos": "search_repositories",
    "get_project": "get_project_info",
    "get_repo": "get_project_info",
    "project_info": "get_project_info",
    "repo_info": "get_project_info",
    "create_repo": "create_repository",
    "create_project": "create_repository",
    "new_repo": "create_repository",
    "delete_repo": "delete_repository",
    "delete_project": "delete_repository",
    "remove_project": "delete_repository",
    "rm_project": "delete_repository",
    
    # Branch tools
    "list_branch": "list_branches",
    "get_branches": "list_branches",
    "branches": "list_branches",
    "create_new_branch": "create_branch",
    "new_branch": "create_branch",
    "remove_branch": "delete_branch",
    "delete_branches": "delete_branch",
    "protect": "protect_branch",
    "unprotect": "unprotect_branch",
    
    # Issue tools
    "list_issue": "list_issues",
    "get_issues": "list_issues",
    "issues": "list_issues",
    "add_issue": "create_issue",
    "new_issue": "create_issue",
    "open_issue": "create_issue",
    "close_issues": "close_issue",
    "resolve_issue": "close_issue",
    "reopen_issue": "reopen_issue",
    
    # MR tools
    "list_mr": "list_merge_requests",
    "list_mrs": "list_merge_requests",
    "list_pull_requests": "list_merge_requests",
    "mrs": "list_merge_requests",
    "prs": "list_merge_requests",
    "create_mr": "create_merge_request",
    "create_pr": "create_merge_request",
    "new_mr": "create_merge_request",
    "merge_mr": "merge_merge_request",
    "merge_pr": "merge_merge_request",
    "merge_request": "merge_merge_request",
    "close_mr": "close_merge_request",
    "close_pr": "close_merge_request",
    "reopen_mr": "reopen_merge_request",
    
    # Pipeline tools
    "list_pipeline": "list_pipelines",
    "pipelines": "list_pipelines",
    "run_pipeline": "trigger_pipeline",
    "start_pipeline": "trigger_pipeline",
    "execute_pipeline": "trigger_pipeline",
    "retry": "retry_pipeline",
    "cancel": "cancel_pipeline",
    
    # Commit tools
    "list_commit": "list_commits",
    "get_commits": "list_commits",
    "commits": "list_commits",
    "log": "list_commits",
    "history": "list_commits",
    
    # Tag tools
    "list_tag": "list_tags",
    "get_tags": "list_tags",
    "tags": "list_tags",
    "versions": "list_tags",
    
    # Member tools
    "list_member": "list_members",
    "get_members": "list_members",
    "members": "list_members",
    "team": "list_members",
    "add_user": "add_member",
    "invite": "add_member",
    "remove_user": "remove_member",
    "kick": "remove_member",
    
    # Label tools
    "labels": "list_labels",
    "tags": "list_labels",
    
    # Milestone tools
    "milestones": "list_milestones",
    "milestone": "list_milestones",
    
    # Release tools
    "releases": "list_releases",
    "release": "list_releases",
    
    # Webhook tools
    "hooks": "list_webhooks",
    "hook": "list_webhooks",
    
    # User tools
    "whoami": "get_current_user",
    "current_user": "get_current_user",
    "me": "get_current_user",
    "verify_token": "check_token",
    "token_info": "check_token",
    
    # Snippet tools
    "snippets": "list_snippets",
    "snippet": "list_snippets",
}

# Tools where "name" should NOT be aliased to "project_id"
NAME_IS_NOT_PROJECT_ID = {
    "create_repository", "create_group", "create_label", "create_release",
    "create_milestone", "create_tag", "create_snippet", "add_ssh_key", "create_webhook",
    "create_issue", "create_merge_request", "create_branch", "create_or_update_file",
    "fork_repository",
}

# Tools where a generic user-supplied "path" should be interpreted as a repo file path.
# Keep this narrow so tools like fork_repository can use their own destination path.
PATH_IS_FILE_PATH_TOOLS = {
    "get_file_contents", "get_raw_file", "get_file_blame", "create_or_update_file",
    "delete_file", "rename_file", "copy_file", "delete_files_by_pattern",
}

# Tools that take NO project-level parameters — never inject project_id, never run
# param resolution on them. Any stray args the LLM passes are stripped/ignored.
NO_PARAM_TOOLS = {
    "restore_all_projects",
    "delete_all_repositories",
    "list_all_repos",
    "list_projects",
    "list_groups",
    "list_users",
    "get_current_user",
    "check_token",
    "list_deleted_projects",
}


def resolve_tool_name(name: str) -> str:
    """Resolve tool name alias to canonical name."""
    return TOOL_NAME_ALIASES.get(name, name)


def normalize_params(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize parameter names using alias map — matches reference CLI exactly."""
    normalized: Dict[str, Any] = {}
    for k, v in params.items():
        canon = PARAM_ALIASES.get(k, k)
        if k == "path" and tool_name in PATH_IS_FILE_PATH_TOOLS:
            canon = "file_path"
        # "name" should never become project_id for creation tools
        if k == "name" and tool_name in NAME_IS_NOT_PROJECT_ID:
            canon = "name"
        # Only map to canonical if the canonical key isn't already present
        if canon not in params:
            normalized[canon] = v
        else:
            normalized[k] = v

    # Fallback: if project_id required but missing, try common keys
    # Skip entirely for tools that never need a project_id
    tool_needs_pid = any(
        x in str(params) for x in ("project_id",)
    )
    if "project_id" not in normalized and tool_name not in NAME_IS_NOT_PROJECT_ID and tool_name not in NO_PARAM_TOOLS:
        for fallback in ("project", "repo", "repository", "project_name", "repo_name"):
            if fallback in params:
                normalized["project_id"] = params[fallback]
                break
        if "project_id" not in normalized and "name" in params:
            normalized["project_id"] = params["name"]

    # create_repository: if project_id crept in, rename it to name
    if tool_name == "create_repository":
        if "name" not in normalized and "project_id" in normalized:
            normalized["name"] = normalized.pop("project_id")

    return normalized


def apply_smart_defaults(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Apply smart defaults using tuple-keyed SMART_DEFAULTS — matches reference CLI."""
    result = dict(params)
    for (tname, pname), default in SMART_DEFAULTS.items():
        if tname == tool_name and pname not in result:
            result[pname] = default(result) if callable(default) else default
    return result

# ── Config ────────────────────────────────────────────────────────────────────
GITLAB_URL   = os.getenv("GITLAB_URL",   "http://192.168.2.42")
GITLAB_TOKEN = os.getenv("GITLAB_TOKEN", "")  # set via $env:GITLAB_TOKEN
OLLAMA_URL   = os.getenv(   "OLLAMA_URL",   "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
API_BASE     = f"{GITLAB_URL}/api/v4"

# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(
    title="GitLab Tools API",
    description="FastAPI wrapper for GitLab + Ollama AI agent.",
    version="3.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Pure ASGI token middleware (sets both ContextVar + threading.local) ───────
class _InjectTokenMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            token = headers.get(b"x-gitlab-token", b"").decode("utf-8")
            ctx = _request_token.set(token)
            _thread_token.value = token
            try:
                await self._app(scope, receive, send)
            finally:
                _request_token.reset(ctx)
                _thread_token.value = ""
        else:
            await self._app(scope, receive, send)

app.add_middleware(_InjectTokenMiddleware)


# ── Serve gitlab.html ─────────────────────────────────────────────────────────
@app.get("/", include_in_schema=False)
def serve_ui():
    for p in [
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "gitlab.html"),
        os.path.join(os.getcwd(), "gitlab.html"),
    ]:
        if os.path.exists(p):
            return FileResponse(p, media_type="text/html")
    raise HTTPException(status_code=500,
        detail="gitlab.html not found. Place it next to gitlab_fastapi.py")


# ── Health / status ───────────────────────────────────────────────────────────
@app.get("/health", tags=["System"])
def health():
    ollama_ok = False
    try:
        ollama_ok = requests.get(f"{OLLAMA_URL}/api/tags", timeout=2).ok
    except Exception:
        pass
    return {"status": "ok", "ollama_up": ollama_ok, "model": OLLAMA_MODEL,
            "gitlab_url": GITLAB_URL}


# ── Auth verify — reads token as Header directly, no ContextVar needed ────────
@app.get("/auth/verify", tags=["System"])
def auth_verify(x_gitlab_token: str = Header(default="")):
    """Token gate verification — called by the login screen."""
    token = x_gitlab_token or GITLAB_TOKEN
    if not token:
        raise HTTPException(status_code=401, detail="No token provided.")
    r = requests.get(
        f"{API_BASE}/user",
        headers={"PRIVATE-TOKEN": token, "Content-Type": "application/json"},
        timeout=10,
    )
    if not r.ok:
        raise HTTPException(status_code=r.status_code, detail="Invalid or expired token.")
    u = r.json()
    return {"username": u["username"], "name": u.get("name", u["username"]),
            "email": u.get("email", "")}


# ── Ollama proxy — LAN devices never hit Ollama directly ─────────────────────
class DeleteMultipleRequest(BaseModel):
    project_ids: str


class _OllamaReq(BaseModel):
    model: str = ""
    messages: list = []
    tools: list = []
    stream: bool = False
    keep_alive: int = -1
    options: dict = {}

@app.post("/ollama/chat", tags=["System"])
def ollama_chat_proxy(body: _OllamaReq):
    payload = body.dict()
    if not payload["model"]:
        payload["model"] = OLLAMA_MODEL
    if body.stream:
        def _gen():
            with requests.post(f"{OLLAMA_URL}/api/chat",
                               json=payload, stream=True, timeout=180) as r:
                for chunk in r.iter_content(chunk_size=None):
                    yield chunk
        return StreamingResponse(_gen(), media_type="application/x-ndjson")
    r = requests.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=180)
    if not r.ok:
        raise HTTPException(status_code=r.status_code,
                            detail=f"Ollama error: {r.text[:200]}")
    return r.json()




# ════════════════════════════════════════════════════════════════════════════
#  GitLab REST helpers
# ════════════════════════════════════════════════════════════════════════════
def gl_headers() -> Dict[str, str]:
    # threading.local first (sync threads), ContextVar second (async), env var last
    token = getattr(_thread_token, "value", "") or _request_token.get() or GITLAB_TOKEN
    if not token:
        raise HTTPException(status_code=401,
            detail="No GitLab token. Pass X-GitLab-Token header or set GITLAB_TOKEN env var.")
    return {"PRIVATE-TOKEN": token, "Content-Type": "application/json"}


def _friendly_403(detail: str) -> str:
    """Detailed 403 hints — matches reference CLI exactly."""
    detail_lower = detail.lower()
    if "limit" in detail_lower and "project" in detail_lower:
        return (
            f"{detail}\n"
            "  HOW TO FIX (project limit):\n"
            "    Personal namespace limit reached. Two solutions:\n"
            "    1) Create in a GROUP: say 'create repo X in group GROUP_NAME'\n"
            "       The namespace= param bypasses personal project limits.\n"
            "    2) Ask admin: Admin Area > Users > [you] > Edit > Projects limit -> 100"
        )
    return (
        f"{detail}\n"
        "  HOW TO FIX: Recreate token with 'api' scope, or check group membership."
    )


def _friendly_error(r: requests.Response) -> str:
    hints = {
        401: "Token invalid/expired. Go to GitLab > User Settings > Access Tokens and create a new one with 'api' scope.",
        404: "Resource not found. Check the project name, branch, or file path.",
        409: "Conflict — resource already exists.",
        422: "GitLab rejected the request (duplicate name, invalid ref, or bad data).",
        500: "GitLab server error — try again later.",
    }
    try:
        body   = r.json()
        detail = body.get("message", body.get("error", str(body)))
        if isinstance(detail, list):
            detail = "; ".join(detail)
        detail = str(detail)[:300]
    except Exception:
        detail = r.text[:300]
    if r.status_code == 403:
        return f"GitLab error 403: {_friendly_403(detail)}"
    # 404 "Project Not Found" on a write/delete request almost always means
    # the token lacks write permissions — GitLab returns 404 (not 403) on
    # destructive operations to avoid leaking resource existence to users who
    # don't have write access. Override the generic hint in that case.
    if r.status_code == 404 and "project not found" in detail.lower():
        msg = f"GitLab error 404: {detail}"
        msg += (
            " | HOW TO FIX: GitLab hides projects from users who lack write access by "
            "returning 404 instead of 403. Check that: (1) your token was created with "
            "the full 'api' scope (not just 'read_api' or 'read_repository'), and "
            "(2) the token owner has at least Developer role on this project. "
            "You can verify at GitLab > User Settings > Access Tokens."
        )
        return msg
    msg  = f"GitLab error {r.status_code}: {detail}"
    hint = hints.get(r.status_code)
    if hint:
        msg += f" | HOW TO FIX: {hint}"
    return msg


def _raise(r: requests.Response):
    if not r.ok:
        raise HTTPException(status_code=r.status_code, detail=_friendly_error(r))


# ════════════════════════════════════════════════════════════════════════════
#  RETRY LOGIC — Exponential backoff for transient failures
# ════════════════════════════════════════════════════════════════════════════
# Status codes that should trigger a retry
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

def retry_on_transient_error(max_retries: int = 3, base_delay: float = 1.0, max_delay: float = 10.0):
    """
    Decorator that retries a function on transient HTTP errors.
    Uses exponential backoff with jitter.
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_exception = None
            for attempt in range(max_retries):
                try:
                    return func(*args, **kwargs)
                except HTTPException as e:
                    # Don't retry client errors (4xx except 429)
                    if e.status_code not in RETRYABLE_STATUS_CODES:
                        raise
                    last_exception = e
                    if attempt < max_retries - 1:
                        # Calculate delay with exponential backoff and jitter
                        delay = min(base_delay * (2 ** attempt), max_delay)
                        delay = delay * (0.5 + random.random())  # Add jitter
                        time.sleep(delay)
                except requests.exceptions.RequestException as e:
                    last_exception = e
                    if attempt < max_retries - 1:
                        delay = min(base_delay * (2 ** attempt), max_delay)
                        delay = delay * (0.5 + random.random())
                        time.sleep(delay)
                    else:
                        raise
            # All retries exhausted
            raise last_exception
        return wrapper
    return decorator


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_get(path: str, params: Optional[Dict] = None) -> Any:
    r = requests.get(f"{API_BASE}{path}", headers=gl_headers(), params=params, timeout=15)
    _raise(r)
    return r.json()


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_post(path: str, payload: Optional[Dict] = None) -> Any:
    r = requests.post(f"{API_BASE}{path}", headers=gl_headers(), json=payload or {}, timeout=15)
    _raise(r)
    return r.json()


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_put(path: str, payload: Dict) -> Any:
    r = requests.put(f"{API_BASE}{path}", headers=gl_headers(), json=payload, timeout=15)
    _raise(r)
    return r.json()


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_patch(path: str, payload: Dict) -> Any:
    r = requests.patch(f"{API_BASE}{path}", headers=gl_headers(), json=payload, timeout=15)
    _raise(r)
    return r.json()


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_delete(path: str, params: Optional[Dict] = None) -> str:
    r = requests.delete(f"{API_BASE}{path}", headers=gl_headers(), params=params, timeout=15)
    _raise(r)
    return "Deleted successfully."


@retry_on_transient_error(max_retries=3, base_delay=1.0, max_delay=10.0)
def gl_delete_json(path: str, payload: Dict) -> str:
    r = requests.delete(f"{API_BASE}{path}", headers=gl_headers(), json=payload, timeout=15)
    _raise(r)
    return "Deleted successfully."


def enc(s: Any) -> str:
    return urllib.parse.quote(str(s), safe="")


def resolve_project(project_id: str) -> str:
    pid = str(project_id).strip()
    # Defensive: strip any path suffix that crept in due to greedy route matching
    # e.g. "61/branches" → "61", "group/project/branches/main" → "group/project"
    for suffix in ["/branches", "/commits", "/files", "/issues", "/merge_requests",
                   "/pipelines", "/members", "/labels", "/milestones", "/tags",
                   "/releases", "/hooks", "/snippets", "/deploy_keys", "/repository"]:
        if "/" in pid and pid.endswith(suffix.lstrip("/")):
            pid = pid[:pid.rfind("/")]
    if pid.isdigit() or "/" in pid:
        return enc(pid)
    results = gl_get("/projects", {"search": pid, "membership": "true", "per_page": 10})
    if not results:
        raise HTTPException(status_code=404, detail=f"No project found matching '{pid}'.")
    name_lower = pid.lower()
    for p in results:
        if p["path"].lower() == name_lower or p["name"].lower() == name_lower:
            return str(p["id"])
    return str(results[0]["id"])


def delete_project_via_gitlab(project_id: str, permanently_remove: bool = False) -> Dict[str, Any]:
    """
    Delete a GitLab project.

    Two-step permanent deletion for CE instances
    ─────────────────────────────────────────────
    On GitLab CE with a retention period configured, a single DELETE only
    soft-deletes the project and renames it (e.g. "test1" → "test1-deleted-94").

    To permanently delete we must:
      Step 1 — DELETE /projects/:id              (soft-delete / marks for deletion)
      Step 2 — Re-fetch to get the RENAMED path  (e.g. "testin_ai/test1-deleted-94")
      Step 3 — DELETE /projects/:id?permanently_remove=true&full_path=<renamed_path>

    The full_path in Step 3 MUST be the post-rename path, not the original name.
    Passing the original name is the silent failure we previously had.
    """
    resolved_id = resolve_project(project_id)
    project = gl_get(f"/projects/{resolved_id}")
    original_path = project.get("path_with_namespace") or str(project_id)

    def marked_for_deletion_on(data: Dict[str, Any]) -> Optional[str]:
        return data.get("marked_for_deletion_on") or data.get("marked_for_deletion_at")

    def step2_permanent_delete(current_full_path: str) -> Dict[str, Any]:
        """
        Step 2 of two-step permanent deletion.
        Calls DELETE with permanently_remove=true using the CURRENT (possibly renamed) path.
        Falls back gracefully if the instance doesn't support it.
        """
        r = requests.delete(
            f"{API_BASE}/projects/{resolved_id}",
            headers=gl_headers(),
            params={"permanently_remove": "true", "full_path": current_full_path},
            timeout=15,
        )
        if r.status_code in (200, 202, 204):
            # Verify it's actually gone (not just another soft-delete)
            try:
                still_there = gl_get(f"/projects/{resolved_id}")
                if marked_for_deletion_on(still_there):
                    # Still soft-deleted — permanent param was ignored (CE limitation)
                    return {
                        "path": original_path,
                        "renamed_to": current_full_path,
                        "status": "scheduled_for_deletion",
                        "detail": (
                            f"Project '{original_path}' (now '{current_full_path}') is soft-deleted "
                            f"and scheduled for automatic permanent removal. "
                            f"To enable instant permanent deletion on this GitLab CE instance, "
                            f"set Admin > Settings > General > 'Deletion adjourned period' to 0 days."
                        ),
                        "warning": "permanent_deletion_unavailable_on_ce",
                    }
                # Gone without 404 — successfully deleted
                return {
                    "path": original_path,
                    "status": "permanently_removed",
                    "detail": f"Project '{original_path}' permanently removed.",
                }
            except HTTPException as hx:
                if hx.status_code == 404:
                    # 404 = confirmed gone
                    return {
                        "path": original_path,
                        "status": "permanently_removed",
                        "detail": f"Project '{original_path}' permanently removed.",
                    }
                raise
        else:
            # permanent_remove param rejected by GitLab CE — graceful fallback
            return {
                "path": original_path,
                "renamed_to": current_full_path,
                "status": "scheduled_for_deletion",
                "detail": (
                    f"Project '{original_path}' (now '{current_full_path}') is soft-deleted "
                    f"and scheduled for automatic permanent removal. "
                    f"GitLab rejected the permanent deletion request (HTTP {r.status_code}). "
                    f"To enable instant permanent deletion on this GitLab CE instance, "
                    f"set Admin > Settings > General > 'Deletion adjourned period' to 0 days."
                ),
                "warning": "permanent_deletion_unavailable_on_ce",
            }

    # ── Already soft-deleted? ────────────────────────────────────────────────
    marked_on = marked_for_deletion_on(project)
    if marked_on:
        if permanently_remove:
            # Use the current (already renamed) path for the permanent delete call
            return step2_permanent_delete(original_path)
        return {
            "path": original_path,
            "status": "scheduled_for_deletion",
            "detail": (
                f"Project '{original_path}' is already marked for deletion and scheduled for "
                f"permanent removal on {marked_on}."
            ),
        }

    # ── Step 1: Soft-delete (initial DELETE) ────────────────────────────────
    r1 = requests.delete(f"{API_BASE}/projects/{resolved_id}", headers=gl_headers(), timeout=15)
    _raise(r1)

    # ── Check if Step 1 already hard-deleted (retention period = 0) ─────────
    try:
        refreshed = gl_get(f"/projects/{resolved_id}")
    except HTTPException as exc:
        if exc.status_code == 404:
            # Instantly gone — no step 2 needed
            return {
                "path": original_path,
                "status": "permanently_removed",
                "detail": f"Project '{original_path}' permanently removed.",
            }
        raise

    # ── Step 1 produced a soft-delete (project renamed by GitLab) ───────────
    marked_on = marked_for_deletion_on(refreshed)
    if not marked_on:
        # Somehow deleted without pending flag
        return {
            "path": original_path,
            "status": "deleted",
            "detail": f"Project '{original_path}' deleted.",
        }

    if not permanently_remove:
        return {
            "path": original_path,
            "status": "scheduled_for_deletion",
            "detail": (
                f"Project '{original_path}' marked for deletion and scheduled for "
                f"permanent removal on {marked_on}."
            ),
        }

    # ── Step 2: Permanent delete using the POST-RENAME full_path ────────────
    # CRITICAL: GitLab renames the project after soft-delete (e.g. test1 → test1-deleted-94).
    # The permanently_remove=true call MUST use the new renamed path, not the original.
    renamed_path = refreshed.get("path_with_namespace") or original_path
    return step2_permanent_delete(renamed_path)


# ════════════════════════════════════════════════════════════════════════════
#  Pydantic request models
# ════════════════════════════════════════════════════════════════════════════

class CreateRepositoryRequest(BaseModel):
    name: str
    description: str = ""
    visibility: str = Field("private", pattern="^(private|internal|public)$")
    namespace: Optional[str] = None
    initialize_with_readme: bool = True

class UpdateRepositoryRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    visibility: Optional[str] = None
    default_branch: Optional[str] = None

class TransferRepositoryRequest(BaseModel):
    new_namespace: str

class ForkRepositoryRequest(BaseModel):
    namespace: Optional[str] = None
    namespace_id: Optional[int] = None
    name: Optional[str] = None
    path: Optional[str] = None

class CreateOrUpdateFileRequest(BaseModel):
    file_path: str
    content: str
    commit_message: str
    branch: str = "main"
    previous_path: Optional[str] = None

class DeleteFileRequest(BaseModel):
    file_path: str
    commit_message: str
    branch: str = "main"

class PushFileItem(BaseModel):
    file_path: str
    content: Optional[str] = ""
    action: str = Field("create", pattern="^(create|update|delete|move)$")
    previous_path: Optional[str] = None

class PushFilesRequest(BaseModel):
    branch: str
    commit_message: str
    files: List[PushFileItem]

class CreateBranchRequest(BaseModel):
    branch: str
    ref: str = "main"

class ProtectBranchRequest(BaseModel):
    branch: str
    push_access: int = 40
    merge_access: int = 40

class CreateTagRequest(BaseModel):
    tag_name: str
    ref: str
    message: str = ""

class CreateIssueRequest(BaseModel):
    title: str
    description: str = ""
    labels: Optional[List[str]] = None
    assignee: Optional[str] = None
    assignee_ids: Optional[List[int]] = None
    milestone_id: Optional[int] = None

class UpdateIssueRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    labels: Optional[str] = None
    state: Optional[str] = None

class IssueCommentRequest(BaseModel):
    comment: str

class CreateMRRequest(BaseModel):
    title: str
    source_branch: str
    target_branch: str = "main"
    description: str = ""
    draft: bool = False
    allow_collaboration: bool = False

class UpdateMRRequest(BaseModel):
    state_event: Optional[str] = None   # "close" or "reopen"
    title: Optional[str] = None
    description: Optional[str] = None

class MergeRequest(BaseModel):
    delete_source: bool = False

class MRCommentRequest(BaseModel):
    comment: str

class AddMemberRequest(BaseModel):
    username: str
    access_level: int = Field(30, description="10=Guest 20=Reporter 30=Developer 40=Maintainer 50=Owner")

class UpdateMemberRoleRequest(BaseModel):
    access_level: int

class CreateLabelRequest(BaseModel):
    name: str
    color: str = "#428BCA"
    description: str = ""

class CreateMilestoneRequest(BaseModel):
    title: str
    description: str = ""
    due_date: Optional[str] = Field(None, description="YYYY-MM-DD")

class TriggerPipelineRequest(BaseModel):
    ref: str = "main"

class CreateReleaseRequest(BaseModel):
    tag_name: str
    name: str
    description: str
    ref: str = "main"

class AddWebhookRequest(BaseModel):
    url: str
    push: bool = True
    issues: bool = False
    mr: bool = False
    token: str = ""

class CreateSnippetRequest(BaseModel):
    title: str
    file_name: str
    content: str
    visibility: str = "private"

class CreateGroupRequest(BaseModel):
    name: str
    path: str
    description: str = ""
    visibility: str = "private"

class AddSSHKeyRequest(BaseModel):
    title: str
    key: str

class DeleteAllFilesRequest(BaseModel):
    branch: str = "main"
    commit_message: str = "Delete all files"

class DeleteByPatternRequest(BaseModel):
    pattern: str
    branch: str = "main"
    commit_message: Optional[str] = None

class RenameFileRequest(BaseModel):
    old_path: str
    new_path: str
    branch: str = "main"
    commit_message: Optional[str] = None

class CopyFileRequest(BaseModel):
    src_path: str
    dest_path: str
    branch: str = "main"
    commit_message: Optional[str] = None

class BulkFileItem(BaseModel):
    path: str
    content: str = ""

class BulkCreateFilesRequest(BaseModel):
    branch: str = "main"
    commit_message: str = "Add files"
    files_data: List[BulkFileItem]

class CloneProjectFilesRequest(BaseModel):
    src_project: str
    dest_project: str
    branch: str = "main"

class DeleteAllBranchesRequest(BaseModel):
    keep_branch: str = "main"

class CherryPickRequest(BaseModel):
    branch: str

class RevertCommitRequest(BaseModel):
    branch: str

class CloseAllIssuesRequest(BaseModel):
    pass


ACCESS_MAP = {10: "Guest", 20: "Reporter", 30: "Developer", 40: "Maintainer", 50: "Owner"}


# ════════════════════════════════════════════════════════════════════════════
#  PROJECTS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects", tags=["Projects"])
def list_all_repos(membership: bool = False, per_page: int = Query(100, le=100)):
    items = gl_get("/projects", {"membership": membership, "per_page": per_page, "min_access_level": 10})
    return [{"id": p["id"], "path": p["path_with_namespace"],
             "visibility": p.get("visibility"), "description": p.get("description", "")}
            for p in items]


@app.get("/projects/search", tags=["Projects"])
def search_repositories(query: str = Query(""), per_page: int = Query(20, le=100), page: int = 1):
    items = gl_get("/projects", {"search": query, "per_page": per_page, "page": page, "membership": "true"})
    return [{"id": p["id"], "path": p["path_with_namespace"], "description": p.get("description", "")} for p in items]


@app.post("/projects/clone-files", tags=["Repository"])
def clone_project_files(body: CloneProjectFilesRequest):
    src_pid  = resolve_project(body.src_project)
    dest_pid = resolve_project(body.dest_project)
    items    = gl_get(f"/projects/{src_pid}/repository/tree",
                      {"ref": body.branch, "recursive": True, "per_page": 100})
    files    = [i for i in items if i["type"] == "blob"]
    if not files:
        raise HTTPException(status_code=404, detail="Source project has no files.")
    actions  = []
    for f in files:
        fp  = enc(f["path"])
        r   = gl_get(f"/projects/{src_pid}/repository/files/{fp}", {"ref": body.branch})
        actions.append({"action": "create", "file_path": f["path"],
                        "content": base64.b64decode(r["content"]).decode(errors="replace")})
    r = gl_post(f"/projects/{dest_pid}/repository/commits",
                {"branch": body.branch,
                 "commit_message": f"Copy files from {body.src_project}",
                 "actions": actions})
    return {"commit": r["short_id"], "files_copied": len(actions)}


@app.get("/projects/deleted", tags=["Projects"])
def list_deleted_projects():
    """List all projects currently marked for deletion (soft-deleted, restorable)."""
    # Fetch all projects including pending deletion
    all_projects = gl_get("/projects", {
        "membership": False,
        "per_page": 100,
        "min_access_level": 40,  # need Maintainer+ to restore
    })
    deleted = []
    for p in all_projects:
        marked = p.get("marked_for_deletion_on") or p.get("marked_for_deletion_at")
        if marked:
            deleted.append({
                "id":         p["id"],
                "path":       p["path_with_namespace"],
                "name":       p["name"],
                "marked_on":  marked,
                "visibility": p.get("visibility"),
            })
    if not deleted:
        return {"message": "No soft-deleted projects found. All projects are active.", "projects": []}
    return {"count": len(deleted), "projects": deleted}



@app.post("/projects/restore-multiple", tags=["Projects"])
def restore_multiple_projects(body: DeleteMultipleRequest):
    """Restore multiple soft-deleted projects in one call. project_ids = comma-separated names/IDs."""
    names = [p.strip() for p in body.project_ids.split(",") if p.strip()]
    if not names:
        raise HTTPException(status_code=400, detail="No project IDs provided.")
    restored, failed = [], []
    for name in names:
        try:
            pid = resolve_project(name)
            r = requests.post(
                f"{API_BASE}/projects/{pid}/restore",
                headers=gl_headers(), timeout=15,
            )
            if r.ok:
                p = r.json()
                restored.append({
                    "path": p.get("path_with_namespace", name),
                    "status": "restored",
                    "web_url": p.get("web_url"),
                })
            else:
                failed.append({"path": name, "error": r.text[:100]})
        except Exception as e:
            failed.append({"path": name, "error": str(e)[:150]})
    return {
        "message": f"Processed {len(names)} project(s): {len(restored)} restored, {len(failed)} failed.",
        "restored_count": len(restored),
        "restored": restored,
        "failed": failed if failed else None,
    }


@app.post("/projects/delete-multiple", tags=["Projects"])
def delete_multiple_repositories(body: DeleteMultipleRequest, permanent: bool = Query(False)):
    """Delete multiple repositories in one call. project_ids = comma-separated names/IDs."""
    names = [p.strip() for p in body.project_ids.split(",") if p.strip()]
    if not names:
        raise HTTPException(status_code=400, detail="No project IDs provided.")
    deleted, failed = [], []
    for name in names:
        try:
            result = delete_project_via_gitlab(name, permanently_remove=permanent)
            deleted.append({"path": result.get("path", name), "status": result.get("status"), "detail": result.get("detail")})
        except Exception as e:
            failed.append({"path": name, "error": str(e)[:150]})
    return {
        "message": f"Processed {len(names)} project(s): {len(deleted)} succeeded, {len(failed)} failed.",
        "deleted": deleted,
        "failed": failed if failed else None,
    }



@app.post("/projects/restore-all", tags=["Projects"])
def restore_all_projects():
    """Restore ALL soft-deleted projects at once."""
    # First get all projects including ones pending deletion
    all_projects = gl_get("/projects", {
        "membership": False,
        "per_page": 100,
        "min_access_level": 40,
    })
    deleted = [p for p in all_projects
               if p.get("marked_for_deletion_on") or p.get("marked_for_deletion_at")]

    if not deleted:
        return {"message": "No soft-deleted projects found. Nothing to restore.", "restored": []}

    restored, failed = [], []
    for p in deleted:
        try:
            r = requests.post(
                f"{API_BASE}/projects/{p['id']}/restore",
                headers=gl_headers(), timeout=15,
            )
            if r.ok:
                restored.append(p.get("path_with_namespace", str(p["id"])))
            else:
                failed.append({"path": p.get("path_with_namespace"), "error": r.text[:100]})
        except Exception as e:
            failed.append({"path": p.get("path_with_namespace"), "error": str(e)})

    return {
        "message": f"Restored {len(restored)} project(s)." + (f" {len(failed)} failed." if failed else ""),
        "restored_count": len(restored),
        "restored": restored,
        "failed": failed if failed else None,
    }


# ════════════════════════════════════════════════════════════════════════════
#  CREATE MULTIPLE — bulk project creation
# ════════════════════════════════════════════════════════════════════════════

class CreateMultipleRequest(BaseModel):
    names: str  # comma-separated e.g. "test1,test2,test3"
    description: str = ""
    visibility: str = Field("private", pattern="^(private|internal|public)$")
    namespace: Optional[str] = None
    initialize_with_readme: bool = True


@app.post("/projects/create-multiple", tags=["Projects"], status_code=201)
def create_multiple_repos_endpoint(body: CreateMultipleRequest):
    """Create multiple repos in one API call. names = comma-separated e.g. test1,test2,test3"""
    names = [n.strip() for n in body.names.split(",") if n.strip()]
    if not names:
        raise HTTPException(status_code=400, detail="No project names provided.")
    created, failed = [], []
    for name in names:
        try:
            req = CreateRepositoryRequest(
                name=name,
                description=body.description,
                visibility=body.visibility,
                namespace=body.namespace,
                initialize_with_readme=body.initialize_with_readme,
            )
            result = create_repository(req)
            created.append(result)
        except HTTPException as e:
            failed.append({"name": name, "error": str(e.detail)[:200]})
        except Exception as e:
            failed.append({"name": name, "error": str(e)[:200]})
    return {
        "message": f"Processed {len(names)}: {len(created)} created, {len(failed)} failed.",
        "created_count": len(created),
        "created": created,
        "failed": failed if failed else None,
    }


@app.get("/projects/{project_id:path}/summary", tags=["Projects"])
def project_summary(project_id: str):
    pid     = resolve_project(project_id)
    p       = gl_get(f"/projects/{pid}")
    branches = gl_get(f"/projects/{pid}/repository/branches")
    commits  = gl_get(f"/projects/{pid}/repository/commits", {"per_page": 5})
    issues   = gl_get(f"/projects/{pid}/issues",             {"state": "opened", "per_page": 5})
    mrs      = gl_get(f"/projects/{pid}/merge_requests",     {"state": "opened", "per_page": 5})
    return {
        "project":          p["path_with_namespace"],
        "web_url":          p["web_url"],
        "visibility":       p.get("visibility"),
        "default_branch":   p.get("default_branch"),
        "branch_count":     len(branches),
        "open_issues":      p.get("open_issues_count", 0),
        "recent_commits":   [{"sha": c["short_id"], "date": c["authored_date"][:10],
                               "author": c["author_name"], "title": c["title"]} for c in commits],
        "open_issues_list": [{"iid": i["iid"], "title": i["title"]} for i in issues],
        "open_mrs":         [{"iid": m["iid"], "title": m["title"]} for m in mrs],
    }


@app.post("/projects", tags=["Projects"], status_code=201)
def create_repository(body: CreateRepositoryRequest):
    payload: Dict[str, Any] = {"name": body.name, "description": body.description,
                                "visibility": body.visibility,
                                "initialize_with_readme": body.initialize_with_readme}
    if body.namespace:
        ns = body.namespace.strip()
        namespace_id = None

        # 1. Already a numeric ID — use directly
        if ns.isdigit():
            namespace_id = int(ns)
        else:
            # 2. Search /namespaces — require exact path or full_path match
            try:
                ns_list = gl_get("/namespaces", {"search": ns, "per_page": 20})
                ns_lower = ns.lower()
                matched = next(
                    (n for n in ns_list
                     if n.get("path", "").lower() == ns_lower
                     or n.get("full_path", "").lower() == ns_lower),
                    ns_list[0] if ns_list else None
                )
                if matched:
                    namespace_id = matched["id"]
            except Exception:
                pass

            # 3. Fallback: search /groups directly
            if namespace_id is None:
                try:
                    groups = gl_get("/groups", {"search": ns, "per_page": 20})
                    ns_lower = ns.lower()
                    matched_group = next(
                        (g for g in groups
                         if g.get("path", "").lower() == ns_lower
                         or g.get("full_path", "").lower() == ns_lower
                         or g.get("name", "").lower() == ns_lower),
                        groups[0] if groups else None
                    )
                    if matched_group:
                        namespace_id = matched_group["id"]
                except Exception:
                    pass

        if namespace_id is None:
            raise HTTPException(
                status_code=404,
                detail=(f"Namespace/group '{ns}' not found. "
                        "Use list_groups to find the correct group path, then retry.")
            )
        payload["namespace_id"] = namespace_id

    r = gl_post("/projects", payload)
    return {"path": r["path_with_namespace"], "web_url": r["web_url"], "id": r["id"]}



def _resolve_fork_namespace(namespace, namespace_id):
    """Resolve namespace/group into a namespace_id for GitLab fork payload."""
    payload = {}
    if namespace_id:
        payload["namespace_id"] = namespace_id
    elif namespace:
        ns = namespace.strip()
        if ns.isdigit():
            payload["namespace_id"] = int(ns)
        else:
            ns_lower = ns.lower()
            resolved_ns_id = None
            try:
                groups = gl_get("/groups", {"search": ns, "per_page": 20})
                matched_group = next(
                    (g for g in groups
                     if g.get("path", "").lower() == ns_lower
                     or g.get("full_path", "").lower() == ns_lower
                     or g.get("name", "").lower() == ns_lower),
                    None
                )
                if matched_group:
                    try:
                        ns_list = gl_get("/namespaces", {"search": ns, "per_page": 20})
                        ns_match = next(
                            (n for n in ns_list
                             if n.get("kind") == "group" and (
                                 n.get("path", "").lower() == ns_lower or
                                 n.get("full_path", "").lower() == ns_lower)),
                            None
                        )
                        resolved_ns_id = ns_match["id"] if ns_match else matched_group["id"]
                    except Exception:
                        resolved_ns_id = matched_group["id"]
            except Exception:
                pass
            if resolved_ns_id is None:
                try:
                    ns_list = gl_get("/namespaces", {"search": ns, "per_page": 20})
                    matched = next(
                        (n for n in ns_list
                         if n.get("path", "").lower() == ns_lower
                         or n.get("full_path", "").lower() == ns_lower),
                        None
                    )
                    if matched:
                        resolved_ns_id = matched["id"]
                except Exception:
                    pass
            if resolved_ns_id is not None:
                payload["namespace_id"] = resolved_ns_id
            else:
                payload["namespace"] = ns
    return payload


@app.post("/projects/{project_id:path}/fork", tags=["Projects"])
def fork_repository(project_id: str, body: Optional[ForkRepositoryRequest] = None,
                    namespace: Optional[str] = None,
                    namespace_id: Optional[int] = None,
                    name: Optional[str] = None, path: Optional[str] = None):
    """
    Fork with full conflict resolution.
    - Pre-checks for an existing fork before attempting.
    - 409 = name/path conflict → auto-retries with -1..-5 suffixes.
    - 403 = real project quota / permission error → surfaces immediately.
    - GitLab never returns 409 for quota; only 403. The two are NOT conflated.
    """
    if body is not None:
        namespace = body.namespace if body.namespace is not None else namespace
        namespace_id = body.namespace_id if body.namespace_id is not None else namespace_id
        name = body.name if body.name is not None else name
        path = body.path if body.path is not None else path

    src_id = resolve_project(project_id)

    # ── Fetch source project name for fallback ───────────────────────────────
    try:
        src_info = gl_get(f"/projects/{enc(src_id)}")
        src_name = src_info.get("path") or src_info.get("name") or "fork"
    except Exception:
        src_name = "fork"

    # ── Pre-check: if user already has a fork, return it immediately ─────────
    # Strategy 1: list forks of this project and filter to ones we own
    try:
        forks_list = gl_get(f"/projects/{enc(src_id)}/forks", {"per_page": 50})
        try:
            me = gl_get("/user")
            my_id = me.get("id")
        except Exception:
            my_id = None
        owned = [f for f in forks_list
                 if my_id and f.get("namespace", {}).get("owner_id") == my_id
                 or f.get("owner", {}).get("id") == my_id
                 or f.get("namespace", {}).get("kind") == "user" and
                    f.get("namespace", {}).get("path") == (me.get("username") if my_id else None)]
        if owned:
            f = owned[0]
            return {
                "path": f["path_with_namespace"],
                "web_url": f["web_url"],
                "id": f["id"],
                "note": "Already forked — returning your existing fork.",
            }
    except Exception:
        pass  # not fatal; proceed with fork attempt

    # Strategy 2: search user's own projects for one forked from src_id
    try:
        user_projects = gl_get("/projects", {"owned": "true", "per_page": 100})
        for p in user_projects:
            ffp = p.get("forked_from_project")
            if ffp and str(ffp.get("id")) == str(src_id):
                return {
                    "path": p["path_with_namespace"],
                    "web_url": p["web_url"],
                    "id": p["id"],
                    "note": "Already forked — returning your existing fork.",
                }
    except Exception:
        pass  # proceed with fork attempt

    # ── Resolve namespace once ───────────────────────────────────────────────
    ns_payload = _resolve_fork_namespace(namespace, namespace_id)

    # ── Determine base name / path ───────────────────────────────────────────
    base_name     = name or src_name
    base_path_str = (path or re.sub(r"[^a-z0-9\-_.]", "-", base_name.lower()).strip("-")) or "fork"

    # ── Attempt fork, retry on 409 with -1 .. -5 suffix ─────────────────────
    last_err = ""
    for attempt in range(6):
        payload = dict(ns_payload)

        if attempt == 0:
            # Use caller-supplied name/path on first try
            if name:
                payload["name"] = name
                payload["path"] = path or base_path_str
            elif path:
                payload["path"] = path
            # If neither supplied: omit both → GitLab defaults to source name/path
        else:
            payload["name"] = f"{base_name}-{attempt}"
            payload["path"] = f"{base_path_str}-{attempt}"

        r = requests.post(
            f"{API_BASE}/projects/{enc(src_id)}/fork",
            headers=gl_headers(),
            json=payload,
            timeout=15,
        )

        # ── Success ──────────────────────────────────────────────────────────
        if r.ok:
            data   = r.json()
            result = {
                "path":    data["path_with_namespace"],
                "web_url": data["web_url"],
                "id":      data["id"],
            }
            if attempt > 0:
                result["note"] = (
                    f"Forked as '{data['path_with_namespace']}' "
                    f"('{base_name}' was already taken; auto-renamed to '{data['path']}')."
                )
            return result

        # ── 409 Conflict → name/path already taken, retry with suffix ────────
        # GitLab NEVER returns 409 for quota — that is always 403.
        if r.status_code == 409:
            try:
                body    = r.json()
                raw     = body.get("message") or body.get("error") or str(body)
                if isinstance(raw, list):
                    raw = "; ".join(str(m) for m in raw)
                last_err = str(raw)[:400]
            except Exception:
                last_err = r.text[:300]
            continue  # try next suffix

        # ── 403 → real quota / permission error (surface immediately) ─────────
        if r.status_code == 403:
            try:
                body   = r.json()
                detail = body.get("message") or body.get("error") or str(body)
                if isinstance(detail, list):
                    detail = "; ".join(str(m) for m in detail)
                detail = str(detail)[:400]
            except Exception:
                detail = r.text[:300]
            raise HTTPException(
                status_code=403,
                detail=(
                    f"Fork denied (403): {detail} | "
                    "HOW TO FIX: (1) Fork into a group namespace — "
                    "e.g. 'fork test2 into GROUP_NAME'. "
                    "(2) If project limit: Admin Area > Users > [you] > Edit > Projects limit."
                )
            )

        # ── Any other error: surface it ───────────────────────────────────────
        _raise(r)

    # ── All 6 attempts failed with 409 ───────────────────────────────────────
    raise HTTPException(
        status_code=409,
        detail=(
            f"Fork failed — '{base_name}' and variants -1 through -5 are all taken "
            f"in the target namespace. Last GitLab error: {last_err} | "
            "HOW TO FIX: Specify an explicit unique name, "
            "e.g. 'fork test2 as my-unique-fork-name'."
        )
    )

@app.post("/projects/{project_id:path}/archive", tags=["Projects"])
def archive_repository(project_id: str):
    r = gl_post(f"/projects/{resolve_project(project_id)}/archive")
    return {"detail": f"Archived '{r['path_with_namespace']}'."}


@app.post("/projects/{project_id:path}/unarchive", tags=["Projects"])
def unarchive_repository(project_id: str):
    r = gl_post(f"/projects/{resolve_project(project_id)}/unarchive")
    return {"detail": f"Unarchived '{r['path_with_namespace']}'."}


@app.post("/projects/{project_id:path}/star", tags=["Projects"])
def star_repository(project_id: str):
    r = gl_post(f"/projects/{resolve_project(project_id)}/star")
    return {"detail": f"Starred. Total stars: {r['star_count']}"}


@app.post("/projects/{project_id:path}/transfer", tags=["Projects"])
def transfer_repository(project_id: str, body: TransferRepositoryRequest):
    r = gl_put(f"/projects/{resolve_project(project_id)}/transfer", {"namespace": body.new_namespace})
    return {"path": r["path_with_namespace"]}


# ════════════════════════════════════════════════════════════════════════════
#  REPOSITORY FILES & TREE
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/tree", tags=["Repository"])
def list_repository_tree(project_id: str, path: str = "", ref: str = "main", recursive: bool = False):
    items = gl_get(f"/projects/{resolve_project(project_id)}/repository/tree",
                   {"path": path, "ref": ref, "recursive": recursive, "per_page": 100})
    return [{"name": i["name"], "path": i["path"], "type": i["type"]} for i in items]


@app.get("/projects/{project_id:path}/files/all", tags=["Repository"])
def list_all_files(project_id: str, branch: str = "main", path: str = ""):
    pid   = resolve_project(project_id)
    items = gl_get(f"/projects/{pid}/repository/tree",
                   {"ref": branch, "path": path, "recursive": True, "per_page": 100})
    return {"files": [i["path"] for i in items if i["type"] == "blob"],
            "dirs":  [i["path"] for i in items if i["type"] == "tree"]}


@app.get("/projects/{project_id:path}/files/blame", tags=["Repository"])
def get_file_blame(project_id: str, file_path: str, ref: str = "main"):
    pid   = resolve_project(project_id)
    fp    = enc(file_path)
    items = gl_get(f"/projects/{pid}/repository/files/{fp}/blame", {"ref": ref})
    result = []
    for b in items[:30]:
        c = b["commit"]
        result.append({
            "commit": c["short_id"],
            "author": c["author_name"],
            "date": c["authored_date"][:10],
            "lines": b.get("lines", [])
        })
    return {"file_path": file_path, "ref": ref, "blame": result}


@app.get("/projects/{project_id:path}/files/raw", tags=["Repository"], response_class=PlainTextResponse)
def get_raw_file(project_id: str, file_path: str, ref: str = "main"):
    pid = resolve_project(project_id)
    fp  = enc(file_path)
    r   = requests.get(f"{API_BASE}/projects/{pid}/repository/files/{fp}/raw",
                       headers=gl_headers(), params={"ref": ref}, timeout=15)
    _raise(r)
    return r.text


@app.get("/projects/{project_id:path}/files/content", tags=["Repository"])
def get_file_contents(project_id: str, file_path: str, ref: str = "main"):
    pid = resolve_project(project_id)
    fp  = enc(file_path)
    try:
        r       = gl_get(f"/projects/{pid}/repository/files/{fp}", {"ref": ref})
        content = base64.b64decode(r["content"]).decode(errors="replace")
        return {"file_path": r["file_path"], "branch": ref, "content": content}
    except HTTPException:
        items = gl_get(f"/projects/{pid}/repository/tree", {"path": file_path, "ref": ref})
        return {"type": "directory", "entries": items}


@app.get("/projects/{project_id:path}/repository/compare", tags=["Repository"])
def compare_branches(project_id: str, from_branch: str = Query(..., alias="from"),
                     to_branch: str = Query(..., alias="to")):
    pid = resolve_project(project_id)
    r   = gl_get(f"/projects/{pid}/repository/compare",
                 {"from": from_branch, "to": to_branch})
    commits = r.get("commits", [])
    diffs   = r.get("diffs", [])
    return {
        "from": from_branch, "to": to_branch,
        "commit_count": len(commits),
        "files_changed": len(diffs),
        "commits": [{"sha": c["short_id"], "author": c["author_name"], "title": c["title"]} for c in commits],
        "files": [{"path": d["new_path"],
                   "status": "new" if d.get("new_file") else ("deleted" if d.get("deleted_file") else "modified")}
                  for d in diffs]
    }


@app.post("/projects/{project_id:path}/files", tags=["Repository"], status_code=201)
def create_or_update_file(project_id: str, body: CreateOrUpdateFileRequest):
    pid = resolve_project(project_id)
    fp  = enc(body.file_path)
    # Handle move/rename via previous_path
    if body.previous_path:
        r = gl_post(f"/projects/{pid}/repository/commits", {
            "branch": body.branch, "commit_message": body.commit_message,
            "actions": [{"action": "move", "file_path": body.file_path,
                         "previous_path": body.previous_path, "content": body.content}]})
        return {"detail": f"Moved '{body.previous_path}' -> '{body.file_path}'", "commit": r["short_id"]}
    payload = {"branch": body.branch, "content": body.content, "commit_message": body.commit_message}
    # Check if file exists first — avoids 400 on wrong verb
    try:
        gl_get(f"/projects/{pid}/repository/files/{fp}", {"ref": body.branch})
        r = gl_put(f"/projects/{pid}/repository/files/{fp}", payload)
        return {"detail": f"Updated '{body.file_path}'", "commit": r.get("file_path", body.file_path)}
    except HTTPException:
        r = gl_post(f"/projects/{pid}/repository/files/{fp}", payload)
        return {"detail": f"Created '{body.file_path}'", "commit": r.get("file_path", body.file_path)}


@app.delete("/projects/{project_id:path}/files", tags=["Repository"])
def delete_file(project_id: str, body: DeleteFileRequest):
    pid = resolve_project(project_id)
    fp  = enc(body.file_path)
    gl_delete_json(f"/projects/{pid}/repository/files/{fp}",
                   {"branch": body.branch, "commit_message": body.commit_message})
    return {"detail": f"Deleted '{body.file_path}'."}


@app.post("/projects/{project_id:path}/files/push", tags=["Repository"])
def push_files(project_id: str, body: PushFilesRequest):
    pid     = resolve_project(project_id)
    actions = []
    for f in body.files:
        action_type = f.action
        a: Dict[str, Any] = {"action": action_type, "file_path": f.file_path}
        # Only include content for non-delete actions (matches CLI reference)
        if action_type != "delete":
            a["content"] = f.content if f.content is not None else ""
        if f.previous_path:
            a["previous_path"] = f.previous_path
        actions.append(a)
    r = gl_post(f"/projects/{pid}/repository/commits",
                {"branch": body.branch, "commit_message": body.commit_message, "actions": actions})
    return {"commit": r["short_id"], "files": len(actions)}


@app.post("/projects/{project_id:path}/files/rename", tags=["Repository"])
def rename_file(project_id: str, body: RenameFileRequest):
    pid = resolve_project(project_id)
    msg = body.commit_message or f"Rename {body.old_path} to {body.new_path}"
    r   = gl_post(f"/projects/{pid}/repository/commits", {
        "branch": body.branch, "commit_message": msg,
        "actions": [{"action": "move", "file_path": body.new_path, "previous_path": body.old_path}]})
    return {"commit": r["short_id"], "detail": f"Renamed '{body.old_path}' -> '{body.new_path}'"}


@app.post("/projects/{project_id:path}/files/copy", tags=["Repository"])
def copy_file(project_id: str, body: CopyFileRequest):
    pid     = resolve_project(project_id)
    fp      = enc(body.src_path)
    src     = gl_get(f"/projects/{pid}/repository/files/{fp}", {"ref": body.branch})
    content = base64.b64decode(src["content"]).decode(errors="replace")
    msg     = body.commit_message or f"Copy {body.src_path} to {body.dest_path}"
    dest_fp = enc(body.dest_path)
    r       = gl_post(f"/projects/{pid}/repository/files/{dest_fp}",
                      {"branch": body.branch, "content": content, "commit_message": msg})
    return {"detail": f"Copied '{body.src_path}' -> '{body.dest_path}'", "commit": r.get("file_path","")}


@app.delete("/projects/{project_id:path}/files/all", tags=["Repository"])
def delete_all_files(project_id: str, body: DeleteAllFilesRequest):
    pid   = resolve_project(project_id)
    items = gl_get(f"/projects/{pid}/repository/tree", {"ref": body.branch, "recursive": True, "per_page": 100})
    files = [i for i in items if i["type"] == "blob"]
    if not files:
        return {"detail": "No files to delete."}
    actions = [{"action": "delete", "file_path": f["path"]} for f in files]
    r = gl_post(f"/projects/{pid}/repository/commits",
                {"branch": body.branch, "commit_message": body.commit_message, "actions": actions})
    return {"commit": r["short_id"], "deleted": len(files)}


@app.delete("/projects/{project_id:path}/files/pattern", tags=["Repository"])
def delete_files_by_pattern(project_id: str, body: DeleteByPatternRequest):
    pid   = resolve_project(project_id)
    items = gl_get(f"/projects/{pid}/repository/tree", {"ref": body.branch, "recursive": True, "per_page": 100})
    files = [i["path"] for i in items if i["type"] == "blob" and fnmatch.fnmatch(i["path"], body.pattern)]
    if not files:
        return {"detail": f"No files matching '{body.pattern}'."}
    msg = body.commit_message or f"Delete files matching {body.pattern}"
    r = gl_post(f"/projects/{pid}/repository/commits",
                {"branch": body.branch, "commit_message": msg,
                 "actions": [{"action": "delete", "file_path": fp} for fp in files]})
    return {"commit": r["short_id"], "deleted": files}


@app.post("/projects/{project_id:path}/files/bulk-create", tags=["Repository"])
def bulk_create_files(project_id: str, body: BulkCreateFilesRequest):
    pid     = resolve_project(project_id)
    actions = [{"action": "create", "file_path": f.path, "content": f.content}
               for f in body.files_data]
    r = gl_post(f"/projects/{pid}/repository/commits",
                {"branch": body.branch, "commit_message": body.commit_message, "actions": actions})
    return {"commit": r["short_id"], "files_created": len(actions)}


# ════════════════════════════════════════════════════════════════════════════
#  BRANCHES
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/branches/protected", tags=["Branches"])
def list_protected_branches(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/protected_branches")
    return [{"name": b["name"],
             "push_access": b.get("push_access_levels", [{}])[0].get("access_level", 0),
             "merge_access": b.get("merge_access_levels", [{}])[0].get("access_level", 0)}
            for b in items]


@app.get("/projects/{project_id:path}/branches", tags=["Branches"])
def list_branches(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/repository/branches")
    return [{"name": b["name"], "protected": b.get("protected", False),
             "default": b.get("default", False),
             "commit": b["commit"]["short_id"] if b.get("commit") else None} for b in items]


@app.post("/projects/{project_id:path}/branches", tags=["Branches"], status_code=201)
def create_branch(project_id: str, body: CreateBranchRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/repository/branches",
                {"branch": body.branch, "ref": body.ref})
    return {"name": r["name"], "commit": r["commit"]["short_id"]}


@app.delete("/projects/{project_id:path}/branches/all", tags=["Branches"])
def delete_all_branches(project_id: str, body: DeleteAllBranchesRequest):
    pid     = resolve_project(project_id)
    items   = gl_get(f"/projects/{pid}/repository/branches")
    keep    = body.keep_branch.lower()
    deleted = []
    skipped = []
    for b in items:
        if b["name"].lower() == keep or b.get("default"):
            skipped.append(b["name"])
            continue
        try:
            gl_delete(f"/projects/{pid}/repository/branches/{enc(b['name'])}")
            deleted.append(b["name"])
        except Exception as e:
            skipped.append(f"{b['name']} (error: {e})")
    return {"deleted": deleted, "skipped": skipped}


@app.delete("/projects/{project_id:path}/branches/{branch}", tags=["Branches"])
def delete_branch(project_id: str, branch: str):
    gl_delete(f"/projects/{resolve_project(project_id)}/repository/branches/{enc(branch)}")
    return {"detail": f"Branch '{branch}' deleted."}


@app.post("/projects/{project_id:path}/branches/protect", tags=["Branches"])
def protect_branch(project_id: str, body: ProtectBranchRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/protected_branches",
                {"name": body.branch, "push_access_level": body.push_access,
                 "merge_access_level": body.merge_access})
    return {"name": r["name"]}


@app.delete("/projects/{project_id:path}/branches/protected/{branch}", tags=["Branches"])
def unprotect_branch(project_id: str, branch: str):
    gl_delete(f"/projects/{resolve_project(project_id)}/protected_branches/{enc(branch)}")
    return {"detail": f"Branch '{branch}' unprotected."}


# ════════════════════════════════════════════════════════════════════════════
#  COMMITS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/commits/{commit_sha}/diff", tags=["Commits"])
def get_commit_diff(project_id: str, commit_sha: str):
    pid   = resolve_project(project_id)
    items = gl_get(f"/projects/{pid}/repository/commits/{commit_sha}/diff")
    return {
        "sha": commit_sha,
        "files_changed": len(items),
        "diffs": [{"old_path": d["old_path"], "new_path": d["new_path"],
                   "status": "new" if d.get("new_file") else ("deleted" if d.get("deleted_file") else "modified"),
                   "diff": d.get("diff", "")[:2000]} for d in items]
    }


@app.post("/projects/{project_id:path}/commits/{commit_sha}/cherry-pick", tags=["Commits"])
def cherry_pick_commit(project_id: str, commit_sha: str, body: CherryPickRequest):
    pid = resolve_project(project_id)
    r   = gl_post(f"/projects/{pid}/repository/commits/{commit_sha}/cherry_pick",
                  {"branch": body.branch})
    return {"commit": r["short_id"], "detail": f"Cherry-picked {commit_sha} onto '{body.branch}'"}


@app.post("/projects/{project_id:path}/commits/{commit_sha}/revert", tags=["Commits"])
def revert_commit(project_id: str, commit_sha: str, body: RevertCommitRequest):
    pid = resolve_project(project_id)
    r   = gl_post(f"/projects/{pid}/repository/commits/{commit_sha}/revert",
                  {"branch": body.branch})
    return {"commit": r["short_id"], "detail": f"Reverted {commit_sha} on '{body.branch}'"}


@app.get("/projects/{project_id:path}/commits/{commit_sha}", tags=["Commits"])
def get_commit(project_id: str, commit_sha: str):
    pid = resolve_project(project_id)
    c   = gl_get(f"/projects/{pid}/repository/commits/{commit_sha}")
    return {
        "sha": c["id"], "short_id": c["short_id"],
        "author": c["author_name"], "email": c["author_email"],
        "date": c["authored_date"][:19],
        "message": c["message"],
        "stats": c.get("stats", {})
    }


@app.get("/projects/{project_id:path}/commits", tags=["Commits"])
def list_commits(project_id: str, branch: str = "", per_page: int = 20):
    pid = resolve_project(project_id)
    ref = branch
    if not ref:
        proj = gl_get(f"/projects/{pid}")
        ref  = proj.get("default_branch", "main")
    try:
        items = gl_get(f"/projects/{pid}/repository/commits", {"ref_name": ref, "per_page": per_page})
    except HTTPException as e:
        if e.status_code == 404 and ref == "main":
            proj  = gl_get(f"/projects/{pid}")
            ref   = proj.get("default_branch", "master")
            items = gl_get(f"/projects/{pid}/repository/commits", {"ref_name": ref, "per_page": per_page})
        else:
            raise
    return [{"sha": c["short_id"], "date": c["authored_date"][:10],
             "author": c["author_name"], "message": c["title"], "branch": ref} for c in items]


# ════════════════════════════════════════════════════════════════════════════
#  TAGS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/tags", tags=["Tags"])
def list_tags(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/repository/tags")
    return [{"name": t["name"], "commit": t["commit"]["short_id"] if t.get("commit") else None,
             "message": t.get("message", "")} for t in items]


@app.post("/projects/{project_id:path}/tags", tags=["Tags"], status_code=201)
def create_tag(project_id: str, body: CreateTagRequest):
    payload: Dict[str, Any] = {"tag_name": body.tag_name, "ref": body.ref}
    if body.message:
        payload["message"] = body.message
    r = gl_post(f"/projects/{resolve_project(project_id)}/repository/tags", payload)
    return {"name": r["name"], "commit": r["commit"]["short_id"]}


@app.delete("/projects/{project_id:path}/tags/{tag_name}", tags=["Tags"])
def delete_tag(project_id: str, tag_name: str):
    gl_delete(f"/projects/{resolve_project(project_id)}/repository/tags/{enc(tag_name)}")
    return {"detail": f"Tag '{tag_name}' deleted."}


# ════════════════════════════════════════════════════════════════════════════
#  ISSUES
# ════════════════════════════════════════════════════════════════════════════

@app.post("/projects/{project_id:path}/issues/close-all", tags=["Issues"])
def close_all_issues(project_id: str):
    pid   = resolve_project(project_id)
    items = gl_get(f"/projects/{pid}/issues", {"state": "opened", "per_page": 100})
    if not items:
        return {"detail": "No open issues found.", "closed": 0}
    closed = []
    for i in items:
        try:
            gl_put(f"/projects/{pid}/issues/{i['iid']}", {"state_event": "close"})
            closed.append({"iid": i["iid"], "title": i["title"]})
        except Exception:
            pass
    return {"closed": len(closed), "issues": closed}


@app.get("/projects/{project_id:path}/issues", tags=["Issues"])
def list_issues(project_id: str, state: str = "opened", per_page: int = 20):
    items = gl_get(f"/projects/{resolve_project(project_id)}/issues",
                   {"state": state, "per_page": per_page})
    return [{"iid": i["iid"], "title": i["title"], "state": i["state"],
             "labels": i.get("labels", []), "created_at": i.get("created_at", "")[:10]} for i in items]


@app.post("/projects/{project_id:path}/issues", tags=["Issues"], status_code=201)
def create_issue(project_id: str, body: CreateIssueRequest):
    pid: str = resolve_project(project_id)
    payload: Dict[str, Any] = {"title": body.title, "description": body.description}
    if body.labels:
        payload["labels"] = ",".join(body.labels) if isinstance(body.labels, list) else body.labels
    if body.assignee_ids:
        payload["assignee_ids"] = body.assignee_ids
    elif body.assignee:
        # Lookup user by username — matches CLI reference
        users = gl_get("/users", {"username": body.assignee, "per_page": 1})
        if users:
            payload["assignee_ids"] = [users[0]["id"]]
    if body.milestone_id:
        payload["milestone_id"] = body.milestone_id
    r = gl_post(f"/projects/{pid}/issues", payload)
    return {"iid": r["iid"], "title": r["title"], "web_url": r["web_url"]}


@app.get("/projects/{project_id:path}/issues/{issue_iid}/comments", tags=["Issues"])
def list_issue_comments(project_id: str, issue_iid: int):
    items = gl_get(f"/projects/{resolve_project(project_id)}/issues/{issue_iid}/notes")
    return [{"id": n["id"], "author": n["author"]["username"],
             "body": n["body"], "created_at": n.get("created_at", "")[:10]} for n in items]


@app.post("/projects/{project_id:path}/issues/{issue_iid}/comments", tags=["Issues"])
def add_issue_comment(project_id: str, issue_iid: int, body: IssueCommentRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/issues/{issue_iid}/notes",
                {"body": body.comment})
    return {"id": r["id"], "author": r["author"]["username"]}


@app.get("/projects/{project_id:path}/issues/{issue_iid}", tags=["Issues"])
def get_issue(project_id: str, issue_iid: int):
    i = gl_get(f"/projects/{resolve_project(project_id)}/issues/{issue_iid}")
    return {"iid": i["iid"], "title": i["title"], "state": i["state"],
            "author": i["author"]["username"], "labels": i.get("labels", []),
            "description": i.get("description", ""), "web_url": i["web_url"],
            "created_at": i.get("created_at", "")[:10]}


@app.patch("/projects/{project_id:path}/issues/{issue_iid}", tags=["Issues"])
def update_issue(project_id: str, issue_iid: int, body: UpdateIssueRequest):
    payload: Dict[str, Any] = {}
    if body.title:       payload["title"]       = body.title
    if body.description: payload["description"] = body.description
    if body.labels:      payload["labels"]      = body.labels
    if body.state:
        payload["state_event"] = "close" if body.state in ("close", "closed") else "reopen"
    r = gl_put(f"/projects/{resolve_project(project_id)}/issues/{issue_iid}", payload)
    return {"iid": r["iid"], "state": r["state"]}


@app.delete("/projects/{project_id:path}/issues/{issue_iid}", tags=["Issues"])
def delete_issue(project_id: str, issue_iid: int):
    gl_delete(f"/projects/{resolve_project(project_id)}/issues/{issue_iid}")
    return {"detail": f"Issue #{issue_iid} deleted."}


# ════════════════════════════════════════════════════════════════════════════
#  MERGE REQUESTS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/merge-requests", tags=["MergeRequests"])
def list_merge_requests(project_id: str, state: str = "opened"):
    items = gl_get(f"/projects/{resolve_project(project_id)}/merge_requests",
                   {"state": state, "per_page": 20})
    return [{"iid": m["iid"], "title": m["title"], "state": m["state"],
             "source": m.get("source_branch"), "target": m.get("target_branch")} for m in items]


@app.post("/projects/{project_id:path}/merge-requests", tags=["MergeRequests"], status_code=201)
def create_merge_request(project_id: str, body: CreateMRRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/merge_requests",
                {"title": body.title, "source_branch": body.source_branch,
                 "target_branch": body.target_branch, "description": body.description,
                 "draft": body.draft, "allow_collaboration": body.allow_collaboration})
    return {"iid": r["iid"], "title": r["title"], "web_url": r["web_url"]}


@app.get("/projects/{project_id:path}/merge-requests/{mr_iid}/changes", tags=["MergeRequests"])
def list_mr_changes(project_id: str, mr_iid: int):
    r     = gl_get(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}/changes")
    diffs = r.get("changes", [])
    return {
        "iid": mr_iid,
        "files_changed": len(diffs),
        "changes": [{"path": d["new_path"],
                     "status": "new" if d.get("new_file") else ("deleted" if d.get("deleted_file") else "modified")}
                    for d in diffs]
    }


@app.get("/projects/{project_id:path}/merge-requests/{mr_iid}/comments", tags=["MergeRequests"])
def list_mr_comments(project_id: str, mr_iid: int):
    items = gl_get(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}/notes")
    return [{"id": n["id"], "author": n["author"]["username"],
             "body": n["body"], "created_at": n.get("created_at", "")[:10]} for n in items]


@app.post("/projects/{project_id:path}/merge-requests/{mr_iid}/comments", tags=["MergeRequests"])
def add_mr_comment(project_id: str, mr_iid: int, body: MRCommentRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}/notes",
                {"body": body.comment})
    return {"id": r["id"]}


@app.put("/projects/{project_id:path}/merge-requests/{mr_iid}/merge", tags=["MergeRequests"])
def merge_merge_request(project_id: str, mr_iid: int, body: MergeRequest):
    r = gl_put(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}/merge",
               {"should_remove_source_branch": body.delete_source})
    return {"iid": r["iid"], "state": r["state"]}


@app.get("/projects/{project_id:path}/merge-requests/{mr_iid}", tags=["MergeRequests"])
def get_merge_request(project_id: str, mr_iid: int):
    m = gl_get(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}")
    return {"iid": m["iid"], "title": m["title"], "state": m["state"],
            "author": m["author"]["username"],
            "source_branch": m.get("source_branch"), "target_branch": m.get("target_branch"),
            "description": m.get("description", ""), "web_url": m["web_url"],
            "created_at": m.get("created_at", "")[:10]}


@app.patch("/projects/{project_id:path}/merge-requests/{mr_iid}", tags=["MergeRequests"])
def update_merge_request(project_id: str, mr_iid: int, body: UpdateMRRequest):
    payload: Dict[str, Any] = {}
    if body.title:       payload["title"]       = body.title
    if body.description: payload["description"] = body.description
    if body.state_event: payload["state_event"] = body.state_event
    r = gl_put(f"/projects/{resolve_project(project_id)}/merge_requests/{mr_iid}", payload)
    return {"iid": r["iid"], "state": r["state"]}


# ════════════════════════════════════════════════════════════════════════════
#  MEMBERS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/members", tags=["Members"])
def list_members(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/members")
    return [{"username": m["username"], "name": m["name"],
             "role": ACCESS_MAP.get(m.get("access_level", 0), "?")} for m in items]


@app.post("/projects/{project_id:path}/members", tags=["Members"], status_code=201)
def add_member(project_id: str, body: AddMemberRequest):
    users = gl_get("/users", {"username": body.username})
    if not users:
        raise HTTPException(status_code=404, detail=f"User '{body.username}' not found.")
    uid = users[0]["id"]
    r   = gl_post(f"/projects/{resolve_project(project_id)}/members",
                  {"user_id": uid, "access_level": body.access_level})
    return {"username": r["username"], "role": ACCESS_MAP.get(r.get("access_level", 0), "?")}


@app.patch("/projects/{project_id:path}/members/{username}", tags=["Members"])
def update_member_role(project_id: str, username: str, body: UpdateMemberRoleRequest):
    users = gl_get("/users", {"username": username})
    if not users:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found.")
    uid = users[0]["id"]
    r   = gl_put(f"/projects/{resolve_project(project_id)}/members/{uid}",
                 {"access_level": body.access_level})
    return {"username": r["username"], "role": ACCESS_MAP.get(r.get("access_level", 0), "?")}


@app.delete("/projects/{project_id:path}/members/{username}", tags=["Members"])
def remove_member(project_id: str, username: str):
    users = gl_get("/users", {"username": username})
    if not users:
        raise HTTPException(status_code=404, detail=f"User '{username}' not found.")
    uid = users[0]["id"]
    gl_delete(f"/projects/{resolve_project(project_id)}/members/{uid}")
    return {"detail": f"Removed '{username}'."}


# ════════════════════════════════════════════════════════════════════════════
#  LABELS & MILESTONES
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/labels", tags=["Labels"])
def list_labels(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/labels")
    return [{"id": l["id"], "name": l["name"], "color": l.get("color", "")} for l in items]


@app.post("/projects/{project_id:path}/labels", tags=["Labels"], status_code=201)
def create_label(project_id: str, body: CreateLabelRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/labels",
                {"name": body.name, "color": body.color, "description": body.description})
    return {"id": r["id"], "name": r["name"]}


@app.delete("/projects/{project_id:path}/labels/{label_name}", tags=["Labels"])
def delete_label(project_id: str, label_name: str):
    gl_delete(f"/projects/{resolve_project(project_id)}/labels/{enc(label_name)}")
    return {"detail": f"Label '{label_name}' deleted."}


@app.get("/projects/{project_id:path}/milestones", tags=["Milestones"])
def list_milestones(project_id: str, state: str = "active"):
    items = gl_get(f"/projects/{resolve_project(project_id)}/milestones", {"state": state})
    return [{"id": m["id"], "title": m["title"], "state": m["state"],
             "due_date": m.get("due_date", "")} for m in items]


@app.post("/projects/{project_id:path}/milestones", tags=["Milestones"], status_code=201)
def create_milestone(project_id: str, body: CreateMilestoneRequest):
    payload: Dict[str, Any] = {"title": body.title, "description": body.description}
    if body.due_date:
        payload["due_date"] = body.due_date
    r = gl_post(f"/projects/{resolve_project(project_id)}/milestones", payload)
    return {"id": r["id"], "title": r["title"]}


@app.patch("/projects/{project_id:path}/milestones/{milestone_id}", tags=["Milestones"])
def close_milestone(project_id: str, milestone_id: int, state_event: str = "close"):
    r = gl_put(f"/projects/{resolve_project(project_id)}/milestones/{milestone_id}",
               {"state_event": state_event})
    return {"id": r["id"], "title": r["title"], "state": r["state"]}


# ════════════════════════════════════════════════════════════════════════════
#  CI/CD PIPELINES & JOBS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/pipelines", tags=["Pipelines"])
def list_pipelines(project_id: str, per_page: int = 10):
    items = gl_get(f"/projects/{resolve_project(project_id)}/pipelines", {"per_page": per_page})
    return [{"id": p["id"], "status": p["status"], "ref": p["ref"],
             "created_at": p.get("created_at", "")[:10]} for p in items]


@app.post("/projects/{project_id:path}/pipelines", tags=["Pipelines"], status_code=201)
def trigger_pipeline(project_id: str, body: TriggerPipelineRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/pipeline", {"ref": body.ref})
    return {"id": r["id"], "status": r["status"]}


@app.get("/projects/{project_id:path}/pipelines/{pipeline_id}/jobs", tags=["Pipelines"])
def list_pipeline_jobs(project_id: str, pipeline_id: int):
    items = gl_get(f"/projects/{resolve_project(project_id)}/pipelines/{pipeline_id}/jobs")
    return [{"id": j["id"], "name": j["name"], "status": j["status"], "stage": j["stage"]} for j in items]


@app.post("/projects/{project_id:path}/pipelines/{pipeline_id}/retry", tags=["Pipelines"])
def retry_pipeline(project_id: str, pipeline_id: int):
    r = gl_post(f"/projects/{resolve_project(project_id)}/pipelines/{pipeline_id}/retry")
    return {"id": r["id"], "status": r["status"]}


@app.post("/projects/{project_id:path}/pipelines/{pipeline_id}/cancel", tags=["Pipelines"])
def cancel_pipeline(project_id: str, pipeline_id: int):
    r = gl_post(f"/projects/{resolve_project(project_id)}/pipelines/{pipeline_id}/cancel")
    return {"id": r["id"], "status": r["status"]}


@app.get("/projects/{project_id:path}/pipelines/{pipeline_id}", tags=["Pipelines"])
def get_pipeline(project_id: str, pipeline_id: int):
    p = gl_get(f"/projects/{resolve_project(project_id)}/pipelines/{pipeline_id}")
    return {"id": p["id"], "status": p["status"], "ref": p["ref"],
            "sha": p.get("sha", "")[:8], "duration": p.get("duration"),
            "created_at": p.get("created_at", "")[:19], "web_url": p.get("web_url", "")}


@app.delete("/projects/{project_id:path}/pipelines/{pipeline_id}", tags=["Pipelines"])
def delete_pipeline(project_id: str, pipeline_id: int):
    gl_delete(f"/projects/{resolve_project(project_id)}/pipelines/{pipeline_id}")
    return {"detail": f"Pipeline #{pipeline_id} deleted."}


# ════════════════════════════════════════════════════════════════════════════
#  RELEASES & WEBHOOKS & SNIPPETS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/projects/{project_id:path}/releases", tags=["Releases"])
def list_releases(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/releases")
    return [{"tag_name": r["tag_name"], "name": r["name"],
             "released_at": r.get("released_at", "")[:10]} for r in items]


@app.post("/projects/{project_id:path}/releases", tags=["Releases"], status_code=201)
def create_release(project_id: str, body: CreateReleaseRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/releases",
                {"tag_name": body.tag_name, "name": body.name,
                 "description": body.description, "ref": body.ref})
    return {"tag_name": r["tag_name"], "name": r["name"]}


@app.delete("/projects/{project_id:path}/releases/{tag_name}", tags=["Releases"])
def delete_release(project_id: str, tag_name: str):
    gl_delete(f"/projects/{resolve_project(project_id)}/releases/{enc(tag_name)}")
    return {"detail": f"Release for tag '{tag_name}' deleted."}


@app.get("/projects/{project_id:path}/webhooks", tags=["Webhooks"])
def list_webhooks(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/hooks")
    return [{"id": h["id"], "url": h["url"]} for h in items]


@app.post("/projects/{project_id:path}/webhooks", tags=["Webhooks"], status_code=201)
def add_webhook(project_id: str, body: AddWebhookRequest):
    payload: Dict[str, Any] = {"url": body.url, "push_events": body.push,
                                "issues_events": body.issues, "merge_requests_events": body.mr}
    if body.token:
        payload["token"] = body.token
    r = gl_post(f"/projects/{resolve_project(project_id)}/hooks", payload)
    return {"id": r["id"], "url": r["url"]}


@app.delete("/projects/{project_id:path}/webhooks/{hook_id}", tags=["Webhooks"])
def delete_webhook(project_id: str, hook_id: int):
    gl_delete(f"/projects/{resolve_project(project_id)}/hooks/{hook_id}")
    return {"detail": f"Webhook #{hook_id} deleted."}


@app.get("/projects/{project_id:path}/snippets", tags=["Snippets"])
def list_snippets(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/snippets")
    return [{"id": s["id"], "title": s["title"], "visibility": s.get("visibility", "")} for s in items]


@app.post("/projects/{project_id:path}/snippets", tags=["Snippets"], status_code=201)
def create_snippet(project_id: str, body: CreateSnippetRequest):
    r = gl_post(f"/projects/{resolve_project(project_id)}/snippets",
                {"title": body.title, "file_name": body.file_name,
                 "content": body.content, "visibility": body.visibility})
    return {"id": r["id"], "title": r["title"], "web_url": r["web_url"]}


@app.delete("/projects/{project_id:path}/snippets/{snippet_id}", tags=["Snippets"])
def delete_snippet(project_id: str, snippet_id: int):
    gl_delete(f"/projects/{resolve_project(project_id)}/snippets/{snippet_id}")
    return {"detail": f"Snippet #{snippet_id} deleted."}


@app.get("/projects/{project_id:path}/deploy-keys", tags=["SSH Keys"])
def list_deploy_keys(project_id: str):
    items = gl_get(f"/projects/{resolve_project(project_id)}/deploy_keys")
    return [{"id": k["id"], "title": k["title"], "can_push": k.get("can_push", False)} for k in items]


# ── catch-all: MUST be LAST among GET /projects/... routes ──────────────────
@app.get("/projects/{project_id:path}", tags=["Projects"])
def get_project_info(project_id: str):
    p = gl_get(f"/projects/{resolve_project(project_id)}")
    return {"id": p["id"], "path": p["path_with_namespace"], "visibility": p.get("visibility"),
            "description": p.get("description", ""), "default_branch": p.get("default_branch"),
            "web_url": p.get("web_url"), "open_issues": p.get("open_issues_count", 0)}


# ── CRITICAL: update_repository MUST be defined LAST among all PATCH /projects/... routes.
@app.patch("/projects/{project_id:path}", tags=["Projects"])
def update_repository(project_id: str, body: UpdateRepositoryRequest):
    payload = {k: v for k, v in body.model_dump().items() if v is not None}
    r = gl_put(f"/projects/{resolve_project(project_id)}", payload)
    return {"path": r["path_with_namespace"]}


# ── CRITICAL: delete_repository MUST be defined LAST among all DELETE /projects/... routes.
# FastAPI matches routes in definition order. {project_id:path} greedily consumes everything
# including sub-paths like "74/files", "74/branches/main" etc.
# Placing it last ensures all specific sub-routes (delete_file, delete_branch, etc.) match first.
@app.delete("/projects/{project_id:path}", tags=["Projects"])
def delete_repository(project_id: str, permanent: bool = Query(False)):
    # Extra guard: refuse if project_id looks like a sub-path (contains known sub-route segments)
    SUB_ROUTES = {"/files", "/branches", "/commits", "/issues", "/merge_requests",
                  "/pipelines", "/members", "/labels", "/milestones", "/tags",
                  "/releases", "/hooks", "/snippets", "/deploy", "/repository", "/archive",
                  "/unarchive", "/star", "/fork", "/transfer"}
    pid_clean = str(project_id).strip()
    for sub in SUB_ROUTES:
        if sub.lstrip("/") in pid_clean.split("/")[1:]:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Route not found: DELETE /projects/{pid_clean}")
    return delete_project_via_gitlab(project_id, permanently_remove=permanent)


# ════════════════════════════════════════════════════════════════════════════
#  GROUPS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/groups", tags=["Groups"])
def list_groups():
    items = gl_get("/groups", {"per_page": 30})
    return [{"id": g["id"], "full_path": g["full_path"],
             "description": g.get("description", "")} for g in items]


@app.post("/groups", tags=["Groups"], status_code=201)
def create_group(body: CreateGroupRequest):
    r = gl_post("/groups", {"name": body.name, "path": body.path,
                             "description": body.description, "visibility": body.visibility})
    return {"id": r["id"], "full_path": r["full_path"]}


@app.delete("/groups/{group_id}", tags=["Groups"])
def delete_group(group_id: str):
    gl_delete(f"/groups/{enc(group_id)}")
    return {"detail": f"Group '{group_id}' deleted."}


@app.get("/groups/{group_id}/members", tags=["Groups"])
def list_group_members(group_id: str):
    items = gl_get(f"/groups/{enc(group_id)}/members")
    return [{"username": m["username"], "name": m["name"],
             "role": ACCESS_MAP.get(m.get("access_level", 0), "?")} for m in items]


# ════════════════════════════════════════════════════════════════════════════
#  USERS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/users", tags=["Users"])
def list_users(search: str = ""):
    params: Dict[str, Any] = {"per_page": 20}
    if search:
        params["search"] = search
    items = gl_get("/users", params)
    return [{"id": u["id"], "username": u["username"], "name": u["name"],
             "state": u.get("state", "")} for u in items]


@app.get("/user/me", tags=["Users"])
def get_current_user():
    u = gl_get("/user")
    return {"username": u["username"], "name": u["name"],
            "email": u.get("email", ""), "state": u.get("state", ""),
            "is_admin": u.get("is_admin", False)}


@app.get("/user/token", tags=["Users"])
def check_token():
    r = requests.get(f"{API_BASE}/personal_access_tokens/self",
                     headers=gl_headers(), timeout=15)
    if r.status_code == 404:
        u = gl_get("/user")
        return {"valid": True, "username": u["username"],
                "note": "Scope details unavailable on this GitLab version."}
    _raise(r)
    t = r.json()
    return {
        "valid": True,
        "name": t.get("name", ""),
        "active": t.get("active", False),
        "scopes": t.get("scopes", []),
        "expires_at": t.get("expires_at") or "never",
        "warnings": (["Token is not active!"] if not t.get("active") else []) +
                    (["Missing 'api' scope — write operations will fail."]
                     if "api" not in t.get("scopes", []) else [])
    }


# ════════════════════════════════════════════════════════════════════════════
#  SSH KEYS
# ════════════════════════════════════════════════════════════════════════════

@app.get("/user/keys", tags=["SSH Keys"])
def list_ssh_keys():
    items = gl_get("/user/keys")
    return [{"id": k["id"], "title": k["title"],
             "created_at": k.get("created_at", "")[:10]} for k in items]


@app.post("/user/keys", tags=["SSH Keys"], status_code=201)
def add_ssh_key(body: AddSSHKeyRequest):
    r = gl_post("/user/keys", {"title": body.title, "key": body.key})
    return {"id": r["id"], "title": r["title"]}


@app.delete("/user/keys/{key_id}", tags=["SSH Keys"])
def delete_ssh_key(key_id: int):
    gl_delete(f"/user/keys/{key_id}")
    return {"detail": f"SSH key #{key_id} deleted."}


# ════════════════════════════════════════════════════════════════════════════
#  AGENT — Ollama proxy  (non-streaming + streaming variants)
# ════════════════════════════════════════════════════════════════════════════

class AgentChatRequest(BaseModel):
    messages:   List[Dict[str, Any]]
    model:      str = ""
    system:     str = ""
    max_tokens: int = 1024
    temperature: float = 0.05


def _build_ollama_payload(body: AgentChatRequest, stream: bool) -> tuple:
    model = body.model or OLLAMA_MODEL
    messages: List[Dict[str, Any]] = []
    if body.system:
        messages.append({"role": "system", "content": body.system})
    messages.extend(body.messages)
    payload: Dict[str, Any] = {
        "model":    model,
        "messages": messages,
        "stream":   stream,
        "options":  {
            "num_predict": body.max_tokens,
            "temperature": body.temperature,
            "repeat_penalty": 1.1,
        },
    }
    return model, payload


@app.post("/agent/chat", tags=["Agent"], summary="Proxy chat to local Ollama (non-streaming)")
def agent_chat(body: AgentChatRequest):
    model, payload = _build_ollama_payload(body, stream=False)
    try:
        r = requests.post(
            f"{OLLAMA_URL}/api/chat",
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=300,
        )
    except requests.exceptions.ConnectionError:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot reach Ollama at {OLLAMA_URL}. Start it with: ollama serve"
        )
    if not r.ok:
        try:
            detail = r.json()
        except Exception:
            detail = r.text[:400]
        raise HTTPException(status_code=r.status_code, detail=detail)
    data    = r.json()
    content = data.get("message", {}).get("content", "")
    return {"content": content, "model": model}


@app.post("/agent/chat/stream", tags=["Agent"], summary="Proxy chat to local Ollama (streaming NDJSON)")
def agent_chat_stream(body: AgentChatRequest):
    model, payload = _build_ollama_payload(body, stream=True)

    def generate():
        try:
            r = requests.post(
                f"{OLLAMA_URL}/api/chat",
                headers={"Content-Type": "application/json"},
                json=payload,
                stream=True,
                timeout=300,
            )
            if not r.ok:
                err = {"error": f"Ollama error {r.status_code}: {r.text[:200]}"}
                yield (json.dumps(err) + "\n").encode()
                return
            for raw_line in r.iter_lines():
                if raw_line:
                    yield raw_line + b"\n"
        except requests.exceptions.ConnectionError:
            err = {"error": f"Cannot reach Ollama at {OLLAMA_URL}. Run: ollama serve"}
            yield (json.dumps(err) + "\n").encode()
        except Exception as e:
            yield (json.dumps({"error": str(e)}) + "\n").encode()

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/agent/models", tags=["Agent"], summary="List available Ollama models")
def list_ollama_models():
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5)
        r.raise_for_status()
        models = [m["name"] for m in r.json().get("models", [])]
        return {"models": models, "current": OLLAMA_MODEL}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Ollama unavailable: {e}")


# (root GET / handled by serve_ui above)

# ════════════════════════════════════════════════════════════════════════════
#  ENHANCED AGENT — Intelligent query understanding and tool selection
# ════════════════════════════════════════════════════════════════════════════

class EnhancedAgentRequest(BaseModel):
    messages:   List[Dict[str, Any]]
    model:      str = ""
    system:     str = ""
    max_tokens: int = 1024
    temperature: float = 0.05


# Enhanced system prompt for better query understanding
ENHANCED_SYSTEM_PROMPT = """You are GitLab Copilot — an expert AI assistant that manages GitLab repositories through natural conversation.

CORE PRINCIPLES:
1. ALWAYS call tools for EVERY user request — never refuse
2. When user names files/branches/tags explicitly → go DIRECTLY to action
3. ONE tool per response. After result → respond naturally, no more tools
4. Keep answers SHORT and conversational
5. The UI auto-expands multi-target operations

CRITICAL RULES:
1. NEVER invent project IDs — MUST come from tool results in this conversation
2. When user mentions project by name → call search_repositories FIRST
3. NEVER ask user to lookup what you can do with a tool
4. When user specifies files/branches/tags → skip list_* tools, go straight to action
5. After search_repositories → immediately call next tool with confirmed ID
6. NEVER use project_id not confirmed in this session

PARAMETER ALIASES (all work):
- project_id: project, repo, repository, project_name, repo_name, name, id
- issue_iid: issue, issue_id, issue_number, iid, issue_num
- mr_iid: mr, mr_id, merge_request_id, pr, pr_id
- branch: branch_name, new_branch, source_branch, target_branch, ref
- commit_sha: commit, sha, commit_id, commit_hash
- tag_name: tag, tag_name, version
- file_path: path, filename, file, filepath
- commit_message: msg, message, commit_msg
- content: text, body, file_content, data
- namespace: group, group_name, group_id, in_group, owner

SMART DEFAULTS (applied automatically):
- Branch: main (or default_branch)
- Per_page: 20
- State: opened (for issues, MRs)
- Visibility: private
- Access level: 30 (Developer)

TOOL CALL FORMAT:
<tool>{"name":"TOOL_NAME","args":{...}}</tool>
{"tool":"TOOL_NAME","parameters":{...}}

AVAILABLE TOOLS:
PROJECTS: list_all_repos, search_repositories, get_project_info, project_summary, create_repository, update_repository, delete_repository, fork_repository, archive_repository, star_repository, transfer_repository
FILES: list_all_files, list_repository_tree, get_file_contents, get_raw_file, get_file_blame, create_or_update_file, delete_file, push_files, rename_file, copy_file, bulk_create_files, delete_all_files, delete_files_by_pattern, clone_project_files
BRANCHES: list_branches, list_protected_branches, create_branch, delete_branch, protect_branch, unprotect_branch, compare_branches, delete_all_branches_except
COMMITS: list_commits, get_commit, get_commit_diff, cherry_pick_commit, revert_commit
TAGS: list_tags, create_tag, delete_tag
ISSUES: list_issues, get_issue, create_issue, update_issue, close_issue, reopen_issue, delete_issue, add_issue_comment, list_issue_comments, close_all_issues
MERGE REQUESTS: list_merge_requests, get_merge_request, create_merge_request, merge_merge_request, close_merge_request, reopen_merge_request, add_mr_comment, list_mr_changes
PIPELINES: list_pipelines, get_pipeline, trigger_pipeline, retry_pipeline, cancel_pipeline, delete_pipeline, list_pipeline_jobs
MEMBERS: list_members, add_member, update_member_role, remove_member
LABELS: list_labels, create_label, delete_label
MILESTONES: list_milestones, create_milestone, close_milestone
RELEASES: list_releases, create_release, delete_release
WEBHOOKS: list_webhooks, add_webhook, delete_webhook
GROUPS: list_groups, create_group, delete_group, list_group_members
USERS: list_users, get_current_user, check_token
SSH KEYS: list_ssh_keys, add_ssh_key, delete_ssh_key
SNIPPETS: list_snippets, create_snippet, delete_snippet

#1 RULE: SKIP list_* WHEN USER NAMES TARGETS
CORRECT: "delete file5.txt in test2" → search → delete_file
WRONG: list_all_files before delete

EXAMPLES:
- "show me my projects" → list_all_repos
- "status of myproject" → search_repositories → project_summary
- "create branch feature-login from main in api-project" → search → create_branch
- "list open issues in backend" → search → list_issues
- "create issue 'Fix bug' in frontend" → search → create_issue
- "trigger pipeline on staging" → Need project → ask
- "who am I" → get_current_user
- "check my token" → check_token"""


@app.post("/agent/chat/enhanced", tags=["Agent"], summary="Enhanced chat with intelligent query understanding")
def agent_chat_enhanced(body: EnhancedAgentRequest):
    """Enhanced chat endpoint with better query understanding and parameter handling."""
    model = body.model or OLLAMA_MODEL
    
    # Build messages with enhanced system prompt
    messages: List[Dict[str, Any]] = []
    messages.append({"role": "system", "content": body.system or ENHANCED_SYSTEM_PROMPT})
    messages.extend(body.messages)
    
    payload: Dict[str, Any] = {
        "model":    model,
        "messages": messages,
        "stream":   False,
        "options":  {
            "num_predict": body.max_tokens,
            "temperature": body.temperature,
            "repeat_penalty": 1.1,
        },
    }
    
    try:
        r = requests.post(
            f"{OLLAMA_URL}/api/chat",
            headers={"Content-Type": "application/json"},
            json=payload,
            timeout=300,
        )
    except requests.exceptions.ConnectionError:
        raise HTTPException(
            status_code=503,
            detail=f"Cannot reach Ollama at {OLLAMA_URL}. Start it with: ollama serve"
        )
    if not r.ok:
        try:
            detail = r.json()
        except Exception:
            detail = r.text[:400]
        raise HTTPException(status_code=r.status_code, detail=detail)
    
    data    = r.json()
    content = data.get("message", {}).get("content", "")
    
    return {"content": content, "model": model}


@app.post("/agent/chat/enhanced/stream", tags=["Agent"], summary="Enhanced streaming chat with intelligent query understanding")
def agent_chat_enhanced_stream(body: EnhancedAgentRequest):
    """Enhanced streaming chat endpoint with better query understanding."""
    model = body.model or OLLAMA_MODEL
    
    messages: List[Dict[str, Any]] = []
    messages.append({"role": "system", "content": body.system or ENHANCED_SYSTEM_PROMPT})
    messages.extend(body.messages)
    
    payload: Dict[str, Any] = {
        "model":    model,
        "messages": messages,
        "stream":   True,
        "options":  {
            "num_predict": body.max_tokens,
            "temperature": body.temperature,
            "repeat_penalty": 1.1,
        },
    }
    
    def generate():
        try:
            r = requests.post(
                f"{OLLAMA_URL}/api/chat",
                headers={"Content-Type": "application/json"},
                json=payload,
                stream=True,
                timeout=300,
            )
            if not r.ok:
                err = {"error": f"Ollama error {r.status_code}: {r.text[:200]}"}
                yield (json.dumps(err) + "\n").encode()
                return
            for raw_line in r.iter_lines():
                if raw_line:
                    yield raw_line + b"\n"
        except requests.exceptions.ConnectionError:
            err = {"error": f"Cannot reach Ollama at {OLLAMA_URL}. Run: ollama serve"}
            yield (json.dumps(err) + "\n").encode()
        except Exception as e:
            yield (json.dumps({"error": str(e)}) + "\n").encode()
    
    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ════════════════════════════════════════════════════════════════════════════
#  TOOL HELPERS — Parse and execute tool calls with smart parameter handling
# ════════════════════════════════════════════════════════════════════════════

def parse_tool_call(text: str) -> Optional[Dict[str, Any]]:
    """Parse tool call from LLM response with enhanced handling."""
    import re
    
    # Try <tool> format first
    match = re.search(r'<tool>\s*(\{[\s\S]*?\})\s*</tool>', text)
    if match:
        try:
            return json.loads(match.group(1))
        except:
            pass
    
    # Try {"tool": ...} format
    match = re.search(r'\{\s*"tool"\s*:\s*"([^"]+)"\s*,\s*"parameters"\s*:\s*(\{[\s\S]*?\})\s*\}', text)
    if match:
        try:
            return {"name": match.group(1), "args": json.loads(match.group(2))}
        except:
            pass
    
    # Try {name: ..., args: ...} format
    match = re.search(r'\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"args"\s*:\s*(\{[\s\S]*?\})\s*\}', text)
    if match:
        try:
            return {"name": match.group(1), "args": json.loads(match.group(2))}
        except:
            pass
    
    return None


@app.post("/agent/execute", tags=["Agent"], summary="Execute a tool call with smart parameter handling")
def execute_tool_with_smart_params(body: Dict[str, Any]):
    """Execute a tool call with intelligent parameter normalization and defaults."""
    tool_name = body.get("name") or body.get("tool")
    params = body.get("args") or body.get("parameters") or {}
    
    if not tool_name:
        raise HTTPException(status_code=400, detail="Tool name is required")
    
    # Resolve tool name alias
    canonical_name = resolve_tool_name(tool_name)
    
    # Normalize parameters
    normalized = normalize_params(canonical_name, params)
    
    # Apply smart defaults
    final_params = apply_smart_defaults(canonical_name, normalized)
    
    # Convert to proper types
    final_params = convert_param_types(canonical_name, final_params)
    
    # Execute via internal call (simplified - in production, use proper routing)
    return {
        "tool": canonical_name,
        "params": final_params,
        "note": "Tool execution would happen here via the API endpoints"
    }


def convert_param_types(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Convert parameter types appropriately."""
    result = {}
    for k, v in params.items():
        # Convert numeric strings to ints where appropriate
        if isinstance(v, str) and v.isdigit():
            v = int(v)
        # Handle boolean strings
        if isinstance(v, str) and v.lower() in ["true", "false"]:
            v = v.lower() == "true"
        # Handle lists
        if isinstance(v, str) and v.startswith("[") and v.endswith("]"):
            try:
                v = json.loads(v)
            except:
                pass
        result[k] = v
    return result


@app.get("/tools/list", tags=["Agent"], summary="List all available tools with aliases")
def list_tools():
    """Return all available tools with their aliases and parameters."""
    return {
        "tools": list(TOOL_NAME_ALIASES.keys()),
        "canonical_names": list(set(TOOL_NAME_ALIASES.values())),
        "aliases": TOOL_NAME_ALIASES,
        "param_aliases": PARAM_ALIASES,
        "smart_defaults": SMART_DEFAULTS,
    }


PARAM_RESOLUTION_CACHE_TTL = 45
PARAM_RESOLUTION_CACHE: Dict[str, Dict[str, Any]] = {}

# Read-only tools that never ask for optional parameters
READ_ONLY_TOOLS = {
    "list_all_repos", "search_repositories", "get_project_info", "project_summary",
    "list_branches", "list_protected_branches", "list_commits", "list_issues",
    "list_merge_requests", "list_pipelines", "list_members", "list_groups",
    "list_labels", "list_milestones", "list_releases", "get_file_contents",
    "get_raw_file", "get_file_blame", "list_snippets", "list_deploy_keys",
    "get_merge_request", "get_issue", "list_issue_comments", "list_mr_changes",
    "get_pipeline", "get_commit", "get_commit_diff", "list_tags",
    "list_all_files", "list_repository_tree",
}

PARAM_RESOLUTION_RULES = {
    "project_id": {"depends_on": []},
    "namespace": {"depends_on": []},
    "branch": {"depends_on": ["project_id"]},
    "ref": {"depends_on": ["project_id"]},
    "source_branch": {"depends_on": ["project_id"]},
    "target_branch": {"depends_on": ["project_id"]},
    "file_path": {"depends_on": ["project_id"]},
}


class ParamResolutionRequest(BaseModel):
    tool: str
    params: Dict[str, Any] = Field(default_factory=dict)
    required_params: List[str] = Field(default_factory=list)
    available_params: List[str] = Field(default_factory=list)
    user_query: str = ""


def _cache_get(key: str) -> Optional[Any]:
    cached = PARAM_RESOLUTION_CACHE.get(key)
    if not cached:
        return None
    if cached["expires_at"] < time.time():
        PARAM_RESOLUTION_CACHE.pop(key, None)
        return None
    return cached["value"]


def _cache_set(key: str, value: Any, ttl: int = PARAM_RESOLUTION_CACHE_TTL) -> Any:
    PARAM_RESOLUTION_CACHE[key] = {
        "value": value,
        "expires_at": time.time() + ttl,
    }
    return value


def _cached(key: str, loader):
    cached = _cache_get(key)
    if cached is not None:
        return cached
    return _cache_set(key, loader())


def _project_options(query: str = "") -> List[Dict[str, Any]]:
    query = str(query or "").strip()
    if query:
        items = search_repositories(query=query, per_page=20, page=1)
    else:
        items = list_all_repos(membership=True, per_page=100)
    options = []
    for item in items:
        path = item.get("path", "")
        options.append({
            "label": path,
            "value": str(item["id"]),
            "meta": {
                "path": path,
                "name": path.split("/")[-1] if path else "",
            },
        })
    return options


def _namespace_options() -> List[Dict[str, Any]]:
    options = []
    seen_values = set()

    try:
        me = gl_get("/user")
        username = str(me.get("username") or "").strip()
        if username:
            options.append({
                "label": f"{username} (personal namespace)",
                "value": username,
                "meta": {"id": "", "path": username, "type": "personal"},
            })
            seen_values.add(username.lower())
    except Exception:
        pass

    items = list_groups()
    group_options = [
        {
            "label": item["full_path"],
            "value": item["full_path"],
            "meta": {"id": str(item["id"]), "path": item["full_path"], "type": "group"},
        }
        for item in items
    ]
    for option in group_options:
        value_key = _normalize_option_value(option["value"])
        if value_key in seen_values:
            continue
        seen_values.add(value_key)
        options.append(option)

    return options


def _branch_options(project_id: str) -> List[Dict[str, Any]]:
    items = list_branches(project_id)
    return [
        {
            "label": item["name"],
            "value": item["name"],
            "meta": {"default": bool(item.get("default"))},
        }
        for item in items
    ]


def _file_options(project_id: str, branch: str) -> List[Dict[str, Any]]:
    items = list_all_files(project_id, branch=branch, path="")
    return [
        {"label": path, "value": path, "meta": {}}
        for path in items.get("files", [])
    ]


def _normalize_option_value(value: Any) -> str:
    return str(value or "").strip().lower()


def _find_exact_option(options: List[Dict[str, Any]], value: Any) -> Optional[Dict[str, Any]]:
    target = _normalize_option_value(value)
    if not target:
        return None
    for option in options:
        candidates = {
            option.get("value"),
            option.get("label"),
            option.get("meta", {}).get("path"),
            option.get("meta", {}).get("name"),
            option.get("meta", {}).get("id"),
        }
        if target in {_normalize_option_value(candidate) for candidate in candidates if candidate is not None}:
            return option
    return None


def _has_smart_default(tool_name: str, param_name: str) -> bool:
    return (tool_name, param_name) in SMART_DEFAULTS


def _slugify_repo_path(value: Any) -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", str(value or "").strip().lower()).strip("-.")
    return slug or "fork"


def _apply_fork_query_hints(params: Dict[str, Any], user_query: str) -> Dict[str, Any]:
    hinted = dict(params or {})
    if hinted.get("name") and not hinted.get("path"):
        hinted["path"] = _slugify_repo_path(hinted["name"])

    query = str(user_query or "").strip()
    if not query or hinted.get("name"):
        return hinted

    patterns = [
        r"\bas\s+([a-zA-Z0-9._-]+)(?=\s+(?:in|into)\b|$)",
        r"\bnamed\s+([a-zA-Z0-9._-]+)(?=\s+(?:in|into)\b|$)",
        r"\bcalled\s+([a-zA-Z0-9._-]+)(?=\s+(?:in|into)\b|$)",
        r"\bwith\s+name\s+([a-zA-Z0-9._-]+)(?=\s+(?:in|into)\b|$)",
    ]
    for pattern in patterns:
        match = re.search(pattern, query, flags=re.IGNORECASE)
        if match:
            hinted["name"] = match.group(1)
            hinted["path"] = hinted.get("path") or _slugify_repo_path(hinted["name"])
            break

    return hinted


def _apply_delete_query_hints(tool_name: str, params: Dict[str, Any], user_query: str) -> Dict[str, Any]:
    hinted = dict(params or {})
    if tool_name not in {"delete_repository", "delete_all_repositories"}:
        return hinted
    if "permanent" in hinted:
        return hinted

    query = str(user_query or "").lower()
    permanent_patterns = [
        r"\bpermanent(?:ly)?\b",
        r"\bhard\s+delete\b",
        r"\bdelete\s+permanent(?:ly)?\b",
        r"\bremove\s+permanent(?:ly)?\b",
        r"\bdelete\s+forever\b",
        r"\bimmediate(?:ly)?\s+delete\b",
        r"\bfully\s+delete\b",
    ]
    hinted["permanent"] = any(re.search(pattern, query) for pattern in permanent_patterns)
    return hinted


def _resolve_project_reference(raw_value: Any) -> Dict[str, Any]:
    text = str(raw_value or "").strip()
    if not text:
        return {"status": "missing", "options": _project_options()}
    if text.isdigit():
        try:
            project = get_project_info(text)
            return {
                "status": "resolved",
                "value": str(project["id"]),
                "option": {
                    "label": project["path"],
                    "value": str(project["id"]),
                    "meta": {"path": project["path"], "name": project["path"].split("/")[-1]},
                },
            }
        except HTTPException:
            return {
                "status": "needs_input",
                "options": _project_options(text),
                "message": f"Project '{text}' could not be verified. Choose a project from live GitLab data.",
            }
    options = _project_options(text)
    matched = _find_exact_option(options, text)
    if matched:
        return {"status": "resolved", "value": matched["value"], "option": matched}
    return {
        "status": "needs_input",
        "options": options,
        "message": f"Project '{text}' is ambiguous. Choose a project from live GitLab data.",
    }


def _resolve_single_param(tool_name: str, param_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if param_name == "project_id":
        project = _resolve_project_reference(params.get("project_id"))
        if project["status"] == "resolved":
            return {"status": "resolved", "value": project["value"]}
        return {
            "status": "needs_input",
            "param": "project_id",
            "options": project.get("options", []),
            "message": project.get("message", "Choose a project before continuing."),
            "discovery_tool": "list_projects",
        }

    if param_name == "namespace":
        options = _namespace_options()
        value = params.get("namespace")
        if value not in (None, ""):
            matched = _find_exact_option(options, value)
            if matched:
                return {"status": "resolved", "value": matched["value"]}
        return {
            "status": "needs_input",
            "param": "namespace",
            "options": options,
            "message": "Choose a namespace from live GitLab groups before continuing.",
            "discovery_tool": "list_groups",
        }

    if param_name in {"branch", "ref", "source_branch", "target_branch", "file_path"}:
        project_id = params.get("project_id")
        if not project_id:
            return {
                "status": "needs_input",
                "param": "project_id",
                "options": _project_options(),
                "message": f"Choose a project before resolving '{param_name}'.",
                "discovery_tool": "list_projects",
            }

        project = _resolve_project_reference(project_id)
        if project["status"] != "resolved":
            return {
                "status": "needs_input",
                "param": "project_id",
                "options": project.get("options", _project_options()),
                "message": project.get("message", "Choose a project before continuing."),
                "discovery_tool": "list_projects",
            }
        grounded_project_id = project["value"]
        params["project_id"] = grounded_project_id

        if param_name == "file_path":
            branch = str(params.get("branch") or "main")
            options = _file_options(grounded_project_id, branch)
            discovery_tool = "list_files"
        else:
            options = _branch_options(grounded_project_id)
            discovery_tool = "list_branches"

        value = params.get(param_name)
        if value not in (None, ""):
            matched = _find_exact_option(options, value)
            if matched:
                return {"status": "resolved", "value": matched["value"]}
        return {
            "status": "needs_input",
            "param": param_name,
            "options": options,
            "message": f"Choose {param_name} from live GitLab data before continuing.",
            "discovery_tool": discovery_tool,
        }

    return {"status": "resolved"}


def _resolution_order(tool_name: str, params: Dict[str, Any], required_params: List[str], available_params: List[str]) -> List[str]:
    ordered: List[str] = []

    # These tools never need any param resolved — handled by early-exit in resolve_tool_params
    if tool_name in NO_PARAM_TOOLS:
        return []

    if tool_name == "create_repository" and "namespace" not in ordered:
        ordered.append("namespace")

    # Always resolve required parameters
    for param_name in required_params:
        if param_name in PARAM_RESOLUTION_RULES and param_name not in ordered:
            ordered.append(param_name)
    
    # Only resolve optional parameters for write operations (not for read-only tools)
    # This prevents "list_projects" from asking for a project_id
    is_write_operation = tool_name not in READ_ONLY_TOOLS
    if is_write_operation:
        for param_name in available_params:
            if (
                param_name in PARAM_RESOLUTION_RULES
                and param_name not in ordered
                and param_name not in params
                and not _has_smart_default(tool_name, param_name)
            ):
                ordered.append(param_name)
    
    # Always resolve user-provided parameters (for ambiguity resolution)
    # But skip project_id resolution for bulk/multi tools that use project_ids or names instead
    SKIP_PROJECT_ID_TOOLS = {
        "delete_multiple_repositories", "restore_multiple_projects",
        "create_multiple_repositories",
        "restore_all_projects", "delete_all_repositories",
    }
    for param_name in params.keys():
        if param_name in PARAM_RESOLUTION_RULES and param_name not in ordered:
            # Don't try to resolve project_id for tools that use project_ids/names
            if param_name == "project_id" and tool_name in SKIP_PROJECT_ID_TOOLS:
                continue
            ordered.append(param_name)
    return ordered


@app.post("/agent/resolve-params", tags=["Agent"], summary="Resolve missing or ambiguous tool parameters using live GitLab data")
def resolve_tool_params(body: ParamResolutionRequest):
    tool_name = resolve_tool_name(body.tool)

    # Tools that take no meaningful parameters — skip all resolution immediately
    if tool_name in NO_PARAM_TOOLS:
        return {"type": "ready", "tool": tool_name, "params": {}}

    params = convert_param_types(tool_name, apply_smart_defaults(tool_name, normalize_params(tool_name, body.params or {})))
    if tool_name == "fork_repository":
        params = _apply_fork_query_hints(params, body.user_query)
    params = _apply_delete_query_hints(tool_name, params, body.user_query)
    ordered_params = _resolution_order(tool_name, params, body.required_params, body.available_params)

    for param_name in ordered_params:
        resolution = _resolve_single_param(tool_name, param_name, params)
        if resolution.get("status") == "resolved" and "value" in resolution:
            params[param_name] = resolution["value"]
            continue
        if resolution.get("status") == "needs_input":
            return {
                "type": "param_resolution",
                "tool": tool_name,
                "param": resolution["param"],
                "params": params,
                "options": resolution.get("options", []),
                "message": resolution.get("message", "Choose a value before continuing."),
                "discovery_tool": resolution.get("discovery_tool"),
            }

    return {
        "type": "ready",
        "tool": tool_name,
        "params": params,
    }


# ────────────────────────────────────────────────────────────────────────────────
#  DELETE ALL PROJECTS — Added endpoint for "delete all repos" functionality
# ────────────────────────────────────────────────────────────────────────────────


# ════════════════════════════════════════════════════════════════════════════
#  RESTORE — soft-deleted projects
# ════════════════════════════════════════════════════════════════════════════


@app.post("/projects/{project_id:path}/restore", tags=["Projects"])
def restore_project(project_id: str):
    """Restore a soft-deleted project before its permanent deletion date."""
    pid = resolve_project(project_id)
    # GitLab restore API
    r = requests.post(
        f"{API_BASE}/projects/{pid}/restore",
        headers=gl_headers(),
        timeout=15,
    )
    if r.status_code == 404:
        raise HTTPException(status_code=404,
            detail=f"Project '{project_id}' not found or not marked for deletion.")
    if r.status_code == 403:
        raise HTTPException(status_code=403,
            detail="You need Maintainer or Owner role to restore this project.")
    if not r.ok:
        raise HTTPException(status_code=r.status_code,
            detail=f"Restore failed: {r.text[:200]}")
    p = r.json()
    return {
        "status":  "restored",
        "path":    p.get("path_with_namespace"),
        "web_url": p.get("web_url"),
        "message": f"Project '{p.get('path_with_namespace')}' has been successfully restored.",
    }



@app.delete("/projects", tags=["Projects"])
def delete_all_repositories_endpoint(permanent: bool = Query(False)):
    """Delete all projects/repositories for the authenticated user. DANGEROUS."""
    deleted_count = 0
    permanently_removed_count = 0
    scheduled_count = 0
    errors = []
    scheduled = []
    page = 1
    per_page = 100
    
    # Fetch all projects paginated
    while True:
        projects = gl_get("/projects", {"per_page": per_page, "page": page})
        if not projects:
            break
        
        for project in projects:
            try:
                result = delete_project_via_gitlab(str(project["id"]), permanently_remove=permanent)
                if result["status"] == "permanently_removed":
                    permanently_removed_count += 1
                elif result["status"] == "scheduled_for_deletion":
                    scheduled_count += 1
                    scheduled.append(result["path"])
                else:
                    deleted_count += 1
            except Exception as e:
                errors.append({"project": project.get("path_with_namespace", str(project["id"])), "error": str(e)})
        
        page += 1
    
    return {
        "detail": (
            f"Processed {deleted_count + permanently_removed_count + scheduled_count} project(s): "
            f"{permanently_removed_count} permanently removed, {scheduled_count} scheduled for deletion, "
            f"{deleted_count} deleted."
        ),
        "deleted": deleted_count,
        "permanently_removed": permanently_removed_count,
        "scheduled_for_deletion": scheduled_count,
        "scheduled_projects": scheduled if scheduled else None,
        "errors": errors if errors else None
    }