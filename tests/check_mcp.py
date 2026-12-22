"""通过真实 stdio 握手检查工具和预览，不提交任何任务，不保存图像。"""

import asyncio
import base64
import io
from pathlib import Path
import sys
import json
import tomllib
from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    params = StdioServerParameters(
        command=sys.executable, args=["-E", "-s", "-B", str(ROOT / "server.py")]
    )
    if "--registered" in sys.argv:
        config = tomllib.loads((Path.home() / ".codex/config.toml").read_text("utf-8"))
        entry = config["mcp_servers"]["maa_pc"]
        assert Path(entry["command"]) == Path(sys.executable) and entry["args"] == params.args
        params = StdioServerParameters(command=entry["command"], args=entry["args"])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()
        names = {t.name for t in (await client.list_tools()).tools}
        test_cases = {
            "start_fight": {"stage": "1-7", "times": 5},
            "manage_base": {},
            "auto_recruit": {},
            "collect_rewards": {},
            "get_inventory": {},
            "get_operators": {},
            "train_saria": {"phase": "inspect"},
        }
        extra = {
            "create_task",
            "list_tasks",
            "get_task_detail",
            "update_task_status",
            "get_task_memory",
            "update_task_memory",
            "get_task_screenshot",
            "list_task_screenshots",
            "get_resource_usage",
            "cleanup_resources",
        }
        assert (
            names
            == set(test_cases)
            | {"get_status", "connect_game", "get_screenshot", "stop_task"}
            | extra
        )
        print("tools", sorted(names), flush=True)

        async def call(name, args=None):
            res = await client.call_tool(name, args or {})
            if res.isError:
                raise RuntimeError(str(res.content)[:400])
            return res

        def data(res):
            return res.structuredContent or json.loads(res.content[0].text)

        initial = data(await call("get_status"))
        print(
            "desktop",
            initial["desktop_open"],
            "admin",
            initial["admin"],
            "job",
            initial["job"]["state"],
        )
        for name, args in test_cases.items():
            assert data(await call(name, args))["state"] == "preview"
        print("previews", len(test_cases), flush=True)
        print("resources", data(await call("get_resource_usage")))
        assert data(await call("cleanup_resources"))["preview"]
        assert "tasks" in data(await call("list_tasks"))
        if "--live" in sys.argv:
            print(data(await call("connect_game")), flush=True)
            for _ in range(2):
                frame = (await call("get_screenshot")).content[0]
                with Image.open(io.BytesIO(base64.b64decode(frame.data))) as pic:
                    print("valid image", pic.format, pic.size)
                    pic.verify()
            assert data(await call("get_status"))["verified_in_session"]
        print("OK", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
