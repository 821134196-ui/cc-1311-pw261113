# 标签迁移期的推理发布器（Label-Schema Migration Publisher）

新模型 `labels.v2` 相比旧契约 `labels.v1`：**退役 2 个旧标签**（`weather`、`tech`），
并把 **2 个旧类别合并为 1 个**（`medical` + `wellness` → `medical_health`）。
本项目交付一个可离线运行的推理发布器，让仍依赖**旧标签冻结位置顺序**的调用方
在两个模型版本混跑期间也能无歧义地读结果，并且：

1. **合并概率只做聚合、绝不硬拆**回 `medical`/`wellness`；
2. **模型未返回的标签一律是 `null`（未知/缺失），绝不当成概率 0**；
3. **标签转换与部署路由绑定在同一个版本**——路由解析出哪个 `VersionBundle`，
   转换就只能用该 bundle 自带的 schema 与转换器，结构上不存在“v2 路由配 v1 映射”；
4. 内置**本地双版本确定性模型**（纯 Python 标准库，无需网络/第三方包）；
5. 用同一套配对流量**实测对比**「逐租户锁版本」与「按调用方能力切换」；
6. 提供**回滚演练**：回滚后逐位置核对结果等于直接调用回滚模型，并核对跨版本
   统计口径（原始标签字符串不可直接拼，必须走组对账口径）。

- 运行环境：Python 3.11（仅标准库）；HTTP 冒烟另需 `curl`/`jq`/`bash`。
- 一键门禁：`bash check.sh`（编译 → 重建模型制品 → 60 项测试 → 策略对比 → 回滚核对）。
- 最近一次全量结果：**60 tests OK；compare reconcile=PASS；verify 两策略各 10/10 PASS；HTTP 冒烟 SMOKE OK**。

---

## 1. 标签迁移事实

| 旧契约 `labels.v1`（9 位，冻结顺序） | 新 Schema `labels.v2`（6 位） | 迁移关系 |
|---|---|---|
| `news` | `news` | 1:1 直连 |
| `sports` | `sports` | 1:1 |
| `finance` | `finance` | 1:1 |
| `medical` | `medical_health` | **合并组**（与 `wellness` 聚合，`splittable: false`） |
| `wellness` | `medical_health` | **合并组** |
| `education` | `education` | 1:1 |
| `entertainment` | `entertainment` | 1:1 |
| `weather` | — | **退役**：v2 不返回 |
| `tech` | — | **退役**：v2 不返回 |

旧调用方依赖的是**数组下标位置**（第 3 位是 `medical`、第 4 位是 `wellness`、
第 7/8 位是 `weather`/`tech`），而不是标签名字典。因此对 v2 的输出必须投影回
九位置向量，但投影不能伪造任何数据。

---

## 2. 两条硬语义及其落地

### 2.1 合并类概率不硬拆

v2 只输出一个 `medical_health` 概率 `p`，它是两个旧类的**联合质量**。
系统在旧顺序向量的 `medical`/`wellness` 两个位置放 **`null` +
`label_status="merged_child"`**，并在 `groups` 侧车原样给出聚合值：

```json
"probabilities": [0.0111, 0.0111, 0.0111, null, null, 0.0111, 0.0111, null, null],
"label_status": [
  {"label": "news",        "status": "direct",       "group_id": null},
  {"label": "sports",      "status": "direct",       "group_id": null},
  {"label": "finance",     "status": "direct",       "group_id": null},
  {"label": "medical",     "status": "merged_child", "group_id": "medical_health"},
  {"label": "wellness",    "status": "merged_child", "group_id": "medical_health"},
  {"label": "education",   "status": "direct",       "group_id": null},
  {"label": "entertainment","status": "direct",      "group_id": null},
  {"label": "weather",     "status": "retired",      "group_id": null},
  {"label": "tech",        "status": "retired",      "group_id": null}
],
"groups": {
  "medical_health": {
    "group_id": "medical_health",
    "legacy_members": ["medical", "wellness"],
    "splittable": false,
    "prob": 0.9443,
    "returned": true
  }
},
"top_atom": {"kind": "group", "id": "medical_health", "prob": 0.9443},
"warnings": [
  "merged group 'medical_health' carries aggregate probability ...; it must NOT be split into those labels.",
  "retired legacy labels ['weather', 'tech'] have no counterpart in labels.v2; their positions are null ..."
]
```

