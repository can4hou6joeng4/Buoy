# AnyRouter 账号密码换取签到凭据流程

本文记录 Buoy 当前已通过浏览器和 GitHub Actions 验证的账号凭据恢复链路。目标是让每日签到继续由
GitHub Actions 执行，同时在 `access_token` / `new_api_has_session` 缺失或明确失效时，使用长期登录凭据自动恢复。

## 结论

账号密码不能直接用于签到。完整链路由四段组成：

1. Playwright 访问登录页并取得 WAF Cookie。
2. 已有 `new_api_has_session` 时调用刷新接口静默换取 `access_token`；否则用 `username/password` 登录。
3. 调用 `/api/user/self` 验证新令牌，并只提取真实名称等白名单字段。
4. 使用 `Authorization: Bearer <access_token>` 调用签到接口；账号配置发生变化时，写回 GitHub `production` Environment Secret。

```text
账号 JSON
  -> GET /login（Playwright，仅获取 WAF Cookie）
  -> POST /api/user/auth/refresh（可选，使用 new_api_has_session）
  或 POST /api/user/login?turnstile=
  -> 响应 data.access_token + data.user.id
  -> Set-Cookie: new_api_has_session
  -> GET /api/user/self（验证 Bearer 令牌，提取 display_name）
  -> GET /api/user/checkin（读取 enabled 与 stats.checked_in_today）
       -> checked_in_today=true：幂等成功，不再 POST
       -> enabled=false：记录站点未开放签到，不再 POST
       -> 状态不明确：继续 POST，避免接口演进导致漏签
  -> POST /api/user/checkin（由 GitHub Actions 执行每日签到）
  -> 接口失败（WAF/鉴权/网络）且 BROWSER_CHECKIN_ENABLED=true
       -> Playwright 打开 /sign-in 完成 ESA 挑战
       -> 在页面上下文依次登录、GET /api/user/self、GET /api/user/checkin、POST /api/user/checkin
  -> 更新 production/ANYROUTER_ACCOUNTS
```

## 输入和持久字段

首次输入只需要：

```json
[
  {
    "username": "登录用户名或邮箱",
    "password": "登录密码"
  }
]
```

刷新后的持久格式为：

```json
[
  {
    "name": "AnyRouter 服务端显示名称",
    "username": "登录用户名或邮箱",
    "password": "登录密码",
    "cookies": {
      "new_api_has_session": "登录接口签发的 HttpOnly 登录会话"
    },
    "access_token": "登录/刷新接口签发的短期访问令牌",
    "access_expires_at": "访问令牌到期时间",
    "api_user": "登录响应中的用户 ID"
  }
]
```

`username/password` 必须继续保留，因为登录会话过期后只能依靠长期认证材料重新登录。`access_token` 约 15 分钟
有效，后续运行会优先用 `new_api_has_session` 静默刷新。账号 JSON、临时输出和本地隔离文件必须使用 `0600`
权限，且不得进入 Git。

## 接口协议

### 1. 获取 WAF Cookie

- 页面：`GET https://anyrouter.top/login`
- 执行器：隔离的 Playwright Chromium Context
- 需要的 Cookie：`acw_tc`、`cdn_sec_tc`、`acw_sc__v2`
- 目的：通过站点入口建立 WAF 请求上下文，不读取浏览器密码、Cookie 存储或既有用户配置

缺少任意 WAF Cookie 时终止，不继续提交账号密码。

### 2. 获取访问令牌

优先静默刷新（已有 `new_api_has_session` 时）：

- 方法：`POST`
- URL：`https://anyrouter.top/api/user/auth/refresh`
- 请求头：`Referer: https://anyrouter.top/profile`、`X-Requested-With: XMLHttpRequest`
- Cookie：WAF Cookie 和 `new_api_has_session`
- 请求体：无

静默刷新不可用时回退登录：

- 方法：`POST`
- URL：`https://anyrouter.top/api/user/login?turnstile=`
- `Content-Type`：`application/json`
- `Origin`：`https://anyrouter.top`
- `Referer`：`https://anyrouter.top/login`
- Cookie：上一步的 WAF Cookie

请求体：

