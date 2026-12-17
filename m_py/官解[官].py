#!/usr/bin/python
# -*- coding: utf-8 -*-
"""
官解（腾讯/爱奇艺/芒果/优酷 四平台聚合）
- 采集：腾讯走 TW 官采（多 host 并发竞速，哪个快用哪个）；爱奇艺/芒果/优酷走官方 API
- 播放：洛雪线路(lxyy竞速) → fy4k → 4K直解(txnp) → 原始直链
- 适配：安卓 4.x APK（Python 3.8 + requests + pycryptodome 烧进 APK）
"""
import re
import time
import json
import threading
import requests
from urllib.parse import quote, urljoin

def _log(msg):
    pass

try:
    import urllib3
    urllib3.disable_warnings()  # lxyy/txnp 均 verify=False，静默 InsecureRequestWarning
except Exception:
    pass

# 本机 IPv6 路由不可达，而 lxyy/txnp 是双栈域名——
# 解析到 IPv6 记录时请求必挂（ConnectionError 秒失败）。
# 强制 getaddrinfo 只返回 IPv4，堵死这条死路。
try:
    import socket as _socket
    _orig_getaddrinfo = _socket.getaddrinfo

    def _ipv4_only_getaddrinfo(host, *args, **kwargs):
        res = _orig_getaddrinfo(host, *args, **kwargs)
        v4 = [r for r in res if r[0] != _socket.AF_INET6]
        return v4 or res

    _socket.getaddrinfo = _ipv4_only_getaddrinfo
except Exception:
    pass

try:
    from base.spider import Spider as BaseSpider
    RUN_IN_TVBOX = True
except ImportError:
    RUN_IN_TVBOX = False
    class BaseSpider:
        def init(self, extend=""): pass
        def getName(self): return "mock"

PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
         "AppleWebKit/537.36 (KHTML, like Gecko) "
         "Chrome/120.0.0.0 Safari/537.36")
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 13; V2049A Build/TP1A.220624.014; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) "
             "Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36")

TXNP_ORIGIN = "https://art.txnp.cn"
TXNP_CACHE = {}  # page_url -> (ts, m3u8)


def _android_sdk():
    """读系统 SDK 版本；非安卓返回 0"""
    try:
        for line in open("/system/build.prop", "r", errors="ignore"):
            if line.startswith("ro.build.version.sdk="):
                return int(line.split("=", 1)[1].strip())
    except Exception:
        pass
    return 0


def _is_old_android():
    """安卓 4.x（SDK < 21）：老电视硬解 4K 会卡死，别走 4K 线路"""
    sdk = _android_sdk()
    return 0 < sdk < 21

# 通用 TTL 缓存：首页/分类/详情/搜索 5 分钟不重载
_API_CACHE = {}
_API_CACHE_TTL = 5 * 60


def _cache_get(key):
    hit = _API_CACHE.get(key)
    if hit and time.time() - hit[0] < _API_CACHE_TTL:
        return hit[1]
    return None


def _cache_set(key, val):
    _API_CACHE[key] = (time.time(), val)


# ============================================================
# txnp（洛雪解析）直解：页面提取会话 → RSA-OAEP(SHA-1) 包 AES-256-GCM 密钥 → AES-GCM 加密参数
# ============================================================
def _txnp_unescape(s):
    try:
        return json.loads('"' + s + '"')
    except Exception:
        return s


def _txnp_extract(html):
    def g(pat):
        m = re.search(pat, html)
        return m.group(1) if m else ""
    return {
        "session": g(r'window\.playerSessionToken = "([0-9a-f]+)"'),
        "ts": g(r'window\.playerApiTs = (\d+)'),
        "sign": g(r'window\.playerApiSign = "([0-9a-f]+)"'),
        "pem": _txnp_unescape(g(r'window\.playerRsaPub = "([\s\S]*?)"')),
        "pid": g(r'window\.playerSessionPid = (\d+)'),
    }


def _txnp_parse(session, video_url, main_url, page, route=None):
    import os, base64
    try:
        from Crypto.PublicKey import RSA
        from Crypto.Cipher import PKCS1_OAEP, AES
        from Crypto.Hash import SHA1
    except ImportError:
        _log("[txnp] Crypto import failed")
        return ""

    nonce = os.urandom(16).hex()
    params = {
        "url": video_url, "player_session": page["session"], "request_nonce": nonce,
        "_ts": int(page["ts"]), "_sign": page["sign"],
        "referrer": "", "referrer_state": "missing", "in_iframe": "0",
        "parent_origin": "", "ancestor_origin": "", "entrance": main_url,
        "load_sequence": 1,
        "player_session_pid": page.get("pid", ""),
    }
    if route:
        params["route"] = route
    payload_str = json.dumps(params, separators=(",", ":"))

    aes_key = os.urandom(32)
    iv = os.urandom(12)
    rsa_key = RSA.import_key(page["pem"])
    ekey = base64.b64encode(PKCS1_OAEP.new(rsa_key, hashAlgo=SHA1).encrypt(aes_key + iv)).decode()
    cipher = AES.new(aes_key, AES.MODE_GCM, nonce=iv)
    payload = base64.b64encode(cipher.encrypt(payload_str.encode()) + cipher.digest()).decode()  # ct||tag

    r = session.post(
        TXNP_ORIGIN + "/index.php?action=parse_video",
        data={"player_session": page["session"], "request_nonce": nonce, "ekey": ekey, "payload": payload},
        headers={"Origin": TXNP_ORIGIN, "Referer": main_url, "User-Agent": PC_UA},
        timeout=20, verify=False)
    _log(f"[txnp] parse_video HTTP {r.status_code} len={len(r.text)}")
    text = r.text.strip()
    if text.startswith("{"):
        data = json.loads(text)
        _log(f"[txnp] code={data.get('code')} url={str(data.get('url',''))[:60]}")
    else:
        buf = base64.b64decode(text)
        dec = AES.new(aes_key, AES.MODE_GCM, nonce=buf[:12])
        _log(f"[txnp] AES-GCM decrypt ok")
        data = json.loads(dec.decrypt_and_verify(buf[12:-16], buf[-16:]).decode())
        _log(f"[txnp] decrypted: {str(data)[:200]}")
    if data.get("code") == 200 and data.get("url"):
        return data["url"]
    return ""


def txnp_resolve(session, page_url, route=None):
    """平台播放页 → txnp 直解 m3u8。route=4K 走 4K 线路，否则默认线路。
    手机网络对 HTTPS 偶发抽风，两轮重试。"""
    if not page_url:
        return ""
    key = (route or "", page_url)
    hit = TXNP_CACHE.get(key)
    if hit and time.time() - hit[0] < 60:  # 上游直链内嵌过期时间戳，缓存 60s
        return hit[1]
    main_url = TXNP_ORIGIN + "/?url=" + quote(page_url, safe="")
    for attempt in range(2):
        try:
            r = session.get(main_url, headers={"User-Agent": PC_UA}, timeout=20, verify=False)
            page = _txnp_extract(r.text)
            if page["session"] and page["pem"]:
                break
        except Exception as e:
            _log(f"[txnp] page fetch fail attempt={attempt}: {type(e).__name__}: {str(e)[:80]}")
        page = None
        time.sleep(1)
    if not page:
        _log(f"[txnp] page extract failed, session={'yes' if page and page.get('session') else 'no'}")
        return ""
    # 4K 线路优先（txnp 上 4K 无效、4K2 才是真 4K），失败再试其余
    routes = [route] if route else []
    routes += [r for r in ("4K2", "4K", None) if r not in routes]
    for r in routes:
        try:
            url = _txnp_parse(session, page_url, main_url, page, r)
        except Exception as e:
            _log(f"[txnp] parse fail route={r}: {type(e).__name__}: {str(e)[:80]}")
            url = ""
        if url:
            TXNP_CACHE[key] = (time.time(), url)
            return url
    _log(f"[txnp] all routes failed for {page_url[:60]}")
    return ""


