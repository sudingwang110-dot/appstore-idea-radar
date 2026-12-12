# 本机运行与独立部署

[项目首页](../README.md)　·　[真实案例](case.md)

## 文件放在哪里

| 路径 | 内容 | 分享建议 |
| --- | --- | --- |
| `output/demo/site/` | 模拟数据生成的离线演示 | 可整目录复制，保留相对位置 |
| `output/live/site/` | 最新报告、采集历史和入选详情 | 复核内容和使用权后按需托管 |
| `output/live/private/run-*/candidates.txt` | 中文候选清单，包含待分析和排除项 | 留在本机 |
| `output/live/private/run-*/report.json` | 各榜单状态、来源、配置摘要、分析结果和排除原因 | 留在本机 |
| `output/live/private/radar.sqlite3` | 名次、采集时间和应用资料 | 本机备份 |
| `logs/` | 调用 Codex 的进程记录 | 留在本机 |

演示只读取 `examples/ideas.json` 和示例配置，通过同一套比较、判断和页面生成代码回放。重复运行会重建演示页。真实数据和演示分目录保存。

## 从一个市场开始

```bash
python3 -m app_radar run --market sg --chart top-free
```

如果只想看某市场的工具付费榜，可以把 `top-free` 换成 `category-6002-top-paid`。每条新榜单都需要自己的基线，不能拿总榜当工具榜的上轮。首次建立基线后等约 6 小时，间隔过短或过长都可能没有合适的参考快照。

全部市场的采集命令如下。请先了解数据源使用条款，避免高频重复请求。Apple 的公开 RSS 和 Lookup 服务可能调整或限制访问。

```bash
python3 -m app_radar run
```

## 改成自己关心的方向

```bash
cp config.example.json config.local.json
python3 -m app_radar run --config config.local.json
```

首次创建本地配置后，按需修改 `countries` 和 `charts`。保留需要的条目即可。每次采集都传入同一份配置路径。使用 `--ai` 时，在上面的命令末尾加 `--ai --max-ai 3`。

- [示例配置](../config.example.json)保存社区版的全部可调阈值。关注 `maximum_user_rating_count`、`new_entry_p0_max_rank` 和 `rank_jump_p0_minimum`。修改后建议更新 `rule_version`，报告中还保存规则哈希。
- [提示词](../app_radar/prompt.txt)控制研究问题。[判断代码](../app_radar/opportunity.py)检查整体可行性、独立功能、需求证据和任务完整性。
- 真实采集会先筛选明显的榜位事件，再向 Apple 查询候选资料。评分人数未知时跳过，异常、重复、过短或未更新的榜单单独记录。原始榜位信号和最终优先级分开。
- 同一 App 的多条信号合并。连续加速、跨市场或评分人数增长有明确佐证时热度为 A，否则为 B。通过可行性和产品价值检查后分别进入 P0 或 P1。判断未完成记为 WATCH，已判定不适合记为 REJECT，两类都只留在本机。
- 只调整范围时可复用同一榜单的历史。如果在做两套独立实验，建议用两个干净的源码目录，避免混合历史。

## AI 运行条件

使用支持 `exec --json`、`--ignore-user-config`、`--ephemeral`、`--output-schema` 和联网搜索的 [Codex CLI](https://developers.openai.com/codex/noninteractive/)。在自己的终端登录，切勿向仓库提交账号或凭据。先运行 `python3 -m app_radar doctor` 检查命令是否可用且已登录。该检查不验证联网搜索和模型额度。

如需指定命令路径，可设置环境变量 `RADAR_CODEX` 为自己的可执行文件绝对路径。未指定时，程序检查系统 PATH，并在 macOS 上尝试应用自带的命令。若通过定时任务运行，请确保它能找到 Python 和 Codex。

每次分析在临时目录中使用只读沙箱。程序按候选顺序逐个请求，默认最多 3 个，单个超时 240 秒。搜索事件或搜索词缺失时保留为待分析。模型给出的链接和判断仍需人工核实。联网和账号限制会影响结果。额度上限以外的候选只保存在本轮本机记录中，不自动补跑。

## 部署自己的网页

生成的网页使用相对路径，无需 Node.js 或后端数据库服务。先在自己的电脑上打开 `output/live/site/index.html`，也可以在源码目录运行以下本机预览命令。

```bash
python3 -m http.server 8000 --bind 127.0.0.1 --directory output/live/site
```

访问 [本机预览页](http://127.0.0.1:8000/)，结束时按 Ctrl+C。预览示例时把路径换成 `output/demo/site`。

1. 在自己的静态网站托管服务里创建一个空站点。把 `site` **里面的文件**放在站点根目录，确保根目录直接包含 `index.html`、`history.html`、`style.css` 和 `filter.js`。不要上传整个项目或 `private` 目录。
2. 用手机检查首页、历史和一条详情。团队内部资料应使用带访问控制的托管服务，页面的搜索引擎标记不能限制访问。
3. 下一次采集后，复核新内容，重新上传该目录。保留本机历史及以往网页，旧链接才能继续使用。静态网站只展示上次部署的结果。

如果要定时运行，可将以下内容保存为自己的脚本，由系统任务计划每 6 小时调用。先替换示例路径，确认额度和网络条件。程序不会主动安装后台任务、远程发布或写入作者的网站。

```sh
#!/bin/sh
set -eu
cd "/path/to/appstore-idea-radar"
/usr/bin/env python3 -m app_radar run --market sg --chart top-free --ai --max-ai 3
```

想要自动同步到自己的站点，需要在自己的托管环境里另行配置发布步骤。仅在采集正常、内容经过检查时更新站点。不要把部署密钥写进代码。

## 常见问题

- **第一轮没有入选**　先看是否显示建立基线。两轮都有效后仍可能没有符合条件的 App，空报告也是正常结果。
- **有候选，没有公开详情**　查看对应轮次的 `candidates.txt`，再确认是否启用 AI、是否超过本轮上限、搜索是否成功。
- **报告部分成功**　检查本机 `report.json` 的 `market_checks` 和 `warnings`。其他有效榜单可独立工作。
- **下载源码后看不到作者历史**　每份副本从自己的快照开始。阅读作者报告请使用项目首页上的在线入口。
