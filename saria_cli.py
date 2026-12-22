"""使用同一临时 MCP 会话完成塞雷娅任务预览和一次性确认。"""
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from saria import PHASES


async def main(phase):
    if phase not in PHASES:
        raise ValueError("请指定有效的培养阶段。")
    server = Path(__file__).with_name("server.py").resolve()
    params = StdioServerParameters(command=sys.executable, args=["-E", "-s", "-B", str(server)])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()

        async def call(name, **args):
            res = await client.call_tool(name, args)
            if res.isError:
                raise RuntimeError(res.content[0].text)
            return res.structuredContent or json.loads(res.content[0].text)

        preview = await call("train_saria", phase=phase)
        print(json.dumps(preview, ensure_ascii=False), flush=True)
        token = input("经本人确认后输入本次一次性码，留空退出 > ").strip()
        if not token or token != preview["confirmation"]:
            return
        job = await call("train_saria", phase=phase, confirmation=token)
        print(json.dumps(job, ensure_ascii=False), flush=True)
        last = None
        while True:
            current = (await call("get_status"))["job"]
            if current.get("id") != job["id"]:
                raise RuntimeError("任务已切换，停止跟踪。")
            mark = (current["state"], current.get("progress"))
            if mark != last:
                print(json.dumps(current, ensure_ascii=False), flush=True)
                last = mark
            if current["state"] not in {"starting", "running", "stopping"}:
                break
            await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
