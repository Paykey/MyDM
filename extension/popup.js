const DEFAULTS = { enabled: true, port: 9614, minSizeKB: 0, skipExts: "", showOverlay: true, autoLaunch: true };
const $ = (id) => document.getElementById(id);

function humanSize(n) {
  if (n == null || n < 0) return "";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024;
    i++;
  }
  return i === 0 ? `${n} B` : `${n.toFixed(1)} ${units[i]}`;
}

function humanDuration(sec) {
  if (!sec) return "";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function nameFromUrl(url) {
  try {
    const last = new URL(url).pathname.split("/").filter(Boolean).pop();
    return last ? decodeURIComponent(last) : url;
  } catch {
    return url;
  }
}

async function checkStatus() {
  const el = $("status");
  try {
    const res = await chrome.runtime.sendMessage({ type: "ping" });
    el.textContent = res?.ok ? "앱 연결됨" : "앱이 꺼져 있음 (받기를 누르면 켜집니다)";
    el.className = "status " + (res?.ok ? "ok" : "off");
  } catch {
    el.textContent = "앱이 실행 중이 아님";
    el.className = "status off";
  }
}

// 툴바 아이콘을 누르면(팝업이 열리면) 영상 위 다운로드 버튼을 숨긴다
async function hideOverlay(tab) {
  try {
    const res = await chrome.tabs.sendMessage(tab.id, { type: "mydm-overlay", hide: true });
    if (res?.wasVisible) $("overlay-notice").hidden = false;
  } catch {
    // 이 탭에 버튼이 없음
  }
  $("overlay-show").addEventListener("click", async (e) => {
    e.preventDefault();
    try {
      await chrome.tabs.sendMessage(tab.id, { type: "mydm-overlay", hide: false });
    } catch {}
    $("overlay-notice").hidden = true;
  });
}

function setResult(btn, res, hintEl) {
  if (res?.ok) {
    btn.textContent = "보냄";
    btn.className = "done";
    if (hintEl) hintEl.textContent = "MyDM 창에서 화질을 고르세요.";
  } else {
    btn.textContent = "실패";
    btn.className = "fail";
    btn.title = res?.error || "";
    if (hintEl) hintEl.textContent = res?.error || "앱에 보내지 못했습니다.";
    btn.disabled = false;
  }
}

function renderItem(item, tab) {
  const stream = item.kind === "hls" || item.kind === "dash";
  const li = document.createElement("li");
  const info = document.createElement("div");
  info.className = "info";

  const name = document.createElement("div");
  name.className = "name";
  if (stream) {
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = item.kind.toUpperCase();
    name.append(tag);
  }
  name.append(stream && tab.title ? tab.title : nameFromUrl(item.url));
  name.title = item.url;

  const meta = document.createElement("div");
  meta.className = "meta";
  const parts = stream
    ? [item.height ? `최대 ${item.height}p` : "", humanDuration(item.duration), nameFromUrl(item.url)]
    : [item.mime || "미디어", humanSize(item.size)];
  meta.textContent = parts.filter(Boolean).join(" · ");
  info.append(name, meta);

  const btn = document.createElement("button");
  btn.textContent = "받기";
  if (item.drm || item.live) {
    const warn = document.createElement("span");
    warn.className = "tag warn";
    warn.textContent = item.drm ? "DRM" : "라이브";
    meta.prepend(warn);
    btn.disabled = true;
    btn.title = item.drm ? "DRM으로 보호된 영상은 받을 수 없습니다." : "진행 중인 라이브 방송은 받을 수 없습니다.";
  }
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    const res = await chrome.runtime.sendMessage({
      type: "download",
      url: item.url,
      referrer: item.frameUrl || tab.url || "",
      media: stream,
      filename: stream ? tab.title || "" : "",
    });
    setResult(btn, res);
  });
  li.append(info, btn);
  return li;
}

async function loadMedia(tab) {
  const list = $("media");
  list.replaceChildren();
  const key = `media_${tab.id}`;
  const items = ((await chrome.storage.session.get(key))[key] || []).slice();
  // 스트림(HLS/DASH) → 큰 화질 → 최근 순
  const rank = (m) => (m.kind === "hls" || m.kind === "dash" ? (m.master ? 3 : 2) : 1);
  items.sort((a, b) => rank(b) - rank(a) || (b.height || 0) - (a.height || 0) || b.time - a.time);
  $("media-empty").hidden = items.length > 0;
  for (const item of items) list.append(renderItem(item, tab));
}

async function init() {
  const s = { ...DEFAULTS, ...(await chrome.storage.local.get(Object.keys(DEFAULTS))) };
  $("enabled").checked = s.enabled;
  $("showOverlay").checked = s.showOverlay;
  $("port").value = s.port;
  $("minSizeKB").value = s.minSizeKB;
  $("skipExts").value = s.skipExts;

  $("enabled").addEventListener("change", (e) => chrome.storage.local.set({ enabled: e.target.checked }));
  $("showOverlay").addEventListener("change", (e) => chrome.storage.local.set({ showOverlay: e.target.checked }));
  $("autoLaunch").checked = s.autoLaunch;
  $("autoLaunch").addEventListener("change", (e) => chrome.storage.local.set({ autoLaunch: e.target.checked }));

  $("save").addEventListener("click", async () => {
    const port = parseInt($("port").value, 10);
    const minSizeKB = Math.max(0, parseInt($("minSizeKB").value, 10) || 0);
    if (!(port >= 1024 && port <= 65535)) {
      $("saved").textContent = "포트는 1024~65535 사이여야 합니다.";
      return;
    }
    await chrome.storage.local.set({ port, minSizeKB, skipExts: $("skipExts").value.trim() });
    $("saved").textContent = "저장했습니다.";
    checkStatus();
  });

  checkStatus();

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const pageBtn = $("page-download");
  if (!tab?.url || !/^https?:/i.test(tab.url)) {
    pageBtn.disabled = true;
    $("page-hint").textContent = "이 페이지에서는 사용할 수 없습니다.";
    $("media-empty").hidden = false;
    return;
  }
  hideOverlay(tab);
  pageBtn.addEventListener("click", async () => {
    pageBtn.disabled = true;
    const res = await chrome.runtime.sendMessage({ type: "download-tab", tabId: tab.id, url: tab.url, title: tab.title });
    setResult(pageBtn, res, $("page-hint"));
  });
  loadMedia(tab);
}

init();