# ============================================================
# lxyy 兜底解析（txnp 限流时用）
# ============================================================
LXY_API = "https://jx.lxyy.club/public.php"
LXY_CALLER = "https://4k.pianku.online/"
LXY_BROWSER = "0123456789abcdef0123456789abcdef"
LXY_CODES = {"tx": "qq", "iq": "qiyi", "mg": "mgtv", "yk": "youku"}
_LXYY_LAST_ERR = ""  # 最近一次 lxyy 失败原因（排查用）

# 手动追加线路模板（加线路时复制一行改字段，线路排在洛雪后面）
# type: lxyy  = JSON 接口直解（iface=接口id，留空=默认线路）
#       direct = 原始直链（id 即 m3u8/mp4 地址，parse=0 直出）
#       resolve = GET 接口直解（url=接口地址，{url} 占位目标播放页）
MANUAL_LINES = [
    {"name": "xb4k", "type": "resolve", "key": "xb4k",
     "url": "https://api.52xiaobai.cn/api/parse.php?token=0feaf3cb89a8ca4d9a88807a5954e4d7&url={url}"},
    {"name": "fy4k", "type": "resolve", "key": "fy4k",
     "url": "https://jx4k.fuyingapi.top/api/?key=b142268618539d78bf299b65273cb043&url={url}"},
    {"name": "fy4k2", "type": "resolve", "key": "fy4k2",
     "url": "https://jx4k.fuyingapi.top/api/?key=525fd1e92faa70a9d0bea887fdbbe4b3&url={url}"},
    # {"name": "示例线路", "type": "lxyy", "key": "自定义key", "iface": ""},
    # {"name": "示例直链", "type": "direct", "key": "自定义key"},
]


def _resolve_manual(api, play_page_url, timeout=20):
    """resolve 型线路 GET 接口 → m3u8 直链，带重试与正则兜底。

    接口偶发抖动（空响应/非 JSON/限流页）会让 r.json() 直接抛异常，
    原实现一次失败即整条线路报废（电视网络上表现为「解析失效」）。
    这里两轮重试，JSON 失败再退正则抓 url，抖动不再致命。
    """
    last_err = ""
    for attempt in range(2):
        try:
            r = requests.get(api, headers={"User-Agent": PC_UA}, timeout=timeout)
            _log(f"[manual] attempt={attempt} HTTP {r.status_code} len={len(r.text)}")
            if len(r.text) < 2000:
                _log(f"[manual] body: {r.text[:200]}")
            try:
                d = r.json()
                if d:
                    _log(f"[manual] json: {str(d)[:200]}")
            except Exception:
                last_err = "响应非 JSON"
                _log(f"[manual] 非JSON: {r.text[:80]}")
                m = re.search(r'"(?:url|m3u8|data)"\s*:\s*"(https?://[^"]+)"', r.text)
                d = {"url": m.group(1)} if m else {}
            if not d:
                last_err = "空响应"
                _log(f"[manual] 空响应 attempt={attempt}")
                continue
            # 兼容扁平 {url} 与嵌套 {data:{url}} 两种结构
            url = d.get("url") or d.get("m3u8") or ""
            if not url and isinstance(d.get("data"), dict):
                url = d["data"].get("url") or d["data"].get("m3u8") or ""
            if url and str(url).startswith("http"):
                return url
            last_err = "无 url 字段"
            _log(f"[manual] 无url attempt={attempt} resp={str(d)[:100]}")
        except Exception as e:
            _log(f"[manual] exc attempt={attempt}: {type(e).__name__}: {str(e)[:80]}")
            last_err = str(e)[:80]
        if attempt == 0:
            time.sleep(1.0)
    return ""


def _is_real_media(url):
    """洛雪接口会混着返回「网页播放器地址」（svip.qlplayer.cyou/?url=…），
    这类地址当直链播必失败——HEAD 校验 Content-Type，只认真媒体。
    HEAD 异常（手机网络抽风）时保守放行：宁可错放真链，不可误杀好链。"""
    if not url:
        return False
    low = url.lower()
    if ".m3u8" in low or ".mp4" in low:
        return True
    # 洛雪自己的 HLS 代理端点（qilin-free-hls / txnp-hls）本来就是视频流，别 HEAD
    if "qilin-free-hls" in low or "txnp-hls" in low or "ticket=" in low:
        return True
    try:
        r = requests.head(url, headers={"User-Agent": PC_UA},
                         timeout=10, verify=False, allow_redirects=True)
        ct = (r.headers.get("Content-Type") or "").lower()
        return ("mpegurl" in ct) or ("video/" in ct)
    except Exception:
        return True  # HEAD 失败不判死：可能是网络抽风，真链放行


def lxyy_resolve(page_url, code="qq", iface=""):
    global _LXYY_LAST_ERR
    last = ""
    for _ in range(2):  # 手机网络偶发抽风，两轮重试
        try:
            r = requests.post(
                LXY_API,
                json={"url": page_url, "code": code, "browser": LXY_BROWSER,
                      "interface": iface, "excluded": [], "caller": LXY_CALLER},
                headers={"User-Agent": PC_UA, "Referer": "https://jx.lxyy.club/",
                         "Origin": "https://jx.lxyy.club", "Content-Type": "application/json"},
                timeout=15, verify=False)
            try:
                data = r.json()
                _log(f"[lxyy] HTTP {r.status_code} success={data.get('success')} url={str(data.get('url',''))[:60]}")
            except Exception:
                # 运行时拿到的可能不是 JSON（拦截页/编码异常）：留原文头用于排查
                snippet = (r.text or "")[:60].replace("\n", " ")
                _log(f"[lxyy] 非JSON: {snippet}")
                _LXYY_LAST_ERR = f"非JSON响应(HTTP {r.status_code}): {snippet}"
                continue
            if data.get("success") and data.get("url"):
                if _is_real_media(data["url"]):
                    return data["url"]
                last = "返回的是播放器网页地址，非视频流"
                _log(f"[lxyy] 非真媒体: {data.get('url','')[:60]}")
            else:
                last = data.get("msg") or ""
                _log(f"[lxyy] 失败: {last}")
        except Exception as e:
            _log(f"[lxyy] exc: {type(e).__name__}: {str(e)[:80]}")
            last = f"请求失败: {type(e).__name__}"
    _LXYY_LAST_ERR = last or "未知原因"
    return ""


