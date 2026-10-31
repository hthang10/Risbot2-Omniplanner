import time
from dataclasses import dataclass
from typing import Any, List, overload

import numpy as np
from plum import dispatch
from spark_dsg import DynamicSceneGraph

from omniplanner.omniplanner import PlanningDomain, RobotWrapper
from omniplanner.utils import str_to_ns_value


class GotoPointsDomain(PlanningDomain):
    pass


class GroundedGotoPointsProblem:
    def __init__(self, start_point, points):
        self.start_point = start_point
        self.goal_points = points


@dataclass
class GotoPointsPlan:
    plan: list

    def append(self, gpplan):
        assert isinstance(gpplan, GotoPointsPlan)
        self.plan.append(gpplan.append)


@dataclass
class GotoPointPrimitive:
    start: np.ndarray
    goal: np.ndarray


@dataclass
class GotoPointsGoal:
    goal_points: List[str]
    robot_id: str


@overload
@dispatch
def ground_problem(
    domain: GotoPointsDomain,
    dsg: DynamicSceneGraph,
    robot_states: dict,
    goal: GotoPointsGoal,
    feedback: Any = None,
) -> RobotWrapper[GroundedGotoPointsProblem]:
    start = robot_states[goal.robot_id]

    def get_loc(symbol):
        if "," in str(symbol):
            try:
                parts = [float(p.strip()) for p in str(symbol).split(",")]
                if len(parts) >= 2:
                    return np.array(parts[:2])
            except ValueError:
                pass
        node = dsg.find_node(str_to_ns_value(symbol))
        if node is None:
            raise Exception(f"Requested symbol {symbol} not in scene graph")
        return node.attributes.position[:2]


    referenced_points = np.array([get_loc(symbol) for symbol in goal.goal_points])
    return RobotWrapper(
        goal.robot_id,
        ground_problem(
            domain,
            referenced_points,
            start,
            [i for i in range(len(goal.goal_points))],
            feedback,
        ),
    )


@dispatch
def ground_problem(
    domain: GotoPointsDomain,
    map_context: np.ndarray,
    start: Any,
    goal: list,
    feedback: Any = None,
) -> GroundedGotoPointsProblem:
    if start is None:
        raise Exception("No robot pose available (TF lookup failed); refusing to plan from origin")
    elif isinstance(start, np.ndarray) and len(start) > 2:
        start_pt = start[:2]
    else:
        start_pt = start
    point_sequence = map_context[goal]
    return GroundedGotoPointsProblem(start_pt, point_sequence)


@dispatch
def make_plan(
    grounded_problem: GroundedGotoPointsProblem, map_context: Any
) -> GotoPointsPlan:
    time.sleep(3)
    plan = []
    p = GotoPointPrimitive(
        grounded_problem.start_point, grounded_problem.goal_points[0]
    )
    plan.append(p)
    for idx in range(len(grounded_problem.goal_points) - 1):
        p = GotoPointPrimitive(
            grounded_problem.goal_points[idx], grounded_problem.goal_points[idx + 1]
        )
        plan.append(p)

    return GotoPointsPlan(plan)
