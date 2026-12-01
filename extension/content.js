// 동영상 사이트에서 영상 위에 "MyDM으로 받기" 버튼을 띄운다.
(() => {
  if (window.__mydmOverlay) return;
  window.__mydmOverlay = true;

  const LABEL = "⬇ MyDM으로 받기";
  let enabled = true;
  // 툴바의 MyDM 아이콘을 누르면 이 영상(주소)에서는 버튼을 숨긴다. 다른 영상으로 가면 다시 나타남.
  let hiddenFor = null;

  const host = document.createElement("div");
  host.style.cssText = "position:fixed;top:0;left:0;z-index:2147483647;display:none;";
  const root = host.attachShadow({ mode: "closed" });
  root.innerHTML = `
    <style>
      button {
        font: 600 13px/1 "Malgun Gothic", system-ui, sans-serif;
        color: #fff; background: rgba(37, 99, 235, .82); border: 0; border-radius: 6px;
        padding: 8px 12px; cursor: pointer; box-shadow: 0 2px 8px rgba(0,0,0,.35);
        opacity: .75; transition: opacity .15s, background .15s; white-space: nowrap;
      }
      button:hover { opacity: 1; background: #2563eb; }
      button:disabled { cursor: default; }
    </style>
    <button type="button" title="이 영상을 MyDM 다운로드 매니저로 받습니다">${LABEL}</button>`;
  const btn = root.querySelector("button");
  (document.body || document.documentElement).appendChild(host);

  function isVideoPage() {
    const { hostname, pathname } = location;
    if (/(^|\.)youtube\.com$/.test(hostname)) {
      return pathname === "/watch" || pathname.startsWith("/shorts/");
    }
    if (hostname === "chzzk.naver.com") {
      return /^\/(video|clips)\//.test(pathname) || /^\/embed\/clip\//.test(pathname);
    }
    return true;
  }

  function largestVideo() {
    let best = null;
    let bestArea = 0;
    for (const v of document.querySelectorAll("video")) {
      const r = v.getBoundingClientRect();
      const area = r.width * r.height;
      if (r.width >= 240 && r.height >= 135 && r.bottom > 0 && r.top < innerHeight && area > bestArea) {
        best = v;
        bestArea = area;
      }
    }
    return best;
  }

  function place() {
    if (hiddenFor && hiddenFor !== location.href) hiddenFor = null;
    const show = enabled && !hiddenFor && !document.fullscreenElement && isVideoPage();
    const video = show ? largestVideo() : null;
    if (!video) {
      host.style.display = "none";
      return;
    }
    const r = video.getBoundingClientRect();
    host.style.display = "block";
    host.style.top = `${Math.max(4, r.top + 12)}px`;
    host.style.left = `${Math.max(4, r.right - btn.offsetWidth - 12)}px`;
  }

  btn.addEventListener("click", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    btn.disabled = true;
    btn.textContent = "보내는 중…";
    try {
      const res = await chrome.runtime.sendMessage({ type: "download-video", url: location.href });
      btn.textContent = res?.ok ? "✓ MyDM으로 보냈습니다" : `✕ ${res?.error || "실패"}`;
    } catch {
      btn.textContent = "✕ 페이지를 새로고침해 주세요";
    }
    setTimeout(() => {
      btn.textContent = LABEL;
      btn.disabled = false;
      place();
    }, 3000);
  });

  chrome.storage.local.get({ showOverlay: true }).then((s) => {
    enabled = s.showOverlay;
    place();
  });
  // 팝업이 열리면(툴바 아이콘 클릭) 버튼 숨기기 / "다시 표시"로 되돌리기
  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type !== "mydm-overlay") return false;
    const wasVisible = host.style.display !== "none";
    hiddenFor = msg.hide ? location.href : null;
    place();
    // 버튼이 실제로 있던 프레임만 대답한다 (팝업이 "숨겼습니다" 안내를 보여 줄지 판단)
    if (wasVisible || !msg.hide) {
      sendResponse({ hidden: !!msg.hide, wasVisible });
    }
    return false;
  });

  chrome.storage.onChanged.addListener((changes) => {
    if (changes.showOverlay) {
      enabled = changes.showOverlay.newValue;
      place();
    }
  });

  setInterval(place, 700);
  addEventListener("scroll", place, { passive: true });
  addEventListener("resize", place);
})();