def lxyy_race_resolve(page_url, code="qq"):
    """lxyy 竞速解析：
    - 非 4K 线路（1080 等）并发竞速，首个成功立即返回
    - 4K 名线路顺序轮询，与竞速并行，谁先成功就返回谁
    - 线程全部 daemon，退出播放器时不会拖住 Python 退出
    """
    if not page_url:
        return ""
    interfaces = lxyy_get_interfaces(page_url, code=code)

    def try_iface(iface_id):
        try:
            r = requests.post(
                LXY_API,
                json={"url": page_url, "code": code, "browser": LXY_BROWSER,
                      "interface": iface_id, "excluded": [], "caller": LXY_CALLER},
                headers={"User-Agent": PC_UA, "Referer": "https://jx.lxyy.club/",
                         "Origin": "https://jx.lxyy.club", "Content-Type": "application/json"},
                timeout=15, verify=False)
            d = r.json()
            if d.get("success") and d.get("url") and _is_real_media(d["url"]):
                return d["url"]
        except Exception:
            pass
        return ""

    fourk = [i["id"] for i in interfaces
             if i.get("id") and "4k" in (i.get("name") or "").lower()]
    normal = [i["id"] for i in interfaces
              if i.get("id") and "4k" not in (i.get("name") or "").lower()]
    if not fourk and not normal:
        return lxyy_resolve(page_url, code=code)

    box = {"url4k": "", "urlany": ""}
    ev = threading.Event()
    ev4k = threading.Event()

    def worker(iid, is4k):
        u = try_iface(iid)
        if not u:
            return
        if is4k:
            if not box["url4k"]:
                box["url4k"] = u
                ev4k.set()
        elif not box["urlany"]:
            box["urlany"] = u
        ev.set()

    for iid in fourk:                       # 4K 名线路
        threading.Thread(target=worker, args=(iid, True), daemon=True).start()
    for iid in normal:                      # 1080 等其它线路
        threading.Thread(target=worker, args=(iid, False), daemon=True).start()

    # 1080 先到也不立刻返回：等 2 秒看 4K 来不来（4K 优先）
    ev.wait(12)
    if box["url4k"]:
        return box["url4k"]
    if box["urlany"]:
        ev4k.wait(2)
        return box["url4k"] or box["urlany"]
    return lxyy_resolve(page_url, code=code)


_IFACE_CACHE = {}
_IFACE_CACHE_TTL = 5 * 60
_IFACE_DISK_TTL = 6 * 3600      # 磁盘缓存 6 小时（fetch 一次要 7 秒，别反复拉）
_IFACE_FILE = None


def _writable_file(name):
    """找一个可写目录存缓存（安卓4 源目录可能只读）"""
    global _IFACE_FILE
    if _IFACE_FILE:
        return _IFACE_FILE
    cands = []
    try:
        import os
        cands.append(os.path.dirname(os.path.abspath(__file__)))
    except Exception:
        pass
    cands += ["/data/data/com.fongmi.android.tv/files",
              "/data/data/com.fongmi.android.tv/cache",
              "/sdcard", "/tmp"]
    try:
        import tempfile
        cands.append(tempfile.gettempdir())
    except Exception:
        pass
    import os
    for d in cands:
        try:
            if not d or not os.path.isdir(d):
                continue
            t = os.path.join(d, ".lxyy_probe")
            with open(t, "w") as f:
                f.write("1")
            os.remove(t)
            _IFACE_FILE = os.path.join(d, name)
            return _IFACE_FILE
        except Exception:
            continue
    _IFACE_FILE = ""
    return ""


def _iface_disk_get(cache_key):
    try:
        import os
        p = _writable_file("lxyy_ifaces.json")
        if not p or not os.path.isfile(p):
            return None
        d = json.loads(open(p, encoding="utf-8").read())
        ts = d.get("ts", 0)
        if time.time() - ts > _IFACE_DISK_TTL:
            return None
        for i in d.get("items") or []:
            if tuple(i.get("key") or []) == cache_key:
                return i.get("ifaces") or []
    except Exception:
        pass
    return None


def _iface_disk_set(cache_key, ifaces):
    try:
        import os
        p = _writable_file("lxyy_ifaces.json")
        if not p:
            return
        items = []
        if os.path.isfile(p):
            try:
                items = json.loads(open(p, encoding="utf-8").read()).get("items") or []
            except Exception:
                items = []
        items = [i for i in items if tuple(i.get("key") or []) != cache_key]
        items.append({"key": list(cache_key), "ifaces": ifaces})
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "items": items[-20:]}, f, ensure_ascii=False)
    except Exception:
        pass


def lxyy_get_interfaces(page_url, code="qq"):
    """拿 lxyy 线路列表（json 类型线路），内存 5 分钟 + 磁盘 6 小时缓存"""
    if not page_url:
        return []
    now = time.time()
    cache_key = (code, page_url)
    if cache_key in _IFACE_CACHE:
        ts, ifaces = _IFACE_CACHE[cache_key]
        if now - ts < _IFACE_CACHE_TTL:
            return ifaces
    disk = _iface_disk_get(cache_key)
    if disk:
        _IFACE_CACHE[cache_key] = (now, disk)
        return disk
    try:
        r = requests.post(
            LXY_API,
            json={"url": page_url, "code": code, "browser": LXY_BROWSER,
                  "interface": "", "excluded": [], "caller": LXY_CALLER},
            headers={"User-Agent": PC_UA, "Referer": "https://jx.lxyy.club/",
                     "Origin": "https://jx.lxyy.club", "Content-Type": "application/json"},
            timeout=15, verify=False)
        data = r.json()
        ifaces = []
        for it in data.get("interfaces") or []:
            if it.get("type") == "json" and it.get("id"):
                ifaces.append({"id": it["id"], "name": it.get("name") or it["id"][:8]})
        if ifaces:
            _IFACE_CACHE[cache_key] = (now, ifaces)
            _iface_disk_set(cache_key, ifaces)
        return ifaces
    except Exception:
        return []