- 代码层面，`MigrationMap.split_merge(...)` **无条件抛出
  `UnsplitableGroupError`**——不存在“按比例拆回”的接口，防止后续开发者悄悄硬拆。
- 需要旧标签粒度的下游，必须消费组聚合（或等模型提供子标签输出），并在文档中
  把 `medical_health` 当作一个原子类别。`top_label` 字段在首原子是组时为 `null`，
  另给 `top_atom` 表达“直接标签或不可拆组”。

### 2.2 未返回 ≠ 概率 0

三种“没有值”的情形被显式区分：

| 情形 | 向量值 | status | 含义 |
|---|---|---|---|
| 模型正常输出且概率就是 0.0 | `0.0` | `direct` | 真实的零概率（仍参与质量校验） |
| 合并组的子标签 | `null` | `merged_child` | 该粒度在新模型中不存在 |
| 退役标签 | `null` | `retired` | 新 schema 已无此类 |
| 模型稀疏输出、缺某个共享标签键 | `null` | `missing` | 本次未返回，不能补 0 |

反向投影（v1 → v2 原生视图）同样诚实：只有当 `medical` 与 `wellness`
**都被返回**时才求和得到 `medical_health`；缺任一则组概率为 `null`、
status=`partial_merge`；`weather`/`tech` 的质量进入 `retired_sidecar`
而不是被丢弃或塞进其他类。

**朴素零填充的危害已被量化**：把 `null` 当 0 再 argmax，在两组策略的投影流量中
各有 **14/52 与 7/26（均为 26.9%）** 的响应把医疗合并文本误判成 `news`
（此时九位置“质量和”只有 0.056–0.21，即补零把 0.94 的组质量凭空抹掉）。
`publisher/scenario.py:naive_zero_fill_read` 与 `projected_hazard` 可复现该对照。

---

## 3. 架构：版本束（VersionBundle）把路由与转换绑死

```
请求 PredictRequest(text, tenant_id, caller_id, capabilities, contract)
        │
        ▼
ConfigStore（追加式快照 + 回滚记录）  ← config/*.json
        │  current RoutingConfig(strategy, pins/rules, enabled_versions)
        ▼
Router（TenantPinRouter | CapabilityRouter）
        │  RouteDecision(version_id, wire_contract, reason, fallback)
        ▼
Registry.get(version_id) → VersionBundle
        │  （唯一对象：model + schema + migration + converter_id）
        ▼
bundle.model.predict(text) → ModelOutput（原生 schema 的完整分布）
        ▼
bundle.render(output, wire_contract)
        │  native            → 该版本自身 schema 的有序概率
        │  legacy-v1-order   → 经 bundle.migration 投影回 v1 九位置诚实视图
        ▼
PredictResponse + Event（route 中带 model_id / schema_version / converter_id）
        │
        ├── MetricsStore（原生口径 + 组口径聚合、reconcile）
        └── JSONL 事件日志（每条立即追加，回滚/杀进程不丢）
```

关键约束：

- 路由只输出**版本 id 与线契约**；转换所需的 schema/migration/converter 全部从
  `Registry` 取出的同一个 bundle 获得。v1 bundle 的转换器是
  `identity:labels.v1`（migration kind=`identity`），v2 bundle 是
  `migration:labels.v1->labels.v2/project_legacy_v1`。
- 事件 provenance 同时记录 `route.model_version`、`route.schema_version`、
  `route.converter_id`；`metrics.reconcile()` 逐条断言三者与注册表中的同一
  bundle 一致（`route_conversion_bound_to_same_version` 检查）。
- 配置变更（含回滚）改变的是“当前路由配置指针”，下一个请求立即解析到新的
  bundle；测试 `test_config_change_and_rollback_conversion_co_moves` 证明
  配置切换前后同一文本的转换输出随 bundle 精确联动（1e-12）。

代码入口：`publisher/labels.py`（契约/映射/投影/组口径）、
`publisher/registry.py`（VersionBundle/Registry）、
`publisher/routing.py`（配置快照/两类路由器）、
`publisher/publisher.py`（编排与事件）。

---

## 4. 目录结构

