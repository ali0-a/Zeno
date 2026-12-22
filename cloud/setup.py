"""Create a worker token without printing it or overwriting an existing token."""
import os
import secrets
from pathlib import Path

directory = Path(".zeno-secrets")
if directory.is_symlink():
    raise SystemExit("Refusing a symlink for the private token directory.")
directory.mkdir(exist_ok=True, mode=0o700)
directory.chmod(0o700)
target = directory / "desktop-token"
if target.exists() or target.is_symlink():
    print("Existing worker-token file preserved.")
else:
    # The 0700 parent protects host access. The mounted file is readable by the non-root containers.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
    with os.fdopen(fd, "w") as file:
        file.write(secrets.token_urlsafe(32) + "\n")
    print("Created the worker token in .zeno-secrets/. Keep it local; it is excluded from Git.")
