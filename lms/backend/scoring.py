"""Bộ chấm điểm chuẩn 2025-2026 cho 4 dạng câu hỏi (MCQ, bậc thang TRUE_FALSE, SHORT_ANSWER, ESSAY_CODE)."""

from __future__ import annotations

import json
import re
from typing import Any

from backend.code_grader import grade_code_submission
from backend.models import Attempt, AttemptAnswer, Question

TF_LADDER_2025 = {0: 0.0, 1: 0.1, 2: 0.25, 3: 0.5, 4: 1.0}


def score_true_false_2025(
    student_map: dict[str, Any],
    correct_map: dict[str, Any],
    max_points: float = 1.0,
) -> tuple[float, int, bool]:
    """Chấm bậc thang 2025-2026: 1 ý=0.1x, 2 ý=0.25x, 3 ý=0.5x, 4 ý=1.0x điểm tối đa."""
    matched = 0
    for k in ("a", "b", "c", "d"):
        s_val = _norm_tf_label(student_map.get(k))
        c_val = _norm_tf_label(correct_map.get(k))
        if s_val and c_val and s_val == c_val:
            matched += 1
    ratio = TF_LADDER_2025.get(matched, 0.0)
    return round(float(max_points) * ratio, 4), matched, (matched == 4)


def _norm_tf_label(val: Any) -> str:
    s = str(val or "").strip().lower()
    if s in ("đúng", "dung", "true", "đ", "d", "1"):
        return "Đúng"
    if s in ("sai", "false", "s", "0"):
        return "Sai"
    return ""


def normalize_short_answer(val: Any) -> str:
    """Chuẩn hóa khoảng trắng, chữ hoa/thường, dấu phẩy thập phân và số .0."""
    s = str(val or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        s = s[1:-1].strip()
    s = re.sub(r"\s+", " ", s).lower()
    # Đổi phẩy thập phân kiểu Việt (vd 7,5 -> 7.5) nếu toàn chuỗi là số
    if re.fullmatch(r"-?\d+,\d+", s):
        s = s.replace(",", ".")
    if re.fullmatch(r"-?\d+\.0+", s):
        s = s.split(".", 1)[0]
    return s


def score_mcq(
    student_ans: str,
    correct_ans: str,
    option_map: dict[str, str] | None,
    max_points: float,
) -> tuple[float, bool]:
    """Chấm MCQ (hỗ trợ đảo phương án: option_map ánh xạ nhãn hiển thị -> nhãn gốc)."""
    picked = str(student_ans or "").strip().upper()
    if option_map and picked in option_map:
        picked = str(option_map[picked]).strip().upper()
    is_ok = bool(picked and picked == str(correct_ans or "").strip().upper())
    return (round(float(max_points), 4) if is_ok else 0.0), is_ok


def score_short_answer(student_ans: str, correct_ans: str, max_points: float) -> tuple[float, bool]:
    s_norm = normalize_short_answer(student_ans)
    c_norm = normalize_short_answer(correct_ans)
    is_ok = bool(s_norm and c_norm and s_norm == c_norm)
    return (round(float(max_points), 4) if is_ok else 0.0), is_ok


def grade_attempt_answers(db, attempt: Attempt) -> float:
    """Chấm toàn bộ câu trả lời của 1 lượt làm bài và cập nhật `attempt.total_score`."""
    exam = attempt.assignment.exam
    q_by_id: dict[int, Question] = {q.id: q for q in exam.questions}
    opt_maps: dict[str, dict[str, str]] = json.loads(attempt.option_maps_json or "{}")
    ans_by_qid: dict[int, AttemptAnswer] = {a.question_id: a for a in attempt.answers}

    total = 0.0
    for qid, q in q_by_id.items():
        ans_row = ans_by_qid.get(qid)
        if ans_row is None:
            ans_row = AttemptAnswer(attempt_id=attempt.id, question_id=qid, answer_json="{}")
            db.add(ans_row)
            ans_by_qid[qid] = ans_row

        user_ans = json.loads(ans_row.answer_json or "{}")
        corr = json.loads(q.correct_answer_json or "{}")

        if q.q_type == "MCQ":
            sc, ok = score_mcq(
                user_ans.get("answer", ""),
                corr.get("answer", ""),
                opt_maps.get(str(qid)),
                q.points,
            )
            ans_row.auto_score = sc
            ans_row.is_correct = ok
        elif q.q_type == "TRUE_FALSE":
            sc, matched, ok = score_true_false_2025(user_ans, corr, q.points)
            ans_row.auto_score = sc
            ans_row.is_correct = ok
            ans_row.test_report_json = json.dumps({"matched_subitems": matched, "total_subitems": 4})
        elif q.q_type == "SHORT_ANSWER":
            sc, ok = score_short_answer(user_ans.get("answer", ""), corr.get("answer", ""), q.points)
            ans_row.auto_score = sc
            ans_row.is_correct = ok
        else:  # ESSAY_CODE
            code_str = str(user_ans.get("code") or "")
            tcs = json.loads(q.test_cases_json or "[]")
            if code_str.strip():
                rep = grade_code_submission(code_str, tcs, max_points=q.points, include_hidden=True)
                ans_row.auto_score = rep["score"]
                ans_row.is_correct = bool(rep["ok"])
                ans_row.code_output = rep.get("stdout") or rep.get("stderr") or ""
                ans_row.test_report_json = json.dumps(rep, ensure_ascii=False)
            else:
                if isinstance(tcs, dict):
                    tc_total = len(tcs.get("visible_tests") or []) + len(tcs.get("hidden_tests") or [])
                elif isinstance(tcs, list):
                    tc_total = len(tcs)
                else:
                    tc_total = 0
                ans_row.auto_score = 0.0
                ans_row.is_correct = False
                ans_row.code_output = ""
                ans_row.test_report_json = json.dumps({"ok": False, "passed": 0, "total": tc_total, "status": "EMPTY"})

        effective = ans_row.manual_score if ans_row.manual_score is not None else (ans_row.auto_score or 0.0)
        total += float(effective)

    attempt.total_score = round(total, 2)
    return attempt.total_score
