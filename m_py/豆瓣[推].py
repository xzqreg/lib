# -*- coding: utf-8 -*-
#!/usr/bin/python
# 以原可用 Douban 脚本为骨架，合并解密自 20260808163114spider_decrypted.jar 的
# Douban 爬虫逻辑（分类/榜单 tid 与 frodo 接口分支）。保留 TVBox 认可的返回结构。
import sys
import json
import re
import base64
import gzip
import hashlib
import http.cookiejar
import os
import time
import threading
import difflib
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from urllib.parse import quote, urlencode
sys.path.append('..')
try:
    from base.spider import Spider
except Exception:
    # 桌面/测试环境兜底；安卓4 APK 会走 base.spider
    class Spider(object):
        def init(self, extend=""):
            pass
        def fetch(self, url, headers=None, timeout=8000):
            import requests
            return requests.get(url, headers=headers or {}, timeout=max(1, float(timeout) / 1000.0))
        def getDependence(self):
            return []
        def searchContentPage(self, *args, **kwargs):
            return self.searchContent(*args, **kwargs)
        def destroy(self):
            return None

# 全部分组: key -> (接口路径, 数据key)。已在 2026-08-08 联网逐一验证。
GROUPS = {
    "hot_gaia": ("movie/hot_gaia", "items"),
    "tv_hot": ("subject_collection/tv_hot/items", "subject_collection_items"),
    "tv_animation": ("subject_collection/tv_animation/items", "subject_collection_items"),
    "anime_hot": ("subject_collection/tv_animation/items", "subject_collection_items"),
    "show_hot": ("subject_collection/show_hot/items", "subject_collection_items"),
    "movie": ("movie/recommend", "items"),
    "tv": ("tv/recommend", "items"),
    "movie_real_time_hotest": ("subject_collection/movie_real_time_hotest/items", "subject_collection_items"),
    "movie_weekly_best": ("subject_collection/movie_weekly_best/items", "subject_collection_items"),
    "movie_top250": ("subject_collection/movie_top250/items", "subject_collection_items"),
    "tv_real_time_hotest": ("subject_collection/tv_real_time_hotest/items", "subject_collection_items"),
    "tv_chinese_best_weekly": ("subject_collection/tv_chinese_best_weekly/items", "subject_collection_items"),
    "tv_global_best_weekly": ("subject_collection/tv_global_best_weekly/items", "subject_collection_items"),
    "show_chinese_best_weekly": ("subject_collection/show_chinese_best_weekly/items", "subject_collection_items"),
    "show_global_best_weekly": ("subject_collection/show_global_best_weekly/items", "subject_collection_items"),
}
DOUBAN_API = "https://frodo.douban.com/api/v2"
API_KEY = "0ac44ae016490db2204ce0a042db2916"
USER_AGENT = "Mozilla/5.0 (Windows NT 6.1; WOW64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/53.0.2785.143 Safari/537.36 MicroMessenger/7.0.9.501 NetType/WIFI MiniProgramEnv/Windows WindowsWechat"
REFERER = "https://servicewechat.com/wx2f9b06c1de1ccfca/84/page-frame.html"
PIC_SUFFIX = '@Referer=https://api.douban.com/@User-Agent=Mozilla/5.0%20(Windows%20NT%2010.0;%20Win64;%20x64)%20AppleWebKit/537.36%20(KHTML,%20like%20Gecko)%20Chrome/122.0.0.0%20Safari/537.36'
TODAY = date.today().isoformat()


MOBILE_UA = ("Mozilla/5.0 (Linux; Android 11; M2007J3SC Build/RKQ1.200826.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/77.0.3865.120 "
             "MQQBrowser/6.2 TBS/045714 Mobile Safari/537.36")

PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "uc-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 "
         "Safari/537.36 Channel/pckk_other_ch")

VIDEO_EXT = ('.mp4', '.mkv', '.ts', '.iso', '.rmvb', '.avi', '.mov', '.mpeg', '.mpg',
             '.wmv', '.3gp', '.asf', '.m4v', '.flv', '.vob', '.strm', '.tp', '.f4v',
             '.webm', '.m2ts', '.ogv')

def _is_video_name(name):
    return str(name or "").lower().endswith(VIDEO_EXT)

AUDIO_EXT = ('.m4a', '.mp3', '.aac', '.flac', '.wav', '.ogg', '.ape', '.wma',
             '.m4b', '.opus', '.amr', '.alac', '.mid', '.mka')

def _is_audio_name(name):
    return str(name or "").lower().endswith(AUDIO_EXT)

def _is_iso_name(name):
    return str(name or "").lower().endswith(".iso")

def _is_unplayable_name(name):
    return _is_audio_name(name) or _is_iso_name(name)


# ===================== 网盘免扫集成 (UC / 夸克 / 移动云盘) =====================
PAN_RES = [
    ("UC", re.compile(r"https?://drive\.uc\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("夸克", re.compile(r"https?://pan\.quark\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("移动云盘", re.compile(r"https?://yun\.139\.com/(?:shareweb/#?/?w?/i/|sharewap/#?/?m?/i\?)[A-Za-z0-9]+")),
]
FREE_KINDS = ("UC", "夸克", "移动云盘")

def _free_kind(u):
    for name, rx in PAN_RES:
        if name in FREE_KINDS and rx.search(u or ""):
            return name
    return ""


class _Resp:
    def __init__(self, status, headers, body, url=""):
        self.status_code = status
        self.headers = headers or {}
        self.content = body or b""
        self.url = url
        self.encoding = "utf-8"

    @property
    def text(self):
        return self.content.decode(self.encoding or "utf-8", "ignore")

    def json(self):
        return json.loads(self.text)

    def iter_content(self, n=32768):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def close(self):
        pass

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class _Session:
    """带 cookie 的 urllib 会话；接口对齐 requests 的 get/post/head 子集。"""

    def __init__(self):
        self.headers = {}
        self.cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies))
        self._opener_nr = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies), _NoRedirect())

    def _req(self, method, url, headers=None, params=None, data=None, json_body=None,
             timeout=10, allow_redirects=True, stream=False):
        if isinstance(timeout, (tuple, list)):
            timeout = timeout[-1]
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        h = dict(self.headers)
        h.update(headers or {})
        body = None
        if json_body is not None:
            body = json.dumps(json_body).encode()
            h.setdefault("Content-Type", "application/json; charset=utf-8")
        elif data is not None:
            if isinstance(data, dict):
                body = urlencode(data).encode()
                h.setdefault("Content-Type", "application/x-www-form-urlencoded")
            elif isinstance(data, str):
                body = data.encode()
            else:
                body = data
        h.setdefault("Accept-Encoding", "gzip")
        req = urllib.request.Request(url, data=body, headers=h, method=method)
        opener = self._opener if allow_redirects else self._opener_nr
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read()
                status, hdrs, final = r.status, dict(r.headers.items()), r.geturl()
        except urllib.error.HTTPError as e:
            raw = e.read() if e.fp else b""
            status, hdrs, final = e.code, dict(e.headers.items()) if e.headers else {}, url
        if (hdrs.get("Content-Encoding") or hdrs.get("content-encoding") or "") == "gzip" and raw:
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return _Resp(status, hdrs, raw, final)

    def get(self, url, **kw):
        return self._req("GET", url, **kw)

    def post(self, url, json=None, **kw):
        return self._req("POST", url, json_body=json, **kw)

    def head(self, url, **kw):
        kw.setdefault("allow_redirects", True)
        return self._req("HEAD", url, **kw)

class _RequestsShim:
    Session = _Session

    def get(self, url, **kw):
        return _Session().get(url, **kw)

    def post(self, url, **kw):
        return _Session().post(url, **kw)


try:
    import requests
except Exception:
    requests = _RequestsShim()


def make_session(ua=MOBILE_UA):
    s = requests.Session()
    try:
        s.headers.update({"User-Agent": ua})
    except Exception:
        pass
    return s

def http_get(session, url, timeout=8, headers=None, binary=False):
    r = session.get(url, timeout=timeout, headers=headers or {})
    r.encoding = "utf-8"
    return r.content if binary else r.text

class UCDrive:
    PC_API = "https://pc-api.uc.cn/1/clouddrive"
    OPEN_API = "https://open-api-drive.uc.cn"
    SHARE_RE = re.compile(r"https?://drive\.uc\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")

    def __init__(self, cookie=""):
        self.cookie = cookie
        self._stoken_cache = {}
        self._machine_code = None

    def _headers_common(self):
        return {"Referer": "https://drive.uc.cn", "Cookie": self.cookie or "", "User-Agent": PC_UA}

    def _headers_anon(self):
        return {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://drive.uc.cn"}

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = requests.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        text = self._post_json(url, body, self._headers_common())
        data = json.loads(text)
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=UCBrowser&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            r = requests.get(url, headers=self._headers_common(), timeout=10)
            r.encoding = "utf-8"
            data = r.json()
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and (it.get("category") in (1, 2)
                                         or _is_video_name(it.get("file_name"))):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    def download_url_anon(self, pwd_id, fid, fid_token):
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id,
                "stoken": stoken, "speedup_session": ""}
        url = f"{self.PC_API}/file/download?pr=UCBrowser&fr=wechat"
        text = self._post_json(url, body, self._headers_anon())
        data = json.loads(text)
        arr = data.get("data") or []
        if not arr:
            return ""
        return arr[0].get("download_url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers_anon()}
        return {"parse": 0, "url": dl,
                "header": {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": dl + "\\"}}

    def stream_alive(self, dl, timeout=6):
        if not dl:
            return False
        try:
            r = requests.get(dl, headers={"User-Agent": PC_UA, "Accept-Encoding": "identity",
                                          "Referer": dl + "\\", "Range": "bytes=0-0"},
                             stream=True, timeout=timeout)
            ok = r.status_code in (200, 206)
            r.close()
            return ok
        except Exception:
            return False

class QuarkDrive:
    PC_API = "https://drive-pc.quark.cn/1/clouddrive"
    SHARE_RE = re.compile(r"https?://pan\.quark\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")
    DL_PR = "pc"

    def __init__(self, cookie=""):
        self.cookie = cookie
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})
        self._stoken_cache = {}

    def _headers(self):
        h = {"Referer": "https://pan.quark.cn", "User-Agent": PC_UA}
        if self.cookie:
            h["Cookie"] = self.cookie
        return h

    def cookie_header(self):
        parts = []
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                parts += ["%s=%s" % (k, v) for k, v in ck.items()]
            else:
                for c in ck:
                    parts.append("%s=%s" % (c.name, c.value))
        except Exception:
            pass
        if self.cookie:
            parts.append(self.cookie)
        return "; ".join(parts)

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = self.session.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        try:
            text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}, ""
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=ucpro&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            try:
                r = self.session.get(url, headers=self._headers(), timeout=10)
                r.encoding = "utf-8"
                data = r.json()
            except Exception:
                break
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and (it.get("category") in (1, 2)
                                         or _is_video_name(it.get("file_name"))):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    def _warm_session(self, pwd_id, stoken):
        names = set()
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                names = set(ck.keys())
            else:
                names = {c.name for c in ck}
        except Exception:
            pass
        if "__pugs" in names:
            return
        try:
            self._walk(pwd_id, stoken, "0", [], depth=0, limit=1)
        except Exception:
            pass

    def download_info(self, pwd_id, fid, fid_token):
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        anonymous = not self.cookie
        if not anonymous:
            self._warm_session(pwd_id, stoken)
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id,
                "stoken": stoken, "speedup_session": ""}
        fr = "wechat" if anonymous else "pc"
        url = f"{self.PC_API}/file/download?pr={self.DL_PR}&fr={fr}"
        try:
            if anonymous:
                hdrs = self._headers()
                hdrs["Content-Type"] = "application/json; charset=utf-8"
                resp = requests.post(url, json=body, headers=hdrs, timeout=20)
                resp.encoding = "utf-8"
                text = resp.text
            else:
                text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}
        arr = data.get("data") or []
        if not arr:
            return {}
        it = arr[0]
        return {"url": it.get("download_url", "") or "",
                "size": int(it.get("size") or 0),
                "name": it.get("file_name", "")}

    def download_url_anon(self, pwd_id, fid, fid_token):
        return self.download_info(pwd_id, fid, fid_token).get("url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers()}
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://pan.quark.cn"}
        if self.cookie:
            ck = self.cookie_header()
            if ck:
                h["Cookie"] = ck
        return {"parse": 0, "url": dl, "header": h}

    def stream_alive(self, dl, timeout=6):
        if not dl:
            return False
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn", "Range": "bytes=0-0"}
        if self.cookie:
            ck = self.cookie_header()
            if ck:
                h["Cookie"] = ck
        try:
            try:
                getter = self.session if self.cookie else requests
                r = getter.get(dl, headers=h, stream=True, timeout=timeout)
            except TypeError:
                r = getter.get(dl, headers=h, timeout=timeout)
            ok = r.status_code in (200, 206)
            try:
                r.close()
            except Exception:
                pass
            return ok
        except Exception:
            return False


def _aes_xt(a):
    a <<= 1
    return (a ^ 0x1b) & 0xff if a & 0x100 else a

def _aes_gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = _aes_xt(a)
        b >>= 1
    return r

def _aes_gpow(a, n):
    r = 1
    while n:
        if n & 1:
            r = _aes_gmul(r, a)
        a = _aes_gmul(a, a)
        n >>= 1
    return r

def _mk_sbox():
    box = [0] * 256
    for i in range(256):
        x = _aes_gpow(i, 254) if i else 0
        s = x
        for _ in range(4):
            x = ((x << 1) | (x >> 7)) & 0xff
            s ^= x
        box[i] = s ^ 0x63
    return box

_SBOX = _mk_sbox()
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36]


def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x11b) & 0xFF
    return a

def _mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r

def _expand_key(key):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[x] for x in t]
            t[0] ^= _RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[x] for x in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w, nr

def _encrypt_block(block, w, nr):
    s = [list(block[i::4]) for i in range(4)]
    for c in range(4):
        for r in range(4):
            s[r][c] ^= w[c][r]
    for rnd in range(1, nr + 1):
        for r in range(4):
            for c in range(4):
                s[r][c] = _SBOX[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]        # 正向 ShiftRows: 左旋 r
        if rnd != nr:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _mul(a[0],2) ^ _mul(a[1],3) ^ a[2] ^ a[3]
                s[1][c] = a[0] ^ _mul(a[1],2) ^ _mul(a[2],3) ^ a[3]
                s[2][c] = a[0] ^ a[1] ^ _mul(a[2],2) ^ _mul(a[3],3)
                s[3][c] = _mul(a[0],3) ^ a[1] ^ a[2] ^ _mul(a[3],2)
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[4 * rnd + c][r]
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)

