# Plugin Router (`agy-plugin-router`)

面向 **Google Antigravity**（Desktop 2.0 / IDE / CLI）的按需插件路由器与侧边栏控制中心：平时关闭不常用的重型插件以削减每轮上下文消耗，在任务命中对应能力时实时扫描、主动弹窗并附可点击直达链接引导开启，彻底替代手写维护的 `AGENTS.md` 插件表格。

- **运行轻量**：纯 Python 3.9+ 标准库实现（已在 POSIX 系统 `macOS` / `Linux` 验证；零外部 Python 包，运行时零 Node.js 依赖）。
- **双模式兼容**：默认零配置开启 **模式 A（Native）**；填入 API Key 或本地 Ollama 后自动升级为 **模式 B（Classifier）**。
- **侧边栏控制中心（MCP App）**：在 **Antigravity Desktop App（`v2.34.0+`）** 中挂载至左侧主栏与右侧 `+` 辅助面板，集中管理插件、MCP 服务与 Skills（CLI / IDE 环境通过 Hook 与 `scripts/cli.py` 管理）。
- **开源协议**：MIT License。

---

## 一、为什么需要 Plugin Router？（Token 节省原理与样本估算）

即使 Antigravity 已开启 MCP 懒加载和 Gemini 上下文缓存，在同时开启多个重型插件的场景下，仍会在每一次模型请求中持续消耗上万输入 Token。

### 1. Google 官方机制依据