# ============================================================
# 腾讯（TW 官采，多 host 并发竞速：哪个快用哪个）
# ============================================================
class TxAdapter:
    SITE = "tx"
    SITE_NAME = "腾讯"
    CLASSES = [
        ("1", "电影"), ("2", "连续剧"), ("3", "综艺"), ("4", "动漫"),
        ("5", "少儿"), ("6", "纪录片"), ("7", "短剧"),
    ]
    HOSTS = [
        "https://cj.tianwe.cn",
        "http://testip.tianwe.cn",
    ]
    _best_host = None
    _best_host_ts = 0

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})

    def _req(self, path):
        """多 host 并发竞速：缓存命中的 host 优先，否则全发取最快，sticky 5 分钟。
        手机网络丢包率高，竞速最多 2 轮"""
        now = time.time()
        if TxAdapter._best_host and now - TxAdapter._best_host_ts < 300:
            data = self._try(TxAdapter._best_host, path)
            if data:
                return data
        results = {}
        for round_no in range(2):
            results = {}

            def probe(host):
                try:
                    t0 = time.time()
                    r = self.session.get(host.rstrip("/") + path, timeout=8)
                    dt = time.time() - t0
                    if r.status_code == 200:
                        d = r.json()
                        if isinstance(d, dict) and d.get("list"):
                            results[host] = (dt, d)
                except Exception:
                    pass

            threads = [threading.Thread(target=probe, args=(h,), daemon=True)
                       for h in self.HOSTS]
            for t in threads:
                t.start()
            for t in threads:
                t.join(8)
            if results:
                break
        if results:
            host = min(results, key=lambda h: results[h][0])  # 最快的胜出
            TxAdapter._best_host = host
            TxAdapter._best_host_ts = time.time()
            return results[host][1]
        return {}

    def _try(self, host, path):
        try:
            r = self.session.get(host.rstrip("/") + path, timeout=8)
            if r.status_code == 200:
                d = r.json()
                if isinstance(d, dict) and d.get("list"):
                    return d
        except Exception:
            pass
        return {}

    def category(self, cid, pg, ext=None):
        ext = ext or {}
        path = (f"/TWapi.php/provide/vod/?ac=detail&from=qq&t={cid}&pg={pg}"
                f"&year={ext.get('year', '')}"
                f"&area={ext.get('area', '')}"
                f"&by={ext.get('by', '')}")
        return self._req(path).get("list", [])

    def detail(self, vid):
        lst = self._req(f"/TWapi.php/provide/vod/?ac=detail&ids={vid}").get("list", [])
        return lst[0] if lst else {}

    def search(self, key, pg):
        path = f"/TWapi.php/provide/vod/?ac=detail&wd={quote(key)}&pg={pg}"
        return self._req(path).get("list", [])

    def get_filter_objects(self, cid):
        year = [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2014, -1)]
        area = [{"n": "全部", "v": ""}] + [{"n": n, "v": n} for n in
                                            ["大陆", "香港", "台湾", "美国", "韩国", "日本", "泰国"]]
        sort = [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "评分", "v": "score"}]
        return [
            {"key": "year", "name": "年份", "value": year},
            {"key": "area", "name": "地区", "value": area},
            {"key": "by", "name": "排序", "value": sort},
        ]


# ============================================================
# 爱奇艺
# ============================================================
class IqiyiAdapter:
    SITE = "iq"
    SITE_NAME = "爱奇艺"
    CLASSES = [
        ("2", "电视剧"), ("35", "短剧"), ("1", "电影"), ("6", "综艺"),
        ("15", "少儿"), ("4", "动漫"), ("37", "漫剧"), ("3", "纪录片"), ("31", "知识"),
    ]
    HOST = "https://pcw-api.iqiyi.com"

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": PC_UA,
            "Referer": "https://www.iqiyi.com/",
            "Origin": "https://www.iqiyi.com",
        })

    def category(self, cid, pg, ext=None):
        try:
            url = f"{self.HOST}/search/recommend/list?channel_id={cid}&data_type=1&page_id={pg}&retNum=24"
            r = self.session.get(url, timeout=10)
            data = r.json()
            return (data.get("data") or {}).get("list") or []
        except Exception:
            return []

    def detail_info(self, vid):
        for attempt in range(2):
            try:
                url = (f"{self.HOST}/video/video/videoinfowithuser/{vid}"
                       f"?agent_type=1&authcookie=&subkey={vid}&subscribe=1")
                r = self.session.get(url, timeout=10)
                data = r.json().get("data", {})
                if data:
                    return data
            except Exception:
                pass
            time.sleep(1)
        return {}

    def episodes(self, album_id):
        for attempt in range(2):
            try:
                all_eps, page = [], 1
                while page <= 10:
                    url = f"{self.HOST}/albums/album/avlistinfo?aid={album_id}&size=200&page={page}"
                    r = self.session.get(url, timeout=10)
                    data = r.json().get("data", {})
                    if not isinstance(data, dict) or not data.get("epsodelist"):
                        break  # 电影等无分集接口：直接跳出走兜底
                    eps = data.get("epsodelist", [])
                    all_eps.extend(eps)
                    total = data.get("total", 0)
                    if len(all_eps) >= total or len(eps) < 200:
                        break
                    page += 1
                if all_eps:
                    return all_eps
            except Exception:
                pass
            time.sleep(1)
        return []

    def episode_url(self, ep):
        return ep.get("playUrl", "")

    def search(self, key, pg):
        try:
            url = (f"https://search.video.iqiyi.com/o?if=html5&key={quote(key)}"
                   f"&pageNum={pg}&pos=1&pageSize=24&site=iqiyi")
            r = self.session.get(url, timeout=10)
            return r.json().get("data", {}).get("docinfos", [])
        except Exception:
            return []

    def get_filter_objects(self, cid):
        year = [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2014, -1)]
        area = [{"n": "全部", "v": ""}] + [{"n": n, "v": n} for n in
                                            ["大陆", "香港", "台湾", "美国", "韩国", "日本"]]
        sort = [{"n": "最热", "v": "1"}, {"n": "最新", "v": "4"}, {"n": "评分", "v": "7"}]
        return [
            {"key": "year", "name": "年份", "value": year},
            {"key": "area", "name": "地区", "value": area},
            {"key": "sort", "name": "排序", "value": sort},
        ]


# ============================================================
# 芒果
# ============================================================
class MgtvAdapter:
    SITE = "mg"
    SITE_NAME = "芒果"
    CLASSES = [
        ("2", "电视剧"), ("3", "电影"), ("1", "综艺"), ("50", "动漫"),
        ("51", "纪录片"), ("115", "教育"), ("10", "少儿"),
    ]

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": PC_UA,
            "Referer": "https://www.mgtv.com/",
        })

    def category(self, cid, pg, ext=None):
        ext = ext or {}
        try:
            url = (f"https://pianku.api.mgtv.com/rider/list/pcweb/v3"
                   f"?platform=pcweb&channelId={cid}&pn={pg}&pc=20&hudong=1"
                   f"&_support=10000000&kind=a1&area=a1"
                   f"&year={ext.get('year', 'all')}"
                   f"&sort={ext.get('sort', 'all')}"
                   f"&chargeInfo={ext.get('chargeInfo', 'all')}")
            r = self.session.get(url, timeout=10)
            return r.json().get("data", {}).get("hitDocs", [])
        except Exception:
            return []

    def detail_info(self, vid):
        # 手机网络偶发丢包，两轮重试，避免详情偶发为空
        for attempt in range(2):
            try:
                url = f"https://pcweb.api.mgtv.com/episode/list?page=1&size=50&video_id={vid}"
                r = self.session.get(url, timeout=10)
                data = r.json().get("data", {})
                if data.get("list"):
                    return data
            except Exception:
                pass
            time.sleep(1)
        return {}

    def episodes(self, vid):
        data = self.detail_info(vid)
        return data.get("list", []) or data.get("series", [])

    def episode_url(self, ep):
        u = ep.get("url", "")
        if u and not u.startswith("http"):
            u = "https://www.mgtv.com" + u
        return u

    def search(self, key, pg):
        try:
            url = f"https://mobileso.bz.mgtv.com/pc/search/v1?q={quote(key)}&pn={pg}&pc=10"
            r = self.session.get(url, timeout=10)
            return r.json().get("data", {}).get("contents", [])
        except Exception:
            return []

    def get_filter_objects(self, cid):
        year = [{"n": "全部", "v": "all"}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2004, -1)]
        sort = [{"n": "最新", "v": "c1"}, {"n": "最热", "v": "c2"}, {"n": "高分", "v": "c4"}]
        charge = [{"n": "全部", "v": "all"}, {"n": "免费", "v": "b1"},
                  {"n": "VIP", "v": "b2"}, {"n": "用券", "v": "b3"}]
        return [
            {"key": "year", "name": "年份", "value": year},
            {"key": "sort", "name": "排序", "value": sort},
            {"key": "chargeInfo", "name": "付费", "value": charge},
        ]


