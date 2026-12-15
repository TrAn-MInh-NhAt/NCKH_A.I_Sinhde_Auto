# -*- coding: utf-8 -*-
"""
AdaptiveRecommender & PrerequisiteDAG (`adaptive/recommender.py` — AI-03):
Bộ lập kế hoạch ôn tập thích ứng `<60%` theo Đồ thị Có hướng Không Chu trình
(`PrerequisiteDAG`) chuẩn giáo trình SGK Tin học 10 KNTT Chủ đề F (`Bài 16..32`),
kết hợp DAG Năng lực `NLc` (`CC1 -> CC2 -> CS2`, `CC4 -> CS1 -> CS3`), ZPD và tỷ lệ `60/20/20`.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Mapping, Optional, Sequence

from student_module.adaptive.mastery_engine import MASTERY_GAP_THRESHOLD, MasteryEngine
from student_module.config import VALID_LESSONS, VALID_NLC_CODES
from student_module.data_access.question_vault import QuestionVault
from student_module.data_access.storage import TelemetryStorage
from student_module.schemas.models import (
    MasterySnapshot,
    PublicItemDTO,
    RecommendationItem,
    RecommendationPlan,
)
from student_module.schemas.normalizer import normalize_lesson

LESSON_SHORT_TITLES: dict[str, str] = {
    "Bài 16": "Ngôn ngữ lập trình bậc cao và Python",
    "Bài 17": "Biến và lệnh gán",
    "Bài 18": "Các lệnh vào ra đơn giản",
    "Bài 19": "Câu lệnh rẽ nhánh if",
    "Bài 20": "Câu lệnh lặp for",
    "Bài 21": "Câu lệnh lặp while",
    "Bài 22": "Kiểu dữ liệu danh sách",
    "Bài 23": "Một số lệnh làm việc với dữ liệu danh sách",
    "Bài 24": "Xâu kí tự",
    "Bài 25": "Một số lệnh làm việc với xâu kí tự",
    "Bài 26": "Hàm trong Python",
    "Bài 27": "Tham số của hàm",
    "Bài 28": "Phạm vi của biến",
    "Bài 29": "Nhận biết lỗi chương trình",
    "Bài 30": "Kiểm thử và gỡ lỗi chương trình",
    "Bài 31": "Thực hành viết chương trình đơn giản",
    "Bài 32": "Ôn tập lập trình Python",
}

# Đồ thị Tiên quyết thực tế theo giáo trình SGK Tin học 10 KNTT Chủ đề F (AI-03):
# Ánh xạ từng bài học -> danh sách các bài tiên quyết trực tiếp của bài đó.
TOPIC_F_DIRECT_PREREQUISITES: dict[str, tuple[str, ...]] = {
    "Bài 16": (),
    "Bài 17": ("Bài 16",),
    "Bài 18": ("Bài 17",),
    "Bài 19": ("Bài 18",),
    "Bài 20": ("Bài 19",),
    "Bài 21": ("Bài 20",),
    "Bài 22": ("Bài 18", "Bài 20"),
    "Bài 23": ("Bài 22",),
    "Bài 24": ("Bài 18",),
    "Bài 25": ("Bài 24",),
    "Bài 26": ("Bài 19", "Bài 21", "Bài 22", "Bài 24"),
    "Bài 27": ("Bài 26",),
    "Bài 28": ("Bài 27",),
    "Bài 29": ("Bài 20", "Bài 26"),
    "Bài 30": ("Bài 29",),
    "Bài 31": ("Bài 23", "Bài 25", "Bài 28", "Bài 30"),
    "Bài 32": ("Bài 31",),
}

# Đồ thị Tiên quyết chỉ báo Năng lực Tin học NLc: CC1 -> CC2 -> CS2, CC4 -> CS1 -> CS3
NLC_PREREQUISITES: dict[str, tuple[str, ...]] = {
    "CC1": (),
    "CC2": ("CC1",),
    "CS2": ("CC2",),
    "CC4": (),
    "CS1": ("CC4",),
    "CS3": ("CS1",),
}

# 4 nhóm chẩn đoán khởi đầu phủ toàn bộ Chủ đề F
DIAGNOSTIC_CLUSTERS: tuple[tuple[str, ...], ...] = (
    ("Bài 16", "Bài 17", "Bài 18"),
    ("Bài 19", "Bài 20", "Bài 21"),
    ("Bài 22", "Bài 23", "Bài 24", "Bài 25"),
    ("Bài 26", "Bài 27", "Bài 28", "Bài 29", "Bài 30", "Bài 31", "Bài 32"),
)


class PrerequisiteDAG:
    """
    Đồ thị Có hướng Không Chu trình (DAG) biểu diễn quan hệ tiên quyết thực sự
    giữa các bài học (`Bài 16..32`) hoặc giữa các chỉ báo năng lực (`CC1..CS3`).
    """

    def __init__(self, prereq_map: Mapping[str, Sequence[str]]) -> None:
        self._prereqs: dict[str, tuple[str, ...]] = {
            str(node): tuple(dict.fromkeys(str(p) for p in parents))
            for node, parents in prereq_map.items()
        }
        self._children: dict[str, list[str]] = {k: [] for k in self._prereqs}
        for node, parents in self._prereqs.items():
            for p in parents:
                if p not in self._prereqs:
                    raise ValueError(f"Đỉnh tiên quyết '{p}' của '{node}' không tồn tại trong DAG.")
                self._children[p].append(node)

        self._topo_order: tuple[str, ...] = self._compute_topological_order()
        self._topo_rank: dict[str, int] = {
            node: idx for idx, node in enumerate(self._topo_order)
        }

    def _compute_topological_order(self) -> tuple[str, ...]:
        in_deg = {node: len(parents) for node, parents in self._prereqs.items()}
        queue = deque(sorted([n for n, d in in_deg.items() if d == 0]))
        order: list[str] = []
        while queue:
            cur = queue.popleft()
            order.append(cur)
            for child in sorted(self._children.get(cur, ())):
                in_deg[child] -= 1
                if in_deg[child] == 0:
                    queue.append(child)
        if len(order) != len(self._prereqs):
            raise ValueError("Phát hiện chu trình trong PrerequisiteDAG!")
        return tuple(order)

    @property
    def topological_order(self) -> tuple[str, ...]:
        return self._topo_order

    def topological_rank(self, node: str) -> int:
        return self._topo_rank.get(str(node), len(self._topo_order))

    def direct_prerequisites(self, node: str) -> tuple[str, ...]:
        return self._prereqs.get(str(node), ())

    def direct_dependents(self, node: str) -> tuple[str, ...]:
        return tuple(self._children.get(str(node), ()))

    def all_ancestors(self, node: str) -> tuple[str, ...]:
        """Duyệt BFS ngược trả về toàn bộ đỉnh tiên quyết trực tiếp & bắc cầu (theo thứ tự topo gốc trước)."""
        start = str(node)
        visited: set[str] = set()
        queue = deque(self.direct_prerequisites(start))
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for parent in self.direct_prerequisites(cur):
                if parent not in visited:
                    queue.append(parent)
        return tuple(sorted(visited, key=self.topological_rank))

    def all_descendants(self, node: str) -> tuple[str, ...]:
        """Duyệt BFS xuôi trả về toàn bộ đỉnh hậu duệ phụ thuộc vào `node`."""
        start = str(node)
        visited: set[str] = set()
        queue = deque(self.direct_dependents(start))
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for child in self.direct_dependents(cur):
                if child not in visited:
                    queue.append(child)
        return tuple(sorted(visited, key=self.topological_rank))

    def find_unmastered_prerequisites(
        self,
        target_node: str,
        snapshots_by_key: Mapping[str, MasterySnapshot],
        *,
        gate_threshold: float = MASTERY_GAP_THRESHOLD,
        include_low_confidence: bool = True,
    ) -> list[str]:
        """
        Duyệt ngược từ `target_node` tìm các đỉnh tiên quyết chưa đạt ngưỡng
        Prerequisite Mastery Gate (`M < gate_threshold`), sắp xếp từ bài gốc nền tảng nhất trước.
        """
        blocking: list[str] = []
        for anc in self.all_ancestors(target_node):
            snap = snapshots_by_key.get(anc)
            if snap is None:
                continue
            if snap.band in ("CRITICAL_GAP", "WEAK"):
                blocking.append(anc)
            elif (
                include_low_confidence
                and snap.band == "LOW_CONFIDENCE"
                and snap.mastery_score < gate_threshold
            ):
                blocking.append(anc)
        return blocking


LESSON_DAG = PrerequisiteDAG(TOPIC_F_DIRECT_PREREQUISITES)
NLC_DAG = PrerequisiteDAG(NLC_PREREQUISITES)


def format_pedagogical_prereq_reason(prereq_lesson: str, dependent_lessons: Sequence[str]) -> str:
    p_title = LESSON_SHORT_TITLES.get(prereq_lesson, prereq_lesson)
    if not dependent_lessons:
        return f"Củng cố lỗ hổng tại {prereq_lesson} ({p_title})."
    dep = dependent_lessons[0]
    d_title = LESSON_SHORT_TITLES.get(dep, dep)
    extra = f" (+{len(dependent_lessons) - 1} bài sau)" if len(dependent_lessons) > 1 else ""
    return f"Cần củng cố {prereq_lesson} ({p_title}) trước khi học {dep} ({d_title}){extra}."


def compute_gap_priority(
    mastery_score: float,
    tier3_recent: bool,
    prereq_boost: float,
) -> float:
    """
    Công thức xếp hạng ưu tiên lỗ hổng kết hợp PrerequisiteDAG:
    `Priority(k) = (0.60 - M(k)) + 0.15 * I(Tier3_recent) + 0.20 * prereq_boost`.
    """
    base_gap = max(0.0, MASTERY_GAP_THRESHOLD - float(mastery_score))
    t3_term = 0.15 if tier3_recent else 0.0
    prereq_term = 0.20 * max(0.0, min(1.5, float(prereq_boost)))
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
    """Bộ lập kế hoạch ôn tập thích ứng `<60%` theo tỷ lệ `60/20/20` và `PrerequisiteDAG`."""

    def __init__(
        self,
        vault: QuestionVault,
        mastery_engine: MasteryEngine,
        storage: TelemetryStorage,
        *,
        lesson_dag: PrerequisiteDAG = LESSON_DAG,
        nlc_dag: PrerequisiteDAG = NLC_DAG,
    ) -> None:
        self.vault = vault
        self.mastery_engine = mastery_engine
        self.storage = storage
        self.lesson_dag = lesson_dag
        self.nlc_dag = nlc_dag

    def _get_recent_missed_blueprints_by_lesson(
        self, student_pseudonym_id: str, limit: int = 30
    ) -> dict[str, list[str]]:
        attempts = self.storage.get_student_attempts(
            student_pseudonym_id,
            limit=limit,
            ascending=False,
            assessment_mode="PRACTICE",
        )
        missed: dict[str, list[str]] = {}
        for rec in attempts:
            if rec.blueprint_id and (
                rec.raw_score < 1.0 - 1e-9 or int(rec.tier_unlocked) >= 2
            ):
                try:
                    lesson = normalize_lesson(rec.bai_hoc)
                except ValueError:
                    lesson = rec.bai_hoc
                bucket = missed.setdefault(lesson, [])
                if rec.blueprint_id not in bucket:
                    bucket.append(rec.blueprint_id)
        return missed

    def rank_weak_lessons(
        self,
        student_pseudonym_id: str,
        lesson_snapshots: Optional[Sequence[MasterySnapshot]] = None,
    ) -> list[dict[str, Any]]:
        """
        Xếp hạng các bài học cần bù lỗ hổng bằng duyệt ngược BFS trên `PrerequisiteDAG`:
        - Nếu một bài hậu duệ đang yếu (`M < 0.60`), toàn bộ các bài tiên quyết trực tiếp/bắc cầu
          đang chưa đạt chuẩn (`M < 0.60`, kể cả `LOW_CONFIDENCE`) được kích hoạt **Prerequisite Mastery Gate**
          và nhận `prereq_boost` tỷ lệ theo số bài hậu duệ bị chặn.
        - Đảm bảo bài gốc tiên quyết (vd `Bài 20` Vòng lặp `for`) luôn được ưu tiên dạy trước
          bài phụ thuộc (`Bài 22` Danh sách).
        """
        snaps = (
            list(lesson_snapshots)
            if lesson_snapshots is not None
            else self.mastery_engine.recompute_student_mastery(
                student_pseudonym_id, persist=True
            )["lesson"]
        )
        snap_by_lesson = {s.axis_key: s for s in snaps}

        # Tập bài yếu trực tiếp
        candidate_lessons: set[str] = {
            s.axis_key for s in snaps if s.band in ("CRITICAL_GAP", "WEAK")
        }
        # Duyệt ngược DAG từ mỗi bài yếu để kéo cả tiên quyết yếu (kể cả LOW_CONFIDENCE < 0.60) vào cổng bù lỗ hổng
        blocked_dependents_map: dict[str, list[str]] = {}
        for weak_lesson in sorted(candidate_lessons, key=self.lesson_dag.topological_rank):
            unmastered_ancs = self.lesson_dag.find_unmastered_prerequisites(
                weak_lesson,
                snap_by_lesson,
                gate_threshold=MASTERY_GAP_THRESHOLD,
                include_low_confidence=True,
            )
            for anc in unmastered_ancs:
                candidate_lessons.add(anc)
                deps = blocked_dependents_map.setdefault(anc, [])
                if weak_lesson not in deps:
                    deps.append(weak_lesson)

        if not candidate_lessons:
            return []

        ranked: list[dict[str, Any]] = []
        for lesson in candidate_lessons:
            snap = snap_by_lesson[lesson]
            blocked_deps = blocked_dependents_map.get(lesson, [])
            # Tiên quyết chặn càng nhiều bài hậu duệ thì prereq_boost càng cao (0.65 cho 1 bài, tối đa 1.5)
            prereq_boost = (
                min(1.5, 0.65 + 0.35 * (len(blocked_deps) - 1))
                if blocked_deps
                else 0.0
            )
            t3_recent = self.mastery_engine.has_recent_tier3(
                student_pseudonym_id, "lesson", lesson
            )
            priority = compute_gap_priority(
                mastery_score=snap.mastery_score,
                tier3_recent=t3_recent,
                prereq_boost=prereq_boost,
            )
            topo_idx = self.lesson_dag.topological_rank(lesson)
            ranked.append(
                {
                    "snapshot": snap,
                    "bai_hoc": lesson,
                    "band": snap.band,
                    "mastery_score": snap.mastery_score,
                    "topo_rank": topo_idx,
                    "blocked_dependents": tuple(blocked_deps),
                    "tier3_recent": t3_recent,
                    "prereq_boost": round(prereq_boost, 4),
                    "priority_score": priority,
                    "pedagogical_reason": format_pedagogical_prereq_reason(
                        lesson, blocked_deps
                    ),
                }
            )

        ranked.sort(
            key=lambda row: (
                -row["priority_score"],
                row["topo_rank"],
                row["mastery_score"],
                row["bai_hoc"],
            )
        )
        return ranked

    def _prioritized_weak_nlc_set(
        self, nlc_snapshots: Sequence[MasterySnapshot]
    ) -> tuple[tuple[str, ...], set[str]]:
        snap_map = {s.axis_key: s for s in nlc_snapshots}
        weak_codes: list[str] = [
            s.axis_key for s in nlc_snapshots if s.band in ("CRITICAL_GAP", "WEAK")
        ]
        prioritized: list[str] = []
        for code in sorted(weak_codes, key=self.nlc_dag.topological_rank):
            for anc in self.nlc_dag.find_unmastered_prerequisites(
                code, snap_map, gate_threshold=MASTERY_GAP_THRESHOLD
            ):
                if anc not in prioritized:
                    prioritized.append(anc)
            if code not in prioritized:
                prioritized.append(code)
        return tuple(prioritized), set(prioritized)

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
        pref_diffs = zpd_difficulty_order(band)
        all_excl_uids = excluded_uids | picked_uids
        all_excl_ids = excluded_item_ids | picked_item_ids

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
        phủ tối đa cả 6 chỉ báo `NLc` (`CC1–CS3`) và 4 nhóm bài theo thứ tự topo của `PrerequisiteDAG`.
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
                topo = self.lesson_dag.topological_rank(item.bai_hoc)
                return (
                    -(new_cluster * 3 + new_nlc * 2),
                    -new_type,
                    -new_lesson,
                    topo,
                    item.content_uid,
                )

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
                        f"Chẩn đoán khởi đầu {best.bai_hoc} ({LESSON_SHORT_TITLES.get(best.bai_hoc, '')}; "
                        f"NLc: {', '.join(best.chi_bao_NLc) or 'N/A'})."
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
        Xây dựng bộ luyện tập cá nhân hóa `60/20/20` dẫn hướng bởi `PrerequisiteDAG` & ZPD.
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
        weak_nlc_codes, weak_nlc_set = self._prioritized_weak_nlc_set(nlc_snaps)

        # Với DIAGNOSTIC: ưu tiên kiểm tra các bài tiên quyết chưa được đánh giá của các bài đang yếu!
        unassessed_prereqs_of_weak: set[str] = set()
        for w_lesson in weak_lesson_names:
            for anc in self.lesson_dag.all_ancestors(w_lesson):
                unassessed_prereqs_of_weak.add(anc)

        diag_snaps = [
            s
            for s in lesson_snaps
            if s.band in ("UNASSESSED", "LOW_CONFIDENCE")
            and s.axis_key not in weak_lesson_names
        ]
        diag_snaps.sort(
            key=lambda s: (
                0 if s.axis_key in unassessed_prereqs_of_weak else 1,
                0
                if (
                    s.band == "LOW_CONFIDENCE"
                    and s.mastery_score < MASTERY_GAP_THRESHOLD
                )
                else (1 if s.band == "LOW_CONFIDENCE" else 2),
                self.lesson_dag.topological_rank(s.axis_key),
                s.axis_key,
            )
        )
        diag_nlc_set = {
            s.axis_key
            for s in nlc_snaps
            if s.band in ("UNASSESSED", "LOW_CONFIDENCE")
        }

        cons_snaps = [
            s for s in lesson_snaps if s.band in ("DEVELOPING", "MASTERED")
        ]
        cons_snaps.sort(key=lambda s: (s.updated_at or "", s.mastery_score, s.axis_key))

        gap_quota = round(target * 0.60)
        diag_quota = round(target * 0.20)
        cons_quota = max(0, target - gap_quota - diag_quota)

        picked: list[RecommendationItem] = []
        picked_uids: set[str] = set()
        picked_item_ids: set[str] = set()

        # 1. 60% GAP_REMEDIATION (dẫn hướng bởi PrerequisiteDAG)
        gap_picked = 0
        if ranked_weak:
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
                    item, is_iso = self._select_for_lesson(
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
                    if item is None:
                        continue
                    picked_uids.add(item.content_uid)
                    picked_item_ids.add(item.item_id)
                    iso_tag = " [Biến thể đẳng cấu]" if is_iso else ""
                    picked.append(
                        RecommendationItem(
                            public_item=item,
                            slot_type="GAP_REMEDIATION",
                            target_axis=lesson,
                            priority_score=row["priority_score"],
                            reason=(
                                f"{row['pedagogical_reason']} "
                                f"(M={row['mastery_score']:.0%}, ZPD={item.muc_do}){iso_tag}"
                            ),
                            is_isomorphic_variant=is_iso,
                        )
                    )
                    gap_picked += 1
                    added_in_round = True
                if not added_in_round:
                    break

        # 2. 20% DIAGNOSTIC
        diag_target_total = diag_quota + max(0, gap_quota - gap_picked)
        diag_picked = 0
        if diag_snaps and diag_target_total > 0:
            for _round in range(diag_target_total + 1):
                if diag_picked >= diag_target_total:
                    break
                added_in_round = False
                for snap in diag_snaps:
                    if diag_picked >= diag_target_total:
                        break
                    item, _ = self._select_for_lesson(
                        bai_hoc=snap.axis_key,
                        band=snap.band,
                        preferred_nlc=diag_nlc_set or weak_nlc_set,
                        missed_blueprints=(),
                        picked_uids=picked_uids,
                        picked_item_ids=picked_item_ids,
                        excluded_uids=recent_uids,
                        excluded_item_ids=recent_item_ids,
                        prefer_isomorphic=False,
                    )
                    if item is None:
                        continue
                    picked_uids.add(item.content_uid)
                    picked_item_ids.add(item.item_id)
                    prereq_note = (
                        " (kiểm tra nền tảng tiên quyết)"
                        if snap.axis_key in unassessed_prereqs_of_weak
                        else ""
                    )
                    picked.append(
                        RecommendationItem(
                            public_item=item,
                            slot_type="DIAGNOSTIC",
                            target_axis=snap.axis_key,
                            priority_score=0.5,
                            reason=f"Thăm dò chẩn đoán {snap.axis_key}{prereq_note} ({snap.band}).",
                        )
                    )
                    diag_picked += 1
                    added_in_round = True
                if not added_in_round:
                    break

        # 3. 20% CONSOLIDATION (ôn giãn cách bài lâu chưa ôn nhất)
        cons_target_total = target - len(picked)
        cons_picked = 0
        if cons_snaps and cons_target_total > 0:
            for _round in range(cons_target_total + 1):
                if cons_picked >= cons_target_total:
                    break
                added_in_round = False
                for snap in cons_snaps:
                    if cons_picked >= cons_target_total:
                        break
                    item, _ = self._select_for_lesson(
                        bai_hoc=snap.axis_key,
                        band=snap.band,
                        preferred_nlc=weak_nlc_set,
                        missed_blueprints=(),
                        picked_uids=picked_uids,
                        picked_item_ids=picked_item_ids,
                        excluded_uids=recent_uids,
                        excluded_item_ids=recent_item_ids,
                        prefer_isomorphic=False,
                    )
                    if item is None:
                        continue
                    picked_uids.add(item.content_uid)
                    picked_item_ids.add(item.item_id)
                    picked.append(
                        RecommendationItem(
                            public_item=item,
                            slot_type="CONSOLIDATION",
                            target_axis=snap.axis_key,
                            priority_score=round(1.0 - snap.mastery_score, 4),
                            reason=(
                                f"Ôn củng cố giãn cách {snap.axis_key} "
                                f"(M={snap.mastery_score:.0%}, {snap.band})."
                            ),
                        )
                    )
                    cons_picked += 1
                    added_in_round = True
                if not added_in_round:
                    break

        # Lấp đầy phần dư nếu một nhóm cạn kho mà các nhóm khác vẫn còn câu không trùng recent_item_ids
        if len(picked) < target:
            fallback_pool = self.vault.get_public_items(
                exclude_uids=recent_uids | picked_uids,
                exclude_item_ids=recent_item_ids | picked_item_ids,
            )
            if not fallback_pool:
                fallback_pool = self.vault.get_public_items(
                    exclude_uids=picked_uids,
                    exclude_item_ids=recent_item_ids | picked_item_ids,
                )
            for fb_item in fallback_pool:
                if len(picked) >= target:
                    break
                if (
                    fb_item.content_uid in picked_uids
                    or fb_item.item_id in picked_item_ids
                    or fb_item.item_id in recent_item_ids
                ):
                    continue
                picked_uids.add(fb_item.content_uid)
                picked_item_ids.add(fb_item.item_id)
                slot = (
                    "GAP_REMEDIATION"
                    if fb_item.bai_hoc in weak_lesson_names
                    else (
                        "CONSOLIDATION"
                        if any(s.axis_key == fb_item.bai_hoc for s in cons_snaps)
                        else "DIAGNOSTIC"
                    )
                )
                picked.append(
                    RecommendationItem(
                        public_item=fb_item,
                        slot_type=slot,
                        target_axis=fb_item.bai_hoc,
                        priority_score=0.3,
                        reason=f"Bổ sung hoàn chỉnh bộ bài theo lộ trình {fb_item.bai_hoc}.",
                    )
                )

        n = len(picked)
        actual_gap = sum(1 for x in picked if x.slot_type == "GAP_REMEDIATION")
        actual_diag = sum(1 for x in picked if x.slot_type == "DIAGNOSTIC")
        actual_cons = sum(1 for x in picked if x.slot_type == "CONSOLIDATION")

        return RecommendationPlan(
            student_pseudonym_id=student_pseudonym_id,
            items=tuple(picked),
            weak_lessons=weak_lesson_names,
            weak_nlc=weak_nlc_codes,
            gap_ratio=round(actual_gap / n, 4) if n else 0.0,
            diagnostic_ratio=round(actual_diag / n, 4) if n else 0.0,
            consolidation_ratio=round(actual_cons / n, 4) if n else 0.0,
        )


__all__ = [
    "AdaptiveRecommender",
    "DIAGNOSTIC_CLUSTERS",
    "LESSON_DAG",
    "LESSON_SHORT_TITLES",
    "NLC_DAG",
    "NLC_PREREQUISITES",
    "PrerequisiteDAG",
    "TOPIC_F_DIRECT_PREREQUISITES",
    "compute_gap_priority",
    "format_pedagogical_prereq_reason",
    "zpd_difficulty_order",
]