```json
{
  "username": "...",
  "password": "..."
}
```

两种接口都返回同一套 auth bundle。只读取以下结果：

- JSON `success`
- JSON `data.access_token`，保存为 `access_token`
- JSON `data.access_expires_at`，保存为 `access_expires_at`
- JSON `data.user.id`，保存为 `api_user`
- 响应 Cookie `new_api_has_session`，保存为 `cookies.new_api_has_session`

不得记录请求体、完整响应体、`Set-Cookie`、访问令牌或登录会话值。

> 2026-11 站点版本 `v1.0.0-rc.52` 实测：旧的 `session` cookie 与 `new-api-user` 请求头已不再被
> `/api/user/self` 接受，会返回 401 `AUTH_UNAUTHORIZED`。

### 3. 验证凭据和真实名称

- 方法：`GET`
- URL：`https://anyrouter.top/api/user/self`
- 请求头：`Authorization: Bearer <access_token>`
- Cookie：WAF Cookie 和 `new_api_has_session`

该接口响应含有 `display_name`、`username`、`id`、额度字段，同时还可能包含
`password`、`original_password` 等敏感字段。因此实现采用严格白名单：

- 名称：优先 `display_name`，为空时使用 `username`
- 额度：只读取 `quota` 和 `used_quota`
- 不返回、不打印、不持久化完整 `/api/user/self` 数据

生产日志通过 `SHOW_ACCOUNT_NAMES=true` 单独展示真实名称。该开关不等同于
`SHOW_SENSITIVE_INFO=true`，不会因此公开余额。

### 4. 签到

签到前先调用 `GET /api/user/checkin` 读取当天状态：

- 响应 `data.enabled=false`：站点当前未开放签到，记录为账号失败但不再 `POST`；
- `data.enabled=true` 且 `data.stats.checked_in_today=true`：按幂等成功处理，不再 `POST`；
- `checked_in_today=false`：继续提交签到；
- 非 200、非 JSON、字段缺失或类型异常：继续原 `POST` 流程，避免接口演进导致漏签。

状态预检只用于减少重复请求，不替代真正的签到。工作流每天计划于北京时间 08:17、12:43、20:29 运行，
后两个槽位用于补跑和兜底；状态预检可以让当天后续运行不再重复调用签到接口。

签到请求：

- 方法：`POST`
- URL：`https://anyrouter.top/api/user/checkin`
- 请求头：`Authorization: Bearer <access_token>`、`X-Requested-With: XMLHttpRequest`
- 请求体：无；仅在站点启用 Turnstile 时追加 `?turnstile=<token>`
- Cookie：WAF Cookie 和 `new_api_has_session`

成功响应包含 `data.quota_awarded`，可能同时包含 `data.checkin_date`。实现会校验已出现字段的可信性：
`quota_awarded` 必须是非负整数，`checkin_date` 必须是合法的 `YYYY-MM-DD`；字段存在但异常时记为“签到结果无法验证”，
不会向通知层报告未经确认的奖励。若当天已签到，服务端会返回业务错误文案；实现将“今日已签到 / 重复签到”等视为
幂等成功。业务文案中出现 `请求次数过多`、`限流`、`too many requests` 等限流特征时，按上游限流熔断后续账号。

独立刷新脚本只负责刷新和验证凭据，不调用该接口。签到仍由 `.github/workflows/checkin.yml` 的计划任务执行。

### 5. WAF 频率控制

阿里云 ESA 在短时间内收到过多请求时会返回 HTTP 403 HTML，正文包含 `Denied by http_ratelimit` 和
`RuleID: 21888958`；也可能返回 HTTP 200 HTML 的 JS 挑战页（含 `acw_sc__v2` / `arg1=`）。这两类响应都不是
账号凭据失效，处理方式为：

- 归类为 `waf_rate_limited` 上游故障，不计入账号失败；
- 优先尝试下面的浏览器完整流程兜底；
- 兜底也失败时停止本次运行后续账号的浏览器和 HTTP 请求，避免延长封禁；
- 工作流在账号之间等待 `ACCOUNT_DELAY_SECONDS`（默认 300 秒）后再处理下一个账号。