def _decrypt_block(block, w, nr):
    s = [list(block[i::4]) for i in range(4)]
    for c in range(4):
        for r in range(4):
            s[r][c] ^= w[4 * nr + c][r]
    for rnd in range(nr - 1, -1, -1):
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]
        for r in range(4):
            for c in range(4):
                s[r][c] = _INV_SBOX[s[r][c]]
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[4 * rnd + c][r]
        if rnd:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _mul(a[0],14) ^ _mul(a[1],11) ^ _mul(a[2],13) ^ _mul(a[3],9)
                s[1][c] = _mul(a[0],9)  ^ _mul(a[1],14) ^ _mul(a[2],11) ^ _mul(a[3],13)
                s[2][c] = _mul(a[0],13) ^ _mul(a[1],9)  ^ _mul(a[2],14) ^ _mul(a[3],11)
                s[3][c] = _mul(a[0],11) ^ _mul(a[1],13) ^ _mul(a[2],9) ^ _mul(a[3],14)
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)

class _AESEngine(object):
    MODE_ECB = 1
    MODE_CBC = 2

    def __init__(self, key, mode, iv=None):
        if isinstance(key, str):
            key = key.encode('utf-8')
        self.mode = mode
        self.iv = iv or b'\x00' * 16
        if isinstance(self.iv, str):
            self.iv = self.iv.encode('utf-8')
        self.w, self.nr = _expand_key(key)

    def encrypt(self, data):
        if isinstance(data, str):
            data = data.encode('utf-8')
        if self.mode == _AESEngine.MODE_ECB:
            out = bytearray()
            for i in range(0, len(data), 16):
                out += _encrypt_block(data[i:i + 16], self.w, self.nr)
            return bytes(out)
        out = bytearray()
        prev = self.iv
        for i in range(0, len(data), 16):
            blk = bytes(a ^ b for a, b in zip(data[i:i + 16], prev))
            enc = _encrypt_block(blk, self.w, self.nr)
            out += enc
            prev = enc
        return bytes(out)

    def decrypt(self, data):
        if isinstance(data, str):
            data = data.encode('utf-8')
        if self.mode == _AESEngine.MODE_ECB:
            out = bytearray()
            for i in range(0, len(data), 16):
                out += _decrypt_block(data[i:i + 16], self.w, self.nr)
            return bytes(out)
        out = bytearray()
        prev = self.iv
        for i in range(0, len(data), 16):
            blk = data[i:i + 16]
            dec = _decrypt_block(blk, self.w, self.nr)
            out += bytes(a ^ b for a, b in zip(dec, prev))
            prev = blk
        return bytes(out)

class AES(object):
    MODE_ECB = _AESEngine.MODE_ECB
    MODE_CBC = _AESEngine.MODE_CBC
    block_size = 16

    def __init__(self, key, mode, iv=None):
        self._e = _AESEngine(key, mode, iv)

    @classmethod
    def new(cls, key, mode, iv=None):
        return cls(key, mode, iv)

    def encrypt(self, data):
        return self._e.encrypt(data)

    def decrypt(self, data):
        return self._e.decrypt(data)

def _aes_cbc_encrypt_b64(key, iv, raw):
    n = 16 - len(raw) % 16
    raw = raw + bytes([n]) * n
    ct = AES.new(key, AES.MODE_CBC, iv).encrypt(raw)
    import base64 as _b64
    return _b64.b64encode(iv + ct).decode()

def _aes_cbc_decrypt_b64(key, text):
    import base64 as _b64
    blob = _b64.b64decode(text.strip())
    pt = AES.new(key, AES.MODE_CBC, blob[:16]).decrypt(blob[16:])
    n = pt[-1]
    if 1 <= n <= 16 and pt[-n:] == bytes([n]) * n:
        pt = pt[:-n]
    return pt.decode("utf-8", "replace")


try:
    from Crypto.Cipher import AES as AES  # noqa: F811
except Exception:
    pass


