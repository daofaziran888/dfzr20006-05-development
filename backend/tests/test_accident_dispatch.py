"""事故成因分派单 / 事故排查清单集成测试。

覆盖需求中的关键场景：
* 只有已确认事故进入批量分派；
* 同批两起片帮事故由同一整改班合办一次顶板排查，乙原因待核对时暂不下发；
* 同一批并发重试只补办未下发原因，已有排查结果不能替未受理事故销账；
* 原因更正在甲已交接、乙待受理的窗口内原地更新；
* 已进入整改的原因更正保留前后责任，班组区分当前待查项与已执行排查；
* 隐患整改落实分派单，接单结果回写事故排查清单；
* 办完按真实下达范围提请验收，未受理的事故不纳入。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "backend"))

import pytest
from fastapi.testclient import TestClient

import app.seed as seed_module
from app.main import app
from app.store import store


@pytest.fixture(autouse=True)
def fresh_store():
    store._tables = {
        name: [dict(row) for row in rows] for name, rows in seed_module.SEED_ROWS.items()
    }
    yield


client = TestClient(app)


def _create_batch(payload: dict) -> dict:
    response = client.post("/api/accident-dispatch/batches", json=payload)
    assert response.status_code == 200
    return response.json()


def _item_of(batch: dict, accident_id: int) -> dict:
    for item in batch["items"]:
        if accident_id in item["accident_ids"]:
            return item
    raise AssertionError(f"事故 {accident_id} 不在任何排查事项中")


def _act_item(item_id: int, accident_id: int | None, action: str, **extra) -> dict:
    if accident_id is None:
        return client.post(
            f"/api/accident-dispatch/items/{item_id}/actions",
            json={"action": action, **extra},
        ).json()
    return client.post(
        f"/api/accident-dispatch/items/{item_id}/accidents/{accident_id}/actions",
        json={"action": action, **extra},
    ).json()


def _acceptance(batch_id: int) -> dict[int, dict]:
    data = client.get(f"/api/accident-dispatch/batches/{batch_id}/results").json()
    return {row["accident_id"]: row for row in data["results"]}


# ---------------------------------------------------------------------------
# 批量下达
# ---------------------------------------------------------------------------

class TestBatchDispatch:
    def test_only_confirmed_accidents_dispatch(self):
        """草稿事故不能进入批量分派，逐起返回拒绝原因。"""
        result = _create_batch({
            "accident_ids": [3, 4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        by_id = {row["accident_id"]: row for row in result["results"]}
        assert by_id[3]["ok"] is False
        assert by_id[3]["reason"] == "accident_not_confirmed"
        assert by_id[4]["dispatched"] is True

    def test_all_unconfirmed_creates_no_batch(self):
        before = len(store.rows("accident_dispatch_batch"))
        result = _create_batch({"accident_ids": [3], "整改班组": "支护整改班"})
        assert result["ok"] is False
        assert len(store.rows("accident_dispatch_batch")) == before

    def test_same_cause_merges_into_one_item(self):
        """同一整改班、同一次顶板排查可以把两起片帮合办成一个事项。"""
        result = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足", "5": "顶板支护强度不足"},
            "批次键": "TOP-1",
        })
        batch = result["batch"]
        assert batch["item_count"] == 1
        item = batch["items"][0]
        assert item["accident_ids"] == [4, 5]
        # 每起事故仍保留自己的整改责任人
        responsibles = {state["accident_id"]: state["整改责任人"] for state in item["accidents"]}
        assert responsibles[4] == "支护班-张强"
        assert responsibles[5] == "支护班-李勇"

    def test_pending_cause_stays_in_batch_but_not_dispatched(self):
        """乙的初步原因待核对：留在分派单中，但暂不下发。"""
        result = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
            "待核对事故": [5],
            "批次键": "TOP-2",
        })
        by_id = {row["accident_id"]: row for row in result["results"]}
        assert by_id[4]["dispatched"] is True
        assert by_id[5]["reason"] == "cause_pending_verification"
        assert by_id[5]["dispatched"] is False
        assert result["batch"]["item_count"] == 1
        assert result["batch"]["待核对原因数"] == 1
        rows = _acceptance(result["batch"]["id"])
        assert rows[5]["status"] == "待核对"
        assert rows[5]["未接到"] is True

    def test_hazard_created_for_dispatch(self):
        """隐患整改落实事故成因分派单：下达后生成隐患单。"""
        result = _create_batch({
            "accident_ids": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        batch = result["batch"]
        hazard = next(
            row for row in store.rows("hazard_rectify")
            if row.get("source_dispatch_batch_id") == batch["id"]
        )
        assert hazard["status"] == "草稿"
        assert batch["隐患单号"] == hazard["登记编号"]

    def test_accident_list_shows_investigation_status(self):
        """接单结果回写到事故排查清单，事故列表能看到排查状态。"""
        result = _create_batch({
            "accident_ids": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        item = _item_of(result["batch"], 4)
        _act_item(item["id"], 4, "accept")
        accident = client.get("/api/accident_log/4").json()
        assert accident["排查状态"] == "已受理"
        assert accident["整改责任人"] == "支护班-张强"


# ---------------------------------------------------------------------------
# 并发重试
# ---------------------------------------------------------------------------

class TestConcurrentRetry:
    def test_retry_does_not_repeat_dispatched_items(self):
        payload = {
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足", "5": "顶板支护强度不足"},
            "批次键": "CONC-1",
        }
        _create_batch(payload)
        second = _create_batch(payload)
        assert second["retried"] is True
        assert second["batch"]["item_count"] == 1
        assert all(row["duplicate"] for row in second["results"])
        assert len(store.rows("accident_dispatch_batch")) == 1

    def test_concurrent_requests_create_one_batch(self):
        payload = {
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足", "5": "顶板支护强度不足"},
            "批次键": "CONC-2",
        }
        results: list[dict] = []

        def run():
            results.append(_create_batch(payload))

        threads = [threading.Thread(target=run) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(store.rows("accident_dispatch_batch")) == 1
        assert len(results) == 6

    def test_retry_supplements_only_pending_cause(self):
        """并发重试只补办未下发原因，不重新下发已执行的排查。"""
        first = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
            "待核对事故": [5],
            "批次键": "RETRY-1",
        })
        batch_id = first["batch"]["id"]
        item = _item_of(first["batch"], 4)
        _act_item(item["id"], 4, "accept")
        _act_item(item["id"], 4, "handover")
        _act_item(item["id"], 4, "execute", 排查结果="已补强支护")

        # 核对完成乙的原因后重试，只补办乙这一起
        client.post(
            "/api/accident-dispatch/accidents/5/correct-cause",
            json={"更正原因": "顶板离层未及时处理", "核对人": "王矿长"},
        )
        retried = client.post(f"/api/accident-dispatch/batches/{batch_id}/retry", json={}).json()
        by_id = {row["accident_id"]: row for row in retried["results"]}
        assert by_id[4]["duplicate"] is True
        assert by_id[5]["dispatched"] is True
        # 甲仍是原来的执行结果，没有被乙的补办覆盖
        assert _acceptance(batch_id)[4]["status"] == "已执行"

    def test_executed_result_cannot_offset_unaccepted_accident(self):
        """已有排查结果不能替未受理的事故销账。"""
        first = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
            "待核对事故": [5],
            "批次键": "OFFSET-1",
        })
        batch_id = first["batch"]["id"]
        item = _item_of(first["batch"], 4)
        _act_item(item["id"], 4, "accept")
        _act_item(item["id"], 4, "execute", 排查结果="已补强支护")

        verification = client.post(
            f"/api/accident-dispatch/batches/{batch_id}/request-verification", json={}
        ).json()
        assert verification["验收记录"]["验收范围"] == [4]
        assert [row["accident_id"] for row in verification["not_ready"]] == [5]
        assert verification["verification"]["scope_complete"] is False
        assert _acceptance(batch_id)[5]["status"] == "待核对"


# ---------------------------------------------------------------------------
# 原因更正
# ---------------------------------------------------------------------------

class TestCauseCorrection:
    def _prepare_merged(self) -> tuple[int, int]:
        result = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足", "5": "顶板支护强度不足"},
            "批次键": "CORRECT-1",
        })
        batch_id = result["batch"]["id"]
        item = _item_of(result["batch"], 4)
        return batch_id, item["id"]

    def test_correction_in_handover_window_updates_in_place(self):
        """甲已交接、乙待受理的窗口内，乙的原因更正原地更新，不另开事项。"""
        batch_id, item_id = self._prepare_merged()
        _act_item(item_id, 4, "accept")
        _act_item(item_id, 4, "handover")

        result = client.post(
            "/api/accident-dispatch/accidents/5/correct-cause",
            json={"更正原因": "顶板离层未及时处理", "核对人": "王矿长"},
        ).json()
        assert result["mode"] == "updated_pending_acceptance"
        rows = _acceptance(batch_id)
        assert rows[4]["status"] == "已交接"
        assert rows[5]["status"] == "待受理"
        assert rows[5]["原因"] == "顶板离层未及时处理"
        assert result["batch"]["item_count"] == 1

    def test_correction_after_execution_preserves_responsibility(self):
        """已执行的原因更正保留前后责任，并生成当前待查项。"""
        batch_id, item_id = self._prepare_merged()
        _act_item(item_id, 4, "accept")
        _act_item(item_id, 4, "execute", 排查结果="已补强支护")
        _act_item(item_id, 5, "accept")
        _act_item(item_id, 5, "execute", 排查结果="已清顶")

        result = client.post(
            "/api/accident-dispatch/accidents/5/correct-cause",
            json={
                "更正原因": "顶板离层未及时处理并复测",
                "整改责任人": "支护班-李勇",
                "核对人": "王矿长",
            },
        ).json()
        assert result["mode"] == "corrected_preserved"
        assert result["previous"]["原因"] == "顶板支护强度不足"
        assert result["current"]["status"] == "待受理"

        scope = client.get("/api/accident-dispatch/accidents/5/scope").json()
        assert scope["当前原因"] == "顶板离层未及时处理并复测"
        assert scope["原因历史"][-1]["保留前后责任"] is True
        assert len(scope["已执行排查"]) == 2
        # 旧排查留档，新原因作为当前待查项
        current = [entry for entry in scope["负责范围"] if entry["当前"]]
        assert len(current) == 1
        assert current[0]["排查原因"] == "顶板离层未及时处理并复测"
        assert any(entry["已留档"] for entry in scope["负责范围"])

    def test_pending_correction_then_retry_dispatches(self):
        """待核对原因更正后重试，可以补办出去。"""
        result = _create_batch({
            "accident_ids": [5],
            "整改班组": "支护整改班",
            "待核对事故": [5],
            "批次键": "PENDING-1",
        })
        batch_id = result["batch"]["id"]
        corrected = client.post(
            "/api/accident-dispatch/accidents/5/correct-cause",
            json={"更正原因": "顶板离层未及时处理", "核对人": "王矿长"},
        ).json()
        assert corrected["mode"] == "verified_pending_dispatch"

        retried = client.post(f"/api/accident-dispatch/batches/{batch_id}/retry", json={}).json()
        rows = {row["accident_id"]: row for row in retried["results"]}
        assert rows[5]["dispatched"] is True
        assert _acceptance(batch_id)[5]["status"] == "待受理"

    def test_correction_of_active_cause_requires_correction_endpoint(self):
        """已下发的在办原因，批量下达请求不能直接换掉。"""
        batch_id, item_id = self._prepare_merged()
        _act_item(item_id, 5, "accept")
        result = _create_batch({
            "accident_ids": [5],
            "整改班组": "支护整改班",
            "原因明细": {"5": "另一个原因"},
            "批次键": "CORRECT-1",
        })
        by_id = {row["accident_id"]: row for row in result["results"]}
        assert by_id[5]["reason"] == "cause_change_requires_correction"


# ---------------------------------------------------------------------------
# 验收
# ---------------------------------------------------------------------------

class TestVerification:
    def test_verification_uses_real_dispatched_scope(self):
        """提请验收只按真实下达且已执行的排查范围生成。"""
        result = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足", "5": "顶板支护强度不足"},
            "批次键": "VERIFY-1",
        })
        batch_id = result["batch"]["id"]
        item = _item_of(result["batch"], 4)
        _act_item(item["id"], 4, "accept")
        _act_item(item["id"], 4, "execute", 排查结果="已补强支护")

        eligibility = client.get(
            f"/api/accident-dispatch/batches/{batch_id}/eligibility"
        ).json()
        assert [row["accident_id"] for row in eligibility["验收资格"]] == [4]
        assert [row["accident_id"] for row in eligibility["未接到"]] == [5]

        verification = client.post(
            f"/api/accident-dispatch/batches/{batch_id}/request-verification", json={}
        ).json()
        assert verification["ok"] is True
        assert verification["验收记录"]["验收范围"] == [4]
        assert verification["验收记录"]["真实下达范围"] == [4, 5]
        assert verification["verification"]["scope_complete"] is False

        # 乙方仍未受理，不能验收
        confirmed = client.post(
            f"/api/accident-dispatch/batches/{batch_id}/confirm-verification", json={}
        ).json()
        rows = _acceptance(batch_id)
        assert rows[4]["status"] == "已验收"
        assert rows[5]["status"] == "待受理"
        assert confirmed["batch"]["status"] != "已验收"

    def test_no_verification_without_executed_scope(self):
        result = _create_batch({
            "accident_ids": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        verification = client.post(
            f"/api/accident-dispatch/batches/{result['batch']['id']}/request-verification",
            json={},
        ).json()
        assert verification["ok"] is False
        assert "未受理" in verification["message"] or "验收" in verification["message"]

    def test_hazard_follows_execution(self):
        """隐患整改落实分派单：执行完成后隐患单进入待确认。"""
        result = _create_batch({
            "accident_ids": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        batch_id = result["batch"]["id"]
        item = _item_of(result["batch"], 4)
        _act_item(item["id"], 4, "accept")
        _act_item(item["id"], 4, "execute", 排查结果="已补强支护")

        batch = client.get(f"/api/accident-dispatch/batches/{batch_id}").json()
        assert batch["hazard"]["status"] == "已确认"
        assert batch["hazard"]["source_dispatch_batch_id"] == batch_id


# ---------------------------------------------------------------------------
# 查询接口
# ---------------------------------------------------------------------------

class TestQueries:
    def test_investigation_list_exposes_pending_and_executed(self):
        result = _create_batch({
            "accident_ids": [4, 5],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
            "待核对事故": [5],
            "批次键": "LIST-1",
        })
        item = _item_of(result["batch"], 4)
        _act_item(item["id"], 4, "accept")
        _act_item(item["id"], 4, "execute", 排查结果="已补强支护")

        rows = client.get("/api/accident-dispatch/investigations").json()["items"]
        by_id = {row["accident_id"]: row for row in rows}
        assert by_id[4]["status"] == "已执行"
        assert by_id[4]["验收资格"] is True
        assert len(by_id[4]["已执行排查"]) == 1
        assert by_id[4]["当前待查项"] is None
        assert by_id[5]["status"] == "待核对"
        assert by_id[5]["待核对"] is True

    def test_batch_results_flags_not_received(self):
        result = _create_batch({
            "accident_ids": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        batch_id = result["batch"]["id"]
        rows = _acceptance(batch_id)
        assert rows[4]["未接到"] is True
        assert rows[4]["已下达"] is True

    def test_alias_prefix_available(self):
        response = client.get("/api/accident_causes/batches")
        assert response.status_code == 200
        assert "items" in response.json()


# ---------------------------------------------------------------------------
# 消息格式兼容
# ---------------------------------------------------------------------------

class TestPayloadCompatibility:
    def test_chinese_payload_keys(self):
        response = client.post("/api/accident-dispatch/batches", json={
            "事故id列表": [4],
            "整改班组": "支护整改班",
            "原因明细": {"4": "顶板支护强度不足"},
        })
        assert response.status_code == 200
        assert response.json()["results"][0]["dispatched"] is True
