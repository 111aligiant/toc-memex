# 桌面版打包（v0.3.0 Desktop Beta）

目标：用户拿到 `TocMemex-Setup.exe`，双击安装、双击启动，不需要 Python、Node.js 或任何命令行。

## 产物结构

```
TocMemex.exe        窗口版（pywebview + WebView2），无控制台
TocMemexCLI.exe     控制台版：入库子进程、MCP、curator、CLI
_internal/          Python 运行时、依赖、app/web_dist、vendor
```

两个 exe 共用一个 `_internal`，原因见 `packaging/tocmemex.spec` 顶部注释：入库在**脱离父进程的子进程**里跑，
窗口版 exe 没有可用的 stdio，所以子进程和 MCP 客户端用 `TocMemexCLI.exe`。

## 数据目录

| 运行方式 | 知识库位置 |
|---|---|
| 源码仓库 | `./data`（与 README、start-web.bat 一致） |
| 打包版 | `%LOCALAPPDATA%\TocMemex`（`TOCMEMEX_HOME` 可覆盖） |

程序目录（Program Files）只读；升级、重装、卸载都不会动知识库。设置页「数据管理」显示实际路径、占用空间、
备份列表，并提供「打开目录」「立即备份」「复制 MCP 命令」。

## 构建

```powershell
# 1. 依赖
uv pip install --python .venv\Scripts\python.exe -e ".[desktop,build]"

# 2. 前端（产物进 app/web_dist，随后被 PyInstaller 收进 _internal）
python scripts/build_web_dist.py

# 3. 打包（onedir）
.venv\Scripts\pyinstaller.exe packaging\tocmemex.spec --noconfirm
# -> dist\TocMemex\

# 4. 安装包（可选，需要 Inno Setup 6）
ISCC.exe packaging\tocmemex.iss
# -> packaging\output\TocMemex-Setup-0.3.0.exe
```

不要用 onefile：每个入库子进程都会重新解压整个包，且窗口版 exe 无法作为子进程复用。

## 诊断

```
TocMemex.exe --self-check      # 打印版本、安装目录、数据目录、WebView2、前端产物
```

输出 JSON 并退出（不开窗口、不起服务）。窗口版没有控制台，所以启动器还把日志写到
`<数据目录>\logs\tocmemex.log`（2 MB × 3 份轮转），启动失败的对话框会直接给出这个路径。

## 启动器负责的事（原 start-web.bat 的职责）

- 首次运行自动建库并写入默认命名空间（`web_api.ensure_library` + `db.seed_namespaces`）；
- 启动前备份（保留 3 份，失败不阻塞启动）；
- 单实例：同一知识库用命名互斥量 + `/api/health` 探测，第二次启动只聚焦已有窗口；
- 端口被别的程序占用时自动换下一个空闲端口；被自己的旧实例占用则复用；
- 启动失败弹可读对话框（含数据库与日志路径），而不是闪退；
- 关窗口即退出服务；已脱离的入库子进程会自己跑完。

## 验收清单

在干净的 Windows 11（未装 Python / Node）上：

1. 安装后双击桌面图标 → 出现窗口，概览页可用；
2. 上传一份带文本层的 PDF → 解析队列推进到「就绪」，可检索、可阅读；
3. 关闭窗口再启动 → 第二次只聚焦窗口，不出现第二个服务；
4. 设置 → 数据管理 → 显示 `%LOCALAPPDATA%\TocMemex`、可打开目录、可立即备份；
5. 卸载程序后重装 → 知识库仍在，文档可检索；
6. MCP 客户端用「数据管理」里复制的命令接入 → 工具列表可用，`ingest_path` 不弹黑窗。

## 已知限制（v0.3.0）

- 无自动更新；新版本覆盖安装即可，知识库不受影响。
- 无系统托盘：关窗口即退出服务；已脱离的入库子进程会自己跑完。
- WebView2 缺失时窗口打不开（Win11 与现行 Win10 自带）；安装器不做运行时检测，
  用 `--self-check` 可确认。
- 仅 x64 Windows 10/11。

## 打包时的两个坑

- **不要在 `dist\TocMemex\` 还在运行时重新打包。** 残留的 `TocMemex.exe` 会锁住
  `_internal`，PyInstaller 的 COLLECT 步骤静默丢文件，最后得到一个只有
  `base_library.zip` 的“成功”构建。打包前先
  `Get-Process TocMemex,TocMemexCLI | Stop-Process -Force`。
- **前端产物要先进包。** `scripts/build_web_dist.py` 把 `web/dist` 复制到
  `app/web_dist`；跳过这一步，窗口打开后是空白页（API 正常，页面 404）。
