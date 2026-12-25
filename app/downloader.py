"""다운로드 엔진: 다중 연결 분할 다운로드, 동적 구간 분할, 이어받기, 대기열, 속도 제한."""
import collections
import http.client
import json
import mimetypes
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CHUNK_SIZE = 64 * 1024
MIN_SPLIT = 1024 * 1024          # 이보다 작은 구간은 더 나누지 않음
MAX_RETRIES = 8
TIMEOUT = 30
PART_SUFFIX = ".mydm"            # 받는 중인 파일의 임시 확장자
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
PERMANENT_HTTP = {400, 401, 403, 404, 405, 410, 451}

STATUS_LABELS = {
    "queued": "대기 중",
    "downloading": "다운로드 중",
    "paused": "일시정지",
    "completed": "완료",
    "error": "오류",
}


class StopDownload(Exception):
    """사용자가 일시정지했을 때."""


class RangeNotSupported(Exception):
    """서버가 구간(Range) 요청을 거부했을 때."""


# ---------------------------------------------------------------- 유틸리티

def _host(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """다른 호스트로 리다이렉트되면 원래 사이트의 쿠키를 넘기지 않는다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and _host(newurl) != _host(req.full_url):
            new.remove_header("Cookie")
        return new


_opener = urllib.request.build_opener(_RedirectHandler())


def human_size(n):
    if n is None or n < 0:
        return "알 수 없음"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def human_time(sec):
    if sec is None or sec < 0 or sec != sec or sec == float("inf"):
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}시간 {m}분"
    if m:
        return f"{m}분 {s}초"
    return f"{s}초"


def normalize_url(url):
    """한글 등 ASCII가 아닌 문자가 들어간 주소를 퍼센트 인코딩한다."""
    url = (url or "").strip()
    if url.isascii():
        return url
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc
    if not netloc.isascii() and parts.hostname:
        netloc = parts.hostname.encode("idna").decode("ascii")
        if parts.port:
            netloc += f":{parts.port}"
    path = urllib.parse.quote(parts.path, safe="/%:@!$&'()*+,;=~")
    query = urllib.parse.quote(parts.query, safe="=&%/:?+,;@!$'()*~")
    return urllib.parse.urlunsplit((parts.scheme, netloc, path, query, ""))


_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}


def sanitize_filename(name):
    name = _INVALID_CHARS.sub("_", name or "").strip(" .")
    if not name:
        name = "download"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    if len(name) > 200:
        stem, ext = os.path.splitext(name)
        name = stem[: 200 - len(ext)] + ext
    return name


def _fix_encoding(text):
    # http.client는 헤더를 latin-1로 읽으므로 UTF-8/CP949 파일 이름이 깨져 보일 수 있다.
    try:
        raw = text.encode("latin-1")
    except UnicodeEncodeError:
        return text
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return text


def filename_from_cd(cd):
    """Content-Disposition 헤더에서 파일 이름을 꺼낸다."""
    if not cd:
        return None
    m = re.search(r"filename\*\s*=\s*([\w!#$&+.^`|~-]*)'[^']*'([^;]+)", cd, re.I)
    if m:
        value = m.group(2).strip().strip('"')
        try:
            return urllib.parse.unquote(value, encoding=m.group(1) or "utf-8", errors="replace")
        except LookupError:
            return urllib.parse.unquote(value)
    m = re.search(r'filename\s*=\s*"((?:[^"\\]|\\.)*)"', cd, re.I) or re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if m:
        name = _fix_encoding(m.group(1).strip())
        if "%" in name:
            name = urllib.parse.unquote(name)
        return name
    return None


def filename_from_url(url):
    path = urllib.parse.urlsplit(url).path
    name = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    return name or None


def _header_value(value):
    # http.client는 헤더를 latin-1로 보내므로, 그 밖의 문자는 UTF-8 바이트 그대로 보낸다.
    value = str(value).replace("\r", " ").replace("\n", " ")
    try:
        value.encode("latin-1")
        return value
    except UnicodeEncodeError:
        return value.encode("utf-8").decode("latin-1")


def build_headers(target_url, origin_url, extra, rng=None):
    headers = {
        "User-Agent": extra.get("User-Agent") or DEFAULT_UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if extra.get("Referer"):
        headers["Referer"] = extra["Referer"]
    # 쿠키는 브라우저가 넘겨준 원래 주소의 호스트에만 보낸다.
    if extra.get("Cookie") and _host(target_url) == _host(origin_url):
        headers["Cookie"] = extra["Cookie"]
    if rng is not None:
        headers["Range"] = f"bytes={rng[0]}-{rng[1]}"
    return {k: _header_value(v) for k, v in headers.items()}


def describe_error(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} {exc.reason}"
    if isinstance(exc, urllib.error.URLError):
        return f"연결 실패: {exc.reason}"
    if isinstance(exc, TimeoutError):
        return "응답 시간 초과"
    return str(exc) or exc.__class__.__name__


def probe(url, headers=None):
    """받기 전에 최종 주소, 크기, 이어받기 지원 여부, 파일 이름을 확인한다."""
    headers = headers or {}
    h = build_headers(url, url, headers, (0, 0))
    try:
        resp = _opener.open(urllib.request.Request(url, headers=h), timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            raise
        h.pop("Range", None)
        resp = _opener.open(urllib.request.Request(url, headers=h), timeout=TIMEOUT)
    with resp:
        final_url = resp.geturl()
        total, resumable = None, False
        if resp.status == 206:
            m = re.search(r"/(\d+)\s*$", resp.headers.get("Content-Range", ""))
            if m:
                total, resumable = int(m.group(1)), True
        else:
            cl = (resp.headers.get("Content-Length") or "").strip()
            if cl.isdigit():
                total = int(cl)
        ctype = resp.headers.get_content_type()
        name = (filename_from_cd(resp.headers.get("Content-Disposition"))
                or filename_from_url(final_url) or filename_from_url(url) or "download")
    if "." not in name and ctype and ctype not in ("application/octet-stream", "text/plain"):
        ext = mimetypes.guess_extension(ctype)
        if ext:
            name += ext
    return {
        "final_url": final_url,
        "total_size": total,
        "resumable": resumable,
        "filename": sanitize_filename(name),
        "content_type": ctype,
    }


class SpeedLimiter:
    """모든 다운로드가 함께 쓰는 속도 제한기(토큰 버킷)."""

    def __init__(self, kb=0):
        self._lock = threading.Lock()
        self.rate = 0
        self._allow = 0.0
        self._last = time.monotonic()
        self.set_kb(kb)

    def set_kb(self, kb):
        with self._lock:
            self.rate = max(0, int(kb or 0)) * 1024
            self._allow = 0.0
            self._last = time.monotonic()

    def chunk_size(self):
        rate = self.rate
        return CHUNK_SIZE if not rate else max(4096, min(CHUNK_SIZE, rate // 8))

    def consume(self, n, stop_event):
        with self._lock:
            rate = self.rate
            if rate <= 0:
                return
            now = time.monotonic()
            self._allow = min(float(rate), self._allow + (now - self._last) * rate)
            self._last = now
            self._allow -= n
            wait = -self._allow / rate if self._allow < 0 else 0
        if wait > 0:
            stop_event.wait(wait)


# ---------------------------------------------------------------- 다운로드 1건

class Download:
    def __init__(self, engine, rec):
        self.engine = engine
        self.id = rec["id"]
        self.url = rec["url"]
        self.final_url = rec.get("final_url")
        self.filename = rec.get("filename")
        self.save_dir = rec["save_dir"]
        self.total_size = rec.get("total_size")
        self.downloaded = rec.get("downloaded") or 0
        self.status = rec["status"]
        self.resumable = bool(rec.get("resumable"))
        self.segments = json.loads(rec.get("segments") or "[]")
        self.headers = json.loads(rec.get("headers") or "{}")
        self.connections = int(rec.get("connections") or 8)
        self.error = rec.get("error")
        self.created_at = rec.get("created_at") or time.time()
        self.finished_at = rec.get("finished_at")
        self.kind = rec.get("kind") or "file"         # "file" = 일반 파일, "media" = 동영상 사이트(yt-dlp)
        self.extra = json.loads(rec.get("extra") or "{}")
        self.phase = ""                                # 동영상: 받는 중 (1/2), 합치는 중 ...

        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.speed = 0.0
        self.samples = collections.deque(maxlen=8)
        self.active_conns = 0
        self.deleted = False

    # ---- 상태 조회
    @property
    def path(self):
        return os.path.join(self.save_dir, self.filename or "")

    @property
    def part_path(self):
        return self.path + PART_SUFFIX

    def done_bytes(self):
        with self.lock:
            if self.segments:
                return sum(s["pos"] - s["start"] for s in self.segments)
            return self.downloaded

    def to_record(self):
        done = self.done_bytes()
        with self.lock:
            segs = [{"start": s["start"], "end": s["end"], "pos": s["pos"]} for s in self.segments]
        return {
            "url": self.url, "final_url": self.final_url, "filename": self.filename,
            "save_dir": self.save_dir, "total_size": self.total_size, "downloaded": done,
            "status": self.status, "resumable": int(self.resumable), "segments": json.dumps(segs),
            "headers": json.dumps(self.headers), "connections": self.connections,
            "error": self.error, "created_at": self.created_at, "finished_at": self.finished_at,
            "kind": self.kind, "extra": json.dumps(self.extra, ensure_ascii=False),
        }

    def set_media_progress(self, done, total):
        with self.lock:
            self.downloaded = done
        self.total_size = total

    def cleanup_partial(self):
        """받다 만 임시 파일을 지운다."""
        if self.kind == "media":
            import media
            media.cleanup(self.extra)
        elif self.filename:
            _remove_quietly(self.part_path)

    def snapshot(self):
        done = self.done_bytes()
        with self.lock:
            segs = [(s["start"], s["end"], s["pos"]) for s in self.segments]
        total = self.total_size
        eta = None
        if self.status == "downloading" and self.speed > 0 and total:
            eta = max(0, total - done) / self.speed
        return {
            "id": self.id, "url": self.url, "filename": self.filename, "save_dir": self.save_dir,
            "path": self.path if self.filename else "", "total": total, "done": done,
            "status": self.status, "stopping": self.status == "downloading" and self.stop_event.is_set(),
            "speed": self.speed, "eta": eta, "error": self.error, "resumable": self.resumable,
            "segments": segs, "connections": self.connections, "active_conns": self.active_conns,
            "created_at": self.created_at, "finished_at": self.finished_at,
            "kind": self.kind, "phase": self.phase if self.status == "downloading" else "",
            "quality": self.extra.get("quality"),
        }

    # ---- 실행
    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.error = None
        self.status = "downloading"
        self.samples.clear()
        self.speed = 0.0
        self.thread = threading.Thread(target=self._run, name=f"download-{self.id}", daemon=True)
        self.thread.start()

    def _run(self):
        try:
            if self.kind == "media":
                self._run_media()
                return
            if self.extra.get("source") == "chzzk":
                self._refresh_chzzk()
            if not self.final_url:
                info = probe(self.url, self.headers)
                self.final_url = info["final_url"]
                self.total_size = info["total_size"]
                self.resumable = info["resumable"]
                if not self.filename:
                    self.filename = info["filename"]
                self.engine._assign_path(self)
            if self.stop_event.is_set():
                raise StopDownload
            if self.resumable and self.total_size:
                self._run_segmented()
            else:
                self._run_single()
            self.engine._finalize(self)
            self.status = "completed"
        except StopDownload:
            self.status = "paused"
        except Exception as e:  # noqa: BLE001 - 어떤 오류든 기록에 남긴다
            self.status = "error"
            self.error = describe_error(e)
        finally:
            self.speed = 0.0
            self.active_conns = 0
            self.phase = ""
            if self.deleted:
                self.cleanup_partial()
            else:
                self.engine._persist(self)
            self.engine._on_finished(self)

    # ---- 치지직 다시보기: 파일 주소의 서명이 만료되므로 시작할 때마다 새로 얻는다
    def _refresh_chzzk(self):
        import chzzk
        fresh = chzzk.stream_url(self.url, self.extra.get("quality"), self.headers)
        if self.stop_event.is_set():
            raise StopDownload
        no_cookie = {k: v for k, v in self.headers.items() if k != "Cookie"}   # 쿠키는 영상 서버로 보내지 않는다
        info = probe(fresh, no_cookie)
        if self.total_size and info["total_size"] != self.total_size:
            # 치지직이 파일을 다시 인코딩했으면 받던 조각은 쓸 수 없다
            with self.lock:
                self.segments = []
                self.downloaded = 0
            _remove_quietly(self.part_path)
        self.final_url = info["final_url"]
        self.total_size = info["total_size"]
        self.resumable = info["resumable"]

    # ---- 동영상 사이트 (yt-dlp)
    def _run_media(self):
        import media
        final = media.run_download(self, self.engine.settings["speed_limit_kb"])
        if final is None:
            raise StopDownload
        size = os.path.getsize(final)
        self.save_dir, self.filename = os.path.dirname(final), os.path.basename(final)
        with self.lock:
            self.downloaded = size
        self.total_size = size
        self.resumable = True
        self.finished_at = time.time()
        self.status = "completed"

    # ---- 분할 다운로드
    def _initial_segments(self, total):
        n = max(1, min(self.connections, total // MIN_SPLIT or 1))
        size = total // n
        segs = []
        for i in range(n):
            start = i * size
            end = total - 1 if i == n - 1 else (i + 1) * size - 1
            segs.append({"start": start, "end": end, "pos": start, "busy": False})
        return segs

    def _run_segmented(self):
        total = self.total_size
        part = self.part_path
        part_ok = os.path.exists(part) and os.path.getsize(part) == total
        if not part_ok or not self.segments:
            with self.lock:
                self.segments = self._initial_segments(total)
            with open(part, "wb") as f:
                f.truncate(total)
        with self.lock:
            for s in self.segments:
                s["busy"] = False

        errors = []
        workers = [threading.Thread(target=self._worker, args=(errors,), daemon=True)
                   for _ in range(max(1, min(self.connections, 32)))]
        for w in workers:
            w.start()
        for w in workers:
            w.join()

        if errors:
            if isinstance(errors[0], RangeNotSupported):
                # 중간에 서버가 구간 요청을 거부하면 처음부터 단일 연결로 받는다.
                self.resumable = False
                with self.lock:
                    self.segments = []
                self.stop_event.clear()
                self._run_single()
                return
            raise errors[0]
        if self.stop_event.is_set():
            raise StopDownload
        with self.lock:
            if any(s["pos"] <= s["end"] for s in self.segments):
                raise RuntimeError("일부 구간을 받지 못했습니다.")

    def _worker(self, errors):
        try:
            while not self.stop_event.is_set():
                seg = self._claim_segment()
                if seg is None:
                    return
                try:
                    self._fetch_segment(seg)
                finally:
                    with self.lock:
                        seg["busy"] = False
        except Exception as e:  # noqa: BLE001
            errors.append(e)
            self.stop_event.set()

    def _claim_segment(self):
        with self.lock:
            for s in self.segments:
                if not s.get("busy") and s["pos"] <= s["end"]:
                    s["busy"] = True
                    return s
            # 남은 일이 없으면, 진행 중인 구간 중 가장 많이 남은 것을 반으로 나눠 가져간다.
            best, best_rem = None, 0
            for s in self.segments:
                rem = s["end"] - s["pos"] + 1
                if s.get("busy") and rem > best_rem:
                    best, best_rem = s, rem
            if best is not None and best_rem >= 2 * MIN_SPLIT:
                mid = best["pos"] + best_rem // 2
                new = {"start": mid, "end": best["end"], "pos": mid, "busy": True}
                best["end"] = mid - 1
                self.segments.insert(self.segments.index(best) + 1, new)
                return new
        return None

    def _fetch_segment(self, seg):
        attempt = 0
        last_error = None
        while not self.stop_event.is_set():
            with self.lock:
                start, end = seg["pos"], seg["end"]
            if start > end:
                return
            try:
                req = urllib.request.Request(
                    self.final_url, headers=build_headers(self.final_url, self.url, self.headers, (start, end)))
                with _opener.open(req, timeout=TIMEOUT) as resp:
                    if resp.status != 206:
                        raise RangeNotSupported("서버가 분할 다운로드를 거부했습니다.")
                    m = re.match(r"bytes\s+(\d+)-", resp.headers.get("Content-Range", ""))
                    if m and int(m.group(1)) != start:
                        raise RangeNotSupported("서버가 잘못된 구간을 보냈습니다.")
                    with self.lock:
                        self.active_conns += 1
                    try:
                        with open(self.part_path, "r+b") as f:
                            f.seek(start)
                            while not self.stop_event.is_set():
                                data = resp.read(self.engine.limiter.chunk_size())
                                if not data:
                                    break
                                with self.lock:
                                    allowed = seg["end"] - seg["pos"] + 1
                                if allowed <= 0:
                                    break
                                if len(data) > allowed:
                                    data = data[:allowed]
                                f.write(data)
                                with self.lock:
                                    seg["pos"] += len(data)
                                attempt = 0
                                self.engine.limiter.consume(len(data), self.stop_event)
                                if len(data) == allowed:
                                    break
                    finally:
                        with self.lock:
                            self.active_conns -= 1
                with self.lock:
                    if seg["pos"] > seg["end"]:
                        return
                if self.stop_event.is_set():
                    return
                last_error = ConnectionError("서버가 연결을 일찍 끊었습니다.")
            except RangeNotSupported:
                raise
            except urllib.error.HTTPError as e:
                if e.code in PERMANENT_HTTP:
                    raise
                last_error = e
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                last_error = e
            attempt += 1
            if attempt > MAX_RETRIES:
                raise last_error
            self.stop_event.wait(min(2 ** attempt, 20))

    # ---- 단일 연결 다운로드 (이어받기 미지원 서버)
    def _run_single(self):
        attempt = 0
        target = self.final_url or self.url
        with self.lock:
            self.segments = []
        while True:
            with self.lock:
                self.downloaded = 0
            try:
                req = urllib.request.Request(target, headers=build_headers(target, self.url, self.headers))
                with _opener.open(req, timeout=TIMEOUT) as resp, open(self.part_path, "wb") as f:
                    if self.total_size is None:
                        cl = (resp.headers.get("Content-Length") or "").strip()
                        if cl.isdigit():
                            self.total_size = int(cl)
                    self.active_conns = 1
                    while not self.stop_event.is_set():
                        data = resp.read(self.engine.limiter.chunk_size())
                        if not data:
                            break
                        f.write(data)
                        with self.lock:
                            self.downloaded += len(data)
                        self.engine.limiter.consume(len(data), self.stop_event)
                self.active_conns = 0
                if self.stop_event.is_set():
                    raise StopDownload
                if self.total_size is not None and self.downloaded < self.total_size:
                    raise http.client.IncompleteRead(b"", self.total_size - self.downloaded)
                if self.total_size is None:
                    self.total_size = self.downloaded
                return
            except StopDownload:
                raise
            except urllib.error.HTTPError as e:
                if e.code in PERMANENT_HTTP:
                    raise
                err = e
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                err = e
            self.active_conns = 0
            attempt += 1
            if attempt > MAX_RETRIES:
                raise err
            self.stop_event.wait(min(2 ** attempt, 20))
            if self.stop_event.is_set():
                raise StopDownload


def _remove_quietly(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------- 엔진

class DownloadEngine:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings
        self.limiter = SpeedLimiter(settings["speed_limit_kb"])
        self.lock = threading.RLock()
        self.items = {}
        self.events = queue.Queue()     # (status, id) - 화면에 완료/오류 알림용
        self._wake = threading.Event()
        self._running = True

        for rec in db.all():
            if rec["status"] in ("downloading", "queued"):
                rec["status"] = "paused"    # 앱을 다시 켜면 자동으로 시작하지 않는다
                db.update(rec["id"], {"status": "paused"})
            self.items[rec["id"]] = Download(self, rec)

        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()

    # ---- 조회
    def snapshots(self):
        with self.lock:
            items = list(self.items.values())
        return [d.snapshot() for d in items]

    def get(self, did):
        with self.lock:
            return self.items.get(did)

    def _get_many(self, ids):
        with self.lock:
            return [self.items[i] for i in ids if i in self.items]

    # ---- 명령
    def add(self, url, filename=None, save_dir=None, headers=None, connections=None,
            start=True, probe_info=None, kind="file", media_options=None, extra=None):
        """media_options (kind="media"): {"quality": "best"|"1080"|"audio-mp3"..., "title": ..., "size": ...}
        extra (kind="file"): 기록에 함께 남길 정보. {"source": "chzzk", "quality": ...}이면 치지직 다시보기."""
        url = normalize_url(url)
        rec = {
            "url": url,
            "filename": sanitize_filename(filename) if filename else None,
            "save_dir": save_dir or self.settings["download_dir"],
            "status": "queued" if start else "paused",
            "headers": json.dumps({k: v for k, v in (headers or {}).items() if v}),
            "connections": int(connections or self.settings["connections"]),
            "created_at": time.time(),
            "downloaded": 0,
            "resumable": 0,
            "kind": kind,
        }
        if extra:
            rec["extra"] = json.dumps(extra, ensure_ascii=False)
            if extra.get("size"):
                rec["total_size"] = extra["size"]
        if kind == "media":
            return self._add_media(rec, filename, media_options or {})
        if probe_info:
            rec["final_url"] = probe_info["final_url"]
            rec["total_size"] = probe_info["total_size"]
            rec["resumable"] = int(probe_info["resumable"])
            if not rec["filename"]:
                rec["filename"] = probe_info["filename"]
        rec["id"] = self.db.insert(rec)
        d = Download(self, rec)
        with self.lock:
            self.items[d.id] = d
        if d.filename:
            self._assign_path(d)
        self._wake.set()
        return d

    def _add_media(self, rec, filename, options):
        import media
        quality = options.get("quality") or "best"
        _, ext = media.format_args(quality)
        stem = sanitize_filename(filename or options.get("title") or "video")
        for e in media.MEDIA_EXTS:     # 사용자가 확장자까지 적었으면 떼어낸다
            if stem.lower().endswith(e):
                stem = stem[: -len(e)] or "video"
                break
        stem = stem[:150]
        with self.lock:
            os.makedirs(rec["save_dir"], exist_ok=True)
            folder = os.path.normcase(os.path.abspath(rec["save_dir"]))
            used = {o.extra.get("stem", "").lower() for o in self.items.values()
                    if o.kind == "media" and o.status != "completed"
                    and os.path.normcase(os.path.abspath(o.save_dir)) == folder}
            cand, i = stem, 1
            while media.name_taken(rec["save_dir"], cand) or cand.lower() in used:
                cand = f"{stem} ({i})"
                i += 1
            rec["filename"] = cand + ext
            rec["final_url"] = rec["url"]
            rec["resumable"] = 1
            rec["total_size"] = options.get("size")
            rec["extra"] = json.dumps({"quality": quality, "title": options.get("title") or cand, "stem": cand},
                                      ensure_ascii=False)
            rec["id"] = self.db.insert(rec)
            d = Download(self, rec)
            self.items[d.id] = d
        self._wake.set()
        return d

    def resume(self, ids):
        for d in self._get_many(ids):
            if d.status in ("paused", "error"):
                d.status = "queued"
                d.error = None
                self._persist(d)
        self._wake.set()

    def pause(self, ids):
        for d in self._get_many(ids):
            if d.status == "downloading":
                d.stop_event.set()
            elif d.status == "queued":
                d.status = "paused"
                self._persist(d)

    def redownload(self, did):
        d = self.get(did)
        if d is None:
            return None
        if d.kind == "media":
            return self.add(d.url, filename=d.extra.get("title"), save_dir=d.save_dir, headers=d.headers,
                            connections=d.connections, kind="media",
                            media_options={"quality": d.extra.get("quality"), "title": d.extra.get("title")})
        return self.add(d.url, filename=d.filename, save_dir=d.save_dir, headers=d.headers,
                        connections=d.connections, extra=d.extra or None)

    def delete(self, ids, delete_files=False, trash=None):
        """기록에서 지운다. 받다 만 임시 파일은 항상 지우고, 완료된 파일은 delete_files일 때만 지운다."""
        with self.lock:
            removed = [self.items.pop(i) for i in ids if i in self.items]
        self.db.delete([d.id for d in removed])
        failed = []
        for d in removed:
            d.deleted = True
            if d.thread and d.thread.is_alive():
                d.stop_event.set()      # 스레드가 끝나면서 임시 파일을 지운다
            elif d.status != "completed":
                d.cleanup_partial()
            if delete_files and d.status == "completed" and d.filename and os.path.isfile(d.path):
                try:
                    (trash or os.remove)(d.path)
                except OSError:
                    failed.append(d.path)
        return failed

    def set_speed_limit(self, kb):
        self.limiter.set_kb(kb)

    def shutdown(self):
        self._running = False
        self._wake.set()
        with self.lock:
            items = list(self.items.values())
        running = [d for d in items if d.thread and d.thread.is_alive()]
        for d in running:
            d.stop_event.set()
        for d in running:
            d.thread.join(timeout=5)
        for d in items:
            if d.status in ("downloading", "queued"):
                d.status = "paused"
            self._persist(d)

    # ---- 내부
    def _persist(self, d):
        if not d.deleted:
            self.db.update(d.id, d.to_record())

    def _on_finished(self, d):
        if not d.deleted:
            self.events.put((d.status, d.id))
        self._wake.set()

    def _unique_name(self, d, check_part=True):
        folder = os.path.normcase(os.path.abspath(d.save_dir))
        taken = {
            (os.path.normcase(os.path.abspath(o.save_dir)), (o.filename or "").lower())
            for o in self.items.values()
            if o is not d and o.status != "completed" and o.filename
        }
        name = sanitize_filename(d.filename)
        stem, ext = os.path.splitext(name)
        cand, i = name, 1
        while True:
            full = os.path.join(d.save_dir, cand)
            busy = os.path.exists(full) or (check_part and os.path.exists(full + PART_SUFFIX))
            if not busy and (folder, cand.lower()) not in taken:
                return cand
            cand = f"{stem} ({i}){ext}"
            i += 1

    def _assign_path(self, d):
        with self.lock:
            os.makedirs(d.save_dir, exist_ok=True)
            d.filename = self._unique_name(d)
        self._persist(d)

    def _finalize(self, d):
        part = d.part_path
        d.downloaded = d.done_bytes()
        with self.lock:
            if os.path.exists(d.path):
                d.filename = self._unique_name(d, check_part=False)
            target = d.path
        for i in range(10):     # 백신 프로그램이 잠깐 파일을 잡고 있을 수 있다
            try:
                os.replace(part, target)
                break
            except PermissionError:
                if i == 9:
                    raise
                time.sleep(0.3)
        with d.lock:
            d.segments = []
        if d.total_size is None:
            d.total_size = d.downloaded
        d.finished_at = time.time()

    def _loop(self):
        last_persist = 0.0
        while self._running:
            self._wake.wait(0.5)
            self._wake.clear()
            if not self._running:
                break
            now = time.monotonic()
            with self.lock:
                items = list(self.items.values())
            slots = int(self.settings["max_concurrent"]) - sum(1 for d in items if d.status == "downloading")
            for d in items:
                if slots <= 0:
                    break
                if d.status == "queued":
                    d.start()
                    slots -= 1
            for d in items:
                if d.status == "downloading":
                    done = d.done_bytes()
                    d.samples.append((now, done))
                    t0, b0 = d.samples[0]
                    d.speed = (done - b0) / (now - t0) if now > t0 else 0.0
            if now - last_persist >= 2:
                last_persist = now
                for d in items:
                    if d.status == "downloading":
                        self._persist(d)
