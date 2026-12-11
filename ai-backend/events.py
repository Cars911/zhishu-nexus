"""进程内事件总线（SSE 推送用）。"""
import asyncio
import time


# 单个订阅者最多攒 500 条（send 慢就丢新消息），全进程最多 200 个订阅者。
# 没有上限时，一个反复重连的 SSE 客户端就能把队列对象堆在进程里。
MAX_SUBSCRIBERS = 200


class TooManySubscribers(RuntimeError):
    """订阅者数量达到上限（上限本身就是背压，不排队）。"""


class EventBus:
    def __init__(self):
        self.subscribers: list[asyncio.Queue] = []
        self.lock = asyncio.Lock()
        self.history: list[dict] = []  # 保留最近 200 条给新订阅者

    async def publish(self, event_type: str, detail: str = "", level: str = "info"):
        evt = {
            "type": event_type,
            "level": level,
            "detail": detail,
            "time": time.strftime("%H:%M:%S"),
            "ts": time.time(),
        }
        self.history.append(evt)
        if len(self.history) > 200: self.history = self.history[-200:]
        for q in list(self.subscribers):
            try:
                # 非阻塞放入，满了就丢给慢消费者
                q.put_nowait(evt)
            except asyncio.QueueFull:
                pass

    def subscribe(self) -> asyncio.Queue:
        if len(self.subscribers) >= MAX_SUBSCRIBERS:
            raise TooManySubscribers(f"事件流订阅者已达上限 {MAX_SUBSCRIBERS}")
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subscribers.append(q)
        # 把历史回放给新订阅者
        for h in self.history:
            try:
                q.put_nowait(h)
            except asyncio.QueueFull:
                break
        return q

    def unsubscribe(self, q: asyncio.Queue):
        if q in self.subscribers:
            self.subscribers.remove(q)

    def subscriber_count(self) -> int:
        return len(self.subscribers)

event_bus = EventBus()
