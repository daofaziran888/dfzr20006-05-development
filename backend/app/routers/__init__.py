"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import accident_dispatch, resource

ROUTERS = [resource]

# 事故成因分派单有固定前缀，需在资源路由之前注册；同一组端点在
# /api/accident-dispatch 与 /api/accident_causes 两个前缀下都可用。
DISPATCH_ROUTERS = [accident_dispatch.router, accident_dispatch.aliases]
