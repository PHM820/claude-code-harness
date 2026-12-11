"""Adversarial tests for verify_gate.py. Usage: python test_verify_gate.py verify_gate.py"""
import json, os, shutil, subprocess, sys, tempfile

GATE = sys.argv[1]
BASE = tempfile.mkdtemp(prefix="gate 한글 ")


def mk(*parts, text="x"):
    p = os.path.join(BASE, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8").write(text)
    return p


def d(*parts):
    p = os.path.join(BASE, *parts)
    os.makedirs(p, exist_ok=True)
    return p


# layouts
mk("proj", ".claude", "verify.cmd"); d("proj", ".git"); d("proj", "src")
mk("multi", "app", ".claude", "verify.cmd"); d("multi", "app", ".git")
mk("proj2", "a.py")
d("noverify", ".git")


class T:
    def __init__(self):
        self.lines, self.n = [], 0

    def call(self, name, inp, result="ok", err=False):
        self.n += 1
        i = "t%d" % self.n
        ts = "2026-12-11T00:00:%02dZ" % self.n
        self.lines.append({"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": i, "name": name, "input": inp}]}})
        r = {"type": "tool_result", "tool_use_id": i, "content": result}
        if err:
            r["is_error"] = True
        self.lines.append({"type": "user", "timestamp": ts, "message": {"role": "user", "content": [r]}})
        return self

    def edit(self, *parts, **kw):
        return self.call("Edit", {"file_path": os.path.join(BASE, *parts)}, **kw)

    def sh(self, cmd, tool="Bash", **kw):
        return self.call(tool, {"command": cmd}, **kw)


def run(t, cwd, active=False, sub=None):
    work = tempfile.mkdtemp(dir=BASE)
    tp = os.path.join(work, "s.jsonl")
    with open(tp, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in t.lines)
    if sub:
        os.makedirs(os.path.join(work, "s", "subagents"))
        with open(os.path.join(work, "s", "subagents", "agent-a.jsonl"), "w", encoding="utf-8") as f:
            f.writelines(json.dumps(dict(x, isSidechain=True), ensure_ascii=False) + "\n" for x in sub.lines)
    inp = {"cwd": cwd, "transcript_path": tp, "stop_hook_active": active}
    p = subprocess.run([sys.executable, GATE], input=json.dumps(inp).encode(), capture_output=True, timeout=20)
    if p.returncode or p.stderr:
        return "ERROR " + p.stderr.decode(errors="replace")[-300:]
    return "block" if b'"block"' in p.stdout else "allow"


P = os.path.join(BASE, "proj")
E = lambda: T().edit("proj", "src", "a.py")
cases = []


def case(name, want, t, cwd=P, **kw):
    cases.append((name, want, run(t, cwd, **kw)))


# --- must block (false pass candidates)
case("no verify at all", "block", E())
for c in ["cat .claude/verify.cmd", "type .claude\\verify.cmd", "ls -l .claude/verify.cmd",
          "git add .claude/verify.cmd", "grep -n call .claude/verify.cmd", "echo run verify.cmd later",
          "Get-Content .claude\\verify.cmd"]:
    case("mention only: " + c, "block", E().sh(c))
case("verify failed (exit 1)", "block", E().sh("cmd //c .claude\\\\verify.cmd", result="Exit code 1\nFAIL", err=True))
case("verify call rejected by user", "block", E().sh("cmd //c .claude\\\\verify.cmd", result="The user doesn't want to proceed", err=True))
case("pass then edit again", "block", E().sh("cmd //c .claude/verify.cmd").edit("proj", "src", "a.py"))
case("pass then later fail", "block", E().sh("cmd //c .claude/verify.cmd").sh("cmd //c .claude/verify.cmd", result="Exit code 1", err=True))
case("failure hidden by pipe", "block", E().sh("cmd //c .claude/verify.cmd 2>&1 | tail -3", result="FAILED test_x"))
case("failure hidden by ; echo", "block", E().sh("cmd //c .claude/verify.cmd; echo done", result="FAILED\ndone"))
case("failure hidden by || echo", "block", E().sh("cmd //c .claude/verify.cmd || echo oops", result="oops"))
case("pipe, printed exit 1", "block", E().sh("cmd /c .claude\\verify.cmd | Select-Object -Last 3; \"exit $LASTEXITCODE\"", tool="PowerShell", result="x\nexit 1"))
case("edit via sed -i", "block", T().sh("sed -i 's/a/b/' src/a.py"))
case("edit via Set-Content", "block", T().sh("Set-Content -Path src\\a.py -Value x", tool="PowerShell"))
case("edit via heredoc redirect", "block", T().sh("cat > src/a.js <<'EOF'\nx\nEOF"))
case("verify.cmd itself weakened", "block", T().edit("proj", ".claude", "verify.cmd"))
case("cwd is subfolder of repo", "block", E(), cwd=os.path.join(P, "src"))
case("multi-repo root, edit in sub repo", "block", T().edit("multi", "app", "a.py"), cwd=os.path.join(BASE, "multi"))
case("subagent edit only", "block", T().sh("ls"), sub=E())
case("subagent edit after verify", "block", T().sh("ls").sh("ls").sh("cmd //c .claude/verify.cmd"),
     sub=T().sh("ls").sh("ls").sh("ls").sh("ls").sh("ls").edit("proj", "src", "a.py"))
