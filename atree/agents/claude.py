"""Claude Code: ~/.claude/projects/<encoded cwd>/<id>.jsonl."""
import errno
import glob
import json
import os
import re
import shutil

from . import base
from .. import statusline
from .base import Agent, OpError

CLAUDE_DIR = base._env("CLAUDE_CONFIG_DIR", os.path.join(base.HOME, ".claude"))
CLAUDE_PROJECTS = os.path.join(CLAUDE_DIR, "projects")
CLAUDE_LIVE = os.path.join(CLAUDE_DIR, "sessions")

_STR = rb'"((?:[^"\\]|\\.)*)"'
_CWD = re.compile(rb'"cwd":' + _STR)
_TS = re.compile(rb'"timestamp":' + _STR)
_BRANCH = re.compile(rb'"gitBranch":' + _STR)
_UUID = re.compile(rb'"uuid":"([0-9a-f-]{36})"')
_PARENT = re.compile(rb'"parentUuid":"([0-9a-f-]{36})"')
_MSG_ID = re.compile(rb'"id":"(msg_(?:[^"\\]|\\.)*)"')
_STOP = re.compile(rb'"stop_reason":"(?:end_turn|stop_sequence|max_tokens|refusal)"')
# the tools a subagent hands its answer over with: it ends on their result, with no closing text
_REPORT = re.compile(rb'"type":"tool_use","id":' + _STR + rb',"name":"(?:SubagentHandback|StructuredOutput)"')
_NUMS = {k: re.compile(rb'"' + k + rb'":(\d+)') for k in (
    b"input_tokens", b"cache_creation_input_tokens", b"cache_read_input_tokens", b"output_tokens")}


def _unescape(raw):
    if b"\\" not in raw:
        return raw.decode("utf-8", "replace")
    try:
        return json.loads(b'"' + raw + b'"')
    except ValueError:
        return raw.decode("utf-8", "replace")


def _loads(line):
    """The record on a line, or None if it isn't JSON."""
    try:
        return json.loads(line)
    except ValueError:
        return None


def _prompt(line):
    """(record, text) when the line holds a prompt the user typed, else (None, "")."""
    if b'"type":"user"' not in line or b'"tool_result"' in line or b'"isMeta":true' in line:
        return None, ""
    rec = _loads(line)
    if not isinstance(rec, dict) or rec.get("type") != "user" or rec.get("isSidechain"):
        return None, ""
    msg = rec.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    # injected context (<command-name>, <ide_selection>, ...) comes as blocks starting with '<'
    blocks = [content] if isinstance(content, str) else [
        p.get("text") for p in content if isinstance(p, dict) and p.get("type") == "text"
    ] if isinstance(content, list) else []
    text = "\n".join(t.strip() for t in blocks
                     if isinstance(t, str) and t.strip() and not t.strip().startswith("<"))
    if not text:
        return None, ""
    return rec, text


def _init():
    return {"cwd": None, "first": None, "last": None, "branch": None, "ai": None,
            "custom": None, "first_msg": None, "prompts": 0, "uuids": set(),
            "ext_parent": None, "days": {}, "context": 0, "total": 0,
            "msg": None, "msg_tokens": 0, "msg_day": None, "tdays": {}, "mids": {}, "side": False,
            "ended": False, "report": None}


def _side_init():
    """A subagent's transcript: every line of it is a side chain, and its usage counts."""
    return dict(_init(), side=True)


def _side_ended(st, line):
    """Note whether a subagent is through after this line: its turn ended, its answer was handed
    over, or it was interrupted. Any later message means it works again."""
    if b'"type":"assistant"' in line:
        st["ended"] = _STOP.search(line) is not None
        m = _REPORT.search(line)
        if m:
            st["report"] = m.group(1)
    elif b'"type":"user"' in line:
        st["ended"] = (b'"text":"[Request interrupted by user' in line
                       or st["report"] is not None and b'"tool_use_id":"' + st["report"] + b'"' in line
                       and b'"is_error":true' not in line)


