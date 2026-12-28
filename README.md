> 最新 1.2 工单更新请优先阅读 [UPGRADE_WORK_ORDER.md](UPGRADE_WORK_ORDER.md)：未指定工单可以下载但不上传；工单每次开机/服务重启清空。

# 自动下载工装 Web GUI

采用与动态扭矩工装相同的 Python 标准库 HTTP 服务 + 原生 HTML/CSS/JavaScript + Chromium 信息亭路线。页面固定 1024×600，无 Node.js、前端打包或第三方 Web 框架。

## 首次安装和升级

真实硬件模式需要本地目录 `lygion_devs_py/lydevs_sdk/`。主仓库不再跟踪这 8 个 SDK 源文件。已有设备用 Git 更新前请先在项目外备份该目录，更新后检查文件是否齐全。新安装或文件缺失时，从 [lygion_devs_py](https://github.com/LygionOrganization/lygion_devs_py/tree/8f5d8014dc36362df8c565aed29e5cd4088836e4/lydevs_sdk) 取出 `lydevs_sdk` 目录，放到项目的 `lygion_devs_py/` 下。模拟模式不需要 SDK。

如果上次使用的 PCB 文件已改名、丢失或格式有误，主界面会提示重新选择，工装不会自动归零。选择正确文件后，核对型号、拼版和镜像号，确认运动范围安全，再点「校准」并确认归零。程序会记住新文件名。镜像号支持 0～9999，0 显示并发送为 `0000`。

## Windows 开发与运行

```powershell
python -m pip install -r requirements.txt
python ui_server.py --simulate
```

模拟模式不打开串口、不归零、不烧录、不关闭电脑。每 13 块模拟一块失败，用于验证定位流程。界面顶部明确显示“模拟模式”。访问 http://127.0.0.1:8766，浏览器缩放设为 100%。

真实运行：

```powershell
python ui_server.py
```

真实运行先检测配置中的两个串口是否存在，再打开工装串口、加载默认 PCB 并初始化下载器；全部通过后执行 `back_to_zero()` 并点亮十字激光。缺少任一串口时不执行归零、不允许下载，仍可输入密码进入设置。首次执行前需确保工装可进行归零运动。初始化错误显示在页面中，修复后点“重新初始化工装”。刷新网页不会重复归零。

默认监听 `0.0.0.0:8766`，同局域网电脑可访问 `http://工装IP:8766`。仅本机访问可用 `--host 127.0.0.1`；不自动打开浏览器使用 `--no-browser`。这是可信工装局域网服务，不要将端口暴露到公网。

原 `download_fixture_base_ctrl.py` 改为显式 `fixture_init()` 打开串口，导入不打开硬件；其它直接调用它的脚本也应先调用该函数。

## 主界面

- 顶部显示运行服务的设备 IPv4 地址，每 10 秒刷新；有线和无线同时连接时显示多个地址，没有地址时显示“未连接局域网”。地址取自树莓派自身，与访问网页的电脑 IP 无关，也不需要互联网连接。

- 工作区右上 PCB 型号按钮已加宽，显示包含 `.json` 的完整文件名，较长名称自动换行。点击后打开宽版选择弹窗，文件名按数字自然升序排列（例如 `2`、`10`、`0160`，名称中后续数字段也按数值比较）。列表支持触屏上下滑动、上一页/下一页按钮，以及按文件名搜索；显示当前匹配数量和总数，长文件名换行显示。选择后调用 `load_pcb_panelization()` 并原子保存 `config.json` 的 `last_selected_pcb_model`。文件名使用 `pcb/*.json` 的 stem；JSON 中的 `download_index: 52` 自动转为镜像 `0052`。
- `[8,5]` 为 5 列、8 行：X 向下递增、Y 向右递增，左上 `[0,0]`，右下 `[7,4]`。屏幕布局不改变运动坐标和原有下载顺序。较大的拼版在固定区域内滚动，避免触控格子无限缩小。
- “开始下载”调用 `all_download(progress_callback=...)`，按原有逐行顺序烧录。显示待下载、正在下载、绿色成功、红色失败。
- 全批完成后先将 Z 移到 `human_operate_Z` 并等停，再同步移动 XY 到 `human_operate_XY`；这些值直接使用 step，不换算 mm。
- 失败数量以大面积红色弹窗显示，轻触任意位置关闭。点红色 PCB 会点亮激光并调用 `cursor_move_to_pcb(x,y)`，定位时先把 Z 升至 `human_operate_Z`（当前 8000 step）并等停，之后只移动 XY，Z 始终保持该高度；完成定位才变成橙色；橙色仅表示定位过，不代表下载成功，也不能自动确认是否已经贴好标签。可重复点橙色板重新定位。
- “停止”按钮只设置停止标志：完成当前 PCB 并记录结果后，不再开始下一块；先将 Z 升至 `human_operate_Z`（8000 step），使用原有 `waiting_for_stop()` 等待停止，再同步移动 XY 到 `human_operate_XY`（[1000,1000] step）。等待停止发生通信异常或超时时，不发送 XY 返回指令；不再额外读取单轴位置或判断电机状态码。停止过程中保持忙碌状态，所有动作由同一工作线程顺序执行。
- 校准、定位过程中点击停止，会等当前操作完成再退回；空闲时点击停止直接退回。已完成的 PCB 结果保留，未开始的保持待下载；再次开始会启动新批次。
- 运行过程中禁止再次开始、切换 PCB、定位和关机；后台也执行互锁，多个浏览器共享同一状态。
- 顶栏“校准”按钮先弹出确认框，确认后执行归零并重新初始化下载器；取消不触发运动。运行期间禁止校准，错误后的“重新初始化工装”也需要确认。开机自动初始化流程不受影响。
- 设置密码读取 `config.json` 中的 `password`（请保持字符串，以保留开头的 0）。带触屏数字键盘，也可用 PC 键盘。设置页提供 USB 串口识别与三点坐标校准；密码由后台校验，不返回前端。
- 点击关机后弹出确认。真实模式确认会关闭运行后端的 Windows PC 或树莓派；远程浏览器不会关闭自己所在的电脑。模拟模式只验证操作，不关机。

## 设置页面

输入密码后进入设置，界面固定为 1024×600。

### 获取 USB 设备

1. 点击“获取 USB 设备”。程序关闭已有串口连接并禁用下载。
2. 按提示断开工装和下载器，点击“下一步”，记录当前串口列表。
3. 只连接工装，点击“下一步”，将唯一新增串口识别为工装。
4. 保持工装连接，再连接下载器，点击“识别并保存”，将唯一新增串口识别为下载器。两个名称一起保存到 `config.json`，其它配置不变。
5. 点击“归零初始化”，确认后初始化设备。成功后才允许开始下载或坐标校准。

没有新增设备、同时新增多个设备或之前的设备断开时，停留在原步骤，提示重试，不覆盖配置。取消识别不修改配置。模拟模式使用模拟串口演示上述流程，不检测真实 USB。

### 三点坐标校准

- A、B 校准点分别对应 `config.json` 的 `reference_point_A_steps` 和 `reference_point_B_steps`；第一块 PCB 对应当前型号 JSON 的 `first_pcb_position_steps`。
- 点击“定位并校准”，先将 Z 移到 `safe_moving_Z` 并用原有函数等待停止，再移动 XY 到保存的位置。不会自动下降到旧的 Z 坐标。
- 默认微调 10 step，也可选择粗调 100 step。每次点击 X/Y/Z 的正负按钮只移动一次，界面显示本次校准的指令坐标，以定位目标为基准，每次只累加选定的增量；不使用电机反馈位置重算目标。指令发送或等待失败后必须重新定位。保存使用同一份指令坐标。
- “保存坐标”记录调整后的 XYZ，再将 Z 移回 `safe_moving_Z` 并保存文件；新坐标立即在程序中生效。“放弃修改”只抬 Z，不写文件，也不自动返回旧的低位。
- 兼容原有只有两个元素的第一块 PCB step 坐标，保存后记录 `[X,Y,Z]`。没有 step 字段时，根据已有毫米坐标与 A 点换算初始 XY，保存时补充字段。第一块 PCB 的毫米坐标严格按以下公式同步更新，不增加旋转或激光偏移：

```python
first_pcb_position_mm[0] = (first_pcb_position_steps[0] - reference_point_A_steps[0]) / MM_2_STEPS
first_pcb_position_mm[1] = (first_pcb_position_steps[1] - reference_point_A_steps[1]) / MM_2_STEPS
```

校准未保存或放弃前，不允许开始下载、切换 PCB、再次归零或关机。刷新网页不会退出后台校准，重新输入设置密码后可继续操作。修改接口也在后台验证设置密码会话。

## 配置

通过设置页的 USB 向导更新 `fixture_com_port` 和 `downloader_com_port`。Windows 保存 `COMxx`，树莓派保存系统枚举的串口设备名（例如 `/dev/ttyUSB0` 或 `/dev/ttyACM0`）；如果系统重新分配了名称，可重新运行向导。

```json
"human_operate_XY": [1000, 1000],
"human_operate_Z": 8000,
"password": "0106",
"downloader_poll_interval": 0.2,
"contact_settle_seconds": 0.2
```

`motion_timeout` 可选，默认 60 秒，用于限制单次等待电机停止；归零的最长单段时间超过此值时需要相应增大。通讯错误或运动超时会中止任务并要求重新初始化，不继续发下一步运动指令。网页不代替工装的物理急停。

## 树莓派开机启动

使用带桌面的 Raspberry Pi OS，将整个项目放到固定目录，例如 `/home/pi/auto_download`（用户名按实际修改）。不需要复制 Windows 的 `venv`。

```bash
sudo apt update
sudo apt install python3-venv python3-tk chromium curl network-manager polkitd
cd ~/auto_download
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

`python3-tk` 用于现有 XW16Proserial.py 的 Tkinter 导入；Web 页面本身不需要 Tk 窗口。先修改串口配置，并以 `venv/bin/python ui_server.py --simulate --no-browser` 验证浏览器画面，退出后再配置真实服务。

```bash
sudo bash deploy/install-pi.sh "$USER"
```

安装脚本创建 systemd 后台服务、桌面 autostart、仅允许 poweroff 的 sudo 规则，以及指定用户配置 Wi-Fi 所需的 NetworkManager polkit 规则，只启用下次启动，不立即启动工装、不重启系统。确认目录归桌面用户所有且 config.json 可写。系统配置中开启“桌面自动登录”，显示分辨率设为 1024×600、显示缩放及浏览器缩放均为 100%，关闭屏幕空闲息屏。随后重启，后端会自动归零、初始化下载器，桌面自动打开 Chromium 信息亭。

```bash
sudo systemctl status auto-download
journalctl -u auto-download -f
# 手动启动 / 重启都会触发实际归零：
sudo systemctl start auto-download
sudo systemctl restart auto-download
```

信息亭使用专用浏览器 profile，不关闭其它 Chromium 窗口。服务采用 `Restart=no`，避免进程崩溃后反复自动归零。修改位置、密码或其它静态 config 配置后重启服务生效；PCB 型号选择即时生效。

## 文件与验证

### Windows 批量同步 PCB 文件

将整个 `windows_pcb_sync/` 文件夹复制到管理员的 Windows 10/11 电脑。在其中的 `pcb/` 放入需要同步的 `xxx.json`，编辑 `ip.json` 的 `ip` 数组，填入各台树莓派 GUI 顶部显示的地址，再双击 `sync.bat`。可添加几十台工装，按顺序同步；离线设备快速跳过，结束后在工具目录生成每台设备的 `sync-result.json` 汇总报告。Windows 使用自带 PowerShell，无须安装额外运行环境。详细说明见 [Windows 工具说明](windows_pcb_sync/README.md)。

树莓派须运行包含 `lan_tools.py` 的新版 GUI 服务，默认端口 8766。上传直接复用该服务，无须安装共享服务或输入设置密码。只新增文件，同名文件跳过；并发上传也不替换旧文件。同步后重新打开型号列表即可使用。现有型号、校准数据和当前下载任务不受导入影响。

### 树莓派一键配置局域网共享

在项目最终安装目录执行（使用实际桌面用户名）：

```bash
cd ~/auto_download
sudo bash deploy/share-pi.sh "$USER"
```

脚本安装 Samba，将脚本所在项目目录共享为 `auto_download`，启用开机启动，并提示设置共享密码。首次安装需能访问系统 apt 软件源；后续文件共享不需要互联网。指定用户必须对项目目录有读写权限，脚本不会递归修改已有文件权限。脚本会备份原 Samba 配置，重复运行更新同名共享，保留其他共享。

在 Windows 资源管理器地址栏输入 `\\树莓派IP\auto_download`，使用脚本指定的树莓派用户名和刚设置的共享密码登录。可勾选记住凭据。共享覆盖整个项目目录，文件访问权限与该树莓派用户一致；Windows 手动复制的覆盖行为由资源管理器决定，自动“同名不覆盖”仅由上述批量同步工具保证。

使用用户名/密码兼容 Windows 默认共享策略，无须启用 SMB1 或匿名来宾访问。若树莓派另有防火墙，允许局域网 TCP 445（共享）及 8766（GUI/同步）。运行共享脚本只重启 Samba，不启动或重启工装服务。

新增功能验证：`python -m unittest -v test_lan_tools.py`，包含 HTTP 接口、并发同名上传、文件名检查、IP 枚举，以及 Windows 上真实 PowerShell 客户端的重复同步。

- `ui_server.py`：HTTP API、密码验证、启动入口。
- `fixture_service.py`：状态、任务互锁、文件选择、模拟工装。
- `ui/`：固定尺寸界面、弹窗、状态轮询（250 ms）。
- `download_fixture_base_ctrl.py`：真实工装运动与下载、进度回调。
- `deploy/`：树莓派部署脚本。

```powershell
python -m unittest -v test_download_integration.py test_gui.py test_stop.py
```

测试使用模拟串口 / 工装和临时配置目录，不触发真实运动或关机。

## 失败自动重试

`config.json` 增加 `"retry_times": 3`，表示首次失败后的额外重试次数，最多烧录 4 次；设为 0 禁用重试，旧配置省略此项也默认 3 次。

重试在 `single_download()` 的失败分支内执行，只移动 Z：抬至 `safe_moving_Z` → 等待停止 → 准备下载器 → 下压至原烧录高度 → 等待停止 → 烧录。准备失败不下压且占用一次重试；成功立即退出，最终失败只登记一次，然后按原流程继续。停止请求跳过后续重试；运动通信错误、等待超时或重试高度不合法会中止任务。首次准备失败仍保持原逻辑，不移动、不重试。

## 更新已安装的树莓派程序

1. 等当前任务结束、工装停止后执行 `sudo systemctl stop auto-download`。
2. 将新代码覆盖到原安装目录。保留树莓派现有 `venv/`、`config.json` 和 `pcb/` 中的实际串口、校准及型号数据；在现有 `config.json` 中增加 `"retry_times": 3`。
3. GUI 固定为 1024×600；当前 DSI 屏幕已是该分辨率、100% 缩放和 180° 旋转，保持系统显示设置即可。更新 `deploy/start-kiosk.sh` 后执行 `sudo reboot`。重启后原有服务及桌面自启动会加载原目录中的新程序，无须重新安装自启动。

后续只更新程序且不改目录时，可用 `sudo systemctl start auto-download` 启动已停止的服务（未停止时用 `sudo systemctl restart auto-download`），再在信息亭按 Ctrl+Shift+R 强制刷新页面。启动服务会执行实际归零，先确认运动区域安全。只有修改 systemd 服务文件才需要 `sudo systemctl daemon-reload`；移动项目目录则需在新目录重新运行安装脚本。

重试回归测试：`python -m unittest -v test_retry`。

## 批量稳定性测试

进入设置页，点击“批量测试”，输入完整拼版次数（默认 5），点击“开始测试”。使用当前型号、当前拼版和现有 `all_download()` 完整流程；每轮包括原有单板失败重试，以及最终抬 Z、移动 XY 到 `human_operate` 位置并等待停止，然后自动开始下一轮，不等待换板，不重新归零。

窗口显示当前轮次、已完成整板数、已完成 PCB 数、累计成功/失败、用时及失败率。统计单位为每轮每块 PCB 的最终结果，失败率 = 累计失败 ÷ 累计已完成 PCB × 100%；内部重试不重复计数。普通烧录失败不会打断后续轮次或弹出逐板处理提示；运动等异常会中止测试并要求重新初始化。

“停止测试”复用原有停止操作，当前烧录结束后返回人工操作位置，不再开始下一轮；保留部分统计，未执行的 PCB 不计失败。完成整板数仅在整板下载和返回人工操作位均结束后增加。运行期间不能切换型号或进行其它运动操作，关闭测试窗口不会停止测试。刷新页面后可重新进入设置查看进度；统计保存在后台内存，下一次测试或重启服务后清除。

验证：`python -m unittest test_endurance test_retry test_download_integration test_gui test_stop test_settings`；`python verify_gui_browser.py` 包含 1024×600 下连续 5 轮模拟测试及停止检查。

PCB 选择界面验证：`python verify_pcb_picker.py`（需要 Playwright 和 Edge），使用临时目录中的 1001 个文件验证自然排序、完整长文件名、搜索、触屏滑动不误选和翻页。

## 2026-12-28 更新

[fixture_service.py](D:/github/auto_download/fixture_service.py)
[ui_server.py](D:/github/auto_download/ui_server.py)
[ui/app.js](D:/github/auto_download/ui/app.js)
[ui/index.html](D:/github/auto_download/ui/index.html)
[ui/styles.css](D:/github/auto_download/ui/styles.css)

## 2026-09-27 更新

飞特 Logo、触屏 Wi-Fi、工装 SN / 服务器设置、完整拼版结果上传和断网补传已加入。升级方法见 [UPGRADE_20260927.md](UPGRADE_20260927.md)。
