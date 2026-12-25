// MyDM 크롬 연동 - 백그라운드 서비스 워커
// 1) 크롬에서 시작된 다운로드를 가로채 MyDM 앱으로 넘김
//    앱이 꺼져 있으면 설치 버전의 MyDMHost로 앱을 켜고, 그것도 안 되면 크롬이 그대로 받음
// 2) 우클릭 메뉴 "MyDM으로 다운로드"
// 3) 페이지에서 재생되는 동영상·오디오 파일 감지 → 팝업에서 받기

const DEFAULTS = { enabled: true, port: 9614, minSizeKB: 0, skipExts: "", autoLaunch: true };
const NATIVE_HOST = "com.mydm.host";

async function getSettings() {
  return { ...DEFAULTS, ...(await chrome.storage.local.get(Object.keys(DEFAULTS))) };
}

function appUrl(port, path) {
  return `http://127.0.0.1:${port}${path}`;
}

async function fetchWithTimeout(url, options = {}, ms = 1500) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), ms);
  try {
    return await fetch(url, { ...options, signal: ctl.signal });
  } finally {
    clearTimeout(timer);
  }
}

async function isAppRunning(port) {
  try {
    const res = await fetchWithTimeout(appUrl(port, "/ping"), {}, 800);
    if (!res.ok) return false;
    const data = await res.json();
    return data.app === "MyDM";
  } catch {
    return false;
  }
}

// 설치 버전에서는 MyDMHost(Native Messaging)가 등록되어 있어 꺼진 앱을 켤 수 있다.
// 소스로 실행 중이거나 호스트가 등록되지 않았으면 false.
let launching = null;
function launchApp() {
  if (!launching) {
    launching = chrome.runtime
      .sendNativeMessage(NATIVE_HOST, { action: "launch" })
      .then((res) => !!res?.ok)
      .catch(() => false)
      .finally(() => setTimeout(() => (launching = null), 1000));
  }
  return launching;
}

async function ensureApp() {
  const s = await getSettings();
  if (await isAppRunning(s.port)) return true;
  return s.autoLaunch ? launchApp() : false;
}

// 앱에 "확장 프로그램이 켜져 있음" 신호를 5분마다 보낸다.
// 신호가 끊기면 앱이 "개발자 모드가 꺼져 확장 프로그램이 꺼졌을 수 있음"을 안내한다.
// 앱이 꺼져 있으면 조용히 실패하고, 앱을 켜지는 않는다.
const HELLO_ALARM = "mydm-hello";

async function sayHello() {
  const s = await getSettings();
  try {
    await fetchWithTimeout(
      appUrl(s.port, "/hello"),
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: chrome.runtime.getManifest().version }),
      },
      1500
    );
  } catch {
    // 앱이 꺼져 있음
  }
}

chrome.alarms.get(HELLO_ALARM).then((alarm) => {
  if (!alarm) chrome.alarms.create(HELLO_ALARM, { periodInMinutes: 5, delayInMinutes: 1 });
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === HELLO_ALARM) sayHello();
});
sayHello();

async function cookieHeader(url) {
  try {
    const cookies = await chrome.cookies.getAll({ url });
    return cookies.map((c) => `${c.name}=${c.value}`).join("; ");
  } catch {
    return "";
  }
}

async function sendToApp({ url, filename = "", referrer = "", media = false }) {
  if (!(await ensureApp())) throw new Error("MyDM 앱이 실행 중이 아닙니다.");
  const s = await getSettings();
  const body = {
    url,
    filename,
    referrer,
    cookies: await cookieHeader(url),
    userAgent: navigator.userAgent,
    media, // true = 동영상 페이지 주소 (앱이 yt-dlp로 화질을 골라 받음)
  };
  let res;
  try {
    res = await fetchWithTimeout(
      appUrl(s.port, "/add"),
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
      3000
    );
  } catch {
    throw new Error("MyDM 앱이 실행 중이 아닙니다.");
  }
  if (!res.ok) throw new Error(`MyDM 앱이 요청을 거부했습니다 (HTTP ${res.status}).`);
}