# ============================================================
# 优酷
# ============================================================
class YoukuAdapter:
    SITE = "yk"
    SITE_NAME = "优酷"
    CLASS_NAMES = {
        "1": "电视剧", "2": "电影", "3": "综艺", "4": "动漫",
        "5": "少儿", "6": "纪录片", "7": "文化", "8": "亲子",
        "9": "教育", "10": "搞笑", "11": "生活", "12": "体育",
        "13": "音乐", "14": "游戏",
    }
    CLASSES = [(k, v) for k, v in CLASS_NAMES.items()]

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": PC_UA,
            "Referer": "https://www.youku.com/",
        })

    def category(self, cid, pg, ext=None):
        ext = ext or {}
        try:
            params = {
                "type": self.CLASS_NAMES.get(cid, "电视剧"),
                "main_area": ext.get("main_area", ""),
                "tags": ext.get("tags", ""),
                "year": ext.get("year", ""),
                "status": ext.get("status", ""),
                "pay_type": ext.get("pay_type", ""),
                "sort": ext.get("sort", ""),
                "tag_label_name": ext.get("tag_label_name", ""),
            }
            params_str = quote(json.dumps(params, ensure_ascii=False))
            url = f"https://www.youku.com/category/data?optionRefresh=1&pageNo={pg}&params={params_str}"
            r = self.session.get(url, timeout=10)
            return r.json().get("data", {}).get("filterData", {}).get("listData", [])
        except Exception:
            return []

    def detail_info(self, vid):
        try:
            url = f"https://search.youku.com/api/search?appScene=show_episode&showIds={vid}"
            r = self.session.get(url, timeout=10)
            return r.json()
        except Exception:
            return {}

    def episodes(self, vid):
        return self.detail_info(vid).get("serisesList", [])

    def episode_url(self, ep):
        vid = ep.get("videoId", "")
        return f"https://v.youku.com/v_show/id_{vid}.html" if vid else ""

    def search(self, key, pg):
        try:
            url = f"https://search.youku.com/api/search?pg={pg}&keyword={quote(key)}"
            r = self.session.get(url, timeout=10)
            return r.json().get("pageComponentList", [])
        except Exception:
            return []

    def get_filter_objects(self, cid):
        year = [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2014, -1)]
        area = [{"n": "全部", "v": ""}] + [
            {"n": "内地", "v": "中国内地"}, {"n": "香港", "v": "中国香港"},
            {"n": "台湾", "v": "中国台湾"}, {"n": "美国", "v": "美国"},
            {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"},
        ]
        sort = [{"n": "综合", "v": ""}, {"n": "最热", "v": "7"},
                {"n": "最新", "v": "1"}, {"n": "好评", "v": "3"}]
        return [
            {"key": "year", "name": "年份", "value": year},
            {"key": "main_area", "name": "地区", "value": area},
            {"key": "sort", "name": "排序", "value": sort},
        ]


# ============================================================
# 奇迹云（采集链接匹配，qijiyun4k 线路）
# ============================================================
class QijiyunAdapter:
    SITE = "qjy"
    SITE_NAME = "奇迹云"
    CLASSES = [
        ("1", "电影"), ("2", "连续剧"), ("3", "综艺"),
        ("4", "动漫"), ("5", "少儿"), ("6", "纪录片"),
    ]

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})

    def _req(self, path):
        try:
            r = self.session.get("http://cmsyun2.qijiyun.vip" + path,
                                timeout=15, verify=False)
            return r.json()
        except Exception:
            return {}

    def category(self, cid, pg, ext=None):
        d = self._req(f"/api.php/provide/vod/?ac=list&t={cid}&pg={pg}")
        return d.get("list", [])

    def detail(self, vid):
        d = self._req(f"/api.php/provide/vod/?ac=detail&ids={vid}")
        lst = d.get("list", [])
        return lst[0] if lst else {}

    def search(self, key, pg):
        d = self._req(f"/api.php/provide/vod/?ac=list&wd={quote(key)}&pg={pg}")
        return d.get("list", [])

    def get_filter_objects(self, cid):
        year = [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2014, -1)]
        return [{"key": "year", "name": "年份", "value": year}]


