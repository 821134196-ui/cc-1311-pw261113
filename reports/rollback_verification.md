# 回滚演练与结果 / 统计口径核对报告

> 由 `python -m publisher verify` 生成。流程：基线 v1 配置 → 下发混跑配置 → 混跑流量 → 回滚到基线 → 同流量重放 → 逐项核对。

**总体结论：✅ 全部检查通过**

## 策略：tenant_pin

- 基线配置 `cfg-baseline-pin-v1` → 混跑配置 `cfg-pin-mixed-20261202` → 回滚至 `cfg-baseline-pin-v1`
- 每窗口请求数：208；事件日志：`/workspace/reports/drill/tenant_pin/events.jsonl`

| 检查项 | 结果 | 明细 |
|---|---|---|
| mixed_window_has_v2_traffic | PASS | mixed phase: 208 events, 104 routed to v2 |
| rollback_restored_baseline_config | PASS | current config=cfg-baseline-pin-v1 enabled=['v1']; rollback records=1 |
| post_rollback_routes_all_v1_bound_bundle | PASS | 208 post events all on the v1 bundle |
| post_rollback_results_match_direct_v1 | PASS | compared 208 responses x 9 positions against direct v1; mismatches=0 |
| all_events_native_outputs_match_routed_model | PASS | 416 events reproduce the exact output of their routed bundle |
| metrics_reconcile_all_checks | PASS | all reconcile checks passed |
| window_counts_reconcile | PASS | mixed=208 (expect 208), post=208 (expect 208) |
| merged_group_series_continuous_across_rollback | PASS | g:medical_health winner counts by phase: {'mixed': 56, 'post_rollback': 56} (v1 children summed at group caliber; v2 merge used directly) |
| naive_raw_label_cliff_visible | PASS | raw series split medical/wellness (v1) vs medical_health (v2); weather/tech exist only as v1 series — pooling raw labels would fake a collapse |
| projected_responses_have_null_slots_and_unsplit_group | PASS | all v2->legacy responses keep merged/retired slots null and carry splittable=false group |

### 统计口径：路由版本 × 窗口

| 窗口 | v1 事件 | v2 事件 | 合计 |
|---|---|---|---|
| mixed | 104 | 104 | 208 |
| post_rollback | 208 | 0 | 208 |

### 口径陷阱：按原始标签字符串直接汇总（错误口径）

| 模型版本 | 原始标签 | 赢家计数（全窗口） |
|---|---|---|
| v1 | education | 36 |
| v1 | entertainment | 36 |
| v1 | finance | 48 |
| v1 | medical | 36 |
| v1 | news | 24 |
| v1 | sports | 24 |
| v1 | tech | 24 |
| v1 | weather | 36 |
| v1 | wellness | 48 |
| v2 | education | 12 |
| v2 | entertainment | 12 |
| v2 | finance | 16 |
| v2 | medical_health | 28 |
| v2 | news | 28 |
| v2 | sports | 8 |

> `medical`/`wellness` 只出现在 v1 序列，`medical_health` 只出现在 v2 序列；若按标签名拼跨版本统计，合并类会在切换点假性归零/断崖，退役标签也会被误读为需求消失。

### 正确口径：组对账序列（赢家计数，按窗口）

| 口径组 | 说明 | mixed | post_rollback |
|---|---|---|---|
| g:news | 1:1 shared label | 36 | 16 |
| g:sports | 1:1 shared label | 16 | 16 |
| g:finance | 1:1 shared label | 32 | 32 |
| g:education | 1:1 shared label | 24 | 24 |
| g:entertainment | 1:1 shared label | 24 | 24 |
| g:medical_health | merged across versions — aggregate at group caliber | 56 | 56 |
| g:weather | v1-only retired label; no v2 counterpart | 12 | 24 |
| g:tech | v1-only retired label; no v2 counterpart | 8 | 16 |

## 策略：capability

- 基线配置 `cfg-baseline-cap-v1` → 混跑配置 `cfg-capability-mixed-20261202` → 回滚至 `cfg-baseline-cap-v1`
- 每窗口请求数：208；事件日志：`/workspace/reports/drill/capability/events.jsonl`