function notify(message) {
  chrome.notifications.create({
    type: "basic",
    iconUrl: "icons/icon128.png",
    title: "MyDM",
    message,
  });
}

function baseName(path) {
  return (path || "").split(/[\\/]/).pop();
}

function extensionOf(name) {
  const m = /\.([a-z0-9]{1,8})$/i.exec(name || "");
  return m ? m[1].toLowerCase() : "";
}

function nameFromUrl(url) {
  try {
    return decodeURIComponent(new URL(url).pathname.split("/").filter(Boolean).pop() || "");
  } catch {
    return "";
  }
}

// ------------------------------------------------------------------ 다운로드 가로채기

chrome.downloads.onCreated.addListener(async (item) => {
  const s = await getSettings();
  if (!s.enabled) return;
  if (item.state !== "in_progress") return;
  if (item.byExtensionId === chrome.runtime.id) return; // 우리가 크롬에 되돌려준 다운로드

  const url = item.finalUrl || item.url;
  if (!/^https?:/i.test(url)) return; // blob:, data: 주소는 앱에서 받을 수 없음

  const name = baseName(item.filename) || nameFromUrl(url);
  const skip = s.skipExts
    .split(/[\s,]+/)
    .map((e) => e.replace(/^\./, "").toLowerCase())
    .filter(Boolean);
  if (skip.length && skip.includes(extensionOf(name))) return;
  if (s.minSizeKB > 0 && item.totalBytes > 0 && item.totalBytes < s.minSizeKB * 1024) return;

  if (!(await isAppRunning(s.port))) {
    // 앱이 꺼져 있으면 켜 본다. 켤 수 없으면 크롬이 그대로 받게 둔다.
    if (!s.autoLaunch || !(await launchApp())) return;
    // 앱을 켜는 몇 초 사이에 크롬이 이미 다 받았으면 넘기지 않는다
    const [current] = await chrome.downloads.search({ id: item.id });
    if (!current || current.state !== "in_progress") return;
  }

  try {
    await chrome.downloads.cancel(item.id);
  } catch {}
  try {
    await chrome.downloads.erase({ id: item.id });
  } catch {}

  try {
    await sendToApp({ url, filename: baseName(item.filename), referrer: item.referrer || "" });
  } catch (e) {
    // 넘기지 못했으면 크롬으로 다시 받는다
    chrome.downloads.download({ url });
    notify(`${e.message} 크롬으로 다운로드합니다.`);
  }
});

