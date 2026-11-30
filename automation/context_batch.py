"""Read explicitly selected committed blobs in two bounded-size Git queries."""
import re

_HEADER = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64}) blob ([0-9]+)")


def read_selected_blobs(git, cwd, commit, paths, max_bytes):
    if not paths:
        return {}
    # The caller has already validated scope; reject batch-protocol delimiters.
    if any(not path or any(c in path for c in "\r\n\0") for path in paths):
        raise ValueError("Invalid selected source path")
    queries = b"".join((commit + ":" + path + "\n").encode("utf-8") for path in paths)
    raw = git.run(cwd, "cat-file", "--batch-check", data=queries)
    headers = raw.splitlines()
    if len(headers) != len(paths):
        raise ValueError("Unexpected Git blob metadata")
    entries = []
    total = 0
    for header in headers:
        match = _HEADER.fullmatch(header)
        if not match:
            raise ValueError("Selected source is missing or not a blob")
        size = int(match[2])
        total += size
        if total > max_bytes:
            raise ValueError("Selected context exceeds byte limit")
        entries.append((match[1], size, header))
    # Read by immutable object IDs, never by worktree paths.
    payload = git.run(cwd, "cat-file", "--batch", data=b"".join(oid + b"\n" for oid, _, _ in entries))
    offset = 0
    sources = {}
    for path, (_, size, header) in zip(paths, entries):
        start = offset + len(header) + 1
        end = start + size
        if payload[offset:start] != header + b"\n" or payload[end:end + 1] != b"\n":
            raise ValueError("Unexpected Git blob response")
        data = payload[start:end]
        if len(data) != size or b"\0" in data:
            raise ValueError("Invalid selected source")
        sources[path] = data.decode("utf-8", errors="strict")
        offset = end + 1
    if offset != len(payload):
        raise ValueError("Unexpected trailing Git blob data")
    return sources
