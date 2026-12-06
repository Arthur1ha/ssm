"""Destination lookup and route planning, executed by shared basic motion."""
import asyncio
import math
import time
from typing import Callable

from cloud.agents.go2.memory import spatial as spatial_memory
from cloud.go2.navigation.astar import astar
from cloud.go2.movement import (
    MotionController, motion_controller, NavMode, ARRIVAL_THRESHOLD,
    HEADING_THRESHOLD, LOOKAHEAD_DIST, MAX_PATH_DEVIATION, REPLAN_INTERVAL,
    MAP_STALE_S, NAV_TIMEOUT, STOP_CONFIRMATION_S, TELEMETRY_RECOVERY_S,
    _normalize_angle,
)


class Navigator:
    """Plan routes; the injected controller owns all physical movement."""

    def __init__(self, controller=None):
        object.__setattr__(self, '_motion', controller if controller is not None else MotionController())

    def __getattr__(self, name):
        return getattr(self._motion, name)

    def __setattr__(self, name, value):
        if name == '_motion' or hasattr(type(self), name):
            object.__setattr__(self, name, value)
        else:
            setattr(self._motion, name, value)

    async def _run_to(self, name, loc=None):
        if loc is None:
            loc = await spatial_memory.find_location(name)
        return await self._motion.run_goal(name, loc, route=self)

    @staticmethod
    def lookahead(*args, **kwargs):
        return _find_lookahead_on_path(*args, **kwargs)

    @staticmethod
    def distance_to_path(*args, **kwargs):
        return _distance_to_path(*args, **kwargs)

    def start_go_to(self, name: str, owner_session_id: str = "system") -> str:
        task = asyncio.create_task(self._run_to(name))
        try:
            return self._begin(name, owner_session_id, task)
        except BaseException:
            task.cancel()
            raise


    async def go_to(self, name: str, owner_session_id: str = "system") -> dict:
        self._begin(name, owner_session_id, asyncio.current_task())
        return await self._run_to(name)


    async def go_to_coordinate(self, x: float, y: float, owner_session_id: str = "system",
                               heading: float | None = None,
                               keepout: tuple[float, float, float] | None = None,
                               speed_limit: float | None = None,
                               minimum_command_speed: float | None = None,
                               holonomic: bool = False,
                               face_target: tuple[float, float] | None = None,
                               stop_when_near_target_m: float | None = None,
                               stop_cell_tolerance_m: float | None = None,
                               face_target_bias_rad: float | Callable[[], float] = 0.0,
                               arrival_tolerance_m: float | None = None,
                               coarse_arrival: bool = False,
                               strafe: bool = False,
                               bounds: tuple[float, float, float, float] | None = None,
                               route_keepout: tuple[float, float, float] | None = None) -> dict:
        """Reach a map coordinate by turning toward the route and walking forward.

        ``holonomic`` is accepted for existing callers but cannot enable mixed
        XY movement. ``heading`` / ``face_target`` only align the body at arrival.
        Explicit sideways/backward requests use move_relative instead.
        ``coarse_arrival`` acquires the ordinary nearby waypoint, then confirms
        rest and final heading without rejecting the settled XY position.
        """
        task = asyncio.current_task()
        self._begin("exploration target", owner_session_id, task)
        return await self._run_to("exploration target", {"name": "exploration target", "x": x, "y": y,
                                                          "heading": heading, "frame_id": "odom",
                                                          "keepout": keepout,
                                                          "route_keepout": route_keepout,
                                                          "bounds": bounds,
                                                          "speed_limit": speed_limit,
                                                          "minimum_command_speed": minimum_command_speed,
                                                          "face_target": face_target,
                                                          "stop_when_near_target_m": stop_when_near_target_m,
                                                          "stop_cell_tolerance_m": stop_cell_tolerance_m,
                                                          "face_target_bias_rad": face_target_bias_rad,
                                                          "arrival_tolerance_m": arrival_tolerance_m,
                                                          "coarse_arrival": coarse_arrival,
                                                          "strafe": strafe,
                                                          "session_id": self._motion.localization_session})


    def _plan_path(self, loc: dict, grid_obj, odom: dict,
                   avoided_points: list[tuple[float, float]] | None = None):
        try:
            start = grid_obj.odom_to_grid(odom["x"], odom["y"])
            raw_goal = grid_obj.odom_to_grid(loc["x"], loc["y"])
        except ValueError:
            return None
        if not grid_obj.is_free(*start):
            return None
        # A cargo estimate can suggest a detour without becoming a physical
        # exclusion zone. Live motion still checks the complete obstacle map.
        advisory = loc.get("route_keepout") if not loc.get("keepout") else None
        keepout = loc.get("keepout") or advisory
        path_grid = grid_obj.grid
        bounds = loc.get("bounds")
        if bounds is not None:
            import numpy as np
            from cloud.go2.navigation.occupancy_grid import TURN_CLEARANCE_M
            path_grid = path_grid.copy()
            yy, xx = np.indices(path_grid.shape)
            wx = grid_obj.origin[0] + (xx + .5) * grid_obj.resolution
            wy = grid_obj.origin[1] + (yy + .5) * grid_obj.resolution
            path_grid |= ((wx < bounds[0] + TURN_CLEARANCE_M) | (wx > bounds[2] - TURN_CLEARANCE_M)
                          | (wy < bounds[1] + TURN_CLEARANCE_M) | (wy > bounds[3] - TURN_CLEARANCE_M))
        if keepout:
            path_grid = path_grid.copy()
            for gy in range(path_grid.shape[0]):
                for gx in range(path_grid.shape[1]):
                    wx, wy = grid_obj.grid_to_odom(gx, gy)
                    if math.hypot(wx - keepout[0], wy - keepout[1]) < keepout[2]:
                        path_grid[gy, gx] = True
        if avoided_points:
            if path_grid is grid_obj.grid:
                path_grid = path_grid.copy()
            for wx, wy in avoided_points:
                try:
                    ix, iy = grid_obj.odom_to_grid(wx, wy)
                except ValueError:
                    continue
                path_grid[iy, ix] = True
        if path_grid[start[1], start[0]]:
            if advisory:
                return self._plan_path({**loc, "route_keepout": None}, grid_obj, odom, avoided_points)
            return None
        goal = raw_goal
        goal_tolerance = loc.get('arrival_tolerance_m') or ARRIVAL_THRESHOLD
        if not grid_obj.is_free(*goal):
            # Only known free cells reachable from the robot may be stop points.
            candidates = []
            radius = math.ceil(goal_tolerance / grid_obj.resolution)
            for dy in range(-radius, radius + 1):
                for dx in range(-radius, radius + 1):
                    candidate = (raw_goal[0] + dx, raw_goal[1] + dy)
                    if not grid_obj.is_free(*candidate):
                        continue
                    wx, wy = grid_obj.grid_to_odom(*candidate)
                    if math.hypot(wx - loc["x"], wy - loc["y"]) <= goal_tolerance:
                        candidates.append((math.hypot(wx - loc["x"], wy - loc["y"]), candidate))
            for _, candidate in sorted(candidates):
                path = astar(path_grid, start, candidate)
                if path:
                    goal = candidate
                    break
            else:
                goal = None
        path = astar(path_grid, start, goal) if goal is not None else None
        if (path is None and keepout and not advisory and loc.get("face_target") is not None
                and loc.get('arrival_tolerance_m') is None):
            # The live map may mark the original stop cell occupied as the
            # robot approaches. Choose a new reachable stop from this map.
            from cloud.go2.perception.rgb_lidar import select_reachable_stop
            stop = select_reachable_stop(grid_obj, odom, loc["face_target"])
            if stop is not None:
                goal = grid_obj.odom_to_grid(stop["x"], stop["y"])
                path = astar(path_grid, start, goal)
        if path is None:
            if advisory:
                return self._plan_path({**loc, "route_keepout": None}, grid_obj, odom, avoided_points)
            return None
        wx, wy = grid_obj.grid_to_odom(*goal)
        if goal == raw_goal:
            # Grid cells select a route, not a replacement coordinate. In
            # particular, a short forward move must not acquire a lateral
            # offset (and unwanted yaw) solely through cell-center rounding.
            from cloud.go2.navigation.occupancy_grid import TURN_CLEARANCE_M
            x, y = loc['x'], loc['y']
            body_clear = getattr(grid_obj, 'is_body_clear', None)
            heading = loc.get('heading') if loc.get('heading') is not None else odom.get('heading', 0.)
            within_bounds = bounds is None or (bounds[0]+TURN_CLEARANCE_M <= x <= bounds[2]-TURN_CLEARANCE_M
                                              and bounds[1]+TURN_CLEARANCE_M <= y <= bounds[3]-TURN_CLEARANCE_M)
            outside_keepout = not keepout or math.hypot(x-keepout[0], y-keepout[1]) >= keepout[2]
            if within_bounds and outside_keepout and callable(body_clear) and body_clear(x, y, heading):
                wx, wy = x, y
        return path, grid_obj, (wx, wy, goal != raw_goal)


    async def start_patrol(self, stops: list[str], owner_session_id: str = "system") -> dict:
        # Patrol needs a persistent map. The current rolling point cloud supplies
        # obstacles only, so do not start an autonomous movement loop.
        self.status, self.reason, self.message = "blocked", "map_unavailable", "巡逻需已验证的持久地图"
        return {"status": self.status, "reason": self.reason, "message": self.message}