```
/workspace
├── check.sh                     # 一键门禁（编译+制品+测试+对比+回滚核对）
├── requirements.txt             # 仅 Python 3.11 标准库说明
├── config/
│   ├── baseline_v1.json         # 回滚基线：全租户 pin v1、仅启用 v1
│   ├── routing_pin.json         # 混跑配置 A：逐租户锁版本
│   └── routing_capability.json  # 混跑配置 B：按调用方能力规则切换
├── data/corpus.json             # 26 条中英双语固定语料（含预期组口径）
├── models/
│   ├── README.md                # 模型制品格式与替换真实模型说明
│   ├── v1/weights.json          # 确定性本地模型 v1 权重（9 标签词表）
│   └── v2/weights.json          # 确定性本地模型 v2 权重（6 标签词表）
├── publisher/                   # 发布器包（约 4500 行含测试/脚本）
│   ├── labels.py                # 标签 schema、迁移图、诚实投影、组口径、拆分拒绝
│   ├── models.py                # Model 协议 + 稳定 softmax + 关键词模型
│   ├── model_factory.py         # 双版本双语词表与制品生成
│   ├── registry.py              # VersionBundle + Registry（绑定核心）
│   ├── routing.py               # 配置存储（快照/回滚）+ 两种路由器
│   ├── metrics.py               # 原生/组口径聚合 + reconcile 对账
│   ├── scenario.py              # 4 租户 × 8 调用方 × 26 文本配对流量
│   ├── strategy_lab.py          # 策略对比实验 + 中文报告
│   ├── rollback_drill.py        # 回滚演练 + 10 项核对 + 中文报告
│   ├── server.py                # stdlib ThreadingHTTPServer JSON API
│   ├── demo.py                  # 7 个场景的命令行演示
│   └── __main__.py              # python -m publisher {demo,compare,verify,serve,build-models}
├── scripts/
│   ├── build_model_artifacts.py
│   ├── verify_rollback.py       # 回滚核对的命令行包装（失败退出码非 0）
│   └── smoke_http.sh            # 真实 HTTP 端到端冒烟（curl+jq）
├── tests/                       # 60 个 unittest（标签语义/模型/绑定/HTTP/指标/实验/演练）
└── reports/                     # 实测产物（JSON + 中文 Markdown + 事件 JSONL）
    ├── strategy_comparison.{json,md}
    ├── rollback_verification.{json,md}
    ├── runs/{tenant_pin,capability}/events.jsonl
    ├── drill/{tenant_pin,capability}/{drill_result.json,events.jsonl}
    ├── live_events.jsonl       # HTTP 冒烟产生的实时事件
    └── http_smoke.log
```

---

## 5. 快速开始

```bash
# 0) 一键全量验证（推荐）
bash check.sh

# 1) 单独重建本地双版本模型制品（词表变更后）
python3 scripts/build_model_artifacts.py        # 等价：python3 -m publisher build-models

# 2) 跑全部测试
python3 -m unittest discover -s tests -t .      # 60 tests

# 3) 看 7 个场景的交互式（非交互）演示，含核心投影与拆分拒绝
python3 -m publisher demo

# 4) 生成两种路由策略对比报告
python3 -m publisher compare
#   -> reports/strategy_comparison.md / .json（reconcile 失败时退出码 1）

# 5) 运行回滚演练并核对结果与口径
python3 -m publisher verify
#   -> reports/rollback_verification.md / .json（任一检查失败退出码 1）

# 6) 启动 HTTP 发布器（默认 127.0.0.1:8080，默认加载 config/routing_pin.json）
python3 -m publisher serve --host 127.0.0.1 --port 8080 \
    --config config/routing_pin.json --events-log reports/live_events.jsonl

# 7) 另开终端跑 HTTP 冒烟（自动起停服务，需要 curl+jq）
bash scripts/smoke_http.sh                       # 可用 PORT=18080 覆盖端口
```

---

## 6. HTTP API 契约

`python3 -m publisher serve` 启动后：