def _step(st, line):
    if st["side"]:
        _side_ended(st, line)
    if st["cwd"] is None:
        m = _CWD.search(line)
        if m:
            st["cwd"] = _unescape(m.group(1))
    m = _TS.search(line)
    if m:
        ts = _unescape(m.group(1))
        if st["first"] is None:
            st["first"] = ts
        st["last"] = ts
    if st["branch"] is None:
        m = _BRANCH.search(line)
        if m:
            st["branch"] = _unescape(m.group(1))
    if not st["side"]:  # a subagent is never continued or forked: its uuids would only take memory
        m = _PARENT.search(line)
        if m and st["ext_parent"] is None:
            p = m.group(1).decode()
            if p not in st["uuids"]:
                st["ext_parent"] = p
        m = _UUID.search(line)
        if m:
            st["uuids"].add(m.group(1).decode())
    if b'"type":"assistant"' in line and b'"usage":{' in line and (st["side"] or b'"isSidechain":true' not in line):
        usage = line[line.index(b'"usage":{'):]
        ctx = 0
        for rx in _NUMS.values():
            n = rx.search(usage)
            if n:
                ctx += int(n.group(1))
        m = _MSG_ID.search(line)
        mid = m.group(1).decode() if m else None
        if mid != st["msg"]:
            st["total"] += st["msg_tokens"]
            _spend(st["tdays"], st["mids"], st["msg"], st["msg_day"], st["msg_tokens"])
            st["msg"] = mid
            st["msg_day"] = st["last"]
        st["msg_tokens"] = ctx
        st["context"] = ctx
        return
    if b'"type":"ai-title"' in line or b'"type":"custom-title"' in line:
        rec = _loads(line)
        if isinstance(rec, dict):
            if rec.get("customTitle"):
                st["custom"] = rec["customTitle"]
            if rec.get("aiTitle"):
                st["ai"] = rec["aiTitle"]
        return
    rec, text = _prompt(line)
    if rec:
        st["prompts"] += 1
        base.count_day(st["days"], rec.get("timestamp"))
        if st["first_msg"] is None:
            st["first_msg"] = text[:400]


def _spend(tdays, mids, mid, iso_ts, n):
    t = base.iso_to_epoch(iso_ts) if n else None
    if t:
        day = base.local_day(t)
        tdays[day] = tdays.get(day, 0) + n
        if mid:
            mids[mid] = (day, n)


def _finish(st):
    out = {k: st[k] for k in ("cwd", "first", "last", "branch", "ai", "custom",
                              "first_msg", "prompts", "ext_parent", "context", "ended")}
    out["days"] = dict(st["days"])
    out["uuids"] = frozenset(st["uuids"])
    out["tokens"] = st["total"] + st["msg_tokens"]
    # tokens per local day, the open message included; mids lets scan() count a message once
    # when a forked talk copied it from its parent
    out["tdays"], out["mids"] = dict(st["tdays"]), dict(st["mids"])
    _spend(out["tdays"], out["mids"], st["msg"], st["msg_day"], st["msg_tokens"])
    return out


def _parse(projects, live):
    """(session id, path, project dir name, parsed info, stat) of each talk under ``projects``."""
    parsed, done = [], set()
    for proj in os.scandir(projects):
        if not proj.is_dir():
            continue
        for path in glob.glob(os.path.join(glob.escape(proj.path), "*.jsonl")):
            try:
                info, st = base.cached_lines(path, _init, _step, _finish)
            except OSError:
                continue
            sid = os.path.basename(path)[:-6]
            if info["first_msg"] is None and info["ai"] is None and sid not in live:
                continue
            done.add(path)
            parsed.append((sid, path, proj.name, _with_subagents(path, info), st))
    root = os.path.join(projects, "")
    for gone in [p for p in _merged if p.startswith(root) and p not in done]:
        _merged.pop(gone, None)
    return parsed


def _subagent_files(companion):
    """A talk's subagent transcripts: Agent-tool ones, and workflow agents a level down beside
    their run's journal."""
    out, dirs = [], [os.path.join(companion, "subagents")]
    while dirs:
        try:
            entries = os.scandir(dirs.pop())
        except OSError:
            continue
        with entries:
            for e in entries:
                if e.name.endswith(".jsonl"):
                    if e.name != "journal.jsonl":
                        out.append(e.path)
                elif e.is_dir(follow_symlinks=False):
                    dirs.append(e.path)
    return out


_merged = {}  # transcript path -> (its info, its subagents' parsed results, the two merged)


