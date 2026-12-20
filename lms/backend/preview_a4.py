"""Dựng bản xem trước Đề thi & Đáp án khổ A4 đen trắng chuẩn 2025–2026 (khớp 100% form Word .docx)."""

from __future__ import annotations

import html
import re
from typing import Any


def _is_python_line(line: str, prev_was_code: bool = False) -> bool:
    """Nhận diện dòng mã Python để định dạng khối Consolas đúng vị trí trong câu hỏi."""
    raw = str(line or "")
    s = raw.strip()
    if not s:
        return False
    if re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", s, flags=re.IGNORECASE):
        # Cho phép dòng comment hoặc chuỗi in có tiếng Việt nếu bắt đầu bằng # hoặc đang thụt lề / print(
        if not (s.startswith("#") or (prev_was_code and (raw.startswith("    ") or s.startswith(("print(", "return ", "if ", "elif ", "else:"))))):
            return False
    if prev_was_code and (raw.startswith("    ") or raw.startswith("\t")):
        return True
    if s.startswith(("def ", "for ", "while ", "if ", "elif ", "else:", "try:", "except ", "except:", "global ", "print(", "return ", "return", "import ", "from ", "#")):
        return True
    if re.match(
        r"^[A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]+\])*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*(?:\s*\[[^\]]+\])*)*\s*(?:=|\+=|-=|\*=|/=|//=|%=)",
        s,
    ):
        return True
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*\([^\n]*\)\s*$", s):
        return True
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*\(", s):
        return True
    return False


def _format_mixed_html(text: str, prefix_bold: str = "") -> str:
    """Chuyển văn bản hỗn hợp (tiếng Việt + mã Python) thành HTML đen trắng chuẩn in ấn A4."""
    cleaned = str(text or "").replace("\r\n", "\n").strip()
    if "\\n" in cleaned and "\n" not in cleaned:
        cleaned = cleaned.replace("\\n", "\n")

    lines = cleaned.split("\n")
    parts: list[str] = []
    code_buf: list[str] = []
    prefix_used = False
    prev_was_code = False
    in_fence = False

    def _flush_code() -> None:
        if code_buf:
            code_escaped = "\n".join(html.escape(c.replace("\t", "    ").rstrip()) for c in code_buf)
            parts.append(f'<pre class="py-code">{code_escaped}</pre>')
            code_buf.clear()

    for raw_line in lines:
        stripped_line = raw_line.strip()
        if re.match(r"^```(?:python|py)?\s*$", stripped_line, flags=re.IGNORECASE):
            if in_fence:
                _flush_code()
                in_fence = False
                prev_was_code = False
            else:
                if prefix_bold and not prefix_used:
                    parts.append(f'<p class="q-line"><b>{html.escape(prefix_bold.strip())}</b></p>')
                    prefix_used = True
                in_fence = True
                prev_was_code = True
            continue
        if not stripped_line:
            if in_fence and code_buf:
                code_buf.append("")
            continue
        if in_fence or _is_python_line(raw_line, prev_was_code=prev_was_code):
            if prefix_bold and not prefix_used:
                parts.append(f'<p class="q-line"><b>{html.escape(prefix_bold.strip())}</b></p>')
                prefix_used = True
            code_buf.append(raw_line)
            prev_was_code = True
        else:
            _flush_code()
            prefix_html = ""
            if prefix_bold and not prefix_used:
                prefix_html = f"<b>{html.escape(prefix_bold)}</b>"
                prefix_used = True
            parts.append(f'<p class="q-line">{prefix_html}{html.escape(stripped_line)}</p>')
            prev_was_code = False

    _flush_code()
    if prefix_bold and not prefix_used:
        parts.append(f'<p class="q-line"><b>{html.escape(prefix_bold.strip())}</b></p>')
    return "\n".join(parts)


def build_exam_html_preview(
    exam_pkg: dict[str, Any],
    ten_truong: str = "TRƯỜNG THPT (CHƯƠNG TRÌNH GDPT 2018)",
    ten_ky_thi: str | None = None,
    thoi_gian: str | None = None,
    include_answers: bool = True,
) -> str:
    """Dựng bản xem trước Đề thi & Đáp án khổ A4 đen trắng chuẩn form Word .docx gốc."""
    items = exam_pkg.get("items", [])
    tong_diem = exam_pkg.get("tong_diem", 0.0)
    bang_diem = exam_pkg.get("bang_diem_chi_tiet", {})
    ky_thi = ten_ky_thi or str(exam_pkg.get("meta_ten_ky_thi") or "ĐỀ KIỂM TRA CHỦ ĐỀ F")
    tg_str = thoi_gian or str(exam_pkg.get("meta_thoi_gian") or "45 phút (không kể thời gian phát đề)")

    mcq_items = [x for x in items if x.get("loai_cau_hoi") == "MCQ"]
    tf_items = [x for x in items if x.get("loai_cau_hoi") == "TRUE_FALSE"]
    sa_items = [x for x in items if x.get("loai_cau_hoi") == "SHORT_ANSWER"]
    ec_items = [x for x in items if x.get("loai_cau_hoi") == "ESSAY_CODE"]

    body: list[str] = []

    body.append(
        f"""
        <table class="hdr-tbl">
          <tr>
            <td style="width:45%; text-align:center; vertical-align:top;">
              <div>SỞ GIÁO DỤC VÀ ĐÀO TẠO</div>
              <div><b>{html.escape(ten_truong)}</b></div>
              <div class="sub-rule">——————</div>
            </td>
            <td style="width:55%; text-align:center; vertical-align:top;">
              <div><b>{html.escape(ky_thi)}</b></div>
              <div><i>Năm học 2025 – 2026 | Thời gian: {html.escape(tg_str)}</i></div>
              <div class="sub-rule">——————————</div>
            </td>
          </tr>
        </table>
        <p class="student-info">
          Họ và tên học sinh: ........................................................................ &nbsp;&nbsp; Lớp: 10........
        </p>
        """
    )

    default_pts = {"MCQ": 0.25, "TRUE_FALSE": 1.0, "SHORT_ANSWER": 0.5, "ESSAY_CODE": 1.0}
    p_mcq = float(bang_diem.get("MCQ", {}).get("diem_moi_cau", default_pts["MCQ"]))
    p_tf = float(bang_diem.get("TRUE_FALSE", {}).get("diem_moi_cau", default_pts["TRUE_FALSE"]))
    p_sa = float(bang_diem.get("SHORT_ANSWER", {}).get("diem_moi_cau", default_pts["SHORT_ANSWER"]))
    p_ec = float(bang_diem.get("ESSAY_CODE", {}).get("diem_moi_cau", default_pts["ESSAY_CODE"]))
    tf_scale = round(p_tf / 1.0, 4)

    if mcq_items:
        body.append(
            f'<div class="sec-title">PHẦN I. Câu trắc nghiệm nhiều phương án lựa chọn '
            f'({len(mcq_items)} câu – {p_mcq:g} điểm/câu). Thí sinh chỉ chọn một phương án đúng nhất.</div>'
        )
        for idx, item in enumerate(mcq_items, 1):
            q = item.get("question_json", {})
            body.append(_format_mixed_html(q.get("cau_hoi", ""), prefix_bold=f"Câu {idx}. "))
            for opt in ("A", "B", "C", "D"):
                opt_clean = str(q.get(opt, "")).replace("```python", "").replace("```", "").replace("\r\n", "\n").strip()
                if "\\n" in opt_clean and "\n" not in opt_clean:
                    opt_clean = opt_clean.replace("\\n", "\n")
                if "\n" in opt_clean:
                    body.append(f'<div class="opt-line"><b>{opt}.</b></div>')
                    body.append(f'<pre class="py-code opt-code">{html.escape(opt_clean)}</pre>')
                else:
                    body.append(f'<div class="opt-line"><b>{opt}.</b> {html.escape(opt_clean)}</div>')

    if tf_items:
        body.append(
            f'<div class="sec-title">PHẦN II. Câu trắc nghiệm Đúng/Sai ({len(tf_items)} câu – tối đa {p_tf:g} điểm/câu; '
            f'chấm bậc thang: đúng 1 ý {0.1 * tf_scale:g}đ, 2 ý {0.25 * tf_scale:g}đ, 3 ý {0.5 * tf_scale:g}đ, 4 ý {1.0 * tf_scale:g}đ).</div>'
        )
        for idx, item in enumerate(tf_items, 1):
            q = item.get("question_json", {})
            nhanh = str(item.get("phan_nhanh") or "").strip()
            nhanh_prefix = ""
            if nhanh == "PHAN_CHUNG":
                nhanh_prefix = "[Phần chung] "
            elif nhanh == "DINH_HUONG_CS_ICT":
                nhanh_prefix = "[Phần định hướng CS/ICT] "
            body.append(_format_mixed_html(q.get("cau_hoi_chung", ""), prefix_bold=f"Câu {idx}. {nhanh_prefix}"))
            for letter in ("a", "b", "c", "d"):
                obj = q.get(letter) or {}
                md = obj.get("menh_de", "") if isinstance(obj, dict) else str(obj)
                body.append(f'<div class="opt-line"><b>{letter})</b> {html.escape(str(md))}</div>')

    if sa_items:
        body.append(
            f'<div class="sec-title">PHẦN III. Câu trắc nghiệm Trả lời ngắn ({len(sa_items)} câu – {p_sa:g} điểm/câu).</div>'
        )
        for idx, item in enumerate(sa_items, 1):
            q = item.get("question_json", {})
            body.append(_format_mixed_html(q.get("cau_hoi", ""), prefix_bold=f"Câu {idx}. "))
            body.append('<p class="q-line"><i>Đáp án: ........................................</i></p>')

    if ec_items:
        body.append(
            f'<div class="sec-title">PHẦN IV. Tự luận lập trình Python ({len(ec_items)} câu – {p_ec:g} điểm/câu).</div>'
        )
        for idx, item in enumerate(ec_items, 1):
            q = item.get("question_json", {})
            combined = "\n".join(
                p for p in (str(q.get("tinh_huong", "")).strip(), str(q.get("yeu_cau_hoc_sinh", "")).strip()) if p
            )
            body.append(_format_mixed_html(combined, prefix_bold=f"Câu {idx}. "))

    body.append('<div class="end-mark">--- HẾT ---</div>')

    if include_answers:
        body.append('<hr class="page-sep" />')
        body.append('<div class="ans-title">HƯỚNG DẪN CHẤM, BIỂU ĐIỂM CHI TIẾT &amp; BẰNG CHỨNG SGK</div>')
        body.append(
            f'<div class="ans-sub">Phạm vi: Chủ đề F Tin học 10 (SGK Kết nối tri thức) | '
            f'Tổng số câu: {len(items)} | Tổng điểm chuẩn 2025–2026: {tong_diem} điểm</div>'
        )

        if bang_diem:
            rows_html = []
            for loai_k, info in bang_diem.items():
                nlc_part = sorted({
                    str(c).strip()
                    for it in items
                    if it.get("loai_cau_hoi") == loai_k
                    for c in (it.get("chi_bao_NLc") or [])
                    if str(c).strip()
                })
                rows_html.append(
                    f"<tr><td>{html.escape(str(loai_k))}</td>"
                    f"<td style='text-align:center'>{info['so_cau']}</td>"
                    f"<td style='text-align:center'>{info['diem_moi_cau']}đ</td>"
                    f"<td style='text-align:center'>{info['tong_diem_phan']}đ</td>"
                    f"<td style='text-align:center'>{html.escape(', '.join(nlc_part) or 'CC4')}</td></tr>"
                )
            body.append(
                '<table class="score-tbl">'
                '<tr><th>Dạng câu hỏi</th><th>Số câu</th><th>Điểm / câu</th><th>Tổng điểm phần</th><th>Chỉ báo năng lực (NLc)</th></tr>'
                + "".join(rows_html)
                + "</table>"
            )

        if mcq_items:
            body.append(f'<div class="sec-title">I. ĐÁP ÁN PHẦN I – TRẮC NGHIỆM NHIỀU LỰA CHỌN ({p_mcq:g}đ/câu)</div>')
            for idx, item in enumerate(mcq_items, 1):
                q = item.get("question_json", {})
                ans = str(q.get("dap_an", "A")).strip().upper()
                body.append(
                    f'<p class="q-line"><b>Câu {idx} ({html.escape(str(item.get("bai_hoc", "")))} – '
                    f'{html.escape(str(item.get("muc_do", "")))}): Đáp án {html.escape(ans)} ({p_mcq:g}đ).</b> '
                    f'Giải thích: {html.escape(str(q.get("giai_thich", "")))}</p>'
                )

        if tf_items:
            body.append(
                f'<div class="sec-title">II. ĐÁP ÁN PHẦN II – TRẮC NGHIỆM ĐÚNG/SAI '
                f'(Bậc thang {0.1 * tf_scale:g}–{0.25 * tf_scale:g}–{0.5 * tf_scale:g}–{1.0 * tf_scale:g}đ)</div>'
            )
            for idx, item in enumerate(tf_items, 1):
                q = item.get("question_json", {})
                body.append(
                    f'<p class="q-line"><b>Câu {idx} ({html.escape(str(item.get("bai_hoc", "")))} – '
                    f'{html.escape(str(item.get("muc_do", "")))}):</b></p>'
                )
                for letter in ("a", "b", "c", "d"):
                    obj = q.get(letter) or {}
                    da = obj.get("dap_an", "") if isinstance(obj, dict) else ""
                    gt = obj.get("giai_thich", "") if isinstance(obj, dict) else ""
                    body.append(f'<div class="opt-line"><b>{letter}) {html.escape(str(da))}:</b> {html.escape(str(gt))}</div>')

        if sa_items:
            body.append(f'<div class="sec-title">III. ĐÁP ÁN PHẦN III – TRẮC NGHIỆM TRẢ LỜI NGẮN ({p_sa:g}đ/câu)</div>')
            for idx, item in enumerate(sa_items, 1):
                q = item.get("question_json", {})
                body.append(
                    f'<p class="q-line"><b>Câu {idx} ({html.escape(str(item.get("bai_hoc", "")))} – '
                    f'{html.escape(str(item.get("muc_do", "")))}): Đáp án = {html.escape(str(q.get("dap_an_ngan", "")))} ({p_sa:g}đ).</b> '
                    f'Giải thích: {html.escape(str(q.get("giai_thich", "")))}</p>'
                )

        if ec_items:
            body.append(f'<div class="sec-title">IV. ĐÁP ÁN &amp; RUBRIC PHẦN IV – TỰ LUẬN LẬP TRÌNH PYTHON ({p_ec:g}đ/câu)</div>')
            for idx, item in enumerate(ec_items, 1):
                q = item.get("question_json", {})
                body.append(
                    f'<p class="q-line"><b>Câu {idx} ({html.escape(str(item.get("bai_hoc", "")))} – '
                    f'{html.escape(str(item.get("muc_do", "")))}) – Mã Python mẫu:</b></p>'
                )
                raw_mau = q.get("dap_an_mau", "")
                if isinstance(raw_mau, list):
                    raw_mau = "\n".join(str(x) for x in raw_mau)
                code_mau = str(raw_mau).replace("```python", "").replace("```", "").strip()
                if code_mau:
                    body.append(f'<pre class="py-code">{html.escape(code_mau)}</pre>')
                for tc in q.get("tieu_chi_cham_diem", []):
                    body.append(f'<div class="opt-line">- {html.escape(str(tc))}</div>')

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8" />
<style>
  body {{
    margin: 0;
    padding: 14px;
    background: #f0f0f0;
    font-family: "Times New Roman", Times, serif;
    color: #000000;
    overflow-x: hidden;
  }}
  .a4-paper {{
    max-width: 794px;
    margin: 0 auto;
    padding: 36px 46px;
    background: #FFFFFF;
    color: #000000;
    border: 1px solid #888888;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12);
    font-size: 12pt;
    line-height: 1.45;
    box-sizing: border-box;
    overflow-x: hidden;
  }}
  .hdr-tbl {{
    width: 100%;
    border-collapse: collapse;
    margin-bottom: 10px;
    font-size: 11pt;
  }}
  .sub-rule {{
    font-size: 10pt;
    letter-spacing: 1px;
  }}
  .student-info {{
    margin: 8px 0 14px 0;
    font-size: 11.5pt;
  }}
  .sec-title {{
    font-weight: bold;
    margin: 14px 0 6px 0;
    font-size: 12pt;
  }}
  .q-line {{
    margin: 4px 0;
    overflow-wrap: break-word;
  }}
  .opt-line {{
    margin: 2px 0 2px 24px;
    font-size: 11.5pt;
    overflow-wrap: break-word;
  }}
  .py-code {{
    font-family: "Consolas", "Courier New", monospace;
    font-size: 10.5pt;
    line-height: 1.35;
    margin: 4px 0 6px 0;
    padding: 2px 0 2px 18px;
    background: #FFFFFF;
    color: #000000;
    border: none;
    white-space: pre-wrap;
    overflow-wrap: break-word;
    overflow-x: hidden;
  }}
  .opt-code {{
    padding-left: 36px;
  }}
  .end-mark {{
    text-align: center;
    font-weight: bold;
    margin: 18px 0 6px 0;
  }}
  .page-sep {{
    border: none;
    border-top: 2px dashed #000000;
    margin: 22px 0 18px 0;
  }}
  .ans-title {{
    text-align: center;
    font-weight: bold;
    font-size: 13pt;
    margin-bottom: 4px;
  }}
  .ans-sub {{
    text-align: center;
    font-style: italic;
    font-size: 11pt;
    margin-bottom: 12px;
  }}
  .score-tbl {{
    width: 100%;
    border-collapse: collapse;
    margin: 8px 0 14px 0;
    font-size: 11pt;
  }}
  .score-tbl th, .score-tbl td {{
    border: 1px solid #000000;
    padding: 5px 8px;
    color: #000000;
    background: #FFFFFF;
  }}
  @media print {{
    body {{
      background: #FFFFFF !important;
      padding: 0 !important;
    }}
    .a4-paper {{
      max-width: none !important;
      border: none !important;
      box-shadow: none !important;
      padding: 0 !important;
    }}
    .page-sep {{
      border: none !important;
      page-break-before: always;
      break-before: page;
    }}
  }}
</style>
</head>
<body>
  <div class="a4-paper">
    {"".join(body)}
  </div>
</body>
</html>"""
