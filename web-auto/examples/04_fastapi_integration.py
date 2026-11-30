#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""04_fastapi_integration.py - 供外部 Web 框架（FastAPI / Flask）集成的最佳实践

当你要将 MeseeClient 接入自己的 Web 后端程序（如企业内部管理后台、聊天网关、任务调度器）时，
必须注意以下第一性原理原则：
1. 单实例 / 生命周期持有：Browser 启动成本较高，应在应用启动时（lifespan）保持常驻，不要在每个 HTTP 请求里重复打开关闭浏览器。
2. 串行互斥锁（asyncio.Lock）：单浏览器标签页必须串行操作，防止两个并发请求同时往同一个聊天框打字引起紊乱。
3. 线程隔离（asyncio.to_thread）：Patchright 是同步 API，在异步 FastAPI 事件循环中应使用 asyncio.to_thread 调度，避免阻塞 Web 服务主线程。
4. 429 与风控熔断：读取 client.is_locked 与 client.is_rate_limited，及时返回 423 Locked。
"""
import asyncio
from contextlib import asynccontextmanager
from typing import Optional, List
from fastapi import FastAPI, HTTPException, BackgroundTasks
from pydantic import BaseModel

# 导入 MeseeClient
try:
    from web_client import WebClient as MeseeClient
except ImportError:
    from mesee_client import MeseeClient

# 全局客户端实例与排队锁
global_client: Optional[MeseeClient] = None
chat_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理器：服务启动时启动浏览器，关闭时优雅退出"""
    global global_client
    print("[Lifespan] 正在启动常驻 MeseeClient 浏览器内核…")
    global_client = MeseeClient(headless=True)
    # 在独立工作线程中完成启动与预热导航
    await asyncio.to_thread(global_client.start)
    await asyncio.to_thread(global_client.navigate_if_needed)
    print("[Lifespan] MeseeClient 就绪！")

    yield

    print("[Lifespan] 正在释放 MeseeClient 浏览器…")
    if global_client:
        await asyncio.to_thread(global_client.close)
        global_client = None


app = FastAPI(title="Mesee Integration Demo", lifespan=lifespan)


class AskRequest(BaseModel):
    prompt: str
    attachments: Optional[List[str]] = None
    timeout_sec: Optional[int] = 60


@app.get("/health")
async def health_check():
    """健康检查接口：返回会话是否存活及风控熔断状态"""
    if not global_client:
        raise HTTPException(status_code=503, detail="Client not initialized")

    state = await asyncio.to_thread(global_client.get_session_state)
    return {
        "status": "healthy" if state.logged_in else "unauthenticated",
        "logged_in": state.logged_in,
        "is_locked": global_client.is_locked,
        "lock_reason": global_client.lock_reason,
        "is_busy": chat_lock.locked(),
    }


@app.post("/api/ask")
async def ask_mesee(req: AskRequest):
    """向 Mesee 发起提问并返回结构化应答"""
    if not global_client:
        raise HTTPException(status_code=503, detail="Client not ready")

    if global_client.is_locked:
        raise HTTPException(status_code=423, detail=f"安全挑战风控熔断: {global_client.lock_reason}")

    # 使用异步互斥锁，确保同一时间只有一个对话操作在控制浏览器
    async with chat_lock:
        try:
            # 调度至工作线程执行拟人输入与轮询等待
            reply = await asyncio.to_thread(
                global_client.send_message,
                text=req.prompt,
                attachments=req.attachments,
                wait=True,
                timeout_sec=req.timeout_sec,
            )
            if not reply:
                raise HTTPException(status_code=504, detail="Assistant reply timeout")

            return {
                "success": True,
                "reply": reply.to_dict(),
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    # 本地启动测试服务器
    print("启动集成示例服务: http://127.0.0.1:8000")
    uvicorn.run(app, host="127.0.0.1", port=8000)
