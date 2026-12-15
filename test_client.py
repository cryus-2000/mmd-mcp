"""Drive server.py over stdio like Claude would. usage: test_client.py steps.json
A step ["mmd_job", {"job_id": "LAST", ...}] refers to the last render job started."""
import asyncio, json, os, sys, base64
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = os.path.dirname(os.path.abspath(__file__))
TRUNC = int(os.environ.get("TRUNC", "1500"))


async def main():
    steps = json.load(open(sys.argv[1], encoding="utf-8-sig"))
    params = StdioServerParameters(command=sys.executable, args=[os.path.join(HERE, "server.py")], env=dict(os.environ))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", [t.name for t in tools.tools], flush=True)
            job = None
            for name, args in steps:
                if args.get("job_id") == "LAST":
                    args = dict(args, job_id=job)
                res = await s.call_tool(name, args)
                for c in res.content:
                    if c.type == "text":
                        if name == "mmd_render_video" and not res.is_error:
                            job = json.loads(c.text)["job_id"]
                        print(f"== {name} {'ERR' if res.is_error else ''}\n{c.text[:TRUNC]}", flush=True)
                    elif c.type == "image":
                        p = os.path.join(HERE, "out", f"client_{name}_{args.get('frame', '')}.jpg")
                        open(p, "wb").write(base64.b64decode(c.data))
                        print("== image ->", p, flush=True)

asyncio.run(main())
