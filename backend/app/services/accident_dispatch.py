"""事故成因分派单 / 事故排查清单领域服务。

事故上报原先只能一笔一笔生成隐患，本服务补上「在事故列表多选已确认事故 →
批量下达排查」的入口，并把分派、接单、执行、更正、提请验收串成一条可回查的链：

* 一张分派单可以包含多个排查事项（item）。同一整改班组、同一排查原因的多起
  事故合并成一个事项，但每起事故仍保留自己的整改责任人。
* 只有「已确认」的事故允许进入批量分派；初步原因仍待与上报人核对的记录会留在
  分派单里但暂不下发，避免用未经核对的原因直接派工。
* 同一批次重复/并发重试只补办尚未下发的事故原因。已经受理、执行过的排查结果
  不会被用来替尚未受理的事故销账。
* 原因更正分两种：尚未进入整改的原地更新；已经受理/交接/执行的原因更正会
  保留前后原因与前后责任人，并生成新的「当前待查项」，已执行的排查原样留档。
* 隐患整改落实分派单：下达时生成隐患单，执行完成时回写隐患状态；提请验收时
  只按真实下达且已执行的排查范围生成验收记录。

所有写入都在同一把可重入锁内完成，因此并发重试不会重复建事项，也不会覆盖
其他请求刚刚写入的受理结果。
"""
from __future__ import annotations

import threading
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from app.store import store

# 这三张表是跨模块支撑表，不计入 18 个业务模块，也不会出现在模块总览里。
BATCH_TABLE = "accident_dispatch_batch"
ITEM_TABLE = "accident_dispatch_item"
INVESTIGATION_TABLE = "accident_investigation"

# 单起事故在排查链上的状态（由分派事项逐起记录，不共享事项状态）。
ACCIDENT_STATUSES = (
    "待核对",   # 初步原因待和原上报人核对，尚未下发
    "待受理",   # 已下发，整改班组尚未接单
    "已受理",   # 班组已接单，尚未当班交接
    "已交接",   # 已进入当班交接
    "已执行",   # 排查完成，可提请验收
    "已提请验收",
    "已验收",
    "已撤回",
)

_ACTIVE_INVESTIGATION_STATUSES = {
    "待核对", "待受理", "已受理", "已交接", "已执行", "已提请验收",
}
_SETTLED_INVESTIGATION_STATUSES = {"已验收", "已撤回"}

_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _today() -> str:
    return date.today().isoformat()


def _next_id(module: str) -> int:
    return max((int(row.get("id", 0)) for row in store.rows(module)), default=0) + 1


def _as_int_list(values: Any) -> list[int]:
    """把 [1, "2", 2] 之类的输入整理成去重且保持顺序的整数列表。"""
    if values is None:
        return []
    if isinstance(values, (int, str)):
        values = [values]
    result: list[int] = []
    for value in values:
        try:
            item = int(value)
        except (TypeError, ValueError):
            continue
        if item not in result:
            result.append(item)
    return result


