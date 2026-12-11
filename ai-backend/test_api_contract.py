"""接口契约回归测试：校验公开认证接口与全部 API 的 (path, method)。

契约快照 api_contract.json 记录当前预期的公开接口。
"""
import json
import unittest
from pathlib import Path

from api_gateway import app

CONTRACT_PATH = Path(__file__).resolve().parent / "api_contract.json"


class ApiContractTests(unittest.TestCase):
    def test_all_original_operations_still_exist(self):
        contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["operations"]
        expected = {
            (item["path"], tuple(item["methods"])) for item in contract
        }
        # 滑动拼图人机验证改造后新增的两个公开接口。契约快照记录的是
        # "原有接口"，新接口在测试侧显式纳入白名单，避免误报契约漂移。
        expected.update({
            ("/v1/auth/slide-config", ("GET",)),
            ("/v1/auth/slide-verify", ("POST",)),
            # AI 实用工具箱：摘要 / 翻译
            ("/v1/tools/summary", ("POST",)),
            ("/v1/tools/translate", ("POST",)),
            # OCR 识别接口
            ("/v1/ocr", ("POST",)),
            # 用户自助改密码（改成功后旧 token 立即失效）
            ("/v1/auth/password", ("POST",)),
            # 关注系统：关注 / 取关 / 用户公开名片
            ("/v1/forum/follow/{user_id}", ("POST",)),
            ("/v1/forum/unfollow/{user_id}", ("DELETE",)),
            ("/v1/forum/users/{user_id}", ("GET",)),
        })
        schema = app.openapi()
        actual = {
            (path, tuple(sorted(method.upper() for method in operations)))
            for path, operations in schema["paths"].items()
        }
        self.assertEqual(expected - actual, set(), "重构后丢失了原有接口")
        self.assertEqual(actual - expected, set(), "重构后出现了契约外的新接口")

    def test_expected_route_count(self):
        schema = app.openapi()
        operations = sum(len(ops) for ops in schema["paths"].values())
        self.assertEqual(operations, 103)  # 100 + 关注/取关/用户名片 3 个论坛端点


if __name__ == "__main__":
    unittest.main()
