"""固定の合成課題で、Codex SDK と生成要求の台帳を照合する。"""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path

from openai_codex import ApprovalMode, Codex, CodexConfig, Sandbox

from meta_research.response_meter import OpenAIResponses, ResponseMeter, metered_endpoint
from orchestrator.sdk_probe import RESTRICTED_CONFIG, run_turn, verify_mcp_scope
from registry.store import Registry, _json


def exercise_sdk(directory, meter):
    root = Path(directory).resolve()
    root.mkdir(exist_ok=False)
    home = root / "local-provider-home"
    home.mkdir()
    restricted = tuple(setting for setting in RESTRICTED_CONFIG if not setting.startswith("mcp_servers."))
    prefix = "model_providers.local_meter"
    with metered_endpoint(meter) as url:
        options = restricted + (
            f'{prefix}.name="Controlled Responses test"', f"{prefix}.base_url={_json(url)}",
            f'{prefix}.wire_api="responses"', f"{prefix}.requires_openai_auth=false",
            f"{prefix}.supports_websockets=false", f"{prefix}.request_max_retries=0", f"{prefix}.stream_max_retries=0",
            'model_provider="local_meter"', f"model={_json(meter.model)}", 'features.shell_tool=false', 'mcp_servers={}',
        )
        env = {"CODEX_HOME": str(home), "OPENAI_API_KEY": "", "NUMERAI_META_OPENAI_API_KEY": ""}
        with Codex(CodexConfig(cwd=str(root), config_overrides=options, env=env)) as codex:
            thread = codex.thread_start(cwd=str(root), model=meter.model, model_provider="local_meter",
                                        config={"model_reasoning_effort": "low"}, sandbox=Sandbox.read_only,
                                        approval_mode=ApprovalMode.deny_all)
            verify_mcp_scope(codex, thread)
            observed = thread.read().thread
            if observed.model != meter.model or observed.model_provider != "local_meter":
                raise ValueError("Codex did not use the registered local provider")
            result = run_turn(thread, 'Return {"result":0} for this synthetic transport check.', timeout_seconds=90)
    if result.status.value != "completed" or json.loads(result.final_response) != {"result": 0} or result.usage is None:
        raise ValueError("synthetic provider check did not complete")
    with closing(Registry(meter.path)) as registry:
        rows = registry.connection.execute("SELECT result FROM attempts WHERE trial_id=? AND stage='provider-request' "
                                           "AND status='succeeded'", (meter.study_arm,)).fetchall()
    if len(rows) != 1:
        raise ValueError("provider check did not record exactly one successful request")
    provider_usage = json.loads(rows[0][0])
    fields = ("input_tokens", "output_tokens", "total_tokens")
    if any(getattr(result.usage.total, field) != provider_usage[field] for field in fields):
        raise ValueError("SDK usage disagrees with metered provider usage")
    return {field: provider_usage[field] for field in fields}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("model")
    parser.add_argument("--tokens", type=int, required=True)
    parser.add_argument("--output-limit", type=int, required=True)
    args = parser.parse_args()
    upstream = OpenAIResponses(os.environ.get("NUMERAI_META_OPENAI_API_KEY"))
    args.directory.mkdir(exist_ok=False)
    meter = ResponseMeter(args.directory / "ledger.sqlite", "transport-probe", model=args.model,
                          token_budget=args.tokens, request_budget=1, output_limit=args.output_limit, upstream=upstream)
    print(_json(exercise_sdk(args.directory / "sdk", meter)))


if __name__ == "__main__":
    main()
