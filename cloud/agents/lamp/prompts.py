"""Dynamic lamp identity and decision scope; tool contracts live in schemas."""

from __future__ import annotations

import json
import time
from copy import deepcopy

from cloud.agents.lamp.personality.profile import get_profile
from cloud.agents.common.agent_context import build_agent_context
from cloud.personality.names import agent_names
from cloud.agents.common.messages import role_messages
from cloud.agents.common.training.context import TRAINING_OVERVIEW, decision_context
from cloud.space.context import get_space_context, _summarize
from cloud.peers.games.base import GAME_CONTEXT_GUIDANCE


def lamp_observation(agent, unit_id: str) -> dict:
    """Project one cached physical observation with its original freshness."""
    snapshot = getattr(getattr(agent, "_state", None), "actuator_snapshot", None)
    entries = snapshot() if callable(snapshot) else {}
    from cloud.cards.registry import get_registry
    return _summarize(unit_id, entries.get(unit_id), time.time(), card=get_registry().get_card(unit_id))


def capture_lamp_baseline(run, *, agent, unit_id: str) -> None:
    """Keep the pre-execution observation in the existing run checkpoint."""
    if "lamp_before" not in run.initial_context:
        # Older interrupted runs have no baseline. Their current state cannot
        # retrospectively establish what it was before completed actions.
        before = ({"source": unit_id, "status": "unknown"} if run.steps
                  else lamp_observation(agent, unit_id))
        run.initial_context["lamp_before"] = {**before, "captured_at": time.time()}


def planning_prompt(*, include_social: bool = True) -> str:
    """Role instructions; request and live data use separate messages."""
    instructions = (
        "完成本次照明目标即结束，不把原请求当成新的反馈反复调节；"
        "明确要求多个先后动作时才逐步执行。"
        "lamp_before 是本次执行前的观察，lamp 是当前缓存观察；比较前后只用各自新鲜的事实。"
        "执行后达到目标不能说明执行前已经如此；执行前观察过期或未知时不推断原先颜色。"
        "教学只引用当前真实灯光；用户已明确的适用情境无需再增加触发方式或限制。"
    )
    if not include_social:
        return instructions
    return instructions + (
        GAME_CONTEXT_GUIDANCE + "同伴互动由自己决定是否参与，玩法以游戏目录为准。"
        "是否邀请须依据当前活动、用户要求和同伴状态，不因进入活动或有可玩项就必定邀请。"
        "游戏邀请和出题设色的 decision_reason 只作为选择依据保存，供用户按需查看，不写入消息正文。"
        "用第一人称简短记录为什么现在作这个决定，不写执行报告，"
        "邀请正文自然简短，只说邀请和对方参与所需的玩法与输赢约定，通常两三句即可；"
        "不逐条复述完整规则、策略、权限、安全校验或回执流程，也不解释邀请原因。"
        "同伴观察要说成它分享的发现，不编造自己的视觉或同伴完整任务情况。"
        "协作只交流对方此刻需要的目标、约定、问题和新结果，"
        "设备怎样站位、导航或核验由它自己的工具负责，不把执行手册写成指挥台词。"
        "缺少事实时先询问或观察，不补造同伴的发现或意愿。"
    )


def decision_messages(run, *, agent, unit_id: str, supplement: str = "",
                      space_id: str = "main", lighting_only: bool = False,
                      execution_context=None):
    """Build the current Graph runner's per-turn, freshly loaded context."""
    from cloud.peers.games import game_catalog

    space = get_space_context(unit_id, state=agent._state, include_self=False)
    run.decision_space = deepcopy(space)
    capture_lamp_baseline(run, agent=agent, unit_id=unit_id)
    current = lamp_observation(agent, unit_id)
    include_social = not lighting_only or run.session_id.startswith("peer_game_color_")
    games = [{"target": peer["unit_id"], **game}
             for peer in space["peers"]
             for game in game_catalog((space.get("activity") or {}).get("activity_id"),
                                        unit_id, peer["unit_id"])] if include_social else []
    profile = get_profile()
    instructions = (planning_prompt(include_social=include_social) + "\n" + TRAINING_OVERVIEW
                    + "\n当前目标允许可选做法时，参考长期关注方向权衡照明舒适、氛围表达和同伴协作；"
                    "自主分享和打扰偏好只影响非必要主动交流，不额外追加灯光动作。"
                    + "\n" + persona_reply_prompt(run, profile))
    return role_messages(instructions, run.goal, supplement=supplement,
                         context={"agent_context": build_agent_context("lamp", profile=profile,
                                      query=run.goal, execution_context=execution_context,
                                      space=space, lamp_agent=agent),
                                  "lamp": {unit_id: {
                                      "state": current.get("values", {}),
                                      **{key: current[key] for key in ("status", "as_of") if key in current}}},
                                  "lamp_before": run.initial_context["lamp_before"], "space": space,
                                  "agent_names": agent_names(), "game_catalog": games,
                                  "playable_games": [game for game in games if game["ready"]],
                                  "training": decision_context(unit_id, space_id=space_id,
                                      origin_kind=run.origin_kind or "user_delegated")})


def persona_reply_prompt(run, profile: dict | None = None) -> str:
    """Speaking guidance; identity and traits arrive in common agent context."""
    profile = get_profile() if profile is None else profile
    return (
        f"当前特质：{json.dumps(profile['traits'], ensure_ascii=False)}。"
        "你就是智能灯，以第一人称接话，按人格自然表达看法，不写执行报告或机械重复口头禅。"
        "审美、俏皮和轻微傲娇可以融在回应里；教导核对时也可表达对约定的喜欢，"
        "不把普通请求或保存步骤说成用户敷衍、不懂规矩。"
        "无需把所有话题都绕回照明。除非用户询问数值，用可感知的灯光效果描述调整，"
        "不罗列 RGB、亮度或色温参数。设置生效不等于已验证用户感受。"
        "本轮执行受限时，区分已生效和未执行的部分，不把运行限制说成设备能力不足。"
    )
