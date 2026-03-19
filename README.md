# GitLab MCP Server

A comprehensive MCP (Model Context Protocol) server that provides AI agents with full access to GitLab functionality through a FastAPI backend. This project enables seamless integration with AI assistants like Cline, allowing them to perform GitLab operations with human-in-the-loop approval for write operations.

## 🚀 Features

### Core Functionality
- **Complete GitLab API Coverage**: 50+ tools covering projects, repositories, branches, issues, merge requests, pipelines, and more
- **Human-in-the-Loop (HITL)**: Write operations require explicit user approval before execution
- **Smart Parameter Resolution**: Automatic resolution of ambiguous parameters using live GitLab data
- **Bulk Operations**: Support for multi-repository operations (create, delete, restore multiple repos at once)
- **Soft Delete & Restore**: Safe deletion with recovery options for deleted projects

### AI Integration
- **Ollama Support**: Local LLM integration with `llama3.1:8b` and other models
- **Tool Calling**: Native MCP tool calling with intelligent intent classification
- **Context Caching**: Efficient caching of project/group context to minimize API calls
- **Streaming Responses**: Real-time streaming of LLM responses and tool results

### Deployment Options
- **Local Development**: Run directly on localhost with simple Python execution
- **Network Access**: Serve multiple devices on LAN with per-device PAT support
- **Web UI**: Interactive HTML interface for testing and direct interaction

## 📦 Installation

### Prerequisites
- Python 3.8+
- GitLab instance (self-hosted or gitlab.com)
- GitLab Personal Access Token with `api` scope
- Ollama (for local AI inference)

### Setup
```bash
# Install dependencies
pip install fastapi uvicorn mcp[server] httpx requests

# Clone and run
git clone <repository-url>
cd gitlab-mcp
python gitlab_fastapi.py
```

### Environment Variables
```bash
export GITLAB_URL="http://192.168.X.X"           # Your GitLab instance
export GITLAB_TOKEN="glpat-xxxxxxxxxxxxxxxxxxxx"  # Personal access token
export OLLAMA_URL="http://localhost:11434"        # Ollama server
export OLLAMA_MODEL="llama3.1:8b"                 # LLM model
```

## 🔧 Usage

### 1. Start the FastAPI Server
```bash
uvicorn gitlab_fastapi:app --host 0.0.0.0 --port 8000 --reload
```

### 2. Start the MCP Server
```bash
# Local development
python gitlab_mcp_server.py

# Network access (per-device PAT)
python gitlab_mcp_server_network.py
```

### 3. Configure Cline (or other MCP client)
Add to your Cline configuration:
```json
{
  "mcp": {
    "servers": {
      "gitlab-agent": {
        "url": "http://localhost:9000/sse?token=glpat-xxxxxxxxxxxxxxxxxxxx"
      }
    }
  }
}
```

### 4. Web Interface
Open `gitlab.html` in your browser for direct interaction:
- Token-based authentication
- Real-time chat interface
- Tool execution with approval workflow
- Project context and quick actions

## 🛠️ Available Tools

### Project Management
- `list_projects` - List all accessible projects
- `create_repository` - Create new repositories
- `delete_repository` - Delete repositories (with soft delete option)
- `fork_repository` - Fork existing repositories
- `search_repositories` - Search projects by name

### Repository Operations
- `list_all_files` - List repository files
- `get_file_contents` - Read file contents
- `create_or_update_file` - Create or modify files
- `delete_file` - Delete files
- `push_files` - Push multiple files in single commit

### Branch & Merge Management
- `list_branches` - List branches
- `create_branch` - Create new branches
- `delete_branch` - Delete branches
- `protect_branch` - Protect branches from force-push
- `create_merge_request` - Create merge requests
- `merge_merge_request` - Merge merge requests

### Issue & Project Management
- `list_issues` - List issues
- `create_issue` - Create issues
- `close_issue` - Close issues
- `list_merge_requests` - List merge requests
- `list_labels` - List labels
- `list_milestones` - List milestones

### CI/CD & Automation
- `list_pipelines` - List CI/CD pipelines
- `trigger_pipeline` - Trigger pipelines
- `retry_pipeline` - Retry failed pipelines
- `cancel_pipeline` - Cancel running pipelines

