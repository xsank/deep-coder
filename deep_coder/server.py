"""WebSocket server exposing Deep Coder orchestrator for VS Code extension."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from contextlib import nullcontext
from typing import Any

from aiohttp import web

from deep_coder.agent.checkpoints import COMMANDS
from deep_coder.agent.orchestrator import Orchestrator
from deep_coder.agent.routing import mode_command
from deep_coder.client import BudgetExceeded, DeepSeekClient
from deep_coder.config import Config
from deep_coder.reporting import measured
from deep_coder.tool_commands import REMOTE_COMMANDS, run_remote_command
from deep_coder.tools.base import create_default_registry


class DeepCoderServer:
    """WebSocket server wrapping the orchestrator for IDE integration."""

    def __init__(self, config: Config, host: str = "127.0.0.1", port: int = 9120) -> None:
        self.config = config
        self._initial_mode = config.agent.routing_mode
        self.host = host
        self.port = port
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("IDE 服务仅允许本机连接")
        self._token = os.environ.get("DEEP_CODER_SERVER_TOKEN", "")
        self._connected = False
        self._app = web.Application()
        self._app.router.add_get("/ws", self._ws_handler)
        self._app.router.add_get("/health", self._health_handler)
        self._client = DeepSeekClient(config)
        self._app.on_cleanup.append(self._close_client)
        self._registry = create_default_registry()
        self._orchestrator = Orchestrator(
            self._client, config, self._registry, persist=True, terminal=False
        )
        self._orchestrator.set_cwd(os.getcwd())
        self._current_task: asyncio.Task[Any] | None = None
        self._approval_futures: dict[str, asyncio.Future[bool]] = {}
        self._plan_approval_futures: dict[str, asyncio.Future[str]] = {}

    async def _close_client(self, app: web.Application) -> None:
        await self._client.aclose()

    async def _health_handler(self, request: web.Request) -> web.Response:
        usage = self._client.usage
        return web.json_response(
            {
                "status": "ok",
                "requests": usage.total_requests,
                "cost": round(usage.total_cost, 6),
            }
        )

    async def _ws_handler(self, request: web.Request) -> web.WebSocketResponse:
        # One extension host owns a workspace. Never share approvals across sockets.
        if request.headers.get("Origin") or (
            self._token
            and not secrets.compare_digest(
                request.headers.get("Authorization", ""), f"Bearer {self._token}"
            )
        ):
            raise web.HTTPForbidden()
        if self._connected:
            raise web.HTTPConflict(text="工作区已有连接")
        self._connected = True
        ws = web.WebSocketResponse(heartbeat=30)
        try:
            await ws.prepare(request)
            async for raw in ws:
                if raw.type != web.WSMsgType.TEXT:
                    continue
                try:
                    msg = json.loads(raw.data)
                    if not isinstance(msg, dict):
                        raise ValueError()
                except ValueError:
                    await self._send(ws, {"type": "error", "message": "Invalid JSON"})
                    continue
                kind = msg.get("type")
                req_id = str(msg.get("id", ""))
                if kind == "cancel":
                    self._cancel_current()
                elif kind == "approval_response":
                    self._resolve_approval(req_id, msg.get("approved") is True)
                elif kind == "plan_approval_response":
                    self._resolve_plan_approval(
                        req_id, "yes" if msg.get("decision") == "yes" else "no"
                    )
                elif kind in ("chat", "command"):
                    if self._current_task and not self._current_task.done():
                        await self._send(ws, {"type": "busy", "message": "请先结束当前任务"})
                        continue
                    value = msg.get("message" if kind == "chat" else "command")
                    if not isinstance(value, str):
                        await self._send(ws, {"type": "error", "message": "需要文本输入"})
                        continue
                    handler = self._handle_chat if kind == "chat" else self._handle_command
                    self._current_task = asyncio.create_task(self._run_request(ws, handler, value))
                else:
                    await self._send(ws, {"type": "error", "message": "Unknown message type"})
        finally:
            self._cancel_current()
            if self._current_task:
                await asyncio.gather(self._current_task, return_exceptions=True)
            self._current_task = None
            self._orchestrator.clear_history()
            self._registry.snapshots.clear()
            self._orchestrator.on_event = None
            self._orchestrator.set_approve_handler(None)
            self._orchestrator.set_plan_approval_handler(None)
            self.config.agent.routing_mode = self._initial_mode
            self._connected = False
        return ws

    async def _run_request(self, ws: web.WebSocketResponse, handler: Any, value: str) -> None:
        try:
            await handler(ws, value)
        except asyncio.CancelledError:
            await self._send(ws, {"type": "error", "message": "任务已取消"})
        except Exception as exc:
            await self._send(ws, {"type": "error", "message": str(exc)})

    async def _send_usage(self, ws: web.WebSocketResponse, route: str = "") -> None:
        usage = self._client.usage
        await self._send(
            ws,
            {
                "type": "cost",
                "route": route,
                "pro_tokens": usage.pro_prompt_tokens + usage.pro_completion_tokens,
                "flash_tokens": usage.flash_prompt_tokens + usage.flash_completion_tokens,
                "cost": round(usage.total_cost, 6),
                "currency": "CNY",
                **(
                    {"budget": usage.budget_cny, "remaining": round(usage.remaining, 6)}
                    if self.config.agent.budget_cny
                    else {}
                ),
            },
        )

    async def _request_approval(
        self, ws: web.WebSocketResponse, tool_name: str, arguments: str
    ) -> bool:
        req_id = uuid.uuid4().hex[:8]
        future: asyncio.Future[bool] = asyncio.get_event_loop().create_future()
        self._approval_futures[req_id] = future
        await self._send(
            ws,
            {
                "type": "approval",
                "id": req_id,
                "tool": tool_name,
                "arguments": arguments,
            },
        )
        try:
            return await asyncio.wait_for(future, timeout=300)
        except asyncio.TimeoutError:
            return False
        finally:
            self._approval_futures.pop(req_id, None)

    async def _handle_chat(
        self, ws: web.WebSocketResponse, message: str, *, command: bool = False
    ) -> None:
        if not message.strip():
            await self._send(ws, {"type": "error", "message": "Empty message"})
            return

        async def on_token(token: str) -> None:
            await self._send(ws, {"type": "token", "content": token})

        async def on_event(event: dict[str, Any]) -> None:
            await self._send(ws, event)

        async def on_approve(tool_name: str, arguments: str) -> bool:
            return await self._request_approval(ws, tool_name, arguments)

        async def on_plan_approval(
            plan_desc: str,
            tasks_info: list[dict[str, Any]],
        ) -> str:
            req_id = uuid.uuid4().hex[:8]
            loop = asyncio.get_event_loop()
            future: asyncio.Future[str] = loop.create_future()
            self._plan_approval_futures[req_id] = future
            await self._send(
                ws,
                {
                    "type": "plan_approval",
                    "route": self._orchestrator.route_summary(),
                    "id": req_id,
                    "description": plan_desc,
                    "tasks": tasks_info,
                },
            )
            try:
                return await asyncio.wait_for(future, timeout=300)
            except asyncio.TimeoutError:
                return "no"
            finally:
                self._plan_approval_futures.pop(req_id, None)

        self._orchestrator.set_approve_handler(on_approve)
        self._orchestrator.set_plan_approval_handler(on_plan_approval)

        self._orchestrator.on_event = on_event
        try:
            if command:
                cmd, *args = message.strip().split(maxsplit=1)
                track = (
                    measured(self._orchestrator, "ide")
                    if cmd.lower() == "/restore"
                    else nullcontext()
                )
                with track:
                    result = await self._orchestrator.workspace_command(
                        cmd.lower(), args[0] if args else "", on_token
                    )
                if cmd.lower() == "/restore":
                    await self._send_usage(ws, self._orchestrator.route_summary())
                await self._send(ws, {"type": "done", "content": result, "plain": True})
                return
            with measured(self._orchestrator, "ide"):
                result = await self._orchestrator.process(message, on_token=on_token)
            await self._send_usage(ws, self._orchestrator.route_summary())
            if self._orchestrator.last_status == "rejected":
                result = "计划已拒绝或审批已超时，未执行。"
            await self._send(ws, {"type": "done", "content": result})
        except BudgetExceeded as exc:
            await self._send_usage(ws, self._orchestrator.route_summary())
            await self._send(ws, {"type": "error", "message": str(exc)})
        except Exception as exc:
            await self._send(ws, {"type": "error", "message": str(exc)})

    async def _handle_command(self, ws: web.WebSocketResponse, command: str) -> None:
        parts = command.strip().split(maxsplit=1)
        if parts and parts[0].lower() in COMMANDS:
            await self._handle_chat(ws, command, command=True)
        elif parts and parts[0].lower() in REMOTE_COMMANDS:
            result = await run_remote_command(
                self._registry,
                parts[0].lower(),
                parts[1] if len(parts) > 1 else "",
                lambda name, args: self._request_approval(ws, name, args),
            )
            await self._send_usage(ws)
            if result.success:
                await self._send(ws, {"type": "done", "content": result.content, "plain": True})
            else:
                await self._send(ws, {"type": "error", "message": result.content})
        elif parts and parts[0].lower() == "/mode":
            try:
                message = mode_command(self.config, parts[1] if len(parts) > 1 else "")
            except ValueError as exc:
                await self._send(ws, {"type": "error", "message": str(exc)})
                return
            await self._send(
                ws, {"type": "done", "content": message, "mode": self.config.agent.routing_mode}
            )
        elif command == "/model":
            await self._send(
                ws, {"type": "done", "content": self._orchestrator.model_summary(), "plain": True}
            )
        elif command == "/clear":
            self._orchestrator.clear_history()
            self._registry.snapshots.clear()
            await self._send(
                ws,
                {
                    "type": "done",
                    "content": "History cleared.",
                    "mode": self.config.agent.routing_mode,
                },
            )
        elif command == "/cost":
            u = self._client.usage
            message = u.summary()
            if route := self._orchestrator.route_summary():
                message += f"\n上次任务 {route}"
            await self._send(ws, {"type": "done", "content": message})
        elif command in ("/review", "/review staged"):
            result = await self._registry.dispatch("git_diff", '{"staged":true}')
            if result.success and result.content == "(no differences)" and command == "/review":
                result = await self._registry.dispatch("git_diff", "{}")
            if not result.success or result.content == "(no differences)":
                await self._send(ws, {"type": "done", "content": result.content})
                return

            async def send_token(token: str) -> None:
                await self._send(ws, {"type": "token", "content": token})

            reply = await self._client.collect_stream(
                messages=[
                    {
                        "role": "system",
                        "content": "请用中文审查差异，列出缺陷、文件、行号和建议。",
                    },
                    {"role": "user", "content": result.content[:60000]},
                ],
                model_role=self._orchestrator.route_skill("/review", result.content),
                on_token=send_token,
            )
            await self._send_usage(ws, self._orchestrator.route_summary())
            await self._send(ws, {"type": "done", "content": reply.get("content") or ""})
        elif command == "/compact":

            async def on_token(t: str) -> None:
                await self._send(ws, {"type": "token", "content": t})

            summary = await self._orchestrator.compact(on_token=on_token)
            await self._send(ws, {"type": "done", "content": summary})
        else:
            await self._send(
                ws,
                {
                    "type": "error",
                    "message": f"Unknown command: {command}",
                },
            )

    def _cancel_current(self) -> None:
        if self._current_task and not self._current_task.done():
            self._current_task.cancel()

    def _resolve_approval(self, req_id: str, approved: bool) -> None:
        future = self._approval_futures.get(req_id)
        if future and not future.done():
            future.set_result(approved)

    def _resolve_plan_approval(self, req_id: str, decision: str) -> None:
        future = self._plan_approval_futures.get(req_id)
        if future and not future.done():
            future.set_result(decision)

    async def _send(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        if not ws.closed:
            await ws.send_json(data)

    def run(self) -> None:
        if not self._token:
            self._token = secrets.token_urlsafe(32)
            print(f"本机 IDE 连接令牌（仅显示一次） {self._token}", flush=True)

        # aiohttp calls this only after the listening socket has been bound.
        def ready(_: str) -> None:
            print(f"DEEP_CODER_READY ws://{self.host}:{self.port}/ws", flush=True)

        web.run_app(self._app, host=self.host, port=self.port, print=ready)


def run_server(config: Config, host: str = "127.0.0.1", port: int = 9120) -> None:
    server = DeepCoderServer(config, host, port)
    server.run()
