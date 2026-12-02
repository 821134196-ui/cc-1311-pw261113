# 本地双版本模型制品

本目录包含发布器在离线环境下使用的两个**确定性本地模型**，它们是真实模型服务的
占位实现（same `Model` interface：`predict(text) -> ModelOutput`），用纯 Python
标准库实现的双语关键词加权 + 稳定 softmax，保证所有演练、测试、报告可复现。

| 版本 | 制品 | 模型 ID | Schema | 标签数 | 说明 |
|---|---|---|---|---:|---|
| v1（旧） | `v1/weights.json` | `local-topic-cls-v1` | `labels.v1` | 9 | 冻结的旧位置顺序，含 `medical`/`wellness` 与 `weather`/`tech` |
| v2（新） | `v2/weights.json` | `local-topic-cls-v2` | `labels.v2` | 6 | `medical`+`wellness` 合并为 `medical_health`；`weather`/`tech` 退役 |

## 权重文件格式

```json
{
  "model_id": "local-topic-cls-v2",
  "version_id": "v2",
  "schema_id": "labels.v2",
  "temperature": 2.5,
  "weight_scale": 0.5,
  "labels": ["news", "sports", "finance", "medical_health", "education", "entertainment"],
  "bias": {"news": 0.0, ...},
  "weights": {"medical_health": {"医院": 2.2, "yoga": 2.4, ...}, ...}
}
```

打分：`score(label) = bias + Σ keyword 命中次数 × weight × weight_scale`
（中文按子串计数，英文单词按整词匹配，英文短语按子串），随后
`softmax(score / temperature)`。

## 重新生成

词法表的唯一来源是 `publisher/model_factory.py`；修改词表后执行：

```bash
python3 scripts/build_model_artifacts.py
# 或
python3 -m publisher build-models
```

## 替换为真实模型

`publisher/models.py` 的 `Model` 协议只有 `model_id / version_id / schema_id /
labels / predict(text)`。把 `LocalKeywordModel` 换成调用 HTTP/gRPC/ONNX 的客户端、
在 `publisher/registry.py:default_registry()` 中装配即可；路由、版本束绑定、
投影与统计口径代码不需要任何改动。真实模型输出稀疏时（只返回部分标签），
转换层同样把未返回标签表示为 `null`/`missing`，不会补零。
