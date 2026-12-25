"""Prepare a read-only snapshot of one trusted GitHub checkout for the local MVP."""

import argparse
import json
import re
import subprocess
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("checkout", type=Path)
parser.add_argument("repository_id", type=int)
args = parser.parse_args()


def git(*command):
    return subprocess.check_output(["git", "-C", args.checkout, *command]).decode().strip()


remote = git("remote", "get-url", "origin").removesuffix(".git")
match = re.fullmatch(r"(?:https://github.com/|git@github.com:)([\w.-]+/[\w.-]+)", remote)
branch = git("branch", "--show-current")
if not match or not branch or not 0 < args.repository_id < 2**53:
    parser.error("Use a GitHub.com checkout on a named branch and its numeric repository ID.")
sha = git("rev-parse", "HEAD")
directory = Path(__file__).resolve().parents[1] / ".local/demo"
directory.mkdir(parents=True, exist_ok=True)
subprocess.run(
    [
        "git",
        "-C",
        args.checkout,
        "archive",
        "--prefix=repo/",
        "--format=tar.gz",
        "-o",
        directory / "source.tar.gz",
        sha,
    ],
    check=True,
)
data = dict(id=args.repository_id, url="https://github.com/" + match[1], branch=branch, sha=sha)
(directory / "repository.json").write_text(json.dumps(data))
print(f"Prepared {match[1]} at {sha[:7]}. Restart the API and worker after changing snapshots.")
