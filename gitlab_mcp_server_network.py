#!/usr/bin/env python3
"""
GitLab MCP Server — Network / SSE Edition  (per-device PAT)
──────────────────────────────────────────────────────────────────────────────
Each device supplies its own GitLab PAT in the Cline SSE URL:
    http://<YOUR_PC_IP>:9000/sse?token=glpat-THEIR-TOKEN

The server never stores tokens — it reads one from the URL on each new
SSE connection and uses it only for tool calls within that session.

Install:
    pip install mcp[server] httpx uvicorn starlette

Run:
    python gitlab_mcp_server_network.py
──────────────────────────────────────────────────────────────────────────────
"""

import asyncio
import json
import os
import urllib.parse
from contextvars import ContextVar

import httpx
from mcp.server import Server
from mcp.server.sse import SseServerTransport
from mcp import types
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.requests import Request
from starlette.responses import JSONResponse
import uvicorn

# ── Config ────────────────────────────────────────────────────────────────────
FASTAPI_URL      = os.getenv("FASTAPI_URL", "http://localhost:8000")
MCP_HOST         = os.getenv("MCP_HOST",    "0.0.0.0")
MCP_PORT         = int(os.getenv("MCP_PORT","9000"))

# Fallback token — used only if a device doesn't supply one in the URL.
# Leave blank to require every device to supply their own.
FALLBACK_TOKEN   = os.getenv("GITLAB_TOKEN", "")

# ── Per-session token (ContextVar — async-safe) ───────────────────────────────
# Each SSE connection runs in its own async task/context, so ContextVar
# isolates the token perfectly between simultaneous sessions.
_session_token: ContextVar[str] = ContextVar("_session_token", default="")

# ── Server instance ───────────────────────────────────────────────────────────
server = Server("gitlab-agent")

