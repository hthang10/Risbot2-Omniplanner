import heapq
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from dsg_pddl.pddl_grounding import GroundedPddlProblem
from dsg_pddl.pddl_utils import lisp_string_to_ast

logger = logging.getLogger(__name__)


DEFAULT_FD_SEARCH = (
    "let(hff, ff(), let(hcea, cea(), lazy_greedy([hff, hcea], preferred=[hff, hcea])))"
)


def _strip_pddl_comments(text: str) -> str:
    return re.sub(r";[^\n]*", "", text or "")


def _parse_pddl_ast(text: str) -> tuple:
    """Bộ phân tích S-expression PDDL an toàn (không bị dính token `)(` hoặc xuống dòng)."""
    toks = re.findall(r"\(|\)|[^\s()]+", _strip_pddl_comments(text))
    if not toks:
        raise SyntaxError("Empty PDDL expression")

    def _read(idx: int):
        tok = toks[idx]
        if tok == "(":
            items = []
            idx += 1
            while idx < len(toks) and toks[idx] != ")":
                val, idx = _read(idx)
                items.append(val)
            if idx >= len(toks) or toks[idx] != ")":
                raise SyntaxError("Missing closing ')' in PDDL expression")
            return tuple(items), idx + 1
        if tok == ")":
            raise SyntaxError("Unexpected ')' in PDDL expression")
        return tok, idx + 1

    ast, _ = _read(0)
    return ast


def _normalize_ast_lower(node):
    if isinstance(node, tuple):
        return tuple(_normalize_ast_lower(c) for c in node)
    if isinstance(node, list):
        return [_normalize_ast_lower(c) for c in node]
    if isinstance(node, str):
        return node.lower()
    return node


def _parse_pddl_objects(obj_clause: tuple) -> Dict[str, List[str]]:
    objects_by_type: Dict[str, List[str]] = defaultdict(list)
    buf: List[str] = []
    expect_type = False
    for tok in obj_clause[1:]:
        if expect_type:
            objects_by_type[str(tok)].extend(buf)
            buf = []
            expect_type = False
        elif tok == "-":
            expect_type = True
        else:
            buf.append(str(tok))
    if buf:
        objects_by_type["object"].extend(buf)
    return dict(objects_by_type)


def _dijkstra_path(
    adj: Dict[str, Set[str]],
    edge_cost: Dict[Tuple[str, str], float],
    start: str,
    targets: Set[str],
) -> Optional[Tuple[float, List[str]]]:
    if not targets:
        return None
    if start in targets:
        return 0.0, [start]

    pq: List[Tuple[float, str]] = [(0.0, start)]
    dist: Dict[str, float] = {start: 0.0}
    prev: Dict[str, str] = {}

    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, float("inf")):
            continue
        if u in targets:
            path = [u]
            cur = u
            while cur in prev:
                cur = prev[cur]
                path.append(cur)
            path.reverse()
            return d, path
        for v in sorted(adj.get(u, ())):
            w = edge_cost.get((u, v), edge_cost.get((v, u), 1.0))
            if w < 0:
                w = 0.0
            nd = d + w
            if nd < dist.get(v, float("inf")):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))
    return None


def _is_final_position_atom(atom: tuple) -> bool:
    if not isinstance(atom, tuple) or not atom:
        return False
    return atom[0] in ("at-poi", "at-place", "at-object", "at-region", "in-region")