1. **输入 Token 计费范围与请求序列化顺序**（Google Gemini API 文档：[Tokens](https://ai.google.dev/gemini-api/docs/tokens)）
   - Gemini API 的 `countTokens` 与返回字段 `prompt_token_count` 统计每一次请求发送给模型的全部输入，包括：**工具声明（Tools / Function Declarations）+ 系统指令（System Instructions）+ 对话历史 + 本轮消息**。
   - 请求按固定顺序从上到下序列化：`模型配置 → 工具声明 → 系统指令 → 对话历史`。已启用插件暴露的工具和技能会在**同一会话的每一次模型调用**（包括单轮内多次工具调用循环）中重复计入上下文。
2. **关闭插件彻底释放上下文**（Antigravity 官方插件与规则文档：[Rules](https://antigravity.google/docs/rules/)）
   - **已关闭的插件不加载任何组件**：插件处于 `disabled` 状态时，其内置 Skills、Rules、Hooks 与 MCP Server 均不会注入模型上下文。
   - **渐进式披露仍有常驻元数据底噪**：Antigravity 启动时只注入 Skill 的 `name + description`、对 MCP 默认只注入工具名称列表（懒加载），但大型插件的**常驻元数据本身**即可达到数千至数万字符。
   - **官方规则预算上限**：Antigravity 为全部常驻规则设立了 `20,000 tokens` 预算（超出后可能降级为轻量指针）；关闭非必要插件可减少常驻规则与工具元数据占用。
3. **控制中心 UI 隐身与客户端能力分流**（Antigravity 官方 [MCP Apps 文档](https://antigravity.google/docs/mcp-apps/)）
   - 在支持 MCP App 扩展（`io.modelcontextprotocol/ui`）的 **Antigravity Desktop App（`v2.34.0+`）** 中，`_meta.ui.visibility = ["app"]` 的工具仅允许前端 UI 调用并**对模型完全隐藏**；因此 `router_ui` 把 9 个开关、配置与更新工具隐藏在前端，模型侧仅见 1 个 `open_plugin_router` 入口（`inputSchema` 仅 `324 字节`）。
   - 鉴于官方说明 **Antigravity CLI（`agy`）会忽略 `visibility`**，服务端在 `initialize` 阶段检测客户端能力：对于未声明 UI 扩展的 CLI / 非 UI 客户端，**只下发只读的 `open_plugin_router` 入口**并拒绝所有写操作及自动更新工具（CLI 用户请直接使用 `scripts/cli.py`）。

### 2. 样本测量与成本估算（以 7 个常见插件的本地磁盘元数据为例）

> 说明：以下为同一台 macOS 宿主（`hub-2.40.0`）上 7 个已装插件的字符/字节样本统计（按英文与标识符 `4 字符 ≈ 1 token` 估算；实际计费 Token 随模型分词器、宿主版本与是否启用模式 B 额外分类请求而异）。

在启用懒加载与渐进式披露的条件下，同时开启下列 7 个典型插件的静态元数据开销如下：

| 插件目录 | 常驻 `<skills>` 元数据 | 懒加载 `<mcp_servers>` 工具数 | 磁盘全量 MCP Schema（非懒加载参考） |
| :--- | ---: | ---: | ---: |
| `data-agent-kit-plugin` | 44 个 / 32,676 字符 | 184 个工具 | 596,240 字节 |
| `chrome-devtools-plugin` | 7 个 / 2,776 字符 | 0 个工具 | 0 字节 |
| `chrome-devtools-mcp` | 0 | 33 个工具 | 31,256 字节 |
| `cua-driver` | 0 | 63 个工具 | 145,890 字节 |
| `gdocs` / `gdrive` / `science-overview` | 3 个 / 1,593 字符 | 0 个工具 | 0 字节 |
| **7 个插件全开合计（下限）** | **37,045 字符（≈ 9,261 tokens）** | **280 个工具 / 4,985 字符（≈ 1,246 tokens）** | **773,386 字节（≈ 193,300 tokens）** |

改用 `agy-plugin-router` 自身替代上述 7 个插件常驻时的实测体积：

| 组成项 | 实测体积 | 约合 Token |
| :--- | ---: | ---: |
| `rules/AGENTS.md` | 1,383 字符 | ≈ 346 tokens |
| `skills/plugin-router` 注入索引行（`- plugin-router (<path>): <desc>`） | ≈ 300 字符 | ≈ 75 tokens |
| `<mcp_servers>` 懒加载入口（`open_plugin_router`，其余 9 个工具隐藏） | 54 字符（`inputSchema` 324 字节） | ≈ 14 tokens |
| **静态小计（模式 B 未命中轮次总开销）** | **≈ 1,737 字符** | **≈ 434 tokens** |
| 模式 A 动态注入清单（`[Plugin Router — Native Mode]`，随关闭插件/MCP 数量变化） | 实测约 2,400–2,800 字符 | ≈ 600–700 tokens |
| **模式 A 总开销（静态 + 动态清单）** | **≈ 4,137–4,537 字符** | **≈ 1,034–1,134 tokens** |

**单次模型调用基线对比**：

| 方案 | 单次调用静态基线 | 相对 7 插件全开削减比例 | 单次调用净省 |
| :--- | ---: | ---: | ---: |
| 7 个插件全开（懒加载下限） | ≈ 10,500 tokens | 基准 | 0 |
| 关闭 7 插件 + **Plugin Router 模式 A** | ≈ 1,034 tokens | **-90.2%** | **≈ 9,466 tokens** |
| 关闭 7 插件 + **Plugin Router 模式 B**（未命中轮次） | ≈ 434 tokens | **-95.9%** | **≈ 10,066 tokens** |

### 3. 多轮放大效应与 Google 上下文缓存修正

在一次包含 $K$ 次模型调用的会话中（例如 10 轮用户消息 × 每轮平均 3 步工具调用，$K = 30$），基线差值 $\Delta T_{\text{base}}$ 会在每次调用中重复累加：

$$\Delta T_{\text{raw}} = K \times \Delta T_{\text{base}}$$

以上述模式 A 样本估算（$\Delta T_{\text{base}} \approx 9{,}466\text{ tokens}$）、$K = 30$ 计算：
- **原始输入 Token 累计节省**：$30 \times 9{,}466 = \mathbf{283{,}980\text{ tokens}}$（注：若开启模式 B，需额外减去外部轻量分类模型本身的少量请求开销）。
- **计入 Google Implicit Caching 折扣后的等效全价 Token**（参考 2026 年 Google Gemini API 文档：[Context Caching](https://ai.google.dev/gemini-api/docs/caching)，具体倍率因模型版本与实际 TTL 命中率而异）：
  - Gemini 2.5 / 3 缓存命中读取按 `0.10x` 计费（90% 折扣），Gemini 4 按 `0.05x` 计费（95% 折扣），首次写入按全价或对应档位计费且存在 TTL 过期窗口（通常数分钟）。
  - 按 1 次冷写（`1.0x`）+ 29 次热命中计算：
    - **Gemini 4**：$(1 + 29 \times 0.05) = 2.45\text{x}$ → 单会话净省 **≈ 23,192 等效全价输入 Token**。
    - **Gemini 2.5 / 3**：$(1 + 29 \times 0.10) = 3.90\text{x}$ → 单会话净省 **≈ 36,917 等效全价输入 Token**。
    - 若中途思考或切换超过缓存 TTL 触发 3 次冷重建（按 `3 次冷写 + 27 次热命中`、`4.35x`–`5.70x` 估算），等效净省可达 **≈ 41,000–54,000+ 全价输入 Token**。
- **缓存无法替代的硬收益**：上下文缓存只减单价，不压缩窗口占用。省去近 9,500–10,000 tokens 静态基线能推迟长对话触及压缩（`/compact`），同时减少前缀变动导致的缓存失效风险。

### 4. 盈亏平衡线与可复现验证方法

- **盈亏平衡线**：
  - **模式 A**：关闭插件静态开销超过 **~1,034 tokens**（约 4,137 字符）即净赚（任意 1 个大型插件如 `Data Agent Kit` 或 `Scientific Literature` 均远超此值；若只关 1–2 个极小插件则模式 A 不划算）。
  - **模式 B**：主模型侧静态开销仅 **~434 tokens**（约 1,737 字符），且未命中轮次零额外注入。
- **两步自测复现**：
  1. 全开重型插件新开会话发送一句“你好”，查看当前会话的 `prompt_token_count` 或上下文用量面板数值。
  2. 关闭重型插件仅开启 `Plugin Router`，新开会话发送同一句“你好”，对比首轮输入 Token 差值即可实测基线降幅。

---

## 二、工作原理与架构

```mermaid
flowchart TD
    USER["用户输入消息"] --> INIT["SessionStart 扫描已关闭插件与 MCP"]
    INIT --> PRE_INV{"PreInvocation 首步触发"}
    PRE_INV -->|默认 模式 A| MODE_A["注入精简关闭清单 约 600 tokens 每 20 步刷新"]
    PRE_INV -->|已配 Key 或 Ollama 模式 B| MODE_B["调用轻量分类器 未命中注入 0 tokens"]
    MODE_B -->|命中关闭能力| BANNER["渲染内联横幅并注入定向提醒"]
    MODE_B -->|异常或超时降级| MODE_A
    MODE_A --> LLM["主模型意图判断"]
    BANNER --> LLM
    LLM -->|命中插件或 MCP| PROMPT["调用 ask_question 弹窗并附启用链接"]
    LLM -->|直接调用命令行、搜索或子代理| GUARD{"PreToolUse 守卫"}
    PROMPT -->|标记已询问| PASS["放行后续操作"]
    GUARD -->|未弹窗且命中拦截规则| STOP["返回 ask 决策强制人工确认"]
    GUARD -->|已询问或未命中| PASS
```

### 1. 通用发现与实时状态（无需手写 `AGENTS.md`）
- **通用发现第三方插件与独立 MCP**：插件与独立 MCP 的自动发现及语义路由**不依赖任何预设名单**。本地安装或新装的第三方插件（全局或工作区 `.agents/plugins/`）与独立 MCP（全局或工作区 `mcp_config.json`）均会自动读取名称、简介、技能摘要与磁盘缓存的 MCP 工具列表（`~/.gemini/antigravity/mcp/<server>/*.json`），纳入按需路由；Native 命令绕行拦截提供少量内置规则，并支持通过 `guard.customRules` 按需扩展。
- **优先直连 Language Server**：`SessionStart` 与每次用户轮次（`invocationNum == 0`）调用 Antigravity 本地 `GetAllPlugins` RPC，实时获取全部插件真实的开启/关闭状态；仅在确认真实目录名 `dir` 后生成可点击的 `customization://<dir>` 链接，无法确认时引导使用控制中心。
- **自动绕过系统代理**：内置 `urllib.request.ProxyHandler({})` 直连本地端口，在开启 Clash / Surge 等代理软件时仍正常通信。
- **目录扫描兜底**：RPC 不可用时自动回退读取 JSONC 格式的 `~/.gemini/config/config.json` 与插件、MCP 目录。

### 2. 双模式对比（Mode A vs. Mode B）

| 对比维度 | 模式 A：Native（默认） | 模式 B：Classifier（按需开启） |
| :--- | :--- | :--- |
| **配置门槛** | **零配置，开箱即用**，无需 API Key 或本地模型 | 需配置 Gemini API、OpenAI 兼容接口或本地 Ollama |
| **主模型追加开销** | 每次会话约 600–700 tokens 动态清单（含静态共 ~1,034 tokens） | **未命中轮次 0 动态注入**（静态仅 ~434 tokens） |
| **每轮额外延迟** | **无外部模型推理延迟**（仅本地 Hook 扫描） | 仅在用户输入首步 `invocationNum == 0` 触发一次轻量分类请求 |
| **长对话与热变化抗衰减** | 每间隔 `refreshIntervalSteps`（默认 20 步）刷新，且在关闭插件/MCP 清单、工具摘要变化或步数回退时**即时刷新** | 每轮独立分类，不受历史长度稀释 |
| **界面与拦截联动** | 主模型发 `customization://` 链接或 MCP 开启指引并弹窗；`PreToolUse` 拦截明确绕行命令（如 `osascript` GUI 脚本） | 渲染 `metadata.user_markdown` 内联横幅；`PreToolUse` 在弹窗前对 `run_command`、`search_web` 及 `browser`/`research` 子代理触发提醒 |
| **容错机制** | Hook 异常或超时自动放行 | 分类失败（含非法结构 `{}`）或达到 Hook 剩余时间预算自动降级回模式 A |

### 3. 侧边栏控制中心与云端一键更新（MCP App：`router_ui`）

在支持 MCP App 的 **Antigravity Desktop App（`v2.34.0+`）** 中通过官方协议挂载在 **左侧主侧边栏（`global`）** 与 **右侧辅助面板 `+` 菜单（`aux_pane`）**，提供 4 个标签页与顶栏云端更新入口（CLI / IDE 等非 UI 客户端仅暴露只读 `open_plugin_router` 入口并禁用其余 9 个写操作/更新工具，管理操作请使用 `scripts/cli.py`）：

| 标签页 / 区域 | 展示内容 | 可执行操作与底层机制 |
| :--- | :--- | :--- |
| **顶栏云端更新** | 当前版本徽标、待重载提示、更新日志 | 面板默认打开时异步检查 GitHub 最新 Release（无 Release 时自动回退比对 `main` 分支清单并尽量锁定提交 SHA，本地缓存 6 小时）；下载归档执行 HTTPS 域名白名单、跨主机去鉴权、路径/体积/数量限制、版本绑定及入口编译校验，检测到 `agy` 时执行 `agy plugin validate --strict`，同文件系统备份替换（暂存或校验失败时不改动原版本；Git 源码目录自动禁止覆盖） |
| **插件管理** | 所有已装插件（含 ON/OFF、MCP 数、Skill 数） | 直接开关全局外部插件（调用官方 `agy plugin enable/disable <dir>`）；锁定自身、内置、非全局及未验证目录插件防误关；独立开关“是否纳入按需路由”；复制经过验证的 `customization://<dir>` 链接 |
| **MCP 管理** | 独立 MCP 服务 + 插件内置 MCP 服务 | 全局独立服务（`mcp_config.json`）直接调用 `agy mcp enable/disable <name>` 并支持按插件或按实例开关“按需路由”；工作区 `.agents/mcp_config.json` 条目启用开关只读（防误切全局配置）；支持按所属插件或仅独立项筛选 |
| **Skill 管理** | 插件内置 Skills + 独立散装 Skills | 插件内置 Skills 支持按所属插件筛选并一键开关所属插件；独立散装 Skills（`~/.gemini/config/skills`、`~/.agents/skills`、`.agents/skills`）只读展示（Antigravity 无独立 Skill CLI 禁用命令） |
| **路由配置与测试** | 模式 A/B 参数配置、更新通道与提示词演练器 | 可视化切换模式、分类后端与 GitHub 更新通道、填/清 API Key（脱敏展示、`0600` 存储，且**环境变量不会意外写入持久化文件**）、调阈值（`0.01` 精度）与守卫开关，并即时运行 `PreInvocation` 演练查看输出 JSON |

---

## 三、安装与快速开始

**环境要求**：Python 3.9+（已在 Python 3.9.6 与 3.11 下通过测试），无需安装任何 Python 或 Node.js 运行时依赖（仓库已包含预构建的 `ui/dist/dashboard.html`）。

### 第 1 步：下载并安装

```bash
git clone https://github.com/Madhatter2099/agy-plugin-router.git
cd agy-plugin-router

# 全局安装到 ~/.gemini/config/plugins/agy-plugin-router（推荐）
sh ./install.sh

# 或仅安装到指定项目（<repo>/.agents/plugins/agy-plugin-router）
sh ./install.sh --project /path/to/repo
```

安装脚本会自动复制运行时文件（不包含 `tests/` 与 `ui/node_modules/`），并在检测到 `agy` CLI 时自动执行 `agy plugin validate --strict` 校验。

卸载方法：

```bash
sh ./uninstall.sh            # 卸载全局安装
sh ./uninstall.sh --project /path/to/repo
```

### 第 2 步：打开控制中心并关闭重型插件

1. 在 Antigravity **左侧主侧边栏** 或 **右侧辅助面板 `+` 菜单** 中打开 **Plugin Router**（也可在对话中直接输入“打开 Plugin Router 控制中心”）。
2. 在 **插件管理** 标签页关闭平时不常用的重型插件（或在终端运行 `python3 ~/.gemini/config/plugins/agy-plugin-router/scripts/cli.py audit` 获取列表后关闭）。
3. 确保 **Plugin Router** 自身处于开启状态；建议删除原手写 `AGENTS.md` 中的旧插件表，避免重复占用上下文。

### 第 3 步：开新会话体验

- **默认模式 A 立即生效**：例如在 `Chrome DevTools MCP` 关闭时提问“帮我检查页面上的 Console 报错和 LCP 耗时”，模型会先停下工具调用，给出 `[Chrome DevTools MCP](customization://chrome-devtools-mcp)` 链接并弹出 `ask_question` 选择框。
- **相邻领域兜底**：当内置工具足以处理时，模型先在首行写明跳过的插件与链接，再用内置工具执行，避免黑盒跳过。

---

## 四、进阶配置：开启模式 B（独立轻量分类器）

推荐直接在控制中心的 **路由配置与测试** 标签页填写保存，或通过环境变量 `AGY_ROUTER_API_KEY` 注入密钥（避免 `--api-key` 明文留存在 Shell 历史记录中）；命令行示例：

```bash
CLI="$HOME/.gemini/config/plugins/agy-plugin-router/scripts/cli.py"

# 1. Gemini REST API（默认模型 gemini-2.5-flash-lite）
python3 "$CLI" configure --mode classifier --provider gemini --api-key "YOUR_GEMINI_KEY" --model gemini-2.5-flash-lite

# 2. OpenAI 兼容接口（默认地址 https://api.openai.com/v1，默认模型 gpt-4o-mini）
python3 "$CLI" configure --mode classifier --provider openai --api-key "YOUR_API_KEY" --base-url "https://api.openai.com/v1" --model gpt-4o-mini

# 3. 本地 Ollama（全离线，自动绕过系统代理）
python3 "$CLI" configure --mode classifier --provider ollama --ollama-url "http://127.0.0.1:11434" --ollama-model qwen2.5:3b

# 切回零配置模式 A
python3 "$CLI" configure --mode native

# 重置为默认配置
python3 "$CLI" configure --reset
```

---

## 五、CLI 命令、配置文件与环境变量

### 1. CLI 命令速查

| 命令 | 用途与常用参数 |
| :--- | :--- |
| `status` | 查看版本、生效模式、更新源、配置路径与启用/关闭插件数（可重复传入 `--workspace <path>`、`--json`） |
| `audit` | 打印所有已装插件与独立 MCP 的状态及路由标志（可重复传入 `--workspace`、`--include-builtin`、`--routable-only`、`--json`） |
| `test "<prompt>"` | 模拟 `PreInvocation` 路由效果（注：模式 B 会调用已配置的分类接口）（`--mode auto\|native\|classifier`、可重复 `--workspace`、`--json`） |
| `update` | 检查或应用 GitHub 云端更新（`--check`、`--force` 版本相同或更高时仍强制重装、`--channel auto\|release\|main`、`--json`） |
| `configure` | 更新配置（`--mode`、`--provider`、`--api-key`、`--base-url`、`--model`、`--ollama-url`、`--ollama-model`、`--threshold`、`--user-markdown on\|off`、`--guard on\|off`、`--refresh-steps`、`--reset`） |

### 2. 配置文件结构

持久化路径：`~/.gemini/antigravity/plugin_data/agy-plugin-router/config.json`（保存时自动设为 `0600` 权限）：

```json
{
  "mode": "auto",
  "native": {
    "refreshIntervalSteps": 20,
    "maxDescChars": 110,
    "maxSkillsListed": 4,
    "includeBuiltin": false
  },
  "classifier": {
    "provider": "auto",
    "apiKey": "",
    "baseUrl": "",
    "model": "",
    "ollamaUrl": "",
    "ollamaModel": "",
    "confidenceThreshold": 0.72,
    "timeoutSec": 3.0,
    "renderUserMarkdown": true,
    "fallbackToNativeOnError": true
  },
  "guard": {
    "enabled": true,
    "customRules": []
  },
  "update": {
    "repo": "Madhatter2099/agy-plugin-router",
    "channel": "auto",
    "autoCheckOnOpen": true
  },
  "excludeDirs": ["agy-plugin-router"],
  "excludeMcps": []
}
```

可通过 `guard.customRules` 追加自定义命令拦截规则（仅当目标 `pluginDir` 当前处于关闭状态时触发）：

```json
{
  "guard": {
    "enabled": true,
    "customRules": [
      {
        "pluginDir": "my-db-plugin",
        "pattern": "\\bpsql\\b.*prod",
        "message": "检测到直连生产库命令，请改用专属数据库插件。"
      }
    ]
  }
}
```

### 3. 环境变量覆盖（优先级高于配置文件）

| 变量名 | 对应项 | 说明 |
| :--- | :--- | :--- |
| `AGY_ROUTER_MODE` | `mode` | `auto` / `native` / `classifier` |
| `AGY_ROUTER_PROVIDER` | `classifier.provider` | `auto` / `gemini` / `openai` / `ollama` |
| `AGY_ROUTER_API_KEY` | `classifier.apiKey` | 云端分类 API 密钥 |
| `AGY_ROUTER_BASE_URL` | `classifier.baseUrl` | 自定义 Gemini / OpenAI 端点 |
| `AGY_ROUTER_MODEL` | `classifier.model` | 分类模型名称 |
| `AGY_ROUTER_OLLAMA_URL` | `classifier.ollamaUrl` | 本地或局域网 Ollama 服务地址 |
| `AGY_ROUTER_OLLAMA_MODEL` | `classifier.ollamaModel` | Ollama 模型名称 |
| `AGY_ROUTER_THRESHOLD` | `classifier.confidenceThreshold` | 匹配阈值（`0.0`–`1.0`，默认 `0.72`） |
| `AGY_ROUTER_USER_MARKDOWN` | `classifier.renderUserMarkdown` | `1`/`true` 开启内联横幅，`0`/`false` 关闭 |
| `AGY_ROUTER_GUARD` | `guard.enabled` | `1`/`true` 开启 `PreToolUse` 守卫，`0`/`false` 关闭 |
| `AGY_ROUTER_WORKSPACES` | 工作区列表 | 默认工作区路径、`file://` URI 或 JSON 数组（控制中心 & CLI 兜底） |
| `AGY_ROUTER_UPDATE_REPO` | `update.repo` | 覆盖更新源 GitHub 仓库（`owner/repo` 格式） |
| `AGY_ROUTER_UPDATE_CHANNEL` | `update.channel` | `auto` / `release` / `main` |
| `AGY_ROUTER_GITHUB_TOKEN` | 云端更新鉴权 | 私有仓库检查与下载专用 Token（优先级高于 `GITHUB_TOKEN`、`GH_TOKEN` 与 `gh auth token`） |
| `AGY_ROUTER_DATA_DIR` | 配置目录 | 自定义配置与状态存储路径 |

---

## 六、隐私安全、常见问题与开发测试

### 隐私与安全边界
- **不直接写入宿主配置**：所有插件与 MCP 开关均通过官方 `agy plugin` / `agy mcp` CLI 执行，绝不手工改写 `~/.gemini/config/config.json`。
- **最小数据外发**：模式 A 全程仅访问本机进程；模式 B 仅向用户自配置的分类后端发送**最新一条用户消息**与**已关闭插件/独立 MCP 的脱敏元数据**（插件名、简介、技能/工具摘要；独立 MCP **绝不外发原始连接 URL 路径/查询串或本地启动参数 `args`**，仅包含脱敏标识、可选 `description`/`displayName`、传输类型与缓存工具摘要），不传输项目源码、历史对话或密钥文件。
- **GitHub 更新与配置安全**：在面板开启时（默认开启 `autoCheckOnOpen`）会按 6 小时缓存周期访问 GitHub 检查版本（私有仓库优先读取 `AGY_ROUTER_GITHUB_TOKEN`，其次 `GITHUB_TOKEN` / `GH_TOKEN` / 本机 `gh auth token`）；下载过程强制 HTTPS 白名单、跨站去鉴权与压缩包体积/成员数量上限；配置文件以 `0600` 权限写入，若现有 `config.json` 损坏则拒绝覆写以防意外丢配置（需恢复时使用 `configure --reset`）。
- **Fail-open 容错**：任意 Hook 进程内异常均自动放行（`{}` / `{"decision": "allow"}`），不阻塞正常工作流。

### 常见问题（FAQ）
1. **安装后左侧边栏没有立即看到 `Plugin Router` 图标怎么办？**
   侧边栏与 `+` 面板仅在 **Antigravity Desktop App（`v2.34.0+`）** 中支持；CLI（`agy`）无 GUI 面板并仅接收只读 `open_plugin_router` 入口。若桌面版首次新增入口尚未挂入左侧主栏，重启一次 Antigravity 即可刷新。
2. **本机开了代理软件（Clash / Surge）会影响本地扫描或 Ollama 吗？**
   不会。插件对 `ANTIGRAVITY_LS_ADDRESS` 与 `localhost` / `127.0.0.1` / `::1` 地址强制绕过系统代理直连。
3. **为什么独立散装 Skill 在 UI 里只能查看不能直接点开关？**
   Antigravity 官方目前仅对“插件”与“独立 MCP”提供了 `agy plugin` / `agy mcp` 开关命令；散装放在 `skills/` 下的 Skill 如需按需开关，建议打包为插件。
4. **旧版 Antigravity 不兼容 `metadata.user_markdown` 横幅怎么办？**
   在 UI 设置中取消勾选“渲染聊天内联横幅”，或运行 `python3 "$CLI" configure --user-markdown off`。

### 本地开发与测试

```bash
# 运行全部单元测试、Hook 集成测试与 MCP App Stdio 端到端测试
python3 -m unittest discover -s tests -v

# 如修改了 ui/src/ 前端源码，需 Node.js >= 20 重新打包单文件 HTML
npm --prefix ui ci
npm --prefix ui run build

# 使用 Antigravity 官方严格校验器检查插件包
agy plugin validate --strict ~/.gemini/config/plugins/agy-plugin-router
```

---

## 七、目录结构与协议

```text
agy-plugin-router/
├── plugin.json                 # 插件元数据清单 (v0.2.3)
├── hooks.json                  # SessionStart / PreInvocation / PreToolUse 声明
├── mcp_config.json             # 注册轻量 MCP App 控制中心 (router_ui)
├── install.sh / uninstall.sh   # 全局与项目级安装卸载脚本（含 .git 源码保护）
├── assets/logo.svg             # 插件图标
├── rules/AGENTS.md             # 通用防静默绕行协议
├── skills/plugin-router/       # 插件审计、控制中心入口与配置技能
├── lib/                        # config / inventory / controls / classifier / guard / state / updater
├── scripts/                    # session_start / pre_invocation / pre_tool_use / mcp_server / cli
├── ui/                         # MCP App 前端源码与预构建产物 (ui/dist/dashboard.html)
└── tests/test_router.py        # 单元测试、Hook 与 MCP App 集成测试
```

采用 [MIT License](LICENSE) 开源。

---

## 八、致谢

感谢 **[LINUX DO](https://linux.do)** 社区的开源分享、技术交流与反馈支持。
