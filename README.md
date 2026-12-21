# 🛟 Buoy

> 基于 Python 的 AnyRouter 多账号自动签到工具，支持多种通知方式和智能隐私保护 </br>
> 🩷 本项目基于 [anyrouter-check-in](https://github.com/millylee/anyrouter-check-in) 实现核心签到功能，特别感谢 [Milly](https://github.com/millylee) 的付出与开源精神！

相关项目：[Tide](https://github.com/can4hou6joeng4/Tide) —— 掘金每日签到与抽奖播报。

[![License](https://img.shields.io/badge/license-BSD--2--Clause-green.svg)](LICENSE)

## 功能特性

> 版本更新内容可查看 [CHANGELOG](CHANGELOG.md)

### 核心功能
- [x] 单个/多账号自动签到
- [x] 多平台通知，并且支持通过 Stencil 模板自定义通知内容
- [x] 隐私保护和账号信息脱敏
- [x] 同时支持 Fork 定时运行、Composite Action 调用两种方式

### 隐私保护

工具支持智能隐私保护：

> 隐私保护不影响通知内容，仅作用于 GitHub Actions Step Summary 以及 GitHub Action 的日志。

- **公开仓库**：自动脱敏账号名称和余额信息
- **私有仓库**：显示完整信息
- **手动控制**：通过 `ACTIONS_RUNNER_DEBUG` 或 `SHOW_SENSITIVE_INFO` 环境变量控制强制展示

## 使用方式

### 方式一：Fork 后定时签到

1. **Fork 本仓库**
  - 点击右上角 "Fork" 按钮

2. **获取账号信息**
  - 访问 [AnyRouter](https://anyrouter.top/register?aff=sL91) 并登录
  - 推荐直接记录登录用户名和密码；首次运行会自动登录并获取新版访问令牌与 `new_api_has_session` 登录 cookie
  - 也可以从浏览器开发者工具 > Application > Cookies 获取 `new_api_has_session`，无需手动寻找短期 `access_token`

3. **配置环境变量**
  - 进入 fork 后仓库的 `Settings` > `Environments` > `Environment secrets`
  - 创建名为 `production` 的环境
  - 参考 [账号配置](#账号配置) 添加环境变量

4. **启用 Actions**
  - 进入 `Actions` 选项卡
  - 启用 Actions，工作流将按以下三个每日槽位自动运行，错开整点高峰并保留补跑机会：

| 用途 | 北京时间（UTC+8） | UTC | Cron |
| --- | --- | --- | --- |
| 主运行 | 08:17 | 00:17 | `17 0 * * *` |
| 补跑 | 12:43 | 04:43 | `43 4 * * *` |
| 兜底 | 20:29 | 12:29 | `29 12 * * *` |

> ⚠️ 关于签到时间的特别说明：
> - GitHub Actions 的计划任务可能[延迟或漏触发](https://docs.github.com/zh/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)，无法保证准点或当天必定执行。错峰和冗余槽位只能降低漏签风险；必要时可在 Actions 页面通过 `Run workflow` 手动补跑。
> - AnyRouter 当前为每日签到一次。每次运行先检查当天状态，已签到的账号跳过重复签到请求；每日首次真实签到成功后会发送一次通知，同日后续确认已签到的补跑仍不重复发送。
> - 需要人工补发一次通知时，可在 `Run workflow` 中填写 `notify_triggers=always`；该值只覆盖本次手动运行，不会修改仓库变量。

签到成功后将在 Summary 面板展示签到结果：

<details>
<summary>脱敏示例（公开仓库默认展示）</summary>

![签到成功脱敏示例](/assets/check-in-success-desensitization.png)

</details>

<details>
<summary>非脱敏示例（私有仓库或开启调试模式）</summary>

![签到成功示例](/assets/check-in-success.png)

</details>

### 方式二：在自有仓库中使用 Composite Action

先参照 [方式一](#方式一fork-后定时签到) 中的内容配置环境变量。然后在您的仓库中创建 `.github/workflows/checkin.yml` 文件：

```yaml
name: AnyRouter 自动签到
on:
  schedule:
    - cron: '17 0 * * *'   # 北京时间 08:17，主运行
    - cron: '43 4 * * *'   # 北京时间 12:43，补跑
    - cron: '29 12 * * *'  # 北京时间 20:29，兜底
  workflow_dispatch:

jobs:
  checkin:
    runs-on: ubuntu-latest
    steps:
      - name: 执行签到
        uses: can4hou6joeng4/Buoy@main
        with:
          # 从环境变量加载账号信息
          accounts: ${{ secrets.ANYROUTER_ACCOUNTS }}
          # 可选：是否显示敏感信息，默认为 `false`
          show-sensitive-info: false
          # 可选：配置通知方式
          dingtalk-notif-config: ${{ secrets.DINGTALK_NOTIF_CONFIG }}
          email-notif-config: ${{ secrets.EMAIL_NOTIF_CONFIG }}
          telegram-notif-config: ${{ secrets.TELEGRAM_NOTIF_CONFIG }}
          # 可选：通知触发条件，默认在失败、任意账号余额变化、新增账号首次建立基线、任意账号成功签到时通知
          notify-triggers: failed,balance_changed,first_seen,success
          # 可选：账号之间的请求间隔秒数，默认 300，用于规避 WAF 频率控制
          account-delay-seconds: 300
          # 可选：接口签到被 WAF/网络故障阻断时，改用完整浏览器会话兜底，默认 true
          browser-checkin-enabled: true
          # ... 其他通知配置
```

## 配置说明

### 账号配置

- `name`（可选）：账号显示名称
- `access_token`：新版 Bearer 访问令牌（约 15 分钟有效）；可省略，配置 `username/password` 或 `new_api_has_session` 时自动获取/刷新
- `cookies`：登录会话 cookie，新版为 HttpOnly 的 `new_api_has_session`；配置 `username/password` 时可省略，由工作流首次运行自动获取
- `api_user`：API 用户 ID；配置 `username/password` 时可省略，由工作流首次运行自动获取
- `username` / `password`（推荐，成对配置）：用于自动登录，并在访问令牌/登录会话失效时刷新凭据

> 2026-11 站点改版后，旧的 `session` cookie + `new-api-user` 请求头已失效；请使用上述新版字段。

完整接口链路、独立刷新工具和封禁账号处理方式见
[AnyRouter 账号密码换取签到凭据流程](docs/anyrouter-credential-login-flow.md)。可直接使用的输入模板位于
[`examples/anyrouter-accounts.example.json`](examples/anyrouter-accounts.example.json)。

#### 凭据自动刷新（Fork 定时工作流）

内置的 Fork 工作流按上述三个每日槽位执行签到。启用自动刷新后，正常情况下直接复用 `access_token`；
令牌过期时使用 `new_api_has_session` 静默刷新；登录会话也失效时才使用 `username/password` 重新登录。
刷新成功后，本次运行立即继续签到，并把新的账号配置写回
`production` 环境中的 `ANYROUTER_ACCOUNTS` Secret，供后续定时运行使用。

在仓库的 `Settings` > `Environments` > `production` > `Environment secrets` 中配置：

1. `ANYROUTER_ACCOUNTS`：账号数组。首次启用时可以只提供登录凭据；第一次成功运行后会自动补全
   `access_token`、`cookies.new_api_has_session` 和 `api_user`。
2. `BUOY_SECRET_SYNC_TOKEN`：只授予当前仓库访问权、并把仓库 `Environments` 权限设为
   `Read and write` 的 fine-grained PAT。工作流默认的 `GITHUB_TOKEN` 不能管理 Environment Secrets。

```json5
[
  {
    "name": "账号1",
    "username": "登录用户名或邮箱",
    "password": "登录密码"
  },
  {
    "name": "账号2",
    "username": "登录用户名或邮箱",
    "password": "登录密码",
    "cookies": {
      "new_api_has_session": "现有登录会话，可选"
    },
    "access_token": "现有访问令牌，可选",
    "api_user": "现有用户 ID，可选"
  }
]
```

> 安全说明：自动恢复不可能在没有长期认证材料的情况下完成，因此 GitHub Environment Secret 中会保存
> AnyRouter 登录密码。同步令牌不得使用经典 PAT 的宽泛权限；应限制到当前仓库和 Environment secrets 写入。
> 刷新结果只会写入权限为 `0600` 的 Runner 临时文件，日志和 Step Summary 不会输出密码、访问令牌、登录 cookie 或完整账号 JSON。

#### 账号请求间隔与 WAF 频率控制

AnyRouter 的阿里云 ESA WAF 会对短时间内的重复请求返回 HTTP 403 HTML（`Denied by http_ratelimit`），
也可能返回 HTTP 200 HTML 的 JS 挑战页。Fork 工作流和 Composite Action 默认在账号之间等待 300 秒
（`ACCOUNT_DELAY_SECONDS`，Composite Action 也可用 `account-delay-seconds` 输入覆盖）；本地直接运行默认为 0。

接口签到因 WAF、鉴权或网络错误未完成时，内置工作流和 Composite Action 默认启用
`BROWSER_CHECKIN_ENABLED=true`：为该账号启动一次隔离的 Playwright 浏览器，在真实登录页完成 WAF 校验后，
由同一页面上下文登录、查询余额并签到。浏览器流程成功后，本次运行剩余账号直接复用浏览器流程，避免继续用
httpx 撞击 WAF；浏览器流程也失败时，将该账号归为 `upstream_fault`，停止本次运行剩余请求，并在通知中说明，
不会误报为账号凭据失效。该兜底要求账号配置同时包含 `username` 和 `password`；只保存 `access_token` /
`new_api_has_session` 的账号无法使用。设置 `BROWSER_CHECKIN_ENABLED=false` 可完全关闭。

签到前会先调用 `GET /api/user/checkin` 读取当天状态：`data.stats.checked_in_today=true` 时直接按幂等成功处理，
不再重复 `POST`；`data.enabled=false` 时记录站点未开放签到，也不再提交。该请求只用于减少重复请求，
响应缺失、非 JSON、非 200 或字段类型异常时仍会继续原签到流程，避免接口演进导致漏签。成功响应中的
`data.quota_awarded` 与 `data.checkin_date` 一旦出现就会校验：额度必须是非负整数，日期必须是合法的
`YYYY-MM-DD`；字段异常时记为无法验证，不会向通知层报告未经确认的奖励。
真实签到成功后会再次请求 `GET /api/user/self` 刷新余额，通知与余额历史使用签到后的额度；刷新失败不会改变
已确认的签到成功状态与奖励，日志会记录告警并沿用签到前余额快照。

> 兼容性说明：仓库内置的 Fork 工作流只加载 `ANYROUTER_ACCOUNTS`，并以它作为自动写回的唯一持久化目标；
> 已经存储在 Environment 中的 `ANYROUTER_ACCOUNT_*` Secret 不会被该工作流读取。复合 Action 和本地运行仍支持
> 下文的 `ANYROUTER_ACCOUNT_*` 前缀配置，但启用自动写回时不要同时向进程注入这类覆盖值。

如需在公开 Actions 日志中显示服务端真实账号名称，但继续隐藏余额，请设置 Environment Variable
`SHOW_ACCOUNT_NAMES=true`。真实名称优先取 `/api/user/self` 的 `display_name`，其次取 `username`。

#### Secret 写回失败排障

Telegram 通知在 Python 签到阶段发送，随后才执行 Secret 写回；收到成功通知不代表账号配置已持久化。
凭据或真实名称变化都可能触发写回。写回失败时工作流仍会失败，并清空 Runner 临时文件，不会忽略错误。

写回失败后，工作流使用同一个同步 Token 只读检查身份、目标仓库和 Environment 公钥接口，
仅输出 HTTP 状态、接口要求的权限和 Token 有效期等白名单响应头，不输出响应体或凭据。
身份接口 401 时检查 Token 是否有效；仓库接口 403/404 时检查仓库选择、Resource owner 和访问限制；
身份及仓库可访问但公钥接口 403 时，重点核对 Environments 权限和环境访问限制。

若 `gh secret set` 的 Environment Secret 公钥 API 返回 HTTP 403，请检查实际存入
`BUOY_SECRET_SYNC_TOKEN` 的 Fine-grained PAT（不是本地 `gh` 登录所用的 token）：

1. 在 GitHub `Settings > Developer settings > Personal access tokens > Fine-grained tokens` 中确认
   Resource owner 正确，Repository access 包含运行工作流的仓库（Fork 用户应选择自己的仓库）。
2. Repository permissions 的 **Environments 必须为 Read and write**；普通 Secrets 权限不能替代它。
3. 检查 token 有效期，以及适用的组织审批、访问限制。
4. 更换 token 后，在仓库 `Settings > Environments > production > Environment secrets` 更新
   `BUOY_SECRET_SYNC_TOKEN`。环境级同名 Secret 优先于仓库级 Secret，只更新仓库级值可能不会生效。

代码或 workflow 的 `permissions` 不能补足 PAT 权限；非 403 错误应按 `gh` 原始错误排查，不一概归因于授权。
修正授权后，只有运行实际进入写回分支并出现“已更新 production 环境的 ANYROUTER_ACCOUNTS”，才算验证写回成功；
仅工作流变绿或提示无需更新不算。不要为验证而故意破坏有效凭据，也不要在日志或排障材料中粘贴 token、账号 JSON。

支持两种配置方式，可以同时使用（账号会自动合并并去重）：

#### 方式一：使用 `ANYROUTER_ACCOUNTS`（数组格式）

适合一次性配置所有账号：

```json5
[
  {
    "name": "账号1",
    "username": "登录用户名或邮箱",
    "password": "登录密码",
    "cookies": {
      "new_api_has_session": "..."
    },
    "access_token": "...",
    "api_user": "12345"
  },
  {
    "name": "账号2",
    "cookies": {
      "new_api_has_session": "..."
    },
    "api_user": "67890"
  }
]
```

#### 方式二：使用 `ANYROUTER_ACCOUNT_*` 前缀（单账号格式）

适合独立管理每个账号，或者用于覆盖 `ANYROUTER_ACCOUNTS` 中的配置（详见[下一小节](#字段覆盖功能)）。

```bash
# 每个账号使用独立的环境变量
ANYROUTER_ACCOUNT_ALICE='{"name": "Alice", "cookies": {"new_api_has_session": "..."}, "api_user": "12345"}'
ANYROUTER_ACCOUNT_BOB='{"name": "Bob", "cookies": {"new_api_has_session": "..."}, "api_user": "67890"}'
```

#### 字段覆盖功能

如果 `ANYROUTER_ACCOUNTS` 中的账号有 `api_user` 字段，系统会自动查找后缀包含该 `api_user` 值的 `ANYROUTER_ACCOUNT_*` 环境变量，并用其中的字段覆盖原有配置。这样您可以只更新登录凭据而无需重复填写其他字段：

```bash
# 在 `ANYROUTER_ACCOUNTS` 中配置完整的账号信息
ANYROUTER_ACCOUNTS='[{"name": "Alice", "api_user": "12427", "cookies": { "new_api_has_session": "old_session" }}]'

# 使用 api_user 匹配，只包含 `cookies`/`access_token` 字段
# 以下格式都能匹配 `api_user="12427"` 的账号：
ANYROUTER_ACCOUNT_12427='{"cookies": { "new_api_has_session": "new_session" }}'  # ✅
ANYROUTER_ACCOUNT_12427_ALICE='{"access_token": "new_token"}'  # ✅ 可添加可读后缀
12427_ANYROUTER_ACCOUNT_ALICE='{"cookies": { "new_api_has_session": "new_session" }}'  # ❌ 必须以 `ANYROUTER_ACCOUNT_` 开头
```

### 通知配置

本系统支持多平台通知：
- [x] 邮箱：`EMAIL_NOTIF_CONFIG`
- [x] [钉钉机器人](https://open.dingtalk.com/document/robots/custom-robot-access)：`DINGTALK_NOTIF_CONFIG`
- [x] [飞书机器人](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot)：`FEISHU_NOTIF_CONFIG`
- [x] [企业微信](https://developer.work.weixin.qq.com/document/path/99110)：`WECOM_NOTIF_CONFIG`
- [x] [PushPlus](https://www.pushplus.plus/)：`PUSHPLUS_NOTIF_CONFIG`
- [x] [Server 酱](https://sct.ftqq.com/)：`SERVERPUSH_NOTIF_CONFIG`
- [x] [Bark](https://bark.day.app/)：`BARK_NOTIF_CONFIG`
- [x] [Telegram Bot](https://core.telegram.org/bots)：`TELEGRAM_NOTIF_CONFIG`

除了 Bark、邮箱和 Telegram 外，其余平台的配置字段均有两种用法：
- 设置为纯字符串：代表 WebHook、Key 或者 Token，此时将使用 [默认配置](/src/notif/configs) 发送通知。
- 设置为 JSON：高级配置，此时可设置模板样式（`template`），或者一些平台配置（`platform_settings`）。具体可查看：
  - [默认配置](/src/notif/configs)
  - [.env.test.example](.env.test.example) 中的简单示例
  - [自定义通知模板](#自定义通知模板)，展示自定义模板的使用方法，并展示了一些配置后的示例效果

Telegram 表格在本次有真实签到时会在额度表追加 `🎁 签到奖励` 列，并将额度列标为「签到后额度」，直接显示每个账号本次获得的奖励，避免与余额变化混淆。

您可以在 `Environment secrets` 中添加相应的敏感配置。如下图所示：
<img src="/assets/github-env-notif-config-example.png" alt="环境变量配置示例" width="500" style="max-width: 100%;" />

像 `NOTIFY_TRIGGERS` 这种非敏感配置，更推荐使用仓库变量（`Settings > Secrets and variables > Actions > Variables`）管理。

#### 通知时机

从 [v1.3.1] 版本开始，支持通过环境变量 `NOTIFY_TRIGGERS` 设置通知的触发时机。取值范围参考 [`NotifyTrigger`](src/notif/models/notify_trigger.py)：
- `balance_changed`：任意账号检测到实际余额变化
- `first_seen`：任意新增账号首次成功获取余额并建立基线
- `failed`：任意账号签到失败
- `success`：任意账号签到成功
- `always`：总是发送
- `never`：从不发送

[默认配置](src/notif/trigger_manager.py#L11)为 `NOTIFY_TRIGGERS='failed,balance_changed,first_seen,success'`，即账号失败、任意账号余额变化、新增账号首次建立余额基线，或每日首次真实签到成功时发送提醒。

当所有账号均确认「今日已签到」且本次无需新签到时，跳过同日重复的成功通知，即使余额或已用额度发生变化，也不再重复发送 Telegram、邮件等提醒。判断使用站点返回的当天签到状态；到下一签到日重新执行签到后，恢复按上述触发器通知。部分账号失败、上游故障或签到状态尚未确认时仍按原规则处理；余额缓存与凭据写回照常执行。显式配置 `always` 仍会每次通知，`never` 仍优先禁止通知。

Fork 本仓库内置的 workflow 默认读取仓库变量 `NOTIFY_TRIGGERS`，若未配置则回退到 `failed,balance_changed,first_seen,success`。您也可以在 Composite Action 中通过 `notify-triggers` 输入覆盖默认值。

您可通过设置该环境变量达到自定义通知时机的目的，比如将 `NOTIFY_TRIGGERS` 设置为 `failed,balance_changed,first_seen,success`，则会在账号失败、任意账号余额变化、新增账号首次验证成功，以及每日首次真实签到成功时发送提醒。

<details>
<summary>旧版本（本次变更前）默认通知时机为：</summary>

- 首次运行时
- 余额发生变化时
- 某个账号签到失败时

</details>

#### 时间配置

从 [v1.4.0] 版本开始，支持：

- 环境变量 `TZ` 自定义通知中的时间戳时区。
  - 在 `Environment secrets` 中添加名为 `TZ` 的环境变量
  - 值设置为标准时区标识符，例如：
    - `Asia/Shanghai`：中国时区（UTC+8）
    - `America/New_York`：美国东部时区
    - `UTC`：协调世界时
  - 如果不配置，默认使用 `Asia/Shanghai`（中国时区）
- 环境变量 `TIMESTAMP_FORMAT` 自定义通知中的时间戳格式。
  - 在 `Environment secrets` 中添加名为 `TIMESTAMP_FORMAT` 的环境变量
  - 值设置为 Python `strftime` 格式字符串，例如：
    - `%Y/%m/%d %H:%M:%S`：`2025/10/31 14:23:45`
    - `%Y年%m月%d日 %H:%M`：`2025年10月31日 14:23`
    - `%Y-%m-%d %H:%M:%S %Z`：`2025-10-31 14:23:45 CST`（包含时区）
    - `%m/%d %H:%M`：`10/31 14:23`（简短格式）
  - 如果不配置，默认使用 `%Y-%m-%d %H:%M:%S`
  - 更多格式参考 [Python strftime 文档](https://docs.python.org/zh-cn/3/library/datetime.html#strftime-and-strptime-format-codes)

> ⚠️ **注意**：本仓库的 Cron 定时任务按 UTC 时区解释，`TZ` 环境变量只影响通知中显示的时间戳，不会改变定时任务的执行时间。

#### 自定义通知模板

支持使用 [Stencil](https://stencil.pyllyukko.com/) 模板语法自定义通知内容。模板配置支持分别自定义通知的标题和内容。

**模板格式**：

从 [v1.3.0] 版本开始，`template` 字段支持对象格式：
```jsonc
{
  "template": {
    "title": "通知标题模板",   // 标题模板。部分平台要求必须设置标题，不强制要求的平台如果不设置，或者设置为空字符串时不展示标题
    "content": "通知内容模板"  // 内容模板
  }
}
```

为保持向后兼容，旧的字符串格式仍然支持：
```jsonc
{
  "template": "通知内容模板"  // 字符串格式会使用默认标题 "AnyRouter 签到提醒"
}
```

**可用变量**：

基础变量：

> **注意**：<br>
> 从 [v1.3.0] 开始，`accounts` 包含所有账号的完整结果。您可以使用下面的分组列表来筛选特定类型的账号。

- `timestamp`: 执行时间
- `timezone`: 时区（[v1.4.0] 版本起可用）
- `stats`: 统计数据（`success_count`, `failed_count`, `total_count`, `upstream_fault_count`）
- `accounts`: 所有账号的结果列表（`name`, `status`, `quota`, `used`, `balance_changed`, `first_seen`, `prev_quota`, `prev_used`, `quota_delta`, `used_delta`, `quota_delta_display`, `used_delta_display`, `error`）

账号状态分组：
- `success_accounts`: 成功账号列表
- `failed_accounts`: 失败账号列表（不含上游服务故障）
- `has_success`: 有成功的账号
- `has_failed`: 有失败的账号
- `all_success`: 所有账号都成功
- `all_failed`: 所有账号都失败
- `partial_success`: 部分账号成功

上游服务故障：

> **注意**：<br>
> AnyRouter 服务端数据库只读、网关异常等故障会让签到接口在返回 HTTP 200 的同时透传服务端错误。
> 这类账号的 `status` 为 `upstream_fault`，不计入 `failed_count`，也不会让工作流退出码变为 1。

- `upstream_fault_accounts`: 因上游服务故障未能签到的账号列表
- `has_upstream_fault`: 是否存在上游服务故障
- `upstream_fault_message`: 上游服务故障的原始错误描述

账号凭据失效：

> **注意**：<br>
> 登录会话或访问令牌过期、被服务端注销时，账号的 `status` 为 `credential_expired`。它仍属于失败（计入 `failed_count`、`failed_accounts`），只是单独分组以便给出「重新登录」的处置指引。
> 当**所有**账号（≥2 个）都因凭据失效而未签到时，会改为推送一条聚合告警，不再逐账号重复同一条错误。

- `credential_expired_accounts`: 因凭据失效未能签到的账号列表
- `has_credential_expired`: 是否存在凭据失效的账号
- `all_credential_expired`: 是否所有账号都凭据失效

余额变化追踪（[v1.3.0]+）：

> **注意**：<br>
> 余额变化相关变量仅包含能够成功获取到余额信息的账号（通常为签到成功的账号）。失败账号的 `balance_changed` 字段通常为 `None`（无法判断）。

- `balance_changed_accounts`: 余额发生变化的账号列表
- `first_seen_accounts`: 首次成功获取余额并建立基线的新增账号列表
- `balance_unchanged_accounts`: 余额未发生变化的账号列表
- `has_balance_changed`: 是否有账号余额发生变化
- `has_first_seen`: 是否有新增账号首次建立余额基线
- `has_balance_unchanged`: 是否有账号余额未发生变化
- `all_balance_changed`: 所有账号余额都发生变化
- `all_balance_unchanged`: 所有账号余额都未发生变化

其中，`balance_changed_accounts` 中的账号还会附带以下字段，便于在模板中直接展示金额变化：
- `prev_quota` / `prev_used`: 变动前的额度 / 已使用金额
- `quota_delta` / `used_delta`: 本次与上次相比的数值变化
- `quota_delta_display` / `used_delta_display`: 已带正负号的展示值（如 `+5.0`、`-2.5`）

以上变量在 `title` 和 `content` 模板中**均可使用**。

Telegram 默认模板使用 [Rich Markdown](https://core.telegram.org/bots/api#rich-message-formatting-options) 原生表格，基础列为「👤 账号」「💵 目前额度」「📊 已用额度」；本次有真实签到时追加「🎁 签到奖励」列，并将额度列标为「签到后额度」。金额右对齐，最后一行加粗显示「🧮 合计」，统一保留两位小数，不展示单次消耗、额度变化、执行时间或签到统计。账号的缺失金额显示「暂不可用」，已经取得的单项金额仍会展示；合计仅纳入本次获取到完整额度数据的账号，缺失时注明汇总范围，全部缺失时合计显示「暂不可用」。凭据失效、签到失败及上游故障仍附必要提醒，通知时机继续由 `NOTIFY_TRIGGERS` 控制。

默认 `platform_settings.message_type` 为 `RichMarkdown`，通过 [`sendRichMessage`](https://core.telegram.org/bots/api#sendrichmessage) 发送，需使用支持 Rich Messages 的 Telegram 客户端；普通 `sendMessage` 的 `MarkdownV2` 不支持原生表格。已有自定义模板未声明消息格式时仍使用 HTML，显式配置 HTML 或 MarkdownV2 时继续使用原发送接口和旧模板。自定义 Rich Markdown 模板需要显式指定 `RichMarkdown`，推荐复用已转义的 `{{ telegram_balance_table }}`，避免账号名中的竖线、换行、HTML 或 Markdown 符号破坏表格。默认模板已处理美元符号，避免金额被识别为公式。

若旧的 `TELEGRAM_NOTIF_CONFIG` 已写入 HTML 格式或自定义模板，可设置环境变量 `TELEGRAM_LAYOUT=table`（GitHub Actions 中设置同名仓库/环境变量），显式选用内置表格模板，无需重填 Bot Token 或 Chat ID；静默发送、内容保护等选项仍保留。删除该变量即可恢复 Secret 中原有的模板和格式。

额度汇总变量：

- `accounts`: 所有账号，保持配置顺序；每个账号的 `quota_display` / `used_display` 提供带美元符号、两位小数的额度，缺失时为「暂不可用」
- `has_balance_summary`: 是否有账号取得完整额度数据（零余额也算有效数据）
- `total_quota_display` / `total_used_display`: 目前额度 / 已用额度合计，保留两位小数
- `balance_summary_count`: 纳入合计的账号数
- `balance_summary_incomplete`: 是否存在未取得完整额度数据的账号
- `balance_unavailable_account_names`: 未取得完整额度数据的账号名称
- `telegram_balance_table`: 已安全转义的 Rich Markdown 账号额度表，含表头和合计行
- `telegram_balance_unavailable_account_names` / `telegram_credential_expired_account_names`: 已转义并拼接的异常账号名
- `telegram_failed_details` / `telegram_upstream_fault_message`: 已转义的失败详情和上游故障消息

自定义模板还可以使用以下变量：

- `other_failed_accounts`: 排除凭据失效后的普通失败账号
- `credential_expired_count` / `credential_expired_account_names`: 凭据失效数量和已拼接名称
- `only_credential_expired_failures`: 本次失败是否全部属于凭据失效
- `first_seen_account_names`: 已拼接的新增账号名称
- `balance_changed_count`: 余额发生变化的账号数
- `all_balance_changes_uniform`: 所有变化账号的额度与已用变化模式是否完全相同
- `common_quota_delta_display` / `common_used_delta_display`: 聚合后的共同变化值
- `balance_change_details`: 无法聚合时，每个账号一行的合并变化说明

**重要说明**：

**关于 title 的限制**：
- ✅ **支持空 title（不展示标题）**：Telegram、企业微信、飞书、PushPlus、Bark
- ⚠️ **部分支持**：钉钉（纯文本模式支持空 title；markdown 模式需要 title，不设置会抛出错误）
- ❌ **必须提供 title**：邮箱、Server 酱（不设置会抛出错误）

**模板引擎限制**：
由于 Stencil 模板引擎的限制，请注意以下事项：
- ❌ 不支持比较操作符（`==`、`!=`、`<`、`>` 等）
- ❌ 不支持在循环中使用条件判断，例如 `{% if account.status == "success" %}`

推荐使用预过滤的便利变量（如 `has_success`、`has_failed`、`all_success` 等）来替代循环内的条件判断。

**模板示例**：
> 请注意，虽然本系统使用 json5 解析 json 字符串，但是为了避免消息平台方的问题，建议您在设置 `template` 字段时，**不要使用多行字符串**，而是将每个换行符替换为 `\\n`。

以企业微信支持的 markdown 语法为例：
> 我在该示例中使用了一些**多余的缩进**，目的是让您能够更好的了解 Stencil 的大致语法以及模板内容。实际使用时不需要这些缩进。

```jinja2
{% if all_success %}
    **✅ 所有账号全部签到成功！**
{% else %}
    {% if partial_success %}
        **⚠️ 部分账号签到成功**
    {% else %}
        **❌ 所有账号签到失败**
    {% endif %}
{% endif %}

### 详细信息
- **执行时间**：{{ timestamp }}
- **成功比例**：{{ stats.success_count }}/{{ stats.total_count }}
- **失败比例**：{{ stats.failed_count }}/{{ stats.total_count }}

{% if has_failed %}
    ### 失败账号
    | 账号 | 错误原因 |
    | :----- | :----- |
    {% for account in failed_accounts %}
        |{{ account.name }}|{{ account.error }}|
    {% endfor %}
{% endif %}

{% if has_success %}
    ### 成功账号
    {% if all_balance_unchanged %}
        所有账号余额无变化
    {% else %}
        | 账号 | 已用（$） | 剩余（$） |
        | :----- | :---- | :---- |
        {% for account in success_accounts %}
            |{{ account.name }}|{{ account.used }}|{{ account.quota }}|
        {% endfor %}
    {% endif %}
{% endif %}
```

下面展示一些不同平台的自定义样式配置：

> 小技巧：<br>
> 1. 在部分平台可以使用 `\\n<br>\\n` 实现连换两行，即两行中间增加一个空行。<br>
> 2. 对于 `\\n\\n` 无效的平台，可以尝试使用 `\\n<br>`

<details>
<summary>企业微信（markdown 2.0）</summary>

```jsonc
{
  "webhook":"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=your_key",
  "platform_settings":{
    "message_type": "markdown_v2"
  },
  "template": {
    "title": "{% if all_success %}**✅ 所有账号全部签到成功！**{% else %}{% if partial_success %}**⚠️ 部分账号签到成功**{% else %}**❌ 所有账号签到失败**{% endif %}{% endif %}",
    "content": "\\n### 详细信息\\n- **执行时间**：{{ timestamp }}\\n- **成功比例**：{{ stats.success_count }}/{{ stats.total_count }}\\n- **失败比例**：{{ stats.failed_count }}/{{ stats.total_count }}\\n{% if has_failed %}\\n### 失败账号\\n| 账号 | 错误原因 |\\n| :----- | :----- |\\n{% for account in failed_accounts %}|{{ account.name }}|{{ account.error }}|\\n{% endfor %}{% endif %}{% if has_success %}\\n### 成功账号\\n{% if all_balance_unchanged %}所有账号余额无变化{% else %}| 账号 | 已用（$） | 剩余（$） |\\n| :----- | :---- | :---- |\\n{% for account in success_accounts %}|{{ account.name }}|{{ account.used }}|{{ account.quota }}|\\n{% endfor %}{% endif %}{% endif %}"
  }
}
```

<img src="/assets/notif_example/wecom.png" alt="WECOM_NOTIF_CONFIG" width="400" style="max-width: 100%;" />

</details>

<details>
<summary>钉钉</summary>

```jsonc
{
  "webhook": "https://oapi.dingtalk.com/robot/send?access_token=your_token",
  "platform_settings": {
    "message_type": "markdown"
  },
  "template": "{% if all_success %}**✅ 所有账号全部签到成功！**{% else %}{% if partial_success %}**⚠️ 部分账号签到成功**{% else %}**❌ 所有账号签到失败**{% endif %}{% endif %}\\n<br>\\n### 详细信息\\n\\n- **执行时间**：{{ timestamp }}\\n\\n- **成功比例**：{{ stats.success_count }}/{{ stats.total_count }}\\n\\n- **失败比例**：{{ stats.failed_count }}/{{ stats.total_count }}\\n<br>\\n{% if has_success %}\\n\\n### 成功账号\\n\\n{% for account in success_accounts %}\\n\\n- {{ account.name }}\\n<br>已用：${{ account.used }} | 剩余：${{ account.quota }}{% endfor %}{% endif %}\\n<br>\\n{% if has_failed %}\\n\\n### 失败账号\\n\\n{% for account in failed_accounts %}\\n\\n- {{ account.name }}\\n<br>	错误：{{ account.error }}{% endfor %}{% endif %}"
}
```

<img src="/assets/notif_example/dingtalk.png" alt="DINGTALK_NOTIF_CONFIG" width="400" style="max-width: 100%;" />

</details>

<details>
<summary>飞书（卡片 json 2.0）</summary>

```jsonc
{
  "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/your_key",
  "platform_settings": {
    "message_type": "card_v2", 
    "color_theme": "" // 不设置以实现 “根据签到状态自动设置颜色”
  },
  "template": "{% if all_success %}**✅ 所有账号全部签到成功！**{% else %}{% if partial_success %}**⚠️ 部分账号签到成功**{% else %}**❌ 所有账号签到失败**{% endif %}{% endif %}\\n<br>\\n##### 详细信息\\n- **执行时间**：{{ timestamp }}\\n- **成功比例**：{{ stats.success_count }}/{{ stats.total_count }}\\n- **失败比例**：{{ stats.failed_count }}/{{ stats.total_count }}{% if has_success %}\\n\\n<br>\\n##### 成功账号\\n| 账号 | 已用（$） | 剩余（$） |\\n| :----- | :---- | :---- |\\n{% for account in success_accounts %}|{{ account.name }}|{{ account.used }}|{{ account.quota }}|\\n{% endfor %}{% endif %}{% if has_failed %}\\n<br>\\n##### 失败账号\\n| 账号 | 错误原因 |\\n| :----- | :----- |\\n{% for account in failed_accounts %}|{{ account.name }}|{{ account.error }}|\\n{% endfor %}{% endif %}"
}
```

<img src="/assets/notif_example/feishu.png" alt="FEISHU_NOTIF_CONFIG" width="400" style="max-width: 100%;" />

</details>

<details>
<summary>Gmail 邮箱</summary>

```jsonc
{
  "user": "your_email",
  "pass": "your_pass_word",
  "to": "your_email",
  "platform_settings": {
    "message_type": "" // 不设置以实现 “html 自动识别”
  },
  "template": "{% if all_success %}<h2>✅ 所有账号全部签到成功！</h2>{% else %}{% if partial_success %}<h2>⚠️ 部分账号签到成功</h2>{% else %}<h2>❌ 所有账号签到失败</h2>{% endif %}{% endif %}<h3>详细信息</h3><ul><li><strong>执行时间</strong>：{{ timestamp }}</li><li><strong>成功比例</strong>：{{ stats.success_count }}/{{ stats.total_count }}</li><li><strong>失败比例</strong>：{{ stats.failed_count }}/{{ stats.total_count }}</li></ul>{% if has_success %}<h3>成功账号</h3><table border=\"1\" cellpadding=\"5\" cellspacing=\"0\"><tr><th>账号</th><th>已用（$）</th><th>剩余（$）</th></tr>{% for account in success_accounts %}<tr><td>{{ account.name }}</td><td>{{ account.used }}</td><td>{{ account.quota }}</td></tr>{% endfor %}</table>{% endif %}{% if has_failed %}<h3>失败账号</h3><table border=\"1\" cellpadding=\"5\" cellspacing=\"0\"><tr><th>账号</th><th>错误原因</th></tr>{% for account in failed_accounts %}<tr><td>{{ account.name }}</td><td>{{ account.error }}</td></tr>{% endfor %}</table>{% endif %}"
}
```

<img src="/assets/notif_example/email.png" alt="EMAIL_NOTIF_CONFIG" width="400" style="max-width: 100%;" />

</details>

## 注意事项

- 部分账号签到失败的时候，Action 整体依然会展示成功，具体的错误将在日志与通知中体现
- 遇到 401 错误时请重新获取 cookies，理论 1 个月失效，详见 [anyrouter-check-in #6](https://github.com/millylee/anyrouter-check-in/issues/6)

## 贡献指南

欢迎提交 Issue 和 Pull Request！

<details>
<summary>点击查看项目架构说明</summary>

### 项目架构

```
src/
├── application.py              # 应用层，编排核心服务
├── core/                       # 核心业务逻辑
│   ├── balance_manager.py      # 余额管理器，追踪账号余额变化
│   ├── checkin_service.py      # 签到服务主逻辑
│   ├── github_reporter.py      # GitHub Actions 报告生成器
│   ├── privacy_handler.py      # 隐私保护和数据脱敏处理
│   └── models/                 # 核心数据模型
├── notif/                      # 通知系统
│   ├── notification_kit.py     # 通知编排器，协调各通知平台
│   ├── trigger_manager.py      # 通知触发条件管理
│   ├── models/                 # 通知配置模型
│   ├── senders/                # 各平台通知发送器实现
│   └── configs/                # 默认通知模板配置
├── tools/                      # 工具模块
│   └── logger/                 # 日志系统
└── main.py                     # 程序入口
```

### 开发环境设置

#### 环境准备

```bash
# 1. 安装 mise（如果尚未安装）
curl https://mise.run | sh

# 2. 克隆并进入项目目录
git clone <your_fork_url>
cd <project_name>

# 3. 安装 Python 和配置开发环境
mise install          # 安装 Python 3.11
mise run setup        # 安装依赖 + Playwright 浏览器
```

#### 测试说明

项目采用 pytest 作为测试框架。测试分为以下几类：

- **单元测试** (`tests/unit/`)：测试独立模块的功能
- **集成测试** (`tests/integration/`)：测试模块间的协作和端到端流程
- **测试夹具** (`tests/fixtures/`)：提供可复用的测试数据和 Mock 对象
- **测试工具** (`tests/tools/`)：数据构造器等辅助工具

**常用测试命令**：

```bash
# 运行所有测试
mise run test

# 运行测试并生成覆盖率报告
mise run test-cov                    # 终端输出
mise run test-cov --cov-report=html  # 生成 HTML 报告

# 运行特定类型的测试
mise exec -- python3 -m pytest tests/unit        # 仅运行单元测试
mise exec -- python3 -m pytest tests/integration # 仅运行集成测试

# 运行单个测试文件
mise exec -- python3 -m pytest tests/unit/test_notification.py -v
```

**真实集成测试**：

部分集成测试会实际调用通知平台接口（需要在 `.env.test` 文件中配置真实的通知平台信息）。默认情况下这些测试会被跳过，使用以下命令启用：

```bash
# 启用真实集成测试
ENABLE_REAL_TEST=true
mise run test
```

#### 代码规范

```bash
mise run fmt              # 代码格式化
mise run fmt --check      # 检查代码格式（不修改文件）
mise run lint             # 代码检查
mise run lint --fix       # 代码检查并自动修复
```

#### 添加新的通知平台

1. 在 `src/notif/senders/` 下创建新的发送器类
2. 在 `src/notif/models/` 下创建对应的配置模型
3. 在 `src/notif/notify.py` 中注册新的通知方式
4. 在 `tests/unit/test_send_functions.py` 中添加对应的测试用例

</details>

## 许可证

本项目采用 BSD 2-Clause 许可证 - 查看 [LICENSE](LICENSE) 文件了解详情。

## 致谢

- [anyrouter-check-in](https://github.com/millylee/anyrouter-check-in) - 原始项目和灵感来源
- [Playwright](https://playwright.dev/) - 强大的浏览器自动化工具
- [Stencil](https://stencil.pyllyukko.com/) - 简洁的模板引擎
- 所有贡献者和用户的支持

---

**⭐ 如果这个项目对您有帮助，请帮忙点个 Star！**

[v1.3.0]: https://github.com/rakuyoMo/autocheck-anyrouter/releases/tag/v1.3.0
[v1.3.1]: https://github.com/rakuyoMo/autocheck-anyrouter/releases/tag/v1.3.1
[v1.4.0]: https://github.com/rakuyoMo/autocheck-anyrouter/releases/tag/v1.4.0
