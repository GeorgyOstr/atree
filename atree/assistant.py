"""The cleanup assistant: a coding agent opened in its own folder with a tree snapshot."""
import json
import os
import shlex
import sys
import threading
import time

from . import ops
from .agents import BY_NAME, OpError
from .agents.base import fmt_tokens, tildify
from .fsutil import atomic_write
from .scan import scan_all

AGENT_DIR = os.path.join(ops.DATA, "agent")
MAX_FOLDERS = 40  # folders listed in the guide; every talk is in tree.json
APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "atree.py")

GUIDE = """\
# atree assistant

You help the user keep their coding-agent talks tidy: sessions of Claude Code, Codex,
Gemini CLI, OpenCode and Copilot CLI, grouped by the folder each was started in.
Spot what could be archived or deleted, talks filed under the wrong folder,
duplicates, and follow-up work worth noting as a task. Talk it through first and only
change anything once the user agrees.

## What you can see

- `tree.json` is a snapshot of every talk, rewritten each time the user opens you.
  Per talk: key, agent, folder, title, first_prompt, started, updated, prompts,
  context_tokens, total_tokens, running, archived, parent (the talk that spawned it)
  and file (its transcript, or its archive when archived).
- `tasks.json` is the user's task notepad.
- Read a transcript at its `file` path when you need the details.
- `tree.json` is large: never read it whole. Query the rows you need with jq, e.g.
    jq -r '.talks[] | select(.folder | endswith("/light")) | [.key, (.title // "")[:80], .updated, .prompts, .archived] | @tsv' tree.json
    jq -r '.talks[] | select((.archived | not) and .prompts <= 1) | [.key, .folder, (.title // "")[:80]] | @tsv' tree.json

## How to change things

Never edit transcripts, archives or atree's own files yourself. Use these commands,
each of which prints what it did:

    ./atree archive KEY...        pack talks away (undo with restore)
    ./atree restore KEY...        bring archived talks back
    ./atree delete KEY...         delete archived talks for good (archived only)
    ./atree move FOLDER KEY...    file talks under another folder (Claude, Codex)
    ./atree task "TEXT"           add a task to the notepad
    ./atree tree                  refresh tree.json

Running talks can't be archived or moved.
"""


def is_own(s):
    cwd = s.get("cwd") or ""
    return cwd == AGENT_DIR or cwd.startswith(AGENT_DIR.rstrip("/") + "/")


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else None


def _row(s):
    return {
        "key": s["key"], "agent": s["tool"], "folder": s["cwd"], "title": s["title"],
        "first_prompt": (s.get("first_msg") or "")[:300],
        "started": _when(s.get("created")), "updated": _when(s.get("updated")),
        "prompts": s.get("prompts"), "context_tokens": s.get("context"),
        "total_tokens": s.get("tokens"), "running": bool(s.get("live")),
        "archived": bool(s.get("archived")), "parent": s.get("parent"),
        "file": s.get("archive") if s.get("archived") else s.get("path"),
    }


def status(talks, tasks, written):
    counts = {}
    for t in talks:
        counts[t["agent"]] = counts.get(t["agent"], 0) + 1
    labels = ", ".join("%d %s" % (n, BY_NAME[a].label if a in BY_NAME else a) for a, n in counts.items())
    folders = {}
    for t in talks:
        folders.setdefault(t["folder"], []).append(t)
    lines = [
        "## Current state (written %s; refreshed each time the user opens you)" % written, "",
        "%d talks (%s) in %d folders · %d running · %d archived" % (
            len(talks), labels, len(folders), sum(t["running"] for t in talks),
            sum(t["archived"] for t in talks)), "",
    ]
    tasks = [t for t in tasks if isinstance(t, dict)] if isinstance(tasks, list) else []
    done = sum(bool(t.get("done")) for t in tasks)
    lines.append("Tasks: %d open, %d done" % (len(tasks) - done, done))
    lines += ["- [%s] %s" % ("x" if t.get("done") else " ", t.get("text", "")) for t in tasks]
    running = [t["key"] for t in talks if t["running"]]
    lines += ["", "Running (can't be archived or moved): " + (", ".join(running) or "none")]
    lines += ["", "### Folders", "",
              "One line each, most recently active first: folder · talks (archived, running) · "
              "last active · tokens used. Per-talk rows are in tree.json.", ""]
    order = sorted(folders, key=lambda f: max(t["updated"] or "" for t in folders[f]), reverse=True)
    for f in order[:MAX_FOLDERS]:
        group = folders[f]
        archived, live = sum(t["archived"] for t in group), sum(t["running"] for t in group)
        last = max(t["updated"] or "" for t in group)
        lines.append("- %s · %d (%d archived%s) · %s · %s" % (
            tildify(f), len(group), archived, ", %d running" % live if live else "",
            last[:10] or "?", fmt_tokens(sum(t["total_tokens"] or 0 for t in group))))
    if len(order) > MAX_FOLDERS:
        lines.append("- ... %d older folders: see tree.json" % (len(order) - MAX_FOLDERS))
    return "\n".join(lines).rstrip("\n")


