"""Minimal typed JSON boundary inside the agent container. No host callbacks."""

import json
import os
from dataclasses import asdict, is_dataclass
from pathlib import Path

from packages.core import Evidence, Failure, Patch, Scenario, Snapshot
from packages.generation import Agent


def invoke(data):
    os.environ.update(data["model"])
    agent = Agent(data["project"], data["credentials"])
    snap = Snapshot(Path("/tmp/repo"), data["sha"])
    if data["action"] == "analyse":
        return agent.analyse(snap)
    scenario = Scenario(**data["scenario"])
    if data["action"] == "retrieve":
        return agent.retrieve(snap, data["rules"], scenario)
    if data["action"] == "inspect":
        return agent.inspect(scenario, data["candidates"])
    return agent.generate(
        snap,
        data["rules"],
        scenario,
        data["candidates"],
        Evidence(**data["evidence"]),
        Patch(**data["prior"]) if data["prior"] else None,
        data["diagnostics"],
    )


if __name__ == "__main__":
    payload = Path("/tmp/input.json")
    data = json.loads(payload.read_text())
    payload.unlink()
    try:
        response = invoke(data)
        output = {"result": asdict(response) if is_dataclass(response) else response}
    except Failure as exc:
        output = {"error": exc.code, "summary": exc.summary}
    Path("/tmp/result.json").write_text(json.dumps(output))