| 方法与路径 | 说明 |
|---|---|
| `GET /health` | 状态、当前配置版本/策略/启用版本、各版本信息、事件数、回滚次数 |
| `GET /versions` | 两个版本束：model/schema/标签顺序/migration（合并组 `splittable:false`、退役标签、converter id） |
| `POST /predict` | 单条推理，body 为 `PredictRequest` |
| `POST /predict/batch` | `{"requests": [...]]}` 批量推理 |
| `GET /admin/config` | 当前配置与快照历史 |
| `POST /admin/config` | 下发新配置（body 为 `RoutingConfig` 或直接贴 `config/routing_pin.json` 内容）；校验失败 400 |
| `POST /admin/rollback` | `{"to_index": 0, "reason": "..."}`；省略 `to_index` 回上一快照；已是最旧快照时返回 400 |

请求体：

```json
{
  "text": "医院医生为患者实施手术，癌症疫苗临床进展顺利。",
  "tenant_id": "healthline",
  "caller_id": "partner-feed",
  "capabilities": ["schema:labels.v1-order", "view:group-sidecar"],
  "contract": "legacy-v1-order",
  "request_id": "optional-fixed-id",
  "phase": "mixed"
}
```

- `capabilities` 取值：`schema:labels.v1-order`（依赖冻结九位顺序）、
  `schema:labels.v2`（可直接消费新六标签）、`view:group-sidecar`（能读组侧车）。
- `contract` 可显式指定 `legacy-v1-order` 或 `native`；省略时按能力推断
  （有 v1-order 能力 → 旧顺序；仅 v2 能力 → native；都没有 → 最安全的旧顺序）。
- 错误约定：空文本/未知契约/配置校验失败 → HTTP 400；未知路径 → 404；
  服务端异常 → 500。所有响应为 UTF-8 JSON。

响应骨架（投影场景，数值为本地模型实测）：

```json
{
  "request_id": "stream-....",
  "ok": true,
  "timing_ms": 1.2,
  "served_at": "2026-12-02T..Z",
  "routing": {
    "strategy": "tenant_pin",
    "config_version": "cfg-pin-mixed-20261202",
    "version_id": "v2",
    "model_version": "v2",
    "wire_contract": "legacy-v1-order",
    "decision_reason": "tenant_pin:healthline->v2",
    "fallback": false,
    "model_id": "local-topic-cls-v2",
    "schema_version": "labels.v2",
    "converter_id": "migration:labels.v1->labels.v2/project_legacy_v1"
  },
  "result": {
    "contract": "legacy-v1-order",
    "schema_version": "labels.v1",
    "source_schema_version": "labels.v2",
    "label_order": ["news", "sports", "finance", "medical", "wellness",
                    "education", "entertainment", "weather", "tech"],
    "probabilities": [0.0111, 0.0111, 0.0111, null, null, 0.0111, 0.0111, null, null],
    "label_status": [ /* 见第 2 节 */ ],
    "groups": { "medical_health": { "splittable": false, "prob": 0.9443, ... } },
    "warnings": [ ... ],
    "top_atom": {"kind": "group", "id": "medical_health", "prob": 0.9443},
    "top_label": null
  }
}
```

v1 原生（旧顺序调用方落在 v1）时 `probabilities` 是完整 9 个有限数、
`label_status` 全为 `direct`、`groups={}`、`top_label` 即旧标签名。
v2 原生时返回 6 个有限数与 v2 标签顺序。

---

## 7. 两种路由策略的实测对比

实验设计（两策略完全相同的配对流量，保证可比）：

- 语料：`data/corpus.json` 26 条（中英双语，覆盖 9 个旧类与混合文本）；
- 调用方：4 个租户 × 8 个调用方 = 4 纯旧顺序（legacy-pos）、3 个 v2 原生
  （new-native）、1 个声明组侧车能力的旧顺序迁移方（legacy-proj-aware）；
- 每策略 8×26 = **208 请求**，请求 id 与文本配对固定、模型确定性，结果可复现；
- 两策略混跑窗口都恰好 **104/208（50%）流量在 v2**。

| 指标 | 逐租户锁版本 (`tenant_pin`) | 按调用方能力切换 (`capability`) |
|---|---:|---:|
| 配置版本 | `cfg-pin-mixed-20261202` | `cfg-capability-mixed-20261202` |
| v1 旧顺序原生（完整九向量） | 78 | 104 |
| v2 原生契约 | 52 | 78 |
| v2→旧顺序诚实投影（null+组） | 52 | 26 |
| v2 能力调用方被服务于 v1（错配） | **26** | 0 |
| 能力完全匹配的请求 | 156/208 | **208/208** |
| 跨版本租户 | **0** | 2 |
| 租户内同文本组口径赢家分歧 | **0/104** | 10/104 |
| 朴素零填充 argmax 错误 | 14/52（26.9%） | 7/26（26.9%） |
| 指标对账 | PASS | PASS |

