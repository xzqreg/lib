# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '山楂4K',
  lang: 'hipy'
})
"""
"""
山楂4K（小山）TVBox / FongMi / hipy PY 源

由 shanzha-4k.js（WWPlayer 契约 7）迁移而来。协议为自实现：
  P-256 ECDH 握手 -> HKDF-SHA256 派生 signkey/bodykey
  -> 每个请求 HMAC-SHA256 签名 -> 响应 AES-256-GCM 解密

依赖：requests + Crypto（pycryptodome，安卓4 APK 已内置，import Crypto）
    桌面端若装的是 Cryptodome 也兼容；两者全缺时给明确报错。

安卓 4.x 适配（依据 安卓四依赖.txt）：
  - Python 3.8 语法（无 3.9+ 泛型注解 / removeprefix / zoneinfo）
  - class Spider 继承 base.spider.Spider，ImportError 用同签名空壳兜底
  - __init__ 吸收 query_params / t4_api 等额外参数
  - getDependence 返回 []（不依赖 pip）
  - extend 兼容 JSON 字符串 / dict，可覆盖 host 与 device_id
  - 会话缓存写多个候选目录（安卓 /sdcard 可能只读）
"""
import os
import sys
import json
import time
import re
import base64
import hashlib
import hmac
import random

try:
    import requests
except Exception:
    requests = None

try:
    from Crypto.PublicKey import ECC as _ECC
except Exception:
    _ECC = None

try:
    from Crypto.Cipher import AES as _AES
except Exception:
    try:
        from Cryptodome.Cipher import AES as _AES
    except Exception:
        _AES = None


def _need_crypto():
    if _ECC is None or _AES is None:
        raise Exception("缺少 pycryptodome：需要 Crypto.PublicKey.ECC / Crypto.Cipher.AES（安卓4 APK 已内置）")


# ============================ 协议常量 ============================
UA = "okhttp/4.12.0"
APP_VERSION = "1.0.13"
VERSION_CODE = "13"
DEVICE_RISK = "5"
APP_VERIFY_SIGN = "9D3F7BAD0E160DD63437A1D3267AE87C426700E376D505809E1055BBA42C15E9"
DEFAULT_HOST = "http://43.248.128.122:578"
SESSION_TTL = 480           # 会话有效期（秒），比服务端 600 略短
EXPIRE_HEADROOM = 60

# P-256 曲线参数（自实现点乘，避免依赖 cryptography）
_CURVE_P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffff
_CURVE_A = -3

CLASSES = [
    ("1", "电影"), ("2", "连续剧"), ("3", "综艺"), ("4", "动漫"),
    ("20", "短剧"), ("21", "少儿"), ("22", "漫剧"), ("23", "纪录片"),
]

AREAS = ["内地", "中国香港", "中国台湾", "美国", "韩国", "日本", "英国", "法国", "泰国", "印度"]
LANGS = ["国语", "英语", "日语", "韩语", "粤语"]
SORTS = [("", "默认"), ("hits", "最热"), ("score", "评分")]
YEARS = [str(y) for y in range(2026, 2009, -1)]


def _rand_hex(n):
    return "".join(random.choice("0123456789abcdef") for _ in range(n))


def _hkdf(ikm, salt, info, length):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out = b""
    t = b""
    i = 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes(bytearray([i])), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def _p256_shared_x(priv_int, peer_raw):
    """P-256 ECDH：返回共享点 x 坐标（32 字节大端）。自实现，避免额外依赖。"""
    p = _CURVE_P
    a = _CURVE_A

    def inv(x):
        return pow(x, p - 2, p)

    def add(p1, p2):
        if p1 is None:
            return p2
        if p2 is None:
            return p1
        if p1[0] == p2[0] and (p1[1] + p2[1]) % p == 0:
            return None
        if p1 == p2:
            lam = (3 * p1[0] * p1[0] + a) * inv(2 * p1[1]) % p
        else:
            lam = (p2[1] - p1[1]) * inv(p2[0] - p1[0]) % p
        x3 = (lam * lam - p1[0] - p2[0]) % p
        y3 = (lam * (p1[0] - x3) - p1[1]) % p
        return (x3, y3)

    px = int(peer_raw[1:33].hex(), 16) if hasattr(peer_raw, "hex") else None
    if px is None:
        px = int.from_bytes(peer_raw[1:33], "big")
    py = int.from_bytes(peer_raw[33:65], "big")
    res = None
    addend = (px, py)
    d = priv_int
    while d:
        if d & 1:
            res = add(res, addend)
        addend = add(addend, addend)
        d >>= 1
    if res is None:
        return b"\x00" * 32
    return res[0].to_bytes(32, "big")


def _session_cache_paths():
    out = []
    for k in ("TMPDIR", "TEMP", "TMP"):
        v = os.environ.get(k)
        if v and v not in out:
            out.append(v)
    # 安卓4 电视 /sdcard 可能只读，App 私有目录优先
    for p in ("/data/data/com.fongmi.android.tv/files",
              "/data/data/com.fongmi.android.tv/cache",
              "/sdcard/Android/data",
              "/sdcard",
              os.getcwd()):
        if p not in out:
            out.append(p)
    res = []
    for d in out:
        try:
            res.append(os.path.join(d, "shanzha4k_session.json"))
        except Exception:
            pass
    return res


try:
    from base.spider import Spider as _BaseSpider
except Exception:
    class _BaseSpider(object):
        def getDependence(self):
            return []

        def getProxyUrl(self, local=True):
            return "http://127.0.0.1:9978/proxy?do=py"

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

        def destroy(self):
            return None


class Spider(_BaseSpider):
    PAGE_SIZE = 20

    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self._ext_arg = query_params if query_params else t4_api
        self.extend = ""
        self.init("")

    def getName(self):
        return "山楂4K"

    def getDependence(self):
        return []

    # ------------------------------------------------------------ 初始化
    def init(self, extend=""):
        if not extend and getattr(self, "_ext_arg", None):
            extend = self._ext_arg
        self.extend = extend or ""
        ext = self._safe_dict(extend)
        host = str(ext.get("host") or ext.get("apiBase") or DEFAULT_HOST).strip()
        if host.startswith("//"):
            host = "http:" + host
        self.base = host.rstrip("/")
        self.device_id = str(ext.get("deviceId") or ext.get("device_id") or "").strip()
        self.sess = self._make_session()
        self.cache = {}
        # 会话（内存优先，落盘兜底）
        self.session_id = ""
        self.sign_key = None
        self.body_key = None
        self.expires_at = 0
        self._load_session()

    def destroy(self):
        try:
            if getattr(self, "sess", None) is not None:
                self.sess.close()
        except Exception:
            pass
        return None

    def _make_session(self):
        s = requests.Session()
        try:
            s.verify = False
        except Exception:
            pass
        s.headers.update({"User-Agent": UA})
        return s

    # ------------------------------------------------------------ 工具
    @staticmethod
    def _safe_dict(v):
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v.strip():
            try:
                d = json.loads(v)
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _safe_list(v):
        if v is None:
            return []
        if isinstance(v, (list, tuple)):
            return list(v)
        if isinstance(v, str):
            s = v.strip()
            if s.startswith("["):
                try:
                    d = json.loads(s)
                    if isinstance(d, list):
                        return d
                except Exception:
                    pass
            return [s] if s else []
        return [str(v)]

    @staticmethod
    def _first_id(ids):
        if isinstance(ids, (list, tuple)):
            return str(ids[0]).strip() if ids else ""
        s = str(ids or "").strip()
        if s.startswith("["):
            try:
                v = json.loads(s)
                if isinstance(v, list) and v:
                    return str(v[0]).strip()
            except Exception:
                pass
        return s.split(",")[0].strip()

    def _log(self, msg):
        try:
            print("[山楂4K] " + str(msg))
        except Exception:
            pass

    @staticmethod
    def _norm_pic(url):
        u = str(url or "").strip()
        if not u:
            return ""
        while "&amp;" in u:
            u = u.replace("&amp;", "&")
        # 服务端脏数据如 "https://a.comhttps://b.com/x.jpg"
        i1 = u.rfind("http://")
        i2 = u.rfind("https://")
        cut = max(i1, i2)
        if cut > 0:
            u = u[cut:]
        if u.startswith("//"):
            u = "https:" + u
        return u

    # ------------------------------------------------------------ 会话
    def _load_session(self):
        for p in _session_cache_paths():
            try:
                if not os.path.exists(p):
                    continue
                with open(p, "r", encoding="utf-8") as fp:
                    o = json.load(fp)
                if o.get("host") != self.base:
                    continue
                if self.device_id and o.get("deviceId") != self.device_id:
                    continue
                if float(o.get("expiresAt") or 0) <= time.time() * 1000:
                    continue
                self.device_id = o.get("deviceId") or self.device_id
                self.session_id = o.get("sessionId") or ""
                self.sign_key = bytes(bytearray.fromhex(o["signKeyHex"]))
                self.body_key = bytes(bytearray.fromhex(o["bodyKeyHex"]))
                self.expires_at = int(float(o.get("expiresAt") or 0))
                self._log("复用会话缓存 " + p)
                return
            except Exception:
                continue

    def _save_session(self):
        o = {
            "host": self.base,
            "deviceId": self.device_id,
            "sessionId": self.session_id,
            "signKeyHex": self.sign_key.hex() if self.sign_key else "",
            "bodyKeyHex": self.body_key.hex() if self.body_key else "",
            "expiresAt": self.expires_at,
        }
        for p in _session_cache_paths():
            try:
                d = os.path.dirname(p)
                if d and not os.path.isdir(d):
                    continue
                with open(p, "w", encoding="utf-8") as fp:
                    json.dump(o, fp)
                return
            except Exception:
                continue

    def _handshake(self, force_new_device=False):
        _need_crypto()
        if force_new_device or not self.device_id:
            self.device_id = _rand_hex(32)
        kp = _ECC.generate(curve="P-256")
        der = kp.public_key().export_key(format="DER")
        pub_b64 = base64.b64encode(der[26:]).decode()
        payload = json.dumps({
            "platform": "android",
            "version": APP_VERSION,
            "device_id": self.device_id,
            "client_pub": pub_b64,
            "device_brand": "Xiaomi",
            "device_manufacturer": "Xiaomi",
            "device_model": "MI 8",
            "sig_src": "java",
            "so_version": 13,
        }, separators=(",", ":"))
        r = self.sess.post(self.base + "/api/v1/security/init", data=payload.encode("utf-8"),
                           headers={"User-Agent": UA, "Content-Type": "application/json"},
                           timeout=15)
        j = r.json()
        data = j.get("data") or {}
        sid = str(data.get("session_id") or "").strip()
        server_pub = str(data.get("server_pub") or "").strip()
        if not sid or not server_pub:
            raise Exception("安全握手缺少 session_id 或 server_pub")
        raw = base64.b64decode(server_pub)
        if len(raw) != 65:
            raw = raw[26:]
        secret = _p256_shared_x(int(kp.d), raw)
        salt = sid.encode("utf-8")
        self.sign_key = _hkdf(secret, salt, b"bwv/apisec/ecdh-signkey/v1", 32)
        self.body_key = _hkdf(secret, salt, b"bwv/apisec/ecdh-bodykey/v1", 32)
        self.session_id = sid
        ttl = max(60, int(float(data.get("expires_in") or 600)) - EXPIRE_HEADROOM)
        self.expires_at = int((time.time() + ttl) * 1000)
        self._save_session()
        self._log("握手成功 sid=%s..." % sid[:16])

    def _ensure_session(self, force_renew=False, force_new_device=False):
        if not force_renew and not force_new_device:
            if self.session_id and self.sign_key and self.expires_at > time.time() * 1000:
                return
        self._handshake(force_new_device)

    # ------------------------------------------------------------ 签名请求
    def _api(self, path, query=None, method="GET", body=""):
        _need_crypto()
        from urllib.parse import quote as _q
        query = query or {}
        keys = sorted(query.keys())
        pairs = []
        for k in keys:
            v = query[k]
            if v is None or v == "":
                continue
            pairs.append(str(k) + "=" + _q(str(v), safe=""))
        qs = "&".join(pairs)
        body_bytes = (body or "").encode("utf-8")
        body_sha = hashlib.sha256(body_bytes).hexdigest()
        url = self.base + path + (("?" + qs) if qs else "")

        force_renew = False
        force_new_device = False
        last_err = ""
        for attempt in (0, 1):
            self._ensure_session(force_renew, force_new_device)
            force_renew = False
            force_new_device = False
            ts = str(int(time.time()))
            nonce = _rand_hex(32)
            sign_input = "\n".join([method, path, qs, body_sha, ts, nonce,
                                    self.device_id, self.session_id, APP_VERSION])
            sign = hmac.new(self.sign_key, sign_input.encode("utf-8"), hashlib.sha256).hexdigest()
            headers = {
                "User-Agent": UA,
                "X-Session-Id": self.session_id,
                "X-Device-Id": self.device_id,
                "X-Version-Code": VERSION_CODE,
                "X-Device-Risk": DEVICE_RISK,
                "app-os": "android",
                "app-api-verify-sign": APP_VERIFY_SIGN,
                "X-App-Version": APP_VERSION,
                "X-Timestamp": ts,
                "X-Nonce": nonce,
                "X-Sign": sign,
                "X-Body-Sha256": body_sha,
            }
            if body:
                headers["Content-Type"] = "application/json; charset=utf-8"
            try:
                if method == "POST":
                    r = self.sess.post(url, data=body_bytes, headers=headers, timeout=15)
                else:
                    r = self.sess.get(url, headers=headers, timeout=15)
                j = r.json()
            except Exception as e:
                last_err = "请求异常: %s" % e
                continue
            code = j.get("code")
            try:
                code = int(code)
            except Exception:
                code = -1
            if code in (4600, 4601, 401) and attempt == 0:
                force_renew = True
                continue
            if code == 4805 and attempt == 0:
                force_new_device = True
                continue
            if code != 1:
                raise Exception("山楂接口 %s 返回 code=%s %s" % (path, j.get("code"), j.get("msg") or ""))
            data = j.get("data")
            if isinstance(data, dict) and int(data.get("enc") or 0) == 1 and data.get("payload"):
                blob = base64.b64decode(data["payload"])
                cipher = _AES.new(self.body_key, _AES.MODE_GCM, nonce=blob[:12])
                plain = cipher.decrypt_and_verify(blob[12:-16], blob[-16:])
                j["data"] = json.loads(plain.decode("utf-8", "ignore"))
            return j
        raise Exception(last_err or ("山楂接口 %s 会话刷新后仍失败" % path))

    # ------------------------------------------------------------ 首页
    def homeContent(self, filter=False):
        classes = [{"type_id": tid, "type_name": name} for tid, name in CLASSES]
        filters = {}
        for tid, _ in CLASSES:
            filters[tid] = [
                {"key": "sort", "name": "排序", "value": [{"n": n, "v": v} for v, n in SORTS]},
                {"key": "area", "name": "地区", "value": [{"n": "全部", "v": ""}] + [{"n": a, "v": a} for a in AREAS]},
                {"key": "year", "name": "年份", "value": [{"n": "全部", "v": ""}] + [{"n": y, "v": y} for y in YEARS]},
                {"key": "lang", "name": "语言", "value": [{"n": "全部", "v": ""}] + [{"n": l, "v": l} for l in LANGS]},
            ]
        result = {"class": classes, "filters": filters}
        try:
            result["list"] = self.homeVideoContent().get("list", [])
        except Exception:
            result["list"] = []
        return result

    def homeVideoContent(self):
        try:
            return {"list": self._cate("2", 1, {})}
        except Exception:
            return {"list": []}

    # ------------------------------------------------------------ 分类
    def _cate(self, tid, page, ext):
        query = {"type_id": str(tid), "page": page, "page_size": self.PAGE_SIZE}
        for k in ("sort", "area", "year", "lang"):
            v = str(ext.get(k) or "").strip()
            if v and v not in ("全部", "默认"):
                query[k] = v
        j = self._api("/api/v1/category/videos", query, "GET", "")
        data = j.get("data") or {}
        videos = data.get("videos") or []
        out = []
        for v in videos:
            m = self._map_vod(v, tid)
            if m:
                out.append(m)
        return out

    def _map_vod(self, v, fallback_tid):
        if not isinstance(v, dict):
            return None
        vid = str(v.get("vod_id") or "").strip()
        name = str(v.get("vod_name") or "").strip()
        if not vid or not name:
            return None
        remarks = str(v.get("vod_remarks") or "").strip()
        if not remarks:
            bits = []
            if v.get("vod_year"):
                bits.append(str(v.get("vod_year")))
            if v.get("vod_area"):
                bits.append(str(v.get("vod_area")))
            remarks = "·".join(bits)
        if not remarks and v.get("vod_score"):
            remarks = "评分" + str(v.get("vod_score"))
        return {
            "vod_id": vid,
            "vod_name": name,
            "vod_pic": self._norm_pic(v.get("vod_pic")),
            "vod_remarks": remarks,
            "vod_year": str(v.get("vod_year") or "").strip()[:4],
        }

    def categoryContent(self, tid="2", pg="1", filter=False, extend=None):
        tid = str(tid or "2")
        try:
            page = max(1, int(str(pg).strip() or 1))
        except Exception:
            page = 1
        ext = self._safe_dict(extend)
        try:
            videos = self._cate(tid, page, ext)
        except Exception as e:
            self._log("categoryContent 失败: %s" % e)
            videos = []
        pagecount = page + 1 if len(videos) >= self.PAGE_SIZE else page
        if pagecount > 999:
            pagecount = 999
        filters = {}
        for k, opts in (("sort", [{"n": n, "v": v} for v, n in SORTS]),
                        ("area", [{"n": "全部", "v": ""}] + [{"n": a, "v": a} for a in AREAS]),
                        ("year", [{"n": "全部", "v": ""}] + [{"n": y, "v": y} for y in YEARS]),
                        ("lang", [{"n": "全部", "v": ""}] + [{"n": l, "v": l} for l in LANGS])):
            filters[k] = opts
        return {
            "list": videos,
            "page": page,
            "pagecount": pagecount,
            "limit": self.PAGE_SIZE,
            "total": pagecount * self.PAGE_SIZE,
            "filters": filters,
        }

    # ------------------------------------------------------------ 搜索
    def searchContent(self, key="", quick=False, pg="1"):
        key = (key or "").strip()
        if not key:
            return {"list": [], "page": 1, "pagecount": 1}
        try:
            page = max(1, int(str(pg).strip() or 1))
        except Exception:
            page = 1
        try:
            j = self._api("/api/v1/search", {"page": page, "page_size": 20, "wd": key}, "GET", "")
            data = j.get("data") or {}
            hits = data.get("hits") or []
        except Exception as e:
            self._log("searchContent 失败: %s" % e)
            hits = []
        kw = key.lower()
        hits = sorted(hits, key=lambda a: 0 if kw in str((a or {}).get("vod_name") or "").lower() else 1)
        out = []
        for v in hits:
            m = self._map_vod(v, "")
            if m:
                out.append(m)
        pagecount = page + 1 if len(out) >= 20 else page
        return {"list": out, "page": page, "pagecount": min(pagecount, 999)}

    def searchContentPage(self, *args, **kwargs):
        key = args[0] if len(args) > 0 else kwargs.get("key", "")
        quick = False
        pg = "1"
        if len(args) >= 3:
            quick, pg = args[1], args[2]
        elif len(args) == 2:
            a1 = args[1]
            if isinstance(a1, bool):
                quick = a1
            elif isinstance(a1, int) or (isinstance(a1, str) and a1.strip().isdigit()):
                pg = a1
            else:
                quick = bool(a1)
        else:
            quick = kwargs.get("quick", False)
            pg = kwargs.get("pg", kwargs.get("page", "1"))
        return self.searchContent(key, quick, pg)

    # ------------------------------------------------------------ 详情
    def detailContent(self, ids=None):
        vid = self._first_id(ids)
        if not vid:
            return {"list": []}
        try:
            j = self._api("/api/v1/video/detail", {"id": vid}, "GET", "")
            info = ((j.get("data") or {}).get("vod_info")) or {}
        except Exception as e:
            self._log("detailContent 失败: %s" % e)
            return {"list": []}
        if not isinstance(info, dict) or not info:
            return {"list": []}

        lines = self._parse_lines(info)
        is_movie = self._detect_is_movie(info, lines)
        if is_movie:
            clean = []
            for ln in lines:
                eps = [e for e in ln["episodes"] if not self._is_extra_title(e["title"])] or ln["episodes"]
                if eps:
                    clean.append({"code": ln["code"], "name": ln["name"], "episodes": eps[:1]})
            lines = clean
        else:
            fixed = []
            for ln in lines:
                eps = [e for e in ln["episodes"] if not self._is_extra_title(e["title"])] or ln["episodes"]
                fixed.append({"code": ln["code"], "name": ln["name"], "episodes": eps})
            lines = fixed

        froms, urls = [], []
        for ln in lines:
            if not ln["episodes"]:
                continue
            items = []
            for e in ln["episodes"]:
                ep = re.sub(r"[$#]+", " ", str(e["title"] or "")).strip() or "正片"
                items.append("%s$%s" % (ep, e["token"]))
            froms.append(ln["name"])
            urls.append("#".join(items))

        van = info.get("vod_actor") or ""
        vdir = info.get("vod_director") or ""
        vod = {
            "vod_id": str(info.get("vod_id") or vid),
            "vod_name": str(info.get("vod_name") or "").strip(),
            "vod_pic": self._norm_pic(info.get("vod_pic")),
            "vod_year": str(info.get("vod_year") or "").strip()[:4],
            "vod_area": str(info.get("vod_area") or "").strip(),
            "vod_actor": van,
            "vod_director": vdir,
            "vod_remarks": str(info.get("vod_remarks") or "").strip(),
            "vod_content": str(info.get("vod_content") or info.get("vod_blurb") or "").strip(),
            "vod_play_from": "$$$".join(froms) if froms else "默认",
            "vod_play_url": "$$$".join(urls),
        }
        return {"list": [vod]}

    def _parse_lines(self, info):
        raw = info.get("vod_url_with_player") or []
        lines = []
        for i, line in enumerate(raw):
            if not isinstance(line, dict):
                continue
            code = str(line.get("code") or "").strip()
            name = str(line.get("name") or "").strip() or code or ("线路%d" % (i + 1))
            url = str(line.get("url") or "").strip()
            if not url:
                continue
            eps = []
            seen = set()
            for seg in url.split("#"):
                seg = seg.strip()
                if "$" not in seg:
                    continue
                title, token = seg.split("$", 1)
                title = title.strip()
                token = token.strip()
                if not title or not token or token in seen:
                    continue
                seen.add(token)
                eps.append({"title": title, "token": token})
            if eps:
                lines.append({"code": code or ("line%d" % (i + 1)), "name": name, "episodes": eps})
        return lines

    @staticmethod
    def _is_extra_title(title):
        t = str(title or "")
        for kw in ("特辑", "花絮", "彩蛋", "番外", "预告", "先导", "幕后", "采访", "片花", "精编", "抢先看"):
            if kw in t:
                return True
        return False

    @staticmethod
    def _is_movie_version_title(title):
        t = str(title or "").strip()
        if not t:
            return False
        if re.search(r"第\s*\d+\s*[集话期]", t) or re.match(r"^(?:ep?|s\d+e)\s*\d+", t, re.I) or re.match(r"^\d{1,4}$", t):
            return False
        for kw in ("正片", "原片", "备用", "原声", "国语", "粤语", "英语", "中字", "双语",
                   "4k", "2k", "1080p", "720p", "hd", "bd", "tc", "ts", "蓝光",
                   "超清", "高清", "枪版", "未删减", "完整版", "剧场版"):
            if kw in t.lower():
                return True
        return False

    def _detect_is_movie(self, info, lines):
        if str(info.get("type_id") or "") == "1":
            return True
        has_multi = False
        total = 0
        movie_like = 0
        for ln in lines:
            eps = [e for e in ln["episodes"] if not self._is_extra_title(e["title"])] or ln["episodes"]
            if len(eps) > 1:
                all_mv = True
                for e in eps:
                    if not self._is_movie_version_title(e["title"]):
                        all_mv = False
                        break
                if not all_mv:
                    has_multi = True
            for e in eps:
                total += 1
                if self._is_movie_version_title(e["title"]):
                    movie_like += 1
        return (not has_multi) and total > 0 and movie_like == total

    # ------------------------------------------------------------ 播放
    def _ticket_url(self, token):
        j = self._api("/api/v1/vod/ticket", {}, "POST", json.dumps({"token": token}))
        ticket = str((j.get("data") or {}).get("ticket") or "").strip()
        if not ticket:
            raise Exception("取票接口未返回 ticket")
        first = ticket.split(".")[0]
        pad = (4 - len(first) % 4) % 4
        o = json.loads(base64.b64decode(first + "=" * pad).decode("utf-8", "ignore"))
        data = o.get("data") or {}
        url = str(data.get("url") or "").strip()
        parse_api = str(data.get("parse_api") or "").strip()
        if not url:
            raise Exception("票据缺少 url")
        return url, parse_api, data

    @staticmethod
    def _is_direct_media(u):
        low = str(u or "").lower()
        if not (low.startswith("http://") or low.startswith("https://")):
            return False
        return (".m3u8" in low or ".mp4" in low or ".flv" in low or "cmecloud" in low)

    def _parse_candidates(self, media_url, parse_api):
        api = str(parse_api or "")
        api = api.replace("\\u00026", "&").replace("\u0002", "").replace("\\u0002", "").strip()
        if not api:
            return []
        if api.startswith("/"):
            api = self.base + api
        from urllib.parse import quote as _q
        if "{md5}" in api:
            md5 = hashlib.md5(media_url.encode("utf-8")).hexdigest()
            return [api.replace("{md5}", md5), api.replace("{md5}", _q(media_url, safe=""))]
        return [api + _q(media_url, safe="")]

    def _resolve(self, token):
        ck = "tk|" + token
        if ck in self.cache:
            return self.cache[ck]
        url, parse_api, _ = self._ticket_url(token)
        if self._is_direct_media(url):
            self.cache[ck] = url
            return url
        for target in self._parse_candidates(url, parse_api):
            try:
                r = self.sess.get(target, headers={"User-Agent": UA}, timeout=10)
                txt = (r.text or "").strip()
                if not txt:
                    continue
                if txt.startswith("{"):
                    o = json.loads(txt)
                    real = o.get("url") or ((o.get("data") or {}).get("url") if isinstance(o.get("data"), dict) else "")
                    if isinstance(real, dict):
                        real = real.get("url") or ""
                    real = str(real or "").strip()
                    if real.startswith("http"):
                        self.cache[ck] = real
                        return real
                elif txt.startswith("http"):
                    real = txt.splitlines()[0].strip()
                    self.cache[ck] = real
                    return real
            except Exception:
                continue
        if str(url).startswith("http"):
            self.cache[ck] = url
            return url
        return ""

    def playerContent(self, flag="", id="", vipFlags=None):
        header = {"User-Agent": UA, "Referer": self.base + "/"}
        pid = str(id or "").strip()
        if not pid:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "空 id"}
        if pid.startswith("http://") or pid.startswith("https://"):
            return {"parse": 0, "playUrl": "", "url": pid, "header": header}
        if "|" in pid:
            pid = pid.rsplit("|", 1)[-1].strip()
        if "$" in pid:
            pid = pid.rsplit("$", 1)[-1].strip()
        try:
            url = self._resolve(pid)
        except Exception as e:
            self._log("playerContent 失败: %s" % e)
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": str(e)[:120]}
        if not url:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "未解析到播放地址"}
        return {"parse": 0, "playUrl": "", "url": url, "header": header}

    # ------------------------------------------------------------ 其它
    def localProxy(self, params):
        return [404, "text/plain", "", {}]

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False



if __name__ == "__main__":
    sp = Spider()
    sp.init("")
    try:
        hc = sp.homeContent(True)
        print("home classes:", [c["type_name"] for c in hc["class"]])
        print("home list:", len(hc.get("list", [])))
        c = sp.categoryContent("2", "1", True, None)
        print("cat:", len(c["list"]), "| pagecount:", c["pagecount"], "| filters dict:", isinstance(c["filters"], dict))
        if c["list"]:
            v = sp.detailContent([c["list"][0]["vod_id"]])["list"]
            if v:
                v = v[0]
                print("detail:", v["vod_name"], "| from:", v["vod_play_from"][:60])
                first = v["vod_play_url"].split("$$$")[0].split("#")[0]
                pid = first.split("$", 1)[1]
                p = sp.playerContent("", pid, None)
                print("player:", p.get("parse"), str(p.get("url"))[:80])
        se = sp.searchContent("青之花")
        print("search:", len(se["list"]))
    finally:
        sp.destroy()