### Bulk Operations
- `create_multiple_repositories` - Create multiple repos at once
- `delete_multiple_repositories` - Delete multiple repos at once
- `restore_multiple_projects` - Restore multiple deleted projects
- `delete_all_repositories` - Delete all repositories
- `restore_all_projects` - Restore all deleted projects

## 🎯 Example Workflows

### Create Multiple Repositories
```
User: Create repositories test1, test2, and test3 in the ai group
Agent: [Requests approval] → Creates all three repositories in one operation
```

### Bulk File Operations
```
User: Add README.md and .gitignore to the backend project
Agent: [Uses push_files to create both files in a single commit]
```

### Issue Management
```
User: Close all open issues in the frontend project
Agent: [Requests approval] → Closes all open issues at once
```

### Project Recovery
```
User: Restore the deleted test-project repository
Agent: [Checks deleted projects] → Restores the project before permanent deletion
```

## 🔒 Security Features

### Token Management
- **Per-Device PATs**: Each device can use its own GitLab token
- **No Token Storage**: Tokens are not persisted on the server
- **Scope Validation**: Verifies token has required `api` scope

### Approval Workflow
- **Write Operation Approval**: All destructive operations require explicit approval
- **Parameter Verification**: Ambiguous parameters are resolved with user input
- **Audit Trail**: All operations are logged with full context

### Access Control
- **Project-Level Permissions**: Respects GitLab project permissions
- **Namespace Validation**: Validates group/namespace access
- **Soft Delete Safety**: Default soft delete prevents accidental permanent loss

## 🌐 Network Deployment

### Multi-Device Support
The network version allows multiple devices to connect using their own GitLab tokens:

```bash
# Start network server
python gitlab_mcp_server_network.py

# Device 1 connects with their token
http://192.168.1.100:9000/sse?token=glpat-device1-token

# Device 2 connects with their token  
http://192.168.1.100:9000/sse?token=glpat-device2-token
```

### Docker Deployment
```dockerfile
FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
CMD ["python", "gitlab_mcp_server.py"]
```

## 📊 Monitoring & Health

### Health Endpoints
- `/health` - Server and Ollama status
- `/auth/verify` - Token validation
- `/user/token` - Token scope and expiration info

### Metrics
- Request/response timing
- Tool execution success rates
- Token validation status
- Ollama connection health

## 🤖 AI Integration

### Supported Models
- `llama3.1:8b` (default)
- Any Ollama-compatible model
- Custom model configurations

### Intent Classification
- Automatic classification of tool vs. chat requests
- Context-aware tool selection
- Smart parameter resolution

### Context Management
- Project and group caching
- Efficient API call minimization
- Background context refresh

## 🚀 Performance Optimizations

### Caching Strategy
- 5-minute context cache with background refresh
- Project/group data caching
- API response caching for read operations

### Streaming
- Real-time LLM response streaming
- Tool result streaming
- Progress indicators for long operations

### Error Handling
- Graceful degradation on API failures
- Retry logic for transient errors
- Detailed error messages with suggestions

## 📝 Development

### Adding New Tools
1. Add tool definition to `TOOLS` list in `gitlab_mcp_server.py`
2. Implement handler in `gitlab_fastapi.py`
3. Add parameter resolution rules if needed
4. Update documentation

### Testing
```bash
# Test FastAPI endpoints
curl http://localhost:8000/health

# Test MCP server
curl http://localhost:9000/health

# Run integration tests
python -m pytest tests/
```

### Contributing
1. Fork the repository
2. Create a feature branch
3. Add tests for new functionality
4. Update documentation
5. Submit a pull request

## 📋 Requirements

### GitLab Permissions
- **API Scope**: Personal access token with `api` scope
- **Project Access**: Appropriate permissions for target projects
- **Group Access**: Group membership for group operations

### System Requirements
- **Python**: 3.8+
- **Memory**: 2GB+ recommended for Ollama
- **Network**: Access to GitLab instance and Ollama server
- **Storage**: Minimal (configuration files only)

## 🔗 Related Projects

- [GitLab API Documentation](https://docs.gitlab.com/ee/api/)
- [MCP Protocol Specification](https://github.com/modelcontextprotocol/)
- [Ollama Documentation](https://github.com/jmorganca/ollama)

## 📄 License

This project is licensed under the MIT License - see the LICENSE file for details.

## 📞 Support

For support and questions:
- Create an issue in this repository

---

**Note**: This project requires a valid GitLab instance and appropriate permissions. Always test in a development environment before using in production.
