#!/usr/bin/env python3
"""Stop hook: block ending a turn when code was edited but verify.cmd has not PASSED since.

For every edited file the nearest ancestor .claude/verify.cmd (up to its git root) is the
project check; it applies when that project contains cwd or is inside cwd.
"Passed" = the script was really executed (not just mentioned) and did not fail
(exit 3 = not ready is accepted). Edits by subagents and shell writes count too.
Blocks at most once per stop (stop_hook_active -> allow). Any internal error -> allow.

Known limits: files written by interpreters (python/node scripts) or external workers are
invisible; with several projects under cwd, one verify run counts for all of them.
"""
import glob
import json
import os
import re
import sys

EDIT_TOOLS = {"Edit", "Write", "NotebookEdit", "MultiEdit"}
CODE_EXT = r"\.(?:py|js|mjs|cjs|ts|tsx|jsx|kt|kts|java|dart|go|rs|c|h|cpp|cs|rb|php|html|css|vue|svelte|swift|ps1|sh|bat|cmd)"

PREFIX = (r"(?:(?:&|\.|call|start\s+/b|time|then|do|else)\s+|if\s+exist\s+\S+\s+|timeout\s+\S+\s+"
          r"|\$[\w:]+\s*=\s*|\w+=\S*\s+|cmd(?:\.exe)?\s+(?:/{1,2}[a-z]\s+)*?/{1,2}[ck]\s+|[\"'])*")
RUN = re.compile(r"(?:^|&&|\|\||[;|\n({])[ \t]*" + PREFIX +
                 r"(?:\"[^\"\n]*verify\.cmd\"|'[^'\n]*verify\.cmd'|[^\s\"';&|<>()]*verify\.cmd)", re.I)
# anything after the run that replaces its exit code
MASK = re.compile(r"(?<!\|)\|(?!\|)|;|\n\s*\S|\|\|(?!\s*(?:exit|throw))|(?<![>&])&(?![&>\d])")
PROPAGATES = re.compile(r"pipefail|(?:^|[;\n{&|])[ \t]*exit\s+(?:/b\s+)?[\"']?\$(?:LASTEXITCODE|\?|\{PIPESTATUS)", re.I)
PRINTED = re.compile(r"\bexit(?:[ _]?code)?\s*[:=]?\s*(\d+)", re.I)
HEREDOC = re.compile(r"(<<-?\s*[\"']?(\w+)[\"']?[^\n]*)\n.*?\n[ \t]*\2[ \t]*(?=\n|$)|@([\"'])\r?\n.*?\r?\n\3@", re.S)


def norm(p):
    return os.path.normcase(os.path.abspath(p))


def inside(child, parent):
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def project_root(path):
    d = os.path.dirname(path)
    while True:
        if os.path.isfile(os.path.join(d, ".claude", "verify.cmd")):
            return d
        up = os.path.dirname(d)
        if os.path.exists(os.path.join(d, ".git")) or up == d:
            return None
        d = up


def counts(path, cwd):
    """Does an edit of this file require a verify run?"""
    path = norm(path)
    if path.lower().endswith(".md"):
        return False
    root = project_root(path)
    if not root or not (inside(cwd, root) or inside(root, cwd)):
        return False
    parts = os.path.relpath(path, root).replace("\\", "/").lower().split("/")
    if parts[0] == ".claude" and parts[1:2] != ["worktrees"]:
        return parts[-1].startswith(("verify", "smoke"))
    return True


def from_shell(p):
    m = re.match(r"^/([a-zA-Z])/(.*)$", p)
    return "%s:/%s" % (m.group(1), m.group(2)) if m and os.name == "nt" else p


def shell_writes(cmd, base):
    """Best effort: code files written by a shell command."""
    cmd = HEREDOC.sub(lambda m: m.group(1) or "", cmd)
    cd = re.search(r"(?:^|[;&\n])\s*(?:cd|Set-Location|pushd)\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;&|]+))", cmd)
    if cd:
        base = os.path.join(base, from_shell(next(g for g in cd.groups() if g)))
    found = re.findall(r"(?<![0-9&>=<-])>>?[ \t]*[\"']?([^\s\"';&|<>()]+" + CODE_EXT + r")(?![\w.])", cmd, re.I)
    # sed's first argument is its script, not a file (it often mentions names like verify\.cmd)
    args = re.sub(r"""(\bsed\s+(?:-\S+\s+)*)('[^']*'|"(?:\\.|[^"\\])*"|[^\s'"]+)""", r"\1", cmd)
    for seg in re.split(r"&&|\|\||[;\n|]", args):
        if re.search(r"\bsed\s+(?:-\S+\s+)*-i|\b(?:Set-Content|Add-Content|Out-File|tee)\b", seg, re.I):
            found += [a or b for a, b in re.findall(
                r"[\"']([^\"'\n]+" + CODE_EXT + r")[\"']|([^\s\"';&|<>=]+" + CODE_EXT + r")(?![\w.])", seg, re.I)]
    return [os.path.join(base, from_shell(p)) for p in found if "$" not in p and not p.startswith(("/tmp", "/dev"))]


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(c.get("text", "") for c in content or [] if isinstance(c, dict))