def _with_subagents(path, info):
    """``info`` with its subagents' number, tokens and message ids added; a message counts once
    (a talk resumed under another account brings copies of its subagents along)."""
    subs = []
    for p in _subagent_files(path[:-6]):
        try:
            subs.append(base.cached_lines(p, _side_init, _step, _finish)[0])
        except OSError:
            continue
    hit = _merged.get(path)
    if hit and hit[0] is info and len(hit[1]) == len(subs) and all(a is b for a, b in zip(hit[1], subs)):
        return hit[2]
    out = dict(info, agents=len(subs))
    if subs:
        tdays, mids, tokens = dict(info["tdays"]), dict(info["mids"]), info["tokens"]
        for sub in subs:
            tokens += sub["tokens"]
            for day, n in sub["tdays"].items():
                tdays[day] = tdays.get(day, 0) + n
            for mid, (day, n) in sub["mids"].items():
                if mid in mids:
                    tdays[day] -= n
                    tokens -= n
                else:
                    mids[mid] = (day, n)
        out.update(tdays={d: n for d, n in tdays.items() if n > 0}, mids=mids, tokens=tokens)
    _merged[path] = (info, subs, out)
    return out


def _oldest_first(parsed):
    return sorted(parsed, key=lambda p: (p[3]["first"] or "", p[0]))


def _own_tdays(ordered, counted=None):
    """{session id: tokens per local day}; ``ordered`` oldest first. A forked talk repeats its
    parent's messages: each one counts in the earliest talk only. ``counted``: the message ids
    counted already, added to."""
    tdays, counted = {}, set() if counted is None else counted
    for sid, _p, _n, info, _st in ordered:
        if counted.isdisjoint(info["mids"]):  # the usual case, without a Python loop
            counted.update(info["mids"])
            tdays[sid] = {d: n for d, n in info["tdays"].items() if n > 0}
            continue
        own = dict(info["tdays"])
        for mid, (day, n) in info["mids"].items():
            if mid in counted:
                own[day] = own.get(day, 0) - n
            else:
                counted.add(mid)
        tdays[sid] = {d: n for d, n in own.items() if n > 0}
    return tdays


def _registered(folder=None):
    """(session id, pid, record) for each well-formed entry of Claude's process registry
    (``folder``: another account's)."""
    for path in glob.glob(os.path.join(glob.escape(folder or CLAUDE_LIVE), "*.json")):
        try:
            with open(path, "rb") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        sid, pid = rec.get("sessionId"), rec.get("pid")
        if isinstance(sid, str) and sid and type(pid) is int and pid > 0:
            yield sid, pid, rec


def _alive(pid, rec):
    """The registered process still runs: its pid is taken and, when the record says when it
    started, by a process that started then (a crashed Claude's pid can be reused)."""
    if not base.pid_alive(pid):
        return False
    start = rec.get("procStart")
    if not isinstance(start, str) or not start.isdigit():
        return True
    try:
        with open(os.path.join(base.PROC, str(pid), "stat"), "rb") as f:
            fields = f.read().rpartition(b")")[2].split()
    except OSError:
        return True
    return len(fields) < 20 or fields[19].decode() == start  # field 22, the start time


def live_sessions():
    """{session id: {"status": str}} for registered Claude processes still running."""
    live = {}
    for sid, pid, rec in _registered():
        if _alive(pid, rec):
            status = rec.get("status")
            live[sid] = {"status": status if isinstance(status, str) and status else "running"}
    return live


def _running_subagents(projects, sid, rec):
    """How many subagents of the live session ``sid`` are at work. One not written to since the
    process started was cut off with an earlier process."""
    started = base.num(rec.get("startedAt")) / 1000
    n = 0
    for companion in glob.glob(os.path.join(glob.escape(projects), "*", glob.escape(sid))):
        for p in _subagent_files(companion):
            try:
                if os.stat(p).st_mtime >= started:
                    n += not base.cached_lines(p, _side_init, _step, _finish)[0]["ended"]
            except OSError:
                continue
    return n


