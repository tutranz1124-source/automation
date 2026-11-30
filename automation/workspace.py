"""Managed worktree creation. No cleanup of ambiguous or foreign worktrees."""
from dataclasses import dataclass
from pathlib import Path
import json
import os
import re
import uuid

from .git import Git, GitError
from .paths import check_tree_paths, reject_redirect


class WorkspaceError(RuntimeError):
    pass


def _within(left: Path, right: Path) -> bool:
    return left == right or left.is_relative_to(right)


@dataclass(frozen=True)
class ManagedWorkspace:
    origin: Path
    common_dir: Path
    path: Path
    branch: str
    original_commit: str
    lock_token: str


class WorkspaceManager:
    """A durable exclusive lock is deliberately retained on ambiguous failure.

    A stale lock requires explicit operator recovery. P4 will reconcile intents.
    """
    def __init__(self, git: Git, worktrees: Path, *, runtime_root: Path | None = None):
        self.git = git
        reject_redirect(worktrees)
        self.worktrees = worktrees.resolve(strict=True)
        reject_redirect(self.worktrees)
        if not self.worktrees.is_dir():
            raise WorkspaceError("Invalid worktree storage")
        self.runtime_root = None
        if runtime_root is not None:
            reject_redirect(runtime_root)
            self.runtime_root = runtime_root.resolve(strict=True)
            if not self.runtime_root.is_dir() or self.worktrees != self.runtime_root / "worktrees":
                raise WorkspaceError("Invalid runtime/worktree boundary")

    def _assert_storage(self, origin: Path):
        for path in (self.runtime_root, self.worktrees):
            if path is None:
                continue
            reject_redirect(path)
            if not path.is_dir() or path.resolve(strict=True) != path:
                raise WorkspaceError("Managed storage is redirected or missing")
            if _within(path, origin) or _within(origin, path):
                raise WorkspaceError("Managed storage must be outside the origin")

    def _origin(self, requested: Path) -> tuple[Path, Path]:
        origin = requested.resolve(strict=True)
        self._assert_storage(origin)
        if not origin.is_dir():
            raise WorkspaceError("Origin must be a directory")
        marker = origin / ".git"
        reject_redirect(marker)
        # First version only accepts an ordinary primary clone, not linked origins.
        if not marker.is_dir():
            raise WorkspaceError("Expected a primary Git worktree")
        self._validate_common(marker)
        # Validate local config before checkout or status.
        self.git.validate_config(origin)
        actual = Path(self.git.line(origin, "rev-parse", "--show-toplevel")).resolve(strict=True)
        common = Path(self.git.line(origin, "rev-parse", "--path-format=absolute",
                                    "--git-common-dir")).resolve(strict=True)
        if actual != origin or common != marker.resolve(strict=True):
            raise WorkspaceError("Unexpected repository layout")
        return origin, common

    @staticmethod
    def _validate_common(common: Path) -> None:
        if not common.is_dir() or common.resolve(strict=True) != common:
            raise WorkspaceError("Repository metadata is not canonical")
        for name in ("", "config", "HEAD", "index", "objects", "objects/info",
                     "refs", "worktrees", "info", "packed-refs", "logs"):
            reject_redirect(common / name)
        for name in ("objects/info/alternates", "objects/info/http-alternates",
                     "commondir", "config.worktree", "info/grafts"):
            path = common / name
            reject_redirect(path)
            if path.exists():
                raise WorkspaceError("Unsupported repository metadata")

    @staticmethod
    def _read_marker(path: Path) -> str:
        reject_redirect(path)
        if not path.is_file() or path.stat().st_nlink != 1:
            raise WorkspaceError("Invalid worktree metadata marker")
        with path.open("rb") as stream:
            data = stream.read(8193)
        if len(data) > 8192 or b"\0" in data:
            raise WorkspaceError("Invalid worktree metadata size")
        return data.decode("utf-8", errors="strict").rstrip("\r\n")

    def _validate_link(self, workspace: ManagedWorkspace) -> None:
        """Check conventional absolute links before invoking Git in the worktree."""
        common = workspace.common_dir
        if common != workspace.origin / ".git":
            raise WorkspaceError("Unexpected common repository directory")
        self._validate_common(common)
        metadata = common / "worktrees" / workspace.lock_token
        reject_redirect(metadata)
        if not metadata.is_dir() or metadata.resolve(strict=True) != metadata:
            raise WorkspaceError("Worktree metadata directory missing or redirected")
        for name in ("HEAD", "index", "logs"):
            reject_redirect(metadata / name)
        alternate = metadata / "config.worktree"
        reject_redirect(alternate)
        if alternate.exists():
            raise WorkspaceError("Worktree-specific configuration unsupported")
        pointer = self._read_marker(workspace.path / ".git")
        if not pointer.startswith("gitdir: "):
            raise WorkspaceError("Invalid worktree link")
        target = Path(pointer[8:])
        backlink = Path(self._read_marker(metadata / "gitdir"))
        relative_common = Path(self._read_marker(metadata / "commondir"))
        if (not target.is_absolute() or target.resolve(strict=True) != metadata
                or not backlink.is_absolute()
                or backlink.resolve(strict=True) != workspace.path / ".git"
                or relative_common != Path("../..")):
            raise WorkspaceError("Worktree metadata link mismatch")

    @staticmethod
    def _lock_path(common: Path) -> Path:
        return common / "local-ai-orchestrator.lock"

    def _acquire(self, common: Path, token: str) -> None:
        path = self._lock_path(common)
        payload = json.dumps({"token": token, "pid": os.getpid()}).encode("utf-8")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError as exc:
            raise WorkspaceError("Repository is locked; do not remove without recovery") from exc
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())

    def _assert_lock(self, common: Path, token: str) -> None:
        path = self._lock_path(common)
        reject_redirect(path)
        try:
            if not path.is_file() or path.stat().st_nlink != 1:
                raise WorkspaceError("Invalid repository lock file")
            with path.open("rb") as stream:
                raw = stream.read(4097)
            if len(raw) > 4096 or json.loads(raw)["token"] != token:
                raise WorkspaceError("Repository lock ownership changed")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise WorkspaceError("Repository lock cannot be verified") from exc

    def _release(self, common: Path, token: str) -> None:
        self._assert_lock(common, token)
        self._lock_path(common).unlink()

    def _validate_tree(self, origin: Path, sha: str) -> None:
        entries = self.git.run(origin, "ls-tree", "-r", "-z", sha).split(b"\0")
        paths = []
        for entry in entries:
            if not entry:
                continue
            metadata, name = entry.split(b"\t", 1)
            mode, kind, _ = metadata.split(b" ", 2)
            if mode not in {b"100644", b"100755"} or kind != b"blob":
                raise WorkspaceError("Symlinks and submodules are unsupported")
            paths.append(name.decode("utf-8", errors="strict"))
        check_tree_paths(paths)

    def create(self, requested: Path, *, token: str | None = None,
               expected_commit: str | None = None) -> ManagedWorkspace:
        origin, common = self._origin(requested)
        token = token or uuid.uuid4().hex
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise WorkspaceError("Invalid worktree token")
        branch = "automation/" + token
        path = self.worktrees / token
        self._acquire(common, token)
        mutation_started = False
        try:
            # Reject dirty source, never stash/reset/switch the original.
            if not self.git.clean(origin):
                raise WorkspaceError("Original worktree is dirty")
            sha = self.git.head(origin)
            if expected_commit is not None and sha != expected_commit:
                raise WorkspaceError("Original HEAD changed before creation")
            self._validate_tree(origin, sha)
            metadata = common / "worktrees" / token
            reject_redirect(path)
            reject_redirect(metadata)
            if path.exists() or metadata.exists():
                raise WorkspaceError("Worktree destination or metadata already exists")
            mutation_started = True
            self.git.run(origin, "worktree", "add", "-b", branch, str(path), sha)
            managed = ManagedWorkspace(origin, common, path, branch, sha, token)
            self.assert_owned(managed)
            if self.git.head(path) != sha or not self.git.clean(path, include_ignored=True):
                raise WorkspaceError("New workspace failed verification")
            return managed
        except BaseException:
            if not mutation_started:
                self._release(common, token)
            # On any potentially partial Git mutation, preserve lock and evidence.
            raise

    def assert_owned(self, workspace: ManagedWorkspace) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", workspace.lock_token):
            raise WorkspaceError("Invalid workspace identity")
        if (workspace.path != self.worktrees / workspace.lock_token
                or workspace.branch != "automation/" + workspace.lock_token):
            raise WorkspaceError("Unexpected workspace identity")
        self._assert_storage(workspace.origin)
        reject_redirect(workspace.path)
        if workspace.path.resolve(strict=True) != workspace.path:
            raise WorkspaceError("Managed worktree is redirected")
        self._validate_link(workspace)
        self._assert_lock(workspace.common_dir, workspace.lock_token)
        self.git.validate_config(workspace.path)
        actual = Path(self.git.line(workspace.path, "rev-parse", "--show-toplevel")).resolve(strict=True)
        common = Path(self.git.line(workspace.path, "rev-parse", "--path-format=absolute",
                                    "--git-common-dir")).resolve(strict=True)
        branch = self.git.line(workspace.path, "symbolic-ref", "HEAD")
        if actual != workspace.path or common != workspace.common_dir or branch != "refs/heads/" + workspace.branch:
            raise WorkspaceError("Managed worktree ownership mismatch")

    def release_clean(self, workspace: ManagedWorkspace) -> None:
        """Remove only a verified clean worktree; retain branch and all commits."""
        self.assert_owned(workspace)
        if not self.git.clean(workspace.path, include_ignored=True):
            raise WorkspaceError("Refusing to remove a dirty managed worktree")
        self.git.run(workspace.origin, "worktree", "remove", str(workspace.path))
        if workspace.path.exists():
            raise WorkspaceError("Worktree removal could not be verified")
        self._release(workspace.common_dir, workspace.lock_token)