### 6. 浏览器完整流程兜底

接口路径被 WAF、鉴权或网络错误阻断时，可以设置 `BROWSER_CHECKIN_ENABLED=true` 启用浏览器兜底。该流程要求
账号同时配置 `username` 和 `password`，执行顺序为：

1. 启动隔离的 Playwright Chromium，打开 `GET https://anyrouter.top/sign-in`；
2. 等待页面完成 ESA 挑战并取得 `acw_tc`、`cdn_sec_tc`、`acw_sc__v2`；
3. 在登录页上下文执行同源 `fetch`：`POST /api/user/login?turnstile=`，携带账号密码；
4. 从浏览器上下文读取 `new_api_has_session`，保存登录返回的 `access_token`、`access_expires_at`、`api_user`；
5. 打开 `/profile`，在页面上下文依次调用 `GET /api/user/self`、`GET /api/user/checkin` 和
   `POST /api/user/checkin`，请求头与站点自身签到请求一致（`Authorization: Bearer`、`X-Requested-With`，
   由浏览器自动补充 `Referer` / `Origin`）；状态预检与接口流程使用同一套幂等判断；
6. 签到成功后，本次运行的剩余账号直接复用浏览器流程，避免继续用 httpx 撞击 WAF。

浏览器流程与接口流程共用同一套账号字段和幂等判断。浏览器启动失败、缺少 WAF cookies 等本地问题按普通账号
失败处理；TLS、连接超时、挑战页等上游问题按 `upstream_fault` 处理并熔断。设置
`BROWSER_CHECKIN_ENABLED=false` 可完全关闭该兜底。Composite Action 对应输入为
`browser-checkin-enabled`。

## 何时自动刷新

以下情况允许自动刷新或登录：

- `access_token` 或 `api_user` 尚未生成。
- 访问令牌已过期；此时优先用 `new_api_has_session` 静默刷新。
- `/api/user/self` 返回 HTTP `401/403`（且不是 WAF 限流页面）。
- `/api/user/self` 返回明确的未登录、登录过期或用户无效文案。

以下情况不得误判为凭据过期：

- HTTP `5xx`、超时、网络错误。
- 数据库只读、连接数过多、网关错误等上游服务故障。
- 阿里云 ESA 返回的 HTTP `403` HTML 限流页（`Denied by http_ratelimit`）。
- 无法解析的临时响应。

登录接口的“用户名或密码错误，或用户已被封禁”无法从协议层继续拆分。只有在账号所有者确认封禁后，才应从活动
账号数组移除；建议把原对象放入本地 `0600` 隔离文件，而不是不可恢复地删除。

## 直接使用

安装项目依赖和 Playwright Chromium：

```bash
uv sync
uv run playwright install chromium
```

默认从 `~/.env` 读取：

```ini
[Anyrouter]
ANYROUTER_ACCOUNTS_FILE=/absolute/path/to/anyrouter-accounts.json
```

刷新并显示服务端真实名称：

```bash
uv run python scripts/refresh_anyrouter_credentials.py \
  --output anyrouter-refreshed-accounts.json \
  --show-account-names
```

如果输入文件仍是尚未清理的原始 10 账号数组，可一次性排除已由账号所有者确认封禁的第 9 个账号：

```bash
uv run python scripts/refresh_anyrouter_credentials.py \
  --exclude-index 9 \
  --output anyrouter-refreshed-accounts.json \
  --show-account-names
```

> 该参数按当前输入数组的序号工作。完成隔离后，活动文件只剩 9 个有效账号，后续刷新不要再传
> `--exclude-index 9`，否则会误排除新的第 9 个有效账号。

也可以显式提供输入文件：

```bash
uv run python scripts/refresh_anyrouter_credentials.py \
  --input examples/anyrouter-accounts.example.json \
  --output anyrouter-refreshed-accounts.json
```

脚本行为：

- 不执行签到。
- 不覆盖输入文件。
- 任意活动账号失败时退出并且不生成部分结果。
- 输出使用临时文件加原子替换，最终权限固定为 `0600`。
- 终端不显示密码、访问令牌、登录会话、Cookie、完整登录响应或完整用户资料响应。