// ------------------------------------------------------------------ 우클릭 메뉴

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "mydm-link", title: "MyDM으로 다운로드", contexts: ["link"] });
    chrome.contextMenus.create({
      id: "mydm-media",
      title: "MyDM으로 이 파일 다운로드",
      contexts: ["image", "video", "audio"],
    });
    chrome.contextMenus.create({
      id: "mydm-page",
      title: "MyDM으로 이 페이지 영상 받기",
      contexts: ["page", "video"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  const pageUrl = info.pageUrl || tab?.url || "";
  const url = info.linkUrl || info.srcUrl;
  try {
    // 페이지 메뉴, 또는 영상 주소가 blob: 인 경우(유튜브, HLS 플레이어) → 페이지 영상 받기
    if (info.menuItemId === "mydm-page" || (info.mediaType === "video" && !/^https?:/i.test(url || ""))) {
      await downloadVideo({ tabId: tab?.id ?? -1, tabUrl: pageUrl, title: tab?.title || "",
                            frameUrl: info.frameUrl, frameId: info.frameId });
      return;
    }
    if (!url || !/^https?:/i.test(url)) {
      notify("이 주소는 MyDM으로 받을 수 없습니다 (http/https 주소만 가능).");
      return;
    }
    await sendToApp({ url, referrer: pageUrl, media: /\.(m3u8|mpd)(\?|#|$)/i.test(url) });
  } catch (e) {
    notify(e.message);
  }
});

// ------------------------------------------------------------------ 미디어 · 스트림 감지

const MEDIA_EXT = /\.(mp4|webm|mkv|mov|avi|flv|m4v|wmv|mp3|m4a|aac|ogg|oga|opus|wav|flac)$/i;
const STREAM_EXT = /\.(m3u8|mpd)$/i;
const SEGMENT_EXT = /\.(ts|m4s|cmfv|cmfa)$/i;
const STREAM_TYPES = [
  "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl",
  "application/dash+xml", "video/vnd.mpeg.dash.mpd",
];
const SEGMENT_TYPES = ["video/mp2t", "video/iso.segment", "audio/iso.segment"];
// 이 사이트들은 페이지 주소를 yt-dlp에 넘기면 되고, content.js가 manifest로 이미 들어가 있다
const KNOWN_VIDEO_HOSTS = ["youtube.com", "youtu.be", "chzzk.naver.com", "tv.naver.com",
  "sooplive.co.kr", "afreecatv.com", "twitch.tv", "vimeo.com"];
const MIN_MEDIA_BYTES = 300 * 1024;

function hostMatches(url, hosts) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return hosts.some((h) => host === h || host.endsWith("." + h));
  } catch {
    return false;
  }
}

// HLS(m3u8) · DASH(mpd) 재생목록 분석: 마스터 여부, 최고 해상도, 길이, 라이브, DRM
function analyzePlaylist(text, baseUrl, dash) {
  const info = { master: false, height: 0, duration: 0, live: false, drm: false, variants: [] };
  const resolve = (u) => {
    try {
      info.variants.push(new URL(u, baseUrl).href);
    } catch {}
  };
  if (dash) {
    for (const m of text.matchAll(/\bheight="(\d+)"/g)) info.height = Math.max(info.height, Number(m[1]));
    const d = /mediaPresentationDuration="PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?"/.exec(text);
    if (d) info.duration = Number(d[1] || 0) * 3600 + Number(d[2] || 0) * 60 + parseFloat(d[3] || 0);
    info.live = /\btype="dynamic"/.test(text);
    info.drm = /<ContentProtection/i.test(text);
    info.master = true;
    return info;
  }
  const lines = text.split(/\r?\n/).map((l) => l.trim());
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.startsWith("#EXT-X-STREAM-INF")) {
      info.master = true;
      const r = /RESOLUTION=\d+x(\d+)/i.exec(line);
      if (r) info.height = Math.max(info.height, Number(r[1]));
      let j = i + 1;
      while (j < lines.length && (!lines[j] || lines[j].startsWith("#"))) j++;
      if (j < lines.length) resolve(lines[j]);
    } else if (line.startsWith("#EXT-X-MEDIA:") || line.startsWith("#EXT-X-I-FRAME-STREAM-INF")) {
      const u = /URI="([^"]+)"/.exec(line);
      if (u) resolve(u[1]);
    } else if (line.startsWith("#EXTINF:")) {
      info.duration += parseFloat(line.slice(8)) || 0;
    }
    if (/^#EXT-X-(SESSION-)?KEY:/.test(line) &&
        (/METHOD=SAMPLE-AES/i.test(line) || /KEYFORMAT="(com\.apple\.streamingkeydelivery|urn:uuid:)/i.test(line))) {
      info.drm = true;
    }
  }
  info.live = !info.master && text.includes("#EXTINF") && !text.includes("#EXT-X-ENDLIST");
  return info;
}

let storageChain = Promise.resolve();
function serialized(fn) {
  const p = storageChain.then(fn, fn);
  storageChain = p.catch(() => {});
  return p;
}

function setBadge(tabId, count) {
  chrome.action.setBadgeText({ tabId, text: count ? String(count) : "" }).catch(() => {});
  chrome.action.setBadgeBackgroundColor({ tabId, color: "#2563eb" }).catch(() => {});
}

async function getMediaList(tabId) {
  const key = `media_${tabId}`;
  return (await chrome.storage.session.get(key))[key] || [];
}

// fn(list) → 바뀐 목록 또는 null(변경 없음)
function updateMedia(tabId, fn) {
  return serialized(async () => {
    const next = fn(await getMediaList(tabId));
    if (!next) return false;
    while (next.length > 30) next.shift();
    await chrome.storage.session.set({ [`media_${tabId}`]: next });
    setBadge(tabId, next.length);
    return true;
  });
}

