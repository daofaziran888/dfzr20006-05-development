"""事故成因分派单接口：批量下达、并发重试、逐起办理、原因更正、提请验收与回查。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from app.services import accident_dispatch as dispatch

router = APIRouter(prefix="/api/accident-dispatch", tags=["事故成因分派"])

# 同时挂到 /api/accident_causes 前缀下：前端事故列表和历史调用方都能找到入口。
aliases = APIRouter(prefix="/api/accident_causes", tags=["事故成因分派"])


@router.get("/batches")
def list_batches(
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """分派批次列表（含事项与逐起事故状态）。"""
    items, total = dispatch.list_batches(status=status, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


@router.post("/batches")
def create_batch(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """多选已确认事故批量下达排查。

    `accident_ids`、`整改班组`、`原因明细`（按事故 id 指定排查原因）、
    `待核对事故`（原因仍需与原上报人核对，暂不下发）。
    带相同 `批次键` 的重复请求视为同一批并发重试，只补办未下发的原因。
    """
    return dispatch.create_batch(payload)


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: int) -> dict[str, Any]:
    detail = dispatch.batch_detail(batch_id)
    if detail is None:
        return {"ok": False, "message": f"分派单 {batch_id} 不存在"}
    return {"ok": True, **detail}


@router.get("/batches/{batch_id}/results")
def batch_results(batch_id: int) -> dict[str, Any]:
    """逐条查看受理结果：未接到、待受理、已交接、可提请验收分别列出。"""
    return dispatch.batch_results(batch_id)


@router.get("/batches/{batch_id}/eligibility")
def batch_eligibility(batch_id: int) -> dict[str, Any]:
    """分派结果继续办理：逐起核对验收资格和未接到的排查工作。"""
    return dispatch.eligibility(batch_id)


@router.post("/batches/{batch_id}/retry")
def retry_batch(
    batch_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """同一批并发重试：只补办未下发的事故原因。"""
    return dispatch.retry_batch(batch_id, payload)


@router.post("/batches/{batch_id}/request-verification")
def request_verification(
    batch_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """按真实下达范围提请验收，未受理/未执行的事故不纳入。"""
    return dispatch.request_verification(batch_id, payload)


@router.post("/batches/{batch_id}/confirm-verification")
def confirm_verification(
    batch_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    return dispatch.confirm_verification(batch_id, payload)


@router.get("/items/{item_id}")
def get_item(item_id: int) -> dict[str, Any]:
    from app.store import store

    item = store.find("accident_dispatch_item", item_id)
    if item is None:
        return {"ok": False, "message": f"排查事项 {item_id} 不存在"}
    return {"ok": True, "item": item}


@router.post("/items/{item_id}/actions")
def item_action(
    item_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """事项级动作：accept 接单 / handover 当班交接 / execute 执行排查。"""
    action = str(payload.get("action") or "").strip()
    return dispatch.item_action(item_id, action, payload)


@router.post("/items/{item_id}/cancel")
def cancel_item(item_id: int, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return dispatch.cancel_item(item_id, payload)


@router.post("/items/{item_id}/accidents/{accident_id}/actions")
def accident_action(
    item_id: int,
    accident_id: int,
    payload: dict[str, Any] = Body(default_factory=dict),
) -> dict[str, Any]:
    """逐起办理：可只接其中一起，另一起仍保留待受理窗口。"""
    action = str(payload.get("action") or "").strip()
    return dispatch.accident_action(item_id, accident_id, action, payload)


@router.post("/accidents/{accident_id}/correct-cause")
def correct_cause(
    accident_id: int, payload: dict[str, Any] = Body(default_factory=dict)
) -> dict[str, Any]:
    """原因更正：整改前原地更新，整改后保留前后责任并生成当前待查项。"""
    return dispatch.correct_cause(accident_id, payload)


@router.get("/accidents/{accident_id}/scope")
def responsibility_scope(accident_id: int) -> dict[str, Any]:
    """回查每起事故的负责范围（含更正前后责任与已执行排查）。"""
    return dispatch.responsibility_scope(accident_id)


@router.get("/investigations")
def investigation_list(
    status: str | None = Query(default=None),
    accident_id: int | None = Query(default=None),
    batch_id: int | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> dict[str, Any]:
    """事故排查清单：班组可区分当前待查项和已执行的排查。"""
    items, total = dispatch.investigation_list(
        status=status, accident_id=accident_id, batch_id=batch_id, page=page, size=size)
    return {"items": items, "total": total, "page": page, "size": size}


def _register_aliases() -> None:
    """把同一组端点注册到 /api/accident_causes 下。"""
    for route in list(router.routes):
        aliases.add_api_route(
            route.path.replace("/api/accident-dispatch", "", 1),
            route.endpoint,
            methods=sorted(route.methods),
            name=f"alias_{route.name}",
            response_model=None,
        )


_register_aliases()