def _solve_pddl_builtin(problem_str: str, domain_str: str = "") -> str:
    """
    Bộ giải PDDL tích hợp cho các domain di chuyển / kiểm tra / sắp xếp vật thể trên 3D DSG
    (cả single-robot và multi-robot), sử dụng Dijkstra trên đồ thị connected + distance.
    Trả về chuỗi kế hoạch theo định dạng Fast Downward.
    """
    ast = _normalize_ast_lower(_parse_pddl_ast(problem_str))

    domain_name = ""
    objects_by_type: Dict[str, List[str]] = {}
    init_facts: tuple = ()
    goal_ast: Optional[tuple] = None

    for clause in ast:
        if not isinstance(clause, tuple) or not clause:
            continue
        head = clause[0]
        if head == ":domain" and len(clause) >= 2:
            domain_name = str(clause[1])
        elif head == ":objects":
            objects_by_type = _parse_pddl_objects(clause)
        elif head == ":init":
            init_facts = clause[1:]
        elif head == ":goal" and len(clause) >= 2:
            goal_ast = clause[1]

    if not domain_name and domain_str:
        domain_lower = _strip_pddl_comments(domain_str).lower()
        m = re.search(r"\(\s*domain\s+([^\s)]+)", domain_lower)
        if m:
            domain_name = m.group(1)

    adj: Dict[str, Set[str]] = defaultdict(set)
    edge_cost: Dict[Tuple[str, str], float] = {}
    robot_pos: Dict[str, str] = {}
    object_place: Dict[str, str] = {}
    region_places: Dict[str, Set[str]] = defaultdict(set)
    suspicious: Set[str] = set()
    holding: Dict[str, Optional[str]] = {}
    hand_full: Dict[str, bool] = defaultdict(bool)

    for fact in init_facts:
        if not isinstance(fact, tuple) or not fact:
            continue
        pred = fact[0]
        if pred == "connected" and len(fact) >= 3:
            s, t = str(fact[1]), str(fact[2])
            adj[s].add(t)
            adj[t].add(s)
        elif pred == "=" and len(fact) >= 3 and isinstance(fact[1], tuple):
            fn = fact[1]
            if fn and fn[0] == "distance" and len(fn) >= 3:
                s, t = str(fn[1]), str(fn[2])
                w = float(fact[2])
                edge_cost[(s, t)] = w
                if (t, s) not in edge_cost:
                    edge_cost[(t, s)] = w
        elif pred == "at-poi":
            if len(fact) == 2:
                robot_pos[""] = str(fact[1])
            elif len(fact) >= 3:
                robot_pos[str(fact[1])] = str(fact[2])
        elif pred == "object-in-place" and len(fact) >= 3:
            object_place[str(fact[1])] = str(fact[2])
        elif pred == "place-in-region" and len(fact) >= 3:
            region_places[str(fact[2])].add(str(fact[1]))
        elif pred == "suspicious" and len(fact) >= 2:
            suspicious.add(str(fact[1]))
        elif pred == "holding":
            if len(fact) == 2:
                holding[""] = str(fact[1])
                hand_full[""] = True
            elif len(fact) >= 3:
                holding[str(fact[1])] = str(fact[2])
                hand_full[str(fact[1])] = True

    multirobot = (
        "multirobot" in domain_name
        or bool(objects_by_type.get("robot"))
        or any(
            isinstance(f, tuple) and len(f) >= 3 and f[0] == "at-poi"
            for f in init_facts
        )
    )
    if not robot_pos:
        if multirobot and objects_by_type.get("robot"):
            for r in objects_by_type["robot"]:
                robot_pos[r] = f"pstart{r}"
        else:
            robot_pos[""] = "pstart"

    default_robot = next(iter(robot_pos))
    visited: Set[str] = set(robot_pos.values())
    all_places = set(objects_by_type.get("place", []))
    actions: List[tuple] = []
    total_cost = 0.0

    def _emit_goto(r: str, targets: Set[str]) -> str:
        nonlocal total_cost
        cur = robot_pos[r]
        res = _dijkstra_path(adj, edge_cost, cur, targets)
        if res is None:
            raise RuntimeError(
                f"No PDDL path from '{cur}' to any target in {sorted(targets)}"
            )
        _, path = res
        for u, v in zip(path[:-1], path[1:]):
            w = edge_cost.get((u, v), edge_cost.get((v, u), 1.0))
            if multirobot:
                actions.append(("goto-poi", r, u, v))
            else:
                actions.append(("goto-poi", u, v))
            total_cost += w
            visited.add(v)
            robot_pos[r] = v
        return robot_pos[r]

    def _emit_inspect(r: str, obj: str) -> None:
        nonlocal total_cost
        if obj not in suspicious:
            return
        _emit_goto(r, {obj})
        if multirobot:
            actions.append(("inspect", r, obj))
        else:
            actions.append(("inspect", obj))
        total_cost += 1.0
        suspicious.discard(obj)

    def _ensure_holding(r: str, obj: str) -> None:
        if holding.get(r) == obj:
            return
        if hand_full.get(r) and holding.get(r):
            prev_obj = holding[r]
            drop_place = _emit_goto(r, all_places) if all_places else robot_pos[r]
            if multirobot:
                actions.append(("place-object", r, prev_obj, drop_place))
            else:
                actions.append(("place-object", prev_obj, drop_place))
            object_place[prev_obj] = drop_place
            holding[r] = None
            hand_full[r] = False

        _emit_inspect(r, obj)
        _emit_goto(r, {obj})
        src_place = object_place.get(obj)
        if src_place is None:
            # Fallback về place gần object nhất trên đồ thị kết nối
            for nb in sorted(adj.get(obj, ())):
                if nb in all_places:
                    src_place = nb
                    break
        if src_place is None:
            raise RuntimeError(f"Cannot pick '{obj}': missing (object-in-place {obj} ?p)")
        if multirobot:
            actions.append(("pick-object", r, obj, src_place))
        else:
            actions.append(("pick-object", obj, src_place))
        object_place.pop(obj, None)
        holding[r] = obj
        hand_full[r] = True

    def _resolve_atom(atom: tuple) -> None:
        if not isinstance(atom, tuple) or not atom:
            return
        pred = atom[0]
        if pred in ("and",):
            children = list(atom[1:])
            visit_phase = [c for c in children if not _is_final_position_atom(c)]
            final_phase = [c for c in children if _is_final_position_atom(c)]
            for child in visit_phase + final_phase:
                _resolve_atom(child)
            return
        if pred == "or":
            # Thử chọn nhánh đầu tiên khả thi và có khoảng cách Dijkstra ngắn nhất
            best_choice = None
            best_score = float("inf")
            for branch in atom[1:]:
                score = _estimate_goal_cost(branch)
                if score < best_score:
                    best_score = score
                    best_choice = branch
            if best_choice is not None:
                _resolve_atom(best_choice)
            return
        if pred == "not" and len(atom) >= 2 and isinstance(atom[1], tuple):
            inner = atom[1]
            if inner[0] == "suspicious" and len(inner) >= 2:
                _emit_inspect(default_robot, str(inner[1]))
            return

        if pred in ("visited-poi", "visited-place", "visited-object") and len(atom) >= 2:
            target = str(atom[1])
            if target not in visited:
                # Nếu multirobot với nhiều robot, chọn robot có đường đi ngắn nhất
                chosen_r = _pick_closest_robot({target})
                _emit_goto(chosen_r, {target})
        elif pred == "visited-region" and len(atom) >= 2:
            reg = str(atom[1])
            targets = region_places.get(reg, set())
            if not targets:
                if reg in adj or any(reg in v for v in adj.values()):
                    targets = {reg}
                else:
                    raise RuntimeError(f"Region '{reg}' has no places in problem")
            if not any(p in visited for p in targets):
                chosen_r = _pick_closest_robot(targets)
                _emit_goto(chosen_r, targets)
        elif pred == "explored-region" and len(atom) >= 2:
            reg = str(atom[1])
            targets = region_places.get(reg, set())
            if not targets:
                raise RuntimeError(f"Region '{reg}' has no places to explore")
            chosen_r = _pick_closest_robot(targets)
            remaining = {p for p in targets if p not in visited}
            while remaining:
                reached = _emit_goto(chosen_r, remaining)
                remaining.discard(reached)
        elif pred in ("at-poi", "at-place", "at-object", "at-region"):
            if len(atom) == 2:
                target = str(atom[1])
                r = default_robot
            elif len(atom) >= 3:
                r, target = str(atom[1]), str(atom[2])
            else:
                return
            if robot_pos.get(r) != target:
                _emit_goto(r, {target})
        elif pred == "in-region":
            if len(atom) == 2:
                r, reg = default_robot, str(atom[1])
            elif len(atom) >= 3:
                r, reg = str(atom[1]), str(atom[2])
            else:
                return
            targets = region_places.get(reg, set())
            if not targets:
                raise RuntimeError(f"Region '{reg}' has no places in problem")
            if robot_pos.get(r) not in targets:
                _emit_goto(r, targets)
        elif pred == "safe" and len(atom) >= 2:
            _emit_inspect(default_robot, str(atom[1]))
        elif pred == "holding":
            if len(atom) == 2:
                r, obj = default_robot, str(atom[1])
            elif len(atom) >= 3:
                r, obj = str(atom[1]), str(atom[2])
            else:
                return
            _ensure_holding(r, obj)
        elif pred == "object-in-place" and len(atom) >= 3:
            obj, dst_place = str(atom[1]), str(atom[2])
            if object_place.get(obj) != dst_place:
                chosen_r = _pick_closest_robot({obj})
                _ensure_holding(chosen_r, obj)
                _emit_goto(chosen_r, {dst_place})
                if multirobot:
                    actions.append(("place-object", chosen_r, obj, dst_place))
                else:
                    actions.append(("place-object", obj, dst_place))
                object_place[obj] = dst_place
                holding[chosen_r] = None
                hand_full[chosen_r] = False

    def _pick_closest_robot(targets: Set[str]) -> str:
        if len(robot_pos) <= 1:
            return default_robot
        best_r = default_robot
        best_d = float("inf")
        for r, pos in robot_pos.items():
            res = _dijkstra_path(adj, edge_cost, pos, targets)
            if res is not None and res[0] < best_d:
                best_d = res[0]
                best_r = r
        return best_r

    def _estimate_goal_cost(node) -> float:
        if not isinstance(node, tuple) or not node:
            return 0.0
        p = node[0]
        if p in ("visited-poi", "visited-place", "visited-object") and len(node) >= 2:
            t = str(node[1])
            res = _dijkstra_path(adj, edge_cost, robot_pos[_pick_closest_robot({t})], {t})
            return res[0] if res else float("inf")
        if p == "visited-region" and len(node) >= 2:
            ts = region_places.get(str(node[1]), set())
            if not ts:
                return float("inf")
            res = _dijkstra_path(adj, edge_cost, robot_pos[_pick_closest_robot(ts)], ts)
            return res[0] if res else float("inf")
        if p in ("at-poi", "at-place", "at-object") and len(node) >= 2:
            r = default_robot if len(node) == 2 else str(node[1])
            t = str(node[-1])
            res = _dijkstra_path(adj, edge_cost, robot_pos.get(r, robot_pos[default_robot]), {t})
            return res[0] if res else float("inf")
        if p == "in-region" and len(node) >= 2:
            r = default_robot if len(node) == 2 else str(node[1])
            ts = region_places.get(str(node[-1]), set())
            res = _dijkstra_path(adj, edge_cost, robot_pos.get(r, robot_pos[default_robot]), ts)
            return res[0] if res else float("inf")
        if p == "and":
            return sum(_estimate_goal_cost(c) for c in node[1:])
        return 0.0

    if goal_ast is not None:
        _resolve_atom(goal_ast)

    lines = [f"({' '.join(str(x) for x in act)})\n" for act in actions]
    lines.append(f"; cost = {int(round(total_cost))} (general cost)\n")
    return "".join(lines)


