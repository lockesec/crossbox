"""Targets and dependencies: one resolution used by `done`, readiness and doctor.

Targets. A step's ``target`` names a capability the machine must provide
(``any`` = none). Every configured machine provides its declared capabilities
plus its own name. On READ: absent/empty -> any; a configured legacy alias ->
its canonical value; a known capability -> itself; anything else stays as
written and is workable NOWHERE (it is never widened to ``any``). On WRITE only
canonical values are accepted.

Dependencies. Three token forms:
  bare step id ``c``           - sibling step in the same task
  step ref ``PFX-DOM-NNN.c``   - a step in another task
  task ref ``PFX-DOM-NNN``     - that whole task is complete
Result per token: "met", "unmet" or "dangling" (names nothing).
"""
from __future__ import annotations

import difflib

from . import model
from .errors import CrossboxError

MET, UNMET, DANGLING = "met", "unmet", "dangling"


# ---------------------------------------------------------------- targets

def read_target(value, cfg) -> tuple:
    """(canonical_or_raw, known: bool)"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "any", True
    if not isinstance(value, str):
        return repr(value), False
    v = value.strip().lower()
    v = cfg.target_aliases.get(v, v)
    if v in cfg.target_vocabulary():
        return v, True
    return value, False


def workable(value, cfg, caps: set) -> bool:
    t, known = read_target(value, cfg)
    if not known:
        return False
    return t == "any" or t in caps


def check_target_write(value: str, cfg) -> str:
    v = (value or "").strip().lower()
    vocab = cfg.target_vocabulary()
    if v in vocab and v == value.strip():
        return v
    if v in vocab:
        return v
    if v in cfg.target_aliases:
        raise CrossboxError(f"target {value!r} is a legacy spelling; write "
                            f"{cfg.target_aliases[v]!r}")
    near = difflib.get_close_matches(v, sorted(vocab), n=3, cutoff=0.6)
    hint = f"; did you mean {', '.join(near)}" if near else ""
    raise CrossboxError(f"unknown target {value!r}: known targets are "
                        f"{', '.join(sorted(vocab))} (declare capabilities under "
                        f"`machines:` in .crossbox/config.yaml){hint}")


# ---------------------------------------------------------------- deps

def dep_state(token, owner, store) -> tuple:
    """(state, detail) for one depends_on token of a step in task ``owner``
    (a TaskFile)."""
    if not isinstance(token, str) or not token.strip():
        return DANGLING, f"non-string or empty dependency {token!r}"
    g = store.g
    tok = token.strip()
    if "-" not in tok:
        if not model.STEP_ID_RE.fullmatch(tok):
            return DANGLING, f"{tok!r} is not a step id"
        s = owner.step(tok)
        if s is None:
            return DANGLING, f"{owner.id}.{tok} names no sibling step"
        return (MET if s.get("status") in model.TERMINAL else UNMET), f"{owner.id}.{tok}"
    if g.is_ref(tok):
        tid, sid = g.parse_ref(tok)
        try:
            tf = owner if tid == owner.id else store.find(tid)
        except CrossboxError as e:
            return DANGLING, str(e)
        if tf is None:
            return DANGLING, f"{tok}: task {tid} not found"
        if not tf.ok:
            return DANGLING, f"{tok}: task file {tf.path.name} does not parse"
        s = tf.step(sid)
        if s is None:
            return DANGLING, f"{tok}: task {tid} has no step {sid!r}"
        if tf.tier == "archive":
            return MET, tok
        return (MET if s.get("status") in model.TERMINAL else UNMET), tok
    if g.is_task_id(tok):
        try:
            tf = store.find(tok)
        except CrossboxError as e:
            return DANGLING, str(e)
        if tf is None:
            return DANGLING, f"task {tok} not found"
        # parse first: an archived file that does not parse is not "done", it
        # is unread (the step-ref form above tests tf.ok before the tier too)
        if not tf.ok:
            return DANGLING, f"{tok}: task file {tf.path.name} does not parse"
        if tf.tier == "archive":
            return MET, tok
        steps = [s for s in tf.steps if isinstance(s, dict)]
        if steps and all(s.get("status") in model.TERMINAL for s in steps):
            return MET, tok
        return UNMET, tok
    return DANGLING, f"{tok!r} is neither a step id, a step ref nor a task id"


def qualify(token: str, owner_id: str) -> str:
    return f"{owner_id}.{token}" if "-" not in token else token


def sibling_graph(steps: list, owner_id: str) -> dict:
    g = {}
    for s in steps:
        if not isinstance(s, dict) or not isinstance(s.get("id"), str):
            continue
        edges = []
        deps = s.get("depends_on") or []
        if isinstance(deps, list):
            for d in deps:
                if not isinstance(d, str):
                    continue
                if "-" not in d:
                    edges.append(d)
                elif d.startswith(owner_id + "."):
                    edges.append(d[len(owner_id) + 1:])
        g[s["id"]] = edges
    return g


def cycles(graph: dict) -> list:
    """Every elementary cycle found by DFS, each as a list of ids."""
    found = []
    seen_keys = set()
    color = {}

    def dfs(n, stack):
        color[n] = 1
        stack.append(n)
        for m in graph.get(n, []):
            if m not in graph:
                continue
            if color.get(m) == 1:
                cyc = stack[stack.index(m):]
                key = frozenset(cyc)
                if key not in seen_keys:
                    seen_keys.add(key)
                    found.append(cyc + [m])
            elif color.get(m) is None:
                dfs(m, stack)
        stack.pop()
        color[n] = 2

    for n in graph:
        if color.get(n) is None:
            dfs(n, [])
    return found


def _edges(tokens, owner_id: str, store, tasks: dict) -> list:
    """The graph nodes ``(task, step)`` that a step's dependency tokens name.
    A bare id is a sibling, a step ref names its step and a task id names every
    step of that task (an archived task is complete, so it holds no edge)."""
    g = store.g
    out = []
    for d in tokens or []:
        if not isinstance(d, str):
            continue
        d = d.strip()
        if "-" not in d:
            out.append((owner_id, d))
        elif g.is_ref(d):
            out.append(g.parse_ref(d))
        elif g.is_task_id(d):
            out.extend((d, sid) for sid in tasks.get(d, ()))
    return out


def cycle_through(owner_id: str, step_id: str, owner_steps: list, store):
    """The cycle ``[task.step, ..., task.step]`` that the step ``owner_id.step_id``
    closes, or None. ``owner_steps`` are the owner task's steps as they will be
    written (the edited step with its new dependencies); every other open task
    is read from the queue. A cycle elsewhere, not through this step, is not
    reported here: it must not block the edit that could repair it."""
    tasks, deps = {}, {}
    for tf in store.files("queue"):
        if tf.id == owner_id or not tf.ok:
            continue
        tasks[tf.id] = [x["id"] for x in tf.steps
                        if isinstance(x, dict) and isinstance(x.get("id"), str)]
        for x in tf.steps:
            if isinstance(x, dict) and isinstance(x.get("id"), str):
                deps[(tf.id, x["id"])] = x.get("depends_on")
    tasks[owner_id] = [x["id"] for x in owner_steps
                       if isinstance(x, dict) and isinstance(x.get("id"), str)]
    for x in owner_steps:
        if isinstance(x, dict) and isinstance(x.get("id"), str):
            deps[(owner_id, x["id"])] = x.get("depends_on")
    start = (owner_id, step_id)
    parent = {}
    stack = [start]
    seen = {start}
    while stack:
        n = stack.pop()
        for m in _edges(deps.get(n), n[0], store, tasks):
            if m == start:
                path = [n]
                while path[-1] != start:
                    path.append(parent[path[-1]])
                path.reverse()
                return [f"{t}.{i}" for t, i in path + [start]]
            if m not in seen and m in deps:
                seen.add(m)
                parent[m] = n
                stack.append(m)
    return None


def refuse_cycle(owner_id: str, step_id: str, owner_steps: list, store) -> None:
    cyc = cycle_through(owner_id, step_id, owner_steps, store)
    if cyc:
        raise CrossboxError(f"refusing: this would create a dependency cycle "
                            f"{' -> '.join(cyc)}")


def validate_depends(deps: list, owner, step_id: str, store, siblings: list,
                     warn) -> None:
    """Shared by add and edit-step. ``siblings`` = step ids that exist (or will
    exist) in the task. Refuses self-deps, unknown bare ids and unknown task
    refs; warns on step refs that do not resolve."""
    g = store.g
    for d in deps:
        if not isinstance(d, str) or not d.strip():
            raise CrossboxError(f"empty dependency token {d!r}")
        if d == step_id or d == f"{owner.id}.{step_id}":
            raise CrossboxError(f"a step may not depend on itself ({owner.id}.{step_id})")
        if d.strip() == owner.id:
            raise CrossboxError(f"a step may not depend on its own task ({owner.id}): "
                                f"the task cannot finish before the step does")
        if "-" not in d:
            if d not in siblings:
                raise CrossboxError(f"dependency {d!r}: {owner.id} has no step {d!r}")
        elif g.is_ref(d):
            tid, sid = g.parse_ref(d)
            if tid == owner.id:
                if sid not in siblings:
                    raise CrossboxError(f"dependency {d!r}: {owner.id} has no step {sid!r}")
                continue
            st, detail = dep_state(d, owner, store)
            if st == DANGLING:
                warn(f"warning: dependency {d} does not resolve now ({detail})")
        elif g.is_task_id(d):
            if store.find(d) is None:
                raise CrossboxError(f"dependency {d!r}: no such task in queue or archive")
        else:
            raise CrossboxError(f"dependency {d!r} is neither a step id, a step ref "
                                f"nor a task id")
