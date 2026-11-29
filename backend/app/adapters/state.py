"""Owner-only writable state for v0.3.0 control features.

Everything the backend writes lives under one directory (default
``~/.local/state/rdk-platform``; the user units name it ``%h/.local/state/rdk-platform``). Files are
written atomically with mode 0600 and symlinks are never followed.
"""

import json
import os
import tempfile
from pathlib import Path


class StateError(RuntimeError):
    pass


class StateDir:
    def __init__(self, root: Path):
        self.root = Path(root)

    def ensure(self, *parts) -> Path:
        path = self.root.joinpath(*parts)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink():
            raise StateError(f"{path} must not be a symlink")
        return path

    def path(self, *parts) -> Path:
        return self.root.joinpath(*parts)

    def write_text(self, name, text: str, mode=0o600) -> Path:
        target = self.path(name)
        self.ensure(*Path(name).parent.parts)
        if target.is_symlink():
            raise StateError(f"{target} must not be a symlink")
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return target

    def read_json(self, name, default=None):
        target = self.path(name)
        if target.is_symlink():
            raise StateError(f"{target} must not be a symlink")
        try:
            return json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
        except (OSError, ValueError) as error:
            raise StateError(f"{target.name} is unreadable") from error

    def write_json(self, name, value) -> Path:
        return self.write_text(name, json.dumps(value, indent=2, sort_keys=True) + "\n")