def _find_lookahead_on_path(
    path: list[tuple[int, int]],
    grid_obj,
    robot_x: float,
    robot_y: float,
    robot_heading: float,
    goal_loc: dict,
    front_only: bool = True,
) -> tuple[float, float]:
    """Find the next route point, without revisiting the path behind the robot."""
    if not path:
        return goal_loc["x"], goal_loc["y"]
    # Replanning and odom updates can move the robot past the first few path
    # cells. Never select a cell behind the nearest point on this path.
    nearest_index = min(
        range(len(path)),
        key=lambda index: sum((coordinate - robot_coordinate) ** 2
                              for coordinate, robot_coordinate in zip(
                                  grid_obj.grid_to_odom(*path[index]),
                                  (robot_x, robot_y))),
    )
    for ix, iy in path[nearest_index + 1:]:
        wx, wy = grid_obj.grid_to_odom(ix, iy)
        dx, dy = wx - robot_x, wy - robot_y
        dist = math.sqrt(dx * dx + dy * dy)
        if dist < LOOKAHEAD_DIST:
            continue
        # 只选前方点（与当前朝向点积 > 0，排除身后点）
        if not front_only or math.cos(robot_heading) * dx + math.sin(robot_heading) * dy > 0:
            return wx, wy
    return goal_loc["x"], goal_loc["y"]


def _distance_to_path(
    path: list[tuple[int, int]],
    grid_obj,
    robot_x: float,
    robot_y: float,
) -> float:
    """返回机器人到路径最近节点的距离（米），用于判断是否需要重规划。"""
    min_d2 = float("inf")
    for ix, iy in path:
        wx, wy = grid_obj.grid_to_odom(ix, iy)
        d2 = (wx - robot_x) ** 2 + (wy - robot_y) ** 2
        if d2 < min_d2:
            min_d2 = d2
    return math.sqrt(min_d2) if min_d2 < float("inf") else 0.0


navigator = Navigator(motion_controller)
