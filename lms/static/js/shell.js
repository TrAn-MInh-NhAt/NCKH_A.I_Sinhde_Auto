// Thanh điều hướng dùng chung theo vai trò + Kiểm tra phiên đăng nhập + Chân trang đơn vị NCKH
import { apiFetch, esc, initTheme, toggleTheme } from "./api.js";
import { icon } from "./icons.js";

const FOOTER_TEXT =
  "Đề tài NCKH Khoa Toán – Tin, Trường Đại học Sư phạm – Đại học Đà Nẵng. Nhóm tác giả: Trần Minh Nhật, Phạm Kỳ Hải, Nguyễn Hữu Lộc | GVHD: ThS. Đoàn Duy Bình.";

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
