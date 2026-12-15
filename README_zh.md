# mmd-mcp：在后台控制 MikuMikuDance

[English](README.md)

MikuMikuDance（MMD）没有 API，想让它自动干活，通常只能用"操作屏幕"的工具，会占用你的鼠标和键盘。
**mmd-mcp** 是一个 [MCP](https://modelcontextprotocol.io) 服务器。它直接给真正的 MMD 9.32 x64（可搭配
MikuMikuEffect / ray-mmd）的窗口和对话框发送 Windows 消息，让 AI 助手或 Python 脚本在后台完成这些事：
加载模型、动作、镜头、音乐和特效，最后导出视频。整个过程中你可以照常用电脑。

- 不模拟鼠标和键盘，不抢焦点，不会触发 Windows 的"叮"提示音；
- MMD 和它弹出的每个对话框，一出现就被挪到屏幕外；
- 可以同时开多个互不干扰的 MMD（每个助手各用一个）；
- 全机渲染排队，两个 MMD 不会同时抢显卡；
- 长视频自动分段渲染，每段先预热物理，再编码、拼接、合成音频。

仅支持 Windows。**本仓库不包含 MMD、MME、ray-mmd、ffmpeg，也不包含任何模型、动作或音乐**，
详见[借物与第三方软件](#借物与第三方软件)。

## 一键安装
需要：Windows、MikuMikuDance x64（请自行下载）、Python 3.11 以上或 [uv](https://docs.astral.sh/uv/)、
导出 mp4 用的 ffmpeg。MME 和 ray-mmd 可选。

```powershell
git clone https://github.com/cryus-2000/mmd-mcp
cd mmd-mcp
.\install.ps1 -MmdDir "C:\path\to\MikuMikuDanceE_v932x64" -Ffmpeg "C:\path\to\ffmpeg.exe"
```
也可以直接双击 `install.bat`。安装脚本会做这些事：创建 `.venv` 并装好依赖；把 MMD 复制到 `./MMD/`
（如果有 MME 的 dll 和 ray-mmd，也会一并带上）；然后把服务器以 `mmd` 这个名字注册到它找到的每一个客户端：

| 客户端 | 安装脚本做的事 |
|---|---|
| Claude Code | 执行 `claude mcp add -s user mmd ...` |
| Claude Desktop | 在 `%APPDATA%\Claude\claude_desktop_config.json` 里加上 `mcpServers.mmd`（原文件备份为 `.bak`），装完重启 Claude Desktop |
| OpenAI Codex（命令行 / IDE 插件 / 桌面版） | 执行 `codex mcp add mmd ...`；没有 codex 命令时，改为在 `~/.codex/config.toml` 里写入 `[mcp_servers.mmd]` |
| DeepSeek Harness（`dsh`） | 在 `$DSH_HOME\cordis.patch.yml`（默认 `~\.dsh`，对所有 profile 生效）里加一条 `@deepseek-ai/dsh-mcp-client`，之后新开一个 dsh 会话即可 |

可选参数：`-Clients claude-code,claude-desktop,codex,dsh`（默认自动检测）、`-RayDir`、`-Vcodec libx264`
（没有 N 卡时用）、`-Name`，以及用来撤销注册的 `-Uninstall`。

### 手动注册
任何能运行本地 stdio 服务器的 MCP 客户端都能用。Claude Desktop 和大多数客户端用 JSON 配置：
```json
{ "mcpServers": { "mmd": {
    "command": "C:\\path\\to\\mmd-mcp\\.venv\\Scripts\\python.exe",
    "args": ["C:\\path\\to\\mmd-mcp\\server.py"],
    "env": { "MMD_FFMPEG": "C:\\path\\to\\ffmpeg.exe" } } } }
```
Codex（`~/.codex/config.toml`）：
```toml
[mcp_servers.mmd]
command = 'C:\path\to\mmd-mcp\.venv\Scripts\python.exe'
args = ['C:\path\to\mmd-mcp\server.py']
env = { MMD_FFMPEG = 'C:\path\to\ffmpeg.exe' }
```
DeepSeek Harness（`$DSH_HOME\cordis.patch.yml`，和文件里已有的补丁并存，不要整个覆盖）：
```yaml
- insert:
    - id: mcp-mmd
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: mmd
        transport: stdio
        command: 'C:\path\to\mmd-mcp\.venv\Scripts\python.exe'
        args: ['C:\path\to\mmd-mcp\server.py']
        toolCallTimeoutMs: 600000
        env:
          MMD_FFMPEG: 'C:\path\to\ffmpeg.exe'
```
请让它控制 `./MMD/` 里这份专用的 MMD，不要用你平时手动操作的那份。

### 环境变量
| 环境变量 | 默认值 | 作用 |
|---|---|---|
| `MMD_EXE` | `./MMD/MikuMikuDance.exe` | 要控制的 MMD，也是各个实例复制时用的模板 |
| `MMD_FFMPEG` | PATH 里的 `ffmpeg` | 用于 mp4 编码、预览图和音频转换 |
| `MMD_VCODEC` | `h264_nvenc` | ffmpeg 视频编码器；没有 N 卡请改成 `libx264` |
| `MMD_RAY_DIR` | `<MMD 文件夹>/UserFile/ray-mmd` | `mmd_setup_ray` 使用的 ray-mmd 文件夹 |

## 工具和常用流程
1. `mmd_start(instance="a")`：每个实例名在 `instances/` 下对应一份独立的 MMD。
   再次调用会重新连上，MMD 不会因为服务器重启而关闭。
2. `mmd_new`、`mmd_load_model`、`mmd_load_motion(target="<模型名>")`、`mmd_load_motion(target="camera")`、
   `mmd_load_audio`（非 WAV 会自动转换）、`mmd_load_accessory`、`mmd_load_pose`。
3. `mmd_inspect(vmd, model_path=pmx)`：查看动作长度，并列出动作用到、模型里却没有的表情和骨骼
   （这些表情加载后不会生效，也不会报错）。`mmd_inspect(pmx)` 会列出材质编号。
4. `mmd_set_output_size(1080, 1920)`、`mmd_view("axis", false)`、`mmd_set_physics(...)`、`mmd_set_frame`。
5. 特效（MME）：先把工程保存到**纯英文路径**（路径里有中文时 MME 读不了 .emm），然后用
   `mmd_setup_ray(pmm, sky="Sky Night")` 或 `mmd_set_effects([...])`，用 `mmd_effects()` 查看当前分配。
   单独给某块材质指定特效：`{"object": "<模型>", "tab": "MaterialMap", "subset": 10, "fx": "...\\material_skin.fx"}`。
6. `mmd_preview(frame)`：渲染指定的一帧，直接以图片返回。
7. `mmd_render_video("...\\out.mp4", audio_path=wav)` 会返回任务编号，之后用 `mmd_job(id, wait_seconds=600)` 查进度。
   原始 AVI 会按 `max_avi_gb` 自动分段。每段提前 60 帧开始渲染，让物理先稳定下来，
   拼接前再把这些预热帧剪掉，所以段与段之间的物理是连贯的。
8. `mmd_credits("...\\credits.md")`：根据加载过的所有素材生成借物表草稿，附上模型里写的作者信息，
   以及每个素材旁边找到的说明和规约文件。

没有封装成工具的操作，可以用这几个工具直接处理：`mmd_menu_list`、`mmd_menu_command`、`mmd_dialog`
（读取、填写任意对话框并点击按钮）。

## 作为 Python 库使用
```python
from mmdctl import MMD
m = MMD(r"C:\mmd-mcp\MMD\MikuMikuDance.exe"); m.start()
m.button("model_load", r"C:\...\model.pmx")
m.select_target("model"); m.menu("load_motion", r"C:\...\dance.vmd")
m.set_frame(120); m.render_picture(r"C:\out\f120.png")
m.render_avi(r"C:\out\clip.avi", 0, 300, fps=30)
```
`emm.py` 用来读写 MME 的 `.emm` 文件，`mmdfiles.py` 用来读取 VMD/PMX 里的名称和帧范围。

## 原理和踩过的坑
- 菜单项通过 `WM_COMMAND` 编号触发（英文版和日文版的编号相同）。文件对话框用 `WM_SETTEXT` 填入路径，
  再用 `BN_CLICKED` 确认；简单的确定/是弹窗会自动回答，回答了什么会写进返回结果。
- 用 WinEvent 钩子在新窗口画出来之前就把它挪到屏幕外。
- 通过 WMI 启动 MMD，这样服务器重启时 MMD 不会被一起关掉。
- 不要用 *Post* 方式给 MMD 发 `VK_RETURN`/`WM_CHAR`：TranslateMessage 会把它变成 `'\r'`，
  编辑框收到后会发出 Windows 的"叮"。`set_frame` 改用 `SendMessage(WM_KEYDOWN)`。
- MME 在保存工程时写出 `<工程名>.emm`，打开工程时读取它；所以改特效就是改 .emm，然后重新打开工程。
- 不支持编辑时间轴和关键帧，请在别处生成好 VMD 再加载。

开发辅助：`test_client.py steps.json` 会像 MCP 客户端一样通过 stdio 驱动服务器（示例在 `examples/`）；
`soundwatch.py` 会打印 Windows 系统提示音事件。

## 借物与第三方软件
本仓库只包含自己写的代码。以下软件请自行获取，并遵守各自的条款：

| 软件 | 作者 | 用途 | 说明 |
|---|---|---|---|
| MikuMikuDance 9.32 x64 | 樋口優（Yu Higuchi） | 被控制的程序本身 | 不随仓库分发，请从官方渠道下载 |
| MikuMikuEffect（MME）x64 0.37 | 舞力介入P | 特效支持（可选） | 不随仓库分发 |
| ray-mmd 1.5.x | Rui（[ray-cast/ray-mmd](https://github.com/ray-cast/ray-mmd)，MIT） | `mmd_setup_ray`（可选） | 不随仓库分发 |
| FFmpeg | FFmpeg 开发者（LGPL/GPL） | mp4 编码、预览图 | 不随仓库分发，请用你自己的版本 |

Python 依赖：[MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)（MIT）、pywin32（PSF）、
psutil（BSD-3-Clause）；`soundwatch.py` 还会用到可选的 pycaw（MIT）和 comtypes（MIT）。

你加载的模型、动作、镜头和音乐都不属于本项目。请逐个查看它们的规约（很多禁止转载或限制用途），
并在视频里注明借物。`mmd_credits` 可以帮你整理这份清单。

## 许可证
MIT（见 [LICENSE](LICENSE)）。它只覆盖本项目的代码，不包括 MMD、MME、ray-mmd、FFmpeg 和任何素材。