def _is_native_fast_downward(fd_path: Optional[str]) -> bool:
    if not fd_path:
        return False
    try:
        with open(fd_path, "rb") as f:
            head = f.read(1024)
        if (
            b"dsg_pddl.pddl_planning" in head
            or b"fast_downward_cli" in head
            or b"'omniplanner'" in head
            or b'"omniplanner"' in head
        ):
            return False
    except OSError:
        return False
    return True


def fast_downward_cli(argv: Optional[List[str]] = None) -> int:
    """
    Điểm vào CLI thay thế `fast-downward` để chạy từ shell nếu cần: đọc file domain/problem
    từ tham số dòng lệnh và ghi kết quả kế hoạch vào `--plan-file` (mặc định `sas_plan`).
    """
    args = list(sys.argv[1:] if argv is None else argv)
    plan_file = "sas_plan"
    positional: List[str] = []
    flags_with_values = {
        "--plan-file",
        "--alias",
        "--overall-time-limit",
        "--search",
        "--evaluator",
        "--translate-options",
        "--search-options",
    }
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--plan-file" and i + 1 < len(args):
            plan_file = args[i + 1]
            i += 2
            continue
        if tok in flags_with_values and i + 1 < len(args):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        positional.append(tok)
        i += 1

    if not positional:
        sys.stderr.write("Usage: fast-downward [--plan-file PLAN] [DOMAIN] PROBLEM\n")
        return 2

    if len(positional) >= 2:
        domain_fn, problem_fn = positional[0], positional[1]
        with open(domain_fn, "r") as f:
            domain_str = f.read()
    else:
        problem_fn = positional[0]
        domain_str = ""

    with open(problem_fn, "r") as f:
        problem_str = f.read()

    plan_text = _solve_pddl_builtin(problem_str, domain_str)
    plan_dir = os.path.dirname(os.path.abspath(plan_file))
    if plan_dir:
        os.makedirs(plan_dir, exist_ok=True)
    with open(plan_file, "w") as f:
        f.write(plan_text)
    return 0


