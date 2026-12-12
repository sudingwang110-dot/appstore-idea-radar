# AI 产品灵感雷达

**想用 AI 做个小程序或网站，做什么才有人用？**

翻了一晚上 App Store，收藏了十几款看起来不错的产品。第二天打开编辑器，手里还是一串 App 名字。哪款值得花时间研究？一个人做不完整个 App，能不能只挑一个功能，先做出来给人试试？

我做这套雷达，就是想省下每天翻榜、查资料的时间，把精力留给选方向和找用户试用。

雷达每隔 6 小时对比 10 个市场的 150 条 App Store 榜单，先找出排名明显上升的应用。AI 再查资料，把每条入选线索写成一份中文报告，讲清楚**谁在什么场景下遇到了麻烦，现有 App 怎么解决，哪一步可以单独做成小工具**。你还可以查看原始排名和资料来源，自己判断值不值得试。

**[在线查看最新线索](https://app-opportunity-radar-cn.cievieprinzarvoy.chatgpt.site/)　｜　[下载离线演示](https://github.com/sudingwang110-dot/appstore-idea-radar/releases/latest/download/radar-demo.zip)　｜　[下载源码 ZIP](https://github.com/sudingwang110-dot/appstore-idea-radar/archive/refs/heads/main.zip)**

## 从一款 App 里挑出第一版要做的功能

拿下面模拟报告里的旅行 App 来说。几个人结伴出游，在群里商量了半天，最后三个人都带了充电头，却没人带转换插头。

第一版就可以只做一张**群里能认领的装箱单**。发个链接，大家勾选各自负责的物品，出发前一眼就能看出还缺什么。下次朋友组团出游，就拿这张清单给他们试试。

![离线演示截图，虚构的装箱单、家具入户与报修案例](docs/demo.png)

*上图来自开源版离线演示。所有示例应用、排名和分析均为模拟数据。真实榜单请看[在线网站](https://app-opportunity-radar-cn.cievieprinzarvoy.chatgpt.site/)。*

## 选一种用法

| 如果你想 | 从这里开始 |
| --- | --- |
| 直接看选题 | [打开在线雷达](https://app-opportunity-radar-cn.cievieprinzarvoy.chatgpt.site/)。手机和电脑都能看，无需安装代码或提供 AI 账号。 |
| 不会编程，想看看开源版 | [下载离线演示包](https://github.com/sudingwang110-dot/appstore-idea-radar/releases/latest/download/radar-demo.zip)，解压后打开 `index.html`。 |
| 用自己的电脑研究 | [下载源码](https://github.com/sudingwang110-dot/appstore-idea-radar/archive/refs/heads/main.zip)，按下方命令先跑一次演示。 |
| 让团队看到自己的报告 | 按[部署说明](docs/guide.md)只托管生成的静态网页，保留自己的数据和参数。 |

在线站计划每天北京时间 0、6、12、18 点采集。采集、分析和发布成功后，刷新网页即可看到新报告。电脑休眠、网络异常或分析中断可能造成缺期，请以网站显示的采集时间为准。下载的演示包是固定样例，本地运行的副本独立积累数据。

**我自己的例子**　我是旺小哥。我从[一条榜单线索](https://app-opportunity-radar-cn.cievieprinzarvoy.chatgpt.site/runs/93/apps/434614096)里找到灵感，做了微信小程序[「户型罗盘尺」](docs/case.md)，后来有了付费订阅用户。

## 先跑一次，看看报告怎么读

在 macOS 上使用 Python 3.9 或更高版本，包含 SQLite 和时区数据。解压源码，在终端进入包含 `app_radar` 文件夹的目录。核心程序只使用 Python 标准库。

```bash
python3 -m app_radar demo
open output/demo/site/index.html
```

这会离线回放两轮虚构榜单，不需要网络、AI、Node.js 或数据库账号。第一轮建立基线。第二轮有 4 款候选，其中 3 款入选。点「拆一个功能」找到「家具入户尺寸检查」，看看一个需要传感器的 App 如何拆出一个手填尺寸就能用的工具。

## 采集真实榜单

先选一条榜单试跑。

```bash
python3 -m app_radar run --market sg --chart top-free
```

首次成功会在本机建立基线。**大约 6 小时后再执行同一条命令**，程序才有两份榜单可以比较。没有异动也会留下一轮记录。去掉两个筛选参数即可按配置采集全部市场。

默认只采集和筛选。命令会打印本机中文候选清单的路径，方便不使用 AI 的人直接阅读。未完成分析的候选不会进入可分享的网页。

### 选用 Codex 研究候选

先安装并登录自己的 [Codex CLI](https://developers.openai.com/codex/cli/)，然后检查能否调用。第二条命令会采集新一轮，请在有可比较基线时使用。

```bash
python3 -m app_radar doctor
python3 -m app_radar run --market sg --chart top-free --ai --max-ai 3
```

开启 `--ai` 后，程序把候选应用的公开名称、ID、开发者、简介和相关排名交给本机 Codex 做联网研究，会使用你自己的额度。默认每轮最多研究 3 款。找不到已登录的命令、搜索未完成或返回格式异常时保留待分析状态，不编造结论。详见[配置、部署与排错](docs/guide.md)。

## 怎么判断一条线索值不值得看

- **先看名次变化。** 默认覆盖 10 个市场、每个市场 15 条榜单。每条榜单最多留 100 个名次，在前 50 名里找变化。按同一市场、类别和付费类型前后对照。
- **再看能做多大。** S 表示可以研究整个产品，F 表示从中拆出能独立使用的功能。报告会说明谁遇到什么问题，输入什么，最后能得到什么。
- **最后看证据。** P0、P1 是研究顺序。先看榜单和资料，再找真实用户验证。榜单本身不能说明下载量、收入或国内市场需求。

采用同一版规则的个人运行记录里，从 2026 年 9 月 2 日中午至 12 月 12 日中午，有 324 轮完成分析且存在有效比较，827 款不同的 App 至少一次入选。统计口径见[案例记录](docs/case.md)。

## 代码和许可

开源版包含采集、比较、本地存储、AI 判断、静态网页和测试。示例配置使用独立规则版本 `community-1`，筛选参数和提示词可自行修改。线上站有自己的参数和历史，两边结果会有差异。案例中的小程序源码和订阅资料独立保留。

[参与贡献](CONTRIBUTING.md) · [首版说明](CHANGELOG.md) · [MIT 许可证](LICENSE)

本项目由旺小哥独立制作，与 Apple 无隶属关系。第三方应用名称、内容和服务遵循各自的权利与使用条款。
