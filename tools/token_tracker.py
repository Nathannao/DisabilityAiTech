#!/usr/bin/env python3
"""Token tracker: measure whether a change (e.g. the NAO update) really saves tokens.

Reads Claude Code transcript .jsonl files (default ~/.claude/projects), de-duplicates
usage by message id (the same API message is logged once per content block), and
totals per session. Sessions are assigned to a condition (baseline / treatment) by
a cutoff timestamp or a labels CSV, then compared with a permutation test.

  token_tracker.py scan
  token_tracker.py compare --cutoff 2026-12-01T00:00:00Z
  token_tracker.py compare --labels labels.csv --metric per_turn

labels.csv columns: session_id,condition[,task]. Use the same `task` across
conditions where possible; the fair test is the SAME task run both ways.
"""
import argparse, csv, glob, json, os, random, statistics as st, sys

# Relative price weights (ASSUMPTION - edit to your plan's real rates).
W = {"input": 1.0, "cache_write": 1.25, "cache_read": 0.1, "output": 5.0}

def load(root):
    out = {}
    for f in glob.glob(os.path.join(os.path.expanduser(root), "**", "*.jsonl"), recursive=True):
        msgs, first, tools = {}, None, 0
        for line in open(f, errors="replace"):
            try: d = json.loads(line)
            except ValueError: continue
            if d.get("isSidechain"): pass  # subagent usage still costs tokens; keep it
            ts = d.get("timestamp"); first = first or ts
            m = d.get("message") or {}
            if isinstance(m.get("content"), list):
                tools += sum(1 for c in m["content"] if c.get("type") == "tool_use")
            u = m.get("usage")
            if u and m.get("id"):
                prev = msgs.get(m["id"])
                if not prev or u.get("output_tokens", 0) >= prev.get("output_tokens", 0):
                    msgs[m["id"]] = u  # last/max snapshot per message id
        if not msgs: continue
        t = dict(input=0, cache_write=0, cache_read=0, output=0)
        for u in msgs.values():
            t["input"] += u.get("input_tokens", 0)
            t["cache_write"] += u.get("cache_creation_input_tokens", 0)
            t["cache_read"] += u.get("cache_read_input_tokens", 0)
            t["output"] += u.get("output_tokens", 0)
        t["raw"] = sum(t[k] for k in W)
        t["weighted"] = sum(t[k] * W[k] for k in W)
        t["turns"] = len(msgs); t["tools"] = tools; t["start"] = first or ""
        t["per_turn"] = t["weighted"] / len(msgs)
        out[os.path.basename(f)[:-6]] = t
    return out

def perm_test(a, b, n=20000, seed=1):
    """Two-sided permutation test on difference in means (stdlib only)."""
    rnd = random.Random(seed); obs = abs(st.mean(a) - st.mean(b)); pool = a + b; k = len(a); hit = 0
    for _ in range(n):
        rnd.shuffle(pool)
        if abs(st.mean(pool[:k]) - st.mean(pool[k:])) >= obs: hit += 1
    return (hit + 1) / (n + 1)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("cmd", choices=["scan", "compare"])
    p.add_argument("--root", default="~/.claude/projects")
    p.add_argument("--cutoff", help="ISO time: sessions starting before = baseline, after = treatment")
    p.add_argument("--labels")
    p.add_argument("--metric", default="weighted", choices=["raw", "weighted", "output", "per_turn", "turns", "tools"])
    a = p.parse_args()
    S = load(a.root)
    if not S: sys.exit("no transcripts with usage found under " + a.root)
    if a.cmd == "scan":
        print(f"{'session':38} {'start':20} {'turns':>5} {'tools':>5} {'input':>8} {'c_write':>8} {'c_read':>9} {'output':>7} {'weighted':>10}")
        for s, t in sorted(S.items(), key=lambda x: x[1]["start"]):
            print(f"{s[:38]:38} {t['start'][:19]:20} {t['turns']:5} {t['tools']:5} {t['input']:8} {t['cache_write']:8} {t['cache_read']:9} {t['output']:7} {t['weighted']:10.0f}")
        return
    cond = {}
    if a.labels:
        for r in csv.DictReader(open(a.labels)): cond[r["session_id"]] = r["condition"]
    elif a.cutoff:
        for s, t in S.items(): cond[s] = "baseline" if t["start"] < a.cutoff else "treatment"
    else: sys.exit("need --cutoff or --labels")
    g = {"baseline": [], "treatment": []}
    for s, c in cond.items():
        if s in S and c in g: g[c].append(S[s][a.metric])
    for c, v in g.items():
        print(f"{c:10} n={len(v):3} mean={st.mean(v):12.1f} median={st.median(v):12.1f}" if v else f"{c:10} n=0")
    if min(map(len, g.values())) < 2:
        print("VERDICT: INSUFFICIENT DATA - need >=2 sessions per condition (ideally >=5 on the same task).")
        return
    b, t = st.mean(g["baseline"]), st.mean(g["treatment"]); pv = perm_test(g["baseline"], g["treatment"])
    print(f"change in mean {a.metric}: {100*(t-b)/b:+.1f}%   permutation p={pv:.4f}")
    ok = t < b and pv < 0.05
    print("VERDICT:", "treatment uses fewer tokens (p<0.05)" if ok else "no reliable saving shown")
    print("CAVEATS: sessions differ in task and length; fewer tokens only counts if output quality is equal. "
          "Compare same-task pairs and check `turns`/`tools` and quality separately.")

if __name__ == "__main__": main()