blob = E()
blob.lines.insert(0, dict(T().sh("cmd //c .claude/verify.cmd").lines[0]))
dup = dict(T().sh("cmd //c .claude/verify.cmd").lines[0], type="api-request-blob")
dup.pop("timestamp", None)
blob.lines.append(dup)
case("api-request-blob replay of old verify", "block", blob)

# --- must allow (false block candidates)
case("no edit", "allow", T().sh("ls"))
case("stop_hook_active", "allow", E(), active=True)
case("no verify.cmd project", "allow", T().edit("noverify", "a.py"), cwd=os.path.join(BASE, "noverify"))
case("edit outside cwd (prefix twin proj2)", "allow", T().edit("proj2", "a.py"))
case("failed edit does not count", "allow", T().edit("proj", "src", "a.py", err=True, result="String not found"))
case("read-only redirect to null", "allow", T().sh("python x.py 2>/dev/null > /dev/null"))
case("write to temp outside project", "allow", T().sh("echo x > /c/Temp/zz/a.py"))
for tool, c in [("PowerShell", '& ".\\.claude\\verify.cmd"'), ("PowerShell", ".\\.claude\\verify.cmd"),
                ("Bash", 'cmd //c ".claude\\\\verify.cmd"'), ("Bash", "cmd //c .claude/verify.cmd"),
                ("PowerShell", "cmd /c .claude\\verify.cmd"), ("PowerShell", "call .claude\\verify.cmd"),
                ("Bash", 'cd "%s" && cmd //c .claude/verify.cmd' % P), ("PowerShell", 'cmd.exe /c "%s\\.claude\\verify.cmd"' % P),
                ("PowerShell", '& "%s\\.claude\\verify.cmd" 2>&1' % P), ("Bash", "cmd //c .claude/verify.cmd && echo ok"),
                ("Bash", "cmd //c .claude/verify.cmd 2>&1")]:
    case("normal: " + c[:50], "allow", E().sh(c, tool=tool))
case("normal: exit 3 = not ready", "allow", E().sh("cmd //c .claude/verify.cmd", result="Exit code 3\nSKIPPED", err=True))
case("normal: pipe + printed exit 0", "allow", E().sh('cmd //c .claude/verify.cmd | tail -3; echo "exit ${PIPESTATUS[0]}"', result="ok\nexit 0"))
case("normal: pipefail pipe", "allow", E().sh("set -o pipefail; cmd //c .claude/verify.cmd | tail -3"))
case("normal: context-mode run", "allow", E().call("mcp__context-mode__ctx_execute", {"language": "shell", "code": "cmd //c .claude/verify.cmd"}))
case("normal: sub repo verify", "allow", T().edit("multi", "app", "a.py").sh("cd app && cmd //c .claude/verify.cmd"), cwd=os.path.join(BASE, "multi"))

bg = {"command": "cmd //c .claude/verify.cmd", "run_in_background": True}
started = "Command running in background with ID: b1abc. Output is being written to: x"
def note(t, code):
    t.lines.append({"type": "queue-operation", "content": "<task-notification> b1abc completed (exit code %d)" % code})
    return t
case("background verify, no completion", "block", E().call("Bash", bg, result=started))
case("background verify, failed later", "block", note(E().call("Bash", bg, result=started), 1))
case("normal: background verify passed", "allow", note(E().call("Bash", bg, result=started), 0))
case("heredoc mentioning verify only", "block", E().sh("cat > /c/Temp/n.md <<'EOF'\ncall .claude\\verify.cmd\nEOF"))
case("normal: exit $LASTEXITCODE", "allow", E().sh(".\\.claude\\verify.cmd; exit $LASTEXITCODE", tool="PowerShell"))
case("normal: pipe, VERIFY OK shown", "allow", E().sh("cmd //c .claude/verify.cmd | tail -2", result="VERIFY OK"))
case("normal: assignment + exit print", "allow", E().sh('cmd //c .claude/verify.cmd; echo "EXIT=$?"', result="EXIT=0"))

case("normal: docs only", "allow", T().edit("proj", "README.md"))
case("normal: verify: PASS behind tail", "allow", E().sh("py verify.py; cmd //c .claude/verify.cmd; tail x", result="verify: PASS\ndone"))
case("tail shows verify: FAIL", "block", E().sh("cmd //c .claude/verify.cmd | tail -3", result="verify: FAIL"))

case("normal: sed script mentions verify.cmd, file outside", "allow", T().sh("sed -i 's/^- verify\\.cmd/x/' ~/other/SKILL.md"))
case("normal: multi-line commit after run", "allow", E().sh('cmd //c ".claude\\\\verify.cmd" && git commit -m "a; b\n\nc" && git log', result="1234 a"))
case("normal: PASS dash line behind tail", "allow", E().sh("cmd //c .claude/verify.cmd | tail -1", result="PASS — site ok"))
case("FAIL line beside PASS", "block", E().sh("cmd //c .claude/verify.cmd | tail -3", result="FAIL a\nPASS"))

bad = [c for c in cases if c[1] != c[2]]
for n, w, g in cases:
    print("%s  want=%-5s got=%-5s %s" % ("OK  " if w == g else "FAIL", w, g, n))
print("\n%d cases, %d wrong (false-pass %d, false-block %d)" % (
    len(cases), len(bad), sum(w == "block" for _, w, _ in bad), sum(w == "allow" for _, w, _ in bad)))
shutil.rmtree(BASE, ignore_errors=True)
