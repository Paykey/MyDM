"""동영상 사이트 다운로드 (yt-dlp 연동).

유튜브·치지직처럼 영상을 수백 개 조각(HLS/DASH)으로 보내는 사이트는 파일 하나를 받는 방식으로는
받을 수 없다. 이런 사이트는 yt-dlp로 받고, 영상과 음성이 따로 오면 FFmpeg로 합친다.
유튜브는 yt-dlp가 JavaScript 런타임(Deno 또는 Node.js)을 써야 모든 화질을 받을 수 있다.

필요한 프로그램은 MyDM/bin 폴더(포터블) 또는 PATH에서 찾는다.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import zipfile

from config import DATA_DIR, INSTALL_DIR

# 설치 버전은 사용자 폴더(%LOCALAPPDATA%\Programs\MyDM)에 설치되므로 bin에 쓸 수 있다
BIN_DIR = os.path.join(INSTALL_DIR, "bin")
TMP_DIR = os.path.join(DATA_DIR, "tmp")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
FFMPEG_URL = "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
DENO_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"

# 주소만 보고 "동영상 사이트"로 판단하는 호스트 (그 밖의 사이트도 yt-dlp가 지원하면 받을 수 있음)
MEDIA_HOSTS = (
    "youtube.com", "youtu.be", "youtube-nocookie.com",
    "chzzk.naver.com", "tv.naver.com",
    "sooplive.co.kr", "afreecatv.com",
    "twitch.tv", "vimeo.com", "dailymotion.com", "bilibili.com",
    "tiktok.com", "instagram.com", "soundcloud.com", "nicovideo.jp",
)
NO_COOKIE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
# HLS(.m3u8) · DASH(.mpd) 스트림: 조각 목록 파일이라 yt-dlp로 받아야 한다
STREAM_EXTS = (".m3u8", ".mpd")
STREAM_TYPES = {
    "application/vnd.apple.mpegurl", "application/x-mpegurl", "audio/mpegurl", "audio/x-mpegurl",
    "application/dash+xml", "video/vnd.mpeg.dash.mpd",
}

QUALITY_LABELS = {
    "best": "최고 화질",
    "audio-mp3": "오디오만 (MP3)",
    "audio-m4a": "오디오만 (M4A)",
}
DEFAULT_HEIGHTS = (2160, 1440, 1080, 720, 480, 360)
MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".opus", ".ogg", ".ts", ".flv", ".mov")

PROGRESS_TEMPLATE = ("download:MYDM|%(progress.status)s|%(progress.downloaded_bytes)s|"
                     "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(info.format_id)s")
_POSTPROCESS = re.compile(r"^\[(Merger|ExtractAudio|VideoConvertor|VideoRemuxer|Fixup\w*)\]")


class MediaError(Exception):
    pass


# ---------------------------------------------------------------- 도구 찾기

def _host(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _host_in(url, hosts):
    host = _host(url)
    return any(host == h or host.endswith("." + h) for h in hosts)


def is_media_url(url):
    return _host_in(url, MEDIA_HOSTS)


def is_stream_url(url):
    try:
        path = urllib.parse.urlsplit(url).path.lower()
    except ValueError:
        return False
    return path.endswith(STREAM_EXTS)


def find_tool(name):
    local = os.path.join(BIN_DIR, name + ".exe")
    if os.path.isfile(local):
        return local
    return shutil.which(name)


def ytdlp_command():
    path = find_tool("yt-dlp")
    return [path] if path else None


def available():
    return ytdlp_command() is not None


def component_status():
    """[(이름, 경로 또는 None, 설명)]"""
    deno, node = find_tool("deno"), find_tool("node")
    return [
        ("yt-dlp", find_tool("yt-dlp"), "동영상 주소 분석 · 다운로드 (필수)"),
        ("FFmpeg", find_tool("ffmpeg"), "영상과 음성 합치기, MP3 변환"),
        ("JavaScript 런타임", deno or node, "유튜브 고화질용 (Deno 또는 Node.js)"),
    ]


def _env():
    env = dict(os.environ)
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    return env


def _run(args, timeout):
    cmd = ytdlp_command()
    if not cmd:
        raise MediaError("yt-dlp가 설치되어 있지 않습니다.")
    try:
        r = subprocess.run(cmd + args, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, env=_env())
    except subprocess.TimeoutExpired:
        raise MediaError("영상 정보를 가져오는 데 시간이 너무 오래 걸립니다.") from None
    return r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


_help_cache = {}


def _supports(option):
    """설치된 yt-dlp가 해당 옵션을 아는지 (버전마다 다를 수 있음)."""
    cmd = ytdlp_command()
    key = (cmd[0] if cmd else None, os.path.getmtime(cmd[0]) if cmd and os.path.exists(cmd[0]) else 0)
    if key not in _help_cache:
        try:
            _help_cache[key] = _run(["--help"], 30)[1]
        except (MediaError, OSError):
            _help_cache[key] = ""
    return option in _help_cache[key]


def common_args():
    args = ["--ignore-config", "--encoding", "utf-8"]
    ffmpeg = find_tool("ffmpeg")
    if ffmpeg:
        args += ["--ffmpeg-location", os.path.dirname(ffmpeg)]
    if _supports("--js-runtimes"):
        deno, node = find_tool("deno"), find_tool("node")
        if deno:
            args += ["--js-runtimes", f"deno:{deno}"]
        elif node:
            args += ["--js-runtimes", f"node:{node}"]
    return args


def header_args(url, headers):
    """브라우저가 넘겨준 쿠키 · Referer · User-Agent를 yt-dlp에 전달한다.
    HLS 스트림은 Referer가 없으면 서버가 거부하는 경우가 많다.
    유튜브는 브라우저 정보를 넘기면 오히려 차단될 수 있어 yt-dlp 기본값을 쓴다."""
    if _host_in(url, NO_COOKIE_HOSTS):
        return []
    args = []
    for name in ("Cookie", "Referer", "User-Agent"):
        value = (headers or {}).get(name)
        if value:
            args += ["--add-headers", f"{name}:{value}"]
    return args


def _last_error(text):
    errors = [ln[6:].strip() for ln in text.splitlines() if ln.startswith("ERROR:")]
    msg = errors[-1] if errors else (text.strip().splitlines() or ["알 수 없는 오류"])[-1]
    msg = re.sub(r"^\[[\w:]+\]\s*[\w-]+:\s*", "", msg)
    if "Unsupported URL" in msg:
        return "이 주소에서 영상을 찾지 못했습니다."
    if "Sign in to confirm" in msg or "login" in msg.lower():
        return "로그인이 필요한 영상입니다: " + msg
    if "Private video" in msg:
        return "비공개 영상입니다."
    if "DRM" in msg:
        return "DRM으로 보호된 영상이라 받을 수 없습니다."
    if "HTTP Error 403" in msg:
        return "서버가 접근을 거부했습니다 (403). 영상이 재생 중인 페이지에서 확장 프로그램으로 다시 보내 보세요."
    return msg


# ---------------------------------------------------------------- 정보 가져오기

def _num(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def extract_info(url, headers=None, timeout=90):
    code, out, err = _run(common_args() + header_args(url, headers) +
                          ["-J", "--flat-playlist", "--no-playlist", "--no-warnings", url], timeout)
    if code != 0 or not out.strip():
        raise MediaError(_last_error(err or out))
    try:
        data = json.loads(out)
    except ValueError:
        raise MediaError("yt-dlp 응답을 해석하지 못했습니다.") from None
    return summarize(data, url)


def summarize(data, url):
    title = data.get("title") or data.get("id") or "video"
    site = data.get("extractor_key") or data.get("extractor") or ""
    if data.get("_type") == "playlist":
        entries = []
        for e in data.get("entries") or []:
            if not e:
                continue
            link = e.get("url") or e.get("webpage_url")
            if link and link.startswith("http"):
                entries.append({"url": link, "title": e.get("title") or e.get("id") or "video"})
        return {"type": "playlist", "title": title, "site": site, "entries": entries,
                "heights": list(DEFAULT_HEIGHTS), "url": data.get("webpage_url") or url}

    heights = sorted({f["height"] for f in data.get("formats") or []
                      if f.get("height") and f.get("vcodec") != "none"}, reverse=True)
    parts = data.get("requested_formats") or [data]
    sizes = [_num(p.get("filesize")) or _num(p.get("filesize_approx")) for p in parts]
    size = sum(sizes) if sizes and all(sizes) else None
    return {
        "type": "video", "title": title, "site": site,
        "duration": _num(data.get("duration")), "uploader": data.get("uploader") or data.get("channel"),
        "is_live": bool(data.get("is_live")), "heights": heights, "size": size,
        "url": data.get("webpage_url") or url,
    }


def quality_choices(info):
    """화질 목록 [(키, 표시 이름)]"""
    choices = [("best", QUALITY_LABELS["best"])]
    choices += [(str(h), f"{h}p") for h in (info.get("heights") or [])]
    if info.get("source") == "chzzk":
        # 치지직 직접 받기: 변환 없이 받을 수 있는 소리 파일(M4A)만 제공한다
        if info.get("has_audio"):
            choices.append(("audio-m4a", QUALITY_LABELS["audio-m4a"]))
        return choices
    choices += [("audio-mp3", QUALITY_LABELS["audio-mp3"]), ("audio-m4a", QUALITY_LABELS["audio-m4a"])]
    return choices


def quality_label(key):
    return QUALITY_LABELS.get(key) or f"{key}p"


def format_args(quality):
    """(yt-dlp 형식 옵션, 예상 확장자)"""
    if quality.startswith("audio-"):
        fmt = quality.split("-", 1)[1]
        return ["-f", "ba/b", "-x", "--audio-format", fmt, "--audio-quality", "0"], "." + fmt
    # 같은 해상도라면 어디서나 재생되는 H.264 + AAC를 고른다. 4K처럼 H.264가 없으면 VP9/AV1.
    res = "res" if quality == "best" else f"res:{quality}"
    return ["-f", "bv*+ba/b", "-S", f"{res},vcodec:h264,acodec:aac", "--merge-output-format", "mp4"], ".mp4"


def name_taken(folder, stem):
    for ext in MEDIA_EXTS:
        path = os.path.join(folder, stem + ext)
        if os.path.exists(path) or os.path.exists(path + ".part"):
            return True
    return False


# ---------------------------------------------------------------- 다운로드 실행

def _kill_tree(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
    else:
        proc.kill()


def _read_info_file(path):
    fmt, size, final = None, None, None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if line.startswith("B|"):
                    _, fmt, raw = (line.split("|", 2) + [""])[:3]
                    size = _num(raw)
                elif line.startswith("F|"):
                    final = line[2:]
    except OSError:
        pass
    return fmt, size, final


def run_download(d, limit_kb=0):
    """kind == "media" 인 Download를 받는다.
    완료되면 최종 파일 경로, 사용자가 멈추면 None을 돌려준다. 실패하면 MediaError."""
    cmd = ytdlp_command()
    if not cmd:
        raise MediaError("yt-dlp가 설치되어 있지 않습니다. 도구 > 동영상 구성요소에서 설치하세요.")
    extra = d.extra
    fmt_args, _ext = format_args(extra.get("quality", "best"))
    os.makedirs(TMP_DIR, exist_ok=True)
    info_file = os.path.join(TMP_DIR, f"media-{d.id}.txt")
    try:
        os.remove(info_file)
    except OSError:
        pass
    esc = info_file.replace("%", "%%")
    args = common_args() + header_args(d.url, d.headers) + fmt_args + [
        "--no-playlist", "--continue", "--no-mtime", "--newline", "--progress",
        "--progress-template", PROGRESS_TEMPLATE,
        "--print-to-file", "before_dl:B|%(format_id)s|%(filesize,filesize_approx)s", esc,
        "--print-to-file", "after_move:F|%(filepath)s", esc,
        "--concurrent-fragments", str(max(1, min(d.connections, 16))),
        "-P", d.save_dir, "-o", extra["stem"].replace("%", "%%") + ".%(ext)s",
    ]
    if limit_kb:
        args += ["--limit-rate", f"{int(limit_kb)}K"]
    args.append(d.url)

    proc = subprocess.Popen(cmd + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, env=_env())

    def watch():
        while proc.poll() is None:
            if d.stop_event.wait(0.3):
                _kill_tree(proc)
                return

    threading.Thread(target=watch, daemon=True).start()

    temp_files = list(extra.get("temp_files") or [])
    errors, tail = [], []
    finished = 0
    cur_fmt, cur_done, cur_total = None, 0, 0
    streams, est_total = None, None
    d.active_conns = 1
    d.phase = "준비 중"
    try:
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            tail = (tail + [line])[-5:]
            if line.startswith("MYDM|"):
                parts = (line.split("|") + [""] * 6)[:6]
                _, status, dl, total, estimate, fmt = parts
                if streams is None:
                    sel, est_total, _ = _read_info_file(info_file)
                    streams = sel.split("+") if sel else []
                if cur_fmt is not None and fmt != cur_fmt:
                    finished += cur_total or cur_done
                    cur_total = 0
                cur_fmt = fmt
                cur_done = _num(dl) or 0
                cur_total = _num(total) or _num(estimate) or cur_total
                n = len(streams or [])
                idx = streams.index(fmt) + 1 if streams and fmt in streams else 1
                d.phase = f"받는 중 ({idx}/{n})" if n > 1 else "받는 중"
                known = finished + max(cur_total, cur_done)
                d.set_media_progress(finished + cur_done, max(est_total or 0, known) or None)
            elif line.startswith("[download] Destination:"):
                path = line.split(":", 1)[1].strip()
                if path not in temp_files:
                    temp_files.append(path)
                    extra["temp_files"] = temp_files
            elif _POSTPROCESS.match(line):
                if line.startswith("[Merger]"):
                    d.phase = "합치는 중"
                elif line.startswith("[ExtractAudio]"):
                    d.phase = "변환 중"
                else:
                    d.phase = "마무리 중"
            elif line.startswith("ERROR:"):
                errors.append(line)
        proc.wait()
    finally:
        _kill_tree(proc)
        d.active_conns = 0

    if d.stop_event.is_set():
        return None
    if proc.returncode != 0:
        raise MediaError(_last_error("\n".join(errors or tail)))
    _, _, final = _read_info_file(info_file)
    try:
        os.remove(info_file)
    except OSError:
        pass
    if not final or not os.path.isfile(final):
        candidates = [os.path.join(d.save_dir, extra["stem"] + ext) for ext in MEDIA_EXTS]
        final = next((p for p in candidates if os.path.isfile(p)), None)
    if not final:
        raise MediaError("다운로드는 끝났지만 결과 파일을 찾지 못했습니다.")
    extra.pop("temp_files", None)
    return final


def cleanup(extra):
    """받다 만 영상의 임시 파일을 지운다."""
    for path in (extra or {}).get("temp_files") or []:
        for p in [path, path + ".part", path + ".ytdl"] + glob.glob(glob.escape(path) + ".part-Frag*"):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass


# ---------------------------------------------------------------- 구성요소 설치

def _download(url, dest, state, label):
    tmp = dest + ".download"
    req = urllib.request.Request(url, headers={"User-Agent": "MyDM"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            state.update(label=label, done=done, total=total)
    os.replace(tmp, dest)


def _extract(zip_path, names):
    with zipfile.ZipFile(zip_path) as z:
        for member in z.namelist():
            base = member.rsplit("/", 1)[-1]
            if base in names:
                with z.open(member) as src, open(os.path.join(BIN_DIR, base) + ".tmp", "wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(os.path.join(BIN_DIR, base) + ".tmp", os.path.join(BIN_DIR, base))
    os.remove(zip_path)


def install_components(state):
    """bin 폴더에 yt-dlp(항상 최신으로), 없으면 FFmpeg와 Deno를 받는다. state(dict)에 진행 상황을 기록."""
    os.makedirs(BIN_DIR, exist_ok=True)
    try:
        _download(YTDLP_URL, os.path.join(BIN_DIR, "yt-dlp.exe"), state, "yt-dlp")
        _help_cache.clear()
        if not find_tool("ffmpeg"):
            z = os.path.join(BIN_DIR, "ffmpeg.zip")
            _download(FFMPEG_URL, z, state, "FFmpeg")
            state.update(label="FFmpeg 압축 푸는 중", done=0, total=0)
            _extract(z, {"ffmpeg.exe", "ffprobe.exe"})
        if not find_tool("deno") and not find_tool("node"):
            z = os.path.join(BIN_DIR, "deno.zip")
            _download(DENO_URL, z, state, "Deno (JavaScript 런타임)")
            _extract(z, {"deno.exe"})
        state["result"] = "ok"
    except Exception as e:  # noqa: BLE001
        state["result"] = f"설치 실패: {e}"


def auto_update_ytdlp(max_age_days=7):
    """bin 폴더의 yt-dlp가 오래됐으면 백그라운드에서 스스로 업데이트한다 (사이트 변경 대응)."""
    path = os.path.join(BIN_DIR, "yt-dlp.exe")
    if not os.path.isfile(path) or time.time() - os.path.getmtime(path) < max_age_days * 86400:
        return

    def work():
        try:
            subprocess.run([path, "-U"], capture_output=True, timeout=300, stdin=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW)
            os.utime(path)
            _help_cache.clear()
        except (OSError, subprocess.SubprocessError):
            pass

    threading.Thread(target=work, daemon=True).start()
