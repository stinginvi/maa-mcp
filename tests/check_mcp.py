"""通过真实 stdio 握手检查工具和预览，不提交任何任务，不保存图像。

--registered [客户端]  读取本机 MCP 客户端里登记的 maa_pc 配置并改用该配置握手。
                       客户端可选 codex、claude、cursor、workbuddy、generic（读取环境变量
                       MAA_MCP_CONFIG 指向的 JSON 文件）；省略时依次探测，取第一个把
                       maa_pc 指向当前解释器和 server.py 的登记。
"""

import asyncio
import base64
import io
import os
from pathlib import Path
import sys
import json
import tomllib
from PIL import Image
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = ("codex", "claude", "cursor", "workbuddy", "generic")


def _read_toml(path):
    try:
        return tomllib.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _read_json(path):
    try:
        data = json.loads(path.read_text("utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _servers(value):
    return value if isinstance(value, dict) else {}


def client_servers(name):
    """返回该客户端登记的 mcpServers / mcp_servers 字典，读不到时返回空字典。"""
    home = Path.home()
    if name == "codex":
        return _servers(_read_toml(home / ".codex" / "config.toml").get("mcp_servers"))
    if name == "claude":
        return _servers(_read_json(home / ".claude.json").get("mcpServers")) or _servers(
            _read_json(ROOT / ".mcp.json").get("mcpServers")
        )
    if name == "cursor":
        return _servers(_read_json(home / ".cursor" / "mcp.json").get("mcpServers"))
    if name == "workbuddy":
        return _servers(_read_json(home / ".workbuddy" / "mcp.json").get("mcpServers"))
    if name == "generic":
        target = os.environ.get("MAA_MCP_CONFIG", "")
        return _servers(_read_json(Path(target)).get("mcpServers")) if target else {}
    raise SystemExit(f"未知客户端 {name!r}，可选：{'、'.join(CLIENTS)}")


def expected_args():
    return ["-E", "-s", "-B", str(ROOT / "server.py")]


def same_target(entry):
    """登记的 command / args 是否就是当前解释器和本仓库的 server.py。"""
    command, args = entry.get("command"), entry.get("args")
    if not isinstance(command, str) or not isinstance(args, list) or len(args) != 4:
        return False
    return (
        args[:3] == ["-E", "-s", "-B"]
        and os.path.normcase(str(Path(command))) == os.path.normcase(sys.executable)
        and os.path.normcase(str(Path(str(args[3])))) == os.path.normcase(str(ROOT / "server.py"))
    )


def registered(argv):
    """按 --registered [客户端] 返回 (客户端名, 条目)；未指定客户端时自动探测。"""
    wanted = None
    for index, item in enumerate(argv):
        if item.startswith("--registered="):
            wanted = item.split("=", 1)[1]
        elif item == "--registered" and index + 1 < len(argv) and not argv[index + 1].startswith("--"):
            wanted = argv[index + 1]
    if wanted:
        entry = client_servers(wanted).get("maa_pc")
        if not isinstance(entry, dict):
            raise SystemExit(f"{wanted} 的配置里没有登记 maa_pc。")
        return wanted, entry
    for name in CLIENTS:
        entry = client_servers(name).get("maa_pc")
        if isinstance(entry, dict) and same_target(entry):
            return name, entry
    raise SystemExit(
        "未找到指向当前解释器和 server.py 的 maa_pc 登记；"
        f"可用 --registered {'|'.join(CLIENTS)} 指定客户端。"
    )


async def main():
    params = StdioServerParameters(command=sys.executable, args=expected_args())
    if any(item == "--registered" or item.startswith("--registered=") for item in sys.argv[1:]):
        name, entry = registered(sys.argv)
        if not same_target(entry):
            raise SystemExit(f"{name} 中登记的 maa_pc 未指向当前解释器和 server.py：{entry}")
        params = StdioServerParameters(command=entry["command"], args=[str(a) for a in entry["args"]])
        print("registered", name, flush=True)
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
