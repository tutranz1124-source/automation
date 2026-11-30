"""Conservative outbound context guard, not a comprehensive secret scanner."""
import re

from .paths import relative_path

_PRIVATE_NAMES = frozenset({
    "credentials", "credentials.json", "credentials.yaml", "credentials.yml",
    "secrets.json", "secrets.yaml", "secrets.yml", "secrets.toml", "secrets.ini",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "auth.json", "token.json",
    "tokens.json", "service-account.json", "service_account.json",
    ".dockerconfigjson", ".git-credentials", ".htpasswd", ".envrc",
    ".secrets", ".credentials", ".vault-token", ".kubeconfig",
})
_PRIVATE_DIRS = frozenset({
    ".config", ".docker", ".kube", ".terraform", ".secrets", "secrets",
    ".credentials", "credentials", ".codex", ".claude", ".gemini",
})
_PRIVATE_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".jks", ".keystore",
                     ".kdbx", ".tfstate", ".tfstate.backup", ".sqlite", ".sqlite3", ".db")

# Only recognizable literal signatures. No arbitrary entropy scoring, automatic
# redaction, or claims that unknown credentials can be detected.
_SIGNATURES = tuple(re.compile(pattern) for pattern in (
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----",
    r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b",
    r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    r"\bxox[baprs]-[A-Za-z0-9-]{20,}",
    r"\bsk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{24,}",
    r"\bAIza[A-Za-z0-9_-]{35}\b",
    r"(?i)\b(?:https?|postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqps?)://[^/\s:@]+:[^/\s@]+@",
    r"(?i)\bauthorization\s*['\"]?\s*[:=]\s*['\"]?\s*bearer\s+[A-Za-z0-9._~+/-]{24,}",
))


def check_disclosure_path(path: str) -> None:
    parts = tuple(part.casefold() for part in relative_path(path))
    if (any(part in _PRIVATE_NAMES or part in _PRIVATE_DIRS
            or part.startswith(".env.") or part.endswith(_PRIVATE_SUFFIXES)
            for part in parts)
            or parts[-1].startswith(("service-account-", "service_account-", "credentials.", "secrets."))):
        raise ValueError("Sensitive context path is not eligible for disclosure")


def check_disclosure_text(value: str, *, field: str) -> None:
    if any(pattern.search(value) for pattern in _SIGNATURES):
        # Do not echo the matched value, source line, or filename. The caller
        # supplies only a fixed field label, never provider-controlled text.
        raise ValueError("Possible credential in " + field + "; review locally before sharing")


def check_diagnostic_note(note: str) -> None:
    if not isinstance(note, str) or len(note) > 2000 or "\x00" in note:
        raise ValueError("Invalid reviewed diagnostic note")
    check_disclosure_text(note, field="diagnostic note")