const seenStreams = new Set(); // 라이브 재생목록은 몇 초마다 다시 요청되므로 한 번만 분석
const injectedFrames = new Set();

function clearMedia(tabId) {
  for (const set of [seenStreams, injectedFrames]) {
    for (const k of [...set]) if (k.startsWith(`${tabId}|`)) set.delete(k);
  }
  return serialized(async () => {
    await chrome.storage.session.remove(`media_${tabId}`);
    setBadge(tabId, 0);
  });
}

// 유튜브 · 치지직 외의 사이트에서도 영상이 감지되면 영상 위에 다운로드 버튼을 띄운다
async function injectOverlay(tabId, frameId) {
  const key = `${tabId}|${frameId}`;
  if (injectedFrames.has(key)) return;
  injectedFrames.add(key);
  try {
    const tab = await chrome.tabs.get(tabId);
    if (hostMatches(tab.url || "", KNOWN_VIDEO_HOSTS)) return;
    const target = frameId >= 0 ? { tabId, frameIds: [frameId] } : { tabId, allFrames: true };
    await chrome.scripting.executeScript({ target, files: ["content.js"] });
  } catch {}
}

async function fetchPlaylist(url) {
  try {
    const res = await fetchWithTimeout(url, { credentials: "include" }, 5000);
    if (!res.ok) return null;
    const text = await res.text();
    return text.length > 5_000_000 ? null : text;
  } catch {
    return null;
  }
}

async function handleStream(d, dash, ctype) {
  const key = `${d.tabId}|${d.url}`;
  if (seenStreams.has(key)) return;
  seenStreams.add(key);
  const text = await fetchPlaylist(d.url);
  if (text && !dash && !text.includes("#EXTM3U")) return; // m3u8 형식이 아님
  const info = text ? analyzePlaylist(text, d.url, dash) : null;
  const added = await updateMedia(d.tabId, (list) => {
    if (list.some((m) => m.url === d.url)) return null;
    // 이미 감지한 마스터 재생목록의 화질별 하위 재생목록이면 따로 보여 주지 않는다
    if (list.some((m) => m.variants?.includes(d.url))) return null;
    const next = info?.master ? list.filter((m) => !info.variants.includes(m.url)) : list;
    next.push({
      url: d.url,
      kind: dash ? "dash" : "hls",
      mime: ctype,
      size: -1,
      time: Date.now(),
      frameId: d.frameId,
      frameUrl: d.documentUrl || "",
      master: info?.master ?? false,
      height: info?.height || 0,
      duration: Math.round(info?.duration || 0),
      live: info?.live ?? false,
      drm: info?.drm ?? false,
      variants: (info?.variants || []).slice(0, 60),
    });
    return next;
  });
  if (added) injectOverlay(d.tabId, d.frameId);
}

chrome.webRequest.onHeadersReceived.addListener(
  (d) => {
    if (d.tabId < 0 || d.statusCode >= 400) return;
    const headers = {};
    for (const h of d.responseHeaders || []) headers[h.name.toLowerCase()] = h.value || "";
    const ctype = (headers["content-type"] || "").toLowerCase().split(";")[0].trim();

    let path = "";
    try {
      path = new URL(d.url).pathname;
    } catch {
      return;
    }

    // HLS · DASH 재생목록 → 영상 전체로 받을 수 있음 (yt-dlp)
    if (STREAM_EXT.test(path) || STREAM_TYPES.includes(ctype)) {
      const dash = /\.mpd$/i.test(path) || ctype.includes("dash");
      handleStream(d, dash, ctype);
      return;
    }
    // 스트리밍 조각(.ts, .m4s)과 유튜브식 구간 요청은 파일 하나가 아니므로 제외
    if (SEGMENT_EXT.test(path) || SEGMENT_TYPES.includes(ctype) || /[?&]range=/i.test(d.url)) return;

    const isMedia =
      ctype.startsWith("video/") || ctype.startsWith("audio/") || (MEDIA_EXT.test(path) && !ctype.startsWith("text/"));
    if (!isMedia) return;

    let size = -1;
    const range = /\/(\d+)\s*$/.exec(headers["content-range"] || "");
    if (range) size = Number(range[1]);
    else if (/^\d+$/.test(headers["content-length"] || "")) size = Number(headers["content-length"]);
    if (size >= 0 && size < MIN_MEDIA_BYTES) return;

    updateMedia(d.tabId, (list) => {
      if (list.some((m) => m.url === d.url)) return null;
      list.push({ url: d.url, kind: "file", mime: ctype, size, time: Date.now(),
                  frameId: d.frameId, frameUrl: d.documentUrl || "" });
      return list;
    }).then((added) => added && injectOverlay(d.tabId, d.frameId));
  },
  { urls: ["<all_urls>"], types: ["media", "xmlhttprequest", "other", "object"] },
  ["responseHeaders"]
);

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading" && changeInfo.url) clearMedia(tabId);
});
chrome.tabs.onRemoved.addListener((tabId) => clearMedia(tabId));

