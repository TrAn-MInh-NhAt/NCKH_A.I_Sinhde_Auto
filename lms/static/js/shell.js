// Thanh điều hướng dùng chung theo vai trò + Chia sẻ Cloudflare + Chân trang đơn vị NCKH
import { apiFetch, esc, initTheme, showToast, toggleTheme } from "./api.js";
import { icon } from "./icons.js";

const FOOTER_TEXT =
  "Đề tài NCKH Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng. Nhóm tác giả: Trần Minh Nhật, Phạm Kỳ Hải, Nguyễn Hữu Lộc | GVHD: TS. Đoàn Duy Bình.";

const NAV_BY_ROLE = {
  TEACHER: [
    { href: "/teacher", label: "Tổng quan", ico: "dashboard" },
    { href: "/teacher/studio", label: "Studio sinh đề", ico: "sparkles" },
    { href: "/teacher/bank", label: "Ngân hàng đề", ico: "folder" },
    { href: "/teacher/classes", label: "Lớp & Giao bài", ico: "users" },
    { href: "/teacher/grading", label: "Chấm & Phân tích", ico: "chart" },
  ],
  STUDENT: [
    { href: "/student", label: "Tổng quan", ico: "dashboard" },
    { href: "/student/study", label: "Học liệu 16–32", ico: "book" },
    { href: "/student#assignments", label: "Bài kiểm tra", ico: "terminal" },
  ],
  ADMIN: [
    { href: "/admin", label: "Quản trị", ico: "shield" },
    { href: "/teacher", label: "Cổng Giáo viên", ico: "dashboard" },
    { href: "/teacher/studio", label: "Studio sinh đề", ico: "sparkles" },
    { href: "/teacher/bank", label: "Ngân hàng đề", ico: "folder" },
  ],
};

let _latestTunnelUrl = "";
export function getActiveTunnelUrl() {
  return _latestTunnelUrl;
}

export async function copyTextSafely(text) {
  if (!text) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch (_e) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch (_e) {
    return false;
  }
}

function mountTunnelShareBar(topbar) {
  const bar = document.createElement("div");
  bar.id = "cf-tunnel-bar";
  bar.className = "no-print";
  bar.style.cssText =
    "background:var(--bg-subtle); border-bottom:1.5px solid var(--border-strong); padding:6px 20px; display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; font-size:12.5px;";
  topbar.insertAdjacentElement("afterend", bar);

  let timer = null;

  function render(st) {
    const status = st?.status || "idle";
    const pub = st?.public_url || "";
    _latestTunnelUrl = status === "ready" && pub ? pub : "";

    if (status === "ready" && pub) {
      bar.innerHTML = `
        <div class="inline-actions" style="gap:8px;">
          <span class="badge badge-emerald">CLOUDFLARE ONLINE</span>
          <span>Link cho học sinh vào làm: <a href="${esc(pub)}" target="_blank" rel="noopener" class="mono" style="font-weight:700; color:var(--accent-indigo);">${esc(pub)}</a></span>
          ${st.copied_to_clipboard ? '<span class="muted">(Đã tự động copy vào Clipboard)</span>' : ""}
        </div>
        <div class="inline-actions" style="gap:6px;">
          <button id="cf-btn-copy" class="btn btn-sm btn-primary" type="button">${icon("copy")}<span>Copy link</span></button>
          <a class="btn btn-sm" href="${esc(pub)}" target="_blank" rel="noopener">Mở thử</a>
        </div>
      `;
      document.getElementById("cf-btn-copy")?.addEventListener("click", async () => {
        const okBrowser = await copyTextSafely(pub);
        try {
          await apiFetch("/api/tunnel/copy", { method: "POST" });
        } catch (_e) {}
        showToast(okBrowser ? `Đã copy link: ${pub}` : `Đã gọi copy link: ${pub}`, "success");
      });
    } else if (status === "starting" || status === "registering_dns") {
      bar.innerHTML = `
        <div class="inline-actions" style="gap:8px;">
          <span class="badge badge-amber">ĐANG TẠO LINK CLOUDFLARE...</span>
          <span class="muted">${esc(st.status_message || "Đang đăng ký kết nối cho người khác truy cập (web cục bộ vẫn hoạt động bình thường)...")}</span>
          ${pub ? `<span class="mono">${esc(pub)}</span>` : ""}
        </div>
        <div class="inline-actions">
          <button id="cf-btn-refresh" class="btn btn-sm" type="button">${icon("refresh")}<span>Cập nhật</span></button>
        </div>
      `;
      document.getElementById("cf-btn-refresh")?.addEventListener("click", pollOnce);
    } else {
      bar.innerHTML = `
        <div class="inline-actions" style="gap:8px;">
          <span class="badge">CHIA SẺ INTERNET</span>
          <span class="muted">${esc(st?.error || st?.status_message || "Chưa bật link công khai Cloudflare.")}</span>
        </div>
        <div class="inline-actions">
          <button id="cf-btn-start" class="btn btn-sm btn-emerald" type="button">Bật link Cloudflare ngay</button>
        </div>
      `;
      document.getElementById("cf-btn-start")?.addEventListener("click", async () => {
        const next = await apiFetch("/api/tunnel/start", { method: "POST" });
        render(next);
        ensurePolling();
      });
    }
  }

  async function pollOnce() {
    try {
      const st = await apiFetch("/api/tunnel/status");
      render(st);
      if (st.status === "starting" || st.status === "registering_dns") {
        ensurePolling();
      } else if (timer) {
        clearInterval(timer);
        timer = null;
      }
    } catch (_e) {
      if (timer) {
        clearInterval(timer);
        timer = null;
      }
    }
  }

  function ensurePolling() {
    if (timer) return;
    timer = setInterval(pollOnce, 2500);
  }

  pollOnce();
}

