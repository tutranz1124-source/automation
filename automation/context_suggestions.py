"""Local metadata-only context suggestions; never selects or sends source automatically."""
import re
from pathlib import PurePosixPath

from .manual_bridge import MAX_CONTEXT_BYTES, MAX_CONTEXT_FILES
from .patches import validate_scope
from .disclosure import check_disclosure_path, check_disclosure_text

_MAX_TREE_BYTES = 4 * 1024 * 1024
_MAX_ENTRIES = 20000
_SOURCE_EXTENSIONS = frozenset({
    ".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".css", ".scss", ".json",
    ".md", ".txt", ".sql", ".java", ".kt", ".go", ".rs", ".cs", ".cpp",
    ".c", ".h", ".hpp", ".vue", ".svelte", ".rb", ".php", ".yaml", ".yml",
})
_PATH = re.compile(r"[A-Za-z0-9_./@+-]+")
_STOP = frozenset({"the", "and", "for", "with", "from", "this", "that", "fix",
                   "add", "update", "change", "make", "file", "files", "code", "task"})


def _tokens(value):
    # Split snake_case, punctuation and camelCase consistently.
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return {word for word in re.findall(r"[a-z0-9]+", value.lower())
            if len(word) >= 2 and word not in _STOP}


def rank_tree(raw, task, previous_paths, allowed, protected):
    if len(raw) > _MAX_TREE_BYTES or raw.count(b"\0") > _MAX_ENTRIES:
        raise ValueError("Repository metadata exceeds suggestion limits")
    if raw and not raw.endswith(b"\0"):
        raise ValueError("Malformed Git tree metadata")
    words = _tokens(task)
    previous = set(previous_paths)
    candidates = []
    for entry in raw.split(b"\0")[:-1]:
        meta, sep, name = entry.partition(b"\t")
        fields = meta.split()
        if not sep or len(fields) != 4:
            raise ValueError("Malformed Git tree entry")
        mode, kind, oid, size = fields
        if mode not in {b"100644", b"100755"} or kind != b"blob":
            continue
        if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", oid) or not size.isdigit():
            raise ValueError("Malformed Git blob metadata")
        count = int(size)
        if count == 0 or count > MAX_CONTEXT_BYTES:
            continue
        try:
            path = name.decode("utf-8", errors="strict")
            validate_scope(path, allowed, protected)
            check_disclosure_path(path)
            check_disclosure_text(path, field="source path")
        except (UnicodeError, ValueError):
            continue
        if not _PATH.fullmatch(path) or PurePosixPath(path).suffix.lower() not in _SOURCE_EXTENSIONS:
            continue
        filename = PurePosixPath(path).stem
        stem_matches = words & _tokens(filename)
        path_matches = (words & _tokens(path)) - stem_matches
        changed = path in previous
        score = 8 * len(stem_matches) + 3 * len(path_matches) + 10 * changed
        if not score:
            continue
        reasons = []
        if stem_matches:
            reasons.append("Task words match filename")
        if path_matches:
            reasons.append("Task words match directory or extension")
        if changed:
            reasons.append("Changed in previous iteration")
        candidates.append((score, count, path, reasons))
    chosen = []
    total = 0
    for score, count, path, reasons in sorted(candidates, key=lambda row: (-row[0], row[1], row[2])):
        if count > MAX_CONTEXT_BYTES - total:
            continue
        chosen.append({"path": path, "bytes": count, "reasons": reasons})
        total += count
        if len(chosen) == MAX_CONTEXT_FILES:
            break
    return chosen, total


def suggest_context(engine, session_id):
    with engine._exclusive(session_id):
        state = engine.store.get(session_id)
        profile = engine.store.get_profile(session_id)
        if state.state != "WAITING_FOR_PROVIDER" or state.pending_operation_id or engine._expired(state, profile):
            raise ValueError("Session not available for suggestions")
        # Same verified checkpoint boundary as actual prompt preparation.
        workspace = engine._assert_clean_or_recover(state, profile)
        task = engine.store.get_task(session_id)
        previous = ()
        if state.iteration:
            previous = engine.store.get_report(session_id, state.iteration).changed_files
        raw = engine.manager.git.run(workspace.path, "ls-tree", "-r", "-l", "-z", state.last_accepted_commit)
        files, total = rank_tree(raw, task, previous, profile.project.allowed_paths,
                                 profile.security.protected_paths)
        return {"revision": state.revision, "profile_digest": state.profile_digest,
                "base_commit": state.last_accepted_commit, "files": files,
                "total_bytes": total, "max_bytes": MAX_CONTEXT_BYTES, "max_files": MAX_CONTEXT_FILES}
