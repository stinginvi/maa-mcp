"""隔离的 MCP 跨进程回归测试。仅使用合成图片和预览，不连接游戏。"""

import base64
from contextlib import asynccontextmanager
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from database import Store
import screenshot_manager

ROOT = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def session(folder):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-E", "-s", "-B", str(folder / "server.py")],
        cwd=str(folder),
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        await client.initialize()

        async def call(tool, **kwargs):
            result = await client.call_tool(tool, kwargs)
            if result.isError:
                raise AssertionError(result.content)
            first = result.content[0]
            if first.type == "image":
                return first
            return result.structuredContent or json.loads(first.text)

        yield call


class Sessions(IsolatedAsyncioTestCase):
    async def test_restart_and_recall(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for source in [*ROOT.glob("*.py"), ROOT / "config.toml"]:
                shutil.copyfile(source, folder / source.name)
            async with session(folder) as call:
                task = await call(
                    "create_task", name="培养塞雷娅", target="测试目标", account="测试"
                )
                key = task["id"]
                await call("update_task_memory", task_id=key, category="todo", content="核对等级")
                preview = await call("start_fight", task_id=key, stage="1-7")
                self.assertEqual(preview["state"], "preview")
                self.assertEqual(preview["account"], "测试")
                await call("update_task_status", task_id=key, state="paused")

            buffer = BytesIO()
            Image.new("RGB", (8, 8), "blue").save(buffer, "PNG")
            db = Store(folder)
            db.config["storage"]["minimum_free_space_mb"] = 0
            shot = screenshot_manager.save(key, buffer.getvalue(), "initial", db=db)

            async with session(folder) as call:
                detail = await call("get_task_detail", task_id=key)
                self.assertEqual(detail["state"], "paused")
                self.assertEqual(detail["steps"], [])
                memory = await call("get_task_memory", task_id=key, search="等级")
                self.assertEqual(memory["entries"][0]["content"], "核对等级")
                shots = await call("list_task_screenshots", task_id=key)
                self.assertEqual(shots["images"][0]["id"], shot)
                frame = await call("get_task_screenshot", task_id=key, screenshot_id=shot)
                self.assertEqual(base64.b64decode(frame.data), buffer.getvalue())
                self.assertEqual((await call("cleanup_resources"))["count"], 0)
                resumed = await call("update_task_status", task_id=key, state="pending")
                self.assertEqual(resumed["state"], "pending")
                self.assertEqual((await call("get_status"))["job"]["state"], "idle")
