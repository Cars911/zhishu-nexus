"""作文生成的接口契约。

这里**故意不挂真实 ``api_gateway``**：那条路要经过限流中间件、配额、记忆写入、
数据库落库，一个根目录用例去驱动整条链路，会让「跑全量」变成依赖全局状态
（2026-11-28 出现过：单独跑 1.3 秒，全量跑到这里卡死几十秒到几十分钟）。
路由是否注册在真 app 上由 ``test_api_contract.py`` 负责，这里只测这个端点的行为。
"""

import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_current_user
from routers import homework


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(homework.router)
    app.dependency_overrides[get_current_user] = lambda: {"username": "essay-tester", "uid": "", "role": "user"}
    return TestClient(app)


class EssayApiTests(unittest.TestCase):
    def setUp(self):
        self.client = _client()
        # 不记账、不落库：本用例只关心响应体形状，副作用由各自模块的用例覆盖。
        self._patches = [
            patch("routers.homework.llm_billing.bill_llm_call", return_value=0),
            patch("routers.homework.database.add_conversation", return_value=1),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()

    def test_generate_essay_requires_topic(self):
        response = self.client.post("/v1/essay/generate", json={"topic": "", "style": "议论文"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("题目", response.json()["detail"])

    def test_generate_essay_success(self):
        with patch("routers.homework._deepseek_chat", return_value={"reply": "这是作文正文内容"}):
            response = self.client.post(
                "/v1/essay/generate",
                json={"topic": "环境保护的重要性", "style": "议论文", "length": 400},
            )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertIn("content", payload)
        self.assertTrue(payload["content"])


if __name__ == "__main__":
    unittest.main()
