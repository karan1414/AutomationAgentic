import re
from pathlib import PurePosixPath

from packages.core import Failure

SECRET = re.compile(
    r"(?i)github_pat_|gh[pousr]_[\w]{16,}|sk-[\w-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY|AKIA[A-Z0-9]{16}|(?:password|api[_-]?key|token)\s*[:=]\s*['\"][^'\"]+['\"]"
)


def safe_path(name: str):
    p = PurePosixPath(name)
    if (
        not name
        or not p.parts
        or p.is_absolute()
        or str(p) != name
        or "\\" in name
        or any(not part or part.lower() in {"..", ".", ".git"} for part in p.parts)
        or any(ord(ch) < 32 for ch in name)
    ):
        raise Failure("unsafe_change", "Unsafe repository path.")
    return p


def check_text(text: str, secrets=()):
    if SECRET.search(text) or any(s and len(s) >= 4 and s in text for s in secrets):
        raise Failure(
            "unsafe_change", "Sensitive material detected. Replace it with a secret reference."
        )
