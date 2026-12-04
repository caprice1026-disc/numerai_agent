"""Codex SDKの子スレッドと独立Reviewerをtoy課題で検証する。"""

import json
from pathlib import Path
import threading
import time
import uuid

from openai_codex import Codex, CodexConfig, Sandbox
from openai_codex.generated.v2_all import ListMcpServerStatusResponse


SCHEMA = {
    "type": "object",
    "properties": {"result": {"type": "integer"}},
    "required": ["result"],
    "additionalProperties": False,
}

RESTRICTED_CONFIG = (
    "features.apps=false", "features.plugins=false", "features.browser_use=false",
    "features.computer_use=false", "features.code_mode_host=false",
    "mcp_servers.numerai.enabled=false", "mcp_servers.node_repl.command=disabled",
    "mcp_servers.node_repl.enabled=false", "web_search=disabled",
)


def verify_mcp_scope(codex, thread):
    """SDKの実inventoryを確認し、MCPが有効なら実行を拒否する。"""
    cursor = None
    seen_cursors = set()
    observed = []
    while True:
        params = {"threadId": thread.id}
        if cursor is not None:
            params["cursor"] = cursor
        response = codex._client.request("mcpServerStatus/list", params, response_model=ListMcpServerStatusResponse)
        for server in response.data:
            status = server.runtime_status.value if server.runtime_status is not None else None
            observed.append({"name": server.name, "status": status, "tools": len(server.tools),
                             "resources": len(server.resources), "templates": len(server.resource_templates)})
            if status != "disabled" or server.tools or server.resources or server.resource_templates or server.tools_error:
                raise RuntimeError(f"MCP server is not fully disabled: {server.name}")
        cursor = response.next_cursor
        if cursor is None:
            return observed
        if cursor in seen_cursors:
            raise RuntimeError("MCP server status pagination repeated a cursor")
        seen_cursors.add(cursor)


def verify_thread_identity(codex, thread_id, role, parent_id):
    """保存されたthread属性を照合し、名前だけの役割分担を拒否する。"""
    thread = codex._client.thread_read(thread_id).thread
    if (thread.id != thread_id or thread.agent_role != role or thread.parent_thread_id != parent_id
            or (parent_id is None and thread.forked_from_id is not None)):
        raise ValueError("thread identity does not match the expected role and parent")
    return {"thread_id": thread.id, "role": thread.agent_role,
            "parent_thread_id": thread.parent_thread_id, "forked_from_id": thread.forked_from_id}


def run_turn(thread, prompt, timeout_seconds=120, output_schema=SCHEMA):
    """期限時にturnの中断を要求し、返却状態を確認する。"""
    handle = thread.turn(prompt, output_schema=output_schema)
    timed_out = threading.Event()
    interrupt_errors = []

    def interrupt():
        timed_out.set()
        try:
            handle.interrupt()
        except Exception as exc:
            interrupt_errors.append(str(exc))

    timer = threading.Timer(timeout_seconds, interrupt)
    timer.daemon = True
    timer.start()
    try:
        result = handle.run()
    finally:
        timer.cancel()
        timer.join(timeout=5)
    if timed_out.is_set():
        detail = f": {interrupt_errors[0]}" if interrupt_errors else ""
        raise TimeoutError(f"turn exceeded deadline{detail}")
    return result


def main():
    root = str(Path.cwd())
    output = Path("runs") / f"sdk-probe-{uuid.uuid4().hex}.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    report = {"started_at": time.time(), "status": "running", "usage_scope": "parent only; child usage unverified"}

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    save()
    try:
        run_probe(root, report, save)
        report["status"] = "completed"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = str(exc)
        raise
    finally:
        save()
        print(f"Report written to {output}")


def run_probe(root, report, save):
    with Codex(CodexConfig(cwd=root, config_overrides=RESTRICTED_CONFIG)) as codex:
        parent = codex.thread_start(cwd=root, sandbox=Sandbox.read_only)
        report["parent_thread_id"] = parent.id
        report["parent_mcp"] = verify_mcp_scope(codex, parent)
        save()
        result = run_turn(parent,
            "Use the configured custom agent types researcher, builder and evaluator to "
            "start three actual native subagents, one of each type, named researcher, builder "
            "and evaluator respectively. Ask researcher to suggest a simple arithmetic "
            "test, builder to calculate 2+3, evaluator to check the result is 5. "
            "Wait for all three and return the checked integer in the required JSON schema. "
            "Do not access files or network.",
        )
        report["parent_status"] = result.status.value
        report["parent_response"] = result.final_response
        report["parent_usage"] = result.usage.model_dump(mode="json") if result.usage else None
        report["items"] = [item.model_dump(mode="json", by_alias=True) for item in result.items]
        save()
        validate_result(result.status.value, result.final_response)
        started = {
            item["agentPath"].rsplit("/", 1)[-1]: item["agentThreadId"]
            for item in report["items"]
            if item.get("type") == "subAgentActivity" and item.get("kind") == "started"
        }
        completed = {
            item["agentThreadId"] for item in report["items"]
            if item.get("type") == "subAgentActivity" and item.get("kind") == "completed"
        }
        if set(started) != {"researcher", "builder", "evaluator"} or len(set(started.values())) != 3:
            raise ValueError("expected three distinct role threads")
        if not set(started.values()).issubset(completed):
            raise ValueError("not all role threads completed")
        report["role_threads"] = started
        report["role_identities"] = {
            role: verify_thread_identity(codex, thread_id, role, parent.id)
            for role, thread_id in started.items()
        }
        save()
        reviewer = codex.thread_start(cwd=root, sandbox=Sandbox.read_only)
        report["reviewer_thread_id"] = reviewer.id
        report["reviewer_mcp"] = verify_mcp_scope(codex, reviewer)
        save()
        if reviewer.id == parent.id or reviewer.id in started.values():
            raise ValueError("reviewer is not a distinct thread")
        review = run_turn(reviewer,
            "Independently check 2 + 3 and return the result in the required JSON schema. "
            "Do not access files or network.",
        )
        report["reviewer_status"] = review.status.value
        report["reviewer_response"] = review.final_response
        report["reviewer_usage"] = review.usage.model_dump(mode="json") if review.usage else None
        save()
        validate_result(review.status.value, review.final_response)
        report["reviewer_identity"] = verify_thread_identity(codex, reviewer.id, None, None)
        save()


def validate_result(status, response):
    if status != "completed" or response is None:
        raise ValueError("turn did not complete with a response")
    result = json.loads(response)
    if not isinstance(result, dict) or set(result) != {"result"} or type(result["result"]) is not int or result["result"] != 5:
        raise ValueError("unexpected toy result")


if __name__ == "__main__":
    main()
