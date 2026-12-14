# -*- coding: utf-8 -*-
"""Gói Cá nhân hóa Lỗ hổng Năng lực `<60%` (MasteryEngine 2 trục & AdaptiveRecommender 60/20/20)."""

from student_module.adaptive.mastery_engine import (
    COGNITIVE_WEIGHTS,
    COLD_START_MIN_ITEMS,
    CRITICAL_GAP_THRESHOLD,
    LAMBDA_BY_TIER,
    MASTERED_MAX_HDI,
    MASTERED_MIN_ITEMS,
    MASTERED_MIN_SCORE,
    MASTERY_GAP_THRESHOLD,
    RECENCY_DECAY,
    SLIDING_WINDOW,
    TF_STEP_SCORES,
    MasteryEngine,
)
from student_module.adaptive.recommender import (
    DIAGNOSTIC_CLUSTERS,
    LESSON_PREREQUISITES,
    LESSON_TO_CLUSTER_IDX,
    PREREQ_CLUSTERS,
    AdaptiveRecommender,
    compute_gap_priority,
    get_lesson_cluster_index,
    zpd_difficulty_order,
)

__all__ = [
    "LAMBDA_BY_TIER",
    "COGNITIVE_WEIGHTS",
    "TF_STEP_SCORES",
    "RECENCY_DECAY",
    "SLIDING_WINDOW",
    "MASTERY_GAP_THRESHOLD",
    "CRITICAL_GAP_THRESHOLD",
    "MASTERED_MIN_SCORE",
    "MASTERED_MIN_ITEMS",
    "MASTERED_MAX_HDI",
    "COLD_START_MIN_ITEMS",
    "MasteryEngine",
    "PREREQ_CLUSTERS",
    "DIAGNOSTIC_CLUSTERS",
    "LESSON_TO_CLUSTER_IDX",
    "LESSON_PREREQUISITES",
    "get_lesson_cluster_index",
    "compute_gap_priority",
    "zpd_difficulty_order",
    "AdaptiveRecommender",
]
