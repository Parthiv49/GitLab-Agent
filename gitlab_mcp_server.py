#!/usr/bin/env python3
"""
GitLab MCP Server
─────────────────────────────────────────────────────────────────────────────
Wraps your existing FastAPI GitLab backend (port 8000) as an MCP server so
Cline — and ANY other MCP-compatible agent — can use all your GitLab tools.

Install dependencies (once):
    pip install mcp httpx

Run directly (for testing):
    python gitlab_mcp_server.py

Cline config  →  see  cline_mcp_config.json  in the same folder.
─────────────────────────────────────────────────────────────────────────────
"""

import asyncio
import json
import os
import urllib.parse

import httpx
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

# ── Config ────────────────────────────────────────────────────────────────────
FASTAPI_URL  = os.getenv("FASTAPI_URL",  "http://localhost:8000")
GITLAB_TOKEN = os.getenv("GITLAB_TOKEN", "")   # glpat-…

# ── Server instance ───────────────────────────────────────────────────────────
server = Server("gitlab-agent")

# ── Tool catalogue ────────────────────────────────────────────────────────────
TOOLS: list[types.Tool] = [

    # ── Projects / Repos ──────────────────────────────────────────────────────
    types.Tool(
        name="list_projects",
        description="List ALL GitLab projects/repositories the token can access.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="get_project_info",
        description="Get detailed information about one GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string",
                               "description": "Project ID (number) or path like 'group/repo'"}
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_repository",
        description="Create a new GitLab repository / project.",
        inputSchema={
            "type": "object",
            "properties": {
                "name":        {"type": "string"},
                "namespace":   {"type": "string", "description": "Group/namespace (optional)"},
                "visibility":  {"type": "string", "enum": ["private", "internal", "public"]},
                "description": {"type": "string"},
            },
            "required": ["name"],
        },
    ),
    types.Tool(
        name="delete_repository",
        description="Delete a GitLab repository/project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":        {"type": "string"},
                "permanently_remove":{"type": "boolean",
                                      "description": "Skip soft-delete and permanently remove"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="search_repositories",
        description="Search GitLab projects by name or keyword.",
        inputSchema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search keyword"}
            },
            "required": ["query"],
        },
    ),
    types.Tool(
        name="list_groups",
        description="List all GitLab groups the token can access.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),

    # ── Branches ─────────────────────────────────────────────────────────────
    types.Tool(
        name="list_branches",
        description="List all branches of a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_branch",
        description="Create a new branch in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string", "description": "New branch name"},
                "ref":        {"type": "string", "description": "Source branch/commit (default: main)"},
            },
            "required": ["project_id", "branch"],
        },
    ),
    types.Tool(
        name="delete_branch",
        description="Delete a branch from a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string"},
            },
            "required": ["project_id", "branch"],
        },
    ),
    types.Tool(
        name="protect_branch",
        description="Protect a branch (prevent force-push / deletion).",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string"},
            },
            "required": ["project_id", "branch"],
        },
    ),

    # ── Files ─────────────────────────────────────────────────────────────────
    types.Tool(
        name="list_all_files",
        description="List all files in a GitLab repository (optionally under a sub-path/branch).",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string", "description": "Branch name (default: main)"},
                "path":       {"type": "string", "description": "Subdirectory path"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="get_file_contents",
        description="Read the contents of a specific file from a GitLab repository.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "file_path":  {"type": "string", "description": "Path to the file in the repo"},
                "ref":        {"type": "string", "description": "Branch or commit ref (default: main)"},
            },
            "required": ["project_id", "file_path"],
        },
    ),
    types.Tool(
        name="create_or_update_file",
        description="Create or update a file in a GitLab repository.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":     {"type": "string"},
                "file_path":      {"type": "string"},
                "content":        {"type": "string", "description": "Full file content"},
                "branch":         {"type": "string", "description": "Target branch (default: main)"},
                "commit_message": {"type": "string"},
            },
            "required": ["project_id", "file_path", "content"],
        },
    ),
    types.Tool(
        name="delete_file",
        description="Delete a file from a GitLab repository.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":     {"type": "string"},
                "file_path":      {"type": "string"},
                "branch":         {"type": "string"},
                "commit_message": {"type": "string"},
            },
            "required": ["project_id", "file_path"],
        },
    ),

    # ── Commits ───────────────────────────────────────────────────────────────
    types.Tool(
        name="list_commits",
        description="List recent commits for a GitLab project / branch.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string"},
                "per_page":   {"type": "integer", "description": "How many to return (default 20)"},
            },
            "required": ["project_id"],
        },
    ),

    # ── Issues ────────────────────────────────────────────────────────────────
    types.Tool(
        name="list_issues",
        description="List issues for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "state":      {"type": "string", "enum": ["opened", "closed", "all"]},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_issue",
        description="Create a new issue in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":  {"type": "string"},
                "title":       {"type": "string"},
                "description": {"type": "string"},
                "labels":      {"type": "string", "description": "Comma-separated label names"},
            },
            "required": ["project_id", "title"],
        },
    ),
    types.Tool(
        name="close_issue",
        description="Close an issue in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "issue_iid":  {"type": "integer", "description": "Issue IID (not global ID)"},
            },
            "required": ["project_id", "issue_iid"],
        },
    ),
    types.Tool(
        name="reopen_issue",
        description="Reopen a closed issue.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "issue_iid":  {"type": "integer"},
            },
            "required": ["project_id", "issue_iid"],
        },
    ),

    # ── Merge Requests ────────────────────────────────────────────────────────
    types.Tool(
        name="list_merge_requests",
        description="List merge requests (MRs/PRs) for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "state":      {"type": "string", "enum": ["opened", "closed", "merged", "all"]},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_merge_request",
        description="Create a new merge request in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":    {"type": "string"},
                "source_branch": {"type": "string"},
                "target_branch": {"type": "string", "description": "Default: main"},
                "title":         {"type": "string"},
                "description":   {"type": "string"},
            },
            "required": ["project_id", "source_branch", "title"],
        },
    ),
    types.Tool(
        name="merge_merge_request",
        description="Merge (accept) an open merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "mr_iid":     {"type": "integer", "description": "Merge request IID"},
            },
            "required": ["project_id", "mr_iid"],
        },
    ),
    types.Tool(
        name="close_merge_request",
        description="Close (reject) an open merge request without merging.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "mr_iid":     {"type": "integer"},
            },
            "required": ["project_id", "mr_iid"],
        },
    ),

    # ── Pipelines ─────────────────────────────────────────────────────────────
    types.Tool(
        name="list_pipelines",
        description="List CI/CD pipelines for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "per_page":   {"type": "integer"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="trigger_pipeline",
        description="Trigger / run a CI/CD pipeline on a branch.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "ref":        {"type": "string", "description": "Branch or tag to run (default: main)"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="retry_pipeline",
        description="Retry a failed CI/CD pipeline.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":  {"type": "string"},
                "pipeline_id": {"type": "integer"},
            },
            "required": ["project_id", "pipeline_id"],
        },
    ),
    types.Tool(
        name="cancel_pipeline",
        description="Cancel a running CI/CD pipeline.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":  {"type": "string"},
                "pipeline_id": {"type": "integer"},
            },
            "required": ["project_id", "pipeline_id"],
        },
    ),

    # ── Tags / Releases ───────────────────────────────────────────────────────
    types.Tool(
        name="list_tags",
        description="List tags for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_tag",
        description="Create a tag (version marker) in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "tag_name":   {"type": "string"},
                "ref":        {"type": "string", "description": "Branch or commit to tag"},
            },
            "required": ["project_id", "tag_name", "ref"],
        },
    ),
    types.Tool(
        name="list_releases",
        description="List releases for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),

    # ── Members ───────────────────────────────────────────────────────────────
    types.Tool(
        name="list_members",
        description="List members of a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="add_member",
        description="Add a user as a member of a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":   {"type": "string"},
                "user_id":      {"type": "string", "description": "GitLab username or numeric user ID"},
                "access_level": {"type": "integer",
                                  "description": "10=Guest 20=Reporter 30=Developer 40=Maintainer 50=Owner"},
            },
            "required": ["project_id", "user_id"],
        },
    ),
    types.Tool(
        name="remove_member",
        description="Remove a user from a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "user_id":    {"type": "string"},
            },
            "required": ["project_id", "user_id"],
        },
    ),

    # ── Labels / Milestones ───────────────────────────────────────────────────
    types.Tool(
        name="list_labels",
        description="List labels for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="create_label",
        description="Create a new label in a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "name":       {"type": "string"},
                "color":      {"type": "string", "description": "Hex color, e.g. #428BCA"},
            },
            "required": ["project_id", "name"],
        },
    ),
    types.Tool(
        name="list_milestones",
        description="List milestones for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),

    # ── Webhooks ──────────────────────────────────────────────────────────────
    types.Tool(
        name="list_webhooks",
        description="List webhooks configured for a GitLab project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),

    # ── Auth / User ───────────────────────────────────────────────────────────
    types.Tool(
        name="get_current_user",
        description="Get info about the currently authenticated GitLab user.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="check_token",
        description="Verify the GitLab authentication token is valid and show its scopes.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
]

# ── HTTP helpers ──────────────────────────────────────────────────────────────
def _headers() -> dict:
    h = {"Content-Type": "application/json"}
    if GITLAB_TOKEN:
        h["X-GitLab-Token"] = GITLAB_TOKEN
    return h


async def _req(method: str, path: str, **kwargs) -> dict:
    url = f"{FASTAPI_URL}{path}"
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await getattr(client, method)(url, headers=_headers(), **kwargs)
        try:
            return r.json()
        except Exception:
            return {"status_code": r.status_code, "result": r.text}


def _enc(path: str) -> str:
    """URL-encode a file path for embedding in a URL segment."""
    return urllib.parse.quote(path, safe="")


# ── Tool router ───────────────────────────────────────────────────────────────
async def _route(name: str, a: dict) -> dict:
    pid = a.get("project_id", "")

    # Projects
    if name == "list_projects":        return await _req("get",  "/projects")
    if name == "get_project_info":     return await _req("get",  f"/projects/{pid}")
    if name == "create_repository":    return await _req("post", "/projects", json=a)
    if name == "delete_repository":
        return await _req("delete", f"/projects/{pid}",
                          params={"permanently_remove": a.get("permanently_remove", False)})
    if name == "search_repositories":
        return await _req("get", "/projects/search", params={"query": a.get("query", "")})
    if name == "list_groups":          return await _req("get",  "/groups")
    if name == "get_current_user":     return await _req("get",  "/auth/me")
    if name == "check_token":          return await _req("get",  "/auth/verify")

    # Branches
    if name == "list_branches":        return await _req("get",  f"/projects/{pid}/branches")
    if name == "create_branch":        return await _req("post", f"/projects/{pid}/branches", json=a)
    if name == "delete_branch":
        return await _req("delete", f"/projects/{pid}/branches/{a.get('branch','')}")
    if name == "protect_branch":
        return await _req("post", f"/projects/{pid}/branches/{a.get('branch','')}/protect")

    # Files
    if name == "list_all_files":
        return await _req("get", f"/projects/{pid}/files",
                          params={"branch": a.get("branch","main"), "path": a.get("path","")})
    if name == "get_file_contents":
        return await _req("get", f"/projects/{pid}/files/{_enc(a.get('file_path',''))}",
                          params={"ref": a.get("ref","main")})
    if name == "create_or_update_file":
        return await _req("post", f"/projects/{pid}/files", json=a)
    if name == "delete_file":
        return await _req("delete", f"/projects/{pid}/files/{_enc(a.get('file_path',''))}", json=a)

    # Commits
    if name == "list_commits":
        return await _req("get", f"/projects/{pid}/commits",
                          params={"branch": a.get("branch","main"),
                                  "per_page": a.get("per_page",20)})

    # Issues
    if name == "list_issues":
        return await _req("get",  f"/projects/{pid}/issues",
                          params={"state": a.get("state","opened")})
    if name == "create_issue":         return await _req("post", f"/projects/{pid}/issues", json=a)
    if name == "close_issue":
        return await _req("post", f"/projects/{pid}/issues/{a.get('issue_iid')}/close")
    if name == "reopen_issue":
        return await _req("post", f"/projects/{pid}/issues/{a.get('issue_iid')}/reopen")

    # Merge Requests
    if name == "list_merge_requests":
        return await _req("get",  f"/projects/{pid}/merge_requests",
                          params={"state": a.get("state","opened")})
    if name == "create_merge_request": return await _req("post", f"/projects/{pid}/merge_requests", json=a)
    if name == "merge_merge_request":
        return await _req("post", f"/projects/{pid}/merge_requests/{a.get('mr_iid')}/merge")
    if name == "close_merge_request":
        return await _req("post", f"/projects/{pid}/merge_requests/{a.get('mr_iid')}/close")

    # Pipelines
    if name == "list_pipelines":
        return await _req("get",  f"/projects/{pid}/pipelines",
                          params={"per_page": a.get("per_page",10)})
    if name == "trigger_pipeline":
        return await _req("post", f"/projects/{pid}/pipelines",
                          json={"ref": a.get("ref","main")})
    if name == "retry_pipeline":
        return await _req("post", f"/projects/{pid}/pipelines/{a.get('pipeline_id')}/retry")
    if name == "cancel_pipeline":
        return await _req("post", f"/projects/{pid}/pipelines/{a.get('pipeline_id')}/cancel")

    # Tags / Releases
    if name == "list_tags":     return await _req("get",  f"/projects/{pid}/tags")
    if name == "create_tag":    return await _req("post", f"/projects/{pid}/tags", json=a)
    if name == "list_releases": return await _req("get",  f"/projects/{pid}/releases")

    # Members
    if name == "list_members":  return await _req("get",  f"/projects/{pid}/members")
    if name == "add_member":    return await _req("post", f"/projects/{pid}/members",    json=a)
    if name == "remove_member":
        return await _req("delete", f"/projects/{pid}/members/{a.get('user_id')}")

    # Labels / Milestones / Webhooks
    if name == "list_labels":     return await _req("get",  f"/projects/{pid}/labels")
    if name == "create_label":    return await _req("post", f"/projects/{pid}/labels",    json=a)
    if name == "list_milestones": return await _req("get",  f"/projects/{pid}/milestones")
    if name == "list_webhooks":   return await _req("get",  f"/projects/{pid}/hooks")

    return {"error": f"No routing rule for tool '{name}'"}


async def _execute(name: str, args: dict) -> str:
    try:
        result = await _route(name, args)
        return json.dumps(result, indent=2, default=str)
    except httpx.ConnectError:
        return json.dumps({"error": f"Cannot connect to FastAPI at {FASTAPI_URL} — is it running?"})
    except Exception as exc:
        return json.dumps({"error": str(exc)})


# ── MCP handlers ──────────────────────────────────────────────────────────────
@server.list_tools()
async def handle_list_tools() -> list[types.Tool]:
    return TOOLS


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    text = await _execute(name, arguments or {})
    return [types.TextContent(type="text", text=text)]


# ── Entry-point ───────────────────────────────────────────────────────────────
async def _main():
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream,
            write_stream,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(_main())