def encode(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def project_dir(cwd):
    name = encode(cwd)
    if len(name) > 200:
        raise OpError("target path too long for Claude's project-dir naming")
    return os.path.join(CLAUDE_PROJECTS, name)


def statusline_installed():
    try:
        with open(os.path.join(CLAUDE_DIR, "settings.json"), "rb") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return False
    sl = cfg.get("statusLine") if isinstance(cfg, dict) else None
    return statusline.is_ours(sl.get("command") if isinstance(sl, dict) else None)


class Claude(Agent):
    name = "claude"
    label = "Claude"
    color = "#da724b"
    can_move = True
    can_merge = True
    new_command = "claude"
    continue_command = "claude --continue"

    def resume_command(self, s):
        return "claude --resume %s" % s["id"]

    def live_pid(self, s):
        return next((pid for sid, pid, rec in _registered() if sid == s["id"] and _alive(pid, rec)), None)

    def ask_argv(self):
        return ["claude", "-p", "--no-session-persistence", "--model", "haiku"]

    def merge_argv(self, sid, name):
        # no tools of any kind, MCP servers included: it only writes
        return ["claude", "-p", "--session-id", sid, "--name", name, "--strict-mcp-config", "--tools", ""]

    def rename(self, s, title):
        # what Claude Code's own /rename leaves in the transcript; the last one counts
        rec = json.dumps({"type": "custom-title", "customTitle": title, "sessionId": s["id"]},
                         separators=(",", ":"))
        try:
            with open(s["path"], "rb") as f:
                end = f.seek(0, 2)
                if end:
                    f.seek(end - 1)
                    if f.read(1) != b"\n":
                        rec = "\n" + rec
            # O_APPEND: a line Claude Code adds meanwhile is not overwritten
            with open(s["path"], "ab") as f:
                f.write((rec + "\n").encode())
        except OSError as e:
            raise OpError("can't rename '%s': %s" % (s["title"], e)) from e

    def transcript(self, s):
        out = []
        with open(s["path"], "rb") as f:
            for line in f:
                rec, text = _prompt(line)
                if rec:
                    out.append(("user", text))
                elif b'"type":"assistant"' in line and b'"isSidechain":true' not in line:
                    rec = _loads(line)
                    msg = rec.get("message") if isinstance(rec, dict) and rec.get("type") == "assistant" else None
                    text = base.all_text(msg.get("content")).strip() if isinstance(msg, dict) else ""
                    if text:
                        out.append(("agent", text))
        return out

    def scan(self):
        if not os.path.isdir(CLAUDE_PROJECTS):
            return []
        live = live_sessions()
        parsed = _parse(CLAUDE_PROJECTS, live)
        # a forked talk repeats its parent's messages: each message belongs to the earliest talk
        ordered = _oldest_first(parsed)
        needed = {p[3]["ext_parent"] for p in parsed} - {None}
        owner = {}
        for sid, _p, _n, info, _st in ordered:
            if not needed:
                break
            for u in needed & info["uuids"]:
                owner[u] = sid
            needed -= info["uuids"]
        counted = set()
        tdays = _own_tdays(ordered, counted)
        self._counted = counted  # this account's message ids, for unlisted_tdays
        talks = []
        for sid, path, projname, info, st in parsed:
            prev = owner.get(info["ext_parent"])
            related = [{"key": "claude:" + prev, "kind": "continued"}] if prev and prev != sid else []
            lv = live.get(sid)
            talks.append(base.talk(
                "claude", sid,
                cwd=info["cwd"] or projname.replace("-", "/"),
                title=base.pick_title(info["custom"], info["ai"], (info["first_msg"] or "")[:80], sid=sid),
                first_msg=info["first_msg"] or "",
                created=base.iso_to_epoch(info["first"]) or st.st_mtime,
                updated=max(base.iso_to_epoch(info["last"]) or 0, st.st_mtime),
                prompts=info["prompts"], days=info["days"], branch=info["branch"] or None,
                size=st.st_size, agents=info["agents"], path=path, related=related,
                live=lv is not None, live_status=lv["status"] if lv else None,
                context=info["context"], tokens=info["tokens"], tdays=tdays[sid]))
        return talks

    def unlisted_tdays(self):
        """Tokens per local day of the other accounts' talks (~/.claude2, ...); a sibling whose
        projects dir is this one's (a symlink) or that is a copy of an account (same credentials,
        or the same messages) is counted once."""
        from .. import claude_usage
        seen = {os.path.realpath(CLAUDE_PROJECTS)}
        owners = {claude_usage._identity(claude_usage._creds(CLAUDE_DIR))} - {None}
        # message ids this account counts already: the last scan's, else parsed now
        counted = set(getattr(self, "_counted", ()))
        if not hasattr(self, "_counted") and os.path.isdir(CLAUDE_PROJECTS):
            _own_tdays(_oldest_first(_parse(CLAUDE_PROJECTS, ())), counted)
        out = {}
        for d in claude_usage.account_dirs(CLAUDE_DIR):
            projects = os.path.join(d, "projects")
            real = os.path.realpath(projects)
            who = claude_usage._identity(claude_usage._creds(d))
            if real in seen or who in owners or not os.path.isdir(projects):
                continue
            seen.add(real)
            if who is not None:
                owners.add(who)
            for days in _own_tdays(_oldest_first(_parse(projects, ())), counted).values():
                for day, n in days.items():
                    out[day] = out.get(day, 0) + n
        return out

    def running(self, talks):
        """Every account's Claude processes, not only the listed ones, and their subagents."""
        from .. import claude_usage
        pids, subs = set(), 0
        for d in claude_usage.account_dirs(CLAUDE_DIR):
            own = d == CLAUDE_DIR
            projects = CLAUDE_PROJECTS if own else os.path.join(d, "projects")
            for sid, pid, rec in _registered(None if own else os.path.join(d, "sessions")):
                if pid not in pids and _alive(pid, rec):  # a copied config dir repeats the entries
                    pids.add(pid)
                    subs += _running_subagents(projects, sid, rec)
        return len(pids), subs

    def move(self, s, target):
        src = s["path"]
        companion = src[:-6] if src.endswith(".jsonl") else src + ".d"
        dst_dir = project_dir(target)
        dst = os.path.join(dst_dir, os.path.basename(src))
        dst_companion = dst[:-6] if dst.endswith(".jsonl") else dst + ".d"
        if dst != src:
            for p in (dst, dst_companion):
                if os.path.lexists(p):
                    raise OpError("%s already exists" % p)
        base.backup([src, companion], "move-" + s["id"][:8])
        os.makedirs(dst_dir, exist_ok=True)
        base.rewrite_jsonl(src, dst, s["cwd"], target)
        if dst != src:
            has_companion = os.path.isdir(companion)
            renamed = False
            try:
                if has_companion:
                    try:
                        os.rename(companion, dst_companion)
                        renamed = True
                    except OSError as e:
                        if e.errno != errno.EXDEV:
                            raise
                        if os.path.islink(companion):
                            os.symlink(os.readlink(companion), dst_companion)
                        else:
                            shutil.copytree(companion, dst_companion, symlinks=True)
                os.unlink(src)
            except BaseException:
                os.unlink(dst)
                if renamed:
                    os.rename(dst_companion, companion)
                elif os.path.islink(dst_companion):
                    os.unlink(dst_companion)
                elif os.path.isdir(dst_companion):
                    shutil.rmtree(dst_companion)
                raise
            if has_companion and not renamed:
                # The transcript has moved; leftover cross-device originals are best-effort.
                try:
                    if os.path.islink(companion):
                        os.unlink(companion)
                    else:
                        shutil.rmtree(companion)
                except OSError:
                    pass

    def archive_members(self, s):
        members = [s["path"]]
        companion = s["path"][:-6]
        if s["path"].endswith(".jsonl") and os.path.isdir(companion):
            members.append(companion)
        return CLAUDE_PROJECTS, members

    def usage(self):
        """The first account's bars, plus every account (~/.claude, ~/.claude1, ...) with credits."""
        from .. import claude_usage
        accounts = claude_usage.all_accounts(CLAUDE_DIR)
        if not accounts:
            if statusline_installed():
                return {"error": "waiting for Claude Code's status line"}
            return {"error": "run atree.py --install-statusline"}
        seen = [a["observed_at"] for a in accounts if type(a.get("observed_at")) in (int, float)]
        out = {"bars": accounts[0]["bars"], "observed_at": min(seen) if seen else None}
        if len(accounts) > 1 or any(a.get("credits") for a in accounts):
            out["accounts"] = accounts
        return out