export async function mountAppShell(allowedRoles = []) {
  initTheme();
  let user = null;
  try {
    const res = await apiFetch("/api/auth/me");
    user = res.user;
  } catch (_err) {
    window.location.href = "/login";
    return null;
  }

  if (allowedRoles.length && !allowedRoles.includes(user.role)) {
    if (user.role === "ADMIN") window.location.href = "/admin";
    else if (user.role === "TEACHER") window.location.href = "/teacher";
    else window.location.href = "/student";
    return null;
  }

  const navItems = NAV_BY_ROLE[user.role] || [];
  const curPath = window.location.pathname;
  const topbar = document.getElementById("app-topbar");
  if (topbar) {
    const curTheme = document.documentElement.getAttribute("data-theme") || "light";
    topbar.innerHTML = `
      <a class="topbar-brand" href="${navItems[0]?.href || '/'}">
        <span class="brand-mark">PY10</span>
        <span>TinHoc10 LMS</span>
      </a>
      <nav class="topbar-nav">
        ${navItems
          .map(
            (n) => `<a class="nav-link ${curPath === n.href ? "active" : ""}" href="${n.href}">${icon(n.ico)}<span>${esc(n.label)}</span></a>`
          )
          .join("")}
      </nav>
      <div class="topbar-actions">
        <span class="user-pill">
          <span class="badge badge-indigo">${esc(user.role)}</span>
          <span>${esc(user.full_name)}</span>
        </span>
        <button id="btn-theme-toggle" class="btn btn-icon" type="button" title="Đổi giao diện Sáng / Tối">
          ${icon(curTheme === "dark" ? "sun" : "moon")}
        </button>
        <button id="btn-logout" class="btn btn-sm" type="button">${icon("logout")}<span>Thoát</span></button>
      </div>
    `;
    document.getElementById("btn-theme-toggle")?.addEventListener("click", () => {
      const next = toggleTheme();
      const b = document.getElementById("btn-theme-toggle");
      if (b) b.innerHTML = icon(next === "dark" ? "sun" : "moon");
    });
    document.getElementById("btn-logout")?.addEventListener("click", async () => {
      await apiFetch("/api/auth/logout", { method: "POST" });
      window.location.href = "/login";
    });

    if (user.role === "TEACHER" || user.role === "ADMIN") {
      mountTunnelShareBar(topbar);
    }
  }

  const footer = document.getElementById("app-footer");
  if (footer) {
    footer.innerHTML = `
      <span>${esc(FOOTER_TEXT)}</span>
      <span class="mono">Tin học 10 – Chủ đề F (SGK KNTT)</span>
    `;
  }
  return user;
}
