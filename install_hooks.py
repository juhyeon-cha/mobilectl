"""Append a separate shell hook, preserving existing entries and a private backup."""
import json
import os
from pathlib import Path
import shlex
import sys
import time


def merge(data, command):
    groups = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
    entry = {"matcher": "Bash", "hooks": [
        {"type": "command", "command": command, "timeout": 5}
    ]}
    if entry not in groups:
        groups.append(entry)
    return data


def install(home):
    tool = home / ".local/bin/mobilectl"
    if not tool.is_file():
        raise RuntimeError(f"missing {tool}")
    command = shlex.join([sys.executable, str(tool), "hook"])
    updates = []
    for path in [home / ".claude/settings.json", home / ".codex/hooks.json"]:
        if path.is_symlink():
            raise RuntimeError(f"symlink: {path}")
        before = path.read_bytes() if path.exists() else b"{}"
        after = merge(json.loads(before), command)
        if after == json.loads(before):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        backup = path.with_name(path.name + ".before-mobilectl-" + str(time.time_ns()))
        with backup.open("xb") as f:
            f.write(before)
        print("backup", backup)
        temp = backup.with_suffix(".stage-" + str(time.time_ns()))
        with temp.open("x") as f:
            json.dump(after, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if json.loads(temp.read_bytes()) != after:
            raise RuntimeError("staging failed")
        updates.append((path, before, temp))
    for path, before, temp in updates:
        if (path.read_bytes() if path.exists() else b"{}") != before:
            raise RuntimeError(f"changed during installation: {path}")
        os.replace(temp, path)
        print("installed", path)


if __name__ == "__main__":
    os.umask(0o077)
    install(Path.home())
