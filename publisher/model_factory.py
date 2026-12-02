"""Lexicon and artifact builder for the two local models.

The lexicon is the *training data stand-in*: each label has bilingual keyword
weights.  ``v1`` keeps all nine legacy labels; ``v2`` is built from the same
evidence base but emits the six new-schema labels — the medical and wellness
lexicons are pooled into ``medical_health`` (the model is trained for the
merged class), and the weather/tech lexicons are dropped entirely.

Run ``python scripts/build_model_artifacts.py`` to (re)write
``models/v1/weights.json`` and ``models/v2/weights.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

from .labels import V1_LABELS, V2_LABELS

# Keyword -> weight per label.  Strong, topic-defining terms weigh more.
V1_LEXICON: dict[str, dict[str, float]] = {
    "news": {
        "新闻": 2.0, "报道": 1.6, "记者": 1.4, "消息": 1.2, "公告": 1.4,
        "头条": 1.8, "媒体": 1.2, "通讯社": 2.0, "发布会": 1.0, "声明": 1.2,
        "news": 2.0, "report": 1.6, "reporter": 1.4, "press": 1.4,
        "headline": 1.8, "breaking": 1.6, "announced": 1.2, "statement": 1.2,
        "据": 0.6, "近日": 0.8,
    },
    "sports": {
        "比赛": 2.0, "球队": 1.8, "球员": 1.8, "进球": 2.2, "联赛": 2.0,
        "赛季": 1.8, "冠军": 2.2, "足球": 2.4, "篮球": 2.4, "体育": 2.2,
        "奥运": 2.4, "裁判": 1.6, "比分": 2.0, "主场": 1.4, "客场": 1.4,
        "世锦赛": 2.2, "绝杀": 2.0, "点球": 2.0,
        "sports": 2.2, "match": 2.0, "team": 1.6, "player": 1.6, "goal": 2.2,
        "league": 2.0, "championship": 2.2, "football": 2.4, "basketball": 2.4,
        "olympic": 2.4, "referee": 1.6, "score": 1.4, "season": 1.4,
        "cup": 1.6, "win": 1.2,
    },
    "finance": {
        "股票": 2.2, "股市": 2.2, "基金": 2.0, "利率": 2.0, "央行": 2.2,
        "通胀": 2.0, "经济": 1.6, "投资": 1.8, "财报": 2.2, "营收": 2.0,
        "汇率": 2.0, "债券": 2.0, "银行": 1.6, "融资": 2.0, "大盘": 2.0,
        "涨停": 2.2, "降息": 2.2, "gdp": 2.0, "理财": 1.8,
        "finance": 2.0, "stock": 2.2, "market": 1.6, "fund": 2.0,
        "interest": 1.8, "bank": 1.6, "economy": 1.6, "investment": 1.8,
        "revenue": 2.0, "earnings": 2.0, "trading": 2.0, "bond": 2.0,
        "inflation": 2.0, "rate": 1.2, "shares": 2.0, "hedge": 1.6,
    },
    "medical": {
        "医院": 2.2, "医生": 2.0, "患者": 2.2, "手术": 2.4, "药物": 2.0,
        "临床": 2.2, "诊断": 2.2, "治疗": 2.2, "疾病": 2.0, "癌症": 2.4,
        "疫苗": 2.4, "门诊": 1.8, "护士": 1.8, "医药": 1.8, "疗效": 2.0,
        "确诊": 2.2, "病房": 1.8, "症状": 2.0, "处方": 2.0,
        "medical": 2.2, "hospital": 2.2, "doctor": 2.0, "patient": 2.2,
        "surgery": 2.4, "drug": 2.0, "clinical": 2.2, "diagnosis": 2.2,
        "treatment": 2.2, "disease": 2.0, "cancer": 2.4, "vaccine": 2.4,
        "nurse": 1.8, "therapy": 2.0, "symptom": 2.0, "clinic": 2.0,
    },
    "wellness": {
        "养生": 2.4, "保健": 2.2, "饮食": 1.8, "睡眠": 2.0, "瑜伽": 2.4,
        "健身": 2.2, "营养": 2.0, "健康": 2.0, "食疗": 2.2, "冥想": 2.2,
        "锻炼": 1.8, "作息": 1.8, "减重": 2.0, "素食": 2.0, "正念": 2.0,
        "wellness": 2.4, "health": 2.0, "nutrition": 2.0, "sleep": 2.0,
        "yoga": 2.4, "fitness": 2.2, "diet": 1.8, "meditation": 2.2,
        "exercise": 1.8, "wellbeing": 2.2, "mindfulness": 2.0, "workout": 2.0,
    },
    "education": {
        "学校": 2.0, "学生": 2.0, "老师": 2.0, "课程": 2.0, "考试": 2.2,
        "大学": 2.2, "教育": 2.4, "招生": 2.0, "学位": 2.0, "课堂": 1.8,
        "学习": 1.8, "高考": 2.4, "教学": 2.0, "开学": 1.8, "毕业": 1.8,
        "留学": 2.0, "奖学金": 2.0,
        "education": 2.4, "school": 2.0, "student": 2.0, "teacher": 2.0,
        "course": 2.0, "exam": 2.2, "university": 2.2, "college": 2.0,
        "curriculum": 2.0, "study": 1.8, "learning": 1.8, "scholarship": 2.0,
        "admission": 2.0, "campus": 1.8,
    },
    "entertainment": {
        "电影": 2.4, "导演": 2.2, "演员": 2.2, "票房": 2.4, "电视剧": 2.2,
        "综艺": 2.2, "明星": 2.0, "演唱会": 2.4, "音乐": 2.0, "专辑": 2.2,
        "娱乐": 2.4, "影院": 2.0, "剧情": 1.8, "上映": 2.0, "主演": 2.0,
        "歌手": 2.0, "剧集": 2.0, "票房榜": 2.2,
        "movie": 2.4, "film": 2.2, "director": 2.2, "actor": 2.2,
        "box office": 2.4, "drama": 2.0, "variety": 2.0, "celebrity": 2.0,
        "concert": 2.4, "music": 2.0, "album": 2.2, "entertainment": 2.4,
        "cinema": 2.0, "premiere": 2.0, "singer": 2.0, "series": 1.8,
    },
    "weather": {
        "天气": 2.6, "气温": 2.4, "下雨": 2.4, "暴雨": 2.6, "台风": 2.6,
        "预报": 2.2, "晴天": 2.2, "多云": 2.2, "降雪": 2.4, "降温": 2.2,
        "气象": 2.4, "湿度": 2.0, "雷阵雨": 2.4, "高温": 2.2, "寒潮": 2.4,
        "weather": 2.6, "temperature": 2.4, "rain": 2.2, "storm": 2.4,
        "typhoon": 2.6, "forecast": 2.2, "sunny": 2.2, "cloudy": 2.2,
        "snow": 2.2, "humidity": 2.0, "rainfall": 2.2, "heatwave": 2.2,
    },
    "tech": {
        "人工智能": 2.6, "芯片": 2.4, "算法": 2.2, "大模型": 2.6, "编程": 2.2,
        "软件": 2.0, "互联网": 2.0, "手机": 1.8, "代码": 2.2, "数据": 1.8,
        "云计算": 2.4, "机器人": 2.2, "量子": 2.4, "科技": 2.2, "模型": 1.6,
        "开源": 2.0, "算力": 2.2, "自动驾驶": 2.4,
        "technology": 2.2, "ai": 2.4, "algorithm": 2.2, "chip": 2.4,
        "software": 2.0, "programming": 2.2, "code": 2.2, "data": 1.8,
        "cloud": 2.0, "robot": 2.2, "quantum": 2.4, "smartphone": 1.8,
        "model": 1.6, "open source": 2.0, "gpu": 2.2, "llm": 2.4,
    },
}

# Small label biases keep the softmax from being perfectly flat on weak text
# and encode a mild prior.  Identical across versions where labels shared.
V1_BIAS: dict[str, float] = {label: 0.0 for label in V1_LABELS}
V2_BIAS: dict[str, float] = {label: 0.0 for label in V2_LABELS}


def build_v1_weights() -> dict[str, dict[str, float]]:
    return {label: dict(V1_LEXICON[label]) for label in V1_LABELS}


def build_v2_weights() -> dict[str, dict[str, float]]:
    """Pool medical+wellness into the merged class; drop weather/tech."""
    weights: dict[str, dict[str, float]] = {}
    for label in V2_LABELS:
        if label == "medical_health":
            pooled: dict[str, float] = {}
            for src in ("medical", "wellness"):
                for kw, w in V1_LEXICON[src].items():
                    # If a keyword ever appears in both source lexicons, keep
                    # the stronger evidence rather than double counting.
                    pooled[kw] = max(pooled.get(kw, 0.0), w)
            weights[label] = pooled
        else:
            weights[label] = dict(V1_LEXICON[label])
    return weights


def artifact_payload(version_id: str) -> dict:
    if version_id == "v1":
        return {
            "model_id": "local-topic-cls-v1",
            "version_id": "v1",
            "model_version": "1.0.0",
            "schema_id": "labels.v1",
            "description": "Local deterministic 9-label keyword classifier (legacy contract).",
            "temperature": 2.5,
            "weight_scale": 0.5,
            "labels": list(V1_LABELS),
            "bias": V1_BIAS,
            "weights": build_v1_weights(),
        }
    if version_id == "v2":
        return {
            "model_id": "local-topic-cls-v2",
            "version_id": "v2",
            "model_version": "2.0.0",
            "schema_id": "labels.v2",
            "description": "Local deterministic 6-label keyword classifier; medical+wellness merged, weather/tech retired.",
            "temperature": 2.5,
            "weight_scale": 0.5,
            "labels": list(V2_LABELS),
            "bias": V2_BIAS,
            "weights": build_v2_weights(),
        }
    raise ValueError(f"unknown model version {version_id!r}")


def write_artifacts(models_dir: str | Path) -> list[Path]:
    models_dir = Path(models_dir)
    written = []
    for version_id in ("v1", "v2"):
        target = models_dir / version_id / "weights.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(artifact_payload(version_id), ensure_ascii=False, indent=2, sort_keys=False) + "\n",
            encoding="utf-8",
        )
        written.append(target)
    return written