**解读与建议（报告原文结论）**：

- **租户锁版本**：一个租户的全部流量永远在同一个版本束——同文本可复现、
  租户看板口径连续、回滚单位清晰（改一个 pin 整租户退回）。代价是契约错配：
  v2 已就绪的调用方（如 `weathertech/research-lab`）被旧 pin 挡在 v1（26 次），
  而 v2 租户内的纯旧顺序调用方必须消费投影（52 次）。
- **能力切换**：每个调用方拿到契约匹配的交付（208/208）：纯旧顺序调用方继续由
  在役 v1 出完整九向量，v2 原生方直连新 schema，只有侧车感知方走 v2 投影。
  代价是同租户跨版本（2 个租户）与租户内组口径分歧（10 对），统计必须分层，
  且规则命中的目标版本被停用（回滚）时需要禁用回退到默认 v1。
- **推荐混合形态**：以**租户 pin 作为发布/回滚的最小治理单位**（快照、回滚记录、
  租户级核对都按 pin 生效），在同一版本束内按调用方能力选择**输出视图**
  （原生 vs 诚实投影）；对完成契约升级的调用方，用能力规则把其路由到同租户
  允许的新版本，旧 v1 保留为回滚兜底。任何策略下，转换都取自路由解析出的同一
  `VersionBundle`，统计一律走「原生版本口径 + 组对账口径」。

完整数据表与危害样例：`reports/strategy_comparison.md` / `.json`；
逐请求事件：`reports/runs/<strategy>/events.jsonl`。

---

## 8. 回滚演练与结果/口径核对

`python3 -m publisher verify` 对两种策略各执行一次完整演练
（产物在 `reports/drill/<strategy>/`）：

1. 用**基线配置** `config/baseline_v1.json`（全租户 pin v1 / 能力规则为空、
   仅启用 v1）启动全新 Publisher；
2. 追加下发混跑配置（`routing_pin.json` 或 `routing_capability.json`），
   跑 `phase=mixed` 的 208 请求；
3. 调用 `Publisher.rollback()`（配置指针回到基线快照并写 rollback 记录）；
4. 用**同一语料、同一调用方**重放 208 请求（`phase=post_rollback`）；
5. 跑 10 项机器核对。两策略结果均为 **10/10 PASS**：

| 检查 | 核对内容 |
|---|---|
| `mixed_window_has_v2_traffic` | 混跑窗口确有 104 个 v2 事件（证明演练真的经过混跑） |
| `rollback_restored_baseline_config` | 当前配置回到 `cfg-baseline-*`、enabled=`['v1']`、留有 1 条 rollback 记录 |
| `post_rollback_routes_all_v1_bound_bundle` | 回滚后 208 事件全部解析到 v1 bundle |
| `post_rollback_results_match_direct_v1` | 208 响应 × 9 位置与直接调用 v1 模型逐标签比对，**mismatches=0（容差 1e-12）**，且 `label_order` 恰为冻结九顺序 |
| `all_events_native_outputs_match_routed_model` | 全部 416 事件的原生输出都能由其路由 bundle 的模型精确复现 |
| `metrics_reconcile_all_checks` | `reconcile()` 全部检查通过（绑定一致、概率合法、组分区闭合、计数恒等、投影无拆无零填、回滚后全 v1 等） |
| `window_counts_reconcile` | mixed=208、post=208，与流量构造数一致 |
| `merged_group_series_continuous_across_rollback` | 组口径 `g:medical_health` 赢家计数 mixed=56 / post=56，跨回滚连续（v1 两个子标签在组层求和，v2 直接用合并类） |
| `naive_raw_label_cliff_visible` | 故意生成的原始标签表显示 `medical`/`wellness` 仅 v1、`medical_health` 仅 v2、`weather`/`tech` 仅 v1——直接拼字符串会制造假断崖 |
| `projected_responses_have_null_slots_and_unsplit_group` | 所有 v2→legacy 响应的合并/退役槽均为 null，组侧车 `splittable=false` 且带浮点聚合概率 |

