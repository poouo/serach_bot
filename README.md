# TG Search Bot

一个默认**不需要 Telegram 用户账号（小号）**的公开频道搜索机器人：通过匿名抓取 Telegram 公开频道预览页建立本地全文索引，同时提供 Telegram Bot、Web 管理后台和 REST API，app + PostgreSQL 双容器部署，一条交互式脚本即可完成。也支持在后台可选配置 MTProto 用户账号作为备用采集源。

> 后台 UI 的设计语言参考了 Forwardx（侧栏分组、stat 卡片、oklch 主题变量、浅色/深色切换）。

[![Build and push Docker image](https://github.com/poouo/serach_bot/actions/workflows/docker.yml/badge.svg)](https://github.com/poouo/serach_bot/actions/workflows/docker.yml)

- 仓库：https://github.com/poouo/serach_bot
- 镜像：ghcr.io/poouo/serach_bot
- 部署（一行命令，不需要 clone）：
  ~~~
  curl -fsSL https://raw.githubusercontent.com/poouo/serach_bot/main/deploy.sh -o /tmp/tgsearch-deploy.sh && sudo bash /tmp/tgsearch-deploy.sh
  ~~~

---

## 核心特性

**数据获取**
- 默认只依赖公开的 t.me/s/<username> 网页预览，**无需登录、无需小号、无需 Telegram API ID**
- 支持公开频道增量抓取、历史消息回填、单频道独立周期、优先级、自动退避、连续失败自动停用
- 从消息正文、t.me 链接、转发来源自动挖掘新的公开频道（频道发现）；可手动审核，也可按「被提及次数 + 订阅数 + 每日上限」自动递归加入
- 支持 HTTP/SOCKS 代理、UA 轮换、请求间隔与并发控制，降低被 t.me 限流的概率
- **可选 MTProto 用户账号采集**：后台配置 api_id/api_hash 并验证码登录后，用真实用户账号拉取公开频道历史，网页预览被限流时可切换/自动回退

**搜索**
- PostgreSQL 全文索引（tsvector + GIN），中文沿用 bigram 分词（"人工智能"、"智能" 都能搜到），英文按单词/前缀匹配
- 支持精确短语、排除词、频道过滤、时间过滤、媒体类型过滤、浏览量过滤、排序和分页
- 跨频道内容去重：正文、媒体、链接完全一致时只展示一条；有任何差异都不合并。内容指纹使用 PostgreSQL 生成列 + btree 索引，避免查询时逐行动态哈希
- 收录时可整理重复正文：规范化空白/字符宽度后相同的消息自动隐藏或删除，支持最短长度、仅跨频道、隐藏/删除策略，已有数据库可一键整理
- 搜索结果高亮、摘要、原消息链接、频道信息、媒体预览字段
- 性能足够个人/小团队使用：十万级消息通常毫秒到百毫秒级返回

**Telegram Bot**
- 命令搜索 + 私聊直接发关键词搜索
- Bot 搜索结果紧凑排版，摘要约两行并整段可点击直接打开原消息，支持「全部 / 文本 / 图片 / 视频」快捷筛选；分页使用小图标按钮，支持首页/末页直达
- 视频、语音、音频消息展示时长（新抓取消息），结果显示频道、日期、浏览量和媒体信息
- **内联模式**：在任意聊天输入 @your_bot 关键词就能直接分享搜索结果
- 翻页、每页条数、语言（中文/英文）、隐藏 NSFW 频道等用户设置
- 关键词订阅提醒：频道有新消息命中关键词时主动私聊推送
- 用户限流、封禁管理，防止被刷

**Web 管理后台**
- 仪表盘：消息趋势图、频道健康度、抓取队列、搜索统计、媒体分布、Top 频道
- 频道管理：添加/批量导入/导出、抓取/回填、启停、标签、优先级、周期、错误状态
- 搜索控制台：直接体验搜索语法、查看耗时与结果、删除违规消息
- 内容管理：按关键词/频道/媒体类型/日期/隐藏状态筛选已抓数据，批量隐藏、取消隐藏、删除，按筛选条件批量清理
- 过滤规则：关键词或正则规则，抓取时直接丢弃（reject）或仅隐藏不参与搜索（hide），支持对已有数据一键回溯应用；内置常见广告关键词一键预设
- 搜索词屏蔽：管理员配置敏感搜索词，Bot/内联/公开 API 命中后直接拒绝；支持普通关键词、正则和精确匹配
- 频道发现（含自动递归发现）、Bot 用户管理、抓取/搜索/审计日志
- 运行时参数在线修改（无需重启）、Telegram Bot Token/用户名/启停、MTProto 用户账号采集源在后台配置并自动重载、API Token 管理、数据库快照下载、JSONL 导出、频道导入、索引维护
- 密码登录 + 登录限流 + CSRF + 审计日志，浅色/深色主题、移动端适配
- 侧栏菜单预取 + 局部无刷新切换，页面切换更快；侧栏支持折叠为图标栏，状态本地记忆
- 系统设置按「抓取与索引 / Telegram Bot / 用户 API / API 令牌 / 系统信息」分区独立页面，避免单页过长

---

## 界面预览

> 截图来自真实抓取 t.me/telegram 的演示数据；后台支持浅色/深色主题一键切换，移动端侧栏自动收起。

| 仪表盘 | 内容管理（筛选 / 隐藏 / 删除） |
| --- | --- |
| ![仪表盘](docs/screenshots/dashboard.png) | ![内容管理](docs/screenshots/content.png) |

| 过滤规则（关键词 / 正则） | 搜索索引 |
| --- | --- |
| ![过滤规则](docs/screenshots/filters.png) | ![搜索索引](docs/screenshots/search.png) |

| 管理员登录（密码 + 登录限流 + CSRF） | 频道管理（抓取频率 / 优先级 / 启停） |
| --- | --- |
| ![登录](docs/screenshots/login.png) | ![频道管理](docs/screenshots/channels.png) |


---

## 工作原理

Telegram 官方为公开频道提供了无需登录的网页预览页，例如：

- 频道页面：https://t.me/s/telegram
- 翻页：https://t.me/s/telegram?before=441
- 单条消息永久链接：https://t.me/telegram/441

本项目默认定时抓取这些页面（和普通访客浏览网页完全相同），解析消息文本、媒体类型、链接预览、浏览量和分页游标，写入 PostgreSQL 并建立 tsvector 全文索引。Bot、Web 和 API 都只查询本地索引。

如果网页预览被限流，可在后台「系统设置 → 用户 API」可选启用 MTProto 用户账号采集：使用你自己的 api_id/api_hash 和手机号验证码登录，通过 Telegram 用户 API 读取公开频道历史。该模式默认关闭，不需要账号也能完整使用搜索功能；开启后会使用真实账号，存在被限流或限制的风险。

~~~mermaid
flowchart LR
    A[t.me/s 公开预览页] -->|httpx 抓取 + 限速/重试/代理| B[HTML 解析器]
    M[可选 MTProto 用户账号] -->|Telethon + 验证码登录| B
    B --> C[(PostgreSQL 容器)]
    C --> D[tsvector / GIN 全文索引]
    C --> E[搜索服务]
    D --> E
    E --> F[Telegram Bot]
    E --> G[Web 管理后台]
    E --> H[REST API]
    B --> I[频道发现候选]
    E --> J[关键词订阅提醒]
~~~

**限制**：默认网页预览只对“公开频道”开放（有 username、未被 Telegram 限制）。私密频道、群组、被限制地区/年龄内容的频道无法通过这种方式索引；MTProto 模式同样只用于有 username 的公开频道，不提供群组/私聊/私密频道采集。项目不破解、不绕过任何访问控制。

---

## 一键部署（交互式脚本，推荐）

镜像由 GitHub Actions 自动构建并推送到 GHCR，部署脚本只拉取现成镜像，**不在服务器上编译**。

### 1. 准备

- Linux / macOS 主机，已安装 Docker（脚本不需要 docker compose）
- 服务器能访问 ghcr.io、Docker Hub（拉取 postgres:15-alpine）与 t.me
- 部署会启动两个容器：应用 tgsearch + 数据库 tgsearch-db，并创建独立 Docker 网络和数据卷
- 首次部署前，确认仓库的 GitHub Actions 已成功构建镜像（Actions 页面）；默认镜像地址：

~~~
ghcr.io/poouo/serach_bot:latest
~~~

- 如果 GHCR 包是私有的，脚本会在拉取失败时提示登录 ghcr.io；也可以到 GitHub 包设置里把镜像设为 Public

### 2. 一行命令运行（推荐，不需要 clone）

~~~bash
curl -fsSL https://raw.githubusercontent.com/poouo/serach_bot/main/deploy.sh -o /tmp/tgsearch-deploy.sh && sudo bash /tmp/tgsearch-deploy.sh
~~~

如果已经是 root，或系统没有 sudo，把最后的 `sudo bash` 换成 `bash` 即可。想固定版本，把 URL 里的 `main` 换成 `v1.8.0`：

~~~bash
curl -fsSL https://raw.githubusercontent.com/poouo/serach_bot/v1.8.0/deploy.sh -o /tmp/tgsearch-deploy.sh && sudo bash /tmp/tgsearch-deploy.sh
~~~

> 不要使用 `curl ... | sudo bash`：安装脚本有交互菜单，管道方式会读不到终端输入。请先下载到 /tmp 再执行，或者 clone 后运行。

也可以在仓库目录运行：

~~~bash
git clone https://github.com/poouo/serach_bot.git
cd serach_bot
sudo bash deploy.sh
~~~

菜单会显示安装状态、应用/数据库容器状态、当前版本、镜像标签、访问端口、数据库端口、安装目录和数据目录；未安装时直接选择「安装」即可。安装过程不需要服务器上存在本项目源码。

- **安装**：只需要填写安装目录、应用端口、PostgreSQL 宿主机端口；管理员默认 admin/123456789，Bot Token、抓取频率/并发/回填/保留策略/屏蔽词等全部登录后台「系统设置」配置；时区/反向代理可编辑安装目录下的 .env
- **更新应用**：显示当前版本；先用 pg_dump 在线备份数据库到 data/backups/pre-update-*.sql，再拉取新应用镜像并重建应用容器；新版本健康检查失败会自动回滚旧应用镜像
- **卸载**：可选择仅删除应用容器、删除应用+数据库容器及镜像、或彻底删除容器/镜像/数据库卷/应用数据/配置；卸载时保留的数据可以在下次运行脚本时「恢复安装」
- **状态 / 日志**：版本、应用与数据库健康状态、端口、数据占用与两个容器的最近日志

PostgreSQL 只监听宿主机 **127.0.0.1:55432**（默认，非标准端口，可在安装时修改，脚本禁止使用 5432），因此不会和机器上已有的 PostgreSQL 冲突；容器内的应用通过 Docker 网络访问数据库，不经过宿主机端口。

应用数据默认位于安装目录下的 data/（备份、日志、.secret_key）；PostgreSQL 数据保存在 Docker 命名卷 tgsearch-pgdata 中。安装目录默认是 /opt/tg-search（root）或 ~/tg-search（普通用户），可以自定义。

安装完成后，抓取并发/间隔/回填/保留策略、全局屏蔽词、搜索词屏蔽、Bot 每页条数/限流等都可以在后台「系统设置」中调整，不需要重装。

### 3. 登录后台

- 默认管理员密码是 **123456789**（安装时也可以自定义）；访问后台后请立即在「账户安全」修改
- 修改后的密码以哈希形式保存在 PostgreSQL 中；以后重启/重建容器、修改 .env 里的 ADMIN_PASSWORD 都不会覆盖数据库中的密码
- 用户名默认 admin

访问 http://服务器IP:8080，使用管理员账号登录。**首次登录后请立即修改默认密码。**

### 4. 添加频道

后台进入「频道管理」→「添加频道」，支持一次粘贴多个：

~~~
telegram
durov
https://t.me/techcrunch
@some_public_channel
~~~

默认添加后会立即抓取最新 15 页（约 300 条）并持续增量更新。抓取时会自动从正文、t.me 链接和转发来源挖掘新频道，可在「频道发现」审核，也可以在系统设置开启自动递归添加。

#### 自动递归发现（可选）

不需要手动收集大量频道，准备 **5~10 个目标领域的种子频道**即可：

1. 在频道管理批量添加种子频道
2. 系统设置 → 抓取与索引 → 频道发现，开启「自动添加发现频道」
3. 建议先设置：被提及次数 3、最低订阅数 500~1000、每天自动添加上限 10~20
4. 新频道加入后会继续被抓取，并继续产生新的候选，形成递归扩图

自动添加前会验证频道公开、可读取消息并达到订阅数门槛；私有不存在的候选会被忽略。如果候选质量差，提高提及次数和订阅数门槛；如果扩张太慢，再适当降低。

#### 内容重复整理

抓取内容长期运行后，不同频道可能转发同一段正文。可在「系统设置 → 抓取与索引 → 索引与数据」配置：

- 收录时整理重复内容：开启后新抓取消息入库时按规范化正文指纹识别重复
- 参与整理的最短正文长度：建议 20，避免把“ok/收到”这类短消息误判
- 仅整理跨频道重复：建议开启，同频道内的重复消息保留
- 整理时直接删除重复消息：默认关闭，只隐藏；确认无误后再考虑开启删除

已有数据库整理：进入「过滤规则」页，点击「整理重复内容」，系统会扫描现有消息并执行相同的隐藏/删除策略。规范化只处理 Unicode 兼容字符、零宽字符和多余空白，**不会删改正文文字、链接或标点，也不会模糊匹配近似内容**。

### 5. 配置 Telegram Bot（可选）

1. Telegram 找 @BotFather，发送 /newbot 创建 Bot，拿到 Token
2. 登录后台「系统设置 → Telegram Bot」，粘贴 Token、填写 Bot 用户名（可不填）并打开「启用 Bot」
3. 点击「保存并应用」：后台会把配置保存到 PostgreSQL 并自动重启 Bot，不需要重建容器或重启服务
4. Webhook（可选）：如果服务器有公网 HTTPS 域名，先在「系统设置 → 系统信息」保存访问地址，再回到 Bot 配置点「使用访问地址生成」，保存后会自动注册 Webhook；没有公网 HTTPS 就保持留空，使用长轮询
5. 在 @BotFather 里给 Bot 开启内联模式：/setinline，随便填一个占位提示
6. 建议设置命令列表：/setcommands，粘贴：

~~~
start - 开始使用
help - 搜索语法帮助
search - 搜索消息
channels - 已索引频道
stats - 索引统计
settings - 个性化设置
alerts - 关键词订阅
about - 关于
~~~

7. 私聊 Bot 发送 /start 测试；在任意聊天输入 @your_bot 关键词测试内联搜索

> 隐私模式：私聊命令不受影响。若希望 Bot 在群组里读取普通消息做搜索，需要用 /setprivacy 关闭隐私模式，并自行承担群组消息被索引的风险；一般不建议。

### 可选：MTProto 用户账号采集

默认抓取**不使用 Bot API，也不使用用户账号**，只用 t.me/s/<频道> 公开网页预览。Bot API 本身只能让 Bot 接收消息，不能用来抓任意公开频道历史，所以这里的限制不是“Bot API 限流”，而是匿名网页预览的访问限制。

如果公开预览被频繁限流，可以启用可选的 MTProto 用户账号采集：

1. 打开 https://my.telegram.org → API development tools，创建应用，拿到 api_id 和 api_hash
2. 登录后台 →「系统设置 → 用户 API」，填写 API ID / API Hash / 手机号并保存
3. 点「发送验证码」，在 Telegram 收到验证码后填写，点「验证并登录」；如果账号开启了两步验证，再填写密码点一次
4. 配置采集方式：
   - **自动**：优先 MTProto，失败自动回退网页预览（推荐先试这个）
   - **仅网页预览**：完全不使用账号
   - **强制 MTProto**：MTProto 失败时该轮不抓取
5. 打开「启用 MTProto 采集」并保存

注意：

- 这是**真实 Telegram 用户账号**，会话保存在数据库，属于敏感凭据；不要使用主力账号，不要分享数据库备份
- 自动化读取频道可能触发 Telegram 风控，账号有被限流/限制的风险；请使用低频抓取并遵守 Telegram 服务条款
- 只支持有 username 的公开频道；不支持群组、私聊、私密频道
- 忘记/更换凭据时修改 API ID/Hash/手机号会自动清除旧会话，需要重新登录

---

## 从源码构建（可选）

适合二次开发或需要修改代码的场景：

~~~bash
git clone https://github.com/poouo/serach_bot.git
cd serach_bot
cp .env.example .env
# 编辑 .env：设置 POSTGRES_PASSWORD，并确认 DB_PASSWORD/POSTGRES_PASSWORD 保持一致
# ADMIN_PASSWORD 默认 123456789，首次登录后请在后台修改
docker compose up -d --build
docker compose logs -f tgsearch tgsearch-db
~~~

健康检查：curl http://127.0.0.1:8080/healthz

compose 会启动 app + postgres 两个容器，PostgreSQL 宿主机端口为 127.0.0.1:55432，可通过 .env 的 POSTGRES_HOST_PORT 修改（不要用 5432）。

## 版本、镜像与更新

- 当前版本：应用 1.8.0，部署脚本 2.3.0
- GitHub Actions 工作流：.github/workflows/docker.yml
- 构建平台：linux/amd64 与 linux/arm64（Docker Buildx + QEMU）
- 镜像标签规则：
  - latest：默认分支最新构建
  - vX.Y.Z / X.Y.Z：推送 git tag vX.Y.Z 时构建（推荐正式发布）
  - sha-xxxxxx：每次提交的构建
- deploy.sh 菜单中的「当前版本」来自运行中容器的 /healthz（即 app/version.py），同时显示当前镜像标签；更新时会拉取目标标签并比较镜像 ID，若完全相同会提示已是最新，仍可选择重启容器应用配置
- 发版流程：
  1. 修改 app/version.py 中的版本号
  2. git commit 后执行 git tag vX.Y.Z
  3. git push origin main --tags
  4. Actions 自动构建并推送镜像；服务器上执行 sudo bash deploy.sh 选择「更新」，按提示输入目标标签即可
- 镜像地址：ghcr.io/poouo/serach_bot
- 当前正式版本标签：1.8.0；部署/更新时可在脚本中输入 1.8.0 固定版本，默认使用 latest 跟随最新构建
- 如果镜像包默认是私有的：到 GitHub 个人/组织 Packages 页面把包设为 Public，或在服务器上 docker login ghcr.io（脚本会在拉取失败时提示）

## GitHub Actions 自动构建镜像

工作流文件 .github/workflows/docker.yml：

1. test 任务：启动 PostgreSQL 15 service，Python 3.12 下安装依赖并运行完整 pytest，测试不通过不会构建镜像
2. build 任务：QEMU + Buildx 构建多架构镜像，登录 GHCR 后推送 latest / 版本 / commit 等标签

首次使用：
- 在仓库 Actions 页面手动运行一次 Build and push Docker image（workflow_dispatch），或直接 push 代码触发
- 如果看不到 Workflow，检查仓库 Settings → Actions → General 的权限设置
- GHCR 包首次推送后默认可能是私有，需要在 Packages 设置里改为 Public，或让部署脚本登录

---

## 本地开发 / 手动部署

~~~bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux/macOS
source .venv/bin/activate

pip install -r requirements-dev.txt
cp .env.example .env
# .env 中设置 POSTGRES_PASSWORD、DB_PASSWORD（两者保持一致）；ADMIN_PASSWORD 默认 123456789
# 本地直接运行 Python 时把 DB_HOST 改成 127.0.0.1、DB_PORT 改成 55432
python -m app
~~~

本地 PostgreSQL（端口故意不用 5432）：

~~~bash
docker run -d --name tgsearch-db-dev \
  -p 127.0.0.1:55432:5432 \
  -e POSTGRES_DB=tgsearch \
  -e POSTGRES_USER=tgsearch \
  -e POSTGRES_PASSWORD=change-me \
  postgres:15-alpine
~~~

打开 http://127.0.0.1:8080 。运行测试需要可用的 PostgreSQL：

~~~bash
export TEST_DATABASE_URL=postgresql://tgsearch:change-me@127.0.0.1:55432/tgsearch_test
pytest -q
~~~

说明：
- 建议单应用实例运行：内存调度器与 Bot 长轮询要求单进程；数据库可独立扩展
- 开发时可以用 scripts/seed_demo.py 灌入演示数据，方便看后台界面
- 管理员密码重置：python scripts/reset_password.py --username admin --random
- 默认管理员密码为 123456789；登录后台后可在「账户安全」修改（哈希保存在 PostgreSQL）

---

## 配置项

### 环境变量（.env）

修改后需要重启容器/进程。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| APP_NAME | TG Search | 后台显示名称 |
| HOST / PORT | 0.0.0.0 / 8080 | 监听地址与端口 |
| BASE_URL | 空 | 对外访问地址；可在后台「系统设置 → 系统信息」直接修改，用于生成 Webhook 建议地址、Bot 链接和安全 Cookie（Cookie 变更需重启） |
| DISPLAY_TZ | Asia/Shanghai | 仅影响后台时间显示 |
| DATABASE_URL | 空 | 完整 PostgreSQL DSN，设置后优先于下面的 DB_* 分项 |
| DB_HOST / DB_PORT | 127.0.0.1 / 55432 | 数据库地址；容器部署时由 deploy.sh 设为 tgsearch-db / 5432 |
| DB_NAME / DB_USER | tgsearch / tgsearch | 数据库名和用户 |
| DB_PASSWORD | 空 | 数据库密码；deploy.sh 自动生成并写入 .env |
| DB_POOL_MIN / DB_POOL_MAX | 1 / 10 | psycopg 连接池大小 |
| POSTGRES_DB / POSTGRES_USER / POSTGRES_PASSWORD | tgsearch / tgsearch / 空 | docker compose 中 PostgreSQL 容器的初始化参数 |
| POSTGRES_HOST_PORT | 55432 | 数据库宿主机端口，仅绑定 127.0.0.1，禁止用 5432 |
| ADMIN_USERNAME | admin | 管理员用户名 |
| ADMIN_PASSWORD | 123456789 | 首次初始化管理员密码；后台修改后以数据库为准，不再被环境变量覆盖 |
| SECRET_KEY | 自动生成 | Session 签名密钥，持久化在 data/.secret_key |
| BOT_TOKEN | 空 | 仅首次启动默认值；推荐留空，在后台「系统设置 → Telegram Bot」配置，保存到数据库并优先生效 |
| BOT_USERNAME | 空 | 仅首次启动默认值；后台可配置，用于页面展示 |
| BOT_ENABLED | 1 | 仅首次启动默认值；后台可开关 |
| BOT_WEBHOOK_URL | 空 | 首次启动默认值；后台 Bot 配置可直接填写，留空使用长轮询 |
| BOT_WEBHOOK_SECRET | 空 | 首次启动默认值；后台可配置，用于校验 Telegram Webhook 请求 |
| CRAWL_SOURCE | auto | 采集方式：auto/web/mtproto；后台「用户 API」可改 |
| MTPROTO_ENABLED | 0 | 是否启用 MTProto 用户账号采集；仅首次默认值 |
| MTPROTO_API_ID | 空 | MTProto 应用 API ID；推荐部署后在后台配置 |
| MTPROTO_API_HASH | 空 | MTProto 应用 API Hash；推荐部署后在后台配置 |
| MTPROTO_PHONE | 空 | 登录用手机号（国际格式） |
| MTPROTO_SESSION | 空 | 登录后自动写入的 Telethon 会话；敏感凭据，勿外泄 |
| CRAWL_ENABLED | 1 | 抓取调度总开关（后台可临时关闭） |
| CRAWL_CONCURRENCY | 2 | 并发抓取频道数 |
| CRAWL_DELAY_MS | 1200 | 页面请求间隔（毫秒） |
| CRAWL_INTERVAL_SECONDS | 900 | 默认抓取周期 |
| CRAWL_TIMEOUT_SECONDS | 20 | 单次请求超时 |
| CRAWL_RETRIES | 3 | 请求重试次数 |
| CRAWL_BACKFILL_PAGES | 15 | 新频道初始回填页数 |
| CRAWL_PAGES_PER_RUN | 8 | 单轮增量最多页数 |
| CRAWL_HISTORY_PAGES_PER_RUN | 1 | 每轮额外历史回填页数 |
| CRAWL_PROXY | 空 | 抓取代理，http:// 或 socks5:// |
| SEED_CHANNELS | 空 | 首次空库时自动导入的频道，逗号分隔 |
| TRUST_PROXY_HEADERS | 0 | 反代场景下信任 X-Forwarded-For |
| LOG_LEVEL | INFO | 日志级别 |
| DATA_DIR | ./data（容器内 /data） | 应用备份、日志、.secret_key 目录（数据库在 PostgreSQL 容器中） |

### 运行时设置（后台「系统设置」直接修改，立即生效）

抓取并发/间隔/超时/回填页数/退避、频道发现与自动递归添加阈值/每日上限、消息保留天数、搜索统计开关、全局屏蔽词、跨频道内容去重、Bot 每页条数、Bot 限流、订阅提醒开关与每日上限、Web 搜索每页条数等。具体见后台设置页。

---

## 搜索语法

Web 搜索框、Bot 的 /search 以及私聊搜索都支持以下语法（可组合）：

| 语法 | 示例 | 说明 |
| --- | --- | --- |
| 关键词 | 人工智能 | 中文 bigram 全文检索，2 字以上效果最好 |
| 精确短语 | "machine learning" | 双引号内按顺序匹配 |
| 排除词 | -广告 | 排除包含该词的结果 |
| 频道过滤 | channel:techcrunch | 只搜指定公开频道 |
| 媒体类型 | has:photo / type:video | 图片 / 视频 / 文件(document) / 音频(audio) / 投票(poll) |
| 链接 | has:link | 只搜带链接预览的消息 |
| 时间 | after:2026-01-01 before:2026-06-01 date:2026-05-14 | 按发布日期过滤 |
| 浏览量 | min_views:1000 max_views:50000 | 按浏览量过滤 |
| 排序 | sort:newest / sort:relevance | 最新优先 / 相关度优先 |

示例：

~~~
人工智能 channel:ai_frontier after:2026-01-01
"open source" has:link -招聘
电影 date:2026-05-14 sort:newest
~~~

**中文搜索说明**：中文按相邻两字（bigram）建索引，因此任意 2 字及以上的子串都能命中；单字查询会退化为 LIKE 扫描，数据量大时会慢一些，建议至少输入两个字。

---

## 管理后台

| 页面 | 功能 |
| --- | --- |
| 仪表盘 | 消息/频道/用户/抓取队列统计、14 天趋势图、媒体分布、Top 频道、最近抓取 |
| 频道管理 | 添加、批量导入/导出、标签、优先级、抓取周期、立即抓取、历史回填、启停、删除 |
| 频道详情 | 单频道状态、错误信息、最近消息、抓取历史、参数调整 |
| 搜索索引 | 带过滤器的搜索控制台、高亮结果、耗时、删除消息 |
| 内容管理 | 筛选已抓数据、批量隐藏/删除、按筛选条件清理、查看被隐藏消息 |
| 过滤规则 | 关键词/正则规则：抓取时丢弃或隐藏，支持应用到已有数据 |
| 频道发现 | 从消息、链接、转发来源挖掘候选频道；可审核，也可按阈值自动递归添加 |
| 内容整理 | 规范化正文后整理跨频道/全局重复内容，支持隐藏或删除；已有数据可一键扫描 |
| Bot 用户 | 用户列表、语言/偏好、搜索次数、封禁 |
| 日志与监控 | 抓取任务、搜索日志、审计日志、24h 抓取成功率 |
| 系统设置 | 运行时参数、Bot 状态、API Token、系统信息 |
| 备份与导出 | 创建/下载数据库快照、导出频道 JSON、导出消息 JSONL、导入频道、维护操作 |
| 账户设置 | 修改密码、最近登录 |

API Token 在「系统设置 → API 令牌」创建，只显示一次。

### 内容过滤与数据清理

后台提供两层能力，适合处理广告、垃圾信息、违规内容以及误抓数据：

**1. 过滤规则（/filters，抓取前生效）**

| 动作 | 行为 |
| --- | --- |
| reject（丢弃） | 匹配的消息不会写入数据库；点击「应用到已有数据」时会删除已存在的匹配消息 |
| hide（隐藏） | 消息正常入库、可在内容管理里查看，但不会出现在搜索结果和 Bot/API 中 |

匹配方式支持「关键词」（不区分大小写的子串）和「正则表达式」。规则按顺序匹配，reject 优先于 hide。修改规则后立即生效；「将规则应用到已有数据」会扫描现有索引并执行删除/隐藏（大库可能耗时，建议低峰执行）。

**2. 内容管理（/content，数据级操作）**

- 组合筛选：关键词、频道、媒体类型、隐藏状态、日期范围
- 勾选批量：隐藏 / 取消隐藏 / 删除
- 按当前筛选条件一键「删除匹配数据」或「隐藏匹配数据」（二次确认）
- 隐藏的消息不会出现在搜索中，但管理员仍可在内容管理里看到并恢复

> 删除是物理删除（同时更新 FTS 索引与频道统计），不可恢复；建议先隐藏观察，确认无误后再批量删除，并定期下载数据库备份。

**3. 搜索词屏蔽（查询层，后台「系统设置 → 搜索与 Bot」）**

与上面两层作用于“已抓内容”不同，搜索词屏蔽作用于**用户的搜索请求本身**：

- 在「搜索词屏蔽」文本框中每行填写一个词，保存后立即生效
- 匹配规则（不区分大小写）：
  - 普通词：查询中包含该词即拦截，例如 广告
  - re: 前缀：正则表达式，例如 re:加\s*微信
  - exact: 前缀：整个查询必须完全等于该值，例如 exact:某些完整查询
  - 以 # 开头的行和空行会被忽略
- 生效范围：Telegram Bot（命令、私聊、深链、内联模式、翻页）以及公开 API（返回 403）；**Web 管理后台不受限制**，方便管理员审核被屏蔽的内容
- Bot 命中时会提示“该搜索词已被管理员屏蔽，请更换关键词”，内联模式直接返回空结果

三种过滤能力可以组合使用：

| 能力 | 作用对象 | 典型用途 |
| --- | --- | --- |
| 搜索词屏蔽 | 用户查询 | 阻止用户搜索某些敏感词 |
| 结果过滤屏蔽词 | 命中消息的输出结果 | 搜索仍可用，但含相关词的消息不展示 |
| 过滤规则 reject/hide | 抓取入库 / 搜索结果 | 源头丢弃或整条隐藏违规内容 |

---

## REST API

交互式文档：http://服务器:8080/docs

公开 API 需要在请求头带 Token，或使用 query 参数 token=：

~~~bash
TOKEN="tgs_xxxxxxxx"

# 搜索
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8080/api/v1/search?q=人工智能&page=1&per_page=20"

# 频道列表
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8080/api/v1/channels?limit=100"

# 统计
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8080/api/v1/stats"
~~~

返回示例（search）：

~~~json
{
  "query": "人工智能",
  "total": 2,
  "page": 1,
  "pages": 1,
  "per_page": 20,
  "took_ms": 3,
  "items": [
    {
      "id": 42,
      "msg_id": 1200,
      "channel": {"username": "ai_frontier", "title": "AI 前沿"},
      "posted_at": 1796000000,
      "text": "……",
      "snippet": "……",
      "media_type": null,
      "views": 5200,
      "url": "https://t.me/ai_frontier/1200"
    }
  ]
}
~~~

管理 API（/api/admin/*）使用后台登录 Session + X-CSRF-Token，供后台页面调用，不建议第三方集成。

---

## 反向代理与 HTTPS

推荐 Caddy（自动证书）：

~~~
search.example.com {
    reverse_proxy 127.0.0.1:8080
}
~~~

Nginx 示例：

~~~nginx
server {
    listen 443 ssl http2;
    server_name search.example.com;

    ssl_certificate     /path/fullchain.pem;
    ssl_certificate_key /path/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
~~~

设置 BASE_URL=https://search.example.com 与 TRUST_PROXY_HEADERS=1 后重启，Session Cookie 会启用 Secure。

---

## 数据、备份与迁移

- PostgreSQL 数据保存在 Docker 卷 tgsearch-pgdata；应用数据保存在数据目录 /data（backups/、logs/、.secret_key）
- 备份方式：
  - deploy.sh 更新应用前自动执行 pg_dump，输出到 data/backups/pre-update-*.sql
  - 后台「备份与导出」可一键执行 pg_dump 并下载 SQL 备份
  - 手动备份：docker exec tgsearch-db pg_dump -U tgsearch -d tgsearch --clean --if-exists > backup.sql
- 恢复：
  - 停止应用容器（docker stop tgsearch）
  - 执行 docker exec -i tgsearch-db psql -U tgsearch -d tgsearch < backup.sql
  - 启动应用容器
- 不要直接复制正在运行的 PostgreSQL 数据卷来备份；请使用 pg_dump
- 迁移服务器：在新机器部署后恢复 SQL 备份，并复制应用数据目录（.secret_key 一起复制可保持登录状态）
- 建议定期把 SQL 备份下载到其他机器

---

## 数据库与性能（PostgreSQL 双容器）

当前版本只使用 **PostgreSQL 15**，不再使用 SQLite。部署结构固定为两个容器：tgsearch（应用）+ tgsearch-db（数据库），通过 Docker 网络通信。

### 为什么改成 PostgreSQL

- 并发读写、连接池、崩溃恢复和运维工具更成熟；抓取写入与 Bot/Web 查询互不阻塞
- 全文检索使用 tsvector + GIN，中文继续使用 bigram token（"人工智能" 索引为 人工/工智/智能），支持短语相邻匹配和英文前缀
- 后台统计、批量隐藏/删除、内容规则回溯等操作不再受 SQLite 单写者限制
- 数据量增长后可以独立升级数据库容器/机器，应用代码不需要改

### 端口冲突如何处理

- PostgreSQL 容器内部监听 5432，但**不映射到宿主机 5432**
- 默认只绑定 127.0.0.1:55432（deploy.sh 安装时可以修改，脚本禁止 5432），宿主机自带的 PostgreSQL 完全不受影响
- 应用容器通过 Docker 网络用 tgsearch-db:5432 连接，不依赖宿主机端口
- 不要把数据库端口绑定到 0.0.0.0；需要远程管理时建议 SSH 隧道

### 还能单容器吗

- **不能（合理方案）**：PostgreSQL 必须是独立容器或外部托管实例，所以现在是 app + postgres 两个容器
- 把 PostgreSQL 塞进应用容器会导致镜像臃肿、升级/备份复杂、资源隔离差，不推荐
- 如果使用外部托管 PostgreSQL，可以只跑 app 容器，但数据库仍不是单容器的一部分

### 性能与容量

- 默认配置适合个人/小团队：抓取低频写入、搜索读多写少，GIN 索引下中文子串搜索通常毫秒级
- 数据量到千万级或并发搜索很高时：增加 PostgreSQL 资源（shared_buffers/work_mem）、加只读副本，或把搜索交给 Meilisearch/Elasticsearch
- 中文 bigram 索引会占用额外磁盘；用后台消息保留策略控制数据量，并监控仪表盘中的数据库大小
- 仍建议单应用实例：内存调度器和 Bot 长轮询要求单进程；数据库可以独立扩展

### 从旧 SQLite 版本升级

本版本不提供 SQLite 自动迁移。如果旧实例已有数据，建议先在旧版本后台导出 JSONL/频道列表留档，再切换到 PostgreSQL 新部署；消息可通过重新抓取回填。

---

## 常见问题（FAQ）

**Q：添加频道后一直没消息 / 状态是“非公开”或“不存在”？**
- 默认模式要求公开频道且有 username；私有频道、群组、部分地区/年龄限制频道没有公开预览
- 用浏览器无痕模式打开 https://t.me/s/频道名 验证是否能看到消息；看不到就无法索引
- 如果网页预览被限流，可在后台「系统设置 → 用户 API」可选配置 MTProto 用户账号作为采集源
- 频道名拼写错误或频道已被删除会显示“不存在”
- 被 t.me 限流会显示“异常”，系统会自动指数退避，可在频道详情手动重试

**Q：为什么中文必须搜两个字以上？**
中文按 bigram 建索引以支持子串匹配，单字查询会走 LIKE 全表扫描。请尽量输入两个及以上汉字。

**Q：Bot 没反应？**
- 检查后台「系统设置 → Telegram Bot」是否已配置 Token 并启用；查看页面显示的错误信息和容器日志
- 内联模式没结果：确认在 @BotFather 执行过 /setinline
- 如果 Bot 在群组里收不到消息，那是隐私模式导致的，需要 /setprivacy 关闭（不建议）

**Q：忘记管理员密码？**
~~~bash
docker exec -it tgsearch python scripts/reset_password.py --username admin --random
~~~
（如果是用 docker compose 从源码启动的，也可以用 docker compose exec tgsearch python scripts/reset_password.py --username admin --random）

**Q：频道不断报错并自动停用？**
连续多次失败会触发自动停用（默认 20 次），在频道管理里重新启用即可。常见原因是代理失效、t.me 临时限流或频道变为私有。也可在系统设置调大「连续错误自动停用阈值」。

**Q：并发调高会怎样？**
t.me 对匿名预览有频率限制。并发与间隔设置过于激进会导致 429/502，反而更慢。建议保持并发 1-2、间隔 1000ms 以上。

**Q：数据规模能撑多大？**
PostgreSQL + tsvector/GIN 在百万到千万级消息下可以正常工作，具体取决于服务器 CPU/内存/磁盘和查询并发。更大规模建议：
- 缩短消息保留天数（设置 → 索引与数据）
- 限制频道数量与回填深度
- 增加 PostgreSQL 资源，或把搜索层替换为 Meilisearch/Elasticsearch（搜索接口集中在 app/search.py）

**Q：能抓群组/私聊/私密频道吗？**
不能。默认只索引 Telegram 主动公开的频道预览页；可选 MTProto 模式也只读取有 username 的公开频道，不提供群组、私聊、私密频道采集，不绕过任何访问控制。

**Q：如何屏蔽垃圾广告或清理某个频道的数据？**
- 想从源头拦截：在「过滤规则」新增关键词/正则规则，动作为 reject（丢弃）或 hide（隐藏），并点击「应用到已有数据」
- 想清理历史数据：在「内容管理」按频道/关键词/日期筛选后批量隐藏或删除
- 想停止某个频道：在「频道管理」暂停或删除该频道（删除频道会级联删除其消息）

**Q：如何屏蔽某些搜索词，不让 Bot 用户搜索？**
后台「系统设置 → 搜索与 Bot → 搜索词屏蔽」中每行填写一个词并保存，立即生效。支持普通关键词（包含即拦截）、re: 正则、exact: 精确整句匹配；Bot、内联模式和公开 API 会被拦截，Web 管理后台可继续搜索用于审核。注意它只拦截“搜索词”，不会删除已抓取内容；如果要过滤搜索结果或删除内容，请使用「结果过滤屏蔽词」或「过滤规则 / 内容管理」。

**Q：部署脚本支持哪些操作？更新会不会丢数据？**
支持安装、更新应用、卸载、状态/日志。更新前会用 pg_dump 在线备份 PostgreSQL 到 data/backups/pre-update-*.sql，再拉取新应用镜像并重建应用容器；如果新版本健康检查失败会自动回滚旧应用镜像。卸载时可以选择保留数据库卷/配置，下次运行脚本可恢复安装。

**Q：镜像必须自己编译吗？**
不需要。推送代码或打 tag 后，GitHub Actions 会自动运行测试并构建多架构镜像推送到 GHCR；deploy.sh 直接 docker pull 现成镜像，服务器上不编译。前提是 Actions 已成功运行，且镜像包对服务器可见（Public 或 GHCR 登录）。

**Q：PostgreSQL 端口会不会和机器上已有的数据库冲突？**
不会。数据库容器内部是 5432，但宿主机只映射到 127.0.0.1:55432（可在安装时修改，脚本禁止使用 5432），并且只监听本机回环地址。应用通过 Docker 网络访问 tgsearch-db:5432，不经过宿主机端口。详见「数据库与性能」章节。

**Q：为什么是两个容器？能单容器吗？**
应用和 PostgreSQL 分成两个容器：数据库可以独立升级/备份/扩资源，也不会把数据库塞进应用镜像。合理方案下不能用单容器同时跑 PostgreSQL；如果使用外部托管 PostgreSQL，可以只运行应用容器。

**Q：如何防止抓取被 Telegram 限流？**
后台「系统设置 → 抓取与调度」可调整并发数、请求间隔、单轮页数、历史回填页数；「频道管理」可为单个频道设置抓取周期与优先级。建议并发 1-2、间隔 1000ms 以上，并使用代理。系统内置指数退避与连续失败自动停用。

**Q：Docker 下 bind mount 的 ./data 提示权限错误？**
应用容器以 uid 10001 运行：
~~~bash
mkdir -p ./data && sudo chown -R 10001:10001 ./data
~~~
PostgreSQL 使用独立命名卷 tgsearch-pgdata，不需要手动改权限。

**Q：可以多副本/多 worker 部署吗？**
不建议。内存调度器、Bot 长轮询和单实例抓取去重都要求单个应用实例；PostgreSQL 本身支持多连接，但不要直接启动多个应用副本同时抓取。需要横向扩展时请拆分抓取/搜索/Bot 服务。

---

## 合规与免责声明

- 本项目默认通过 Telegram 官方公开网页预览获取公开频道内容，不需要也不涉及用户账号；可选 MTProto 模式需要你自行提供真实账号并登录，风险由使用者承担
- 请自行确认抓取和存储行为符合你所在地区的法律法规以及 Telegram 服务条款；不要用于侵犯隐私、绕过访问控制或传播违法内容
- 频道内容版权归原作者所有；本工具仅提供索引与跳转，不存储媒体文件本体
- 请合理设置抓取频率，避免对 Telegram 造成压力；因使用本项目产生的任何后果由使用者自行承担

---

## 目录结构

~~~
app/                  FastAPI 应用
  crawler/            t.me 预览解析、HTTP 客户端、调度器
  bot/                Telegram Bot（命令、内联、回调、提醒）
  web/                管理后台（Jinja2 + CSS/JS）与 REST API
  services/           维护任务（保留策略、日志清理、优化）
  main.py             应用装配与生命周期
  config.py          环境变量 + 运行时设置
  db.py              PostgreSQL schema / 连接池 / tsvector 索引维护
  search.py          分词、查询解析、搜索与摘要
  repositories.py    数据访问层
deploy.sh             交互式 Docker 部署脚本（安装/更新/卸载/版本检测）
Dockerfile            镜像构建（GitHub Actions 使用）
docker-compose.yml    从源码构建/本地开发
.env.example          环境变量模板
.github/workflows/docker.yml  GitHub Actions：测试 + 多架构镜像推送 GHCR
tests/                pytest 单元与集成测试
scripts/              重置密码、演示数据、预览/验证工具
docs/                 界面截图与内部设计文档
docker/               entrypoint
~~~

## 开发

~~~bash
pip install -r requirements-dev.txt
pytest -q
~~~

- Python 3.12+
- 测试完全离线，不会访问 Telegram
- 后台 UI 无 CDN 依赖，可完全离线运行

## License

MIT（可按需修改）。使用前请阅读上方合规与免责声明。