确认输出后写入 GitHub Environment Secret：

```bash
gh secret set ANYROUTER_ACCOUNTS \
  --env production \
  --repo can4hou6joeng4/Buoy \
  < anyrouter-refreshed-accounts.json
```

## GitHub Actions 写回

生产环境需要：

- Secret `ANYROUTER_ACCOUNTS`：账号数组。
- Secret `BUOY_SECRET_SYNC_TOKEN`：限当前仓库、具有 Environments 读写权限的 fine-grained PAT。
- Variable `SHOW_ACCOUNT_NAMES=true`：显示账号真实名称，但继续隐藏余额。
- Variable `BROWSER_CHECKIN_ENABLED`：接口失败时是否启用浏览器兜底；未设置时内置工作流默认为 `true`。

工作流执行顺序：

1. 使用 Secret 中已有 `access_token` 验证账号。
2. 令牌过期时用 `new_api_has_session` 静默刷新；会话失效时才使用 `username/password` 登录。
3. 本次运行立即继续签到；接口被 WAF/网络故障阻断时，按 `BROWSER_CHECKIN_ENABLED` 决定是否切换浏览器完整流程。
4. 凭据或真实名称发生变化时，生成 Runner 临时 JSON。
5. 使用 `BUOY_SECRET_SYNC_TOKEN` 更新 `production/ANYROUTER_ACCOUNTS`。
6. 清空 Runner 临时文件。

旧的 `ANYROUTER_ACCOUNT_*` Secret 可以继续保留，但内置工作流不会读取它们，避免旧覆盖值破坏刷新结果。

### 写回失败与授权检查

Telegram 通知在 Python 签到阶段发送，早于 Secret 写回。因此收到成功通知不代表新配置已持久化，
真实名称变化也会触发写回。缺少同步 token 或写回失败时，工作流清空临时文件并保持失败退出。

写回失败后使用本次同步 Token 对身份、仓库和 Environment 公钥接口进行只读诊断，
只打印白名单响应头，不输出响应体。身份 401、仓库 403/404、公钥 403 分别帮助定位
Token 有效性、仓库授权和 Environments 权限或环境访问限制；诊断自身失败不覆盖原始失败状态。

若 Environment Secret 公钥 API 返回 HTTP 403，核对 `BUOY_SECRET_SYNC_TOKEN` 对应的 Fine-grained PAT：

- Resource owner 正确，Repository access 包含实际运行的仓库。
- Repository permissions → **Environments → Read and write**；普通 Secrets 权限不能替代它。
- token 未过期，且满足适用的审批和访问限制。
- 换 token 后更新 `production` 的 Environment secret；环境级同名 Secret 优先于仓库级，只改后者可能无效。

本地 `gh secret set` 成功不能证明 Actions 中的 PAT 有权限，两者可能使用不同认证材料。
代码或 workflow `permissions` 不能为该 PAT 增加授权；其他错误应依据 `gh` 原始错误排查。
完整操作路径见 [README 的 Secret 写回失败排障](../README.md#secret-写回失败排障)。不要读取或打印 token 来排障。

授权修正后的真实验收必须实际进入写回分支，确认 `gh secret set` 成功并出现
“已更新 production 环境的 ANYROUTER_ACCOUNTS”；仅运行变绿或无需更新不算验证成功。
不要故意破坏有效凭据来触发刷新；若仍为 403，停止并继续核对授权，不循环重试。

## 安全边界

- 仓库是公开的，任何真实账号名称都会出现在公开 Actions 日志中；这是显式启用
  `SHOW_ACCOUNT_NAMES=true` 后的预期行为。
- 不要设置 `SHOW_SENSITIVE_INFO=true`，除非同时接受公开余额等信息。
- 不要把账号 JSON、Runner 临时文件或失败响应正文添加到构建产物。
- 不要用完整 `/api/user/self` 响应替代白名单字段整理。
- 不要在日志、通知或排障材料中输出 `access_token`、`new_api_has_session` 或密码。
- 同步 Token 应使用最小权限 fine-grained PAT，不应长期使用宽权限 OAuth Token。