HTTP 路径的回滚另由 `scripts/smoke_http.sh` 验证：admin 下发 pin 配置 →
投影请求 → `POST /admin/rollback` → 同文本回到 v1 九向量（无 null，
`medical_prob=0.7466`），事件日志即时落盘 3 行。

---

## 9. 统计口径（跨版本怎么数才对）

- **原生口径**：指标只从事件里 `native.probs`（路由 bundle 模型的真实输出）
  聚合，按 `model_version` 分组，绝不从投影后的可能含 null 的数组反推。
- **组对账口径 `GROUP_CALIBER`**：8 个口径组对两个 schema 做**分区闭合**——
  5 个 1:1 组（news/sports/finance/education/entertainment）、
  1 个跨版本合并组 `g:medical_health`（v1 的 medical+wellness 与 v2 的
  medical_health 在同一组内聚合）、2 个 v1-only 退役组 `g:weather`、`g:tech`。
  组概率要求成员标签都有值，否则该组观测为 `None`（缺失不计零）。
- **禁止的口径**：把 v1 的 `medical`/`wellness` 与 v2 的 `medical_health`
  当三个独立标签直接拼表——回滚报告里的“错误口径表”展示了这会让合并类在
  切换点假性归零、让退役标签被误读为需求消失。
- `metrics.reconcile()` 的 `count_identity` / `group_caliber_partition_closes`
  等检查保证：事件数 = 各版本计数之和 = 各窗口计数之和；组赢家计数与原生
  赢家计数在组本体下闭合。

---

## 10. 测试覆盖（60 项，全部通过）

| 测试模块 | 覆盖 |
|---|---|
| `tests/test_labels.py` (16) | 冻结顺序、schema 分区、投影语义、`0.0` 与 `null` 区分、合并求和、稀疏 partial merge、组口径、`split_merge` 必抛 |
| `tests/test_models.py` | 制品与内存模型一致、确定性、softmax 稳定性、双模型主题 sanity（医疗/天气文本首位合理） |
| `tests/test_routing_binding.py` | 配置校验/快照历史/回滚、两路由器、停用版本回退、显式契约覆盖、8 调用方×两配置端到端绑定、配置-转换联动 1e-12、请求校验 |
| `tests/test_publisher.py` | 响应/事件/JSONL、health/versions、ephemeral 端口 HTTP（health、versions、predict 投影、batch、admin 配置+回滚、400/404） |
| `tests/test_metrics.py` | 稀疏组为 None、真实流 reconcile、原始表 vs 组表、JSONL 往返 |
| `tests/test_strategy_lab.py` | 两策略实验在 tmp 目录跑通且不变量成立、报告文件落盘 |
| `tests/test_rollback_drill.py` | 两策略演练 10 检查全过、合并报告生成 |

---

## 11. 接入真实模型

`publisher/models.py` 的 `Model` 是结构化协议：

```python
class Model(Protocol):
    model_id: str
    version_id: str
    schema_id: str
    labels: tuple[str, ...]
    def predict(self, text: str) -> ModelOutput: ...
```

把 `LocalKeywordModel` 换成任意客户端（本地 ONNX/transformers、内部推理
HTTP/gRPC、云 API），在 `publisher/registry.py:default_registry()` 中构造
`VersionBundle(version_id, model, schema, migration, converter_id)` 注册即可。
要求真实模型返回其 schema 上的完整或稀疏概率；稀疏键由投影层按
`missing`/`null` 处理。路由、绑定、投影、指标、回滚演练与 HTTP 层均无需改动。
`models/README.md` 记录了现有权重制品格式与重建方式。

---

## 12. 设计边界与备注

- 本仓库为迁移治理的**可运行参考实现与证据包**：本地模型是确定性词法占位模型，
  数字用于验证机制与口径，不代表真实模型精度；报告中的对照结论（零填充危害率、
  策略错配次数、回滚逐位一致、口径连续性）由代码与固定流量实际执行产生，可随时
  `bash check.sh` 复现。
- 配置快照与事件均为本地 JSON/JSONL，不访问网络；所有依赖仅 Python 3.11 标准库。
- 未执行 git commit（按交付约定，提交由你决定）。
