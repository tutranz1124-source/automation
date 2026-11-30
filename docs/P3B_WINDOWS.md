# P3-B — Windows runner and feedback

Windows 10+ runner uses CreateProcessW extended attributes for creation-time job association and an explicit stdio handle list. Job kill-on-close, timeout, cancellation, process accounting and bounded pipe reads are implemented. pywin32 is a Windows-only dependency. No fallback to unmanaged subprocesses. Only native .exe entry points are accepted: e.g. use node.exe with an explicit locally approved script path rather than npm.cmd. Trusted mode requires explicit local approval and does not guarantee filesystem or network isolation. Windows behavior must be validated on Windows before release; job nesting, external process brokers, and local users/processes with equal privileges remain limitations.

ExecutionLogs records bounded raw bytes locally in SQLite per session, iteration, operation and command. Duplicate log records fail closed. Per-command limits do not bound aggregate lifetime database size; retention is deferred. OS account permissions apply; no encryption or Windows ACL hardening claimed. Provider feedback omits raw output, paths and free text by default; reviewed diagnostic sharing belongs to P4/P6.

References: Microsoft Learn UpdateProcThreadAttribute, InitializeProcThreadAttributeList, Job Objects; pywin32 win32job and win32pipe APIs.

Next P4: orchestrator must persist operation intent, local approvals, verification evidence, report, and authoritative workspace identity before exposing execution; reconcile partial operations without replaying them. No automated provider or user-facing execution command yet.
