"""Build a read-only comparison against the verified, immutable base commit."""

from difflib import SequenceMatcher
from io import StringIO

from packages.core import Failure
from packages.core.safety import check_text

MAX_SOURCE_BYTES = 2_000_000


def review_files(originals, changes, secrets):
    files = []
    for name, after in sorted(changes.items()):
        before = originals.get(name, "")
        try:
            check_text(before, secrets)
        except Failure:
            raise Failure("review_unavailable", "The original file contains sensitive material.") from None

        left = StringIO(before).readlines()
        right = StringIO(after).readlines()
        if len(left) * len(right) <= 4_000_000:
            edits = SequenceMatcher(None, left, right, autojunk=False).get_opcodes()
        elif before == after:
            edits = [("equal", 0, len(left), 0, len(right))]
        else:
            # Bound the comparison cost without omitting any text.
            edits = [("replace", 0, len(left), 0, len(right))]
        files.append({
            "path": name,
            "before": before,
            "after": after,
            "added": name not in originals,
            "edits": [
                {"kind": kind, "before_start": left_start, "before_end": left_end,
                 "after_start": right_start, "after_end": right_end}
                for kind, left_start, left_end, right_start, right_end in edits
            ],
        })
    return files
