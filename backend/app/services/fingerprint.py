"""Content fingerprint: SHA-256 of normalized text.

The same normalized text always gives the same 64-character hex digest; any
difference gives a different digest (a collision is practically impossible).
It is a compact identity for equality checks, NOT encryption: the text cannot
be recovered from it, which is why the text itself is stored too.

Python's built-in ``hash()`` must not be used for this: it is randomized per
process, so values would not match across restarts.
"""

import hashlib


def content_hash(normalized_text: str) -> str:
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()
