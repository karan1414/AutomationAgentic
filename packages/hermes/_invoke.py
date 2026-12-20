"""Read one untrusted prompt on stdin inside a fresh, tool-free Hermes profile."""

import contextlib
import json
import os
import sys

with contextlib.redirect_stdout(sys.stderr):
    from run_agent import AIAgent

    agent = AIAgent(
        model=os.environ["HERMES_MODEL"],
        base_url=os.environ["HERMES_BASE_URL"],
        api_key=os.environ["HERMES_API_KEY"],
        provider="custom",
        api_mode="chat_completions",
        enabled_toolsets=[],
        quiet_mode=True,
        max_iterations=1,
        skip_context_files=True,
        skip_background_review=True,
        skip_memory=True,
        run_budget_seconds=100,
    )
    if agent.tools or agent.valid_tool_names:
        raise RuntimeError("Hermes must run without tools")
    result = agent.run_conversation(user_message=sys.stdin.read())
    if result.get("failed") or result.get("error"):
        raise RuntimeError("Hermes request failed")
    response = result["final_response"]
print(json.dumps(response))
