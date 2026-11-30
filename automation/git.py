"""Narrow local Git wrapper for trusted, conventional repositories only."""
from pathlib import Path
import os
import re
import shutil
import subprocess

from .paths import reject_redirect

_ALLOWED_CORE = {
    "core.repositoryformatversion", "core.filemode", "core.bare",
    "core.logallrefupdates", "core.ignorecase", "core.symlinks",
    "core.autocrlf", "core.safecrlf", "core.precomposeunicode",
    "core.longpaths", "core.fscache",
}
_ALLOWED_OTHER = {"user.name", "user.email", "init.defaultbranch"}
_REMOTE_KEY = re.compile(r"^(?:remote\..+\.(?:url|pushurl|fetch)|branch\..+\.(?:remote|merge))$")


class GitError(RuntimeError):
    pass


class Git:
    def __init__(self, hooks_dir: Path, executable: Path | None = None):
        if executable is not None and not executable.is_absolute():
            raise GitError("Git executable must be absolute")
        if os.name == "nt" and executable is None:
            # Avoid Windows shutil.which implicit CWD/PATHEXT behavior.
            found = next((str(Path(p) / "git.exe") for p in os.get_exec_path()
                          if Path(p).is_absolute() and (Path(p) / "git.exe").is_file()), None)
        else:
            dirs = [p for p in os.get_exec_path() if Path(p).is_absolute()]
            found = str(executable) if executable else (
                shutil.which("git", path=os.pathsep.join(dirs)) if dirs else None)
        if not found:
            raise GitError("Git executable not available")
        self.executable = Path(found).resolve(strict=True)
        if os.name == "nt" and self.executable.suffix.casefold() != ".exe":
            raise GitError("Git requires a native executable")
        reject_redirect(hooks_dir)
        self.hooks_dir = hooks_dir.resolve(strict=True)
        reject_redirect(self.hooks_dir)
        if not self.hooks_dir.is_dir() or any(self.hooks_dir.iterdir()):
            raise GitError("Hooks directory must be empty and dedicated")
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ATTR_NOSYSTEM": "1", "LC_ALL": "C",
        })

    def run(self, cwd: Path, *args: str, data: bytes | None = None) -> bytes:
        reject_redirect(self.hooks_dir)
        if any(self.hooks_dir.iterdir()):
            raise GitError("Hooks directory is no longer empty")
        try:
            result = subprocess.run(
                [str(self.executable), "-c", f"core.hooksPath={self.hooks_dir}",
                 "-c", "core.fsmonitor=false", "-c", "core.fscache=false",
                 "-c", f"core.attributesFile={os.devnull}",
                 "-c", "protocol.allow=never", "-C", str(cwd), *args],
                env=self.env, input=data, stdin=subprocess.DEVNULL if data is None else None, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=60, check=False, shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GitError("Git invocation failed") from exc
        if result.returncode:
            # Raw stderr may include repository secrets; keep default errors generic.
            raise GitError(f"Git operation failed ({args[0]}, exit {result.returncode})")
        return result.stdout

    def line(self, cwd: Path, *args: str) -> str:
        return self.run(cwd, *args).decode("utf-8", errors="strict").rstrip("\r\n")

    def validate_config(self, cwd: Path) -> None:
        raw = self.run(cwd, "config", "--local", "--no-includes", "--null", "--list")
        for entry in raw.decode("utf-8", errors="strict").split("\0"):
            if not entry:
                continue
            key = entry.split("\n", 1)[0].lower()
            if key not in _ALLOWED_CORE and key not in _ALLOWED_OTHER and not _REMOTE_KEY.fullmatch(key):
                raise GitError("Unsupported repository configuration; use a conventional local clone")

    def head(self, cwd: Path) -> str:
        sha = self.line(cwd, "rev-parse", "--verify", "HEAD^{commit}")
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
            raise GitError("Invalid Git commit identity")
        return sha

    def assert_visible_index(self, cwd: Path) -> None:
        """Never trust status/diff with hidden or conflicted index entries."""
        records = self.run(cwd, "ls-files", "-v", "-z").split(b"\0")
        if any(record and not record.startswith(b"H ") for record in records):
            raise GitError("Unsupported hidden or conflicted index entries")
        if self.run(cwd, "ls-files", "--unmerged", "-z"):
            raise GitError("Unmerged index entries")

    def clean(self, cwd: Path, *, include_ignored: bool = False) -> bool:
        self.assert_visible_index(cwd)
        args = ["status", "--porcelain=v1", "-z", "--untracked-files=all"]
        if include_ignored:
            args.append("--ignored")
        return not self.run(cwd, *args)
