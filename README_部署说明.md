# EasyTVbox 自有化自动同步（v3：全量脱上游）

把上游 `EasyXC/EasyTVbox` 的配置（`easytv.jpg`，内容是 JSON，后缀伪装成 jpg）、
spider 插件，以及配置里引用的**全部依赖文件**镜像到本仓库并改写地址，
定时同步上游更新。**上游删库后，本仓库的接口与站点、直播仍可正常使用**。

## 仓库结构

```
.
├── easytv.jpg                 # TVBox 配置（内容是 JSON，后缀保留 .jpg 伪装）
├── sync.py                    # 同步脚本
├── spider/
│   └── <md5>.png              # spider 插件（实际是 jar/zip，按内容 md5 命名）
├── EasyTVbox/                 # 上游依赖镜像（保持上游目录结构）
│   ├── api/tv.png             # 直播源
│   ├── js/*.js                # 极影、drpy2、Emby-Easy
│   ├── lib/*.js               # 腾讯/爱奇艺/优酷/芒果/B站规则
│   ├── json/*.json            # 少儿教育、小学/初中/高中课堂
│   └── py/*.py                # 新影视、VIP兔、可可影视、FreeOK、央视、世界听书
└── .github/workflows/sync.yml # GitHub Actions 定时任务
```

## 接口地址（TVBox / OK影视 里填任意一个）

- gh-proxy（国内推荐，实测 ~1 秒）：
  `https://gh-proxy.com/https://raw.githubusercontent.com/xueyang1985/bjxx/main/easytv.jpg`
- GitHub 直连：
  `https://raw.githubusercontent.com/xueyang1985/bjxx/main/easytv.jpg`
- jsDelivr：
  `https://cdn.jsdelivr.net/gh/xueyang1985/bjxx@main/easytv.jpg`

配置里的 `spider` 与所有上游依赖地址都由脚本自动改写，不需要手动改。

## 自动更新机制

- 定时：每 6 小时（UTC `17 */6 * * *`，北京时间约 01:17 / 07:17 / 13:17 / 19:17）。
- 手动：仓库 Actions → **Sync EasyTVbox** → **Run workflow**。
- 每次运行：
  1. 拉取上游配置，校验是合法 JSON 且 `sites` 非空、站点数未断崖下降；
  2. 下载 spider，校验上游声明的 md5，按内容存为 `spider/<md5>.png`；
  3. 扫描配置里所有指向 `EasyXC/EasyTVbox` 的资源地址，逐个下载并镜像到
     `EasyTVbox/<原路径>`（新增依赖会自动跟上，无需改脚本）；
  4. 把这些地址改写为 `本仓库/EasyTVbox/<原路径>`，只做整串替换，保留上游排版；
  5. 出口校验：改写后必须仍是合法 JSON，且**不允许残留任何 `EasyXC/EasyTVbox` 引用**，
     有残留就中止、不提交；
  6. 内容真变化才提交；推送失败自动 rebase 重试 3 次。
- 旧 spider 只保留“当前引用 + 最近 3 个”；镜像文件只保留当前配置引用的。

## 保活（防止定时任务被停用）

GitHub 会停用**连续 60 天没有任何活动**的仓库的 schedule 工作流。本仓库靠上游更新自然产生提交，
但上游若停更或删库，就没有提交了，定时任务会被停 → 之后即使上游恢复也不会再自动跑。

因此脚本内置心跳：超过 `HEARTBEAT_DAYS`（默认 30 天）没有产生过心跳时，就重写 `heartbeat.txt`
（记录时间、站点数、镜像数、spider md5），形成一次提交，把 60 天计时清零。

- 只有上游长期无变化时才会写，正常更新期间不会产生多余提交
- `HEARTBEAT_DAYS: "0"` 可关闭
- 另注意：GitHub 免费 runner 的定时任务不保证整点触发，高峰期可能延迟数十分钟甚至跳过某次，
  6 小时一轮通常会有 1-2 小时浮动，属正常现象

## 版本变更

- **v3**：新增上游依赖全量镜像（v2 只镜像了 spider，站点与直播仍依赖上游仓库）。
- **v2**：spider 改写改为只替换 JSON 顶层键；支持 `spider` 数组；`git add -A`；
  加并发锁与推送重试；加站点数暴跌保护与提交前校验。

## 可调参数（`.github/workflows/sync.yml` 的 env）

| 变量 | 作用 |
| --- | --- |
| `SPIDER_PREFIX` | spider 与镜像资源的对外前缀，默认 gh-proxy；可换直连或 jsDelivr |
| `KEEP_SPIDERS` | 保留几个历史 spider，默认 3 |
| `ALLOW_SHRINK` | 设 `1` 允许上游站点数大幅下降仍提交 |
| `SHRINK_RATIO` | 暴跌阈值，默认 `0.5` |
| `CONFIG_NAME` | 配置文件名，默认 `easytv.jpg` |

## 已知边界

- **spider 源站在第三方 CDN**（`s1.tuoguanyun.cn`）。该 CDN 偶发拒绝连接，
  此时本次运行会失败且**不提交**（保留上次可用状态），等下一轮重试即可。
- 配置里的 `logo` 指向第三方图床（`pic2.ziyuan.wang`），不属于上游仓库，未镜像；
  它挂了只影响图标。
- `wallpaper` / `danmaku` 是 `127.0.0.1:9978` 上游本地代理地址，不影响站点与 spider。
- 私有仓库的 raw 需要 token，TVBox 无法匿名拉取，本仓库须保持公开。
- GitHub 对连续 60 天无提交的仓库可能停用定时任务；本上游更新频繁，一般不会触发。
