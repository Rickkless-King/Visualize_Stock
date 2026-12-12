"""Agent Run 注册表：把「请求-响应」改成「任务-订阅」.

为什么需要它：
1. 旧实现是 POST 直接返回 SSE，客户端一断（切标签、刷新）生成器就被关闭，
   已生成内容不会落盘，用户切回来只剩空白。
2. 改成 run 之后，生成在后台线程继续，任何客户端都能按 seq 重连订阅。

存储策略：进程内内存为主 + 可选 JSONL 落盘。
- Cloud Run 是 minScale=1 / maxScale=1 常驻单实例，内存足够；
- 冷启动会丢，前端收到「任务不存在」时提示重试即可（降级而非报错）；
- 事件同时写 JSONL，是为了实例重启后还能回放最近一次复盘。

并发策略：优先队列 + N 个 worker。
- 可见标签调用 `focus()` 会被提到队首，保证「正在看的那个最快」；
- 后台标签排队，不会五个一起抢免费池把彼此拖死。
"""

from __future__ import annotations

import contextvars
import json
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TERMINAL_STATUSES = {"done", "failed", "cancelled"}


@dataclass
class RunState:
    """一次 Agent 执行的全部状态：事件、订阅通知、取消标志。"""

    run_id: str
    thread_id: str
    sheet_id: str
    symbol: str
    timeframe: str
    model: str = ""
    status: str = "queued"
    events: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    meta: dict[str, Any] = field(default_factory=dict)
    cond: threading.Condition = field(default_factory=threading.Condition)
    cancel_flag: threading.Event = field(default_factory=threading.Event)

    def public_view(self) -> dict[str, Any]:
        """给前端的状态快照（不含事件体，避免一次拉几百条）."""
        return {
            "run_id": self.run_id,
            "thread_id": self.thread_id,
            "sheet_id": self.sheet_id,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "model": self.model,
            "status": self.status,
            "error": self.error,
            "event_count": len(self.events),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


class RunRegistry:
    """线程安全的 Run 注册表，支持按 seq 重连与可见优先调度。"""

    def __init__(
        self,
        *,
        max_concurrency: int = 2,
        max_runs: int = 40,
        journal_dir: Path | None = None,
    ) -> None:
        self._runs: dict[str, RunState] = {}
        self._lock = threading.Lock()
        self._pending: list[tuple[RunState, contextvars.Context]] = []
        self._pending_cond = threading.Condition(self._lock)
        self._max_runs = max_runs
        self._journal_dir = journal_dir
        self._workers = [
            threading.Thread(target=self._worker_loop, name=f"agent-run-{i}", daemon=True)
            for i in range(max(1, max_concurrency))
        ]
        for w in self._workers:
            w.start()

    # ---------------------------------------------------------------- 对外接口
    def start(
        self,
        *,
        thread_id: str,
        sheet_id: str,
        symbol: str,
        timeframe: str,
        model: str,
        factory: Callable[[], Iterator[dict[str, Any]]],
        meta: dict[str, Any] | None = None,
    ) -> RunState:
        """登记一次执行并交给后台 worker；立即返回，不阻塞请求线程."""
        run_id = f"run_{uuid.uuid4().hex[:16]}"
        st = RunState(
            run_id=run_id,
            thread_id=thread_id,
            sheet_id=sheet_id,
            symbol=symbol,
            timeframe=timeframe,
            model=model,
        )
        st.meta["factory"] = factory
        if meta:
            st.meta.update(meta)
        # 为什么在这里抓 context：guest_id 是 ContextVar，后台线程默认拿不到，
        # 不复制上下文会导致云模式下写消息时 401。
        ctx = contextvars.copy_context()
        with self._pending_cond:
            self._runs[run_id] = st
            self._pending.append((st, ctx))
            self._pending_cond.notify()
        self._prune()
        return st

    def get(self, run_id: str) -> RunState | None:
        with self._lock:
            return self._runs.get(run_id)

    def cancel(self, run_id: str) -> bool:
        st = self.get(run_id)
        if st is None or st.status in TERMINAL_STATUSES:
            return False
        st.cancel_flag.set()
        with st.cond:
            st.cond.notify_all()
        return True

    def focus(self, run_id: str) -> bool:
        """把还在排队的 run 提到队首（用户切到了这个标签）."""
        with self._pending_cond:
            for idx, (st, ctx) in enumerate(self._pending):
                if st.run_id == run_id:
                    if idx > 0:
                        self._pending.insert(0, self._pending.pop(idx))
                        self._pending_cond.notify()
                    return True
        return False

    def stream(self, run_id: str, since: int = 0, catchup_after: int = 240) -> Iterator[dict[str, Any]]:
        """按 seq 增量推送；断线重连时传上次收到的 seq 即可接上."""
        st = self.get(run_id)
        if st is None:
            yield {"event": "error", "data": {"message": "任务不存在或已过期，请重新提问", "gone": True}}
            return

        cursor = max(0, int(since))
        # 为什么有 catch-up：用户切走很久回来时，逐条回放几百个 token 事件既慢又吵，
        # 直接跳到尾部再给一句「错过 N 段」更接近真实阅读习惯。
        skipped = 0
        if cursor == 0 and len(st.events) > catchup_after:
            skipped = len(st.events) - 40
            cursor = skipped
            yield {"event": "catchup", "data": {"skipped": skipped, "total": len(st.events)}}

        while True:
            with st.cond:
                while cursor >= len(st.events) and st.status not in TERMINAL_STATUSES:
                    st.cond.wait(timeout=12.0)
                    if cursor >= len(st.events) and st.status not in TERMINAL_STATUSES:
                        break
                batch = st.events[cursor:]
                done = st.status in TERMINAL_STATUSES
                cursor = len(st.events)

            for ev in batch:
                yield ev

            if done and not batch:
                # 补一帧终态，前端据此把状态点从「运行中」切走
                yield {
                    "event": "run_status",
                    "data": {"status": st.status, "error": st.error, "run_id": st.run_id},
                }
                return

            if not batch and not done:
                # 心跳：防 Cloud Run / 反向代理 60s 空闲断连
                yield {"event": "ping", "data": {"ts": time.time()}}

    # ---------------------------------------------------------------- 内部实现
    def _worker_loop(self) -> None:
        while True:
            with self._pending_cond:
                while not self._pending:
                    self._pending_cond.wait()
                st, ctx = self._pending.pop(0)
            try:
                ctx.run(self._execute, st)
            except Exception as exc:  # 兜底：worker 绝不能因为单个任务挂掉
                self._finish(st, "failed", f"{type(exc).__name__}: {exc}")

    def _execute(self, st: RunState) -> None:
        if st.cancel_flag.is_set():
            self._finish(st, "cancelled", "")
            return
        st.status = "running"
        st.started_at = time.time()
        self._notify(st)
        factory = st.meta.get("factory")
        try:
            if factory is None:
                raise RuntimeError("run factory missing")
            for packet in factory():
                if st.cancel_flag.is_set():
                    self._finish(st, "cancelled", "")
                    return
                self._append(st, str(packet.get("event") or "message"), packet.get("data") or {})
            self._finish(st, "done", "")
        except Exception as exc:
            self._append(st, "error", {"message": f"{type(exc).__name__}: {exc}"})
            self._finish(st, "failed", f"{type(exc).__name__}: {exc}")

    def _append(self, st: RunState, event: str, data: dict[str, Any]) -> None:
        with st.cond:
            st.events.append({"seq": len(st.events), "event": event, "data": data})
            st.cond.notify_all()

    def _finish(self, st: RunState, status: str, error: str) -> None:
        with st.cond:
            st.status = status
            st.error = error
            st.finished_at = time.time()
            st.cond.notify_all()
        self._journal(st)

    def _notify(self, st: RunState) -> None:
        with st.cond:
            st.cond.notify_all()

    def _journal(self, st: RunState) -> None:
        """把完整事件流落到 JSONL，供实例重启后回放（失败不影响主流程）."""
        if self._journal_dir is None:
            return
        try:
            self._journal_dir.mkdir(parents=True, exist_ok=True)
            path = self._journal_dir / f"{st.run_id}.jsonl"
            with path.open("w", encoding="utf-8") as fh:
                for ev in st.events:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _prune(self) -> None:
        """只保留最近 N 个已结束的 run，防止长会话把内存吃满."""
        with self._lock:
            if len(self._runs) <= self._max_runs:
                return
            finished = [
                (st.finished_at or st.created_at, rid)
                for rid, st in self._runs.items()
                if st.status in TERMINAL_STATUSES
            ]
            finished.sort()
            for _, rid in finished[: max(0, len(self._runs) - self._max_runs)]:
                self._runs.pop(rid, None)