# ============================================================
# 主 Spider
# ============================================================
class Spider(BaseSpider):
    PAGE_SIZE = 20
    MAX_PAGECOUNT = 999

    # 腾讯分类下追加的其他平台采集（tid → [(site, cid)])
    def init(self, extend=""):
        self.extend = extend or ""
        self.adapters = {
            "tx": TxAdapter(),
            "iq": IqiyiAdapter(),
            "mg": MgtvAdapter(),
            "yk": YoukuAdapter(),
            "qjy": QijiyunAdapter(),
        }

    def destroy(self):
        for a in self.adapters.values():
            try:
                a.session.close()
            except Exception:
                pass
        try:
            TXNP_CACHE.clear()
            _API_CACHE.clear()
            _IFACE_CACHE.clear()
        except Exception:
            pass

    @staticmethod
    def _safe_dict(v):
        if v is None: return {}
        if isinstance(v, dict): return v
        if isinstance(v, str):
            s = v.strip()
            if not s: return {}
            try:
                d = json.loads(s)
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _safe_list(v):
        if v is None: return []
        if isinstance(v, list): return v
        if isinstance(v, tuple): return list(v)
        if isinstance(v, str): return [v] if v else []
        return [str(v)]

    @staticmethod
    def _iq_pic(url):
        if not url: return ""
        try: return str(url).replace(".jpg", "_390_520.jpg?caplist=jpg,webp")
        except: return ""

    @staticmethod
    def _iq_remarks(it):
        try:
            cid = it.get("channelId")
            score_raw = it.get("score")
            score = (str(score_raw) + "分") if score_raw else ""
            if cid == 1:
                return score or str(it.get("duration", "") or "")
            if cid in (2, 4, 35, 15, 37):
                latest = it.get("latestOrder") or ""
                total = it.get("videoCount") or ""
                score_p = (score + " ") if score else ""
                if total and latest and str(latest) == str(total):
                    return score_p + str(total) + "集全"
                if total and latest:
                    return score_p + f"{latest}/{total}集"
                if latest:
                    return f"更新至{latest}集"
                return str(it.get("focus", "") or "")
            if cid == 6:
                period = it.get("period") or ""
                return f"{period}期" if period else ""
            return str(it.get("focus", "") or "")
        except Exception:
            return ""

    def getName(self): return "官解"

    def getDependence(self):
        """requests + pycryptodome 已烧进 APK，无需声明"""
        return []

    def searchContentPage(self, key, pg):
        """安卓 base.Spider 搜索分页入口"""
        return self.searchContent(key, False, pg)

    # ========== 首页 ==========
    def homeContent(self, filter=False):
        cache_key = ("home", filter)
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
        # 只显示腾讯分类（名称不带平台前缀）；其他平台采集追加到分类列表里
        classes, filters = [], {}
        adapter = self.adapters["tx"]
        for cid, cname in adapter.CLASSES:
            tid = f"tx_{cid}"
            classes.append({"type_id": tid, "type_name": cname})
            filters[tid] = adapter.get_filter_objects(cid)
        result = {"class": classes, "filters": filters}
        _cache_set(cache_key, result)
        return result

    def homeVideoContent(self):
        try:
            items = self.adapters["tx"].category("2", 1)
            return {"list": [{
                "vod_id": f"tx_{it.get('vod_id', '')}",
                "vod_name": it.get("vod_name", ""),
                "vod_pic": it.get("vod_pic", ""),
                "vod_remarks": it.get("vod_remarks", ""),
            } for it in items[:30]]}
        except Exception:
            return {"list": []}

    def _map_items(self, site, items):
        """各平台列表项 → 统一 vod 结构"""
        videos = []
        if site == "tx":
            for it in items:
                videos.append({
                    "vod_id": f"tx_{it.get('vod_id', '')}",
                    "vod_name": it.get("vod_name", ""),
                    "vod_pic": it.get("vod_pic", ""),
                    "vod_remarks": it.get("vod_remarks", ""),
                })
        elif site == "iq":
            for it in items:
                try:
                    vid = it.get("albumId") or it.get("tvId") or ""
                    if not vid: continue
                    videos.append({
                        "vod_id": f"iq_{vid}",
                        "vod_name": it.get("name", "") or "",
                        "vod_pic": self._iq_pic(it.get("imageUrl", "")),
                        "vod_remarks": self._iq_remarks(it),
                    })
                except Exception:
                    continue
        elif site == "mg":
            for it in items:
                ppid = it.get("playPartId")
                if not ppid: continue
                videos.append({
                    "vod_id": f"mg_{ppid}",
                    "vod_name": it.get("title", ""),
                    "vod_pic": it.get("img", ""),
                    "vod_remarks": it.get("updateInfo", "")
                                     or (it.get("rightCorner") or {}).get("text", ""),
                })
        elif site == "yk":
            for it in items:
                link = it.get("videoLink", "")
                m = re.search(r'id_([A-Za-z0-9=]+)', link)
                if not m: continue
                videos.append({
                    "vod_id": f"yk_{m.group(1)}",
                    "vod_name": it.get("title", ""),
                    "vod_pic": it.get("img", ""),
                    "vod_remarks": it.get("subTitle", ""),
                })
        return videos

    # ========== 分类 ==========
    def categoryContent(self, tid="1", pg="1", filter=False, extend=None):
        tid = str(tid or "1")
        try: pg_num = int(pg or 1)
        except: pg_num = 1
        ext = self._safe_dict(extend)

        cache_key = ("cat", tid, pg_num, tuple(sorted(ext.items())) if ext else ())
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

        if "_" not in tid:
            return {"list": [], "page": pg_num, "pagecount": 1, "limit": 0, "total": 0, "filters": {}}
        site, cid = tid.split("_", 1)
        adapter = self.adapters.get(site)
        if not adapter:
            return {"list": [], "page": pg_num, "pagecount": 1, "limit": 0, "total": 0, "filters": {}}

        videos = []
        try:
            items = adapter.category(cid, pg_num, ext)
            videos += self._map_items(site, items)
        except Exception as e:
            _log(f"[{site}] categoryContent 异常: {e}")

        # 筛选后为空 → 兜底：返回未筛选原列表（封面不变）
        if ext and not videos:
            try:
                items = adapter.category(cid, pg_num, {})
                videos = self._map_items(site, items)
            except Exception:
                pass

        has_next = len(videos) >= self.PAGE_SIZE
        pagecount = min(pg_num + 1 if has_next else pg_num, self.MAX_PAGECOUNT)
        filters_dict = {o["key"]: o["value"] for o in adapter.get_filter_objects(cid)}

        result = {
            "list": videos, "page": pg_num,
            "pagecount": pagecount,
            "limit": self.PAGE_SIZE,
            "total": pagecount * self.PAGE_SIZE,
            "filters": filters_dict,
        }
        if videos:  # 空列表不缓存，避免抽风锁死
            _cache_set(cache_key, result)
        return result

    # ========== 详情 ==========
    def detailContent(self, ids=None):
        ids = self._safe_list(ids)
        if not ids: return {"list": []}
        full_id = str(ids[0])
        if "_" not in full_id: return {"list": []}
        site, real_id = full_id.split("_", 1)

        cache_key = ("detail", full_id)
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

        try:
            if site == "tx": result = self._detail_tx(real_id)
            elif site == "iq": result = self._detail_iq(real_id)
            elif site == "mg": result = self._detail_mg(real_id)
            elif site == "yk": result = self._detail_yk(real_id)
            elif site == "qjy": result = self._detail_qjy(real_id)
            else: result = {"list": []}
        except Exception as e:
            _log(f"[{site}] detailContent 异常: {e}")
            result = {"list": []}
        # 空结果不缓存（避免瞬时抽风把空详情锁死 5 分钟）
        if result.get("list"):
            _cache_set(cache_key, result)
        return result

    def _build_multi_line_detail(self, site, real_id, vod_meta, ep_items):
        """线路顺序：洛雪线路 → 手动线路(MANUAL_LINES) → 4K直解 → 原始直链"""
        if not ep_items:
            return {"list": []}

        play_from_list = []
        play_url_list = []
        # 1. 洛雪线路：只返回第一条解析
        play_from_list.append("洛雪线路")
        eps = [f"{name}${site}_{real_id}_{i}_lx" for i, (name, _) in enumerate(ep_items)]
        play_url_list.append("#".join(eps))
        # 2. 手动追加线路（JSON解析等，排在洛雪之后、4K直解之前）
        for line in MANUAL_LINES:
            play_from_list.append(line["name"])
            eps = [f"{name}${site}_{real_id}_{i}_{line['key']}"
                   for i, (name, _) in enumerate(ep_items)]
            play_url_list.append("#".join(eps))
        # 3. 4K直解（txnp 4K 线路）
        play_from_list.append("4K直解")
        eps = [f"{name}${site}_{real_id}_{i}_lx4K" for i, (name, _) in enumerate(ep_items)]
        play_url_list.append("#".join(eps))
        # 4. 原始直链（走客户端本地解析）
        play_from_list.append("原始直链")
        eps = [f"{name}${site}_{real_id}_{i}_raw" for i, (name, _) in enumerate(ep_items)]
        play_url_list.append("#".join(eps))

        vod = dict(vod_meta)
        vod["vod_id"] = f"{site}_{real_id}"
        vod["vod_play_from"] = "$$$".join(play_from_list)
        vod["vod_play_url"] = "$$$".join(play_url_list)
        return {"list": [vod]}

    def _detail_tx(self, real_id):
        v = self.adapters["tx"].detail(real_id)
        if not v: return {"list": []}
        lines = v.get("vod_play_url", "").split("$$$")
        eps = lines[0].split("#") if lines else []
        ep_items = []
        for ep in eps:
            parts = ep.split("$")
            if len(parts) >= 2:
                ep_items.append((parts[0], parts[1]))
        meta = {
            "vod_name": v.get("vod_name", ""),
            "vod_pic": v.get("vod_pic", ""),
            "vod_year": v.get("vod_year", ""),
            "vod_actor": v.get("vod_actor", ""),
            "vod_director": v.get("vod_director", ""),
            "vod_content": v.get("vod_content", ""),
            "vod_remarks": v.get("vod_remarks", ""),
        }
        return self._build_multi_line_detail("tx", real_id, meta, ep_items)

    def _detail_iq(self, real_id):
        info = self.adapters["iq"].detail_info(real_id)
        if not info: return {"list": []}
        album_id = info.get("albumId", real_id)
        eps = self.adapters["iq"].episodes(album_id)
        ep_items = []
        for i, ep in enumerate(eps):
            name = ep.get("shortTitle") or f"第{ep.get('order', i + 1)}集"
            url = self.adapters["iq"].episode_url(ep)
            ep_items.append((name, url))
        if not ep_items:
            # 电影等单集条目：avlistinfo 不适用（返回参数错误），用详情自带 playUrl 兜底
            play_url = info.get("playUrl") or ""
            if play_url:
                ep_items = [("正片", play_url)]
        cats = info.get("categories") or []
        type_name = ",".join([c.get("name", "") for c in cats if c.get("name")])
        meta = {
            "vod_name": info.get("name", ""),
            "vod_pic": (info.get("imageUrl") or "").replace(".jpg", "_390_520.jpg"),
            "vod_content": info.get("description", ""),
            "vod_remarks": info.get("subtitle", "") or "",
            "type_name": type_name,
        }
        return self._build_multi_line_detail("iq", album_id, meta, ep_items)

    def _detail_mg(self, real_id):
        data = self.adapters["mg"].detail_info(real_id)
        if not data: return {"list": []}
        eps = data.get("list", [])
        ep_items = []
        for i, ep in enumerate(eps):
            name = ep.get("t4") or f"第{i + 1}集"
            url = self.adapters["mg"].episode_url(ep)
            ep_items.append((name, url))
        series = data.get("series") or [{}]
        info = data.get("info") or {}
        first = eps[0] if eps else {}
        raw_t3 = str(first.get("t3") or "")
        # t3 形如「剧名 第1集」，去掉集数后才是标题；t1 只是序号「1」，不能当标题
        t3_title = re.sub(r"\s*第\d+集$", "", raw_t3) if raw_t3 else ""
        vod_name = (
            t3_title
            or (series[0].get("name") if series and series[0].get("name") else "")
            or info.get("name")
            or (str(first.get("t1")) if first.get("t1") not in (None, "") else "")
            or raw_t3
            or f"芒果_{real_id}"
        )
        meta = {
            "vod_name": vod_name,
            "vod_pic": info.get("image") or (eps[0].get("img") if eps else ""),
            "vod_content": info.get("desc") or "",
            "vod_remarks": (series[0].get("desc") if series else "") or "",
        }
        return self._build_multi_line_detail("mg", real_id, meta, ep_items)

    def _detail_yk(self, real_id):
        data = self.adapters["yk"].detail_info(real_id)
        if not data: return {"list": []}
        eps = data.get("serisesList", [])
        ep_items = []
        for i, ep in enumerate(eps):
            name = ep.get("displayName") or ep.get("title") or f"第{i + 1}集"
            url = self.adapters["yk"].episode_url(ep)
            ep_items.append((name, url))
        # 剧名/封面：优先 titleDTO（首集或顶层），兜底首集字段
        td = (eps[0].get("titleDTO") if eps else None) or {}
        vod_name = td.get("displayName") or td.get("title") or (eps[0].get("title", "") if eps else "")
        vod_pic = (eps[0].get("titleDTO") or {}).get("vThumbUrl") if eps else ""
        if not vod_pic:
            vod_pic = eps[0].get("thumbUrl") or eps[0].get("vodImg") or "" if eps else ""
        meta = {
            "vod_name": vod_name,
            "vod_pic": vod_pic,
            "vod_content": "",
            "vod_remarks": data.get("sourceName", "优酷"),
        }
        return self._build_multi_line_detail("yk", real_id, meta, ep_items)

    def _detail_qjy(self, real_id):
        v = self.adapters["qjy"].detail(real_id)
        if not v: return {"list": []}
        # 奇迹云：播放地址即直链（mkv/m3u8），单线路「奇迹云」直出，不套解析线路
        lines = str(v.get("vod_play_url", "")).split("$$$")
        eps = lines[0].split("#") if lines else []
        ep_items = []
        for ep in eps:
            parts = ep.split("$")
            if len(parts) >= 2:
                ep_items.append((parts[0], parts[1]))
        meta = {
            "vod_name": v.get("vod_name", ""),
            "vod_pic": v.get("vod_pic", "") or "",
            "vod_content": v.get("vod_content", ""),
            "vod_remarks": v.get("vod_remarks", ""),
        }
        if not ep_items:
            return {"list": []}
        play_eps = [f"{name}$qjy_{real_id}_{i}" for i, (name, _) in enumerate(ep_items)]
        vod = dict(meta)
        vod["vod_id"] = f"qjy_{real_id}"
        vod["vod_play_from"] = "奇迹云"
        vod["vod_play_url"] = "#".join(play_eps)
        return {"list": [vod]}

    # ========== 搜索 ==========
    def searchContent(self, key="", quick=False, pg="1"):
        if not key: return {"list": []}
        try: pg_num = int(pg or 1)
        except: pg_num = 1

        cache_key = ("search", key, pg_num)
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

        # 搜索统一走 TW 官采接口（覆盖四平台），平台从结果 type_name/play_from 匹配
        results = []
        try:
            items = self.adapters["tx"].search(key, pg_num)
            for it in items:
                results.append({
                    "vod_id": f"tx_{it.get('vod_id', '')}",
                    "vod_name": it.get("vod_name", ""),
                    "vod_pic": it.get("vod_pic", "") or "",
                    "vod_remarks": it.get("vod_remarks", "") or it.get("type_name", ""),
                })
        except Exception:
            pass

        # 奇迹云采集源并入搜索
        try:
            for it in self.adapters["qjy"].search(key, pg_num):
                results.append({
                    "vod_id": f"qjy_{it.get('vod_id', '')}",
                    "vod_name": it.get("vod_name", ""),
                    "vod_pic": it.get("vod_pic", "") or "",
                    "vod_remarks": it.get("vod_remarks", "") or it.get("type_name", ""),
                })
        except Exception:
            pass

        result = {"list": results, "page": pg_num}
        if results:  # 空结果不缓存，避免抽风锁死
            _cache_set(cache_key, result)
        return result

    # ========== 播放 ==========
    def playerContent(self, flag="", id="", vipFlags=None):
        id = str(id or "")
        _log(f"playerContent: id={id}")
        # id = site_realid_idx_iface（iface 可含下划线，如 lx_4K；奇迹云无 iface，两段）
        site, _, rest = id.partition("_")
        if not site or not rest:
            return {"parse": 1, "url": "", "msg": "id 格式错误"}
        segs = rest.split("_")
        if len(segs) < 2:
            return {"parse": 1, "url": "", "msg": "id 格式错误"}
        try: idx = int(segs[1])
        except: idx = 0
        iface = "_".join(segs[2:]) if len(segs) > 2 else ""
        real_id = segs[0]

        adapter = self.adapters.get(site)
        if not adapter:
            return {"parse": 1, "url": "", "msg": "未知站点"}

        play_page_url = ""
        extra_header = {"User-Agent": PC_UA}

        if site == "tx":
            v = adapter.detail(real_id)
            lines = v.get("vod_play_url", "").split("$$$")
            eps = lines[0].split("#") if lines else []
            if idx >= len(eps):
                return {"parse": 1, "url": "", "msg": "集数越界"}
            raw = eps[idx].split("$")[1] if "$" in eps[idx] else ""
            if ".m3u8" in raw or ".mp4" in raw:
                return {"parse": 0, "url": raw,
                        "header": {"User-Agent": PC_UA, "Referer": "https://m.v.qq.com/"}}
            play_page_url = raw
            extra_header = {"User-Agent": PC_UA, "Referer": "https://m.v.qq.com/"}

        elif site == "iq":
            eps = adapter.episodes(real_id)
            if not eps:
                # 电影等单集条目：无分集接口，用详情 playUrl 兜底
                info = adapter.detail_info(real_id)
                play_page_url = info.get("playUrl") or ""
                extra_header = {"User-Agent": PC_UA, "Referer": "https://www.iqiyi.com/"}
            else:
                if idx >= len(eps):
                    return {"parse": 1, "url": "", "msg": "集数越界"}
                play_page_url = adapter.episode_url(eps[idx])
                extra_header = {"User-Agent": PC_UA, "Referer": "https://www.iqiyi.com/"}

        elif site == "mg":
            eps = adapter.episodes(real_id)
            if idx >= len(eps):
                return {"parse": 1, "url": "", "msg": "集数越界"}
            play_page_url = adapter.episode_url(eps[idx])
            extra_header = {"User-Agent": MOBILE_UA, "Referer": "https://www.mgtv.com/"}

        elif site == "yk":
            eps = adapter.episodes(real_id)
            if idx >= len(eps):
                return {"parse": 1, "url": "", "msg": "集数越界"}
            play_page_url = adapter.episode_url(eps[idx])
            extra_header = {"User-Agent": PC_UA, "Referer": "https://v.youku.com/"}

        elif site == "qjy":
            # 奇迹云：播放地址即直链（mkv/m3u8），直出不走解析
            v = adapter.detail(real_id)
            lines = str(v.get("vod_play_url", "")).split("$$$")
            eps = lines[0].split("#") if lines else []
            if idx >= len(eps):
                return {"parse": 1, "url": "", "msg": "集数越界"}
            raw = eps[idx].split("$")[1] if "$" in eps[idx] else ""
            if raw:
                return {"parse": 0, "url": raw,
                        "header": {"User-Agent": PC_UA,
                                  "Referer": "http://cmsyun2.qijiyun.vip/"}}
            return {"parse": 1, "url": "", "msg": "无法获取播放地址"}

        if not play_page_url:
            return {"parse": 1, "url": "", "msg": "无法获取播放页 URL"}

        # txnp 只接受 https，统一升级
        if play_page_url.startswith("http://"):
            play_page_url = "https://" + play_page_url[len("http://"):]

        if ".m3u8" in play_page_url or ".mp4" in play_page_url or ".mkv" in play_page_url:
            return {"parse": 0, "url": play_page_url, "header": extra_header}

        # 线路路由：自动 → 弹框；洛雪 → txnp；接口线路 → lxyy
        if iface == "auto":
            _log(f"[{site}] 第{idx}集 [自动] → 本地解析器（弹框）")
            return {"parse": 0, "jx": 1, "url": play_page_url, "header": extra_header}

        # 线路路由：洛雪线路 → lxyy 并发竞速（4K 名优先）；fy4k/手动线路 → GET 接口；4K直解 → txnp 4K；原始直链 → 本地解析
        if iface == "lx":
            _log(f"[{site}] 第{idx}集 [洛雪线路] → lxyy 并发竞速")
            m3u8 = lxyy_race_resolve(play_page_url, code=LXY_CODES.get(site, "qq"))
            if m3u8:
                return {"parse": 0, "url": m3u8, "header": extra_header}
            return {"parse": 0, "url": "",
                    "msg": f"洛雪解析失败（{_LXYY_LAST_ERR}）"}

        if iface == "lx4K":
            _log(f"[{site}] 第{idx}集 [4K直解] → txnp 4K 直解")
            try:
                import Crypto  # noqa: F401
            except ImportError:
                return {"parse": 0, "url": "", "msg": "4K直解失败：环境缺 pycryptodome"}
            m3u8 = txnp_resolve(adapter.session, play_page_url, route="4K2")
            if m3u8:
                return {"parse": 0, "url": m3u8, "header": extra_header}
            return {"parse": 0, "url": "", "msg": "4K直解失败"}

        if iface == "raw":
            _log(f"[{site}] 第{idx}集 [原始直链] → 客户端本地解析")
            return {"parse": 0, "jx": 1, "url": play_page_url, "header": extra_header}

        _log(f"[{site}] 第{idx}集 [{iface[:8]}] → 手动线路")
        for line in MANUAL_LINES:
            if line["key"] == iface:
                if line["type"] == "direct":
                    return {"parse": 0, "url": play_page_url, "header": extra_header}
                if line["type"] == "lxyy":
                    m3u8 = lxyy_resolve(play_page_url, code=LXY_CODES.get(site, "qq"),
                                      iface=line.get("iface", ""))
                    if m3u8:
                        return {"parse": 0, "url": m3u8, "header": extra_header}
                if line["type"] == "resolve":
                    api = line["url"].replace("{url}", requests.utils.quote(play_page_url, safe=""))
                    m3u8 = _resolve_manual(api, play_page_url)
                    if m3u8:
                        return {"parse": 0, "url": m3u8, "header": extra_header}
                return {"parse": 0, "url": "", "msg": "手动线路解析失败"}
        return {"parse": 0, "url": "", "msg": "未知线路"}


# ============================================================
# Termux 测试
# ============================================================
if __name__ == "__main__":
    spider = Spider()
    spider.init()
    try:
        hc = spider.homeContent(True)
        print(f"0. homeContent: {len(hc['class'])} 分类")

        res = spider.categoryContent("tx_2", "1", True, {})
        if res["list"]:
            vid = res["list"][0]["vod_id"]
            detail = spider.detailContent([vid])
            if detail["list"]:
                d = detail["list"][0]
                print(f"\n[tx] {d['vod_name']}, 线路={d['vod_play_from']}, 集数={len(d['vod_play_url'].split('#'))}")

                ep_id = d["vod_play_url"].split("#")[0].split("$")[1]
                pc = spider.playerContent(d["vod_play_from"], ep_id)
                print(f"\n   [4K直解] parse={pc.get('parse')} url={(pc.get('url') or '')[:80]}")
    finally:
        spider.destroy()
