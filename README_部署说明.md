# EasyTVbox 自有化自动同步（v2）

把上游 `EasyXC/EasyTVbox` 的 `easytv.jpg`（内容是 TVBox 配置 JSON，后缀伪装成 jpg）
和它的 `spider` 插件下载到本仓库，自动改写为“本仓库地址”，并定时同步上游更新。

## 仓库结构

```
.
├── easytv.jpg                 # TVBox 配置（内容是 JSON，后缀保留 .jpg 伪装）
├── sync.py                    # 同步脚本（下载、校验 md5、改写顶层 spider、清理旧文件）
├── spider/
│   └── <md5>.png              # spider 插件（实际是 jar/zip，按内容 md5 命名）
└── .github/workflows/sync.yml # GitHub Actions 定时任务
```

## 接口地址（TVBox / OK影视 里填任意一个）

- gh-proxy（国内推荐，实测 ~1-2 秒）：
  `https://gh-proxy.com/https://raw.githubusercontent.com/xueyang1985/bjxx/main/easytv.jpg`
- GitHub 直连：
  `https://raw.githubusercontent.com/xueyang1985/bjxx/main/easytv.jpg`
- jsDelivr（实测 11-22 秒，慢但可用）：
  `https://cdn.jsdelivr.net/gh/xueyang1985/bjxx@main/easytv.jpg`

配置里的 `spider` 字段由脚本自动改写成本仓库地址，不需要手动改。

## 自动更新机制

- 定时：每 6 小时（UTC `17 */6 * * *`，北京时间约 01:17 / 07:17 / 13:17 / 19:17）。
- 手动：仓库 Actions → **Sync EasyTVbox** → **Run workflow**。
- 每次运行：
  1. 拉取上游最新 `easytv.jpg`，校验是合法 JSON 且 `sites` 非空；
  2. 解析顶层 `spider`（字符串或数组），下载插件并校验上游声明的 md5；
  3. 按内容 md5 命名存到 `spider/`（内容不变不重复存）；
  4. 只替换 JSON **顶层** `spider` 的值，保留上游其余排版原样；
  5. 提交前用独立步骤复验：`sites` 非空、`spider` 指向本仓库且带 md5；
  6. 只在内容真变化时提交；推送失败自动 rebase 重试 3 次。
- 旧 spider 默认只保留“当前引用 + 最近 3 个”，避免仓库膨胀。

## v2 相比初版的修正

| 问题 | 修正 |
| --- | --- |
| 正则替换“第一个匹配”，理论上可能误改 sites 里同名 key | 改为文本扫描定位**顶层**键，只替换第一层 |
| 上游 `spider` 变成数组时直接放弃改写（保留上游地址） | 支持数组，逐个下载校验并整体改写 |
| 工作流只 `git add easytv.jpg spider`，删除记录可能漏提交 | 改为 `git add -A` |
| 手动 Run 与定时任务撞车时 push 失败 | 加 `concurrency` 串行 + 推送失败 rebase 重试 |
| 上游返回截断但合法的 JSON 会覆盖可用配置 | 加站点数暴跌保护（默认跌破上次 50% 即中止），`ALLOW_SHRINK=1` 可强制 |
| 提交前没有出口校验 | 新增 Verify 步骤，不通过就不提交 |

## 可调参数（`.github/workflows/sync.yml` 的 env）

| 变量 | 作用 |
| --- | --- |
| `SPIDER_PREFIX` | spider 对外前缀，默认 gh-proxy；可换直连或 jsDelivr |
| `KEEP_SPIDERS` | 保留几个历史 spider，默认 3 |
| `ALLOW_SHRINK` | 设 `1` 允许上游站点数大幅下降仍提交 |
| `SHRINK_RATIO` | 暴跌阈值，默认 `0.5` |
| `CONFIG_NAME` | 配置文件名，默认 `easytv.jpg` |

## 已知边界

- **只有 `spider` 被自有化**。配置里 `extend`/`rule` 引用的 `js/*.js`、`py/*.py`、
  `json/*.json`（如 `极影.js`、`drpy2.min.js`、`腾讯.js`、`新影视.py`、`小学课堂.json`、
  `api/tv.png` 等）仍然直指 `EasyXC/EasyTVbox`。上游仓库改名或删除，这批站点会失效。
  要做到完全脱上游，需要把这些文件一并镜像进本仓库并批量改写（可作为下一步）。
- 配置里 `wallpaper` / `danmaku` 是 `127.0.0.1:9978` 上游本地代理地址，不影响站点与 spider。
- 私有仓库的 raw 需要 token，TVBox 无法匿名拉取，本仓库须保持公开。
- GitHub 对连续 60 天无提交的仓库可能停用定时任务；本上游更新频繁，一般不会触发。