def run_passed(cmd, background, result, is_error, notices):
    """True when this verify run counts as passed (or 'not ready')."""
    if is_error:
        return bool(re.match(r"\s*Exit code:? 3\b", result))
    if background:
        m = re.search(r"with ID:\s*(\w+)", result)
        for line in notices:
            if m and m.group(1) in line:
                code = re.search(r"exit code (\d+)", line)
                if code:
                    return code.group(1) in ("0", "3")
        return False
    stripped = HEREDOC.sub(lambda m: m.group(1) or "", cmd)
    last = list(RUN.finditer(stripped))[-1]
    # separators inside quotes (a multi-line commit message) do not hide the exit code
    tail = re.sub(r"""'[^']*'|"(?:\\.|[^"\\])*\"""", "q", re.sub(r"""^["']""", "", stripped[last.end():].rstrip()))
    if not MASK.search(tail) or PROPAGATES.search(cmd):
        return True
    codes = PRINTED.findall(result)
    if codes:
        return codes[-1] in ("0", "3")
    if re.search(r"^FAIL\b", result, re.M):
        return False
    return bool(re.search(r"VERIFY OK|^verify: PASS|^PASS(?:[ \t]*[—–-]|[ \t\r]*$)", result, re.M))


def entries(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        for idx, line in enumerate(f):
            if '"tool_use"' not in line and '"tool_result"' not in line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            msg = d.get("message") or {}
            # other line types (e.g. api-request-blob) replay old calls out of order
            if d.get("type") in ("assistant", "user") and isinstance(msg.get("content"), list):
                for item in msg["content"]:
                    if isinstance(item, dict):
                        yield (d.get("timestamp") or "", idx), d, item


def main():
    data = json.load(sys.stdin)
    if data.get("stop_hook_active"):
        return
    cwd = norm(data.get("cwd") or os.getcwd())
    path = data.get("transcript_path")
    if not path or not os.path.isfile(path):
        return
    files = [path] + glob.glob(os.path.join(glob.escape(os.path.splitext(path)[0]), "subagents", "**", "*.jsonl"),
                               recursive=True)
    with open(path, encoding="utf-8", errors="replace") as f:
        notices = [l for l in f if "task-notification" in l]
    last_edit = last_run = ("", -1)
    passed = False
    for source in files:
        calls, results = [], {}
        for key, d, item in entries(source):
            if item.get("type") == "tool_use":
                calls.append((key, d, item))
            elif item.get("type") == "tool_result":
                results[item.get("tool_use_id")] = (text_of(item.get("content")), bool(item.get("is_error")))
        for key, d, item in calls:
            name, inp = item.get("name") or "", item.get("input") or {}
            result, is_error = results.get(item.get("id"), ("", False))
            if name in EDIT_TOOLS:
                p = inp.get("file_path") or inp.get("notebook_path") or ""
                if p and not is_error and counts(p, cwd):
                    last_edit = max(last_edit, key)
                continue
            if name in ("Bash", "PowerShell") or name.endswith("run_in_terminal"):
                cmd = str(inp.get("command", ""))
            elif name.endswith("ctx_execute"):
                cmd = str(inp.get("code", ""))
            else:
                continue
            if RUN.search(HEREDOC.sub(lambda m: m.group(1) or "", cmd)):
                if key >= last_run:
                    last_run = key
                    passed = run_passed(cmd, inp.get("run_in_background"), result, is_error, notices)
            elif any(counts(p, cwd) for p in shell_writes(cmd, d.get("cwd") or cwd)):
                last_edit = max(last_edit, key)
    if last_edit == ("", -1):
        return
    if last_edit > last_run:
        why = "코드를 수정한 뒤 .claude/verify.cmd를 실행하지 않았다."
    elif not passed:
        why = ("마지막 verify.cmd 실행이 통과로 확인되지 않았다(실패, 거부, 결과 대기, 또는 파이프·; 로 종료 코드가 가려짐). "
               "verify.cmd를 단독으로 실행하라.")
    else:
        return
    print(json.dumps({"decision": "block", "reason": why + " 통과/실패를 보고하라(종료 코드 3은 '준비 안 됨'). "
                      "실패를 이미 보고했거나 검증이 불필요하면 그 사유를 한 줄로 밝히고 끝내라."}))


try:
    main()
except Exception:
    pass
