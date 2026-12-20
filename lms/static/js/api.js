// Tiện ích gọi REST API chuẩn (tự kèm cookie HttpOnly) + Toast + Escape HTML

export async function apiFetch(url, options = {}) {
  const opts = {
    credentials: "same-origin",
    headers: { ...(options.headers || {}) },
    ...options,
  };
  if (opts.body && !(opts.body instanceof FormData) && !opts.headers["Content-Type"]) {
    opts.headers["Content-Type"] = "application/json";
    if (typeof opts.body !== "string") {
      opts.body = JSON.stringify(opts.body);
    }
  }
  const resp = await fetch(url, opts);
  const contentType = resp.headers.get("content-type") || "";
  let data = null;
  if (contentType.includes("application/json")) {
    data = await resp.json();
  } else {
    data = await resp.text();
  }
  if (!resp.ok) {
    const detail = (data && typeof data === "object" && data.detail) ? data.detail : `Lỗi HTTP ${resp.status}`;
    const err = new Error(detail);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtDateTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso.endsWith("Z") ? iso : iso + "Z");
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("vi-VN", { hour12: false });
}

export function showToast(msg, kind = "info") {
  let stack = document.getElementById("toast-stack");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "toast-stack";
    stack.className = "toast-stack";
    document.body.appendChild(stack);
  }
  const el = document.createElement("div");
  el.className = "toast";
  if (kind === "error") el.style.borderColor = "var(--accent-coral)";
  if (kind === "success") el.style.borderColor = "var(--accent-emerald)";
  el.textContent = msg;
  stack.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

export function initTheme() {
  const saved = localStorage.getItem("tinhoc10_theme") || "light";
  document.documentElement.setAttribute("data-theme", saved);
  return saved;
}

export function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") || "light";
  const next = cur === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("tinhoc10_theme", next);
  return next;
}

export function isLoopbackHost(hostname = location.hostname) {
  const h = String(hostname || "").trim().toLowerCase();
  return h === "localhost" || h === "127.0.0.1" || h === "::1" || h === "[::1]";
}

export function renderSafeInlineMd(str) {
  const safe = esc(str ?? "");
  return safe
    .replace(/^#{2,6}\s+([^\n]+)$/gm, "<strong>$1</strong>")
    .replace(
      /`([^`\n]+)`/g,
      '<code class="mono" style="background:var(--bg-subtle); padding:1px 5px; border-radius:4px; border:1px solid var(--border-soft); font-size:0.92em;">$1</code>'
    )
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
}

function _looksLikePythonLine(line) {
  const raw = String(line || "");
  const trimmed = raw.trim();
  if (!trimmed) return false;
  if (/^#{2,6}\s+/.test(trimmed)) return false;
  if (/^(?:[-*•]|\d+\.)\s+/.test(trimmed)) return false;
  if (/^( {2,}|\t)/.test(raw)) return true;
  if (/^(def |for |while |if |elif |else:|try:|except\b|print\s*\(|return\b|import |from |global )/.test(trimmed)) {
    return true;
  }
  if (
    /^[a-zA-Z_][a-zA-Z0-9_]*(\s*\[[^\]]+\])*(\s*,\s*[a-zA-Z_][a-zA-Z0-9_]*(\s*\[[^\]]+\])*)*\s*([+\-*/%]?=)\s*.+/.test(
      trimmed
    )
  ) {
    return true;
  }
  if (/^[a-zA-Z_][a-zA-Z0-9_.]*\s*\(.*\)\s*$/.test(trimmed)) {
    return true;
  }
  if (/^#(?!#)/.test(trimmed)) return true;
  return false;
}

function _renderProseAndUnfencedCode(segment) {
  const norm = String(segment ?? "").replace(/\r\n/g, "\n");
  if (!norm.trim()) return "";
  const lines = norm.split("\n");
  const blocks = [];
  let mode = null; // "prose" | "code"
  let buf = [];

  const flush = () => {
    if (!buf.length) return;
    if (mode === "code") {
      // Nếu chỉ có 1 dòng gán ngắn không thụt lề nằm giữa câu văn thì kiểm tra kỹ
      const joined = buf.join("\n");
      const hasStrongPython =
        buf.length >= 2 ||
        buf.some((l) => /^( {2,}|\t|def |for |while |if |elif |else:|print\s*\()/.test(l));
      if (hasStrongPython) {
        blocks.push(
          `<pre class="code-block" style="white-space:pre; overflow-x:auto; margin:8px 0; tab-size:4;"><code>${esc(joined)}</code></pre>`
        );
      } else {
        blocks.push(
          `<div style="white-space:pre-wrap; tab-size:4;">${renderSafeInlineMd(joined)}</div>`
        );
      }
    } else {
      blocks.push(
        `<div style="white-space:pre-wrap; tab-size:4;">${renderSafeInlineMd(buf.join("\n"))}</div>`
      );
    }
    buf = [];
  };

  for (const ln of lines) {
    const isCode = _looksLikePythonLine(ln);
    const emptyInCode = mode === "code" && ln.trim() === "";
    const targetMode = isCode || emptyInCode ? "code" : "prose";
    if (mode !== null && targetMode !== mode) {
      flush();
    }
    mode = targetMode;
    buf.push(ln);
  }
  flush();
  return blocks.join("");
}

function _renderTextWithFencedCode(text) {
  const src = String(text ?? "").replace(/\r\n/g, "\n");
  const fenceRe = /```(?:python|py)?\s*\n([\s\S]*?)```/gi;
  let lastIdx = 0;
  let out = "";
  let m;
  while ((m = fenceRe.exec(src)) !== null) {
    const before = src.slice(lastIdx, m.index);
    if (before.trim()) {
      out += _renderProseAndUnfencedCode(before.trim());
    }
    const codeBody = String(m[1] || "").replace(/\n+$/, "");
    out += `<pre class="code-block" style="white-space:pre; overflow-x:auto; margin:8px 0; tab-size:4;"><code>${esc(codeBody)}</code></pre>`;
    lastIdx = fenceRe.lastIndex;
  }
  const tail = src.slice(lastIdx);
  if (tail.trim()) {
    out += _renderProseAndUnfencedCode(tail.trim());
  }
  return out;
}

export function renderQuestionStemHtml(rawStem, codeSnippet = "") {
  const stem = String(rawStem ?? "");
  const code = String(codeSnippet ?? "").replace(/\r\n/g, "\n").replace(/\n+$/, "");
  if (stem.includes("[[CODE_BLOCK]]")) {
    const parts = stem.split("[[CODE_BLOCK]]");
    const renderedParts = parts.map((p) => (p.trim() ? _renderTextWithFencedCode(p.trim()) : ""));
    const codeHtml = code
      ? `<pre class="code-block" style="white-space:pre; overflow-x:auto; margin:8px 0; tab-size:4;"><code>${esc(code)}</code></pre>`
      : "";
    return renderedParts.join(codeHtml);
  }
  let html = _renderTextWithFencedCode(stem);
  if (code) {
    html += `<pre class="code-block" style="white-space:pre; overflow-x:auto; margin:8px 0; tab-size:4;"><code>${esc(code)}</code></pre>`;
  }
  return html;
}