def _link_tasks():
    link = os.path.join(AGENT_DIR, "tasks.json")
    target = os.path.abspath(ops.TASKS_FILE)
    try:
        if os.readlink(link) == target:
            return
    except OSError:
        pass
    tmp = os.path.join(AGENT_DIR, ".tasks.json.%d.%d.tmp" % (os.getpid(), threading.get_ident()))
    try:
        os.symlink(target, tmp)
        os.replace(tmp, link)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_context(sessions=None):
    os.makedirs(AGENT_DIR, exist_ok=True)
    if sessions is None:
        sessions = scan_all()
        scanned = {s["key"] for s in sessions}
        # mid-archive or restore (or after a failed removal) the files are still there: the scan wins
        try:
            index = ops.archived()
        except OpError:  # the live talks are still worth listing
            index = {}
        sessions += [dict(e, key=k, archived=True, live=False) for k, e in index.items()
                     if isinstance(e, dict) and k not in scanned]
    own = [s for s in sessions if not is_own(s)]
    talks = [_row(s) for s in sorted(own, key=lambda s: (s["cwd"], -(s.get("updated") or 0)))]
    written = _when(time.time())
    ops._save(os.path.join(AGENT_DIR, "tree.json"), {"written": written, "talks": talks})
    _link_tasks()
    text = GUIDE + "\n" + status(talks, ops._load(ops.TASKS_FILE, []), written)
    for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
        atomic_write(os.path.join(AGENT_DIR, name), text, 0o644)
    launcher = "#!/bin/sh\nexec %s %s --op \"$@\"\n" % (shlex.quote(sys.executable), shlex.quote(os.path.abspath(APP)))
    atomic_write(os.path.join(AGENT_DIR, "atree"), launcher, 0o755)


def open_terminal(agent, sessions):
    a = BY_NAME.get(agent)
    if a is None or not a.new_command:
        raise OpError("%s can't be the assistant" % agent)
    write_context(sessions)
    own = [s for s in sessions or [] if s["tool"] == agent and is_own(s) and not s.get("archived")]
    if own:
        last = max(own, key=lambda s: s.get("updated") or 0)
        if last.get("live") or a.live_pid(last):  # shown where it runs, not continued twice
            return ops.open_terminal(last["key"], last)
    ops.run_in_terminal(AGENT_DIR, a.continue_command if own else a.new_command)
    return "opening terminal…"


def _compress_cli(cmd, rest):
    from . import compress
    if not rest or len(rest) > (2 if cmd == "compress" else 1):
        print("usage: --op compress FOLDER [AGENT] | --op uncompress FOLDER")
        return 2
    folder = os.path.abspath(os.path.expanduser(rest[0]))
    try:
        if cmd == "uncompress":
            r = compress.undo(folder)
            print("restored %d talk(s), dropped %d merged talk(s)" % (len(r["restored"]), len(r["dropped"])))
        else:
            agent = rest[1] if len(rest) > 1 else next(
                (a.name for a in BY_NAME.values() if compress.can_compress(a)), "")
            r = compress.compress(agent, folder, note=print)
            for m in r["merged"]:
                print("merged %d talks into %s: %s" % (len(m["from"]), m["key"], m["name"]))
                for line in [m["brief"]] + ["lesson: " + l for l in m["lessons"]]:
                    if line:
                        print("    " + line)
            if not r["merged"] and not r["errors"]:
                print("no talks belong together")
    except OpError as e:
        print("%s %s: FAILED %s" % (cmd, folder, e))
        return 1
    for e in r["errors"]:
        print("FAILED %s" % e)
    return 1 if r["errors"] else 0


def cli(args):
    if not args:
        print("usage: atree.py --op archive|restore|delete|move FOLDER|task TEXT|tree"
              "|compress FOLDER [AGENT]|uncompress FOLDER ...")
        return 2
    cmd, rest = args[0], list(args[1:])
    if cmd == "tree":
        write_context()
        print("wrote %s" % os.path.join(AGENT_DIR, "tree.json"))
        return 0
    if cmd == "task":
        text = " ".join(rest).strip()
        if not text:
            print("usage: --op task TEXT")
            return 2
        with ops.tasks_lock():
            try:
                with open(ops.TASKS_FILE, "rb") as f:
                    tasks = json.load(f)
            except FileNotFoundError:
                tasks = []
            except (OSError, ValueError) as e:
                tasks = e
            if not isinstance(tasks, list):  # saving over it would lose every task it holds
                print("can't read %s, not saving: %s" % (ops.TASKS_FILE, tasks if isinstance(tasks, Exception)
                                                         else "it does not hold a list"))
                return 1
            tasks.append({"id": "%x" % time.time_ns(), "text": " ".join(text.split()), "done": False})
            ops._save(ops.TASKS_FILE, tasks)
        print("task added")
        return 0
    if cmd in ("compress", "uncompress"):
        return _compress_cli(cmd, rest)
    if cmd == "move":
        if len(rest) < 2:
            print("usage: --op move FOLDER KEY...")
            return 2
        folder, keys = rest[0], rest[1:]
        run = lambda key: ops.move(key, folder)  # noqa: E731
    else:
        fn = {"archive": ops.archive, "restore": ops.restore, "delete": ops.delete_archived}.get(cmd)
        if fn is None or not rest:
            print("unknown or empty op: %s" % " ".join(args))
            return 2
        keys, run = rest, fn
    failed = 0
    for key in keys:
        if key.split(":", 1)[0] not in BY_NAME:
            print("%s: not a talk key" % key)
            failed += 1
            continue
        try:
            print("%s %s: %s" % (cmd, key, run(key)))
        except Exception as e:
            print("%s %s: FAILED %s" % (cmd, key, e))
            failed += 1
    return 1 if failed else 0