| 检查项 | 结果 | 明细 |
|---|---|---|
| mixed_window_has_v2_traffic | PASS | mixed phase: 208 events, 104 routed to v2 |
| rollback_restored_baseline_config | PASS | current config=cfg-baseline-cap-v1 enabled=['v1']; rollback records=1 |
| post_rollback_routes_all_v1_bound_bundle | PASS | 208 post events all on the v1 bundle |
| post_rollback_results_match_direct_v1 | PASS | compared 208 responses x 9 positions against direct v1; mismatches=0 |
| all_events_native_outputs_match_routed_model | PASS | 416 events reproduce the exact output of their routed bundle |
| metrics_reconcile_all_checks | PASS | all reconcile checks passed |
| window_counts_reconcile | PASS | mixed=208 (expect 208), post=208 (expect 208) |
| merged_group_series_continuous_across_rollback | PASS | g:medical_health winner counts by phase: {'mixed': 56, 'post_rollback': 56} (v1 children summed at group caliber; v2 merge used directly) |
| naive_raw_label_cliff_visible | PASS | raw series split medical/wellness (v1) vs medical_health (v2); weather/tech exist only as v1 series — pooling raw labels would fake a collapse |
| projected_responses_have_null_slots_and_unsplit_group | PASS | all v2->legacy responses keep merged/retired slots null and carry splittable=false group |

### 统计口径：路由版本 × 窗口

| 窗口 | v1 事件 | v2 事件 | 合计 |
|---|---|---|---|
| mixed | 104 | 104 | 208 |
| post_rollback | 208 | 0 | 208 |

### 口径陷阱：按原始标签字符串直接汇总（错误口径）

| 模型版本 | 原始标签 | 赢家计数（全窗口） |
|---|---|---|
| v1 | education | 36 |
| v1 | entertainment | 36 |
| v1 | finance | 48 |
| v1 | medical | 36 |
| v1 | news | 24 |
| v1 | sports | 24 |
| v1 | tech | 24 |
| v1 | weather | 36 |
| v1 | wellness | 48 |
| v2 | education | 12 |
| v2 | entertainment | 12 |
| v2 | finance | 16 |
| v2 | medical_health | 28 |
| v2 | news | 28 |
| v2 | sports | 8 |

> `medical`/`wellness` 只出现在 v1 序列，`medical_health` 只出现在 v2 序列；若按标签名拼跨版本统计，合并类会在切换点假性归零/断崖，退役标签也会被误读为需求消失。

### 正确口径：组对账序列（赢家计数，按窗口）

| 口径组 | 说明 | mixed | post_rollback |
|---|---|---|---|
| g:news | 1:1 shared label | 36 | 16 |
| g:sports | 1:1 shared label | 16 | 16 |
| g:finance | 1:1 shared label | 32 | 32 |
| g:education | 1:1 shared label | 24 | 24 |
| g:entertainment | 1:1 shared label | 24 | 24 |
| g:medical_health | merged across versions — aggregate at group caliber | 56 | 56 |
| g:weather | v1-only retired label; no v2 counterpart | 12 | 24 |
| g:tech | v1-only retired label; no v2 counterpart | 8 | 16 |

## 核对方法学

1. **结果核对**：回滚后同一语料重放，发布器返回的九位置向量与直接调用 `local-topic-cls-v1` 的 softmax 输出逐标签比对（容差 1e-12）。
2. **绑定核对**：每条事件记录路由版本、bundle 的 schema 版本与 converter id；`reconcile` 断言三者与注册表中的同一 `VersionBundle` 一致。
3. **口径核对**：指标只从模型原生输出聚合；跨版本统一到组本体（合并对求和、1:1 直连、退役标签独立成组）；缺失观测不计零。
4. **回滚语义**：回滚是配置历史指针回到 last-known-good 快照并记录 rollback 事件；v2 被停用后，能力规则命中 v2 也会回退默认 v1。

