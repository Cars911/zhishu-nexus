"""测试进程级的环境准备（pytest 在导入用例前就会加载本文件）。

全局限流中间件现在真的挂在 ``api_gateway`` 上了（此前从未注册，是个历史 bug）。
整套用例会打几千次 ``TestClient`` 请求，IP 都是 ``testclient``/``127.0.0.1``，
按默认 60 次/分 会被自己的测试打成 429。所以这里**把阈值顶大而不是关掉开关**：
开关关掉等于不测这层中间件，限量放大则能继续覆盖它的正常路径。

要测拒绝行为的用例（``tests/test_rate_limit_asgi.py``）自己构造小额度
``QuotaService`` 实例，不受这里影响。
"""
import os

os.environ.setdefault("RATE_LIMIT_ENABLED", "1")
os.environ.setdefault("RATE_LIMIT_IP_PER_MINUTE", "1000000")
os.environ.setdefault("RATE_LIMIT_IP_WINDOW_SECONDS", "60")
os.environ.setdefault("QUOTA_DAILY_TOKEN_LIMIT", "1000000000")
# 用例不碰真实配额库：内存后端，随进程消失
os.environ.setdefault("QUOTA_BACKEND", "memory")
# 用例不许碰生产库：ai-backend 根目录下的 test_*.py 会打「真 app + dependency_overrides」，
# 那条路径会走 database.add_conversation 落库（2026-11-23 因此往真实库里写进 726 条
# user_id='tester' 的假会话）。给整套用例一个临时库，需要自己的库的用例照样可以
# monkeypatch database.DB_PATH。
os.environ.setdefault(
    "NEXUS_DB_PATH",
    os.path.join(os.path.dirname(__file__), ".pytest_tmp_shared", "ai_gateway.db"),
)
os.environ.setdefault("QUOTA_SQLITE_PATH", os.path.join(os.path.dirname(__file__), ".pytest_tmp_quota", "quota.db"))
# 词面索引是可选旁路：默认关掉，免得起一次真库查询把用例变成依赖本机数据；
# 需要测这条通道的用例自己用 PAST_MEMORY_FTS_PATH 指到 tmp（见 tests/test_lexical_index.py）。
os.environ.setdefault("PAST_MEMORY_LEXICAL_INDEX", "0")
os.environ.setdefault(
    "PAST_MEMORY_FTS_PATH",
    os.path.join(os.path.dirname(__file__), ".pytest_tmp_quota", "past_memory_fts.db"),
)
