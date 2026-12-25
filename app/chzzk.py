"""치지직(CHZZK) 다시보기 직접 지원.

yt-dlp는 2026년 하반기부터 치지직 다시보기의 MPD를 읽지 못해(KeyError 'sourceURL') 받을 수 없다.
치지직 MPD에는 화질별 완성 MP4 파일 주소(BaseURL)가 들어 있으므로,
그 주소를 MyDM의 분할 다운로드로 바로 받는다. 방송 날짜도 여기서 얻는다.

주소에 붙은 서명은 하루쯤 지나면 만료되므로, 받기를 시작·재개할 때마다 새로 얻는다(stream_url).
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime

from downloader import DEFAULT_UA, TIMEOUT, probe

VIDEO_RE = re.compile(r"^https?://(?:m\.)?chzzk\.naver\.com/video/(\d+)", re.I)
API = "https://api.chzzk.naver.com/service/v3/videos/{}"
PLAYBACK = "https://apis.naver.com/neonplayer/vodplay/v1/playback/{}"
MPD_NS = "{urn:mpeg:dash:schema:mpd:2011}"
SITE = "CHZZK"

DATE_FORMATS = {           # 설정 값 → (strftime 형식, 예시)
    "dash": ("%Y-%m-%d", "2026-12-24"),
    "compact": ("%Y%m%d", "20261224"),
    "short": ("%y%m%d", "261224"),
}


class ChzzkError(Exception):
    pass


def video_no(url):
    m = VIDEO_RE.match((url or "").strip())
    return m.group(1) if m else None


def _naver_host(url):
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host == "naver.com" or host.endswith(".naver.com")


def _open(url, headers, accept=None):
    h = {"User-Agent": headers.get("User-Agent") or DEFAULT_UA, "Accept": accept or "application/json",
         "Referer": "https://chzzk.naver.com/"}
    # 로그인 쿠키(성인 · 구독 전용 영상용)는 네이버 주소에만 보낸다
    if headers.get("Cookie") and _naver_host(url):
        h["Cookie"] = headers["Cookie"]
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=TIMEOUT)


def fetch_meta(no, headers=None):
    headers = headers or {}
    try:
        with _open(API.format(no), headers) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise ChzzkError("영상을 찾을 수 없습니다. 삭제되었거나 주소가 잘못되었습니다.") from None
        raise ChzzkError(f"치지직 서버 오류 (HTTP {e.code})") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ChzzkError(f"치지직에 연결하지 못했습니다: {getattr(e, 'reason', e)}") from None
    meta = data.get("content") if isinstance(data, dict) else None
    if not meta:
        msg = (data or {}).get("message") if isinstance(data, dict) else None
        raise ChzzkError(msg or "영상 정보를 가져오지 못했습니다.")
    return meta


def broadcast_date(meta):
    """방송 다시보기는 방송을 시작한 날, 업로드 영상은 올린 날 (datetime 또는 None)."""
    for key in ("liveOpenDate", "publishDate"):
        value = meta.get(key)
        if value:
            try:
                return datetime.strptime(value[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
    return None


def format_date(dt, style):
    fmt = DATE_FORMATS.get(style, DATE_FORMATS["dash"])[0]
    return dt.strftime(fmt) if dt else ""


def _formats(meta, headers):
    """화질별 완성 MP4와 소리 파일 주소. 치지직이 MPD를 주지 않는 영상이면 None."""
    if meta.get("vodStatus") != "ABR_HLS" or not meta.get("videoId") or not meta.get("inKey"):
        return None
    query = urllib.parse.urlencode({"key": meta["inKey"], "env": "real", "lc": "ko_KR", "cpl": "ko_KR"})
    try:
        with _open(f"{PLAYBACK.format(meta['videoId'])}?{query}", headers, "application/dash+xml") as r:
            root = ET.fromstring(r.read())
    except (urllib.error.URLError, OSError, ET.ParseError):
        return None
    videos, audio = {}, None
    for aset in root.iter(MPD_NS + "AdaptationSet"):
        amime = aset.get("mimeType") or ""
        for rep in aset.findall(MPD_NS + "Representation"):
            mime = rep.get("mimeType") or amime
            base = rep.find(MPD_NS + "BaseURL")
            link = (base.text or "").strip() if base is not None else ""
            if not link.startswith("http") or rep.find(MPD_NS + "SegmentTemplate") is not None:
                continue
            codecs = rep.get("codecs") or ""
            bw = int(rep.get("bandwidth") or 0)
            if mime == "video/mp4" and rep.get("height") and "mp4a" in codecs:
                h = int(rep.get("height"))
                if h not in videos or bw > videos[h]["bandwidth"]:
                    videos[h] = {"height": h, "url": link, "bandwidth": bw}
            elif mime == "audio/mp4" and (audio is None or bw > audio["bandwidth"]):
                audio = {"url": link, "bandwidth": bw}
    if not videos:
        return None
    return {"videos": [videos[h] for h in sorted(videos, reverse=True)], "audio": audio}


def extract_info(url, headers=None):
    """AddDialog용 정보. media.summarize()와 같은 모양에 date, source를 더한다.

    source == "chzzk" 이면 MyDM이 직접 받고, None이면(치지직이 MPD를 주지 않는 옛 영상 등) yt-dlp로 넘긴다.
    """
    headers = headers or {}
    no = video_no(url)
    meta = fetch_meta(no, headers)
    if meta.get("adult") and not meta.get("inKey") and not meta.get("liveRewindPlaybackJson"):
        raise ChzzkError("연령 제한 영상입니다. 크롬에서 치지직에 로그인한 뒤 확장 프로그램으로 받아 주세요.")
    fmts = _formats(meta, headers)
    page = f"https://chzzk.naver.com/video/{no}"
    info = {
        "type": "video", "title": meta.get("videoTitle") or f"chzzk {no}", "site": SITE,
        "duration": meta.get("duration"), "uploader": (meta.get("channel") or {}).get("channelName"),
        "is_live": False, "heights": [], "size": None, "url": page,
        "date": broadcast_date(meta), "source": None,
    }
    if fmts:
        info["source"] = "chzzk"
        info["heights"] = [v["height"] for v in fmts["videos"]]
        info["has_audio"] = fmts["audio"] is not None
        try:
            info["size"] = probe(fmts["videos"][0]["url"])["total_size"]
        except Exception:  # noqa: BLE001 - 크기는 몰라도 받을 수 있다
            pass
    return info


def pick(fmts, quality):
    if quality == "audio-m4a" and fmts["audio"]:
        return fmts["audio"]["url"]
    videos = fmts["videos"]
    if quality and quality.isdigit():
        target = int(quality)
        fitting = [v for v in videos if v["height"] <= target]
        return (fitting[0] if fitting else videos[-1])["url"]
    return videos[0]["url"]


def stream_url(page_url, quality, headers=None):
    """받기 직전에 부르는 함수: 서명이 살아 있는 새 파일 주소."""
    headers = headers or {}
    no = video_no(page_url)
    if not no:
        raise ChzzkError("치지직 영상 주소가 아닙니다.")
    fmts = _formats(fetch_meta(no, headers), headers)
    if not fmts:
        raise ChzzkError("치지직이 영상 파일 주소를 주지 않았습니다. 잠시 후 다시 시도해 주세요.")
    return pick(fmts, quality)
