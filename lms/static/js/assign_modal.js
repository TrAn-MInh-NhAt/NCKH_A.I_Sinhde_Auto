// Modal dùng chung: Đưa đề vừa tạo/chọn lên ngay cho học sinh vào làm bài
import { apiFetch, esc, showToast } from "./api.js";
import { copyTextSafely, getActiveTunnelUrl } from "./shell.js";

function toLocalInput(d) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function ensureModal() {
  let backdrop = document.getElementById("quick-assign-modal");
  if (backdrop) return backdrop;

  backdrop = document.createElement("div");
  backdrop.id = "quick-assign-modal";
  backdrop.className = "modal-backdrop";
  backdrop.innerHTML = `
    <div class="modal-box">
      <div class="card-header">
        <div>
          <h3 class="card-title">Đưa đề lên cho học sinh vào làm ngay</h3>
          <div id="qam-exam-sub" class="muted" style="font-size:12.5px; margin-top:2px;"></div>
        </div>
        <button id="qam-close" class="btn btn-sm" type="button">Đóng</button>
      </div>

      <form id="qam-form">
        <div class="form-row">
          <div class="form-group">
            <label class="form-label" for="qam-class">Lớp nhận bài kiểm tra</label>
            <select id="qam-class" class="form-select" required></select>
          </div>
          <div class="form-group">
            <label class="form-label" for="qam-duration">Thời gian làm bài (phút)</label>
            <input id="qam-duration" class="form-control mono" type="number" min="5" max="180" required />
          </div>
        </div>

        <div class="form-group">
          <label class="form-label" for="qam-title">Tên bài kiểm tra (hiển thị với học sinh)</label>
          <input id="qam-title" class="form-control" required />
        </div>

        <div class="form-row">
          <div class="form-group">
            <label class="form-label" for="qam-open">Mở đề từ lúc</label>
            <input id="qam-open" class="form-control mono" type="datetime-local" required />
          </div>
          <div class="form-group">
            <label class="form-label" for="qam-close-at">Hạn đóng bài</label>
            <input id="qam-close-at" class="form-control mono" type="datetime-local" required />
            <div class="inline-actions" style="margin-top:5px;">
              <button class="btn btn-sm" type="button" data-dur-hours="2">+2 giờ</button>
              <button class="btn btn-sm" type="button" data-dur-hours="24">+1 ngày</button>
              <button class="btn btn-sm" type="button" data-dur-hours="168">+7 ngày</button>
            </div>
          </div>
        </div>

        <div class="form-row">
          <div class="form-group">
            <label class="form-label" for="qam-attempts">Số lượt làm tối đa</label>
            <input id="qam-attempts" class="form-control mono" type="number" min="1" max="10" value="1" required />
          </div>
          <div class="form-group">
            <label class="form-label" for="qam-result-mode">Chế độ xem đáp án sau nộp</label>
            <select id="qam-result-mode" class="form-select">
              <option value="IMMEDIATE">Xem điểm &amp; giải thích ngay sau khi nộp</option>
              <option value="AFTER_CLOSE">Chỉ hiện đáp án sau khi hết hạn đóng đề</option>
              <option value="SCORE_ONLY">Chỉ xem điểm số</option>
            </select>
          </div>
        </div>

        <div class="form-row" style="align-items:center; margin-bottom:10px;">
          <div class="inline-actions">
            <label style="display:flex; gap:6px; align-items:center; font-size:13px;">
              <input id="qam-shuf-q" type="checkbox" checked /> Xáo trộn câu hỏi
            </label>
            <label style="display:flex; gap:6px; align-items:center; font-size:13px;">
              <input id="qam-shuf-o" type="checkbox" checked /> Xáo trộn đáp án A–D
            </label>
          </div>
          <div class="form-group" style="margin-bottom:0;">
            <input id="qam-code" class="form-control mono" placeholder="Mã phòng thi (để trống = vào thẳng)" />
          </div>
        </div>

        <div id="qam-error" class="alert alert-error" style="display:none;"></div>
        <div class="inline-actions" style="justify-content:flex-end; margin-top:12px;">
          <button id="qam-submit" class="btn btn-emerald" type="submit">Xác nhận đưa lên cho học sinh</button>
        </div>
      </form>

      <div id="qam-success-box" style="display:none;">
        <div class="alert alert-success">
          <strong>Đã đưa đề thi lên hệ thống cho học sinh làm bài!</strong>
          <div id="qam-success-detail" style="margin-top:6px; font-size:13.5px;"></div>
        </div>
        <div class="card" style="background:var(--bg-subtle); padding:12px; margin-bottom:12px;">
          <div style="font-size:13px; font-weight:700; margin-bottom:6px;">Thông tin gửi cho học sinh:</div>
          <div id="qam-share-info" style="font-size:13px; line-height:1.6;"></div>
          <div class="inline-actions" style="margin-top:10px;">
            <button id="qam-copy-share" class="btn btn-primary btn-sm" type="button">Copy link + hướng dẫn gửi học sinh</button>
            <a class="btn btn-sm" href="/teacher/classes">Xem danh sách bài đã giao</a>
          </div>
        </div>
        <div class="inline-actions" style="justify-content:flex-end;">
          <button id="qam-done-close" class="btn btn-sm" type="button">Đóng cửa sổ</button>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(backdrop);

  const closeFn = () => backdrop.classList.remove("open");
  backdrop.querySelector("#qam-close").onclick = closeFn;
  backdrop.querySelector("#qam-done-close").onclick = closeFn;
  backdrop.querySelectorAll("[data-dur-hours]").forEach((btn) => {
    btn.onclick = () => {
      const hours = Number(btn.dataset.durHours || 24);
      const openInput = backdrop.querySelector("#qam-open");
      const base = openInput.value ? new Date(openInput.value) : new Date();
      backdrop.querySelector("#qam-close-at").value = toLocalInput(new Date(base.getTime() + hours * 3600000));
    };
  });
  return backdrop;
}

export async function openAssignExamModal(exam, onAssigned) {
  const modal = ensureModal();
  const form = modal.querySelector("#qam-form");
  const okBox = modal.querySelector("#qam-success-box");
  const errBox = modal.querySelector("#qam-error");
  errBox.style.display = "none";
  form.style.display = "block";
  okBox.style.display = "none";

  modal.querySelector("#qam-exam-sub").textContent = `Mã đề ${exam.code} · ${exam.question_count ?? ""} câu · ${exam.total_points} điểm`;
  modal.querySelector("#qam-title").value = exam.title || "";
  modal.querySelector("#qam-duration").value = exam.duration_min || 45;

  const now = new Date();
  const nextWeek = new Date(now.getTime() + 7 * 86400000);
  modal.querySelector("#qam-open").value = toLocalInput(now);
  modal.querySelector("#qam-close-at").value = toLocalInput(nextWeek);
  modal.classList.add("open");

  const clsSel = modal.querySelector("#qam-class");
  clsSel.innerHTML = '<option value="">Đang tải danh sách lớp...</option>';
  let classesList = [];
  try {
    const res = await apiFetch("/api/teacher/classes");
    classesList = res.classes || [];
  } catch (err) {
    errBox.textContent = err.message;
    errBox.style.display = "block";
    return;
  }

  if (!classesList.length) {
    clsSel.innerHTML = '<option value="">Chưa có lớp học nào</option>';
    errBox.textContent = "Bạn chưa có lớp học nào. Hãy tạo lớp ở mục Lớp & Giao bài trước.";
    errBox.style.display = "block";
    return;
  }

  const opts = classesList.map(
    (c) => `<option value="${c.id}">Lớp ${esc(c.name)} (Mã lớp: ${esc(c.join_code)} · ${c.student_count} HS)</option>`
  );
  if (classesList.length > 1) {
    opts.unshift(`<option value="ALL">Tất cả các lớp đang quản lý (${classesList.length} lớp)</option>`);
  }
  clsSel.innerHTML = opts.join("");

  form.onsubmit = async (e) => {
    e.preventDefault();
    errBox.style.display = "none";
    const submitBtn = modal.querySelector("#qam-submit");
    submitBtn.disabled = true;
    submitBtn.textContent = "Đang đưa đề lên...";

    try {
      const targetVal = clsSel.value;
      const targets =
        targetVal === "ALL"
          ? classesList
          : classesList.filter((c) => String(c.id) === String(targetVal));
      if (!targets.length) throw new Error("Vui lòng chọn ít nhất 1 lớp học.");

      const payloadBase = {
        exam_id: Number(exam.id),
        title: modal.querySelector("#qam-title").value.trim(),
        open_at: new Date(modal.querySelector("#qam-open").value).toISOString(),
        close_at: new Date(modal.querySelector("#qam-close-at").value).toISOString(),
        duration_min: Number(modal.querySelector("#qam-duration").value),
        max_attempts: Number(modal.querySelector("#qam-attempts").value),
        shuffle_questions: modal.querySelector("#qam-shuf-q").checked,
        shuffle_options: modal.querySelector("#qam-shuf-o").checked,
        show_result_mode: modal.querySelector("#qam-result-mode").value,
        access_code: modal.querySelector("#qam-code").value.trim() || null,
      };

      for (const cls of targets) {
        await apiFetch("/api/teacher/assignments", {
          method: "POST",
          body: { ...payloadBase, class_id: cls.id },
        });
      }

      const tunnelUrl = getActiveTunnelUrl();
      const shareUrl = tunnelUrl || window.location.origin;
      const classSummary = targets.map((c) => `Lớp ${c.name} (mã lớp: ${c.join_code})`).join(", ");
      const accessNote = payloadBase.access_code ? ` · Mã phòng thi: ${payloadBase.access_code}` : "";

      form.style.display = "none";
      okBox.style.display = "block";
      modal.querySelector("#qam-success-detail").innerHTML =
        `Đề <strong>${esc(payloadBase.title)}</strong> đã ở trạng thái <strong>PUBLISHED</strong> và mở cho: <strong>${esc(classSummary)}</strong>.`;
      modal.querySelector("#qam-share-info").innerHTML = `
        <div>• <strong>Link truy cập:</strong> <span class="mono">${esc(shareUrl)}</span> ${tunnelUrl ? '<span class="badge badge-emerald">Cloudflare Online</span>' : '<span class="badge badge-amber">Cục bộ (link Cloudflare đang đăng ký trên thanh trên cùng)</span>'}</div>
        <div>• <strong>Hướng dẫn học sinh:</strong> Mở link -> bấm <em>Đăng ký học sinh</em> (hoặc đăng nhập) -> nhập mã lớp <span class="mono"><strong>${esc(targets.map((c) => c.join_code).join(" / "))}</strong></span>${esc(accessNote)} -> vào làm bài ngay.</div>
      `;

      const copyText =
        `Bài kiểm tra Tin học 10: ${payloadBase.title}\n` +
        `Link làm bài: ${shareUrl}\n` +
        `Mã lớp tham gia: ${targets.map((c) => `${c.name}: ${c.join_code}`).join(", ")}` +
        (payloadBase.access_code ? `\nMã phòng thi: ${payloadBase.access_code}` : "") +
        `\nThời gian: ${payloadBase.duration_min} phút`;

      modal.querySelector("#qam-copy-share").onclick = async () => {
        const ok = await copyTextSafely(copyText);
        showToast(ok ? "Đã copy link và hướng dẫn gửi học sinh!" : "Không tự copy được, hãy chọn thủ công.", ok ? "success" : "error");
      };

      showToast("Đã đưa đề lên cho học sinh vào làm!", "success");
      if (typeof onAssigned === "function") await onAssigned();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.style.display = "block";
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Xác nhận đưa lên cho học sinh";
    }
  };
}
