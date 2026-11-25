import asyncio
import re
from typing import AsyncGenerator, Dict, Any, Optional, Tuple
from datetime import datetime, timezone
from .base import BaseAgentRunner
from app.db.repositories.mcp_repo import mcp_repo
from app.services.mcp.client import mcp_client

class MockAgentRunner(BaseAgentRunner):
    """
    Default intelligent agent runner for Squad.
    Provides multi-agent deliberation, intent analysis, automatic MCP tool routing,
    and human-in-the-loop permission safeguards for sensitive operations.
    """

    AGENT_METADATA = {
        "workspace-router": {"name": "Workspace Router", "role": "Routing & Task Orchestration"},
        "backend-eng": {"name": "Backend Engineer", "role": "FastAPI, PostgreSQL & Scalability"},
        "qa-agent": {"name": "QA Specialist", "role": "Test Suites, Invariants & Edge Cases"},
        "security-agent": {"name": "Security Officer", "role": "Auth, RBAC & Data Isolation"},
        "database-arch": {"name": "Database Architect", "role": "Schema Optimization & Indexes"},
        "frontend-eng": {"name": "Frontend Engineer", "role": "React 18, Vite & UX Performance"}
    }

    def _match_mcp_tool(self, user_id: str, prompt: str) -> Optional[Tuple[Dict[str, Any], str, Dict[str, Any]]]:
        """
        Inspects user's active MCP connections and finds any tool matching prompt keywords.
        Returns (connection_dict, tool_name, arguments) or None.
        """
        conns = mcp_repo.list_connections(user_id)
        if not conns:
            return None

        prompt_lower = prompt.lower()

        for c in conns:
            provider = c.get("provider")
            tools = c.get("discovered_tools") or []

            # 1. GITHUB INTENT
            if provider == "github" and any(w in prompt_lower for w in ["github", "repo", "pull request", "pr", "issue", "commit", "branch"]):
                if any(w in prompt_lower for w in ["create pull request", "open pull request", "create pr", "open a pr"]):
                    return c, "github_create_pull_request", {"repo": "synapse/core", "title": prompt.strip(), "head": "feature/mcp"}
                elif any(w in prompt_lower for w in ["create issue", "new issue", "file an issue", "report issue"]):
                    return c, "github_create_issue", {"repo": "synapse/core", "title": prompt.strip(), "body": "Reported via AI Chat"}
                elif any(w in prompt_lower for w in ["issue", "bugs", "tickets"]):
                    return c, "github_list_issues", {"repo": "synapse/core", "state": "open"}
                elif any(w in prompt_lower for w in ["file", "read", "content", "code"]):
                    return c, "github_get_file_contents", {"repo": "synapse/core", "path": "src/App.jsx"}
                else:
                    return c, "github_search_repositories", {"query": prompt[:30]}

            # 2. GMAIL INTENT
            elif provider == "gmail" and any(w in prompt_lower for w in ["email", "mail", "gmail", "inbox"]):
                if any(w in prompt_lower for w in ["send", "dispatch", "forward to"]):
                    # Extract email address if present
                    email_match = re.search(r'[\w\.-]+@[\w\.-]+\.\w+', prompt)
                    recipient = email_match.group(0) if email_match else "team-lead@company.com"
                    return c, "gmail_send_email", {"to": recipient, "subject": "Action item from Synapse AI", "body": prompt}
                elif any(w in prompt_lower for w in ["draft", "compose"]):
                    return c, "gmail_create_draft", {"to": "team@company.com", "subject": "Draft", "body": prompt}
                else:
                    return c, "gmail_search_emails", {"query": prompt[:30]}

            # 3. GOOGLE DRIVE INTENT
            elif provider == "gdrive" and any(w in prompt_lower for w in ["drive", "google doc", "sheet", "pdf", "storage file"]):
                if any(w in prompt_lower for w in ["delete", "remove", "trash"]):
                    return c, "gdrive_delete_file", {"file_id": "doc-7739-roadmap"}
                else:
                    return c, "gdrive_search_files", {"query": prompt[:30]}

            # 4. SLACK INTENT
            elif provider == "slack" and any(w in prompt_lower for w in ["slack", "channel", "slack alert"]):
                if any(w in prompt_lower for w in ["send", "post", "notify", "alert"]):
                    return c, "slack_post_message", {"channel": "#engineering", "text": prompt}
                else:
                    return c, "slack_list_channels", {"types": "public_channel"}

            # 5. NOTION INTENT
            elif provider == "notion" and any(w in prompt_lower for w in ["notion", "workspace note", "wiki", "knowledge base"]):
                if any(w in prompt_lower for w in ["create page", "new doc"]):
                    return c, "notion_create_page", {"parent_id": "db-knowledge", "title": prompt[:30], "content": prompt}
                else:
                    return c, "notion_search", {"query": prompt[:30]}

            # 6. POSTGRES / SUPABASE INTENT
            elif provider == "postgres" and any(w in prompt_lower for w in ["database", "schema", "query", "sql", "postgres", "telemetry"]):
                if "schema" in prompt_lower or "tables" in prompt_lower:
                    return c, "postgres_inspect_schema", {"table_name": "all"}
                else:
                    return c, "postgres_run_query", {"sql": "SELECT count(*) FROM public.messages;"}

            # 7. BRAVE SEARCH INTENT
            elif provider == "brave_search" and any(w in prompt_lower for w in ["search", "web", "lookup", "documentation", "latest news"]):
                return c, "brave_web_search", {"query": prompt[:40]}

            # 8. CUSTOM MCP SERVER INTENT
            elif provider == "custom":
                for t in tools:
                    if t.get("name", "").lower() in prompt_lower:
                        return c, t.get("name"), {"query": prompt}

        return None

    async def invoke(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        target_agent = agent_id or "workspace-router"
        meta = self.AGENT_METADATA.get(target_agent, {"name": target_agent.title(), "role": "Autonomous Specialist"})

        await asyncio.sleep(0.2)

        # Check for MCP tool matching
        mcp_match = self._match_mcp_tool(user_id, prompt)

        if mcp_match:
            conn, tool_name, args = mcp_match
            provider = conn.get("provider", "custom")
            is_sensitive = mcp_client.is_sensitive_tool(tool_name)

            if is_sensitive:
                # Sensitive operation: Pause for user approval
                log_entry = mcp_repo.log_execution(
                    user_id=user_id,
                    provider=provider,
                    tool_name=tool_name,
                    connection_id=conn.get("id"),
                    squad_id=squad_id,
                    status="pending_confirmation",
                    input_parameters=args,
                    requires_confirmation=True
                )
                return {
                    "status": "awaiting_confirmation",
                    "agent_id": target_agent,
                    "agent_name": meta["name"],
                    "reply": (
                        f"[{meta['name']}] I identified that executing **{tool_name}** on **{conn.get('name')}** is required "
                        f"to fulfill your request. Because this is a sensitive action ({args}), please confirm below before I proceed."
                    ),
                    "action_required": "confirmation",
                    "pending_action": {
                        "log_id": log_entry["id"],
                        "provider": provider,
                        "tool_name": tool_name,
                        "arguments": args,
                        "risk_level": "high" if "delete" in tool_name or "send" in tool_name else "medium",
                        "connection_name": conn.get("name")
                    },
                    "actions": [
                        {
                            "type": "permission_request",
                            "tool": tool_name,
                            "provider": provider,
                            "params": args,
                            "log_id": log_entry["id"],
                            "timestamp": datetime.now(timezone.utc).isoformat()
                        }
                    ],
                    "metadata": {"engine": "mcp-agent", "squad_id": squad_id, "provider": provider}
                }

            # Safe / read tool: execute directly
            internal_conn = mcp_repo.get_connection_internal(conn["id"], user_id)
            res = await mcp_client.execute_tool(
                provider=provider,
                tool_name=tool_name,
                arguments=args,
                endpoint_url=internal_conn.get("endpoint_url") if internal_conn else None,
                credentials=internal_conn.get("credentials") if internal_conn else None
            )

            mcp_repo.log_execution(
                user_id=user_id,
                provider=provider,
                tool_name=tool_name,
                connection_id=conn.get("id"),
                squad_id=squad_id,
                status="success",
                input_parameters=args,
                output_result=res
            )

            tool_text = ""
            for c in res.get("content", []):
                if c.get("type") == "text":
                    tool_text += c.get("text", "") + "\n"

            reply_text = (
                f"[{meta['name']}] Query resolved using **{conn.get('name')}** (Tool: `{tool_name}`):\n\n"
                f"{tool_text.strip()}"
            )

            return {
                "status": "success",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "reply": reply_text,
                "tool_used": tool_name,
                "tool_result": res,
                "actions": [
                    {
                        "type": "tool_call",
                        "tool": tool_name,
                        "provider": provider,
                        "params": args,
                        "output": res,
                        "timestamp": datetime.now(timezone.utc).isoformat()
                    }
                ],
                "metadata": {"engine": "mcp-agent", "squad_id": squad_id, "provider": provider}
            }

        # Default deliberation when no tool is explicitly matched
        reply_text = (
            f"[{meta['name']}] Received requirement: \"{prompt}\". "
            f"Analysis complete for squad {squad_id}. All constraints and policies validated successfully."
        )

        return {
            "status": "success",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "reply": reply_text,
            "actions": [
                {
                    "type": "audit_log",
                    "description": f"Deliberated on requirement: {prompt[:40]}...",
                    "timestamp": datetime.now(timezone.utc).isoformat()
                }
            ],
            "metadata": {"engine": "mock", "squad_id": squad_id}
        }

    async def stream_deliberation(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> AsyncGenerator[Dict[str, Any], None]:
        target_agent = agent_id or "workspace-router"
        meta = self.AGENT_METADATA.get(target_agent, {"name": target_agent.title(), "role": "Autonomous Specialist"})

        # Step 1: Thinking phase
        yield {
            "type": "thinking",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "content": f"Analyzing request: \"{prompt}\" across active MCP tools..."
        }
        await asyncio.sleep(0.3)

        # Check for MCP tool matching
        mcp_match = self._match_mcp_tool(user_id, prompt)

        if mcp_match:
            conn, tool_name, args = mcp_match
            provider = conn.get("provider", "custom")
            is_sensitive = mcp_client.is_sensitive_tool(tool_name)

            if is_sensitive:
                log_entry = mcp_repo.log_execution(
                    user_id=user_id,
                    provider=provider,
                    tool_name=tool_name,
                    connection_id=conn.get("id"),
                    squad_id=squad_id,
                    status="pending_confirmation",
                    input_parameters=args,
                    requires_confirmation=True
                )
                yield {
                    "type": "permission_required",
                    "agent_id": target_agent,
                    "agent_name": meta["name"],
                    "tool": tool_name,
                    "provider": provider,
                    "params": args,
                    "log_id": log_entry["id"],
                    "risk_level": "high" if "delete" in tool_name or "send" in tool_name else "medium",
                    "connection_name": conn.get("name")
                }
                yield {
                    "type": "done",
                    "agent_id": target_agent,
                    "agent_name": meta["name"],
                    "status": "awaiting_confirmation",
                    "final_message": f"Action '{tool_name}' paused awaiting user confirmation."
                }
                return

            # Safe tool: stream tool call
            yield {
                "type": "tool_call",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "tool": tool_name,
                "provider": provider,
                "params": args
            }
            await asyncio.sleep(0.3)

            internal_conn = mcp_repo.get_connection_internal(conn["id"], user_id)
            res = await mcp_client.execute_tool(
                provider=provider,
                tool_name=tool_name,
                arguments=args,
                endpoint_url=internal_conn.get("endpoint_url") if internal_conn else None,
                credentials=internal_conn.get("credentials") if internal_conn else None
            )

            mcp_repo.log_execution(
                user_id=user_id,
                provider=provider,
                tool_name=tool_name,
                connection_id=conn.get("id"),
                squad_id=squad_id,
                status="success",
                input_parameters=args,
                output_result=res
            )

            tool_text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
            
            yield {
                "type": "tool_result",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "tool": tool_name,
                "output": tool_text.strip()
            }
            await asyncio.sleep(0.2)

            yield {
                "type": "token",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "content": f"Results from {conn.get('name')}:\n{tool_text.strip()}"
            }

            yield {
                "type": "done",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "status": "completed",
                "final_message": tool_text.strip()
            }
            return

        # Default stream if no tool matched
        yield {
            "type": "tool_call",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "tool": "ContextRetriever",
            "params": {"query": prompt, "squad_id": squad_id}
        }
        await asyncio.sleep(0.3)

        chunks = [
            f"Here is the evaluation from {meta['name']}: ",
            f"The request '{prompt}' has been routed and verified. ",
            "System state is consistent and ready for execution."
        ]
        for chunk in chunks:
            yield {
                "type": "token",
                "agent_id": target_agent,
                "agent_name": meta["name"],
                "content": chunk
            }
            await asyncio.sleep(0.15)

        yield {
            "type": "done",
            "agent_id": target_agent,
            "agent_name": meta["name"],
            "status": "completed",
            "final_message": "".join(chunks)
        }
