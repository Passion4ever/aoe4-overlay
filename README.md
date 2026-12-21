# AoE4 Overlay · 对局信息悬浮横幅

《帝国时代 4》桌面悬浮横幅：开局自动在屏幕顶部显示**双方玩家**的国旗、文明、段位、评分、战绩、常用文明，以及地图与模式。透明、置顶、点击穿透，不挡游戏操作。

## 功能

- **对局横幅**：双方队伍并排显示 国旗 / 文明 / 段位徽章 / 评分 / 排名 / 战绩(W-L) / 本赛季常用文明；地图与模式名中文优先，1v1~4v4 自适应。
- **不挡操作**：横幅鼠标穿透到游戏，永远置顶；可左 / 中 / 右对齐，多显示器时可以选择显示在哪块屏幕。
- **可调**：整体缩放、不透明度、对齐位置、段位徽章风格（简约 / 游戏原版）、显隐快捷键。
- **数据自动更新**：文明和地图数据联网更新，游戏出了新文明、新地图不用下载新版本就能显示（还没有中文名的先显示英文）；断网时用上次的数据。
- **省心**：托盘常驻、全局热键、单实例、自动检查更新。

## 使用

1. 从 [Releases](https://gitee.com/Passion4ever/aoe4-overlay/releases) 下载 `AoE4Overlay-x.x.x.exe`，**免安装，双击即用**。
2. 托盘图标 → 设置 → 填入你的 **Profile ID / Steam ID**（也可直接粘贴 aoe4world 或 Steam 主页链接）→ 应用。
3. 默认快捷键 **Ctrl+`** 切换显示 / 隐藏。

> 绝大多数 Win10 / Win11 都能直接打开。电脑缺少微软的 WebView2 运行时的话，程序会弹窗提示并带你去[官方下载页](https://developer.microsoft.com/microsoft-edge/webview2/)（很小，选「Evergreen 引导程序」一键装完即可，之后无需再装）。

### 首次运行的安全提示

程序没有做代码签名，第一次双击时 Windows 会拦一下，属于正常现象，同一个文件放行一次后不再提示。提示有两种样子：

- **「Windows 已保护你的电脑」**：点「更多信息」→「仍要运行」。
- **「当前无法访问 SmartScreen」**：这是 Windows 当时连不上微软的检查服务（没联网、开着加速器或代理时常见），直接点「运行」。

两种提示里「发布者」都显示为「未知发布者」。个别杀毒软件可能会误报，把程序加入信任即可。

### 遇到显示问题

横幅位置不对、大小不对、不出现之类的问题，请在**问题出现的当下**右键托盘图标 →「诊断信息」，把打开的那份文本整份发给作者。里面是当时的显示器布局、系统缩放、窗口位置、WebView2 版本等数据，用来定位问题出在哪。

## 开发

```bash
npm install
npm run tauri dev      # 调试
npm run tauri build    # 打包
npm test               # 在线数据相关的测试
npm run sync           # 从上游同步文明、旗帜、徽章、地图（加 -- --dry 只看不改）
```

程序只有 Windows 版。仓库里的自动化都在 GitHub Actions 上（`.github/workflows/`）：

| 工作流 | 什么时候跑 | 做什么 |
|---|---|---|
| Test build | 手动 | 在云端编译 exe，并在 Windows Server 2022 / 2025 上跑冒烟测试，不发布 |
| Sync check | 每周一，或手动 | 检查上游有没有新文明 / 新素材 / 新地图，有就自动提交；缺中文名的列在一个 Issue 里 |
| Publish data | 数据有改动时 | 生成在线数据并发布到 GitHub 和 Gitee 的 `data` 分支，程序联网读的就是它 |
| Sync Gitee | main 有新提交时 | 把 main 同步到 Gitee |
| Release | 推送 `v*` 标签时 | 编译 exe 并发布到 Gitee Release，发版步骤见 `release.yml` 开头的注释 |

显示器、缩放、Windows 版本相关的已知问题和验证记录见 [`docs/compatibility-risks.md`](docs/compatibility-risks.md)，真机测试清单见 [`docs/windows-test-checklist.md`](docs/windows-test-checklist.md)。

重写前的旧版（Electron，1.2.0 及更早）源码见 [`v1.2.0`](../../tree/v1.2.0) 标签。

## 致谢

- 对局数据来自 **[aoe4world.com](https://aoe4world.com)**。
- 国家旗素材来自 [flag-icons](https://github.com/lipis/flag-icons)（MIT）。

## License

[MIT](LICENSE) · by Gold~