def solve_pddl(problem: GroundedPddlProblem):
    """Giải bài toán PDDL bằng fast-downward bên ngoài nếu có, hoặc tự động dùng bộ giải tích hợp."""
    with tempfile.TemporaryDirectory() as tmpdirname:
        now = datetime.now()
        key = str(uuid.uuid4())[:8]
        formatted_str = now.strftime("%Y-%m-%d_%H_%M_%S")

        problem_fn = os.path.join(tmpdirname, "problem.pddl")
        debug_problem_fn = os.path.expanduser(
            f"~/omniplanner_problem_{formatted_str}_{key}.pddl"
        )
        domain_fn = os.path.join(tmpdirname, "domain.pddl")
        debug_domain_fn = os.path.expanduser(
            f"~/omniplanner_domain_{formatted_str}_{key}.pddl"
        )
        plan_fn = os.path.join(tmpdirname, "plan.txt")
        debug_plan_fn = os.path.expanduser(
            f"~/omniplanner_plan_{formatted_str}_{key}.pddl"
        )

        with open(problem_fn, "w") as fo:
            fo.write(problem.problem_str)

        with open(debug_problem_fn, "w") as fo:
            fo.write(problem.problem_str)

        domain_str = problem.domain.to_string()
        with open(domain_fn, "w") as fo:
            fo.write(domain_str)

        with open(debug_domain_fn, "w") as fo:
            fo.write(domain_str)

        fd_bin = shutil.which("fast-downward")
        use_external = (
            os.getenv("OMNIPLANNER_USE_BUILTIN_PDDL", "").strip() not in ("1", "true", "yes")
            and _is_native_fast_downward(fd_bin)
        )

        lines = None
        if use_external:
            fd_alias = os.getenv("ADT4_FD_ALIAS", "").strip()
            fd_search = os.getenv("ADT4_FD_SEARCH", "").strip()
            fd_time_limit = os.getenv("ADT4_FD_OVERALL_TIME_LIMIT", "").strip()

            command = [fd_bin, "--plan-file", plan_fn]
            if fd_time_limit:
                command += ["--overall-time-limit", fd_time_limit]
            if fd_alias:
                command += ["--alias", fd_alias]
            command += [domain_fn, problem_fn]
            if not fd_alias:
                command += ["--search", fd_search or DEFAULT_FD_SEARCH]

            logger.warning(f"Calling external Fast Downward: {command}")
            try:
                proc = subprocess.run(command)
                logger.warning(f"Return code: {proc}")
                if os.path.exists(plan_fn):
                    with open(plan_fn, "r") as fo:
                        lines = fo.readlines()
            except Exception as ex:
                logger.warning(
                    f"External fast-downward invocation failed ({ex}); falling back to built-in PDDL solver."
                )

        if lines is None:
            try:
                plan_text = _solve_pddl_builtin(problem.problem_str, domain_str)
                with open(plan_fn, "w") as fo:
                    fo.write(plan_text)
                with open(plan_fn, "r") as fo:
                    lines = fo.readlines()
            except Exception as ex:
                output_dir = os.getenv("ADT4_OUTPUT_DIR", "")
                debug_fn = os.path.join(output_dir, "pddl_problem_debugging.pddl")
                logger.warning(
                    f"Planning failed ({ex}). Please see {debug_fn} for the failed problem file."
                )
                with open(debug_fn, "w") as fo:
                    fo.write(problem.problem_str)
                raise Exception(
                    f"Planning failed ({ex}), please see {debug_fn} for failed problem file."
                )

        with open(debug_plan_fn, "w") as fo:
            fo.writelines(lines)

    plan = [lisp_string_to_ast(line) for line in lines if line.strip() and not line.lstrip().startswith(";")]
    return plan