class YidongDrive:
    # 兼容两种分享链接:
    #   网页版 yun.139.com/shareweb/#/w/i/<id>
    #   手机版 yun.139.com/sharewap/#/m/i?<id>   <- 用户从 App 复制出来的多是这种
    SHARE_RE = re.compile(
        r"yun\.139\.com/(?:shareweb/#?/?w?/i/|sharewap/#?/?m?/i\?)([A-Za-z0-9]+)")
    BASE = "https://share-kd-njs.yun.139.com/yun-share"
    KEY = b"PVGDwmcvfs1uV3d1"
    _HEADERS = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "X-Deviceinfo": ("||9|12.27.0|firefox|140.0|12b780037221ab547c682223327dc9cd"
                         "||linux unknow|1920X526|zh-CN|||"),
        "hcy-cool-flag": "1", "CMS-DEVICE": "default", "x-m4c-caller": "PC",
        "X-Yun-Api-Version": "v1",
        "Origin": "https://yun.139.com", "Referer": "https://yun.139.com/",
    }

    def __init__(self):
        self._sess = requests.Session()
        self._sess.trust_env = False

    def _post(self, path, payload, timeout=25):
        import os as _os
        import json as _json
        raw = _json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        iv = _os.urandom(16)
        body = _aes_cbc_encrypt_b64(self.KEY, iv, raw).encode()
        last = None
        for _ in range(3):
            try:
                r = self._sess.post(self.BASE + path, data=body, headers=self._HEADERS, timeout=timeout)
                txt = getattr(r, "text", "") or ""
                try:
                    return True, _json.loads(_aes_cbc_decrypt_b64(self.KEY, txt))
                except Exception:
                    return False, {"raw": txt[:200]}
            except Exception as e:
                last = e
        return False, {"raw": "%s: %s" % (type(last).__name__, last)}

    def _general(self, link_id):
        return self._post("/richlifeApp/devapp/IOutLink/getOutLinkGeneral",
                           {"getOutLinkGeneralReq": {"linkID": link_id, "account": "", "pCaID": "root"}})

    def _list(self, link_id, p_ca_id="", timeout=25, passwd=""):
        req = {"account": "", "linkID": link_id, "pCaID": p_ca_id or "root"}
        if passwd:                      # 带提取码的分享：passwd 字段传码（实测字段名就是 passwd）
            req["passwd"] = passwd
        return self._post("/richlifeApp/devapp/IOutLink/getOutLinkInfoV6",
                           {"getOutLinkInfoReq": req}, timeout=timeout)

    def _content(self, link_id, content_id, timeout=25):
        return self._post("/richlifeApp/devapp/IOutLink/getContentInfoFromOutLink",
                           {"getContentInfoFromOutLinkReq": {"account": "", "linkID": link_id,
                                                             "contentId": content_id}}, timeout=timeout)

    @staticmethod
    def _ok(d):
        return isinstance(d, dict) and str(d.get("resultCode")) == "0"

    def list_videos(self, share_url, limit=0, code=None, depth=4, timeout=25):
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        if not code:
            mp = re.search(r"[?&]pwd=([A-Za-z0-9]+)", share_url or "")
            if mp:
                code = mp.group(1)
        link_id = m.group(1)
        out, files, frontier = [], [], [""]
        for _ in range(max(1, depth)):           # 最多下钻 depth 层
            nxt = []
            lock = threading.Lock()

            def work(pid):
                try:
                    ok, d = self._list(link_id, pid, timeout=timeout, passwd=code or "")
                except Exception:
                    return
                if not ok or not self._ok(d):
                    return
                data = d.get("data") or {}
                with lock:
                    files.extend(data.get("coLst") or [])
                    nxt.extend([c.get("caID") for c in (data.get("caLst") or [])[:3]
                                if c.get("caID")])

            ths = []
            for pid in frontier:
                th = threading.Thread(target=work, args=(pid,))
                th.daemon = True
                th.start()
                ths.append(th)
            deadline = time.time() + timeout + 2
            for th in ths:
                th.join(max(0, deadline - time.time()))
            if limit and len(files) >= limit:
                break
            if not nxt:
                break
            frontier = nxt[:8]
        res = []
        for f in files:
            name = f.get("coName") or f.get("coID")
            suf = str(f.get("coSuffix") or "").lower()
            # 分享里常混着封面图/字幕等非视频文件(实测有 .jpg), 播放器选中
            # 后会报"未返回播放地址"。有后缀就按视频后缀白名单过滤,
            # 没后缀的保留(可能是无扩展名的视频)。
            if suf and not _is_video_name("x." + suf):
                continue
            res.append({"file_name": name,
                        "fid": f.get("coID"), "size": f.get("coSize"),
                        "link_id": link_id, "suffix": f.get("coSuffix")})
            if limit and len(res) >= limit:
                break
        return res

    def _force_hq(self, url, timeout=15):
        u = str(url or "")
        if ".m3u8" not in u:
            return u
        try:
            r = self._sess.get(u, headers={"User-Agent": self._HEADERS["User-Agent"],
                                           "Referer": "https://yun.139.com/"}, timeout=timeout)
            txt = r.text or ""
        except Exception:
            return u
        if "#EXT-X-STREAM-INF" not in txt:
            return u                       # 不是主清单，直接播
        best, best_area = None, -1
        lines = [l.strip() for l in txt.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF"):
                mres = re.search(r"RESOLUTION=(\d+)x(\d+)", l)
                if i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                    w = int(mres.group(1)) if mres else 0
                    h = int(mres.group(2)) if mres else 0
                    if w * h > best_area:
                        best_area, best = w * h, lines[i + 1]
        if not best:
            return u
        from urllib.parse import urljoin
        child = urljoin(u, best)
        if "?" not in best and "?" in u:   # 子清单相对路径不带 query 时带上主清单时效 sign
            child += "?" + u.split("?", 1)[1]
        return child

    def play(self, fid, link_id, code=None, timeout=25):
        ok, d = self._content(link_id, fid, timeout=timeout)
        if not ok or not self._ok(d):
            return {"parse": 0, "msg": "移动云盘直链获取失败（分享可能已失效）"}
        ci = (d.get("data") or {}).get("contentInfo") or {}
        url = ci.get("presentHURL") or ci.get("presentURL") or ci.get("presentLURL")
        if not url:
            return {"parse": 0, "msg": "移动云盘未返回播放地址（可能非视频或需登录）"}
        url = self._force_hq(url)
        return {"parse": 0, "url": url, "header": {"User-Agent": self._HEADERS["User-Agent"]}}

_EP_PREFIX = {"UC": "U", "夸克": "Q", "小飞机": "F", "蓝奏": "L", "移动云盘": "Y", "115": "H"}

def _ep_encode(kind, item):
    payload = {k: item.get(k, "") for k in
               ("fid", "pwd_id", "share_fid_token", "link_id", "host", "file_name",
                "stoken", "passcode", "link", "cache_key", "url")}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    return _EP_PREFIX[kind] + "~" + base64.urlsafe_b64encode(raw).decode().rstrip("=")

def _ep_decode(play_id):
    kind = {v: k for k, v in _EP_PREFIX.items()}.get(play_id[:1])
    if not kind or play_id[1:2] != "~":
        return "", {}
    raw = play_id[2:]
    raw += "=" * (-len(raw) % 4)
    try:
        return kind, json.loads(base64.urlsafe_b64decode(raw).decode())
    except Exception:
        return "", {}

_CN_NUM = {"零":0,"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9}

def _cn2int(t):
    t=(t or "").strip()
    if not t: return None
    if t.isdigit(): return int(t)
    if "十" in t:
        a,_,b=t.partition("十")
        return (_CN_NUM.get(a,1) if a else 1)*10+(_CN_NUM.get(b,0) if b else 0)
    if "百" in t:
        a,_,b=t.partition("百")
        return (_CN_NUM.get(a,1) if a else 1)*100+(_cn2int(b) or 0)
    return _CN_NUM.get(t)

_EP_PATTERNS = [
    re.compile(r"[Ss](\d{1,2})[Ee](\d{1,3})"),
    re.compile(r"第\s*(\d{1,3}|[零一二两三四五六七八九十百]+)\s*[季部]"),
    re.compile(r"第\s*(\d{1,3}|[零一二两三四五六七八九十百]+)\s*[集期话回]"),
    re.compile(r"\b[Ee][Pp]?\s*0*(\d{1,3})\b"),
    re.compile(r"\[(\d{1,3})\]"),
    re.compile(r"(?:^|[\s._\-\(（【~#+、,，:：|丨｜│·•])0*(\d{1,3})(?:[\s._\-\)）】~#+、,，:：|丨｜│·•]|$)"),
]

def _ep_num(fname):
    """文件名 -> (季, 集)；解析不到集返回 (季, None)。"""
    base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "")
    m = _EP_PATTERNS[0].search(base)
    if m:
        return int(m.group(1)), int(m.group(2))
    season = 1
    m = _EP_PATTERNS[1].search(base)
    if m:
        season = _cn2int(m.group(1)) or 1
        base = base[:m.start()] + " " + base[m.end():]
    for rx in _EP_PATTERNS[2:]:
        m = rx.search(base)
        if m:
            n = _cn2int(m.group(1))
            if n and 0 < n < 1000:
                return season, n
    return season, None

def _ep_priority(items):
    nums = []
    for it in items or []:
        _, ep = _ep_num(it.get("file_name", ""))
        if ep is not None:
            nums.append(ep)
    if not nums:
        return 1
    return 2 if 1 in nums else 0

def _line_starts_ep1(items):
    nums = []
    for it in items or []:
        ep = it.get("_ep")
        if ep is None:
            _, ep = _ep_num(it.get("file_name", ""))
        if ep is not None:
            nums.append(int(ep))
    return (not nums) or (min(nums) == 1)

def _line_ok(items, expected=0):
    nums = []
    for it in items or []:
        ep = it.get("_ep")
        if ep is None:
            _, ep = _ep_num(it.get("file_name", ""))
        if ep is not None:
            try:
                nums.append(int(ep))
            except Exception:
                pass
    if not nums:
        return not expected
    return min(nums) == 1

def _max_ep_in_lines(lines):
    mx = 0
    for ln in lines or []:
        for it in ln.get("items") or []:
            _, ep = _ep_num(it.get("file_name", ""))
            if ep is not None:
                try:
                    mx = max(mx, int(ep))
                except Exception:
                    pass
    return mx

def _max_line_items(lines):
    n = 0
    for ln in lines or []:
        try:
            items = ln.get("items") or []
            eps = set()
            rest = 0
            for it in items:
                _, ep = _ep_num(it.get("file_name", ""))
                if ep is None:
                    rest += 1
                else:
                    eps.add(ep)
            n = max(n, (len(eps) + rest) if eps else len(items))
        except Exception:
            pass
    return n

def _sort_eps(items):
    """按季/集排序；同集多文件（多画质/重复）只留最大的；无集号的排最后。"""
    best, rest, seen_fid = {}, [], set()
    for it in items or []:
        fid = it.get("fid") or it.get("link_id") or ""
        if fid and fid in seen_fid:
            continue
        if fid:
            seen_fid.add(fid)
        season, ep = _ep_num(it.get("file_name", ""))
        it["_season"], it["_ep"] = season, ep
        if ep is None:
            rest.append(it)
            continue
        key = (season, ep)
        cur = best.get(key)
        if cur is None or int(it.get("size") or 0) > int(cur.get("size") or 0):
            best[key] = it
    numbered = [best[k] for k in sorted(best)]
    rest.sort(key=lambda x: (x.get("file_name") or ""))
    # 无集号里与已编号同名、以及跨分享重复的片头片尾等去掉
    names = {(x.get("file_name") or "") for x in numbered}
    rest2 = []
    for x in rest:
        nm = x.get("file_name") or ""
        if nm in names:
            continue
        names.add(nm)
        rest2.append(x)
    return numbered + rest2

def _ep_name(fname, idx, size=0, season=1, ep=None):
    base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip()
    if ep is None:
        season, ep = _ep_num(fname)
    if ep is not None:
        name = ("S%02d" % season if season and season > 1 else "") + "第%02d集" % ep
    elif re.search(r"[一-鿿]", base) and len(base) <= 24:
        name = base
    else:
        name = base[:20] or ("第%02d集" % idx)
    q = re.search(r"2160p|1080p|720p|[48][Kk]", base, re.I)
    parts = []
    if q:
        parts.append("4K" if q.group(0).lower() == "2160p" else q.group(0))
    try:
        sz = int(size or 0)
    except Exception:
        sz = 0
    if sz >= 1073741824:
        parts.append("%.1fG" % (sz / 1073741824))
    elif sz > 0:
        parts.append("%.0fM" % (sz / 1048576))
    ext = re.search(r"\.([a-zA-Z0-9]{2,4})$", (fname or "").strip())
    if ext:
        parts.append(ext.group(1).upper())
    if parts:
        name += "·".join(parts)
    return name.replace("$", " ").replace("#", " ").strip()


# ===================== 网盘聚合搜索 + 缓存 =====================
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX = 300

def _cache_get(key):
    try:
        with _CACHE_LOCK:
            ent = _CACHE.get(key)
            if not ent:
                return None
            val, exp = ent
            if exp and exp < time.time():
                _CACHE.pop(key, None)
                return None
            return val
    except Exception:
        return None

def _cache_set(key, val, ttl):
    try:
        with _CACHE_LOCK:
            if len(_CACHE) >= _CACHE_MAX:
                try:
                    _CACHE.pop(next(iter(_CACHE)))
                except Exception:
                    pass
            _CACHE[key] = (val, time.time() + ttl)
    except Exception:
        pass

def _cache_del(key):
    try:
        with _CACHE_LOCK:
            _CACHE.pop(key, None)
    except Exception:
        pass

# 持久化网盘缓存：手机优先 /sdcard/Download，安卓4电视只读时自动回退
_DISK_CACHE_PATHS = (
    "/sdcard/Download/豆瓣网盘缓存.json",
    "/data/data/com.fongmi.android.tv/files/豆瓣网盘缓存.json",
    "/data/data/com.fongmi.android.tv/cache/豆瓣网盘缓存.json",
    "/storage/emulated/0/Download/豆瓣网盘缓存.json",
)
_DISK_CACHE_LOCK = threading.Lock()
_DISK_CACHE = {"path": "", "data": None}
_DISK_CACHE_MAX = 100 * 1024 * 1024

def _disk_load():
    try:
        with _DISK_CACHE_LOCK:
            if _DISK_CACHE.get("data") is not None:
                return _DISK_CACHE["data"]
            data = None
            for path in _DISK_CACHE_PATHS:
                try:
                    if os.path.getsize(path) >= _DISK_CACHE_MAX:
                        try:
                            os.remove(path)
                        except Exception:
                            pass
                        continue
                    with open(path, "r", encoding="utf-8") as f:
                        v = json.load(f)
                    if isinstance(v, dict) and isinstance(v.get("titles"), dict):
                        data = v
                        _DISK_CACHE["path"] = path
                        break
                except Exception:
                    continue
            if data is None:
                data = {"version": 1, "titles": {}}
            _DISK_CACHE["data"] = data
            return data
    except Exception:
        return {"version": 1, "titles": {}}

def _disk_save(data):
    try:
        with _DISK_CACHE_LOCK:
            _DISK_CACHE["data"] = data
            paths = []
            if _DISK_CACHE.get("path"):
                paths.append(_DISK_CACHE["path"])
            for p in _DISK_CACHE_PATHS:
                if p not in paths:
                    paths.append(p)
            for path in paths:
                try:
                    d = os.path.dirname(path)
                    if d and not os.path.isdir(d):
                        os.makedirs(d)
                    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                    if len(raw.encode("utf-8")) >= _DISK_CACHE_MAX:
                        try:
                            os.remove(path)
                        except Exception:
                            pass
                        _DISK_CACHE["data"] = {"version": 1, "titles": {}}
                        _DISK_CACHE["path"] = ""
                        return ""
                    tmp = path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.write(raw)
                    try:
                        os.chmod(tmp, 0o666)
                    except Exception:
                        pass
                    os.replace(tmp, path)
                    try:
                        os.chmod(path, 0o666)
                    except Exception:
                        pass
                    _DISK_CACHE["path"] = path
                    return path
                except Exception:
                    continue
            return ""
    except Exception:
        return ""

def _disk_title(vid):
    try:
        data = _disk_load()
        ent = (data.get("titles") or {}).get(str(vid))
        if not isinstance(ent, dict):
            return []
        # 旧版合并线路会把不同分享画质混在一起，直接忽略并重新生成
        if ent.get("v") != 3 and any((ln.get("source") or "") == "合并"
                                     for ln in (ent.get("lines") or []) if isinstance(ln, dict)):
            return []
        out = []
        for ln in ent.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            items = [it for it in (ln.get("items") or [])
                     if not _is_unplayable_name(it.get("file_name"))]
            if not items or not _line_starts_ep1(items):
                continue
            out.append({"kind": ln.get("kind") or "", "source": ln.get("source") or "",
                        "url": ln.get("url") or "", "title": ln.get("title") or "",
                        "items": items})
        return out
    except Exception:
        return []

def _disk_need_refresh(vid):
    try:
        data = _disk_load()
        ent = (data.get("titles") or {}).get(str(vid))
        return bool(isinstance(ent, dict) and ent.get("need_refresh"))
    except Exception:
        return False

def _disk_has_max(vid):
    try:
        data = _disk_load()
        ent = (data.get("titles") or {}).get(str(vid))
        return bool(isinstance(ent, dict) and ent.get("max_ep") == 2)
    except Exception:
        return False

def _disk_updated(vid):
    try:
        data = _disk_load()
        ent = (data.get("titles") or {}).get(str(vid))
        if isinstance(ent, dict):
            return float(ent.get("updated") or 0)
    except Exception:
        pass
    return 0

def _disk_bad(vid):
    try:
        data = _disk_load()
        ent = (data.get("titles") or {}).get(str(vid))
        if isinstance(ent, dict):
            return ent.get("bad") or []
    except Exception:
        pass
    return []

def _disk_save_title(vid, title, year, bests, max_done=False):
    try:
        if not bests:
            return
        data = _disk_load()
        titles = data.setdefault("titles", {})
        old = titles.get(str(vid)) if isinstance(titles.get(str(vid)), dict) else {}
        bad = old.get("bad") or []
        bad_keys = set()
        for b in bad:
            if isinstance(b, dict):
                bad_keys.add(((b.get("kind") or ""), (b.get("url") or "")))
        lines = []
        for r in bests:
            kind = r.get("kind") or ""
            url = r.get("url") or ""
            if (kind, url) in bad_keys:
                continue
            items = [it for it in _sort_eps(r.get("items") or [])
                     if not _is_unplayable_name(it.get("file_name"))]
            if not items or not _line_starts_ep1(items):
                continue
            lines.append({"kind": kind, "source": r.get("source") or "",
                          "url": url, "title": r.get("title") or "",
                          "items": items})
        if not lines:
            return
        titles[str(vid)] = {"v": 3, "title": title, "year": year, "updated": time.time(),
                            "lines": lines, "bad": bad, "max_ep": 2 if max_done else 0}
        _disk_save(data)
    except Exception:
        pass

def _disk_remove_line(vid, kind, link, fid=""):
    try:
        vid = str(vid or "")
        if not vid:
            return
        data = _disk_load()
        titles = data.get("titles") or {}
        ent = titles.get(vid)
        if not isinstance(ent, dict):
            return
        kept = []
        removed = []
        for ln in ent.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            line_url = ln.get("url") or ""
            # 合并线路没有统一 url，按 fid 只删对应那一集
            if not line_url and fid:
                items = ln.get("items") or []
                new_items = [it for it in items if (it.get("fid") or "") != fid]
                if len(new_items) != len(items):
                    if new_items:
                        ln["items"] = new_items
                        kept.append(ln)
                    else:
                        removed.append({"kind": ln.get("kind") or "", "url": ""})
                    if link:
                        removed.append({"kind": ln.get("kind") or "", "url": link})
                    continue
                kept.append(ln)
                continue
            match = (ln.get("kind") or "") == kind
            if match and link:
                match = line_url == link
            if match and not link and fid:
                match = any((it.get("fid") or "") == fid for it in (ln.get("items") or []))
            if match:
                removed.append({"kind": ln.get("kind") or "", "url": line_url})
                continue
            kept.append(ln)
        if not removed:
            return
        ent["lines"] = kept
        ent["updated"] = time.time()
        ent["need_refresh"] = True
        bad = ent.get("bad") or []
        for r in removed:
            if r.get("url"):
                bad.append(r)
        if len(bad) > 100:
            bad = bad[-100:]
        ent["bad"] = bad
        if not kept and not bad:
            titles.pop(vid, None)
        _disk_save(data)
    except Exception:
        pass

def _link_key(u):
    try:
        p = urllib.parse.urlsplit(str(u or "").strip())
        key = p.netloc.lower() + p.path + ("?" + p.query if p.query else "")
        frag = p.fragment or ""
        if frag and not frag.startswith("/list/share"):
            key += "#" + frag
        return key.rstrip("?")
    except Exception:
        return str(u or "")

def _http_post_json(session, url, body, headers=None, timeout=8):
    h = {"User-Agent": MOBILE_UA, "Content-Type": "application/json; charset=utf-8"}
    if headers:
        h.update(headers)
    r = session.post(url, json=body, headers=h, timeout=timeout)
    try:
        r.encoding = "utf-8"
    except Exception:
        pass
    return r.text

_MIPAN_TOKEN = {"token": "", "exp": 0, "session": None, "cool": 0, "last": 0}
_MIPAN_LOCK = threading.Lock()
_MIPAN_V1_TOKEN = {"token": "", "exp": 0}

HUB8090 = "http://211.158.139.203:8090"

def _hub8090_get_json(url, timeout=8):
    try:
        s = make_session()
        t = http_get(s, url, timeout=timeout)
        return json.loads(t)
    except Exception:
        return {}

def _pan_src_8090(key, timeout=8):
    try:
        url = (HUB8090 + "/api/media/works?" +
               urlencode({"keyword": key, "limit": 20}))
        j = _hub8090_get_json(url, timeout)
        items = ((j.get("data") or {}).get("items")) or []
    except Exception:
        return []
    out = []
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        wk = str(it.get("work_key") or "").strip()
        if not name or not wk:
            continue
        if not _title_matches(name, key):
            continue
        if wk in seen:
            continue
        seen.add(wk)
        year = str(it.get("year") or "").strip()
        title = name + ((" (%s)" % year) if year else "")
        link = HUB8090 + "/api/media/work?work_key=" + quote(wk)
        out.append({"url": link, "title": title, "kind": "115", "source": "115"})
        if len(out) >= 3:
            break
    return out

def _expand_8090(link, timeout=8):
    try:
        j = _hub8090_get_json(link, timeout)
        items = ((j.get("data") or {}).get("items")) or []
    except Exception:
        return []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        ep = it.get("episode")
        sid = it.get("source_link_id")
        if ep is None or not sid:
            continue
        try:
            ep = int(ep)
        except Exception:
            continue
        season = it.get("season") or 1
        try:
            season = int(season)
        except Exception:
            season = 1
        if season > 1:
            fname = "第%d季 第%02d集" % (season, ep)
        else:
            fname = "第%02d集" % ep
        direct = (HUB8090 + "/play/" + str(sid) + "/" +
                  quote(str(it.get("strm_name") or it.get("name") or "video.mp4")))
        out.append({"file_name": fname, "size": it.get("file_size") or 0,
                    "fid": str(it.get("id") or ""), "link": link, "url": direct,
                    "pwd_id": "", "share_fid_token": "", "link_id": str(sid),
                    "season": season})
    out.sort(key=lambda x: (x.get("season", 1), _ep_num(x.get("file_name", ""))[1] or 0))
    return out

def _pan_src_pansou(key, timeout=8):
    try:
        s = make_session()
        t = http_get(s, "https://pan.ailinux.de/api/search?kw=" + quote(key) + "&cloud_types=quark,uc,mobile", timeout=timeout)
        j = json.loads(t)
    except Exception:
        return []
    mbt = ((j.get("data") or {}).get("merged_by_type")) or {}
    out = []
    for arr in mbt.values():
        for it in (arr or []):
            u = str(it.get("url") or "").strip()
            if not u:
                continue
            pwd = str(it.get("password") or "").strip()
            if pwd and "?" not in u:
                u += "?pwd=" + quote(pwd)
            kind = _free_kind(u)
            if not kind:
                continue
            title = str(it.get("note") or "").strip()
            out.append({"url": u, "title": title, "kind": kind, "source": "盘搜3"})
    return out

def _mipan_gap():
    last = _MIPAN_TOKEN.get("last", 0)
    wait = 0.2 - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    _MIPAN_TOKEN["last"] = time.time()

def _mipan_session():
    sess = _MIPAN_TOKEN.get("session")
    if sess is None:
        sess = make_session()
        _MIPAN_TOKEN["session"] = sess
    return sess

def _mipan_eval_frag(js, x):
    try:
        if not isinstance(js, str) or len(js) > 2048:
            return 0
        prefix = "var x=arguments[0]>>>0;"
        suffix = "return x>>>0;"
        if not js.startswith(prefix) or not js.endswith(suffix):
            return 0
        ops = js[len(prefix):-len(suffix)]
        pat = re.compile(r"(?:"
            r"x=\(x[\^+]0x[0-9a-f]{8}\)>>>0;|"
            r"x=Math\.imul\(x,0x[0-9a-f]{8}\)>>>0;|"
            r"x=\(\(x<<(?:[1-9]|[12][0-9]|3[01])\)\|\(x>>>(?:[1-9]|[12][0-9]|3[01])\)\)>>>0;|"
            r"x=\(x\^\(x>>>(?:[1-9]|[12][0-9]|3[01])\)\)>>>0;"
            r")")
        if not re.fullmatch("(?:" + pat.pattern + "){10,14}", ops):
            return 0
        x = int(x) & 0xffffffff
        for m in re.finditer(r"x=([^;]+);", ops):
            e = m.group(1)
            mm = re.match(r"\(x([\^+])0x([0-9a-f]{8})\)>>>0", e)
            if mm:
                v = int(mm.group(2), 16)
                x = ((x ^ v) if mm.group(1) == "^" else (x + v)) & 0xffffffff
                continue
            mm = re.match(r"Math\.imul\(x,0x([0-9a-f]{8})\)>>>0", e)
            if mm:
                x = (x * int(mm.group(1), 16)) & 0xffffffff
                continue
            mm = re.match(r"\(\(x<<(\d+)\)\|\(x>>>(\d+)\)\)>>>0", e)
            if mm:
                n = int(mm.group(1))
                x = ((x << n) | (x >> (32 - n))) & 0xffffffff
                continue
            mm = re.match(r"\(x\^\(x>>>(\d+)\)\)>>>0", e)
            if mm:
                n = int(mm.group(1))
                x = (x ^ (x >> n)) & 0xffffffff
                continue
            return 0
        return x
    except Exception:
        return 0

def _mipan_solve_pow(p):
    try:
        c = str(p.get("c") or "")
        d = int(p.get("d") or 0)
        js = p.get("js") or ""
        if not c or d < 1 or d > 24:
            return None
        base = (c + ":").encode()
        n = 0
        t0 = time.time()
        while time.time() - t0 < 20:
            dig = hashlib.sha256(base + str(n).encode()).digest()
            if (int.from_bytes(dig[:4], "big") >> (32 - d)) == 0:
                h1 = int.from_bytes(dig[4:8], "big")
                return c, str(n), str(_mipan_eval_frag(js, h1))
            n += 1
    except Exception:
        pass
    return None

def _mipan_get_token(force=False, timeout=12):
    try:
        if time.time() < _MIPAN_TOKEN.get("cool", 0):
            return ""
        if (not force) and _MIPAN_TOKEN.get("token") and _MIPAN_TOKEN.get("exp", 0) > time.time():
            return _MIPAN_TOKEN["token"]
        s = _mipan_session()
        hdr = {"Referer": "https://www.mipan.so/", "Origin": "https://www.mipan.so"}
        t = http_get(s, "https://www.mipan.so/api/v2/token?c=1", timeout=timeout, headers=hdr)
        j = json.loads(t)
        if j.get("error") == "too_many":
            _MIPAN_TOKEN["cool"] = time.time() + 60
            return ""
        if j.get("token"):
            tok = str(j.get("token"))
            if tok.startswith("ffffffff"):
                _MIPAN_TOKEN["token"] = ""
                _MIPAN_TOKEN["exp"] = 0
                _MIPAN_TOKEN["cool"] = time.time() + 60
                return ""
            _MIPAN_TOKEN["token"] = tok
            _MIPAN_TOKEN["exp"] = time.time() + max(600, int(j.get("ttl") or 86400) - 300)
            return tok
        p = j.get("pow") or {}
        if not p:
            return ""
        t0 = time.time()
        sol = _mipan_solve_pow(p)
        if not sol:
            return ""
        c, n, a = sol
        body = {"c": c, "n": n, "a": a, "t": int((time.time() - t0) * 1000)}
        for attempt in range(2):
            t = _http_post_json(s, "https://www.mipan.so/api/v2/token", body, hdr, timeout=timeout)
            j = json.loads(t)
            if j.get("error") == "too_many":
                _MIPAN_TOKEN["cool"] = time.time() + 60
                return ""
            if j.get("token"):
                tok = str(j.get("token"))
                if tok.startswith("ffffffff"):
                    _MIPAN_TOKEN["token"] = ""
                    _MIPAN_TOKEN["exp"] = 0
                    _MIPAN_TOKEN["cool"] = time.time() + 60
                    return ""
                _MIPAN_TOKEN["token"] = tok
                _MIPAN_TOKEN["exp"] = time.time() + max(600, int(j.get("ttl") or 86400) - 300)
                return tok
            if j.get("pow"):
                sol = _mipan_solve_pow(j.get("pow") or {})
                if not sol:
                    return ""
                c, n, a = sol
                body = {"c": c, "n": n, "a": a, "t": 1000}
            else:
                break
        return ""
    except Exception:
        return ""

def _mipan_search_type(s, tok, key, typ, timeout=8):
    try:
        _mipan_gap()
        body = {"kw": key, "page": 1, "sort": "new", "alive": True, "type": typ}
        hdr = {"X-Mipan-Token": tok, "Referer": "https://www.mipan.so/",
               "Origin": "https://www.mipan.so"}
        t = _http_post_json(s, "https://www.mipan.so/api/v2/search", body, hdr, timeout=timeout)
        j = json.loads(t)
        err = j.get("error")
        if err:
            if err == "too_many":
                _MIPAN_TOKEN["cool"] = time.time() + 60
                return []
            return None
        d = j.get("data") or {}
        return d.get("items") or []
    except Exception:
        return None

def _mipan_reveal(s, tok, key, it, pos, timeout=8):
    try:
        _mipan_gap()
        body = {"id": it.get("id"), "act": "copy", "pos": pos, "tpos": pos, "kw": key}
        hdr = {"X-Mipan-Token": tok, "Referer": "https://www.mipan.so/",
               "Origin": "https://www.mipan.so"}
        t = _http_post_json(s, "https://www.mipan.so/api/v2/reveal", body, hdr, timeout=timeout)
        j = json.loads(t)
        if j.get("error") == "too_many":
            _MIPAN_TOKEN["cool"] = time.time() + 60
            return "", ""
        d = j.get("data") if isinstance(j.get("data"), dict) else j
        return str(d.get("url") or "").strip(), str(d.get("pwd") or "").strip()
    except Exception:
        return "", ""

def _mipan_v1_token(timeout=8):
    try:
        if _MIPAN_V1_TOKEN.get("token") and _MIPAN_V1_TOKEN.get("exp", 0) > time.time():
            return _MIPAN_V1_TOKEN["token"]
        s = make_session()
        t = http_get(s, "https://www.mipan.so/api/token", timeout=timeout)
        j = json.loads(t)
        tok = str(j.get("token") or ((j.get("data") or {}).get("token") or ""))
        if tok:
            _MIPAN_V1_TOKEN["token"] = tok
            _MIPAN_V1_TOKEN["exp"] = time.time() + 1800
        return tok
    except Exception:
        return ""

def _pan_src_mipan_v1(key, timeout=8):
    try:
        tok = _mipan_v1_token(timeout)
        if not tok:
            return []
        s = make_session()
        t = _http_post_json(s, "https://www.mipan.so/api/search", {"kw": key, "page": 1},
                            {"x-mipan-token": tok}, timeout=timeout)
        j = json.loads(t)
        d = j.get("data") or {}
        out = []
        for arr in (d.get("merged_by_type") or {}).values():
            for it in (arr or []):
                if not isinstance(it, dict):
                    continue
                u = str(it.get("url") or "").strip()
                if not u:
                    continue
                kind = _free_kind(u)
                if not kind:
                    continue
                pwd = str(it.get("password") or "").strip()
                if pwd and "?pwd=" not in u and "&pwd=" not in u:
                    u += ("&" if "?" in u else "?") + "pwd=" + quote(pwd)
                out.append({"url": u, "title": str(it.get("note") or "").strip(),
                            "kind": kind, "source": "觅盘"})
        return out
    except Exception:
        return []

def _pan_src_mipan_inner(key, timeout=8, types=None):
    out = []
    try:
        s = _mipan_session()
        tok = _mipan_get_token()
        if tok:
            seen = set()
            for typ in (types or ("mobile", "uc", "quark")):
                if time.time() < _MIPAN_TOKEN.get("cool", 0):
                    break
                items = _mipan_search_type(s, tok, key, typ, timeout)
                if items is None:
                    tok = _mipan_get_token(force=True)
                    if not tok:
                        break
                    items = _mipan_search_type(s, tok, key, typ, timeout)
                if not items:
                    continue
                for idx, it in enumerate(items[:1]):
                    if time.time() < _MIPAN_TOKEN.get("cool", 0):
                        break
                    if not isinstance(it, dict):
                        continue
                    u, pwd = _mipan_reveal(s, tok, key, it, idx + 1, timeout)
                    if not u:
                        continue
                    kind = _free_kind(u)
                    if not kind:
                        kind = {"mobile": "移动云盘", "uc": "UC", "quark": "夸克"}.get(typ, "")
                    if not kind:
                        continue
                    if pwd and "?pwd=" not in u and "&pwd=" not in u:
                        u += ("&" if "?" in u else "?") + "pwd=" + quote(pwd)
                    k = _link_key(u)
                    if not k or k in seen:
                        continue
                    seen.add(k)
                    out.append({"url": u, "title": str(it.get("title") or "").strip(),
                                "kind": kind, "source": "觅盘"})
    except Exception:
        pass
    if not out:
        out = _pan_src_mipan_v1(key, timeout)
        if types:
            allowed = {"mobile": "移动云盘", "uc": "UC", "quark": "夸克"}
            want = set(allowed.get(t, "") for t in types)
            out = [x for x in out if x.get("kind") in want]
    return out

def _pan_src_mipan(key, timeout=8, types=None):
    try:
        with _MIPAN_LOCK:
            return _pan_src_mipan_inner(key, timeout, types)
    except Exception:
        return []

def _pan_src_mipan_mobile(key, timeout=8):
    """单独请求觅盘移动云盘，不混入 UC/夸克。"""
    return _pan_src_mipan(key, timeout, types=("mobile",))

_PAN_PROVIDERS = (
    ("盘搜3", _pan_src_pansou),
    ("觅盘", _pan_src_mipan),
)

def _pan_search_all(key, timeout=7):
    ck = "pansearch:" + str(key)
    hit = _cache_get(ck)
    if hit is not None:
        return hit
    res = []

    def merge(extra):
        seen = set(_link_key(x.get("url")) for x in res)
        for x in extra or []:
            k = _link_key(x.get("url"))
            if k and k not in seen:
                seen.add(k)
                res.append(x)

    # 觅盘优先：移动云盘单独请求，其余类型也先走觅盘
    try:
        merge(_pan_src_mipan_mobile(key, timeout))
    except Exception:
        pass
    try:
        merge(_pan_src_mipan(key, timeout, types=("uc", "quark")))
    except Exception:
        pass

    # 盘搜3 兜底：只补觅盘完全没有返回的网盘类型
    have = set(x.get("kind") or "" for x in res)
    missing = []
    for typ, kind in (("mobile", "移动云盘"), ("uc", "UC"), ("quark", "夸克")):
        if kind not in have:
            missing.append(kind)
    if missing:
        try:
            pansou = _pan_src_pansou(key, timeout) or []
        except Exception:
            pansou = []
        extra = [x for x in pansou if (x.get("kind") or "") in missing]
        merge(extra)
    _cache_set(ck, res, 1800 if res else 60)
    return res

def _first_id(ids):
    if isinstance(ids, dict):
        for k in ("vod_id", "id", "vid"):
            if ids.get(k):
                return str(ids.get(k))
        return ""
    if isinstance(ids, (list, tuple)):
        if not ids:
            return ""
        first = ids[0]
        if isinstance(first, dict):
            for k in ("vod_id", "id", "vid"):
                if first.get(k):
                    return str(first.get(k))
        return str(first)
    s = str(ids or "").strip()
    if s.startswith("["):
        try:
            v = json.loads(s)
            if isinstance(v, list) and v:
                return str(v[0])
        except Exception:
            pass
    return s.split(",")[0].strip()

def _norm_title(s):
    return re.sub(r"[\s\-_·:：,，.。!！?？'\"“”‘’()（）\[\]【】《》<>/\\]+", "", str(s or "")).lower()

def _base_title(title):
    t = str(title or "").strip()
    t = re.sub(r"[（(]\s*(?:19|20)\d{2}\s*[)）]", "", t)
    t = re.sub(r"\s+(?:19|20)\d{2}\s*$", "", t)
    t = re.sub(r"\s*(?:第[一二三四五六七八九十百零两0-9]+季|年番\s*\d*|全\s*\d+\s*集|已完结|更新至.*)$", "", t)
    return t.strip(" -_·:：")

def _ep_estimate(t):
    t = str(t or "")
    est = 0
    for rx in (r"更新至\s*(\d{1,4})", r"更至\s*(\d{1,4})", r"全\s*(\d{1,4})\s*集",
               r"(\d{1,4})\s*集", r"EP\s*(\d{1,4})", r"\bE(\d{1,4})\b",
               r"(\d{2,4})\s*(?:4K|高清|完结|$)"):
        for m in re.finditer(rx, t, re.I):
            try:
                v = int(m.group(1))
                if 1 <= v <= 500 and v > est:
                    est = v
            except Exception:
                pass
    return est

def _title_season(t):
    t = str(t or "")
    m = re.search(r"第([一二两三四五六七八九十百零0-9]+)季", t)
    if m:
        return _cn2int(m.group(1))
    m = re.search(r"\bS(\d{1,2})\b", t, re.I)
    return int(m.group(1)) if m else 0

def _title_matches(title, query):
    q = _norm_title(query)
    t = _norm_title(title)
    if not q:
        return True
    if not t:
        return False
    if q in t or t in q:
        return True
    try:
        return difflib.SequenceMatcher(None, q, t).ratio() >= 0.45
    except Exception:
        return False

def _rank_cands(cands, title, year="", expected=0):
    q = _norm_title(title)
    scored = []
    for it in cands or []:
        t = _norm_title(it.get("title") or "")
        if not q:
            score = 0
        elif t == q:
            score = 100
        elif q in t or (t and t in q):
            score = 60 + min(len(q), 20)
        else:
            try:
                score = int(difflib.SequenceMatcher(None, q, t).ratio() * 40)
            except Exception:
                score = 0
        if year and str(year) in str(it.get("title") or ""):
            score += 10
        est = _ep_estimate(it.get("title"))
        if est:
            score += min(est, 300) // 10
            if expected and est >= expected:
                score += 25
        ttl = str(it.get("title") or "")
        ts = _title_season(title)
        cs = _title_season(ttl)
        if ts and cs and ts != cs:
            score -= 150
        yrs = re.findall(r"(?:19|20)\d{2}", ttl)
        if year and yrs and str(year) not in yrs:
            score -= 80
        if not _title_matches(ttl, title):
            score -= 100
        it["_score"] = score
        scored.append(it)
    scored.sort(key=lambda x: x.get("_score", 0), reverse=True)
    return scored


class LocalStreamProxy:
    _inst = None

    @classmethod
    def instance(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        self._srv = None
        self._port = 0
        self._items = {}
        self._seq = 0
        self._lock = threading.Lock()
        self.thread = 96        # 新版调度器两部原盘多轮实测：96 比48快，128无稳定增益；可由 ext 覆盖
        self.block = 65536      # 小块降低顺序输出的队头等待；大块实测首开和卡顿反而更严重
        self.readahead = 8      # 预读窗口 = 线程数 × 8 块；96线程时约48MiB，吸收持续供流波动
        self.hedge_after = 1.5  # 最靠前的慢块超过 1.5 秒仍未完成，就由空闲连接补拉同一块
        self.max_rescue = 4     # 最多 4 个补拉请求同时进行；先到先用，避免慢连接拖住整条流
        self.cache = 64 * 1024 * 1024  # 跨 Range 请求保留未消费预读块；已写给播放器的块立即释放

    # ---------- 服务端 ----------
    def _ensure_server(self):
        if self._srv is not None:
            return True
        try:
            import http.server as _hs
            import socketserver as _ss
            outer = self

            class _Handler(_hs.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *a):
                    pass

                def do_HEAD(self):
                    self.do_GET()

                def do_GET(self):
                    outer._handle(self)

            class _Server(_ss.ThreadingMixIn, _hs.HTTPServer):
                daemon_threads = True
                allow_reuse_address = True

            self._srv = _Server(("127.0.0.1", 0), _Handler)
            self._port = self._srv.server_address[1]
            threading.Thread(target=self._srv.serve_forever,
                             kwargs={"poll_interval": 0.3}, daemon=True).start()
            return True
        except Exception:
            self._srv = None
            return False

    def base_url(self):
        return "http://127.0.0.1:%d" % self._port

    def register(self, url, headers=None, size=0, refresh=None):
        """refresh：可选回调 () -> (new_url, new_headers)；夸克匿名会话 cookie 会过期（CDN 412），
        拉块失败时靠它换一条新直链续命"""
        if not url or not self._ensure_server():
            return ""
        with self._lock:
            self._seq += 1
            sid = "%08x" % ((self._seq * 2654435761) & 0xFFFFFFFF)
            self._items[sid] = {"url": url, "headers": dict(headers or {}),
                                "size": int(size or 0), "refresh": refresh}
            if len(self._items) > 96:      # 只保留最近的，防长时间运行内存涨
                for k in list(self._items.keys())[:48]:
                    self._items.pop(k, None)
        return sid

    def _total_size(self, it):
        """上游总长：从 Range: bytes=0-0 的 Content-Range 里取"""
        if it.get("size"):
            return it["size"]
        try:
            h = dict(it["headers"])
            h["Range"] = "bytes=0-0"
            r = requests.get(it["url"], headers=h, stream=True, timeout=(8, 12))
            m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range") or "")
            if m:
                it["size"] = int(m.group(1))
            ct = r.headers.get("Content-Type")
            if ct:
                it["ctype"] = ct
            try:
                r.close()
            except Exception:
                pass
        except Exception:
            pass
        return it.get("size") or 0

    @staticmethod
    def _parse_range(hdr, total):
        start, end = 0, (total - 1 if total else 0)
        if hdr:
            m = re.search(r"bytes=(\d*)-(\d*)", hdr)
            if m:
                s, e = m.group(1), m.group(2)
                if s == "" and e:
                    n = int(e)
                    start = max(0, total - n)
                    end = total - 1
                else:
                    start = int(s or 0)
                    end = int(e) if e else (total - 1 if total else start)
        if total and end >= total:
            end = total - 1
        if end < start:
            end = start
        return start, end

    # ---------- 上游拉流 ----------
    def _maybe_refresh(self, it):
        """直链/cookie 失效时调用 refresh 回调换新的。并发拉块线程共用一把锁：
        一个线程刷新期间其余线程等它刷完直接用新链，避免 96 个线程同时回源刷新"""
        if not it.get("refresh"):
            return False
        lock = it.setdefault("_rlock", threading.Lock())
        with lock:
            if time.time() - it.get("_refreshed_at", 0) < 15:   # 刚刷新过（或别的线程刚试过）
                return bool(it.get("url"))
            it["_refreshed_at"] = time.time()
            try:
                url, headers = it["refresh"]() or ("", {})
                if url:
                    it["url"] = url
                    it["headers"] = dict(headers or {})
                    return True
            except Exception:
                pass
            return False

    def _fetch_block(self, sess, it, start, end):
        """精确拉取一个 Range 块；短读重拉，错位响应和错误页绝不写入视频。
        401/403/410/412 才刷新直链；429/503 做有界退避，避免几十条连接同时刷新重试。"""
        sh = int(it.get("shift") or 0)      # PNG 伪装头：上游取流整体右移 sh 字节
        want = end - start + 1
        expected = start + sh
        for attempt in range(3):
            try:
                h = dict(it["headers"])
                h["Range"] = "bytes=%d-%d" % (expected, end + sh)
                r = sess.get(it["url"], headers=h, stream=True, timeout=(10, 30))
                status = r.status_code
                if status in (429, 503):
                    try:
                        retry_after = int(r.headers.get("Retry-After") or 0)
                    except Exception:
                        retry_after = 0
                    try:
                        r.close()
                    except Exception:
                        pass
                    if attempt < 2:
                        time.sleep(min(5.0, max(0.5 * (attempt + 1), retry_after)))
                        continue
                    return b""
                if status != 206:
                    try:
                        r.close()
                    except Exception:
                        pass
                    if status in (401, 403, 410, 412) and self._maybe_refresh(it):
                        continue
                    return b""
                # 必须确认服务端确实从请求偏移开始返回；200 全文件或错误 Content-Range
                # 若直接写出，会造成 MKV/MP4 字节错位，表面能起播但后续必然损坏。
                cr = r.headers.get("Content-Range") or ""
                match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr, re.I)
                if not match or int(match.group(1)) != expected:
                    try:
                        r.close()
                    except Exception:
                        pass
                    return b""
                buf, got = [], 0
                for c in r.iter_content(65536):
                    if not c:
                        continue
                    buf.append(c)
                    got += len(c)
                    if got >= want:
                        break
                try:
                    r.close()
                except Exception:
                    pass
                if got >= want:
                    return b"".join(buf)[:want]
            except Exception:
                pass
        return b""

    def _sniff(self, it):
        """拉文件头 512 字节嗅探【真实】格式，结果缓存进 item。
        ★ 分享文件扩展名完全不可信（实测一个 29 集分享里同时存在：
          .mkv→MP4、.mp4/.mp3→MKV，以及 PNG 伪装头+MP4 和 PNG 伪装头+MKV 两种防和谐文件）；
          伪装头不剥掉，播放器按错位字节解封装，51 分钟的视频只显示 15 秒。
        产出 it["shift"]（上游取流右移字节数）和 it["ctype"]（真实 Content-Type）"""
        if "_sniffed" in it:
            return
        it["_sniffed"] = True
        head = b""
        try:
            head = self._fetch_range(it, 0, 511) or b""
        except Exception:
            pass
        it["shift"], it["ctype"] = self._sniff_head(head, it.get("url") or "")

    @staticmethod
    def _sniff_head(head, url):
        """在文件头前 48 字节内定位真实容器签名（伪装头会顶掉 offset 0），
        返回 (shift, ctype)：shift = 伪装头长度；靠前出现的签名优先"""
        shift, ctype = 0, ""
        if head:
            i = head.find(b"\x1a\x45\xdf\xa3", 0, 48)          # EBML → MKV
            j = head.find(b"ftyp", 0, 48)                     # MP4 box 类型（前 4 字节是 box size）
            if j >= 4 and not (8 <= int.from_bytes(head[j - 4:j], "big") <= 64):
                j = -1                                        # 伪 ftyp（box size 不合理）
            if i >= 0 and (j < 4 or i <= j - 4):
                shift, ctype = i, "video/x-matroska"
            elif j >= 4:
                shift = j - 4
                ctype = "video/quicktime" if head[j + 4:j + 6] == b"qt" else "video/mp4"
            elif head[:3] == b"FLV":
                ctype = "video/x-flv"
            elif len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
                ctype = "video/mp2t"
            elif head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
                ctype = "audio/mpeg"
        if not ctype:
            ctype = LocalStreamProxy._ext_mime(url)
        return shift, ctype

    @staticmethod
    def _ext_mime(url):
        """扩展名兜底（仅在 magic 嗅不出来时用）"""
        ext = os.path.splitext((url or "").split("?")[0].lower())[1]
        return {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".flv": "video/x-flv",
                ".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl",
                ".avi": "video/x-msvideo", ".mov": "video/quicktime"}.get(ext, "video/mp4")

    def _fetch_range(self, it, start, end):
        """单连接拉一段（探测用）"""
        sess = requests.Session()
        try:
            sess.trust_env = bool(os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"))
        except Exception:
            pass
        try:
            return self._fetch_block(sess, it, start, end)
        finally:
            try:
                sess.close()
            except Exception:
                pass

    @staticmethod
    def _cache_get(it, idx):
        """读取一个全局对齐块；缓存由同一分享文件的所有 Range 请求共享。"""
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        with lock:
            data = cache.get(idx)
            if data is not None:
                cache.pop(idx, None)
                cache[idx] = data       # 最近使用，LRU 队尾
            return data

    def _cache_put(self, it, idx, data):
        """保存未消费预读块；即使播放器已断开也保留给下一次 Range 请求。"""
        if not data or idx < int(it.get("_played_upto") or 0):
            return             # 迟到的旧请求响应不得把已播放块重新塞回缓存
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        limit = int(getattr(self, "cache", 64 * 1024 * 1024) or 0)
        if limit < len(data):
            return
        with lock:
            if idx in cache:
                return
            cache[idx] = data
            it["_cache_bytes"] = int(it.get("_cache_bytes") or 0) + len(data)
            while it["_cache_bytes"] > limit and len(cache) > 1:
                oldest = next(iter(cache))  # dict 保持插入顺序，淘汰最久未使用的块
                old = cache.pop(oldest)
                it["_cache_bytes"] -= len(old)

    @staticmethod
    def _cache_drop(it, idx):
        """只有完整写给播放器后才删除；断开时未消费数据仍可复用。"""
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        with lock:
            data = cache.pop(idx, None)
            if data is not None:
                it["_cache_bytes"] = max(0, int(it.get("_cache_bytes") or 0) - len(data))
                it["_played_upto"] = max(int(it.get("_played_upto") or 0), idx + 1)

    def _pump(self, it, wfile, start, end):
        """共享队列动态取块 + 有序输出 + 慢块补拉 + 跨 Range 请求预读复用。

        所有任务按文件绝对位置对齐到 64KiB 全局块。Exo 播一段就断开时，未消费的
        预读块继续留在该文件的 LRU 缓存里；下一次从任意偏移续播可直接命中，不再重新下载。
        """
        W = max(1, min(int(self.thread or 96), 128))
        B = max(32768, int(self.block or 65536))
        prefetch = W * max(1, min(8, int(getattr(self, "readahead", 8) or 8)))
        hedge_after = max(0.8, float(getattr(self, "hedge_after", 1.5) or 1.5))
        max_rescue = max(1, min(8, int(getattr(self, "max_rescue", 4) or 4)))
        logical_total = max(0, self._total_size(it) - int(it.get("shift") or 0))
        first_block = start // B
        last_block = end // B
        nblocks = last_block - first_block + 1
        if nblocks <= 0 or logical_total <= 0:
            return
        cond = threading.Condition()
        done = {}                   # 当前请求的局部块号 -> 成功/失败
        active = {}                 # 局部块号 -> running / started / retried
        state = {"next": 0, "claim": 0, "stop": False, "client_gone": False,
                 "rescues": 0, "cond": cond}
        # 新 Range 请求到来时停止旧位置的后台预读；已经完成的块仍留在共享缓存。
        pump_lock = it.setdefault("_cache_lock", threading.Lock())
        with pump_lock:
            previous = it.get("_pump_state")
            it["_pump_state"] = state
            played_upto = int(it.get("_played_upto") or 0)
            # MKV/MP4 解封装会自动读文件尾索引再回到前面，并非用户拖动。
            # 回退读取必须重置旧高水位，否则当前新块会被 _cache_put 当成旧块拒收而断流。
            it["_played_upto"] = first_block if first_block < played_upto else played_upto
            cache = it.setdefault("_cache", {})
            for old_idx in [k for k in cache if k < it["_played_upto"]]:
                old = cache.pop(old_idx)
                it["_cache_bytes"] = max(0, int(it.get("_cache_bytes") or 0) - len(old))
        if previous is not None:
            with previous["cond"]:
                previous["stop"] = True
                previous["cond"].notify_all()

        def claim_task():
            """必须在 cond 内调用；返回 (局部块号, 是否补拉)，无任务返回 None。"""
            now = time.monotonic()
            while state["claim"] < nblocks and state["claim"] < state["next"] + prefetch:
                idx = state["claim"]
                state["claim"] += 1
                if self._cache_get(it, first_block + idx) is not None:
                    done[idx] = True
                    continue
                active[idx] = {"running": 1, "started": now, "retried": False}
                return idx, False
            if state["rescues"] < max_rescue:
                candidates = [idx for idx, meta in active.items()
                              if idx >= state["next"] and idx not in done
                              and not meta["retried"]
                              and now - meta["started"] >= hedge_after]
                if candidates:
                    idx = min(candidates)
                    meta = active[idx]
                    meta["retried"] = True
                    meta["running"] += 1
                    state["rescues"] += 1
                    return idx, True
            return None

        def worker():
            sess = None
            try:
                sess = requests.Session()
                sess.trust_env = bool(os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY"))
            except Exception:
                sess = None
            try:
                while True:
                    task = None
                    with cond:
                        while not state["stop"]:
                            task = claim_task()
                            if task is not None:
                                break
                            if not active and (state["claim"] >= nblocks or
                                               (state["client_gone"] and
                                                state["claim"] >= state["next"] + prefetch)):
                                return
                            cond.wait(0.2)
                        if state["stop"] or task is None:
                            return
                    idx, rescued = task
                    global_idx = first_block + idx
                    s = global_idx * B
                    e = min(logical_total - 1, s + B - 1)
                    data = self._fetch_block(sess, it, s, e) if sess is not None else b""
                    if data:
                        self._cache_put(it, global_idx, data)
                    with cond:
                        if rescued:
                            state["rescues"] = max(0, state["rescues"] - 1)
                        meta = active.get(idx)
                        if meta is not None:
                            meta["running"] = max(0, meta["running"] - 1)
                        if idx not in done:
                            if data:
                                done[idx] = True        # 原请求与补拉谁先到就用谁
                                active.pop(idx, None)
                            elif meta is not None and meta["running"] <= 0:
                                done[idx] = False
                                active.pop(idx, None)
                        cond.notify_all()
            finally:
                try:
                    if sess is not None:
                        sess.close()
                except Exception:
                    pass

        for _ in range(min(W, nblocks)):
            threading.Thread(target=worker, daemon=True).start()
        try:
            while True:
                data = None
                with cond:
                    while state["next"] < nblocks and not state["stop"]:
                        data = self._cache_get(it, first_block + state["next"])
                        if data is not None or state["next"] in done:
                            break
                        cond.wait(0.3)
                    if state["stop"] or state["next"] >= nblocks:
                        break
                    idx = state["next"]
                    if data is None:
                        break               # 所有尝试失败，不能写入错位数据
                    state["next"] = idx + 1
                    cond.notify_all()
                global_idx = first_block + idx
                block_start = global_idx * B
                out_start = max(start, block_start)
                out_end = min(end, block_start + len(data) - 1)
                if out_end < out_start:
                    break
                wfile.write(data[out_start - block_start:out_end - block_start + 1])
                wfile.flush()
                self._cache_drop(it, global_idx)
        except Exception:
            pass
        finally:
            with cond:
                if state["next"] >= nblocks:
                    state["stop"] = True
                else:
                    # 播放器断开不等于任务作废：在原地继续补齐当前有界预读窗口，
                    # 供下一次 Range 直接命中；新请求/拖动会由上面的 previous.stop 取消。
                    state["client_gone"] = True
                cond.notify_all()

    # ---------- 请求处理 ----------
    def _handle(self, handler):
        try:
            path = handler.path.split("?")[0].strip("/")
            parts = path.split("/")
            if len(parts) != 2 or parts[0] not in ("s", "probe"):
                handler.send_response(404)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            mode, sid = parts
            with self._lock:
                it = self._items.get(sid)
            if not it:
                handler.send_response(404)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            if mode == "probe":      # 连通性自检（只拉 256B，验证上游+代理都通；大了白等起播）
                body = self._fetch_range(it, 0, 255)
                handler.send_response(200 if body else 502)
                handler.send_header("Content-Type", "application/octet-stream")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                if body:
                    handler.wfile.write(body)
                return
            self._sniff(it)      # 真实格式 + PNG 伪装头偏移（扩展名不可信）
            total = self._total_size(it) - int(it.get("shift") or 0)
            if total <= 0:
                handler.send_response(502)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            start, end = self._parse_range(handler.headers.get("Range"), total)
            length = end - start + 1
            has_range = bool(handler.headers.get("Range"))
            handler.send_response(206 if has_range else 200)
            handler.send_header("Content-Type", it.get("ctype") or self._ext_mime(it.get("url") or ""))
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(length))
            if has_range:
                handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            handler.end_headers()
            self._pump(it, handler.wfile, start, end)
        except Exception:
            try:
                handler.send_response(500)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
            except Exception:
                pass

class Spider(Spider):
    def getName(self):
        return "豆瓣"

    def init(self, extend=""):
        try:
            ext = {}
            if isinstance(extend, dict):
                ext = extend
            elif isinstance(extend, str) and extend.strip().startswith("{"):
                ext = json.loads(extend)
            if not isinstance(ext, dict):
                ext = {}
            uc_cookie = ext.get("uc_cookie", "") or ext.get("cookie", "") or ""
            quark_cookie = ext.get("quark_cookie", "") or ext.get("cookie", "") or ""
            self._uc_cookie = uc_cookie
            self._quark_cookie = quark_cookie
            self.uc = UCDrive(uc_cookie)
            self.quark = QuarkDrive(quark_cookie)
            self.yd = YidongDrive()
            self.accel_on = str(ext.get("accel", 1)) != "0"
            self._accel = LocalStreamProxy.instance()
            self._accel.thread = 96
            self._slow_cache = {}
            self._proxy_ok_at = 0
            self._proxy_fail_at = 0
        except Exception:
            try:
                self._uc_cookie = ""
                self._quark_cookie = ""
                self.uc = UCDrive("")
                self.quark = QuarkDrive("")
                self.yd = YidongDrive()
                self.accel_on = True
                self._accel = LocalStreamProxy.instance()
                self._slow_cache = {}
                self._proxy_ok_at = 0
                self._proxy_fail_at = 0
            except Exception:
                pass

    def getDependence(self):
        # 安卓4 APK 已内置 requests + pycryptodome，无需额外下载依赖
        return []

    def destroy(self):
        return None

    def searchContentPage(self, *args, **kwargs):
        # 安卓 base.spider 的搜索分页入口，兼容 (key, pg) 和 (key, quick, pg)
        key = args[0] if len(args) > 0 else kwargs.get("key", "")
        quick = False
        pg = "1"
        if len(args) >= 3:
            quick, pg = args[1], args[2]
        elif len(args) == 2:
            v = args[1]
            if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
                pg = v
            else:
                quick = v
        else:
            quick = kwargs.get("quick", False)
            pg = kwargs.get("pg", kwargs.get("page", "1"))
        return self.searchContent(key, quick, pg)

    def _ensure_engines(self):
        if not hasattr(self, "uc") or not hasattr(self, "quark") or not hasattr(self, "yd"):
            self.init("")

    def isVideoFormat(self, url):
        pass

    def manualVideoCheck(self):
        pass

    # 判断是否已上映
    def isReleased(self, item):
        if item.get("release_date"):
            return item["release_date"] <= TODAY
        if item.get("date"):
            return item["date"] <= TODAY
        return True

    # 构建标准 vod（对齐 jar Douban：pic 加防盗链、评分备注；保留 vod_year）
    def buildVod(self, item):
        rawType = (item.get("type") or "").strip().lower()
        typeName = "电影" if "movie" in rawType else ("剧集" if "tv" in rawType else "")
        card_subtitle = item.get("card_subtitle", "")
        year = ""
        region = ""
        m = re.match(r"^(\d{4})\s*/\s*([^/]+)", card_subtitle)
        if m:
            year, region = m.group(1), m.group(2).strip()
        rating_val = "暂无"
        rating = item.get("rating")
        if rating and rating.get("value", 0) != 0:
            rating_val = str(rating["value"])

        # 4. 图片处理
        pic_url = ""
        pic = item.get("pic", {})
        if pic and pic.get("normal"):
            pic_url = pic["normal"] + PIC_SUFFIX
        return {
            "vod_id": str(item.get("id", "")),
            "vod_name": item.get("title", ""),
            "vod_pic": pic_url,
            "vod_remarks": f"{typeName}评分 {rating_val}",
            "vod_year": f"{year}{region}" if year else "",
        }

    def homeContent(self, filter):
        # 全部分组作为一级分类（anime_hot 走 tv_animation）
        cateManual = {
            "热门电影": "hot_gaia",
            "热播剧集": "tv_hot",
            "热门动漫": "tv_animation",
            "热播综艺": "show_hot",
            "电影筛选": "movie",
            "电视筛选": "tv",
            "电影榜单": "rank_list_movie",
            "电视剧榜单": "rank_list_tv",
            "豆瓣电影Top250": "movie_top250",
            "院线口碑榜": "movie_weekly_best",
        }
        classes = [{'type_name': k, 'type_id': v} for k, v in cateManual.items()]
        result = {'class': classes}
        if filter:
            result['filters'] = self.config['filter']
        return result

    def homeVideoContent(self):
        try:
            params = {"apikey": API_KEY, "has_schedule": True, "count": 30}
            url = f"{DOUBAN_API}/subject_collection/subject_real_time_hotest/items?{urllib.parse.urlencode(params)}"
            jo = json.loads(self.fetch(url, headers=self.header, timeout=4000).text)
            lists = []
            for item in jo.get("subject_collection_items") or []:
                if item.get("type", "") not in ["movie", "tv"]:
                    continue
                if not self.isReleased(item):
                    continue
                vod = self.buildVod(item)
                if vod["vod_pic"]:
                    lists.append(vod)
            return {"list": lists}
        except Exception:
            return {"list": []}

    # 分类/榜单（基于已验证的 GROUPS 映射）
    def categoryContent(self, tid, pg, filter, extend):
        if isinstance(extend, str):
            try:
                extend = json.loads(extend) if extend.strip().startswith("{") else {}
            except Exception:
                extend = {}
        if not isinstance(extend, dict):
            extend = {}
        extend = extend or {}
        result = {"list": [], "page": int(pg), "pagecount": 9999, "limit": 30, "total": 999999}
        try:
            sort = extend.get("sort") or "T"
            tags = ",".join(str(v) for k, v in extend.items() if k != "sort" and str(v).strip())
            start = (int(pg) - 1) * 20

            # 榜单类按所选榜单切换具体 collection
            rank_map = {
                "rank_list_movie": "movie_real_time_hotest",
                "rank_list_tv": "tv_real_time_hotest",
            }
            if tid in rank_map:
                tid = extend.get("榜单") or rank_map[tid]

            if tid in GROUPS:
                path, data_key = GROUPS[tid]
            else:
                path, data_key = GROUPS["movie"]

            url = f"{DOUBAN_API}/{path}?apikey={API_KEY}&start={start}&count=20"
            # movie/tv 筛选走 tags+sort
            if tid in ("movie", "tv"):
                url = f"{DOUBAN_API}/{path}?apikey={API_KEY}&sort={urllib.parse.quote(sort)}&tags={urllib.parse.quote(tags)}&start={start}&count=20"
            elif tid == "hot_gaia":
                s = extend.get("sort") or "recommend"
                area = extend.get("area") or "全部"
                url = f"{DOUBAN_API}/{path}?apikey={API_KEY}&sort={urllib.parse.quote(s)}&area={urllib.parse.quote(area)}&start={start}&count=20"

            jo = json.loads(self.fetch(url, headers=self.header, timeout=4000).text)
            videos = []
            for item in jo.get(data_key) or []:
                if not self.isReleased(item):
                    continue
                vod = self.buildVod(item)
                if vod["vod_pic"]:
                    videos.append(vod)
            result["list"] = videos
            result["limit"] = 20
            return result
        except Exception:
            return result

    def detailContent(self, array):
        try:
            vid = _first_id(array)
            if not vid:
                return {"list": []}
            ck = "dbdetail:" + vid
            hit = _cache_get(ck)
            if hit is not None:
                return {"list": [dict(hit)]}
            self._ensure_engines()
            subj = self._douban_subject(vid)
            title = str(subj.get("title") or "").strip()
            if not title:
                return {"list": []}
            year = str(subj.get("year") or "").strip()
            expected = 0
            try:
                expected = int(subj.get("episodes_count") or 0)
            except Exception:
                expected = 0
            base_title = _base_title(title)
            main_title = re.split(r"[：:]", title, 1)[0].strip()
            max_mode = False
            search_title = title
            if base_title and base_title != title:
                max_mode = True
                search_title = base_title
            elif main_title and main_title != title and len(main_title) >= 2 and expected >= 10:
                max_mode = True
                search_title = main_title
            match_title = search_title if max_mode else title
            cached = _disk_title(vid)
            if cached and expected:
                cached = [ln for ln in cached
                          if _line_ok(ln.get("items"), expected)
                          and _title_matches(ln.get("title"), match_title)]
            if expected >= 20 and cached and _max_ep_in_lines(cached) > expected:
                max_mode = True
                match_title = search_title if max_mode else title
            need_refresh = not cached
            if cached and _disk_need_refresh(vid):
                need_refresh = True
            if cached and expected and _max_line_items(cached) < expected:
                if time.time() - _disk_updated(vid) > 6 * 3600:
                    need_refresh = True
            if max_mode and cached and not _disk_has_max(vid):
                need_refresh = True
            bests = cached
            if need_refresh:
                cands = _pan_search_all(search_title)
                if expected >= 20:
                    cand_max = 0
                    for c in cands:
                        try:
                            cand_max = max(cand_max, _ep_estimate(c.get("title")))
                        except Exception:
                            pass
                    if cand_max > expected:
                        max_mode = True
                match_title = search_title if max_mode else title
                ranked = _rank_cands(cands, match_title, year, expected)
                bad = _disk_bad(vid)
                if bad:
                    bad_keys = set()
                    for b in bad:
                        if isinstance(b, dict):
                            bad_keys.add((b.get("kind") or "", b.get("url") or ""))
                    ranked = [c for c in ranked
                              if ((c.get("kind") or ""), (c.get("url") or "")) not in bad_keys]
                new_bests = self._pick_best_shares(ranked, expected, max_episodes=max_mode)
                if not new_bests:
                    # 常规候选全部失效时，深度展开更多盘搜3候选
                    new_bests = self._pick_best_shares(ranked, expected, deep=True, max_episodes=max_mode)
                if not new_bests:
                    # 仍无可用线路时，请求 8090 的 115 媒体库补集
                    try:
                        extra = _pan_src_8090(search_title, 8) or []
                    except Exception:
                        extra = []
                    if extra:
                        seen_keys = set(_link_key(x.get("url")) for x in cands)
                        for x in extra:
                            k = _link_key(x.get("url"))
                            if k and k not in seen_keys:
                                seen_keys.add(k)
                                cands.append(x)
                        ranked = _rank_cands(cands, match_title, year, expected)
                        if bad:
                            bkeys = set()
                            for b in bad:
                                if isinstance(b, dict):
                                    bkeys.add(((b.get("kind") or ""), (b.get("url") or "")))
                            ranked = [c for c in ranked
                                      if ((c.get("kind") or ""), (c.get("url") or "")) not in bkeys]
                        new_bests = self._pick_best_shares(ranked, expected, deep=True, max_episodes=max_mode)
                if new_bests:
                    if cached and _max_line_items(new_bests) < _max_line_items(cached):
                        bests = cached
                    else:
                        bests = new_bests
                        _disk_save_title(vid, title, year, bests, max_done=max_mode)
            if max_mode and bests:
                max_ep = 0
                for ln in bests:
                    for it in ln.get("items") or []:
                        _, ep = _ep_num(it.get("file_name", ""))
                        if ep is not None:
                            try:
                                max_ep = max(max_ep, int(ep))
                            except Exception:
                                pass
                if max_ep > expected:
                    expected = max_ep
            pic_obj = subj.get("pic") or {}
            pic = pic_obj.get("normal") or pic_obj.get("large") or ""
            if pic:
                pic = pic + PIC_SUFFIX
            countries = subj.get("countries") or []
            actors = subj.get("actors") or []
            directors = subj.get("directors") or []
            actor_names = " / ".join([str(a.get("name") or "").strip() for a in actors
                                      if isinstance(a, dict) and a.get("name")])
            director_names = " / ".join([str(d.get("name") or "").strip() for d in directors
                                         if isinstance(d, dict) and d.get("name")])
            rating = subj.get("rating") or {}
            score = rating.get("value") if isinstance(rating, dict) else ""
            remarks = ("豆瓣评分 %s" % score) if score else ""
            play_from = []
            play_url = []
            used = {}
            if bests:
                for best in bests:
                    kind = best.get("kind") or ""
                    items = [it for it in _sort_eps(best.get("items") or [])
                             if not _is_unplayable_name(it.get("file_name"))]
                    if expected:
                        items = [it for it in items
                                 if it.get("_ep") is None or int(it.get("_ep") or 0) <= expected]
                    if not items or not _line_ok(items, expected):
                        continue
                    if expected and not _title_matches(best.get("title"), match_title):
                        continue
                    label = {"UC": "UC免扫", "夸克": "夸克免扫", "移动云盘": "移动云盘", "115": "115网盘"}.get(kind, kind)
                    src = best.get("source") or ""
                    eps = []
                    link = best.get("url") or ""
                    for idx, it in enumerate(items):
                        it["cache_key"] = vid
                        if link and not it.get("link"):
                            it["link"] = link
                        name = _ep_name(it.get("file_name"), idx + 1, it.get("size"),
                                        it.get("_season", 1), it.get("_ep"))
                        pid = _ep_encode(kind, it)
                        eps.append(name + "$" + pid)
                    if expected and len(eps) < expected:
                        count_txt = "%d/%d集" % (len(eps), expected)
                    else:
                        count_txt = "%d集" % len(eps)
                    if src:
                        line_name = "%s(%s)·%s" % (label, src, count_txt)
                    else:
                        line_name = "%s·%s" % (label, count_txt)
                    if line_name in used:
                        used[line_name] += 1
                        line_name = "%s#%d" % (line_name, used[line_name])
                    else:
                        used[line_name] = 1
                    play_from.append(line_name)
                    play_url.append("#".join(eps))
            else:
                play_from.append("提示")
                play_url.append("未找到可用网盘资源$none")
            vod = {
                "vod_id": vid,
                "vod_name": title,
                "vod_pic": pic,
                "vod_year": year,
                "vod_area": " / ".join(countries) if isinstance(countries, list) else str(countries or ""),
                "vod_actor": actor_names,
                "vod_director": director_names,
                "vod_remarks": remarks,
                "vod_content": str(subj.get("intro") or ""),
                "vod_play_from": "$$$".join(play_from),
                "vod_play_url": "$$$".join(play_url),
            }
            _cache_set(ck, vod, 1800 if bests else 120)
            return {"list": [vod]}
        except Exception:
            return {"list": []}

    def _douban_subject(self, vid):
        ck = "dbsubj:" + str(vid)
        hit = _cache_get(ck)
        if hit is not None:
            return hit
        url = "%s/subject/%s?apikey=%s" % (DOUBAN_API, urllib.parse.quote(str(vid)), API_KEY)
        hdr = {"User-Agent": USER_AGENT, "Referer": REFERER, "Accept": "application/json"}
        txt = http_get(make_session(), url, timeout=12, headers=hdr)
        o = json.loads(txt)
        _cache_set(ck, o, 6 * 3600)
        return o

    def _quark_link_headers(self):
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn"}
        try:
            if getattr(self.quark, "cookie", ""):
                ck = self.quark.cookie_header()
                if ck:
                    h["Cookie"] = ck
        except Exception:
            pass
        return h

    def _quark_fresh_link(self, info):
        pwd_id = info.get("pwd_id", "")
        fid = info.get("fid", "")
        fid_token = info.get("share_fid_token", "")
        passcode = info.get("passcode", "")
        stoken = info.get("stoken", "")

        def attempt(reset):
            if reset:
                try:
                    self.quark._stoken_cache.pop(pwd_id, None)
                except Exception:
                    pass
            if stoken and not reset:
                try:
                    self.quark._stoken_cache[pwd_id] = stoken
                except Exception:
                    pass
            elif passcode:
                try:
                    self.quark.share_token(pwd_id, passcode)
                except Exception:
                    pass
            try:
                return self.quark.download_info(pwd_id, fid, fid_token) or {}
            except Exception:
                return {}

        di = attempt(False)
        if not di.get("url"):
            di = attempt(True)
        dl = str(di.get("url") or "").strip()
        return dl, self._quark_link_headers(), int(di.get("size") or 0)

    def _slow_link(self, url, headers, probe=98304, budget=0.35):
        ent = getattr(self, "_slow_cache", {}).get(url)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        slow = True
        try:
            h = dict(headers)
            h["Range"] = "bytes=0-%d" % (probe - 1)
            t0 = time.time()
            r = requests.get(url, headers=h, stream=True, timeout=(6, 10))
            if r.status_code in (200, 206):
                got = 0
                for c in r.iter_content(32768):
                    if c:
                        got += len(c)
                    if got >= probe:
                        break
                slow = got > 0 and (time.time() - t0) > budget
            try:
                r.close()
            except Exception:
                pass
        except Exception:
            pass
        if not hasattr(self, "_slow_cache"):
            self._slow_cache = {}
        self._slow_cache[url] = (slow, time.time())
        return slow

    def _proxy_alive(self, sid, timeout=5):
        if time.time() - getattr(self, "_proxy_ok_at", 0) < 300:
            return True
        if time.time() - getattr(self, "_proxy_fail_at", 0) < 60:
            return False
        try:
            sess = requests.Session()
            try:
                sess.trust_env = False
            except Exception:
                pass
            r = sess.get("%s/probe/%s" % (self._accel.base_url(), sid),
                         timeout=timeout, stream=True)
            ok = r.status_code == 200
            try:
                r.close()
            except Exception:
                pass
            if ok:
                self._proxy_ok_at = time.time()
            else:
                self._proxy_fail_at = time.time()
            return ok
        except Exception:
            self._proxy_fail_at = time.time()
            return False

    def _quark_play(self, info):
        try:
            dl, headers, size = self._quark_fresh_link(info)
            if not dl:
                return {"parse": 0, "msg": "夸克直链获取失败，请重试或换集"}
            direct = {"parse": 0, "url": dl, "header": headers}
            if not getattr(self, "accel_on", True) or not getattr(self, "_accel", None):
                return direct
            try:
                if getattr(self.quark, "cookie", "") and not self._slow_link(dl, headers):
                    return direct
                refresh = lambda: self._quark_fresh_link(info)[:2]
                sid = self._accel.register(dl, headers, size, refresh=refresh)
                if not sid or not self._proxy_alive(sid):
                    return direct
                return {"parse": 0,
                        "url": "%s/s/%s" % (self._accel.base_url(), sid),
                        "header": {"User-Agent": PC_UA}}
            except Exception:
                return direct
        except Exception:
            return {"parse": 0, "msg": "夸克播放代理失败"}

    def _expand(self, kind, link):
        try:
            ck = "expand:%s:%s" % (kind, link)
            hit = _cache_get(ck)
            if hit is not None:
                return hit
            self._ensure_engines()
            items = []
            if kind == "UC":
                items = UCDrive(getattr(self, "_uc_cookie", "")).list_videos(link, limit=500) or []
            elif kind == "夸克":
                items = QuarkDrive(getattr(self, "_quark_cookie", "")).list_videos(link, limit=500) or []
            elif kind == "移动云盘":
                items = YidongDrive().list_videos(link, limit=200, depth=4) or []
            elif kind == "115":
                items = _expand_8090(link) or []
            if items:
                items = [it for it in items if not _is_unplayable_name(it.get("file_name"))]
            if items:
                mp = re.search(r"[?&]pwd=([A-Za-z0-9]+)", link or "")
                pwd = mp.group(1) if mp else ""
                for it in items:
                    try:
                        it["passcode"] = pwd
                        it["link"] = link
                    except Exception:
                        pass
            _cache_set(ck, items, 1800 if items else 60)
            return items
        except Exception:
            return []

    def _pick_best_shares(self, ranked, expected=0, deep=False, max_episodes=False):
        try:
            by_kind = {}
            seen = set()
            for c in ranked or []:
                if c.get("_score", 0) < 0:
                    continue
                k = _link_key(c.get("url"))
                if not k or k in seen:
                    continue
                seen.add(k)
                kind = c.get("kind") or ""
                by_kind.setdefault(kind, []).append(c)
            chosen = []
            per_map = {"夸克": 4, "UC": 4, "移动云盘": 2}
            deep_map = {"夸克": 100, "UC": 20, "移动云盘": 10}
            chosen_keys = set()

            def _add(arr, n):
                for c in arr[:n]:
                    k = _link_key(c.get("url"))
                    if not k or k in chosen_keys:
                        continue
                    chosen_keys.add(k)
                    chosen.append(c)

            for kind, lst in by_kind.items():
                srcs = {}
                for c in lst:
                    srcs.setdefault(c.get("source") or "", []).append(c)
                per = per_map.get(kind, 2)
                if len(srcs) == 1:
                    per = max(per, 4)
                for src, arr in srcs.items():
                    p = per
                    if deep:
                        p = deep_map.get(kind, 10)
                        if src == "觅盘":
                            p = min(p, 8)
                    _add(arr, p)
                if max_episodes:
                    extra_n = {"夸克": 25, "UC": 12, "移动云盘": 6}.get(kind, 10)
                    extra = sorted(lst, key=lambda x: _ep_estimate(x.get("title")),
                                   reverse=True)[:extra_n]
                    _add(extra, extra_n)
            if not chosen:
                return []
            limit = 160 if deep else (64 if max_episodes else 20)
            chosen = chosen[:limit]
            results = []
            lock = threading.Lock()

            def work(c):
                items = self._expand(c.get("kind"), c.get("url"))
                if items and _line_ok(items, expected):
                    with lock:
                        results.append({"kind": c.get("kind"), "url": c.get("url"),
                                        "items": items, "title": c.get("title", ""),
                                        "source": c.get("source", "")})

            ths = []
            for c in chosen:
                th = threading.Thread(target=work, args=(c,))
                th.daemon = True
                th.start()
                ths.append(th)
            wait = 7.0 if any((c.get("kind") == "移动云盘") for c in chosen) else 2.5
            deadline = time.time() + wait
            for th in ths:
                th.join(max(0, deadline - time.time()))
            with lock:
                snapshot = list(results)
            if not snapshot:
                return []

            def key(r):
                total = 0
                for it in r.get("items") or []:
                    try:
                        total += int(it.get("size") or 0)
                    except Exception:
                        pass
                return (_ep_priority(r.get("items") or []), len(r.get("items") or []), total)

            # 每种网盘最多 2 条：合并线路补全缺集 + 最佳单分享
            by_kind_res = {}
            for r in snapshot:
                by_kind_res.setdefault(r.get("kind") or "", []).append(r)
            picked = []
            for kind, lst in by_kind_res.items():
                lst.sort(key=key, reverse=True)
                primary = lst[0]
                if len(lst) == 1:
                    picked.append(primary)
                    continue
                # 以最佳单分享为主，只补它缺少的集数，不替换已有集
                merged_items = list(primary.get("items") or [])
                seen_ep = set()
                seen_name = set()
                for it in merged_items:
                    season, ep = _ep_num(it.get("file_name", ""))
                    if ep is None:
                        seen_name.add(it.get("file_name") or "")
                    else:
                        seen_ep.add((season, ep))
                added = False
                for r in lst[1:4]:
                    for it in r.get("items") or []:
                        season, ep = _ep_num(it.get("file_name", ""))
                        if ep is None:
                            nm = it.get("file_name") or ""
                            if nm in seen_name:
                                continue
                            seen_name.add(nm)
                        else:
                            if expected and ep > expected:
                                continue
                            kk = (season, ep)
                            if kk in seen_ep:
                                continue
                            seen_ep.add(kk)
                        merged_items.append(it)
                        added = True
                if added:
                    picked.append({"kind": kind, "url": "", "items": merged_items,
                                   "title": "", "source": "合并"})
                    picked.append(primary)
                else:
                    picked.append(primary)
                    picked.append(lst[1])
            picked.sort(key=key, reverse=True)
            return picked
        except Exception:
            return []

    def _searchContent_raw(self, key, quick, pg=1):
        try:
            try:
                page = max(1, int(pg))
            except Exception:
                page = 1
            start = (page - 1) * 20
            url = "%s/search/subjects?q=%s&apikey=%s&start=%d&count=20" % (
                DOUBAN_API, urllib.parse.quote(str(key or "")), API_KEY, start)
            hdr = {"User-Agent": USER_AGENT, "Referer": REFERER, "Accept": "application/json"}
            txt = http_get(make_session(), url, timeout=10, headers=hdr)
            o = json.loads(txt)
            items = ((o.get("subjects") or {}).get("items")) or []
            out = []
            for it in items:
                t = it.get("target") or {}
                vid = str(t.get("id") or "").strip()
                title = str(t.get("title") or "").strip()
                if not vid or not title or not vid.isdigit():
                    continue
                pic = str(t.get("cover_url") or "").strip()
                if pic:
                    pic += PIC_SUFFIX
                rating = t.get("rating") or {}
                score = rating.get("value") if isinstance(rating, dict) else ""
                remarks = ("豆瓣评分 %s" % score) if score else str(t.get("null_rating_reason") or "")
                out.append({"vod_id": vid, "vod_name": title, "vod_pic": pic,
                            "vod_year": str(t.get("year") or ""), "vod_remarks": remarks})
            return out
        except Exception:
            return []

    def _drop_cache_line(self, kind, info):
        try:
            vid = info.get("cache_key") or ""
            if not vid:
                return
            _disk_remove_line(vid, kind, info.get("link") or "", info.get("fid") or "")
            _cache_del("dbdetail:" + str(vid))
        except Exception:
            pass

    def playerContent(self, flag, id, vipFlags):
        try:
            if not id:
                return {"parse": 0, "url": ""}
            pid = str(id)
            ck = "play:" + pid
            hit = _cache_get(ck)
            if hit is not None:
                return dict(hit)
            self._ensure_engines()
            kind, info = _ep_decode(pid)
            if not kind or not isinstance(info, dict):
                if pid.startswith("http"):
                    return {"parse": 0, "url": pid}
                return {"parse": 0, "url": "", "msg": "无效的播放地址"}
            rst = {}
            pwd_id = info.get("pwd_id", "")
            passcode = info.get("passcode", "")
            stoken = info.get("stoken", "")
            if kind == "UC":
                if stoken and pwd_id:
                    self.uc._stoken_cache[pwd_id] = stoken
                elif pwd_id and passcode:
                    try:
                        _, st = self.uc.share_token(pwd_id, passcode)
                        if st:
                            self.uc._stoken_cache[pwd_id] = st
                    except Exception:
                        pass
                rst = self.uc.play_anonymous(pwd_id, info.get("fid", ""),
                                             info.get("share_fid_token", ""))
                if not (isinstance(rst, dict) and rst.get("url")):
                    try:
                        self.uc._stoken_cache.pop(pwd_id, None)
                        _, st = self.uc.share_token(pwd_id, passcode)
                        if st:
                            self.uc._stoken_cache[pwd_id] = st
                        rst = self.uc.play_anonymous(pwd_id, info.get("fid", ""),
                                                     info.get("share_fid_token", ""))
                    except Exception:
                        pass
            elif kind == "夸克":
                rst = self._quark_play(info)
            elif kind == "移动云盘":
                rst = self.yd.play(info.get("fid", ""), info.get("link_id", ""))
            elif kind == "115":
                rst = {"parse": 0, "url": info.get("url") or "",
                       "header": {"User-Agent": MOBILE_UA,
                                  "Referer": HUB8090 + "/"}}
            else:
                rst = {"parse": 0, "url": ""}
            if not isinstance(rst, dict):
                rst = {"parse": 0, "url": ""}
            if rst.get("url"):
                out = {"parse": 0, "url": rst.get("url"), "header": rst.get("header") or {}}
                _cache_set(ck, out, 600)
                return out
            self._drop_cache_line(kind, info)
            return {"parse": 0, "url": "", "msg": rst.get("msg") or "获取直链失败"}
        except Exception:
            return {"parse": 0, "url": ""}

    header = {
        "Host": "frodo.douban.com",
        "Connection": "Keep-Alive",
        "Referer": REFERER,
        "User-Agent": USER_AGENT,
    }

    def localProxy(self, param):
        return [200, "video/MP2T", b"", ""]
    config = {
        "player": {},
        "filter": {
            "hot_gaia": [
                {"key": "sort", "name": "排序", "value": [
                    {"n": "热度", "v": "recommend"}, {"n": "最新", "v": "time"}, {"n": "评分", "v": "rank"},
                ]},
                {"key": "area", "name": "地区", "value": [
                    {"n": "全部", "v": "全部"}, {"n": "华语", "v": "华语"}, {"n": "欧美", "v": "欧美"},
                    {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"},
                ]},
            ],
            "tv_hot": [
                {"key": "type", "name": "分类", "value": [
                    {"n": "综合", "v": "tv_hot"}, {"n": "国产剧", "v": "tv_domestic"}, {"n": "欧美剧", "v": "tv_american"},
                    {"n": "日剧", "v": "tv_japanese"}, {"n": "韩剧", "v": "tv_korean"}, {"n": "动画", "v": "tv_animation"},
                ]},
            ],
            "anime_hot": [
                {"key": "type", "name": "分类", "value": [
                    {"n": "热门动画", "v": "tv_animation"},
                ]},
            ],
            "show_hot": [
                {"key": "type", "name": "分类", "value": [
                    {"n": "综合", "v": "show_hot"}, {"n": "国内", "v": "show_domestic"}, {"n": "国外", "v": "show_foreign"},
                ]},
            ],
            "movie": [
                {"key": "类型", "name": "类型", "value": [
                    {"n": "全部类型", "v": ""}, {"n": "喜剧", "v": "喜剧"}, {"n": "爱情", "v": "爱情"},
                    {"n": "动作", "v": "动作"}, {"n": "科幻", "v": "科幻"}, {"n": "动画", "v": "动画"},
                    {"n": "悬疑", "v": "悬疑"}, {"n": "犯罪", "v": "犯罪"}, {"n": "惊悚", "v": "惊悚"},
                    {"n": "冒险", "v": "冒险"}, {"n": "音乐", "v": "音乐"}, {"n": "历史", "v": "历史"},
                    {"n": "奇幻", "v": "奇幻"}, {"n": "恐怖", "v": "恐怖"}, {"n": "战争", "v": "战争"},
                    {"n": "传记", "v": "传记"}, {"n": "歌舞", "v": "歌舞"}, {"n": "武侠", "v": "武侠"},
                    {"n": "情色", "v": "情色"}, {"n": "灾难", "v": "灾难"}, {"n": "西部", "v": "西部"},
                    {"n": "纪录片", "v": "纪录片"}, {"n": "短片", "v": "短片"},
                ]},
                {"key": "地区", "name": "地区", "value": [
                    {"n": "全部地区", "v": ""}, {"n": "华语", "v": "华语"}, {"n": "欧美", "v": "欧美"},
                    {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"}, {"n": "中国大陆", "v": "中国大陆"},
                    {"n": "美国", "v": "美国"}, {"n": "中国香港", "v": "中国香港"}, {"n": "中国台湾", "v": "中国台湾"},
                    {"n": "英国", "v": "英国"}, {"n": "法国", "v": "法国"}, {"n": "德国", "v": "德国"},
                    {"n": "意大利", "v": "意大利"}, {"n": "西班牙", "v": "西班牙"}, {"n": "印度", "v": "印度"},
                    {"n": "泰国", "v": "泰国"}, {"n": "俄罗斯", "v": "俄罗斯"}, {"n": "加拿大", "v": "加拿大"},
                    {"n": "澳大利亚", "v": "澳大利亚"}, {"n": "爱尔兰", "v": "爱尔兰"}, {"n": "瑞典", "v": "瑞典"},
                    {"n": "巴西", "v": "巴西"}, {"n": "丹麦", "v": "丹麦"},
                ]},
                {"key": "sort", "name": "排序", "value": [
                    {"n": "近期热度", "v": "T"}, {"n": "首映时间", "v": "R"}, {"n": "高分优先", "v": "S"},
                ]},
                {"key": "年代", "name": "年代", "value": [
                    {"n": "全部年代", "v": ""}, {"n": "2026", "v": "2026"}, {"n": "2025", "v": "2025"},
                    {"n": "2024", "v": "2024"}, {"n": "2023", "v": "2023"}, {"n": "2022", "v": "2022"},
                    {"n": "2021", "v": "2021"}, {"n": "2020", "v": "2020"}, {"n": "2019", "v": "2019"},
                    {"n": "2010年代", "v": "2010年代"}, {"n": "2000年代", "v": "2000年代"}, {"n": "90年代", "v": "90年代"},
                    {"n": "80年代", "v": "80年代"}, {"n": "70年代", "v": "70年代"}, {"n": "60年代", "v": "60年代"},
                    {"n": "更早", "v": "更早"},
                ]},
            ],
            "tv": [
                {"key": "类型", "name": "类型", "value": [
                    {"n": "不限", "v": ""}, {"n": "电视剧", "v": "电视剧"}, {"n": "综艺", "v": "综艺"},
                ]},
                {"key": "电视剧形式", "name": "电视剧形式", "value": [
                    {"n": "不限", "v": ""}, {"n": "喜剧", "v": "喜剧"}, {"n": "爱情", "v": "爱情"},
                    {"n": "悬疑", "v": "悬疑"}, {"n": "动画", "v": "动画"}, {"n": "武侠", "v": "武侠"},
                    {"n": "古装", "v": "古装"}, {"n": "家庭", "v": "家庭"}, {"n": "犯罪", "v": "犯罪"},
                    {"n": "科幻", "v": "科幻"}, {"n": "恐怖", "v": "恐怖"}, {"n": "历史", "v": "历史"},
                    {"n": "战争", "v": "战争"}, {"n": "动作", "v": "动作"}, {"n": "冒险", "v": "冒险"},
                    {"n": "传记", "v": "传记"}, {"n": "剧情", "v": "剧情"}, {"n": "奇幻", "v": "奇幻"},
                    {"n": "惊悚", "v": "惊悚"}, {"n": "灾难", "v": "灾难"}, {"n": "歌舞", "v": "歌舞"},
                    {"n": "音乐", "v": "音乐"},
                ]},
                {"key": "综艺形式", "name": "综艺形式", "value": [
                    {"n": "不限", "v": ""}, {"n": "真人秀", "v": "真人秀"}, {"n": "脱口秀", "v": "脱口秀"},
                    {"n": "音乐", "v": "音乐"}, {"n": "歌舞", "v": "歌舞"},
                ]},
                {"key": "地区", "name": "地区", "value": [
                    {"n": "全部地区", "v": ""}, {"n": "华语", "v": "华语"}, {"n": "欧美", "v": "欧美"},
                    {"n": "国外", "v": "国外"}, {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"},
                    {"n": "中国大陆", "v": "中国大陆"}, {"n": "中国香港", "v": "中国香港"}, {"n": "美国", "v": "美国"},
                    {"n": "英国", "v": "英国"}, {"n": "泰国", "v": "泰国"}, {"n": "中国台湾", "v": "中国台湾"},
                    {"n": "意大利", "v": "意大利"}, {"n": "法国", "v": "法国"}, {"n": "德国", "v": "德国"},
                    {"n": "西班牙", "v": "西班牙"}, {"n": "俄罗斯", "v": "俄罗斯"}, {"n": "瑞典", "v": "瑞典"},
                    {"n": "巴西", "v": "巴西"}, {"n": "丹麦", "v": "丹麦"}, {"n": "印度", "v": "印度"},
                    {"n": "加拿大", "v": "加拿大"}, {"n": "爱尔兰", "v": "爱尔兰"}, {"n": "澳大利亚", "v": "澳大利亚"},
                ]},
                {"key": "sort", "name": "排序", "value": [
                    {"n": "近期热度", "v": "T"}, {"n": "首播时间", "v": "R"}, {"n": "高分优先", "v": "S"},
                ]},
                {"key": "年代", "name": "年代", "value": [
                    {"n": "全部", "v": ""}, {"n": "2026", "v": "2026"}, {"n": "2025", "v": "2025"},
                    {"n": "2024", "v": "2024"}, {"n": "2023", "v": "2023"}, {"n": "2022", "v": "2022"},
                    {"n": "2021", "v": "2021"}, {"n": "2020", "v": "2020"}, {"n": "2019", "v": "2019"},
                    {"n": "2010年代", "v": "2010年代"}, {"n": "2000年代", "v": "2000年代"}, {"n": "90年代", "v": "90年代"},
                    {"n": "80年代", "v": "80年代"}, {"n": "70年代", "v": "70年代"}, {"n": "60年代", "v": "60年代"},
                    {"n": "更早", "v": "更早"},
                ]},
                {"key": "平台", "name": "平台", "value": [
                    {"n": "全部", "v": ""}, {"n": "腾讯视频", "v": "腾讯视频"}, {"n": "爱奇艺", "v": "爱奇艺"},
                    {"n": "优酷", "v": "优酷"}, {"n": "湖南卫视", "v": "湖南卫视"}, {"n": "Netflix", "v": "Netflix"},
                    {"n": "HBO", "v": "HBO"}, {"n": "BBC", "v": "BBC"}, {"n": "NHK", "v": "NHK"},
                    {"n": "CBS", "v": "CBS"}, {"n": "NBC", "v": "NBC"}, {"n": "tvN", "v": "tvN"},
                ]},
            ],
            "rank_list_movie": [
                {"key": "榜单", "name": "榜单", "value": [
                    {"n": "实时热门电影", "v": "movie_real_time_hotest"}, {"n": "一周口碑电影榜", "v": "movie_weekly_best"}, {"n": "豆瓣电影Top250", "v": "movie_top250"},
                ]},
            ],
            "rank_list_tv": [
                {"key": "榜单", "name": "榜单", "value": [
                    {"n": "实时热门电视", "v": "tv_real_time_hotest"}, {"n": "华语口碑剧集榜", "v": "tv_chinese_best_weekly"}, {"n": "全球口碑剧集榜", "v": "tv_global_best_weekly"},
                    {"n": "国内口碑综艺榜", "v": "show_chinese_best_weekly"}, {"n": "国外口碑综艺榜", "v": "show_global_best_weekly"},
                ]},
            ],
        },
    }

    def searchContent(self, key, quick, pg="1"):
        data = self._searchContent_raw(key, quick, pg)
        return self._normalize_page(data, pg)

    def _normalize_page(self, data, pg):
        if not isinstance(data, dict):
            data = {"list": data if isinstance(data, list) else []}
        if not isinstance(data.get("list"), list):
            data["list"] = []
        try:
            page = max(1, int(pg))
        except Exception:
            page = 1
        if not data.get("page"):
            data["page"] = page
        if not data.get("limit"):
            data["limit"] = len(data["list"])
        if not data.get("pagecount"):
            data["pagecount"] = page + 1 if data["list"] else page
        return data
