# -*- coding: utf-8 -*-
"""
AdaptiveRecommender (`adaptive/recommender.py` — Mục 5.4-D4):
Bộ trộn bài ôn tập thích ứng `<60%` theo Đồ thị Tiên quyết Chủ đề F, ZPD và công thức `60/20/20`:
- Đồ thị Tiên quyết 5 cụm: `16–18 -> 19–21 -> 22–25 -> 26–28 -> 29–32`.
- Gói Chẩn đoán Khởi đầu (`6–8` câu) phủ đủ 6 chỉ báo `NLc` và 4 cụm bài (`16–18`, `19–21`, `22–25`, `26–32`).
- Bộ trộn `60/20/20`:
  1. `60%` `GAP_REMEDIATION` (`< 60%`): xếp hạng ưu tiên theo
     `Priority(k) = (0.60 - M(k)) + 0.15 * I(Tier3_recent) + 0.10 * prereq_boost`,
     áp dụng ZPD (`NB/TH` cho `CRITICAL_GAP`, `TH/VD` cho `WEAK`).
  2. `20%` `DIAGNOSTIC` (`UNASSESSED` / `LOW_CONFIDENCE`).
  3. `20%` `CONSOLIDATION` (`DEVELOPING` / `MASTERED` ôn giãn cách).
- Cấm lặp lại `item_id` trong 10 lượt gần nhất; ưu tiên biến thể đẳng cấu cho các blueprint vừa sai.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence

from student_module.adaptive.mastery_engine import MASTERY_GAP_THRESHOLD, MasteryEngine
from student_module.config import VALID_NLC_CODES
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import (
    MasterySnapshot,
    PublicItemDTO,
    RecommendationItem,
    RecommendationPlan,
)

# Đồ thị Tiên quyết Chủ đề F gồm 5 cụm tuần tự
PREREQ_CLUSTERS: tuple[tuple[str, ...], ...] = (
    ("Bài 16", "Bài 17", "Bài 18"),
    ("Bài 19", "Bài 20", "Bài 21"),
    ("Bài 22", "Bài 23", "Bài 24", "Bài 25"),
    ("Bài 26", "Bài 27", "Bài 28"),
    ("Bài 29", "Bài 30", "Bài 31", "Bài 32"),
)

# 4 cụm bài chẩn đoán khởi đầu theo đặc tả Mục 5.4-D3
DIAGNOSTIC_CLUSTERS: tuple[tuple[str, ...], ...] = (
    ("Bài 16", "Bài 17", "Bài 18"),
    ("Bài 19", "Bài 20", "Bài 21"),
    ("Bài 22", "Bài 23", "Bài 24", "Bài 25"),
    ("Bài 26", "Bài 27", "Bài 28", "Bài 29", "Bài 30", "Bài 31", "Bài 32"),
)

LESSON_TO_CLUSTER_IDX: dict[str, int] = {
    lesson: idx
    for idx, cluster in enumerate(PREREQ_CLUSTERS)
    for lesson in cluster
}

LESSON_PREREQUISITES: dict[str, tuple[str, ...]] = {
    lesson: (PREREQ_CLUSTERS[idx - 1] if idx > 0 else ())
    for idx, cluster in enumerate(PREREQ_CLUSTERS)
    for lesson in cluster
}


def get_lesson_cluster_index(bai_hoc: str) -> int:
    """Trả về chỉ số cụm tiên quyết (0..4) của bài học trong Chủ đề F."""
    return LESSON_TO_CLUSTER_IDX.get(str(bai_hoc), 4)


def compute_gap_priority(
    mastery_score: float,
    tier3_recent: bool,
    prereq_boost: float,
) -> float:
    """
    Công thức xếp hạng ưu tiên lỗ hổng Mục 5.4-D4:
    `Priority(k) = (0.60 - M(k)) + 0.15 * I(Tier3_recent) + 0.10 * prereq_boost`.
    """
    base_gap = max(0.0, MASTERY_GAP_THRESHOLD - float(mastery_score))
    t3_term = 0.15 if tier3_recent else 0.0
    prereq_term = 0.10 * max(0.0, min(1.0, float(prereq_boost)))
    return round(base_gap + t3_term + prereq_term, 6)


def zpd_difficulty_order(band: str) -> tuple[str, ...]:
    """Thang độ khó Vùng Phát triển Gần (ZPD, Vygotsky 1978)."""
    if band == "CRITICAL_GAP":
        return ("NB", "TH", "VD")
    if band == "WEAK":
        return ("TH", "VD", "NB")
    if band in ("DEVELOPING", "MASTERED"):
        return ("TH", "VD", "NB")
    return ("NB", "TH", "VD")


class AdaptiveRecommender:
    """Bộ lập kế hoạch ôn tập thích ứng `<60%` theo tỷ lệ `60/20/20` và đồ thị tiên quyết."""

    def __init__(
        self,
        vault: QuestionVault,
        mastery_engine: MasteryEngine,
        storage: TelemetryStorage,
    ) -> None:
        self.vault = vault
        self.mastery_engine = mastery_engine
        self.storage = storage

    def _get_recent_missed_blueprints_by_lesson(
        self, student_pseudonym_id: str, limit: int = 30
    ) -> dict[str, list[str]]:
        attempts = self.storage.get_student_attempts(
            student_pseudonym_id, limit=limit, ascending=False
        )
        missed: dict[str, list[str]] = {}
        for rec in attempts:
            if rec.blueprint_id and (
                rec.raw_score < 1.0 - 1e-9 or int(rec.tier_unlocked) >= 2
            ):
                bucket = missed.setdefault(rec.bai_hoc, [])
                if rec.blueprint_id not in bucket:
                    bucket.append(rec.blueprint_id)
        return missed

    def rank_weak_lessons(
        self,
        student_pseudonym_id: str,
        lesson_snapshots: Optional[Sequence[MasterySnapshot]] = None,
    ) -> list[dict[str, Any]]:
        """
        Xếp hạng toàn bộ bài học có lỗ hổng (`CRITICAL_GAP` / `WEAK`, `M < 0.60`) theo:
        `Priority(k) = (0.60 - M(k)) + 0.15 * I(Tier3_recent) + 0.10 * prereq_boost`.
        Nếu học sinh yếu đồng thời cả bài nền tảng và bài nâng cao ở cụm sau,
        bài nền tảng nhận `prereq_boost = 1.0`.
        """
        snaps = (
            list(lesson_snapshots)
            if lesson_snapshots is not None
            else self.mastery_engine.recompute_student_mastery(
                student_pseudonym_id, persist=True
            )["lesson"]
        )
        weak_snaps = [s for s in snaps if s.band in ("CRITICAL_GAP", "WEAK")]
        if not weak_snaps:
            return []

        weak_clusters = {get_lesson_cluster_index(s.axis_key) for s in weak_snaps}
        max_weak_cluster = max(weak_clusters)

        ranked: list[dict[str, Any]] = []
        for snap in weak_snaps:
            c_idx = get_lesson_cluster_index(snap.axis_key)
            # Có bài nâng cao ở cụm sau cũng đang yếu -> kích hoạt prereq_boost = 1.0
            prereq_boost = 1.0 if c_idx < max_weak_cluster else 0.0
            t3_recent = self.mastery_engine.has_recent_tier3(
                student_pseudonym_id, "lesson", snap.axis_key
            )
            priority = compute_gap_priority(
                mastery_score=snap.mastery_score,
                tier3_recent=t3_recent,
                prereq_boost=prereq_boost,
            )
            ranked.append(
                {
                    "snapshot": snap,
                    "bai_hoc": snap.axis_key,
                    "band": snap.band,
                    "mastery_score": snap.mastery_score,
                    "cluster_index": c_idx,
                    "tier3_recent": t3_recent,
                    "prereq_boost": prereq_boost,
                    "priority_score": priority,
                }
            )

        # Sắp xếp ưu tiên điểm cao nhất; nếu bằng nhau thì ưu tiên cụm nền tảng trước
        ranked.sort(
            key=lambda row: (
                -row["priority_score"],
                row["cluster_index"],
                row["mastery_score"],
                row["bai_hoc"],
            )
        )
        return ranked

    def _pick_item_from_candidates(
        self,
        candidates: Sequence[PublicItemDTO],
        preferred_nlc: set[str],
        preferred_diffs: Sequence[str],
        picked_uids: set[str],
        picked_item_ids: set[str],
        excluded_item_ids: set[str],
    ) -> Optional[PublicItemDTO]:
        eligible = [
            it
            for it in candidates
            if it.content_uid not in picked_uids
            and it.item_id not in picked_item_ids
            and it.item_id not in excluded_item_ids
        ]
        if not eligible:
            return None

        diff_rank = {d: idx for idx, d in enumerate(preferred_diffs)}

        def _score(item: PublicItemDTO) -> tuple[int, int, str]:
            d_pos = diff_rank.get(item.muc_do, 99)
            nlc_hits = sum(1 for c in item.chi_bao_NLc if c in preferred_nlc)
            return (d_pos, -nlc_hits, item.content_uid)

        eligible.sort(key=_score)
        return eligible[0]

    def _select_for_lesson(
        self,
        bai_hoc: str,
        band: str,
        preferred_nlc: set[str],
        missed_blueprints: Sequence[str],
        picked_uids: set[str],
        picked_item_ids: set[str],
        excluded_uids: set[str],
        excluded_item_ids: set[str],
        prefer_isomorphic: bool = False,
    ) -> tuple[Optional[PublicItemDTO], bool]:
        """Chọn 1 câu phù hợp ZPD cho `bai_hoc`, ưu tiên biến thể đẳng cấu nếu học sinh vừa sai blueprint."""
        pref_diffs = zpd_difficulty_order(band)
        all_excl_uids = excluded_uids | picked_uids
        all_excl_ids = excluded_item_ids | picked_item_ids

        # Ưu tiên biến thể đẳng cấu cho các blueprint vừa làm sai
        if prefer_isomorphic and missed_blueprints:
            for bp in missed_blueprints:
                for diff in pref_diffs:
                    variant = self.vault.get_isomorphic_variant(
                        blueprint_id=bp,
                        exclude_uids=all_excl_uids,
                        bai_hoc=bai_hoc,
                        muc_do=diff,
                    )
                    if (
                        variant is not None
                        and variant.public.content_uid not in all_excl_uids
                        and variant.public.item_id not in all_excl_ids
                    ):
                        return variant.public, True

        candidates = self.vault.get_public_items(
            bai_hoc=bai_hoc,
            exclude_uids=all_excl_uids,
            exclude_item_ids=all_excl_ids,
        )
        chosen = self._pick_item_from_candidates(
            candidates=candidates,
            preferred_nlc=preferred_nlc,
            preferred_diffs=pref_diffs,
            picked_uids=picked_uids,
            picked_item_ids=picked_item_ids,
            excluded_item_ids=excluded_item_ids,
        )
        return chosen, False

    def build_diagnostic_starter_pack(
        self,
        student_pseudonym_id: str,
        total_items: int = 8,
    ) -> RecommendationPlan:
        """
        Gói Chẩn đoán Khởi đầu (6–8 câu) dành cho học sinh mới (`UNASSESSED`),
        phủ tối đa cả 6 chỉ báo `NLc` (`CC1–CS3`) và cả 4 cụm bài (`16–18`, `19–21`, `22–25`, `26–32`).
        """
        target = max(1, int(total_items))
        recent_item_ids = set(
            self.storage.get_recent_item_ids(student_pseudonym_id, limit=10)
        )
        recent_uids = set(
            self.storage.get_recent_content_uids(student_pseudonym_id, limit=10)
        )

        pool = self.vault.get_public_items(
            exclude_uids=recent_uids,
            exclude_item_ids=recent_item_ids,
        )
        # Nếu kho quá nhỏ sau khi loại recent_uids, vẫn giữ cấm lặp item_id
        if len(pool) < target:
            pool = self.vault.get_public_items(exclude_item_ids=recent_item_ids)

        picked: list[RecommendationItem] = []
        picked_uids: set[str] = set()
        picked_item_ids: set[str] = set()
        covered_nlc: set[str] = set()
        covered_clusters: set[int] = set()
        covered_lessons: set[str] = set()
        covered_types: set[str] = set()

        def _diag_cluster_of(lesson: str) -> int:
            for idx, grp in enumerate(DIAGNOSTIC_CLUSTERS):
                if lesson in grp:
                    return idx
            return 3

        while len(picked) < target:
            remaining = [
                it
                for it in pool
                if it.content_uid not in picked_uids
                and it.item_id not in picked_item_ids
            ]
            if not remaining:
                break

            def _coverage_gain(item: PublicItemDTO) -> tuple[int, int, int, int, str]:
                new_nlc = sum(
                    1
                    for c in item.chi_bao_NLc
                    if c in VALID_NLC_CODES and c not in covered_nlc
                )
                c_idx = _diag_cluster_of(item.bai_hoc)
                new_cluster = 1 if c_idx not in covered_clusters else 0
                new_type = 1 if item.loai_cau_hoi not in covered_types else 0
                new_lesson = 1 if item.bai_hoc not in covered_lessons else 0
                # Ưu tiên phủ cụm mới và chỉ báo NLc mới trước
                return (-(new_cluster * 3 + new_nlc * 2), -new_type, -new_lesson, c_idx, item.content_uid)

            remaining.sort(key=_coverage_gain)
            best = remaining[0]
            c_idx = _diag_cluster_of(best.bai_hoc)
            covered_clusters.add(c_idx)
            covered_lessons.add(best.bai_hoc)
            covered_types.add(best.loai_cau_hoi)
            for code in best.chi_bao_NLc:
                covered_nlc.add(code)
            picked_uids.add(best.content_uid)
            picked_item_ids.add(best.item_id)
            picked.append(
                RecommendationItem(
                    public_item=best,
                    slot_type="DIAGNOSTIC",
                    target_axis=best.bai_hoc,
                    priority_score=1.0,
                    reason=(
                        f"Chẩn đoán khởi đầu cụm bài {DIAGNOSTIC_CLUSTERS[c_idx][0]}–"
                        f"{DIAGNOSTIC_CLUSTERS[c_idx][-1]} ({', '.join(best.chi_bao_NLc) or 'NLc'})."
                    ),
                )
            )

        n = len(picked)
        return RecommendationPlan(
            student_pseudonym_id=student_pseudonym_id,
            items=tuple(picked),
            weak_lessons=(),
            weak_nlc=(),
            gap_ratio=0.0,
            diagnostic_ratio=1.0 if n > 0 else 0.0,
            consolidation_ratio=0.0,
        )

    def build_adaptive_practice_set(
        self,
        student_pseudonym_id: str,
        total_items: int = 10,
        use_starter_pack_if_cold: bool = True,
    ) -> RecommendationPlan:
        """
        Xây dựng bộ luyện tập cá nhân hóa `60/20/20`:
        - Nếu học sinh mới hoàn toàn (`0` bài đã đánh giá & `0` bài `LOW_CONFIDENCE`),
          tự động kích hoạt Gói Chẩn đoán Khởi đầu (6–8 câu phủ 6 NLc + 4 cụm bài).
        - Ngược lại, trộn đúng tỷ lệ:
          * `60%` `GAP_REMEDIATION` (`M < 0.60`, xếp hạng theo Priority + prereq_boost + ZPD).
          * `20%` `DIAGNOSTIC` (`UNASSESSED` / `LOW_CONFIDENCE`).
          * `20%` `CONSOLIDATION` (`DEVELOPING` / `MASTERED` ôn giãn cách).
        - Tuyệt đối không lặp `item_id` trong 10 lượt gần nhất.
        """
        target = max(1, int(total_items))
        computed = self.mastery_engine.recompute_student_mastery(
            student_pseudonym_id, persist=True
        )
        lesson_snaps = computed["lesson"]
        nlc_snaps = computed["nlc"]

        assessed_or_low = [s for s in lesson_snaps if s.n_items > 0]
        if use_starter_pack_if_cold and not assessed_or_low:
            starter_size = min(8, max(6, target)) if target >= 6 else target
            return self.build_diagnostic_starter_pack(
                student_pseudonym_id, total_items=starter_size
            )

        recent_item_ids = set(
            self.storage.get_recent_item_ids(student_pseudonym_id, limit=10)
        )
        recent_uids = set(
            self.storage.get_recent_content_uids(student_pseudonym_id, limit=10)
        )
        missed_bp_map = self._get_recent_missed_blueprints_by_lesson(
            student_pseudonym_id
        )

        ranked_weak = self.rank_weak_lessons(
            student_pseudonym_id, lesson_snapshots=lesson_snaps
        )
        weak_lesson_names = tuple(row["bai_hoc"] for row in ranked_weak)
        weak_nlc_snaps = [s for s in nlc_snaps if s.band in ("CRITICAL_GAP", "WEAK")]
        weak_nlc_codes = tuple(s.axis_key for s in weak_nlc_snaps)
        weak_nlc_set = set(weak_nlc_codes)

        diag_snaps = [
            s for s in lesson_snaps if s.band in ("UNASSESSED", "LOW_CONFIDENCE")
        ]
        # Trong nhóm chẩn đoán, ưu tiên xác nhận các bài LOW_CONFIDENCE có điểm < 0.60 trước
        diag_snaps.sort(
            key=lambda s: (
                0 if (s.band == "LOW_CONFIDENCE" and s.mastery_score < MASTERY_GAP_THRESHOLD) else (1 if s.band == "LOW_CONFIDENCE" else 2),
                get_lesson_cluster_index(s.axis_key),
                s.axis_key,
            )
        )
        diag_nlc_set = {
            s.axis_key for s in nlc_snaps if s.band in ("UNASSESSED", "LOW_CONFIDENCE")
        }

        cons_snaps = [
            s for s in lesson_snaps if s.band in ("DEVELOPING", "MASTERED")
        ]
        # Ôn giãn cách: bài cập nhật cũ nhất (lâu chưa ôn nhất) đưa lên trước
        cons_snaps.sort(key=lambda s: (s.updated_at or "", s.mastery_score, s.axis_key))

        # Tính hạn mức 60 / 20 / 20
        gap_quota = round(target * 0.60)
        diag_quota = round(target * 0.20)
        cons_quota = max(0, target - gap_quota - diag_quota)

        picked: list[RecommendationItem] = []
        picked_uids: set[str] = set()
        picked_item_ids: set[str] = set()

        # --------------------------------------------------------------
        # 1. 60% SUẤT BÙ LỖ HỔNG (GAP_REMEDIATION)
        # --------------------------------------------------------------
        gap_picked = 0
        if ranked_weak:
            # Xoay vòng qua các bài yếu theo đúng thứ tự Priority (bài ưu tiên cao nhất có thể nhận nhiều suất nếu đủ câu)
            max_rounds = gap_quota + 2
            for _round in range(max_rounds):
                if gap_picked >= gap_quota:
                    break
                added_in_round = False
                for row in ranked_weak:
                    if gap_picked >= gap_quota:
                        break
                    lesson = row["bai_hoc"]
                    band = row["band"]
                    chosen, is_iso = self._select_for_lesson(
                        bai_hoc=lesson,
                        band=band,
                        preferred_nlc=weak_nlc_set,
                        missed_blueprints=missed_bp_map.get(lesson, ()),
                        picked_uids=picked_uids,
                        picked_item_ids=picked_item_ids,
                        excluded_uids=recent_uids,
                        excluded_item_ids=recent_item_ids,
                        prefer_isomorphic=True,
                    )
                    if chosen is None:
                        continue
                    picked_uids.add(chosen.content_uid)
                    picked_item_ids.add(chosen.item_id)
                    reason_parts = [
                        f"Bù lỗ hổng {lesson} ({band}, M={row['mastery_score']:.0%})"
                    ]
                    if row["prereq_boost"] > 0:
                        reason_parts.append("ưu tiên bài nền tảng tiên quyết")
                    if row["tier3_recent"]:
                        reason_parts.append("vừa mở Tầng 3 gần đây")
                    if is_iso:
                        reason_parts.append("biến thể đẳng cấu chống học vẹt")
                    picked.append(
                        RecommendationItem(
                            public_item=chosen,
                            slot_type="GAP_REMEDIATION",
                            target_axis=lesson,
                            priority_score=row["priority_score"],
                            reason="; ".join(reason_parts) + ".",
                        )
                    )
                    gap_picked += 1
                    added_in_round = True
                if not added_in_round:
                    break

        # Nếu vẫn còn suất bù lỗ hổng nhưng hết câu theo bài yếu, thử tìm theo chỉ báo NLc yếu
        if gap_picked < gap_quota and weak_nlc_snaps:
            weak_nlc_snaps.sort(key=lambda s: (s.mastery_score, s.axis_key))
            for nlc_snap in weak_nlc_snaps:
                if gap_picked >= gap_quota:
                    break
                cands = self.vault.get_public_items(
                    chi_bao_nlc=nlc_snap.axis_key,
                    exclude_uids=recent_uids | picked_uids,
                    exclude_item_ids=recent_item_ids | picked_item_ids,
                )
                chosen = self._pick_item_from_candidates(
                    candidates=cands,
                    preferred_nlc=weak_nlc_set,
                    preferred_diffs=zpd_difficulty_order(nlc_snap.band),
                    picked_uids=picked_uids,
                    picked_item_ids=picked_item_ids,
                    excluded_item_ids=recent_item_ids,
                )
                if chosen is None:
                    continue
                picked_uids.add(chosen.content_uid)
                picked_item_ids.add(chosen.item_id)
                prio = compute_gap_priority(nlc_snap.mastery_score, False, 0.0)
                picked.append(
                    RecommendationItem(
                        public_item=chosen,
                        slot_type="GAP_REMEDIATION",
                        target_axis=nlc_snap.axis_key,
                        priority_score=prio,
                        reason=f"Bù lỗ hổng chỉ báo năng lực {nlc_snap.axis_key} (M={nlc_snap.mastery_score:.0%}).",
                    )
                )
                gap_picked += 1

        # --------------------------------------------------------------
        # 2. 20% SUẤT CHẨN ĐOÁN (DIAGNOSTIC)
        # --------------------------------------------------------------
        diag_picked = 0
        for snap in diag_snaps:
            if diag_picked >= diag_quota:
                break
            chosen, _ = self._select_for_lesson(
                bai_hoc=snap.axis_key,
                band=snap.band,
                preferred_nlc=diag_nlc_set,
                missed_blueprints=(),
                picked_uids=picked_uids,
                picked_item_ids=picked_item_ids,
                excluded_uids=recent_uids,
                excluded_item_ids=recent_item_ids,
                prefer_isomorphic=False,
            )
            if chosen is None:
                continue
            picked_uids.add(chosen.content_uid)
            picked_item_ids.add(chosen.item_id)
            label = (
                "Xác nhận năng lực (cần thêm 1 câu đủ Cold-Start Guard)"
                if snap.band == "LOW_CONFIDENCE"
                else "Chẩn đoán bài học chưa đánh giá"
            )
            picked.append(
                RecommendationItem(
                    public_item=chosen,
                    slot_type="DIAGNOSTIC",
                    target_axis=snap.axis_key,
                    priority_score=0.5,
                    reason=f"{label}: {snap.axis_key}.",
                )
            )
            diag_picked += 1

        # --------------------------------------------------------------
        # 3. 20% SUẤT CỦNG CỐ & ÔN GIÃN CÁCH (CONSOLIDATION)
        # --------------------------------------------------------------
        cons_picked = 0
        for snap in cons_snaps:
            if cons_picked >= cons_quota:
                break
            chosen, _ = self._select_for_lesson(
                bai_hoc=snap.axis_key,
                band=snap.band,
                preferred_nlc=set(),
                missed_blueprints=(),
                picked_uids=picked_uids,
                picked_item_ids=picked_item_ids,
                excluded_uids=recent_uids,
                excluded_item_ids=recent_item_ids,
                prefer_isomorphic=False,
            )
            if chosen is None:
                continue
            picked_uids.add(chosen.content_uid)
            picked_item_ids.add(chosen.item_id)
            picked.append(
                RecommendationItem(
                    public_item=chosen,
                    slot_type="CONSOLIDATION",
                    target_axis=snap.axis_key,
                    priority_score=0.2,
                    reason=f"Ôn tập giãn cách củng cố {snap.axis_key} ({snap.band}, M={snap.mastery_score:.0%}).",
                )
            )
            cons_picked += 1

        # --------------------------------------------------------------
        # 4. LẤP ĐẦY SUẤT CÒN THIẾU (VẪN TUÂN THỦ TUYỆT ĐỐI CẤM LẶP 10 ITEM GẦN NHẤT)
        # --------------------------------------------------------------
        if len(picked) < target:
            # Ưu tiên bổ sung từ Diagnostic rồi Consolidation rồi bất kỳ câu hợp lệ nào trong Vault B
            fallback_buckets = [
                ("DIAGNOSTIC", diag_snaps),
                ("CONSOLIDATION", cons_snaps),
            ]
            for slot_name, bucket_snaps in fallback_buckets:
                for snap in bucket_snaps:
                    if len(picked) >= target:
                        break
                    chosen, _ = self._select_for_lesson(
                        bai_hoc=snap.axis_key,
                        band=snap.band,
                        preferred_nlc=diag_nlc_set if slot_name == "DIAGNOSTIC" else set(),
                        missed_blueprints=(),
                        picked_uids=picked_uids,
                        picked_item_ids=picked_item_ids,
                        excluded_uids=recent_uids,
                        excluded_item_ids=recent_item_ids,
                        prefer_isomorphic=False,
                    )
                    if chosen is None:
                        continue
                    picked_uids.add(chosen.content_uid)
                    picked_item_ids.add(chosen.item_id)
                    picked.append(
                        RecommendationItem(
                            public_item=chosen,
                            slot_type=slot_name,
                            target_axis=snap.axis_key,
                            priority_score=0.3 if slot_name == "DIAGNOSTIC" else 0.15,
                            reason=f"Bổ sung {slot_name.lower()} cho {snap.axis_key}.",
                        )
                    )

        if len(picked) < target:
            remaining_pool = self.vault.get_public_items(
                exclude_uids=recent_uids | picked_uids,
                exclude_item_ids=recent_item_ids | picked_item_ids,
            )
            for cand in remaining_pool:
                if len(picked) >= target:
                    break
                picked_uids.add(cand.content_uid)
                picked_item_ids.add(cand.item_id)
                picked.append(
                    RecommendationItem(
                        public_item=cand,
                        slot_type="DIAGNOSTIC",
                        target_axis=cand.bai_hoc,
                        priority_score=0.1,
                        reason=f"Bổ sung luyện tập tổng hợp ({cand.bai_hoc}).",
                    )
                )

        n_total = len(picked)
        if n_total > 0:
            gap_ratio = round(
                sum(1 for it in picked if it.slot_type == "GAP_REMEDIATION") / n_total,
                4,
            )
            diag_ratio = round(
                sum(1 for it in picked if it.slot_type == "DIAGNOSTIC") / n_total,
                4,
            )
            cons_ratio = round(
                sum(1 for it in picked if it.slot_type == "CONSOLIDATION") / n_total,
                4,
            )
        else:
            gap_ratio = diag_ratio = cons_ratio = 0.0

        return RecommendationPlan(
            student_pseudonym_id=student_pseudonym_id,
            items=tuple(picked),
            weak_lessons=weak_lesson_names,
            weak_nlc=weak_nlc_codes,
            gap_ratio=gap_ratio,
            diagnostic_ratio=diag_ratio,
            consolidation_ratio=cons_ratio,
        )


__all__ = [
    "PREREQ_CLUSTERS",
    "DIAGNOSTIC_CLUSTERS",
    "LESSON_TO_CLUSTER_IDX",
    "LESSON_PREREQUISITES",
    "get_lesson_cluster_index",
    "compute_gap_priority",
    "zpd_difficulty_order",
    "AdaptiveRecommender",
]
