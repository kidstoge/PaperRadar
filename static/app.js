/* PaperRadar 页面交互：通用行为 + 右侧 PDF 阅读器面板。 */
(function () {
  "use strict";

  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  document.querySelectorAll('form[method="post"]').forEach(function (form) {
    const field = document.createElement("input");
    field.type = "hidden";
    field.name = "_csrf";
    field.value = csrf;
    form.appendChild(field);
  });
  window.postLocal = function (path, options) {
    const url = new URL(path, location.href);
    if (url.origin !== location.origin) throw new Error("只允许本机操作");
    const headers = new Headers(options.headers);
    headers.set("X-CSRF-Token", csrf);
    return fetch(url, { ...options, headers, method: "POST", redirect: "error" });
  };

  function syncTopbarHeight() {
    const topbar = document.querySelector(".topbar");
    if (topbar) {
      document.documentElement.style.setProperty("--topbar-h", topbar.offsetHeight + "px");
    }
  }
  syncTopbarHeight();
  document.addEventListener("DOMContentLoaded", syncTopbarHeight);
  window.addEventListener("resize", syncTopbarHeight);

  // 避免表单被重复提交；如果通过 bfcache 返回则恢复按钮状态。
  document.addEventListener("submit", function (event) {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    const disable = form.querySelector('button[type="submit"]');
    if (disable && !disable.disabled && !event.defaultPrevented && !form.dataset.noDisable) {
      disable.dataset.submitting = "1";
      setTimeout(function () {
        disable.disabled = true;
      }, 30);
    }
  });
  window.addEventListener("pageshow", function () {
    document.querySelectorAll('button[data-submitting]').forEach(function (btn) {
      delete btn.dataset.submitting;
      btn.disabled = false;
    });
  });

  // ---------------------------------------------------------------------
  // 右侧 PDF 阅读器
  // ---------------------------------------------------------------------
  const pdfPane = document.getElementById("pdfPane");
  const pdfFrame = document.getElementById("pdfFrame");
  const pdfPaneTitle = document.getElementById("pdfPaneTitle");
  const pdfPaneClose = document.getElementById("pdfPaneClose");
  let closeTimer = null;

  function allowedPdfSource(src) {
    return typeof src === "string" && (src.startsWith("/library/") || src.startsWith("/static/"));
  }

  function openPdfReader(src, title) {
    if (!pdfPane || !pdfFrame) return;
    if (!allowedPdfSource(src)) return;
    if (closeTimer) {
      clearTimeout(closeTimer);
      closeTimer = null;
    }
    if (pdfPaneTitle) pdfPaneTitle.textContent = title || "论文 PDF";
    const params = new URLSearchParams();
    params.set("file", src);
    if (title) params.set("title", title);
    pdfFrame.src = "/pdf-viewer?" + params.toString();
    pdfPane.hidden = false;
    pdfPane.setAttribute("aria-hidden", "false");
    document.body.classList.add("reader-open");
    requestAnimationFrame(function () {
      pdfPane.classList.add("open");
    });
  }

  function closePdfReader() {
    if (!pdfPane || pdfPane.hidden) return;
    pdfPane.classList.remove("open");
    pdfPane.setAttribute("aria-hidden", "true");
    document.body.classList.remove("reader-open");
    closeTimer = setTimeout(function () {
      pdfPane.hidden = true;
      if (pdfFrame) pdfFrame.src = "about:blank";
    }, 220);
  }

  const profileDialog = document.getElementById('accountProfile');
  const copyProfile = profileDialog.querySelector('[data-copy-profile]');
  copyProfile.addEventListener('click', async () => {
    const input = profileDialog.querySelector('input');
    try {
      await navigator.clipboard.writeText(input.value);
      copyProfile.textContent = '已复制';
    } catch {
      input.hidden = false;
      input.select();
      copyProfile.textContent = '按 Ctrl+C 复制';
    }
  });
  document.addEventListener('click', event => {
    const link = event.target.closest('[data-profile-name]');
    if (!link || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    profileDialog.querySelector('h2').textContent = link.dataset.profileName;
    profileDialog.querySelector('img').src = link.dataset.profileQr;
    profileDialog.querySelector('a').href = link.href;
    const input = profileDialog.querySelector('input');
    input.value = link.href;
    input.hidden = true;
    copyProfile.textContent = '复制主页链接';
    profileDialog.showModal();
  });

  document.addEventListener("click", function (event) {
    const trigger = event.target.closest("[data-pdf-reader]");
    if (trigger) {
      event.preventDefault();
      openPdfReader(trigger.dataset.pdfSrc, trigger.dataset.pdfTitle || "论文 PDF");
      return;
    }
    // 「本地 PDF」用系统默认的本地 PDF 阅读工具（如 WPS）在应用外打开
    const externalPdf = event.target.closest("a[data-open-local-pdf]");
    if (externalPdf) {
      event.preventDefault();
      const path = externalPdf.dataset.localPath || "";
      if (!path) return;
      postLocal("/api/open-local-file", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify({ path: path })
      })
        .then(function (response) {
          return response.json().catch(function () { return {}; }).then(function (data) {
            return { ok: response.ok && data.ok, data: data };
          });
        })
        .then(function (result) {
          if (!result.ok) {
            window.alert((result.data && result.data.error) || "无法用本地 PDF 阅读工具打开该文件");
          }
        })
        .catch(function () {
          window.alert("无法用本地 PDF 阅读工具打开该文件");
        });
      return;
    }
    // 其他未标记的本地 PDF 链接仍在右侧阅读器中打开，避免整页跳走无法返回
    const anchor = event.target.closest("a[href]");
    if (!anchor) return;
    const href = anchor.getAttribute("href") || "";
    if (!/\.pdf(?:[?#].*)?$/i.test(href)) return;
    if (!allowedPdfSource(href)) return;
    event.preventDefault();
    const title =
      anchor.dataset.pdfTitle ||
      (anchor.closest(".resource-row") && anchor.closest(".resource-row").querySelector(".resource-title")?.textContent.trim()) ||
      anchor.textContent.trim() ||
      "论文 PDF";
    openPdfReader(href, title);
  });
  if (pdfPaneClose) {
    pdfPaneClose.addEventListener("click", closePdfReader);
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && pdfPane && !pdfPane.hidden) {
      closePdfReader();
    }
  });
  window.addEventListener("message", function (event) {
    if (!event.data || event.data.type !== "paperradar-close-pdf") return;
    if (event.origin !== window.location.origin) return;
    closePdfReader();
  });

  // 支持通过 /article/<uid>?pdf=/library/...pdf&title=... 直接打开右侧阅读器
  const initialParams = new URLSearchParams(window.location.search);
  const initialPdf = initialParams.get("pdf");
  if (initialPdf && allowedPdfSource(initialPdf)) {
    openPdfReader(initialPdf, initialParams.get("title") || "论文 PDF");
  }
})();