# ── Tool catalogue ────────────────────────────────────────────────────────────
TOOLS: list[types.Tool] = [
    types.Tool(
        name="list_projects",
        description="List ALL GitLab projects/repositories accessible with your token.",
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
        description="Create a new GitLab repository/project.",
        inputSchema={
            "type": "object",
            "properties": {
                "name":        {"type": "string"},
                "namespace":   {"type": "string"},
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
                "project_id":         {"type": "string"},
                "permanently_remove": {"type": "boolean"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="search_repositories",
        description="Search GitLab projects by name or keyword.",
        inputSchema={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    ),
    types.Tool(
        name="list_groups",
        description="List all GitLab groups.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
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
                "branch":     {"type": "string"},
                "ref":        {"type": "string"},
            },
            "required": ["project_id", "branch"],
        },
    ),
    types.Tool(
        name="delete_branch",
        description="Delete a branch.",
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
        name="list_all_files",
        description="List all files in a repository.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string"},
                "path":       {"type": "string"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="get_file_contents",
        description="Read the contents of a specific file.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "file_path":  {"type": "string"},
                "ref":        {"type": "string"},
            },
            "required": ["project_id", "file_path"],
        },
    ),
    types.Tool(
        name="create_or_update_file",
        description="Create or update a file in a repository.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":     {"type": "string"},
                "file_path":      {"type": "string"},
                "content":        {"type": "string"},
                "branch":         {"type": "string"},
                "commit_message": {"type": "string"},
            },
            "required": ["project_id", "file_path", "content"],
        },
    ),
    types.Tool(
        name="delete_file",
        description="Delete a file from a repository.",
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
    types.Tool(
        name="list_commits",
        description="List recent commits for a project/branch.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "branch":     {"type": "string"},
                "per_page":   {"type": "integer"},
            },
            "required": ["project_id"],
        },
    ),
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
        description="Create a new issue.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":  {"type": "string"},
                "title":       {"type": "string"},
                "description": {"type": "string"},
                "labels":      {"type": "string"},
            },
            "required": ["project_id", "title"],
        },
    ),
    types.Tool(
        name="close_issue",
        description="Close an issue.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "issue_iid":  {"type": "integer"},
            },
            "required": ["project_id", "issue_iid"],
        },
    ),
    types.Tool(
        name="list_merge_requests",
        description="List merge requests for a project.",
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
        description="Create a new merge request.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":    {"type": "string"},
                "source_branch": {"type": "string"},
                "target_branch": {"type": "string"},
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
                "mr_iid":     {"type": "integer"},
            },
            "required": ["project_id", "mr_iid"],
        },
    ),
    types.Tool(
        name="list_pipelines",
        description="List CI/CD pipelines for a project.",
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
        description="Trigger a CI/CD pipeline on a branch.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "ref":        {"type": "string"},
            },
            "required": ["project_id"],
        },
    ),
    types.Tool(
        name="list_tags",
        description="List tags for a project.",
        inputSchema={
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    ),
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
        description="Add a user as a member of a project.",
        inputSchema={
            "type": "object",
            "properties": {
                "project_id":   {"type": "string"},
                "user_id":      {"type": "string"},
                "access_level": {"type": "integer",
                                  "description": "10=Guest 20=Reporter 30=Developer 40=Maintainer"},
            },
            "required": ["project_id", "user_id"],
        },
    ),
    types.Tool(
        name="get_current_user",
        description="Get info about the currently authenticated GitLab user (based on your token).",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    types.Tool(
        name="check_token",
        description="Verify your GitLab token is valid and show its scopes.",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
]


# ── HTTP helpers ──────────────────────────────────────────────────────────────
def _headers() -> dict:
    """Build request headers using the token for the current session."""
    token = _session_token.get() or FALLBACK_TOKEN
    h = {"Content-Type": "application/json"}
    if token:
        h["X-GitLab-Token"] = token
    return h


async def _req(method: str, path: str, **kwargs) -> dict:
    url = f"{FASTAPI_URL}{path}"
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await getattr(client, method)(url, headers=_headers(), **kwargs)
        try:
            return r.json()
        except Exception:
            return {"status_code": r.status_code, "result": r.text}


def _enc(p: str) -> str:
    return urllib.parse.quote(p, safe="")


# ── Tool router ───────────────────────────────────────────────────────────────
async def _route(name: str, a: dict) -> dict:
    pid = a.get("project_id", "")

    if name == "list_projects":        return await _req("get",    "/projects")
    if name == "get_project_info":     return await _req("get",    f"/projects/{pid}")
    if name == "create_repository":    return await _req("post",   "/projects",               json=a)
    if name == "delete_repository":
        return await _req("delete", f"/projects/{pid}",
                          params={"permanently_remove": a.get("permanently_remove", False)})
    if name == "search_repositories":
        return await _req("get", "/projects/search", params={"query": a.get("query", "")})
    if name == "list_groups":          return await _req("get",    "/groups")
    if name == "get_current_user":     return await _req("get",    "/auth/me")
    if name == "check_token":          return await _req("get",    "/auth/verify")
    if name == "list_branches":        return await _req("get",    f"/projects/{pid}/branches")
    if name == "create_branch":        return await _req("post",   f"/projects/{pid}/branches", json=a)
    if name == "delete_branch":
        return await _req("delete", f"/projects/{pid}/branches/{a.get('branch', '')}")
    if name == "list_all_files":
        return await _req("get", f"/projects/{pid}/files",
                          params={"branch": a.get("branch", "main"), "path": a.get("path", "")})
    if name == "get_file_contents":
        return await _req("get", f"/projects/{pid}/files/{_enc(a.get('file_path', ''))}",
                          params={"ref": a.get("ref", "main")})
    if name == "create_or_update_file": return await _req("post",  f"/projects/{pid}/files",  json=a)
    if name == "delete_file":
        return await _req("delete", f"/projects/{pid}/files/{_enc(a.get('file_path', ''))}", json=a)
    if name == "list_commits":
        return await _req("get", f"/projects/{pid}/commits",
                          params={"branch": a.get("branch", "main"), "per_page": a.get("per_page", 20)})
    if name == "list_issues":
        return await _req("get", f"/projects/{pid}/issues",
                          params={"state": a.get("state", "opened")})
    if name == "create_issue":         return await _req("post",   f"/projects/{pid}/issues",          json=a)
    if name == "close_issue":
        return await _req("post", f"/projects/{pid}/issues/{a.get('issue_iid')}/close")
    if name == "list_merge_requests":
        return await _req("get", f"/projects/{pid}/merge_requests",
                          params={"state": a.get("state", "opened")})
    if name == "create_merge_request": return await _req("post",   f"/projects/{pid}/merge_requests",  json=a)
    if name == "merge_merge_request":
        return await _req("post", f"/projects/{pid}/merge_requests/{a.get('mr_iid')}/merge")
    if name == "list_pipelines":
        return await _req("get", f"/projects/{pid}/pipelines",
                          params={"per_page": a.get("per_page", 10)})
    if name == "trigger_pipeline":
        return await _req("post", f"/projects/{pid}/pipelines", json={"ref": a.get("ref", "main")})
    if name == "list_tags":            return await _req("get",    f"/projects/{pid}/tags")
    if name == "list_members":         return await _req("get",    f"/projects/{pid}/members")
    if name == "add_member":           return await _req("post",   f"/projects/{pid}/members",         json=a)

    return {"error": f"No routing rule for tool '{name}'"}


async def _execute(name: str, args: dict) -> str:
    token = _session_token.get() or FALLBACK_TOKEN
    if not token:
        return json.dumps({
            "error": "No GitLab token found for this session.",
            "fix":   "Add ?token=glpat-xxxx to the SSE URL in your Cline MCP config."
        })
    try:
        result = await _route(name, args)
        return json.dumps(result, indent=2, default=str)
    except httpx.ConnectError:
        return json.dumps({"error": f"Cannot reach FastAPI at {FASTAPI_URL} — is it running?"})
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


# ── SSE / HTTP handlers ───────────────────────────────────────────────────────
sse = SseServerTransport("/messages/")


async def handle_sse(request: Request):
    # ── Extract token from ?token= query param ────────────────────────────────
    token = request.query_params.get("token", "") or FALLBACK_TOKEN

    if not token:
        return JSONResponse(
            {"error": "Missing token. Add ?token=glpat-xxxx to the SSE URL."},
            status_code=401,
        )

    # Set the token in this connection's async context.
    # Every tool call that runs inside this SSE session will see this value.
    token_ctx = _session_token.set(token)

    client_ip = request.client.host if request.client else "unknown"
    masked    = token[:8] + "…" if len(token) > 8 else "***"
    print(f"[connect]    {client_ip}  token={masked}")

    try:
        async with sse.connect_sse(
            request.scope, request.receive, request._send
        ) as streams:
            await server.run(
                streams[0], streams[1],
                server.create_initialization_options(),
            )
    finally:
        _session_token.reset(token_ctx)
        print(f"[disconnect] {client_ip}")


async def handle_messages(scope, receive, send):
    # Mounted as a raw ASGI app — must accept (scope, receive, send), not Request
    await sse.handle_post_message(scope, receive, send)


async def health(request: Request):
    return JSONResponse({
        "status":         "ok",
        "fastapi":         FASTAPI_URL,
        "token_mode":     "per-session via ?token= query param",
        "fallback_token": bool(FALLBACK_TOKEN),
    })


starlette_app = Starlette(
    routes=[
        Route("/sse",        endpoint=handle_sse),
        Mount("/messages/",  app=handle_messages),
        Route("/health",     endpoint=health),
    ]
)


# ── Entry-point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import socket
    hostname = socket.gethostname()
    local_ip = socket.gethostbyname(hostname)

    print(f"\n✅ GitLab MCP Server  (per-device PAT mode)")
    print(f"   Local   → http://localhost:{MCP_PORT}/sse?token=glpat-xxxx")
    print(f"   Network → http://{local_ip}:{MCP_PORT}/sse?token=glpat-xxxx")
    print(f"   Health  → http://{local_ip}:{MCP_PORT}/health")
    if FALLBACK_TOKEN:
        print(f"   Fallback token set (devices without ?token= will use it)")
    else:
        print(f"   No fallback — every device MUST supply ?token= in the URL")
    print()

    uvicorn.run(starlette_app, host=MCP_HOST, port=MCP_PORT)