def _mapping_from(payload: dict[str, Any], *keys: str) -> dict[int, Any]:
    """从多种可能的中文/英文键名里取「按事故 id 映射」的参数。"""
    for key in keys:
        value = payload.get(key)
        if isinstance(value, dict):
            mapped: dict[int, Any] = {}
            for raw_key, raw_value in value.items():
                try:
                    mapped[int(raw_key)] = raw_value
                except (TypeError, ValueError):
                    continue
            return mapped
    return {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _batch_find(batch_id: int) -> dict[str, Any] | None:
    return store.find(BATCH_TABLE, int(batch_id))


def _items_of_batch(batch_id: int) -> list[dict[str, Any]]:
    return [
        item for item in store.rows(ITEM_TABLE)
        if int(item.get("batch_id", 0)) == int(batch_id)
        and item.get("status") != "已撤回"
    ]


def _investigation_of(accident_id: int) -> dict[str, Any] | None:
    """每起事故只维护一条当前排查记录，历史原因和已执行排查记录都挂在里面。"""
    for row in store.rows(INVESTIGATION_TABLE):
        if int(row.get("accident_id", 0)) == int(accident_id):
            return row
    return None


def _find_accident(accident_id: int) -> dict[str, Any] | None:
    return store.find("accident_log", int(accident_id))


def _hazard_of_batch(batch_id: int) -> dict[str, Any] | None:
    for row in store.rows("hazard_rectify"):
        if int(row.get("source_dispatch_batch_id", 0)) == int(batch_id):
            return row
    return None


def _verify_of_batch(batch_id: int) -> dict[str, Any] | None:
    for row in store.rows("rectify_verify"):
        if int(row.get("dispatch_batch_id", 0)) == int(batch_id):
            return row
    return None


def _write_back_to_accident(accident: dict[str, Any], investigation: dict[str, Any]) -> None:
    """把排查/接单结果回写到事故台账，事故列表与事故排查清单都能看到。"""
    accident["排查状态"] = investigation.get("status", "")
    accident["排查原因"] = investigation.get("当前原因", "")
    accident["整改责任人"] = investigation.get("整改责任人", "")
    accident["排查单号"] = investigation.get("分派单号", "")
    accident["排查批次"] = investigation.get("batch_id") or ""
    accident["当前待查项"] = _text((investigation.get("当前待查项") or {}).get("原因"), "")


def _accident_state(item: dict[str, Any], accident_id: int) -> dict[str, Any] | None:
    for state in _current_states(item):
        if int(state.get("accident_id", 0)) == int(accident_id):
            return state
    return None


def _iter_accident_states(batch_id: int) -> Iterable[tuple[dict[str, Any], dict[str, Any]]]:
    for item in _items_of_batch(batch_id):
        for state in _current_states(item):
            yield item, state


def _cause_covered(investigation: dict[str, Any], cause: str) -> bool:
    """判断这条原因是否已经下发并仍处在有效办理链上。"""
    normalized = _text(cause)
    if not normalized:
        return False
    if _text(investigation.get("当前原因")) != normalized:
        return False
    status = _text(investigation.get("status"))
    if status in ("待受理", "已受理", "已交接", "已执行", "已提请验收"):
        return True
    return any(
        _text(item.get("原因")) == normalized
        for item in investigation.get("已执行排查", [])
    )


def _has_item(investigation: dict[str, Any]) -> bool:
    """记录已经挂到具体排查事项上，才说明原因真的下发过。"""
    return bool(investigation.get("item_id"))


# ---------------------------------------------------------------------------
# 分派单状态汇总
# ---------------------------------------------------------------------------

def _current_states(item: dict[str, Any]) -> list[dict[str, Any]]:
    """事故在事项上的当前状态。更正后旧状态会被标为 superseded，只保留留档。"""
    return [
        state for state in item.get("accidents", [])
        if not state.get("superseded")
    ]


def _refresh_item(item: dict[str, Any]) -> None:
    states = _current_states(item)
    statuses = [str(state.get("status", "")) for state in states]
    item["事故数"] = len(states)
    item["未受理数"] = sum(1 for status in statuses if status == "待受理")
    item["已受理数"] = sum(1 for status in statuses if status in ("已受理", "已交接"))
    item["已执行数"] = sum(1 for status in statuses if status == "已执行")
    item["已提请验收数"] = sum(1 for status in statuses if status in ("已提请验收", "已验收"))
    item["accident_ids"] = [int(state.get("accident_id", 0)) for state in states]
    item["留档事故数"] = sum(1 for state in item.get("accidents", []) if state.get("superseded"))

    if not states:
        item["status"] = "已撤回"
    elif all(status == "待受理" for status in statuses):
        item["status"] = "待受理"
    elif all(status in ("已提请验收", "已验收") for status in statuses):
        item["status"] = "已验收" if all(status == "已验收" for status in statuses) else "已提请验收"
    elif all(status in ("已执行", "已提请验收", "已验收") for status in statuses):
        item["status"] = "已执行" if any(status == "已执行" for status in statuses) else "已提请验收"
    elif any(status == "待受理" for status in statuses):
        item["status"] = "部分受理"
    elif all(status in ("已受理", "已交接") for status in statuses):
        item["status"] = "已受理" if all(status == "已受理" for status in statuses) else "已交接"
    elif any(status in ("已执行", "已提请验收", "已验收") for status in statuses):
        item["status"] = "部分执行"
    else:
        item["status"] = "整改中"
    item["pending"] = item["status"] not in ("已验收", "已撤回")


def _refresh_batch(batch: dict[str, Any]) -> None:
    items = _items_of_batch(int(batch["id"]))
    investigations = [
        row for row in store.rows(INVESTIGATION_TABLE)
        if int(row.get("batch_id", 0)) == int(batch["id"])
    ]
    statuses = [str(item.get("status", "")) for item in items]
    pending_causes = [
        row for row in investigations if row.get("status") == "待核对"
    ]
    batch["item_count"] = len(items)
    batch["事故数"] = sum(len(_current_states(item)) for item in items)
    batch["待受理事故数"] = sum(int(item.get("未受理数", 0)) for item in items)
    batch["已执行事故数"] = sum(int(item.get("已执行数", 0)) for item in items)
    batch["待核对原因数"] = len(pending_causes)
    batch["pending_cause_accident_ids"] = [int(row["accident_id"]) for row in pending_causes]

    if not items:
        batch["status"] = "待核对" if pending_causes else "已下达"
    elif all(status in ("已提请验收", "已验收") for status in statuses):
        batch["status"] = "已验收" if all(status == "已验收" for status in statuses) else "已提请验收"
    elif all(status in ("已执行", "已提请验收", "已验收") for status in statuses):
        batch["status"] = "已执行"
    elif all(status == "待受理" for status in statuses):
        batch["status"] = "已下达"
    elif all(status == "已受理" for status in statuses):
        batch["status"] = "已受理"
    elif all(status in ("已受理", "已交接") for status in statuses):
        batch["status"] = "已交接"
    elif any(status in ("已执行", "已提请验收", "已验收") for status in statuses):
        batch["status"] = "部分执行"
    elif any(status in ("已受理", "已交接", "整改中") for status in statuses) or any(
        status == "部分受理" for status in statuses
    ):
        batch["status"] = "整改中"
    else:
        batch["status"] = "部分受理"
    batch["pending"] = batch["status"] not in ("已验收", "已撤回")
    batch["abnormal"] = any(status == "部分执行" for status in statuses)


# ---------------------------------------------------------------------------
# 下达 / 分派
# ---------------------------------------------------------------------------

def _resolve_cause(
    accident: dict[str, Any],
    payload: dict[str, Any],
    accident_id: int,
    cause_map: dict[int, Any],
    pending_ids: set[int],
) -> tuple[str, bool]:
    """返回（排查原因，是否仍待核对）。显式给出的原因视为已完成核对。"""
    explicit = _text(cause_map.get(accident_id), "")
    if explicit:
        return explicit, False
    if accident_id in pending_ids:
        return _text(accident.get("初步原因"), "待排查"), True
    if _text(accident.get("初步原因状态"), "") in ("待核对", "待核实"):
        return _text(accident.get("初步原因"), "待排查"), True
    batch_cause = _text(payload.get("排查原因") or payload.get("cause"), "")
    if batch_cause:
        return batch_cause, False
    return _text(accident.get("初步原因"), "待排查"), False


def _resolve_responsible(
    accident: dict[str, Any],
    payload: dict[str, Any],
    accident_id: int,
    team: str,
) -> str:
    responsible_map = _mapping_from(payload, "整改责任人", "责任明细", "responsibles")
    if accident_id in responsible_map:
        return _text(responsible_map[accident_id], team)
    single = payload.get("整改责任人")
    if isinstance(single, str) and single.strip():
        return single.strip()
    return _text(accident.get("整改责任人"), "") or _text(accident.get("负责人"), team) or team


def _create_item(batch: dict[str, Any], cause: str, team: str) -> dict[str, Any]:
    item_id = _next_id(ITEM_TABLE)
    item = {
        "id": item_id,
        "batch_id": int(batch["id"]),
        "分派单号": f"{batch['分派单号']}-{len(_items_of_batch(int(batch['id']))) + 1:02d}",
        "排查原因": cause,
        "整改班组": team,
        "status": "待受理",
        "pending": True,
        "abnormal": False,
        "accidents": [],
        "accident_ids": [],
        "下达时间": _now(),
        "备注说明": f"由分派单 {batch['分派单号']} 批量下达",
    }
    store.rows(ITEM_TABLE).append(item)
    return item


def _find_merge_item(batch: dict[str, Any], cause: str, team: str) -> dict[str, Any] | None:
    """同班组、同原因且尚未验收的事项继续合办，避免拆成重复派工。"""
    for item in _items_of_batch(int(batch["id"])):
        if item.get("status") in ("已验收", "已撤回"):
            continue
        if _text(item.get("排查原因")) == cause and _text(item.get("整改班组")) == team:
            return item
    return None


def _add_accident_state(
    batch: dict[str, Any],
    item: dict[str, Any],
    accident: dict[str, Any],
    investigation: dict[str, Any],
    cause: str,
    responsible: str,
) -> dict[str, Any]:
    state = {
        "accident_id": int(accident["id"]),
        "事故类型": accident.get("事故类型", ""),
        "原因": cause,
        "原原因": accident.get("初步原因", ""),
        "整改责任人": responsible,
        "原上报人": accident.get("上报人") or accident.get("负责人", ""),
        "status": "待受理",
        "pending": True,
        "受理时间": "",
        "交接时间": "",
        "执行时间": "",
        "排查结果": "",
    }
    item.setdefault("accidents", []).append(state)
    _refresh_item(item)
    return state


def _create_investigation(
    accident: dict[str, Any],
    batch: dict[str, Any],
    item: dict[str, Any] | None,
    cause: str,
    responsible: str,
    pending_cause: bool,
) -> dict[str, Any]:
    row = {
        "id": _next_id(INVESTIGATION_TABLE),
        "accident_id": int(accident["id"]),
        "事故类型": accident.get("事故类型", ""),
        "原上报人": accident.get("上报人") or accident.get("负责人", ""),
        "整改责任人": responsible,
        "当前原因": cause,
        "原因核对状态": "待核对" if pending_cause else "已核对",
        "status": "待核对" if pending_cause else "待受理",
        "pending": True,
        "abnormal": True,
        "batch_id": int(batch["id"]),
        "item_id": int(item["id"]) if item else None,
        "分派单号": item.get("分派单号", batch.get("分派单号", "")) if item else batch.get("分派单号", ""),
        "原因历史": [],
        "已执行排查": [],
        "当前待查项": (
            None if pending_cause
            else {"原因": cause, "整改责任人": responsible,
                  "item_id": int(item["id"]) if item else None,
                  "status": "待受理", "下发时间": _now()}
        ),
        "验收资格": False,
        "未受理": True,
        "最近更新": _now(),
    }
    store.rows(INVESTIGATION_TABLE).append(row)
    return row


def _dispatch_accident(
    batch: dict[str, Any],
    accident: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """把一起已确认事故分派进批次；返回逐起受理结果。"""
    accident_id = int(accident["id"])
    team = _text(payload.get("整改班组") or payload.get("team"), "整改班组")
    cause_map = _mapping_from(payload, "原因明细", "原因分配", "accident_causes", "causes")
    pending_ids = set(_as_int_list(payload.get("待核对事故") or payload.get("pending_cause_ids")))

    if accident.get("status") != "已确认":
        return {
            "accident_id": accident_id, "ok": False, "dispatched": False,
            "status": "未分派", "message": "事故尚未确认，不能进入批量分派",
            "reason": "accident_not_confirmed",
        }

    existing = _investigation_of(accident_id)
    if existing is not None and existing.get("status") in _SETTLED_INVESTIGATION_STATUSES:
        return {
            "accident_id": accident_id,
            "ok": True,
            "dispatched": False,
            "duplicate": True,
            "already_dispatched": True,
            "status": existing.get("status"),
            "item_id": existing.get("item_id"),
            "batch_id": existing.get("batch_id"),
            "cause": existing.get("当前原因"),
            "message": "该事故排查已验收/撤回，不再重复派工",
            "reason": "already_settled",
        }

    explicit_cause = _text(cause_map.get(accident_id), "") or _text(
        payload.get("排查原因") or payload.get("cause"), "")
    cause, pending_cause = _resolve_cause(accident, payload, accident_id, cause_map, pending_ids)
    if (
        existing is not None
        and _has_item(existing)
        and explicit_cause
        and _text(existing.get("当前原因")) != explicit_cause
    ):
        return {
            "accident_id": accident_id, "ok": False, "dispatched": False,
            "duplicate": True, "status": existing.get("status"),
            "item_id": existing.get("item_id"), "batch_id": existing.get("batch_id"),
            "cause": existing.get("当前原因"),
            "message": "该事故已有在办排查，原因变更请使用原因更正，不重复派工",
            "reason": "cause_change_requires_correction",
        }
    if existing is not None and existing.get("原因核对状态") == "已核对":
        # 原因已经核对过：重试不能再把它退回待核对，也不能凭请求体换掉原因。
        pending_cause = False
        cause = _text(existing.get("当前原因"), "") or cause
    responsible = _resolve_responsible(accident, payload, accident_id, team)

    if existing is not None:
        row = existing
        if existing.get("status") == "待核对":
            if pending_cause:
                _write_back_to_accident(accident, row)
                return {
                    "accident_id": accident_id, "ok": False, "dispatched": False,
                    "status": "待核对", "item_id": None, "batch_id": batch["id"],
                    "cause": cause, "整改责任人": responsible,
                    "message": "初步原因待与原上报人核对，已留在分派单中但暂不下发",
                    "reason": "cause_pending_verification",
                }
            # 重试时补带了核对后的原因：记录从待核对变为已核对，仍未下发。
            row.update({
                "当前原因": cause,
                "原因核对状态": "已核对",
                "整改责任人": responsible,
                "最近更新": _now(),
            })
        elif _has_item(row) and not _cause_covered(row, cause):
            # 已经进入整改的原因不能在批量下达里直接换掉，必须走原因更正。
            return {
                "accident_id": accident_id, "ok": False, "dispatched": False,
                "duplicate": True, "status": row.get("status"),
                "item_id": row.get("item_id"), "batch_id": row.get("batch_id"),
                "cause": row.get("当前原因"),
                "message": "该事故已有在办排查，原因变更请使用原因更正，不重复派工",
                "reason": "cause_change_requires_correction",
            }
    else:
        row = _create_investigation(accident, batch, None, cause, responsible, pending_cause)
        # 新建记录时原原因就是事故当时上报的原因，供合办/回查。
        row["原原因"] = _text(accident.get("初步原因"), "")

    if existing is not None and _has_item(existing) and _cause_covered(existing, cause):
        # 同一原因已经下发过（可能正在受理/执行）。重试只补办未下发原因，
        # 不会拿这条已有排查结果去替本次请求销账。
        return {
            "accident_id": accident_id,
            "ok": True,
            "dispatched": False,
            "duplicate": True,
            "already_dispatched": True,
            "status": existing.get("status"),
            "item_id": existing.get("item_id"),
            "batch_id": existing.get("batch_id"),
            "cause": existing.get("当前原因"),
            "message": "该事故原因已下发，重试只补办未下发原因，不重复派工",
            "reason": "already_dispatched",
        }

    if pending_cause:
        _write_back_to_accident(accident, row)
        return {
            "accident_id": accident_id, "ok": False, "dispatched": False,
            "status": "待核对", "item_id": None, "batch_id": batch["id"],
            "cause": cause, "整改责任人": responsible,
            "message": "初步原因待与原上报人核对，已留在分派单中但暂不下发",
            "reason": "cause_pending_verification",
        }

    item = _find_merge_item(batch, cause, team)
    merged = item is not None
    if item is None:
        item = _create_item(batch, cause, team)
    state = _add_accident_state(batch, item, accident, row, cause, responsible)

    row.update({
        "item_id": int(item["id"]),
        "分派单号": item["分派单号"],
        "当前原因": cause,
        "整改责任人": responsible,
        "原因核对状态": "已核对",
        "status": "待受理",
        "pending": True,
        "未受理": True,
        "验收资格": False,
        "当前待查项": {
            "原因": cause,
            "整改责任人": responsible,
            "item_id": int(item["id"]),
            "status": "待受理",
            "下发时间": _now(),
        },
        "最近更新": _now(),
    })
    _write_back_to_accident(accident, row)
    return {
        "accident_id": accident_id,
        "ok": True,
        "dispatched": True,
        "merged": merged,
        "status": "待受理",
        "item_id": int(item["id"]),
        "batch_id": int(batch["id"]),
        "分派单号": item["分派单号"],
        "cause": cause,
        "整改责任人": responsible,
        "message": "已合办到同一排查事项" if merged else "已下达排查",
    }


def _ensure_hazard(batch: dict[str, Any]) -> dict[str, Any] | None:
    """隐患整改落实事故成因分派单：每个批次生成一张隐患单。"""
    items = _items_of_batch(int(batch["id"]))
    if not items:
        return _hazard_of_batch(int(batch["id"]))
    hazard = _hazard_of_batch(int(batch["id"]))
    if hazard is not None:
        return hazard
    causes = "、".join(dict.fromkeys(_text(item.get("排查原因")) for item in items))
    first_accident_id = next(
        (int(state.get("accident_id", 0)) for item in items for state in item.get("accidents", [])),
        0,
    )
    first_accident = _find_accident(first_accident_id) if first_accident_id else None
    hazard = {
        "id": _next_id("hazard_rectify"),
        "status": "草稿",
        "pending": True,
        "abnormal": True,
        "隐患描述": f"事故成因分派单 {batch['分派单号']}：{causes}",
        "风险等级": "高风险",
        "整改措施": "按分派单落实事故成因排查，逐起接单、执行并提交验收",
        "整改期限": (date.today() + timedelta(days=3)).isoformat(),
        "登记编号": f"HAZA-{batch['分派单号']}",
        "mine_id": (first_accident or {}).get("mine_id", ""),
        "负责人": batch.get("整改班组", "整改班组"),
        "生效版本": "v1.0",
        "备注说明": f"由事故成因分派单 {batch['分派单号']} 自动生成",
        "source_dispatch_batch_id": int(batch["id"]),
    }
    store.rows("hazard_rectify").append(hazard)
    batch["hazard_id"] = hazard["id"]
    batch["隐患单号"] = hazard["登记编号"]
    return hazard


def _sync_hazard(batch: dict[str, Any]) -> None:
    hazard = _hazard_of_batch(int(batch["id"]))
    if hazard is None:
        return
    items = _items_of_batch(int(batch["id"]))
    states = [state for item in items for state in _current_states(item)]
    finished = bool(states) and all(
        str(state.get("status")) in ("已执行", "已提请验收", "已验收") for state in states
    )
    if finished:
        hazard["status"] = "已确认"
        hazard["pending"] = False
    elif any(str(state.get("status")) in ("已受理", "已交接", "已执行") for state in states):
        hazard["status"] = "待确认"
        hazard["pending"] = True


# ---------------------------------------------------------------------------
# 公开操作：批量下达 / 重试
# ---------------------------------------------------------------------------

def _batch_summary(batch: dict[str, Any]) -> dict[str, Any]:
    _refresh_batch(batch)
    return {
        **batch,
        "items": _items_of_batch(int(batch["id"])),
    }


def _find_reusable_batch(accident_ids: list[int], batch_key: str) -> dict[str, Any] | None:
    if batch_key:
        for batch in store.rows(BATCH_TABLE):
            if _text(batch.get("批次键")) == batch_key and batch.get("status") != "已撤回":
                return batch
    related: set[int] = set()
    for accident_id in accident_ids:
        row = _investigation_of(accident_id)
        if row and row.get("status") in _ACTIVE_INVESTIGATION_STATUSES and row.get("batch_id"):
            related.add(int(row["batch_id"]))
    if len(related) == 1:
        candidate = _batch_find(next(iter(related)))
        if candidate is not None and candidate.get("status") != "已撤回":
            return candidate
    return None


def _batch_payload(batch: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """重试/补办时沿用首批确定的原因，避免同一事故被换成另一条原因重复派工。"""
    merged = {**payload, "整改班组": batch.get("整改班组", "")}
    snapshot = batch.get("原因快照") or {}
    incoming = _mapping_from(payload, "原因明细", "原因分配", "accident_causes", "causes")
    causes = {str(key): value for key, value in snapshot.items()}
    causes.update({str(key): value for key, value in incoming.items()})
    if causes:
        merged["原因明细"] = causes
    snapshot_pending = batch.get("待核对快照") or []
    if snapshot_pending:
        merged.setdefault("待核对事故", snapshot_pending)
    return merged


def create_batch(payload: dict[str, Any]) -> dict[str, Any]:
    """多选已确认事故批量下达排查，并返回逐起受理结果。

    兼容 `accident_ids` / `事故id列表` 两种入参；`批次键`（或 `batch_key`）
    相同的请求视为同一批的并发重试，只补办还没下发的原因。
    """
    with _LOCK:
        accident_ids = _as_int_list(
            payload.get("accident_ids")
            or payload.get("事故id列表")
            or payload.get("accidents")
        )
        if not accident_ids:
            return {"ok": False, "message": "请至少选择一起事故再下达排查", "results": []}

        batch_key = _text(payload.get("批次键") or payload.get("batch_key"), "")
        batch = _find_reusable_batch(accident_ids, batch_key)
        retried = batch is not None
        if batch is None:
            # 先校验是否至少有一笔已确认事故，避免落下一张空分派单。
            confirmed = [
                accident for accident in (_find_accident(i) for i in accident_ids)
                if accident is not None and accident.get("status") == "已确认"
            ]
            if not confirmed:
                return {
                    "ok": False,
                    "message": "所选事故均未确认，只有已确认事故可以批量下达排查",
                    "results": [
                        {"accident_id": i, "ok": False, "dispatched": False,
                         "message": "事故不存在或尚未确认", "reason": "accident_not_confirmed"}
                        for i in accident_ids
                    ],
                }
            batch_id = _next_id(BATCH_TABLE)
            batch = {
                "id": batch_id,
                "status": "已下达",
                "pending": True,
                "abnormal": False,
                "分派单号": f"DISP-{batch_id:04d}",
                "批次键": batch_key,
                "整改班组": _text(payload.get("整改班组") or payload.get("team"), "整改班组"),
                "创建人": _text(payload.get("创建人"), "安监员"),
                "创建时间": _now(),
                "备注说明": _text(payload.get("备注说明") or payload.get("remark"), ""),
                "accident_ids": list(accident_ids),
                "item_count": 0,
                "事故数": 0,
                # 首批确定的原因与待核对范围随单留档，重试按它补办。
                "原因快照": {
                    str(key): value
                    for key, value in _mapping_from(
                        payload, "原因明细", "原因分配", "accident_causes", "causes").items()
                },
                "待核对快照": _as_int_list(
                    payload.get("待核对事故") or payload.get("pending_cause_ids")),
            }
            if _text(payload.get("排查原因") or payload.get("cause"), ""):
                batch["原因快照"].update({str(i): payload.get("排查原因") or payload.get("cause")
                                       for i in accident_ids})
            store.rows(BATCH_TABLE).append(batch)

        dispatch_payload = _batch_payload(batch, payload)
        results: list[dict[str, Any]] = []
        for accident_id in accident_ids:
            accident = _find_accident(accident_id)
            if accident is None:
                results.append({
                    "accident_id": accident_id, "ok": False, "dispatched": False,
                    "status": "未分派", "message": "事故记录不存在", "reason": "accident_not_found",
                })
                continue
            results.append(_dispatch_accident(batch, accident, dispatch_payload))

        _refresh_batch(batch)
        _ensure_hazard(batch)
        _sync_hazard(batch)
        dispatched = [r for r in results if r.get("dispatched")]
        pending = [r for r in results if r.get("reason") == "cause_pending_verification"]
        duplicates = [r for r in results if r.get("duplicate")]
        rejected = [r for r in results if not r.get("ok") and r.get("reason") not in ("cause_pending_verification",)]
        if dispatched:
            message = f"分派单 {batch['分派单号']} 已下达 {len(dispatched)} 起事故"
        elif pending:
            message = f"分派单 {batch['分派单号']} 已登记，{len(pending)} 起事故原因待核对，暂未下发"
        elif duplicates:
            message = "该批事故原因均已下发，本次无需补办"
        else:
            message = "没有可下达的事故"
        if retried:
            message = "同一批重试：" + message + f"（补办 {len(dispatched)} 起）"
        return {
            "ok": bool(dispatched or pending or duplicates),
            "message": message,
            "retried": retried,
            "batch": _batch_summary(batch),
            "results": results,
            "受理结果": results,
            "dispatched_accident_ids": [r["accident_id"] for r in dispatched],
            "pending_cause_accident_ids": [r["accident_id"] for r in pending],
            "rejected": rejected,
            "created_items": len({r.get("item_id") for r in dispatched if r.get("item_id")}),
        }


def retry_batch(batch_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """同一批并发重试：只补办未下发的事故原因。"""
    with _LOCK:
        batch = _batch_find(batch_id)
        if batch is None:
            return {"ok": False, "message": f"分派单 {batch_id} 不存在", "results": []}
        payload = dict(payload or {})
        accident_ids = _as_int_list(payload.get("accident_ids")) or list(batch.get("accident_ids", []))
        dispatch_payload = _batch_payload(batch, payload)
        results = []
        for accident_id in accident_ids:
            accident = _find_accident(accident_id)
            if accident is None:
                results.append({"accident_id": accident_id, "ok": False, "dispatched": False,
                                "message": "事故记录不存在", "reason": "accident_not_found"})
                continue
            results.append(_dispatch_accident(batch, accident, dispatch_payload))
        _refresh_batch(batch)
        _ensure_hazard(batch)
        _sync_hazard(batch)
        supplemented = [r for r in results if r.get("dispatched")]
        return {
            "ok": True,
            "message": f"重试完成，补办 {len(supplemented)} 起未下发原因，已有排查结果不受影响",
            "batch": _batch_summary(batch),
            "results": results,
            "受理结果": results,
            "supplemented": supplemented,
        }


# ---------------------------------------------------------------------------
# 受理 / 交接 / 执行
# ---------------------------------------------------------------------------

def _apply_accident_action(
    item: dict[str, Any],
    accident_id: int,
    action: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    state = _accident_state(item, accident_id)
    if state is None:
        return {"accident_id": accident_id, "ok": False, "message": "该事故不在当前排查事项中"}
    investigation = _investigation_of(accident_id)
    accident = _find_accident(accident_id)
    status = str(state.get("status"))
    now = _now()

    if action == "accept":
        if status in ("已受理", "已交接", "已执行", "已提请验收", "已验收"):
            message = "该事故已受理，无需重复接单"
        elif status != "待受理":
            return {"accident_id": accident_id, "ok": False, "status": status,
                    "message": f"当前状态 {status} 不能接单"}
        else:
            state.update({"status": "已受理", "pending": True, "受理时间": now})
            message = "已接单受理"
    elif action == "handover":
        if status in ("已交接", "已执行", "已提请验收", "已验收"):
            message = "该事故已进入当班交接"
        elif status not in ("待受理", "已受理"):
            return {"accident_id": accident_id, "ok": False, "status": status,
                    "message": f"当前状态 {status} 不能进行当班交接"}
        else:
            if not state.get("受理时间"):
                state["受理时间"] = now
            state.update({"status": "已交接", "pending": True, "交接时间": now})
            message = "已进入当班交接"
    elif action == "execute":
        if status in ("已执行", "已提请验收", "已验收"):
            message = "该事故排查已执行"
        elif status == "待受理":
            return {"accident_id": accident_id, "ok": False, "status": status,
                    "message": "事故排查尚未受理，不能直接执行"}
        elif status not in ("已受理", "已交接"):
            return {"accident_id": accident_id, "ok": False, "status": status,
                    "message": f"当前状态 {status} 不能执行排查"}
        else:
            result_text = _text(payload.get("排查结果") or payload.get("result"), "已完成排查")
            state.update({
                "status": "已执行", "pending": True, "执行时间": now,
                "排查结果": result_text,
            })
            message = "排查已执行，可提请验收"
    else:
        return {"accident_id": accident_id, "ok": False, "message": f"未知动作 {action}"}

    if investigation is not None:
        investigation["status"] = state["status"]
        investigation["pending"] = True
        investigation["未受理"] = state["status"] == "待受理"
        investigation["验收资格"] = state["status"] == "已执行"
        investigation["最近更新"] = now
        if action == "accept":
            investigation["最近受理时间"] = now
        if action == "handover":
            investigation["最近交接时间"] = now
        if action == "execute":
            executed = investigation.setdefault("已执行排查", [])
            executed.append({
                "原因": state.get("原因") or investigation.get("当前原因"),
                "整改责任人": state.get("整改责任人") or investigation.get("整改责任人"),
                "排查结果": state.get("排查结果", ""),
                "执行时间": now,
                "item_id": item["id"],
                "batch_id": item["batch_id"],
                "分派单号": item.get("分派单号", ""),
            })
            investigation["当前待查项"] = None
            _write_back_to_accident(accident, investigation) if accident else None
        elif accident is not None:
            _write_back_to_accident(accident, investigation)

    _refresh_item(item)
    return {
        "accident_id": accident_id, "ok": True, "status": state["status"],
        "action": action, "message": message, "整改责任人": state.get("整改责任人"),
        "item_id": item["id"], "batch_id": item["batch_id"],
    }


def item_action(item_id: int, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """对分派事项执行接单/交接/执行，逐起返回受理结果。"""
    with _LOCK:
        item = store.find(ITEM_TABLE, int(item_id))
        if item is None:
            return {"ok": False, "message": f"排查事项 {item_id} 不存在", "results": []}
        payload = dict(payload or {})
        results = [
            _apply_accident_action(item, int(state["accident_id"]), action, payload)
            for state in list(_current_states(item))
        ]
        batch = _batch_find(int(item["batch_id"]))
        if batch is not None:
            _refresh_batch(batch)
            _sync_hazard(batch)
        ok = any(row.get("ok") for row in results)
        label = {"accept": "接单", "handover": "当班交接", "execute": "执行排查"}.get(action, action)
        return {
            "ok": ok,
            "message": f"事项 {item.get('分派单号')} 已处理{label}：{sum(1 for r in results if r.get('ok'))}/{len(results)} 起",
            "item": item,
            "batch": _batch_summary(batch) if batch is not None else None,
            "results": results,
            "受理结果": results,
        }


def accident_action(item_id: int, accident_id: int, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """逐起核对/办理：班组可以一次只接一起，另一批仍在待受理窗口。"""
    with _LOCK:
        item = store.find(ITEM_TABLE, int(item_id))
        if item is None:
            return {"ok": False, "message": f"排查事项 {item_id} 不存在"}
        result = _apply_accident_action(item, int(accident_id), action, dict(payload or {}))
        batch = _batch_find(int(item["batch_id"]))
        if batch is not None:
            _refresh_batch(batch)
            _sync_hazard(batch)
        return {
            **result,
            "item": item,
            "batch": _batch_summary(batch) if batch is not None else None,
        }


# ---------------------------------------------------------------------------
# 原因更正
# ---------------------------------------------------------------------------

def correct_cause(accident_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    """更正事故原因：整改前原地更新，整改后保留前后责任并生成当前待查项。"""
    with _LOCK:
        accident = _find_accident(accident_id)
        if accident is None:
            return {"ok": False, "message": f"事故记录 {accident_id} 不存在"}
        investigation = _investigation_of(accident_id)
        if investigation is None:
            return {"ok": False, "message": "该事故尚未进入事故排查清单，请先批量下达排查"}

        new_cause = _text(
            payload.get("更正原因")
            or payload.get("new_cause")
            or payload.get("排查原因")
            or payload.get("cause"),
            "",
        )
        if not new_cause:
            return {"ok": False, "message": "请填写更正后的排查原因"}
        new_responsible = _text(
            payload.get("整改责任人") or payload.get("new_responsible"),
            investigation.get("整改责任人", ""),
        )
        checker = _text(payload.get("核对人"), "")
        note = _text(payload.get("说明") or payload.get("remark"), "")
        old_cause = _text(investigation.get("当前原因"), "")
        old_responsible = _text(investigation.get("整改责任人"), "")
        old_status = _text(investigation.get("status"), "")
        batch = _batch_find(int(investigation.get("batch_id") or 0))

        if old_status in _SETTLED_INVESTIGATION_STATUSES:
            return {
                "ok": False,
                "message": "该事故排查已验收/撤回，不能直接更正原因",
                "status": old_status,
                "mode": "rejected_settled",
            }

        if old_status == "待核对":
            # 原因核对完成：补办进原批次，属于原地更新。
            investigation.update({
                "当前原因": new_cause,
                "整改责任人": new_responsible,
                "原因核对状态": "已核对",
                "最近更新": _now(),
            })
            accident["初步原因状态"] = "已核对"
            if batch is not None:
                _refresh_batch(batch)
            accident["初步原因"] = new_cause
            _write_back_to_accident(accident, investigation)
            return {
                "ok": True,
                "mode": "verified_pending_dispatch",
                "message": "原因已核对，可重试该批次补办下发",
                "previous": {"原因": old_cause, "整改责任人": old_responsible, "status": old_status},
                "current": {"原因": new_cause, "整改责任人": new_responsible, "status": "待核对"},
                "investigation": investigation,
                "batch": _batch_summary(batch) if batch is not None else None,
            }

        if old_status == "待受理":
            # 尚未接单，允许在原事项内直接更正原因和责任人。
            item = store.find(ITEM_TABLE, int(investigation.get("item_id") or 0))
            if item is not None:
                state = _accident_state(item, accident_id)
                if state is not None:
                    state["原因"] = new_cause
                    state["整改责任人"] = new_responsible
                    _refresh_item(item)
            investigation.update({
                "当前原因": new_cause,
                "整改责任人": new_responsible,
                "原因核对状态": "已核对",
                "最近更新": _now(),
                "当前待查项": {
                    **(investigation.get("当前待查项") or {}),
                    "原因": new_cause,
                    "整改责任人": new_responsible,
                },
            })
            history = investigation.setdefault("原因历史", [])
            history.append({
                "阶段": "待受理",
                "更正前原因": old_cause,
                "更正后原因": new_cause,
                "原责任人": old_responsible,
                "新责任人": new_responsible,
                "核对人": checker,
                "说明": note,
                "更正时间": _now(),
                "保留前后责任": False,
            })
            accident["初步原因"] = new_cause
            _write_back_to_accident(accident, investigation)
            if batch is not None:
                _refresh_batch(batch)
            return {
                "ok": True,
                "mode": "updated_pending_acceptance",
                "message": "原因已在待受理事项内更正，尚未接单，无需另开排查",
                "previous": {"原因": old_cause, "整改责任人": old_responsible, "status": old_status},
                "current": {"原因": new_cause, "整改责任人": new_responsible, "status": "待受理"},
                "investigation": investigation,
                "batch": _batch_summary(batch) if batch is not None else None,
            }

        # 已受理/已交接/已执行：旧排查已进入整改，必须保留前后责任。
        old_item = store.find(ITEM_TABLE, int(investigation.get("item_id") or 0))
        old_state = _accident_state(old_item, accident_id) if old_item is not None else None
        # 旧排查已经进入整改：原事项上的状态留档，不再作为当前待查项。
        if old_state is not None:
            old_state["superseded"] = True
            old_state["留档原因"] = "原因更正，原排查保留前后责任"
            old_state["更正时间"] = _now()
        if old_state is not None and old_status == "已执行":
            investigation.setdefault("已执行排查", []).append({
                "原因": old_cause,
                "整改责任人": old_responsible,
                "排查结果": old_state.get("排查结果", "已完成排查"),
                "执行时间": old_state.get("执行时间") or _now(),
                "item_id": old_item["id"],
                "batch_id": old_item["batch_id"],
                "分派单号": old_item.get("分派单号", ""),
                "保留原因": True,
            })

        history = investigation.setdefault("原因历史", [])
        history.append({
            "阶段": old_status,
            "更正前原因": old_cause,
            "更正后原因": new_cause,
            "原责任人": old_responsible,
            "新责任人": new_responsible,
            "核对人": checker,
            "说明": note,
            "更正时间": _now(),
            "保留前后责任": True,
            "原分派单号": investigation.get("分派单号", ""),
        })

        if batch is None:
            return {"ok": False, "message": "该事故关联的分派单不存在，无法补办更正后的排查"}

        # 已执行的排查留档；更正后的原因作为新的当前待查项重新下发。
        team = batch.get("整改班组") or "整改班组"
        responsible = new_responsible or old_responsible or team
        item = _find_merge_item(batch, new_cause, team)
        if item is None:
            item = _create_item(batch, new_cause, team)
        _add_accident_state(batch, item, accident, investigation, new_cause, responsible)
        investigation.update({
            "当前原因": new_cause,
            "整改责任人": responsible,
            "原因核对状态": "已核对",
            "status": "待受理",
            "pending": True,
            "未受理": True,
            "验收资格": False,
            "item_id": int(item["id"]),
            "分派单号": item["分派单号"],
            "当前待查项": {
                "原因": new_cause,
                "整改责任人": responsible,
                "item_id": int(item["id"]),
                "status": "待受理",
                "下发时间": _now(),
                "由更正生成": True,
            },
            "最近更新": _now(),
        })
        accident["初步原因"] = new_cause
        _write_back_to_accident(accident, investigation)
        _refresh_item(item)
        _refresh_batch(batch)
        _ensure_hazard(batch)
        _sync_hazard(batch)
        return {
            "ok": True,
            "mode": "corrected_preserved",
            "message": "原因已更正：原排查与前后责任保留在案，新原因已作为当前待查项重新下发",
            "previous": {
                "原因": old_cause, "整改责任人": old_responsible, "status": old_status,
                "item_id": old_item["id"] if old_item else None,
                "分派单号": old_item.get("分派单号") if old_item else "",
                "已执行": old_status == "已执行",
            },
            "current": {
                "原因": new_cause, "整改责任人": responsible, "status": "待受理",
                "item_id": int(item["id"]), "分派单号": item["分派单号"],
            },
            "history": history,
            "investigation": investigation,
            "batch": _batch_summary(batch),
        }


# ---------------------------------------------------------------------------
# 验收
# ---------------------------------------------------------------------------

def request_verification(batch_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """办完时按真实下达范围提请验收。

    只把「已下达且已执行」的事故放进验收范围；未受理、待核对或只受理未执行的
    事故会进入 not_ready，不能借用别的排查结果销账。
    """
    with _LOCK:
        payload = dict(payload or {})
        batch = _batch_find(batch_id)
        if batch is None:
            return {"ok": False, "message": f"分派单 {batch_id} 不存在"}
        items = _items_of_batch(batch_id)
        dispatched_ids: list[int] = []
        scope: list[dict[str, Any]] = []
        eligible: list[dict[str, Any]] = []
        not_ready: list[dict[str, Any]] = []
        for item in items:
            for state in _current_states(item):
                accident_id = int(state.get("accident_id", 0))
                dispatched_ids.append(accident_id)
                status = str(state.get("status", ""))
                row = {
                    "accident_id": accident_id,
                    "item_id": item["id"],
                    "分派单号": item.get("分派单号", ""),
                    "原因": state.get("原因", ""),
                    "整改责任人": state.get("整改责任人", ""),
                    "status": status,
                }
                if status == "已执行":
                    eligible.append(row)
                    scope.append(row)
                elif status in ("已提请验收", "已验收"):
                    scope.append(row)
                else:
                    not_ready.append({
                        **row,
                        "message": (
                            "尚未受理，不能计入验收范围"
                            if status == "待受理"
                            else f"当前状态 {status}，尚未办结"
                        ),
                    })
        pending_causes = [
            {
                "accident_id": int(row["accident_id"]),
                "status": "待核对",
                "message": "初步原因尚未与原上报人核对，未下发",
            }
            for row in store.rows(INVESTIGATION_TABLE)
            if int(row.get("batch_id", 0)) == int(batch_id) and row.get("status") == "待核对"
        ]

        if not dispatched_ids:
            return {
                "ok": False,
                "message": "该分派单还没有真实下达的排查，不能提请验收",
                "batch": _batch_summary(batch),
                "scope": [], "not_ready": pending_causes,
                "dispatched_scope": [], "scope_complete": False,
            }
        if not scope:
            return {
                "ok": False,
                "message": "尚无可验收的已执行排查，不能替未受理的事故销账",
                "batch": _batch_summary(batch),
                "scope": [], "not_ready": not_ready + pending_causes,
                "dispatched_scope": dispatched_ids, "scope_complete": False,
            }

        now = _now()
        verification = _verify_of_batch(batch_id)
        if verification is None:
            verification = {
                "id": _next_id("rectify_verify"),
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "对应隐患": _text((_hazard_of_batch(batch_id) or {}).get("登记编号"), ""),
                "验收日期": _today(),
                "验收结论": "待验收",
                "复查意见": "",
                "登记编号": f"RECT-D{batch_id}",
                "hazard_id": (_hazard_of_batch(batch_id) or {}).get("id"),
                "负责人": _text(payload.get("负责人"), "安监员"),
                "生效版本": "v1.0",
                "备注说明": f"由事故成因分派单 {batch['分派单号']} 按实际下达范围提请验收",
                "dispatch_batch_id": int(batch_id),
                "dispatch_order_no": batch.get("分派单号", ""),
                "verification_scope": [],
                "not_ready_scope": [],
            }
            store.rows("rectify_verify").append(verification)
        existing_keys = {
            (int(row.get("item_id", 0)), int(row.get("accident_id", 0)))
            for row in verification.get("verification_scope", [])
        }
        for row in scope:
            key = (int(row["item_id"]), int(row["accident_id"]))
            if key not in existing_keys:
                verification.setdefault("verification_scope", []).append({**row, "加入时间": now})
        verification["not_ready_scope"] = not_ready + pending_causes
        verification["真实下达范围"] = sorted(set(dispatched_ids))
        verification["验收范围"] = sorted({
            int(row["accident_id"]) for row in verification.get("verification_scope", [])
        })
        verification["scope_complete"] = not not_ready and not pending_causes
        verification["最近更新"] = now
        verification["status"] = "待确认"
        verification["pending"] = True

        for row in eligible:
            item = store.find(ITEM_TABLE, int(row["item_id"]))
            state = _accident_state(item, int(row["accident_id"])) if item else None
            if state is not None:
                state["status"] = "已提请验收"
                state["pending"] = True
                state["验收申请时间"] = now
            investigation = _investigation_of(int(row["accident_id"]))
            if investigation is not None:
                investigation["status"] = "已提请验收"
                investigation["验收资格"] = True
                investigation["最近更新"] = now
                accident = _find_accident(int(row["accident_id"]))
                if accident is not None:
                    _write_back_to_accident(accident, investigation)
            if item is not None:
                _refresh_item(item)
        _refresh_batch(batch)
        _sync_hazard(batch)

        return {
            "ok": True,
            "message": (
                f"已按真实下达范围提请验收：{len(scope)} 起；"
                f"{len(not_ready) + len(pending_causes)} 起未办结不纳入"
            ),
            "batch": _batch_summary(batch),
            "verification": verification,
            "验收记录": verification,
            "scope": scope,
            "not_ready": not_ready + pending_causes,
            "未纳入范围": not_ready + pending_causes,
            "dispatched_scope": sorted(set(dispatched_ids)),
            "真实下达范围": sorted(set(dispatched_ids)),
            "scope_complete": verification["scope_complete"],
        }


def confirm_verification(batch_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """验收确认：把本次已提请验收的事故结案。"""
    with _LOCK:
        payload = dict(payload or {})
        batch = _batch_find(batch_id)
        if batch is None:
            return {"ok": False, "message": f"分派单 {batch_id} 不存在"}
        verification = _verify_of_batch(batch_id)
        if verification is None:
            return {"ok": False, "message": "该分派单尚未提请验收"}
        now = _now()
        for item in _items_of_batch(batch_id):
            for state in _current_states(item):
                if state.get("status") == "已提请验收":
                    state.update({"status": "已验收", "pending": False, "验收时间": now})
                    investigation = _investigation_of(int(state["accident_id"]))
                    if investigation is not None:
                        investigation.update({
                            "status": "已验收", "pending": False,
                            "验收资格": True, "最近更新": now,
                        })
                        accident = _find_accident(int(state["accident_id"]))
                        if accident is not None:
                            _write_back_to_accident(accident, investigation)
            _refresh_item(item)
        verification.update({
            "status": "已确认", "pending": False,
            "验收结论": _text(payload.get("验收结论"), "整改合格"),
            "复查意见": _text(payload.get("复查意见"), "按真实下达范围逐起核对完成"),
            "最近更新": now,
        })
        _refresh_batch(batch)
        hazard = _hazard_of_batch(batch_id)
        if hazard is not None and batch.get("status") == "已验收":
            hazard.update({"status": "已确认", "pending": False})
        return {
            "ok": True,
            "message": "验收已确认",
            "batch": _batch_summary(batch),
            "verification": verification,
        }


# ---------------------------------------------------------------------------
# 查询：分派单、受理结果、排查清单、责任范围
# ---------------------------------------------------------------------------

def list_batches(*, status: str | None = None, page: int = 1, size: int = 20) -> tuple[list[dict[str, Any]], int]:
    rows = list(store.rows(BATCH_TABLE))
    if status:
        rows = [row for row in rows if row.get("status") == status]
    rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
    total = len(rows)
    start = (page - 1) * size
    return [_batch_summary(row) for row in rows[start:start + size]], total


def batch_detail(batch_id: int) -> dict[str, Any] | None:
    batch = _batch_find(batch_id)
    if batch is None:
        return None
    detail = _batch_summary(batch)
    detail["hazard"] = _hazard_of_batch(batch_id)
    detail["verification"] = _verify_of_batch(batch_id)
    return detail


def batch_results(batch_id: int) -> dict[str, Any]:
    """逐条查看受理结果：已交接、待受理、未接到分别标出。"""
    batch = _batch_find(batch_id)
    if batch is None:
        return {"ok": False, "message": f"分派单 {batch_id} 不存在", "results": []}
    results: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in _items_of_batch(batch_id):
        for state in _current_states(item):
            accident_id = int(state.get("accident_id", 0))
            seen.add(accident_id)
            status = str(state.get("status", ""))
            investigation = _investigation_of(accident_id)
            results.append({
                "accident_id": accident_id,
                "事故类型": state.get("事故类型", ""),
                "item_id": int(item["id"]),
                "分派单号": item.get("分派单号", ""),
                "原因": state.get("原因", ""),
                "整改责任人": state.get("整改责任人", ""),
                "status": status,
                "已下达": True,
                "已受理": status in ("已受理", "已交接", "已执行", "已提请验收", "已验收"),
                "已交接": status in ("已交接", "已执行", "已提请验收", "已验收"),
                "已执行": status in ("已执行", "已提请验收", "已验收"),
                "验收资格": status == "已执行",
                "已提请验收": status in ("已提请验收", "已验收"),
                "未受理": status == "待受理",
                "未接到": status == "待受理",
                "当前待查项": (investigation or {}).get("当前待查项"),
                "message": {
                    "待受理": "还没接到这起排查",
                    "已受理": "已接单，待当班交接",
                    "已交接": "已进入当班交接",
                    "已执行": "排查已执行，可提请验收",
                    "已提请验收": "已提请验收，待确认",
                    "已验收": "验收已完成",
                }.get(status, status),
            })
    for row in store.rows(INVESTIGATION_TABLE):
        if int(row.get("batch_id", 0)) != int(batch_id) or int(row.get("accident_id", 0)) in seen:
            continue
        if row.get("status") != "待核对":
            continue
        results.append({
            "accident_id": int(row["accident_id"]),
            "事故类型": row.get("事故类型", ""),
            "item_id": None,
            "分派单号": row.get("分派单号", ""),
            "原因": row.get("当前原因", ""),
            "整改责任人": row.get("整改责任人", ""),
            "status": "待核对",
            "已下达": False,
            "已受理": False,
            "已交接": False,
            "已执行": False,
            "验收资格": False,
            "已提请验收": False,
            "未受理": True,
            "未接到": True,
            "当前待查项": None,
            "message": "初步原因待与原上报人核对，尚未下发",
        })
    results.sort(key=lambda row: int(row["accident_id"]))
    return {
        "ok": True,
        "batch": _batch_summary(batch),
        "results": results,
        "受理结果": results,
        "未接到": [row for row in results if row["未接到"]],
        "待受理": [row for row in results if row["status"] == "待受理"],
        "待核对": [row for row in results if row["status"] == "待核对"],
        "可提请验收": [row for row in results if row["验收资格"]],
        "summary": {
            "total": len(results),
            "未接到": sum(1 for row in results if row["未接到"]),
            "已交接": sum(1 for row in results if row["已交接"]),
            "已执行": sum(1 for row in results if row["已执行"]),
            "待核对": sum(1 for row in results if row["status"] == "待核对"),
        },
    }


def investigation_list(
    *,
    status: str | None = None,
    accident_id: int | None = None,
    batch_id: int | None = None,
    page: int = 1,
    size: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    rows = list(store.rows(INVESTIGATION_TABLE))
    if status:
        rows = [row for row in rows if row.get("status") == status]
    if accident_id:
        rows = [row for row in rows if int(row.get("accident_id", 0)) == int(accident_id)]
    if batch_id:
        rows = [row for row in rows if int(row.get("batch_id", 0)) == int(batch_id)]
    rows.sort(key=lambda row: int(row.get("accident_id", 0)))
    total = len(rows)
    start = (page - 1) * size
    items = []
    for row in rows[start:start + size]:
        accident = _find_accident(int(row.get("accident_id", 0))) or {}
        items.append({
            **row,
            "事故": {
                "事故类型": accident.get("事故类型", ""),
                "发生时间": accident.get("发生时间", ""),
                "初步原因": accident.get("初步原因", ""),
                "伤亡人数": accident.get("伤亡人数", ""),
                "事故状态": accident.get("status", ""),
            },
            "当前待查项": row.get("当前待查项"),
            "已执行排查": row.get("已执行排查", []),
            "原因历史": row.get("原因历史", []),
            "验收资格": row.get("status") == "已执行",
            "未受理": row.get("status") == "待受理",
            "待核对": row.get("status") == "待核对",
        })
    return items, total


def responsibility_scope(accident_id: int) -> dict[str, Any]:
    """回查每起事故的负责范围（跨分派事项、含更正前后责任人）。"""
    accident = _find_accident(accident_id)
    if accident is None:
        return {"ok": False, "message": f"事故记录 {accident_id} 不存在"}
    investigation = _investigation_of(accident_id)
    scope: list[dict[str, Any]] = []
    for item in store.rows(ITEM_TABLE):
        states = [
            state for state in item.get("accidents", [])
            if int(state.get("accident_id", 0)) == int(accident_id)
        ]
        for state in states:
            batch = _batch_find(int(item.get("batch_id", 0))) or {}
            scope.append({
                "batch_id": item.get("batch_id"),
                "分派批次": batch.get("分派单号", ""),
                "item_id": item.get("id"),
                "分派单号": item.get("分派单号", ""),
                "排查原因": state.get("原因", ""),
                "整改责任人": state.get("整改责任人", ""),
                "整改班组": item.get("整改班组", ""),
                "status": state.get("status", ""),
                "已留档": bool(state.get("superseded")),
                "受理时间": state.get("受理时间", ""),
                "交接时间": state.get("交接时间", ""),
                "执行时间": state.get("执行时间", ""),
                "排查结果": state.get("排查结果", ""),
                "当前": (
                    not state.get("superseded")
                    and bool(investigation and investigation.get("item_id") == item.get("id"))
                ),
            })
    scope.sort(key=lambda row: (int(row.get("batch_id") or 0), int(row.get("item_id") or 0)))
    return {
        "ok": True,
        "accident_id": int(accident_id),
        "事故类型": accident.get("事故类型", ""),
        "事故状态": accident.get("status", ""),
        "原上报人": accident.get("上报人") or accident.get("负责人", ""),
        "原初步原因": accident.get("初步原因", ""),
        "当前原因": (investigation or {}).get("当前原因", accident.get("初步原因", "")),
        "当前整改责任人": (investigation or {}).get("整改责任人", ""),
        "当前状态": (investigation or {}).get("status", "未分派"),
        "分派单号": (investigation or {}).get("分派单号", ""),
        "负责范围": scope,
        "当前待查项": (investigation or {}).get("当前待查项"),
        "已执行排查": (investigation or {}).get("已执行排查", []),
        "原因历史": (investigation or {}).get("原因历史", []),
        "验收资格": (investigation or {}).get("status") == "已执行",
    }


def eligibility(batch_id: int) -> dict[str, Any]:
    """分派结果继续办理入口：逐起给出验收资格和未接到的排查工作。"""
    batch = _batch_find(batch_id)
    if batch is None:
        return {"ok": False, "message": f"分派单 {batch_id} 不存在"}
    results = batch_results(batch_id)
    rows = results["results"]
    return {
        "ok": True,
        "batch_id": int(batch_id),
        "batch": _batch_summary(batch),
        "验收资格": [row for row in rows if row.get("验收资格")],
        "未接到": [row for row in rows if row.get("未接到")],
        "未办结": [row for row in rows if not row.get("已执行")],
        "can_request_verification": bool([row for row in rows if row.get("验收资格")]),
        "results": rows,
        "受理结果": rows,
    }


def cancel_item(item_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """撤回尚未受理的事项；已受理/执行的事项不允许撤回，避免替班组销账。"""
    with _LOCK:
        item = store.find(ITEM_TABLE, int(item_id))
        if item is None:
            return {"ok": False, "message": f"排查事项 {item_id} 不存在"}
        blocked = [state for state in _current_states(item)
                   if state.get("status") not in ("待受理",)]
        if blocked:
            return {"ok": False, "message": "事项中已有受理/执行的排查，不能撤回"}
        item["status"] = "已撤回"
        item["pending"] = False
        for state in _current_states(item):
            investigation = _investigation_of(int(state["accident_id"]))
            if investigation is not None:
                investigation.update({"status": "已撤回", "pending": False, "未受理": False})
        batch = _batch_find(int(item["batch_id"]))
        if batch is not None:
            _refresh_batch(batch)
        return {"ok": True, "message": "未受理事项已撤回", "item": item}


class AccidentDispatchService:
    """把模块函数包装成服务对象，保持与其他领域服务一致的引用方式。"""

    MODULE = BATCH_TABLE
    ENTITY = "事故成因分派单"

    create_batch = staticmethod(create_batch)
    retry_batch = staticmethod(retry_batch)
    item_action = staticmethod(item_action)
    accident_action = staticmethod(accident_action)
    correct_cause = staticmethod(correct_cause)
    request_verification = staticmethod(request_verification)
    confirm_verification = staticmethod(confirm_verification)
    list_batches = staticmethod(list_batches)
    batch_detail = staticmethod(batch_detail)
    batch_results = staticmethod(batch_results)
    investigation_list = staticmethod(investigation_list)
    responsibility_scope = staticmethod(responsibility_scope)
    eligibility = staticmethod(eligibility)
    cancel_item = staticmethod(cancel_item)


accident_dispatch_service = AccidentDispatchService()