// ------------------------------------------------------------------ 영상 받기 (버튼 · 팝업)

function pickBest(list, frameId) {
  if (!list.length) return null;
  const usable = list.filter((m) => !m.drm && !m.live);
  if (!usable.length) {
    throw new Error(list.some((m) => m.drm) ? "DRM으로 보호된 영상이라 받을 수 없습니다."
                                             : "진행 중인 라이브 방송은 받을 수 없습니다.");
  }
  const same = frameId === undefined ? [] : usable.filter((m) => m.frameId === frameId);
  const pool = same.length ? same : usable;
  const rank = (m) => (m.kind === "file" ? 1 : m.master ? 3 : 2);
  pool.sort((a, b) => rank(b) - rank(a) || (b.height || 0) - (a.height || 0) ||
                      (b.size || 0) - (a.size || 0) || b.time - a.time);
  return pool[0];
}

// 영상 위 버튼 · 팝업의 "이 페이지 영상 받기":
// 유튜브 같은 알려진 사이트는 페이지 주소를, 그 밖의 사이트는 감지된 스트림 중 가장 좋은 것을 보낸다.
async function downloadVideo({ tabId, tabUrl, title, frameUrl, frameId }) {
  const pageUrl = frameUrl || tabUrl;
  if (hostMatches(pageUrl, KNOWN_VIDEO_HOSTS)) return sendToApp({ url: pageUrl, media: true });
  if (hostMatches(tabUrl, KNOWN_VIDEO_HOSTS)) return sendToApp({ url: tabUrl, media: true });
  const best = pickBest(tabId >= 0 ? await getMediaList(tabId) : [], frameId);
  if (best) {
    const stream = best.kind !== "file";
    return sendToApp({
      url: best.url,
      media: stream,
      referrer: best.frameUrl || pageUrl,
      filename: stream ? title : "",
    });
  }
  return sendToApp({ url: tabUrl || pageUrl, media: true }); // 마지막 시도: yt-dlp가 페이지를 직접 분석
}

function reply(promise, sendResponse) {
  Promise.resolve()
    .then(() => promise())
    .then(() => sendResponse({ ok: true }))
    .catch((e) => sendResponse({ ok: false, error: e.message }));
  return true;
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  switch (msg?.type) {
    case "ping":
      getSettings()
        .then((s) => isAppRunning(s.port))
        .then((ok) => sendResponse({ ok }));
      return true;
    case "download-video": // content.js (영상 위 버튼)
      return reply(() => downloadVideo({
        tabId: sender.tab?.id ?? -1,
        tabUrl: sender.tab?.url || msg.url,
        title: sender.tab?.title || "",
        frameUrl: msg.url,
        frameId: sender.frameId,
      }), sendResponse);
    case "download-tab": // 팝업의 "이 페이지 영상 받기"
      return reply(() => downloadVideo({ tabId: msg.tabId, tabUrl: msg.url, title: msg.title || "" }), sendResponse);
    case "download-page":
      return reply(() => sendToApp({ url: msg.url, media: true }), sendResponse);
    case "download": // 팝업 목록의 개별 항목
      return reply(() => sendToApp({
        url: msg.url,
        referrer: msg.referrer || "",
        media: !!msg.media,
        filename: msg.filename || "",
      }), sendResponse);
    default:
      return false;
  }
});
