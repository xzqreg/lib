# -*- coding: utf-8 -*-
# =============================================================================
# 小鸡看看（com.xmoebr.bdx）· TVBox / OK影视(FongMi) Python 站源
#
# 【为什么换后端】
#   老源走 https://xjggg.top/api.php/app（五头签名），实测 2026-12：
#     search / detail_v2 / playback_v2 / index/home / filter/vod / ranking 全部 200 ✓
#     decode/url/ 恒 403 "VIP权益已过期"(40302) ✗ —— 这条取链接口整体废弃了，
#     服务端对 App 自己也是 403，不是签名问题（换新包名 bdx + 证书指纹只把 401 变 403）。
#   新版 App 实际走 https://js.trgfd.cn（与「新云帧享」同一套后端 / 同一批片源）。
#
# 【链路】
#   搜索   GET  /vc/api/search/{关键词}/{页码}.json          明文
#   详情   GET  /cache/videos/{id//1000}/{id}.json           密文，AES-256-GCM
#   播放   GET  /vc/api/video/playurl?sid=&ji=&jiIndex=&...&b=
#          header vuk = md5(sid + '8' + VUK_KEY)            密文
#
#   加密：Base64 → 前 12 字节 IV、末 16 字节 tag，中间密文。GCM 数据段就是 AES-CTR
#         （计数块 IV||0x00000002 起递增），只解密不校验 tag。密钥池逐条试解，
#         解出首字符是 { 或 [ 即命中。
#
# 【关键：免费额度】
#   站点按「设备号」发额度：一个设备号只免费给 1 条直链，第 2 次起返回占位
#   https://hao.trgfd.cn/66.m3u8（不是错误码，直接是广告片）。
#   App 的做法是看 30s 广告换 8 小时；本站源的做法是**每次取链换一个新设备号**，
#   同样 1 次额度但省掉 30s，且不需要跑广告回调。实测 6 集换 6 个号 → 5~6 成功。
#
# 【分集参数】
#   ji 从 1 开始，直接映射到片源文件名（ji=5 → 6.m3u8，ji=100 → 101.m3u8）；
#   isjiid 必须为 0，传 1 会返回空。
#
# -----------------------------------------------------------------------------
# 安卓 4.x APK 适配：只用标准库 urllib + Crypto(pycryptodome)，内置纯 Python AES 兜底；
# 不用 requests/lxml/bs4；全文件 Python 3.8 语法。
# =============================================================================
import base64
import hashlib
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    from base.spider import Spider as BaseSpider
except Exception:
    try:
        # T4 / drpy-node 的二级回退路径
        from t4.base.spider import BaseSpider
    except Exception:
        class BaseSpider(object):
            pass


try:
    from Crypto.Cipher import AES as _CryptoAES
except Exception:
    _CryptoAES = None

HOST = "https://js.trgfd.cn"
BRAND = "小鸡看看"
# 站点按 baoming/packageName 发设备号；实测 baiyunvideo / qingmanvideo 都能注册出 uid，
# 而 com.xmoebr.bdx 直接返回 isnewdevice:0 不给 b。这里沿用同后端的可用包名。
PKG = "com.baiyunvideo.app"
VER = "3.4.0"
CHANNEL = "fenxiang"
MODEL = "Redmi Note 12"
VUK_KEY = "uiju6talkolp98lll7VH7yuDxih7ujh"
VUK_MIDDLE = "8"

DATA_KEYS = [
    "JPT5fjptd0qi1TZZxu53cA7XI2TvQkol",
    "qvn1u7FCfu8uao9oi80i8uVHVS8Dxih7",
    "8uiju6talkolp98lll7VH7yuDxih7ujh",
]

UA = "okhttp/4.12.0"
BASE_HEADERS = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
JSON_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json; charset=utf-8",
}
PLAY_HEADERS = {"User-Agent": UA}   # 去掉 Referer。站点大量片源分片托管在 B 站图床(i0.hdslb.com)，
# B 站按 Referer 白名单防盗链，带上 Referer: https://js.trgfd.cn/ 会让所有分片返回 403 → 无法播放。
# 去掉 Referer 后：m3u8/密钥/分片均 200，AES-128 解密得到合法 TS 流。

TIMEOUT = 9
PAGE_SIZE = 21

# 缓存时长（秒）。站点数据是静态 JSON（详情文件名带 updatedtime，一天才动一次），
# 所以详情可以放心长缓存；直链有 X-Amz-Expires=86400 / sign 有时效，取短一点。
HOME_TTL = 300
LIST_TTL = 600
DETAIL_TTL = 21600      # 6 小时：详情是静态文件，长缓存能省掉大量解密+带宽
PL_TTL = 3600           # 1 小时：实测 10 分钟前的直链仍 200，1 小时是保守值

# 一级分类（顶栏 6 个，顺序即站点频道顺序）
CLASSES = [("剧集", "剧集"), ("电影", "电影"), ("综艺", "综艺"),
           ("动漫", "动漫"), ("少儿", "少儿"), ("纪录片", "纪录片")]

FILTER_RAW = {
    "剧集": {
        "cls": "全部,爱情,古装,战争,喜剧,家庭,犯罪,武侠,冒险,动作,恐怖,悬疑,奇幻,剧情,历史,同性,短片,其他",
        "region": "全部,大陆,香港,台湾,日本,韩国,美国,泰国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015-2011,2010-2000,更早",
    },
    "电影": {
        "cls": "全部,喜剧,动作,科幻,爱情,家庭,悬疑,奇幻,剧情,恐怖,犯罪,动画,惊悚,战争,同性,冒险,灾难,其他",
        "region": "全部,大陆,香港,台湾,美国,日本,韩国,印度,泰国,英国,法国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015-2011,2010-2000,90年代,80年代,更早",
    },
    "综艺": {
        "cls": "全部,真人秀,音乐,脱口秀",
        "region": "全部,大陆,香港,台湾,日本,韩国,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015,2014,2013,2012,2011,更早",
    },
    "动漫": {
        "cls": "全部,爱情,武侠,喜剧,科幻,奇幻,家庭,热血,冒险,动作,剧情,同性,悬疑,惊悚,运动,历史,战争,动画",
        "region": "全部,大陆,日本,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,2019,2018,2017,2016,2015,2014,2013,2012,2011,更早",
    },
    "少儿": {
        "cls": "全部,看动画,玩玩具,听儿歌,看绘本,涨知识,学英语,识字拼音,好习惯,国学,做手工,冒险救援,生活日常,搞笑,动物,公主",
        "region": "全部,大陆,日本,美国,其他",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,10年代,00年代",
    },
    "纪录片": {
        "cls": "全部,自然,美食,社会,人文,历史,军事,科技,财经,探险,罪案,竞技,旅游",
        "region": "全部,大陆,海外",
        "year": "全部,2026,2025,2024,2023,2022,2021,2020,更早",
    },
}

SORTS = [("最新", "最新"), ("最热", "最热"), ("评分", "评分")]


def _options(text):
    return [{"n": x, "v": x} for x in str(text or "").split(",") if x]


def _filters():
    out = {}
    for tid, _ in CLASSES:
        raw = FILTER_RAW.get(tid) or {}
        out[tid] = [
            {"key": "cls", "name": "类型", "value": _options(raw.get("cls"))},
            {"key": "region", "name": "地区", "value": _options(raw.get("region"))},
            {"key": "year", "name": "年份", "value": _options(raw.get("year"))},
            {"key": "sort", "name": "排序", "value": [{"n": a, "v": b} for a, b in SORTS]},
        ]
    return out


_FILTER = _filters()


# ============================ 纯 Python AES-256（兜底） ============================
def _sbox_gen():
    p = [0] * 256
    l = [0] * 256
    x = 1
    for i in range(255):
        p[i] = x
        l[x] = i
        x ^= (x << 1) ^ (0x11B if x & 0x80 else 0)
        x &= 0xFF
    box = [0] * 256
    for i in range(256):
        inv = p[(255 - l[i]) % 255] if i else 0

        def rot(v, n):
            return ((v << n) | (v >> (8 - n))) & 0xFF

        box[i] = (inv ^ rot(inv, 1) ^ rot(inv, 2) ^ rot(inv, 3) ^ rot(inv, 4) ^ 0x63) & 0xFF
    return box


_SBOX = _sbox_gen()


def _gmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = ((a << 1) ^ (0x1B if a & 0x80 else 0)) & 0xFF
        b >>= 1
    return r


def _expand_key(key):
    nk, nr = 8, 14
    w = [0] * (16 * (nr + 1))
    for i in range(32):
        w[i] = key[i] & 0xFF
    rcon = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36, 0x6C, 0xD8, 0xAB, 0x4D]
    for i in range(nk, 4 * (nr + 1)):
        t = [w[(i - 1) * 4 + j] for j in range(4)]
        if i % nk == 0:
            t = [_SBOX[t[1]] ^ rcon[i // nk - 1], _SBOX[t[2]], _SBOX[t[3]], _SBOX[t[0]]]
        elif i % nk == 4:
            t = [_SBOX[t[0]], _SBOX[t[1]], _SBOX[t[2]], _SBOX[t[3]]]
        for j in range(4):
            w[i * 4 + j] = w[(i - nk) * 4 + j] ^ t[j]
    return w


def _encrypt_block(w, block):
    s = list(block)
    for i in range(16):
        s[i] ^= w[i]
    for rnd in range(1, 15):
        s = [_SBOX[x] for x in s]
        t = list(s)
        s[1], s[5], s[9], s[13] = t[5], t[9], t[13], t[1]
        s[2], s[6], s[10], s[14] = t[10], t[14], t[2], t[6]
        s[3], s[7], s[11], s[15] = t[15], t[3], t[7], t[11]
        if rnd != 14:
            for c in range(4):
                a0, a1, a2, a3 = s[c * 4:c * 4 + 4]
                s[c * 4] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
                s[c * 4 + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
                s[c * 4 + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
                s[c * 4 + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
        base = rnd * 16
        for i in range(16):
            s[i] ^= w[base + i]
    return s


def _pure_ctr(key, iv12, data):
    w = _expand_key(key[:32])
    out = bytearray(len(data))
    ctr = 2
    for off in range(0, len(data), 16):
        cb = bytearray(iv12[:12]) + bytes([0, 0, 0, 0])
        cb[12] = (ctr >> 24) & 0xFF
        cb[13] = (ctr >> 16) & 0xFF
        cb[14] = (ctr >> 8) & 0xFF
        cb[15] = ctr & 0xFF
        ctr = (ctr + 1) & 0xFFFFFFFF
        stream = _encrypt_block(w, cb)
        n = min(16, len(data) - off)
        for i in range(n):
            out[off + i] = data[off + i] ^ stream[i]
    return bytes(out)


def _gcm_open(key_str, payload):
    """GCM 数据段解密（只做 CTR，不校验 tag），与 JS 版逐字节一致。"""
    iv = payload[:12]
    body = payload[12:]
    data = body[:-16] if len(body) > 16 else body
    key = key_str.encode("utf-8")[:32]
    if _CryptoAES is not None:
        try:
            return _CryptoAES.new(key, _CryptoAES.MODE_CTR, nonce=iv, initial_value=2).encrypt(data)
        except Exception:
            pass
    return _pure_ctr(key, iv, data)


def _b64_bytes(text):
    s = re.sub(r"[^A-Za-z0-9+/]", "", str(text or ""))
    s += "=" * ((4 - len(s) % 4) % 4)
    try:
        return base64.b64decode(s)
    except Exception:
        return b""


def decrypt_text(raw, keys=None):
    """明文 JSON 原样返回；密文按密钥池逐条试解。"""
    text = str(raw if raw is not None else "").strip()
    if not text:
        return ""
    if text[0] in "[{":
        return text
    data = _b64_bytes(text)
    if len(data) < 40:
        return ""
    for key in (keys or DATA_KEYS):
        try:
            plain = _gcm_open(key, data).decode("utf-8", "ignore")
            head = plain.lstrip()[:1]
            if head in ("[", "{"):
                return plain
        except Exception:
            continue
    return ""


def _jparse(text):
    text = str(text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    end = max(text.rfind("]"), text.rfind("}"))
    if end > 0:
        try:
            return json.loads(text[:end + 1])
        except Exception:
            pass
    return None


# ============================ 网络层（无依赖，直连） ============================
_SSL_CTX = ssl.create_default_context()
_SSL_CTX.check_hostname = False
_SSL_CTX.verify_mode = ssl.CERT_NONE
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPSHandler(context=_SSL_CTX),
)


def _http(url, headers=None, body=None, timeout=TIMEOUT, retry=1):
    """返回 (状态码, 文本)。断网/超时不抛异常，状态码给 0。

    retry：连接层抖动重试次数（电视盒子/WiFi 环境常态）。HTTP 错误码不重试，
    因为 4xx/5xx 重试没意义还会放大请求量。
    """
    data = body.encode("utf-8") if isinstance(body, (bytes, bytearray)) is False and body else body
    last = (0, "")
    for attempt in range(retry + 1):
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        hdr = dict(BASE_HEADERS)
        if data:
            hdr.update(JSON_HEADERS)
        if headers:
            hdr.update({str(k): str(v) for k, v in headers.items()})
        for k, v in hdr.items():
            req.add_header(k, v)
        try:
            resp = _OPENER.open(req, timeout=timeout)
            try:
                return resp.getcode(), resp.read().decode("utf-8", "ignore")
            finally:
                resp.close()
        except urllib.error.HTTPError as err:
            try:
                return err.code, err.read().decode("utf-8", "ignore")
            except Exception:
                return err.code, ""
        except Exception:
            last = (0, "")
            if attempt < retry:
                time.sleep(0.3 * (attempt + 1))
    return last


def _alive(url, timeout=6):
    """探测直链是否还有效（只读前几字节，不下载整段）。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": BASE_HEADERS["User-Agent"],
                                                   "Range": "bytes=0-1023"})
        resp = _OPENER.open(req, timeout=timeout)
        try:
            return resp.getcode() in (200, 206)
        finally:
            resp.close()
    except Exception:
        return False



def _enc(seg):
    return urllib.parse.quote(str(seg), safe="")


def cat_path(type_, cls, region, year, sort, page):
    segs = ([type_, cls, region, year, "全部", "全部", sort, page] if type_ == "少儿"
            else [type_, cls, region, year, sort, page])
    return "/cache/zhaopian/" + "/".join(_enc(s) for s in segs) + ".json"


def home_path():
    return "/cache/channel/" + _enc("首页") + ".json"


def search_path(kw, page):
    return "/vc/api/search/" + _enc(kw) + "/%d.json" % page


def detail_path(vid):
    return "/cache/videos/%d/%s.json?version=%s&baoming=%s&channel=%s" % (
        int(vid) // 1000, vid, _enc(VER), _enc(PKG), CHANNEL)


# ============================ 设备链 ============================
def _md5(text):
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


DEV = {"inited": False, "unlocked": False, "b": "", "uid": 0, "dc": "", "ndev": "", "t": 0.0}
DEV_LOCK = threading.RLock()
DEV_INFLIGHT = [None]


def device_code(seed=""):
    # 站点按「设备」发放免费额度：固定指纹一旦被站点记成老设备就恒返回
    # 10306「请下载正版或观看广告」，永远拿不到直链；因此这里按安装随机生成，
    # 只在被站点拒播时才换一个（见 play_url），不会无节制刷设备。
    raw = "%s|%s|%s|%s" % (seed or "install", PKG, time.time(), os.urandom(8).hex())
    return _md5(raw)[:16]


def dev_base():
    return {
        "baoming": PKG, "packageName": PKG, "version": VER, "channel": CHANNEL,
        "uid": DEV["uid"], "deviceCode": DEV["dc"], "newDeviceCode": DEV["ndev"],
        "b": DEV["b"], "androidId": DEV["dc"], "modelName": MODEL,
    }


def register(force=False):
    with DEV_LOCK:
        if not force and DEV["b"] and time.time() - DEV["t"] < 3600:
            return True
        if not DEV["dc"]:
            DEV["dc"] = device_code()
        body = json.dumps({
            "packageName": PKG, "baoming": PKG, "version": VER, "channel": CHANNEL,
            "uid": 0, "modelName": MODEL, "isOld000": 0,
            "deviceCode": DEV["dc"], "newDeviceCode": "",
        }, ensure_ascii=False, separators=(",", ":"))
    code, text = _http(HOST + "/vc/api/device/isnew", body=body, timeout=TIMEOUT)
    obj = _jparse(decrypt_text(text))
    data = (obj or {}).get("data") or {}
    if not data.get("b"):
        return False
    with DEV_LOCK:
        DEV["b"] = str(data.get("b"))
        DEV["uid"] = data.get("uid") or 0
        DEV["ndev"] = str(data.get("newDeviceCode") or "")
        DEV["t"] = time.time()
        DEV["inited"] = True
    return True


def unlock_ad():
    """广告解锁：5 个请求，只在站点拒播时补跑。"""
    if not DEV["b"]:
        return False
    if DEV["unlocked"] and time.time() - DEV["t"] < 3600:
        return True
    try:
        _http(HOST + "/vc/api/getadjson", body=json.dumps(dev_base(), separators=(",", ":")),
              timeout=TIMEOUT)
        for act in ("show", "clicked", "closed"):
            body = dev_base()
            body["dongzhuo"] = act
            _http(HOST + "/vc/api/addadian", body=json.dumps(body, separators=(",", ":")),
                  timeout=TIMEOUT)
        for s in (0, 1):
            body = {"uid": DEV["uid"], "androidId": DEV["dc"], "newDeviceCode": DEV["ndev"],
                    "b": DEV["b"], "leixing": 1, "baoming": PKG, "channel": CHANNEL,
                    "version": VER, "shiji": s}
            _http(HOST + "/vc/api/tongjiguanggao", body=json.dumps(body, separators=(",", ":")),
                  timeout=TIMEOUT)
        DEV["unlocked"] = True
        return True
    except Exception:
        return False


def ensure_device(unlock=True, force=False):
    with DEV_LOCK:
        if not force and DEV["inited"] and DEV["b"] and time.time() - DEV["t"] < 3600:
            ok = True
        else:
            ok = register(force=force)
        if ok and unlock and not DEV["unlocked"]:
            threading.Thread(target=unlock_ad, daemon=True).start()
        return ok


# ============================ 解析 ============================
def fix_url(url):
    s = str(url or "").strip()
    if not s:
        return ""
    if s.startswith("http://"):
        return "https://" + s[7:]
    if s.startswith("https://"):
        return s
    if s.startswith("/"):
        return HOST + s
    return s


def clean_text(value):
    text = re.sub(r"<[^>]+>", "", str(value if value is not None else ""))
    text = text.replace("&nbsp;", " ")
    return " ".join(text.split()).strip()


def parse_item(item, def_type=""):
    if not isinstance(item, dict):
        return None
    vid = str(item.get("videoId") or item.get("id") or "").strip()
    name = clean_text(item.get("videoName") or item.get("name") or "")
    if not vid or not name:
        return None
    return {
        "vod_id": vid,
        "vod_name": name,
        "vod_pic": fix_url(item.get("fengmiantu") or item.get("dahengtu") or ""),
        "vod_remarks": clean_text(item.get("newchapter") or item.get("serialDesc") or item.get("remarks") or ""),
        "type_name": clean_text(item.get("typeName") or item.get("class") or def_type),
        "vod_year": str(item.get("year") or ""),
        "vod_area": str(item.get("region") or ""),
        "vod_actor": str(item.get("actor") or item.get("yanyuan") or ""),
        "vod_score": str(item.get("score") or ""),
        "_blurb": clean_text(item.get("shortBlurb") or item.get("blurb") or ""),
    }


def parse_list(arr, def_type=""):
    out, seen = [], set()
    if not isinstance(arr, list):
        return out
    for item in arr:
        vod = parse_item(item, def_type)
        if not vod or vod["vod_id"] in seen:
            continue
        seen.add(vod["vod_id"])
        out.append(vod)
    return out


def build_vod(detail, vid, fb=None, lines=None):
    """构造 vod。lines 传线路号列表（如 [0,1,2,3]），每条形一条 vod_play_from。

    集标识格式：vid|idx|ji|y   （ji 是集序号从 1 开始；y 是线路号，空=随便挑一条）
    """
    fb = fb or {}
    name = clean_text(detail.get("videoName") or detail.get("name") or fb.get("vod_name") or ("影片" + vid))
    play = detail.get("playUrlList") if isinstance(detail.get("playUrlList"), list) else []
    eps, total = [], 0
    for i, ep in enumerate(play):
        ep = ep if isinstance(ep, dict) else {}
        nm = clean_text(ep.get("name") or "").replace("$", " ").replace("#", " ")
        if not nm:
            nm = str(i + 1)
        if nm.isdigit():
            nm = "第%s集" % nm
        # ★ ji 必须传「集序号」(1-based)，不能传 playUrlList 里的 ji 字段。
        #   那个字段是内部资源 id（如 3865140），传进去站点返回 10408「无版权」。
        #   实测：ji=1 → 第1集，ji=2 → 第2集，对剧集和动漫都成立。
        eps.append("%s$%s|%d|%d" % (nm, vid, i, i + 1))
        total += 1
    year = str(detail.get("year") or fb.get("vod_year") or "")
    area = str(detail.get("region") or fb.get("vod_area") or "")
    typ = clean_text(detail.get("class") or detail.get("subTypeName") or detail.get("typeName") or fb.get("type_name") or "")
    actor = clean_text(detail.get("actor") or fb.get("vod_actor") or "")
    remarks = clean_text(detail.get("remarks") or detail.get("serialDesc") or fb.get("vod_remarks") or "")
    blurb = clean_text(detail.get("blurb") or detail.get("shortBlurb") or fb.get("_blurb") or "")
    content = blurb + ("\n" + clean_text(detail.get("duo")) if detail.get("duo") else "")

    # 多线路：每条线一套完整分集，集标识后缀带上线路号
    if lines:
        froms, urls = [], []
        for y in lines:
            cells = []
            for cell in eps:
                nm, tok = cell.split("$", 1)
                cells.append("%s$%s|%d" % (nm, tok, y))
            froms.append(LINE_NAMES.get(y, "线路%d" % (y + 1)))
            urls.append("#".join(cells))
        play_from = "$$$".join(froms)
        play_url = "$$$".join(urls)
    else:
        play_from = BRAND
        play_url = "#".join(eps)

    vod = {
        "vod_id": str(vid),
        "vod_name": name,
        "vod_pic": fix_url(detail.get("fengmiantu") or detail.get("dahengtu") or fb.get("vod_pic") or ""),
        "type_name": typ,
        "vod_year": year,
        "vod_area": area,
        "vod_lang": "",
        "vod_actor": actor,
        "vod_director": "",
        "vod_score": str(detail.get("score") or fb.get("vod_score") or ""),
        "vod_content": content,
        "vod_remarks": remarks or ("%d 集" % total if total else "暂无集数"),
        "vod_play_from": play_from,
        "vod_play_url": play_url,
    }
    return vod, play, total


def _line_sig(self, vid, eps):
    """取某线路首集直链的「文件路径」作为判重指纹。

    注意：不能直接用完整 URL —— 直链带 sign/token/X-Amz-Signature 等时效参数，
    同一个文件每次取的 URL 都不同，比对永远不相等。
    去掉 query 后的 path 才代表"同一个文件"。
    """
    if not eps:
        return ""
    tok = (eps[0] or {}).get("url") or ""
    if not tok:
        return ""
    try:
        parts = tok.split("|")
        if len(parts) >= 3:
            u, _msg = self.play_url(parts[0], int(parts[1]), parts[2],
                                    int(parts[3]) if len(parts) > 3 else None)
            if not u:
                return ""
            pu = urllib.parse.urlparse(u)
            if not pu.netloc:
                return ""
            # 同一 host + path 视为同一文件；cmecloud 这类对象存储的 key 在 path 里
            return pu.netloc + pu.path
    except Exception:
        pass
    return ""


def _dedup_and_order(vod, sigs, keep4k_first=True):
    """按直链指纹去重 + 把 4K 线路提到最前。

    sigs: [(线路名, 指纹)]，指纹相同的视为同一源。
    """
    froms = (vod.get("vod_play_from") or "").split("$$$")
    urls = (vod.get("vod_play_url") or "").split("$$$")
    if len(froms) != len(urls):
        return vod
    seen = {}
    keep = []
    for i, f in enumerate(froms):
        sig = sigs[i][1] if i < len(sigs) else ""
        if sig:
            if sig in seen:
                continue          # 同直链，丢掉
            seen[sig] = f
        keep.append(i)
    if keep4k_first:
        def rank(i):
            f = froms[i]
            if "4K" in f.upper():
                return 0
            return 1
        keep.sort(key=rank)
    vod["vod_play_from"] = "$$$".join(froms[i] for i in keep)
    vod["vod_play_url"] = "$$$".join(urls[i] for i in keep)
    return vod


def pick_urls(obj):
    """playurl 返回里挑直链：实测多数片子的 urlarr 是 null，真链在 data.url。"""
    if (obj or {}).get("code") not in (0, None):
        return []
    data = (obj or {}).get("data") or (obj or {}).get("result") or {}
    out = []

    def push(value):
        s = str(value or "").strip()
        # 站点拒播时会给占位值 "http://" / 广告片 66.m3u8，必须挡掉。
        # 实测占位域名是 hao.trgfd.cn（旧代码只挡了 v.trgfd.cn，漏了）
        if not re.match(r"^https?://[A-Za-z0-9]", s, re.I):
            return
        if "trgfd.cn/66.m3u8" in s or s.rstrip("/").endswith("/66.m3u8"):
            return
        if s not in out:
            out.append(s)

    arr = data.get("urlarr")
    if isinstance(arr, list):
        for u in arr:
            push(u)
    elif isinstance(arr, str):
        for u in re.split(r"[,\s]+", arr):
            push(u)
    for key in ("url", "m3u8", "playUrl"):
        push(data.get(key))
    # https 优先，壳播放器兼容性更好；站点分片源多数只有 http，保留兜底
    return [u for u in out if u.lower().startswith("https://")] + \
           [u for u in out if not u.lower().startswith("https://")]


# ============================ 缓存 ============================
# 两层：内存 dict（快）+ 磁盘 json（跨重启）。壳子进程被系统杀掉重启后，
# 详情不用重新拉一遍（省解密 + 省带宽），直链也能继续用一小时。
_CACHE = {}
_CACHE_LOCK = threading.Lock()
_CACHE_FILE = os.path.join(
    os.environ.get("XJK_CACHE_DIR") or os.path.dirname(os.path.abspath(__file__)),
    "xjk_cache.json")
_CACHE_LOADED = [False]
_CACHE_MAX = 400        # 内存总条目硬上限（含 keep=True 的详情）
_CACHE_SAVE_MIN = 30    # 落盘最小间隔（秒），避免每次详情都写盘
_CACHE_LAST_SAVE = [0.0]
_DISK_KEEP_KEYS = ("detail7:",)   # 只有详情落盘；直链有时效且体积大，不落盘
# 缓存格式版本：详情结构变了就 +1，旧缓存自动失效（否则用户会一直看到老结构）
_CACHE_VER = 7



def _cache_load():
    if _CACHE_LOADED[0]:
        return
    _CACHE_LOADED[0] = True
    try:
        obj = json.loads(open(_CACHE_FILE, encoding="utf-8").read())
        # 版本不匹配就整份丢弃：老缓存里的详情是旧结构（单线路、ji 用资源 id），
        # 继续用会让用户看到"只有一条线"或"取链 10408"。
        if obj.get("ver") != _CACHE_VER:
            return
        now = time.time()
        for k, v in (obj.get("items") or {}).items():
            if not isinstance(v, list) or len(v) != 2:
                continue
            ts, val = v
            # 只恢复还在 TTL 内的详情
            if k.startswith("detail7:") and now - ts < DETAIL_TTL:
                _CACHE[k] = (ts, val)
    except Exception:
        pass


def _cache_save(force=False):
    """详情落盘。节流到 _CACHE_SAVE_MIN 一次，避免频繁写盘（盒子闪存很慢）。"""
    now = time.time()
    if not force and now - _CACHE_LAST_SAVE[0] < _CACHE_SAVE_MIN:
        return
    _CACHE_LAST_SAVE[0] = now
    try:
        items = {}
        for k, (ts, val) in list(_CACHE.items()):
            if k.startswith(_DISK_KEEP_KEYS) and now - ts < DETAIL_TTL:
                items[k] = [ts, val]
        if not items:
            return
        tmp = _CACHE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps({"ver": _CACHE_VER, "items": items}, ensure_ascii=False))
        os.replace(tmp, _CACHE_FILE)
    except Exception:
        pass


def _cget(key, ttl):
    _cache_load()
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if not item:
            return None
        if time.time() - item[0] > ttl:
            _CACHE.pop(key, None)
            return None
        return item[1]


def _cset(key, value, keep=False):
    _cache_load()
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        # 硬上限：先淘汰「非详情」，仍超才淘汰详情里最老的。
        # 详情是静态文件，重拉要解密+下载，比直链贵，所以优先保它。
        if len(_CACHE) > _CACHE_MAX:
            over = len(_CACHE) - _CACHE_MAX
            order = sorted(_CACHE, key=lambda x: _CACHE[x][0])
            drop = [k for k in order if not k.startswith(_DISK_KEEP_KEYS)][:over]
            for k in drop:
                _CACHE.pop(k, None)
            if len(_CACHE) > _CACHE_MAX:
                for k in sorted(_CACHE, key=lambda x: _CACHE[x][0])[:len(_CACHE) - _CACHE_MAX]:
                    _CACHE.pop(k, None)
    if key.startswith(_DISK_KEEP_KEYS):
        _cache_save()
    return value



def _as_dict(value):
    """extend 兼容：安卓传 JSON 字符串，桌面传 dict，可能为 None/其他类型。

    安卓 4.x APK 的 categoryContent(tid, pg, filter, extend) 里 extend 是字符串，
    直接 .get() 会 AttributeError；桌面上是 dict，直接 json.loads 会 TypeError。
    """
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            obj = json.loads(value)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def _as_page(pg):
    """页码兼容：可能是 int / "1" / "1.0" / None / ""。"""
    try:
        text = str(pg if pg is not None else "1").strip()
    except Exception:
        return 1
    if not text:
        return 1
    text = text.split(".")[0]
    try:
        num = int(text)
    except Exception:
        digits = re.sub(r"\D", "", text)
        num = int(digits) if digits else 1
    return num if num >= 1 else 1


# ============================ 多线路 ============================
# playurl 的 y 参数就是线路号，实测 0~3 有效，>=4 返回 10410（无此线路）。
# 每条线路背后的真实源不同（yuanName）：
#   y=0 coze    cz.eiuytyu.top      自有 CDN，m3u8
#   y=1 yunpan  cmecloud 云盘       整段 mp4，画质最好
#   y=2 bbnb    cdn222.trgfd.cn     备用 CDN
#   y=3 wp      cmecloud 云盘       与 yunpan 常同源
# 注意：不同影片的线路集合不一样（有的片 y=0 是 yunpan、y=1 是 kknb、y=3 直接没有），
# 所以不能硬编码哪条线有什么，只能"按 y 逐条试，试到有链为止"。
# 代价：每条线路各消耗一个设备号额度（每号只给 1 条链），
# 因此线路探测结果要缓存，避免每次播放把 4 条线全试一遍。
LINE_MAX = 4
LINE_TTL = 21600        # 6 小时：线路可用性变化很慢
LINE_NAMES = {0: "线路1", 1: "线路2", 2: "线路3", 3: "线路4"}


# ============================ 4K 增强（XFY / 橘汁网关） ============================
# 为什么需要：
#   本文件主源（js.trgfd.cn）的 playurl 只有 y=0..3，实测 y=1 与 y=3 是同一个文件、
#   最高码率仅 0.97Mbps —— 没有 4K。真正的 4K 在「新云帧享」体系的另一套分发上
#   （vodPlayFrom = newxfyun，token 前缀 xfy-），入口由橘汁网关 gdsaj.hzhcbkj.cn 提供，
#   需要 注册/登录 + RSA 签名 + protobuf 请求。实测该线 3.60Mbps（普通线 0.97Mbps）。
#
# 实现方式：把橘汁客户端原样以 base64 嵌入，运行时 exec 到独立命名空间
#   —— 这样它的 HOST/UA/PKG/_http 等名字与本文件完全隔离，零冲突风险。
# 失败静默：橘汁挂了、匹配不到、没 4K，都对主源零影响（只是少一条线）。
# 关掉：JZ4K_ON = False

JZ4K_ON = True
DEDUP_ON = True      # 去掉同一直链的重复线路，并把 4K 提到最前
LIVE_ON = True       # 并入橘汁直播（21 个频道：CCTV/卫视/体育/少儿/电影/新闻/各省）
JZ_LIVE_TID = 25     # 橘汁的直播分类 id（源作者误把它当动漫了）
LIVE_TTL = 1800      # 直播列表缓存 30 分钟（频道不常变）
LIVE_TID = "live"    # 本源的直播分类 type_id
JZ_HOST = 'https://gdsaj.hzhcbkj.cn'   # 橘汁网关（4K / 直播都走它）
JZ_LINE_KEY = 'xfy4k'
JZ_LINE_NAME = '4K(XFY)'
JZ_TTL = 10800
_JZ_G = {}
_JZ_SP = {'obj': None, 'ok': False, 'tried': 0.0, 'warming': False}
_JZ_LOCK2 = threading.Lock()

_JZ_SRC_B64 = (
    'IyAtKi0gY29kaW5nOiB1dGYtOCAtKi0KIyDmqZjmsYHop4bpopEgVFZCb3gvQVZCb3ggc3BpZGVyCiMg5L+u5aSN54mI77ya5Y67'
    '6Zmk56ys5LiJ5pa55Yqg5a+G5bqT56Gs5L6d6LWWKOe6ryBQeXRob24g5a6e546wIEFFUy9SU0Ep44CBCiMgICAgICAgICAgaW5p'
    'dCDpmLbmrrXkuI3ogZTnvZHjgIHlvILluLjlhajpg6jlsLHlnLDlkJ7mjonjgIHmlrnms5Xnrb7lkI3lr7npvZAgQVZCb3gg6LCD'
    '55So5aWR57qm44CCCmltcG9ydCBqc29uCmltcG9ydCByZQppbXBvcnQgc3lzCmltcG9ydCB0aW1lCmltcG9ydCBiYXNlNjQKaW1w'
    'b3J0IG9zCmltcG9ydCBzdHJpbmcKaW1wb3J0IHJhbmRvbQppbXBvcnQgaGFzaGxpYgppbXBvcnQgdXJsbGliLnJlcXVlc3QKaW1w'
    'b3J0IHVybGxpYi5wYXJzZQoKdHJ5OgogICAgZnJvbSBiYXNlLnNwaWRlciBpbXBvcnQgU3BpZGVyIGFzIF9CYXNlCmV4Y2VwdCBF'
    'eGNlcHRpb246CiAgICBjbGFzcyBfQmFzZToKICAgICAgICBwYXNzCgojIC0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t'
    'LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0g5Yqg5a+G5bGCCiMgQVZCb3ggMS4zLjAg55qEIHBpcCDlj6rluKYgbHht'
    'bC9yZXF1ZXN0cy9weXF1ZXJ577yM5rKh5pyJIHB5Y3J5cHRvZG9tZeOAggojIOWOn+aWh+S7tuWcqOaooeWdl+mhtuWxgiBgZnJv'
    'bSBDcnlwdG8uLi5gIOebtOaOpeaKiuaVtOS4qua6kOWNoeWcqOWvvOWFpemYtuauteOAggojIOeOsOWcqO+8muiDveeUqCBDcnlw'
    'dG8g5bCx55So77yI6KGM5Li65LiO5Y6f5p2l5a6M5YWo5LiA6Ie077yJ77yM5rKh5pyJ5bCx55So5YaF572u57qvIFB5dGhvbiDl'
    'rp7njrDjgIIKdHJ5OgogICAgZnJvbSBDcnlwdG8uUHVibGljS2V5IGltcG9ydCBSU0EgYXMgX0NyeXB0b1JTQQogICAgZnJvbSBD'
    'cnlwdG8uQ2lwaGVyIGltcG9ydCBQS0NTMV92MV81IGFzIF9DcnlwdG9QS0NTMQogICAgZnJvbSBDcnlwdG8uQ2lwaGVyIGltcG9y'
    'dCBBRVMgYXMgX0NyeXB0b0FFUwogICAgX0hBVkVfQ1JZUFRPID0gVHJ1ZQpleGNlcHQgRXhjZXB0aW9uOgogICAgX0hBVkVfQ1JZ'
    'UFRPID0gRmFsc2UKCgpkZWYgX3BhZChkYXRhLCBibG9jaz0xNik6CiAgICAiIiJQS0NTIzcg5aGr5YWF77yI5LiOIENyeXB0by5V'
    'dGlsLlBhZGRpbmcucGFkIOS4gOiHtO+8iSIiIgogICAgbiA9IGJsb2NrIC0gKGxlbihkYXRhKSAlIGJsb2NrKQogICAgcmV0dXJu'
    'IGRhdGEgKyBieXRlcyhbbl0pICogbgoKCmRlZiBfdW5wYWQoZGF0YSwgYmxvY2s9MTYpOgogICAgbiA9IGRhdGFbLTFdCiAgICBp'
    'ZiAwIDwgbiA8PSBibG9jayBhbmQgbGVuKGRhdGEpID49IG46CiAgICAgICAgcmV0dXJuIGRhdGFbOi1uXQogICAgcmV0dXJuIGRh'
    'dGEKCgpkZWYgX2dmX3RhYmxlcygpOgogICAgYWxvZyA9IFswXSAqIDI1NgogICAgbG9nID0gWzBdICogMjU2CiAgICB4ID0gMQog'
    'ICAgZm9yIGkgaW4gcmFuZ2UoMjU1KToKICAgICAgICBhbG9nW2ldID0geAogICAgICAgIGxvZ1t4XSA9IGkKICAgICAgICBoID0g'
    'KCh4IDw8IDEpIF4gKDB4MUIgaWYgKHggJiAweDgwKSBlbHNlIDApKSAmIDB4RkYKICAgICAgICB4ID0gaCBeIHgKICAgIHJldHVy'
    'biBhbG9nLCBsb2cKCgpkZWYgX21rX3Nib3goKToKICAgIGFsb2csIGxvZyA9IF9nZl90YWJsZXMoKQogICAgc2JveCA9IFswXSAq'
    'IDI1NgogICAgZm9yIGkgaW4gcmFuZ2UoMjU2KToKICAgICAgICBpZiBpID09IDA6CiAgICAgICAgICAgIHMgPSAwCiAgICAgICAg'
    'ZWxzZToKICAgICAgICAgICAgcyA9IGFsb2dbKDI1NSAtIGxvZ1tpXSkgJSAyNTVdCiAgICAgICAgciA9IHMKICAgICAgICBmb3Ig'
    'XyBpbiByYW5nZSg0KToKICAgICAgICAgICAgcyA9ICgocyA8PCAxKSB8IChzID4+IDcpKSAmIDB4RkYKICAgICAgICAgICAgciBe'
    'PSBzCiAgICAgICAgc2JveFtpXSA9IHIgXiAweDYzCiAgICByZXR1cm4gc2JveAoKCl9TQk9YID0gX21rX3Nib3goKQoKCmRlZiBf'
    'eHRpbWUoYSk6CiAgICByZXR1cm4gKChhIDw8IDEpIF4gMHgxQikgJiAweEZGIGlmIChhICYgMHg4MCkgZWxzZSAoYSA8PCAxKSAm'
    'IDB4RkYKCgpkZWYgX211bChhLCBiKToKICAgIHIgPSAwCiAgICB3aGlsZSBiOgogICAgICAgIGlmIGIgJiAxOgogICAgICAgICAg'
    'ICByIF49IGEKICAgICAgICBhID0gX3h0aW1lKGEpCiAgICAgICAgYiA+Pj0gMQogICAgcmV0dXJuIHIKCgpkZWYgX2tleV9leHBh'
    'bnNpb24oa2V5KToKICAgIG5rID0gbGVuKGtleSkgLy8gNAogICAgbnIgPSBuayArIDYKICAgIHcgPSBbbGlzdChrZXlbNCAqIGk6'
    'NCAqIGkgKyA0XSkgZm9yIGkgaW4gcmFuZ2UobmspXQogICAgcmNvbiA9IDEKICAgIGZvciBpIGluIHJhbmdlKG5rLCA0ICogKG5y'
    'ICsgMSkpOgogICAgICAgIHQgPSBsaXN0KHdbaSAtIDFdKQogICAgICAgIGlmIGkgJSBuayA9PSAwOgogICAgICAgICAgICB0ID0g'
    'dFsxOl0gKyB0WzoxXQogICAgICAgICAgICB0ID0gW19TQk9YW2JdIGZvciBiIGluIHRdCiAgICAgICAgICAgIHRbMF0gXj0gcmNv'
    'bgogICAgICAgICAgICByY29uID0gX3h0aW1lKHJjb24pCiAgICAgICAgZWxpZiBuayA+IDYgYW5kIGkgJSBuayA9PSA0OgogICAg'
    'ICAgICAgICB0ID0gW19TQk9YW2JdIGZvciBiIGluIHRdCiAgICAgICAgdy5hcHBlbmQoW3dbaSAtIG5rXVtqXSBeIHRbal0gZm9y'
    'IGogaW4gcmFuZ2UoNCldKQogICAgcmV0dXJuIHcsIG5yCgoKZGVmIF9hZGRfcm91bmRfa2V5KHN0YXRlLCB3LCBybmQpOgogICAg'
    'Zm9yIGMgaW4gcmFuZ2UoNCk6CiAgICAgICAga3cgPSB3WzQgKiBybmQgKyBjXQogICAgICAgIGZvciByIGluIHJhbmdlKDQpOgog'
    'ICAgICAgICAgICBzdGF0ZVtyICsgNCAqIGNdIF49IGt3W3JdCgoKZGVmIF9zdWJfYnl0ZXMoc3RhdGUpOgogICAgZm9yIGkgaW4g'
    'cmFuZ2UoMTYpOgogICAgICAgIHN0YXRlW2ldID0gX1NCT1hbc3RhdGVbaV1dCgoKZGVmIF9zaGlmdF9yb3dzKHN0YXRlKToKICAg'
    'ICMgQUVTIOihjOenu+S9je+8muesrCByIOihjOW+queOr+W3puenuyByIOS9je+8iHN0YXRlIOS4uuWIl+S4u+W6jyBmbGF0IOe0'
    'ouW8lSByICsgNGPvvIkKICAgIGZvciByIGluIHJhbmdlKDEsIDQpOgogICAgICAgIHJvdyA9IFtzdGF0ZVtyICsgNCAqIGNdIGZv'
    'ciBjIGluIHJhbmdlKDQpXQogICAgICAgIGZvciBjIGluIHJhbmdlKDQpOgogICAgICAgICAgICBzdGF0ZVtyICsgNCAqIGNdID0g'
    'cm93WyhjICsgcikgJSA0XQoKCmRlZiBfbWl4X2NvbHVtbnMoc3RhdGUpOgogICAgZm9yIGMgaW4gcmFuZ2UoNCk6CiAgICAgICAg'
    'YSA9IFtzdGF0ZVtyICsgNCAqIGNdIGZvciByIGluIHJhbmdlKDQpXQogICAgICAgIHN0YXRlWzAgKyA0ICogY10gPSBfbXVsKGFb'
    'MF0sIDIpIF4gX211bChhWzFdLCAzKSBeIGFbMl0gXiBhWzNdCiAgICAgICAgc3RhdGVbMSArIDQgKiBjXSA9IGFbMF0gXiBfbXVs'
    'KGFbMV0sIDIpIF4gX211bChhWzJdLCAzKSBeIGFbM10KICAgICAgICBzdGF0ZVsyICsgNCAqIGNdID0gYVswXSBeIGFbMV0gXiBf'
    'bXVsKGFbMl0sIDIpIF4gX211bChhWzNdLCAzKQogICAgICAgIHN0YXRlWzMgKyA0ICogY10gPSBfbXVsKGFbMF0sIDMpIF4gYVsx'
    'XSBeIGFbMl0gXiBfbXVsKGFbM10sIDIpCgoKZGVmIF9hZXNfZW5jcnlwdF9ibG9jayhibG9jaywgdywgbnIpOgogICAgc3RhdGUg'
    'PSBsaXN0KGJsb2NrKQogICAgX2FkZF9yb3VuZF9rZXkoc3RhdGUsIHcsIDApCiAgICBmb3Igcm5kIGluIHJhbmdlKDEsIG5yKToK'
    'ICAgICAgICBfc3ViX2J5dGVzKHN0YXRlKQogICAgICAgIF9zaGlmdF9yb3dzKHN0YXRlKQogICAgICAgIF9taXhfY29sdW1ucyhz'
    'dGF0ZSkKICAgICAgICBfYWRkX3JvdW5kX2tleShzdGF0ZSwgdywgcm5kKQogICAgX3N1Yl9ieXRlcyhzdGF0ZSkKICAgIF9zaGlm'
    'dF9yb3dzKHN0YXRlKQogICAgX2FkZF9yb3VuZF9rZXkoc3RhdGUsIHcsIG5yKQogICAgcmV0dXJuIGJ5dGVzKHN0YXRlKQoKCmNs'
    'YXNzIF9QdXJlQUVTOgogICAgTU9ERV9FQ0IgPSAxCiAgICBNT0RFX0NCQyA9IDIKCiAgICBAY2xhc3NtZXRob2QKICAgIGRlZiBu'
    'ZXcoY2xzLCBrZXksIG1vZGUsIGl2PU5vbmUpOgogICAgICAgIHJldHVybiBjbHMoa2V5LCBtb2RlLCBpdikKCiAgICBkZWYgX19p'
    'bml0X18oc2VsZiwga2V5LCBtb2RlLCBpdj1Ob25lKToKICAgICAgICBpZiBsZW4oa2V5KSBub3QgaW4gKDE2LCAyNCwgMzIpOgog'
    'ICAgICAgICAgICByYWlzZSBWYWx1ZUVycm9yKCdpbnZhbGlkIEFFUyBrZXkgc2l6ZScpCiAgICAgICAgc2VsZi5rZXkgPSBieXRl'
    'cyhrZXkpCiAgICAgICAgc2VsZi5tb2RlID0gbW9kZQogICAgICAgIHNlbGYuaXYgPSBieXRlcyhpdikgaWYgaXYgZWxzZSBiJ1x4'
    'MDAnICogMTYKICAgICAgICBzZWxmLl93LCBzZWxmLl9uciA9IF9rZXlfZXhwYW5zaW9uKHNlbGYua2V5KQoKICAgIGRlZiBlbmNy'
    'eXB0KHNlbGYsIGRhdGEpOgogICAgICAgIG91dCA9IGJ5dGVhcnJheSgpCiAgICAgICAgcHJldiA9IHNlbGYuaXYKICAgICAgICBm'
    'b3IgaSBpbiByYW5nZSgwLCBsZW4oZGF0YSksIDE2KToKICAgICAgICAgICAgYmxrID0gZGF0YVtpOmkgKyAxNl0KICAgICAgICAg'
    'ICAgaWYgc2VsZi5tb2RlID09IF9QdXJlQUVTLk1PREVfQ0JDOgogICAgICAgICAgICAgICAgYmxrID0gYnl0ZXMoYSBeIGIgZm9y'
    'IGEsIGIgaW4gemlwKGJsaywgcHJldikpCiAgICAgICAgICAgIGVuYyA9IF9hZXNfZW5jcnlwdF9ibG9jayhibGssIHNlbGYuX3cs'
    'IHNlbGYuX25yKQogICAgICAgICAgICBvdXQgKz0gZW5jCiAgICAgICAgICAgIHByZXYgPSBlbmMKICAgICAgICByZXR1cm4gYnl0'
    'ZXMob3V0KQoKCmRlZiBfZGVyX3JlYWQoYnVmLCBpKToKICAgIHRhZyA9IGJ1ZltpXQogICAgaSArPSAxCiAgICBsbiA9IGJ1Zltp'
    'XQogICAgaSArPSAxCiAgICBpZiBsbiAmIDB4ODA6CiAgICAgICAgbiA9IGxuICYgMHg3RgogICAgICAgIGxuID0gaW50LmZyb21f'
    'Ynl0ZXMoYnVmW2k6aSArIG5dLCAnYmlnJykKICAgICAgICBpICs9IG4KICAgIHJldHVybiB0YWcsIGJ1ZltpOmkgKyBsbl0sIGkg'
    'KyBsbgoKCmRlZiBfcnNhX3B1Yl9mcm9tX2RlcihkZXIpOgogICAgIiIi6Kej5p6QIERFUu+8muaUr+aMgSBTdWJqZWN0UHVibGlj'
    'S2V5SW5mbyDkuI7oo7ggUlNBUHVibGljS2V5IiIiCiAgICB0YWcsIHNlcSwgXyA9IF9kZXJfcmVhZChkZXIsIDApCiAgICBpZiB0'
    'YWcgIT0gMHgzMDoKICAgICAgICByYWlzZSBWYWx1ZUVycm9yKCdiYWQgcnNhIGtleScpCiAgICBpID0gMAogICAgdDEsIGZpcnN0'
    'LCBpID0gX2Rlcl9yZWFkKHNlcSwgaSkKICAgIGlmIGkgPj0gbGVuKHNlcSk6CiAgICAgICAgcmFpc2UgVmFsdWVFcnJvcignYmFk'
    'IHJzYSBrZXknKQogICAgdDIsIHNlY29uZCwgXyA9IF9kZXJfcmVhZChzZXEsIGkpCiAgICBpZiB0MiA9PSAweDAzOgogICAgICAg'
    'IGlubmVyID0gc2Vjb25kWzE6XQogICAgICAgIF8sIHJzLCBfID0gX2Rlcl9yZWFkKGlubmVyLCAwKQogICAgZWxpZiB0MiA9PSAw'
    'eDMwOgogICAgICAgIHJzID0gc2Vjb25kCiAgICBlbHNlOgogICAgICAgIHJhaXNlIFZhbHVlRXJyb3IoJ2JhZCByc2Ega2V5JykK'
    'ICAgIGogPSAwCiAgICBfLCBuYiwgaiA9IF9kZXJfcmVhZChycywgaikKICAgIF8sIGViLCBfID0gX2Rlcl9yZWFkKHJzLCBqKQog'
    'ICAgcmV0dXJuIGludC5mcm9tX2J5dGVzKG5iLCAnYmlnJyksIGludC5mcm9tX2J5dGVzKGViLCAnYmlnJykKCgpjbGFzcyBfUHVy'
    'ZVBLQ1MxOgogICAgZGVmIF9faW5pdF9fKHNlbGYsIGtleSk6CiAgICAgICAgc2VsZi5uLCBzZWxmLmUgPSBrZXkKCiAgICBkZWYg'
    'ZW5jcnlwdChzZWxmLCBtc2cpOgogICAgICAgIGsgPSAoc2VsZi5uLmJpdF9sZW5ndGgoKSArIDcpIC8vIDgKICAgICAgICBpZiBs'
    'ZW4obXNnKSA+IGsgLSAxMToKICAgICAgICAgICAgcmFpc2UgVmFsdWVFcnJvcignZGF0YSB0b28gbG9uZyBmb3IgUlNBJykKICAg'
    'ICAgICBwcyA9IGJ5dGVhcnJheSgpCiAgICAgICAgd2hpbGUgbGVuKHBzKSA8IGsgLSBsZW4obXNnKSAtIDM6CiAgICAgICAgICAg'
    'IGIgPSBvcy51cmFuZG9tKDEpCiAgICAgICAgICAgIGlmIGIgIT0gYidceDAwJzoKICAgICAgICAgICAgICAgIHBzICs9IGIKICAg'
    'ICAgICBlbSA9IGInXHgwMFx4MDInICsgYnl0ZXMocHMpICsgYidceDAwJyArIG1zZwogICAgICAgIGMgPSBwb3coaW50LmZyb21f'
    'Ynl0ZXMoZW0sICdiaWcnKSwgc2VsZi5lLCBzZWxmLm4pCiAgICAgICAgcmV0dXJuIGMudG9fYnl0ZXMoaywgJ2JpZycpCgoKaWYg'
    'X0hBVkVfQ1JZUFRPOgogICAgQUVTID0gX0NyeXB0b0FFUwogICAgUEtDUzFfdjFfNSA9IF9DcnlwdG9QS0NTMQoKICAgIGRlZiBf'
    'cnNhX3B1YmxpYyhkZXJfYjY0KToKICAgICAgICByZXR1cm4gX0NyeXB0b1BLQ1MxLm5ldyhfQ3J5cHRvUlNBLmltcG9ydF9rZXko'
    'YmFzZTY0LmI2NGRlY29kZShkZXJfYjY0KSkpCmVsc2U6CiAgICBBRVMgPSBfUHVyZUFFUwogICAgUEtDUzFfdjFfNSA9IF9QdXJl'
    'UEtDUzEKCiAgICBkZWYgX3JzYV9wdWJsaWMoZGVyX2I2NCk6CiAgICAgICAgcmV0dXJuIF9QdXJlUEtDUzEoX3JzYV9wdWJfZnJv'
    'bV9kZXIoYmFzZTY0LmI2NGRlY29kZShkZXJfYjY0KSkpCgoKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0t'
    'LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tIOW4uOmHjwpQVUIxX0I2NCA9ICdNSUdmTUEwR0NTcUdTSWIzRFFFQkFRVUFBNEdO'
    'QURDQmlRS0JnUUNyOFN6WmhqWXkrcnN5YTFLMDl0OGQySzUwcFdGb0JrZ1VxTXBLT2lXKzNJRVZLZDRlVGR2ZzlSU09qUTgya3lw'
    'TDZSOUJuc21yUzFWOHM0UFZEd2pRYlV0WWhUUFBDOUh6MTZxWTdycEQ2bTBkMnZyMDkvVXBXUTV1T3k5UFIwUVRyc2lvdmVaK0RJ'
    'ZTlqYzNDK3pCQ3Uva1pTWS9SOHN0d0pvaWl0a2kzZ3dJREFRQUInCk5BVElWRV9LID0gYidlZDVmZHNndWN4dW1lZ3FhJwpTQUZF'
    'ID0gYidPQzFBMDZFMTk3RUYxMENGM0Y2MDU4Q0E3QTgwM0I1RScKUFdfU0FGRSA9IGInMTFHSzJ3ZTMyMTQ0TE8maGlsVUlUQilG'
    'TWQxa2hkYUYnCkNFUlRfTUQ1ID0gJzY0NTdFODFBRjFGNkQzQkMyMjlFMzNFRDYwRjI0OEE1JwpDRVJUX1NIQTEgPSAnODM1MEU2'
    'QUFFQzdBNEQ4QTE3NDM3Nzg5MkI0MzY0Q0ZBMjA2NkI4NScKUEtHID0gJ2NvbS5leHhhbW1wZWEuYTEnClZDID0gJzMwMjYnCkhP'
    'U1QgPSAnaHR0cHM6Ly9nZHNhai5oemhjYmtqLmNuJwpVQSA9ICdva2h0dHAvMy4xMi4xJwoKX2UgPSBiYXNlNjQuYjY0ZW5jb2Rl'
    'KEFFUy5uZXcoUFdfU0FGRSwgQUVTLk1PREVfRUNCKS5lbmNyeXB0KF9wYWQoCiAgICAoQ0VSVF9NRDUgKyAnIyMjIyMjJyArIENF'
    'UlRfU0hBMSArICd+fn5+fn4nICsgUEtHICsgJz4+PisrKycgKyBWQykuZW5jb2RlKCksIDE2KSkpLmRlY29kZSgpCl9lMiA9IGJh'
    'c2U2NC5iNjRlbmNvZGUoX2UuZW5jb2RlKCkpLmRlY29kZSgpClNBRkVDT0RFID0gKF9lMls6MTZdICsgX2UyWy0xNjpdKS51cHBl'
    'cigpCgoKIyAtLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tIHBy'
    'b3RvYnVmIOW3peWFtwpkZWYgX3ZhcmludChuKToKICAgIGIgPSBiJycKICAgIHdoaWxlIFRydWU6CiAgICAgICAgeCA9IG4gJiAw'
    'eDdmCiAgICAgICAgbiA+Pj0gNwogICAgICAgIGlmIG46CiAgICAgICAgICAgIGIgKz0gYnl0ZXMoW3ggfCAweDgwXSkKICAgICAg'
    'ICBlbHNlOgogICAgICAgICAgICByZXR1cm4gYiArIGJ5dGVzKFt4XSkKCgpkZWYgX2YobnVtLCB3aXJlLCBwYXlsb2FkKToKICAg'
    'IHQgPSBfdmFyaW50KChudW0gPDwgMykgfCB3aXJlKQogICAgaWYgd2lyZSA9PSAyOgogICAgICAgIHJldHVybiB0ICsgX3Zhcmlu'
    'dChsZW4ocGF5bG9hZCkpICsgcGF5bG9hZAogICAgcmV0dXJuIHQgKyBwYXlsb2FkCgoKZGVmIF9wYihidWYpOgogICAgIyDmraPn'
    'oa7nmoQgcHJvdG9idWYg6Kej5p6Q77ya5a2X5q615Y+3ID4gMTUg5pe2IHRhZyDmmK/lpJrlrZfoioIgdmFyaW5077yMCiAgICAj'
    'IOWPquivu+S4gOS4quWtl+iKguS8mumAoOaIkOaVtOS9k+mUmeS9je+8iOiAgeeJiOacrOa6kOaWh+S7tuWwseaYr+WboOatpOWP'
    'quiDveaMieWOn+Wni+Wtl+iKguaJq+aPj++8iQogICAgb3V0ID0gW10KICAgIGkgPSAwCiAgICBuID0gbGVuKGJ1ZikKICAgIHdo'
    'aWxlIGkgPCBuOgogICAgICAgIHRhZyA9IDAKICAgICAgICBzaCA9IDAKICAgICAgICB3aGlsZSBpIDwgbjoKICAgICAgICAgICAg'
    'eCA9IGJ1ZltpXTsgaSArPSAxCiAgICAgICAgICAgIHRhZyB8PSAoeCAmIDB4N2YpIDw8IHNoOyBzaCArPSA3CiAgICAgICAgICAg'
    'IGlmIG5vdCB4ICYgMHg4MDoKICAgICAgICAgICAgICAgIGJyZWFrCiAgICAgICAgZm4sIHd0ID0gdGFnID4+IDMsIHRhZyAmIDcK'
    'ICAgICAgICBpZiBmbiA9PSAwOgogICAgICAgICAgICBicmVhawogICAgICAgIGlmIHd0ID09IDA6CiAgICAgICAgICAgIHYgPSAw'
    'OyBzaCA9IDAKICAgICAgICAgICAgd2hpbGUgaSA8IG46CiAgICAgICAgICAgICAgICB4ID0gYnVmW2ldOyBpICs9IDEKICAgICAg'
    'ICAgICAgICAgIHYgfD0gKHggJiAweDdmKSA8PCBzaDsgc2ggKz0gNwogICAgICAgICAgICAgICAgaWYgbm90IHggJiAweDgwOgog'
    'ICAgICAgICAgICAgICAgICAgIGJyZWFrCiAgICAgICAgICAgIG91dC5hcHBlbmQoKGZuLCB3dCwgdikpCiAgICAgICAgZWxpZiB3'
    'dCA9PSAyOgogICAgICAgICAgICBsbiA9IDA7IHNoID0gMAogICAgICAgICAgICB3aGlsZSBpIDwgbjoKICAgICAgICAgICAgICAg'
    'IHggPSBidWZbaV07IGkgKz0gMQogICAgICAgICAgICAgICAgbG4gfD0gKHggJiAweDdmKSA8PCBzaDsgc2ggKz0gNwogICAgICAg'
    'ICAgICAgICAgaWYgbm90IHggJiAweDgwOgogICAgICAgICAgICAgICAgICAgIGJyZWFrCiAgICAgICAgICAgIG91dC5hcHBlbmQo'
    'KGZuLCB3dCwgYnVmW2k6aSArIGxuXSkpOyBpICs9IGxuCiAgICAgICAgZWxpZiB3dCA9PSA1OgogICAgICAgICAgICBvdXQuYXBw'
    'ZW5kKChmbiwgd3QsIGJ1ZltpOmkgKyA0XSkpOyBpICs9IDQKICAgICAgICBlbGlmIHd0ID09IDE6CiAgICAgICAgICAgIG91dC5h'
    'cHBlbmQoKGZuLCB3dCwgYnVmW2k6aSArIDhdKSk7IGkgKz0gOAogICAgICAgIGVsc2U6CiAgICAgICAgICAgIGkgKz0gMQogICAg'
    'cmV0dXJuIG91dAoKCmRlZiBfcm5kKGspOgogICAgQ0ggPSBzdHJpbmcuYXNjaWlfbGV0dGVycyArIHN0cmluZy5kaWdpdHMKICAg'
    'IHJldHVybiAnJy5qb2luKHJhbmRvbS5zYW1wbGUobGlzdChDSCksIGsgLSAxKSkgKyAnPScKCgojIC0tLS0tLS0tLS0tLS0tLS0t'
    'LS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0tLS0gU3BpZGVyCmNsYXNzIFNwaWRlcihfQmFzZSk6'
    'CiAgICBIT1NUX05BTUUgPSAn5qmY5rGB6KeG6aKRJwoKICAgIGRlZiBnZXROYW1lKHNlbGYpOgogICAgICAgIHJldHVybiAn5qmY'
    '5rGB6KeG6aKRJwoKICAgIF9jdXJfaWQgPSAnJwoKICAgICMgaW5pdCDlj6rlgZrmnKzlnLDliJ3lp4vljJbvvIznu53kuI3ogZTn'
    'vZHjgIHnu53kuI3mipvlvILluLjjgIIKICAgICMg5Y6f54mI5Zyo6L+Z6YeM5YGaIF9sb2dpbigpL196b25lKCnvvIxfem9uZSgp'
    'IOmHjCBbLi5dWzBdIOWcqOacjeWKoeerr+i/lOWbnuW8guW4uOe7k+aehOaXtgogICAgIyDkvJrmipsgSW5kZXhFcnJvcu+8jOWu'
    'ouaIt+err+WunuS+i+WMluWksei0pSDihpIg6aaW6aG155u05o6l5pi+56S644CM5Yqg6L295aSx6LSl77yM6K+35qOA5p+l572R'
    '57uc44CN44CCCiAgICBkZWYgaW5pdChzZWxmLCBleHRlbmQ9JycpOgogICAgICAgIHRyeToKICAgICAgICAgICAgc2VsZi5leHRl'
    'bmQgPSBleHRlbmQgb3IgJycKICAgICAgICAgICAgc2VsZi51ZGlkID0gaGFzaGxpYi5tZDUoc3RyKHRpbWUudGltZSgpKS5lbmNv'
    'ZGUoKSkuaGV4ZGlnZXN0KClbOjE2XS51cHBlcigpCiAgICAgICAgICAgIHNlbGYuX3JzYTEgPSBfcnNhX3B1YmxpYyhQVUIxX0I2'
    'NCkKICAgICAgICAgICAgc2VsZi5fcnNhMiA9IE5vbmUKICAgICAgICAgICAgc2VsZi5fdG9rZW4gPSAnJwogICAgICAgICAgICBz'
    'ZWxmLl9yZWFkeSA9IEZhbHNlCiAgICAgICAgICAgIHNlbGYuX3RyaWVkID0gRmFsc2UKICAgICAgICAgICAgc2VsZi5fbGFzdF90'
    'cnkgPSAwCiAgICAgICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICAgICAgc2VsZi51ZGlkID0gJzAwMDAwMDAwMDAwMDAwMDAn'
    'CiAgICAgICAgICAgIHNlbGYuX3JzYTEgPSBOb25lCiAgICAgICAgICAgIHNlbGYuX3JzYTIgPSBOb25lCiAgICAgICAgICAgIHNl'
    'bGYuX3Rva2VuID0gJycKICAgICAgICAgICAgc2VsZi5fcmVhZHkgPSBGYWxzZQogICAgICAgICAgICBzZWxmLl90cmllZCA9IFRy'
    'dWUKICAgICAgICAgICAgc2VsZi5fbGFzdF90cnkgPSAwCgogICAgIyDmh5LliqDovb3vvJrnnJ/mraPopoHnlKjmlbDmja7ml7bl'
    'ho3ljrvnmbvlvZUgKyDlj5bkuoznuqflhazpkqXvvIzlpLHotKXkuZ/kuI3mipvnu5nlrqLmiLfnq6/jgIIKICAgICMg5pyN5Yqh'
    '56uvL+e9kee7nOWBtuWPkeaKluWKqO+8iOS7o+eQhiA0MDMg562J77yJ5LiN5bqU5oqK5pW05Liq5rqQ5rC45LmF6ZSB5q2777yM'
    'CiAgICAjIOaJgOS7pei/memHjOW4puWGhemDqOmHjeivle+8jOS4lOWksei0peWQjumalCA2MCDnp5Lov5jlhYHorrjlho3mrKHl'
    'sJ3or5XjgIIKICAgIGRlZiBfZW5zdXJlKHNlbGYpOgogICAgICAgIHRyeToKICAgICAgICAgICAgaWYgc2VsZi5fcmVhZHk6CiAg'
    'ICAgICAgICAgICAgICByZXR1cm4gVHJ1ZQogICAgICAgICAgICBub3cgPSBpbnQodGltZS50aW1lKCkpCiAgICAgICAgICAgIGlm'
    'IHNlbGYuX3RyaWVkIGFuZCBub3cgLSBzZWxmLl9sYXN0X3RyeSA8IDYwOgogICAgICAgICAgICAgICAgcmV0dXJuIEZhbHNlCiAg'
    'ICAgICAgICAgIHNlbGYuX3RyaWVkID0gVHJ1ZQogICAgICAgICAgICBzZWxmLl9sYXN0X3RyeSA9IG5vdwogICAgICAgICAgICBm'
    'b3IgXyBpbiByYW5nZSgzKToKICAgICAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAgICAgICBzZWxmLl9sb2dpbigpCiAg'
    'ICAgICAgICAgICAgICAgICAgc2VsZi5fem9uZSgpCiAgICAgICAgICAgICAgICAgICAgaWYgc2VsZi5fcnNhMiBpcyBub3QgTm9u'
    'ZToKICAgICAgICAgICAgICAgICAgICAgICAgc2VsZi5fcmVhZHkgPSBUcnVlCiAgICAgICAgICAgICAgICAgICAgICAgIGJyZWFr'
    'CiAgICAgICAgICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICAgICAgICAgIHBhc3MKICAgICAgICAgICAgICAg'
    'IHRpbWUuc2xlZXAoMikKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICBzZWxmLl9yZWFkeSA9IEZhbHNlCiAg'
    'ICAgICAgcmV0dXJuIGJvb2woc2VsZi5fcmVhZHkpCgogICAgZGVmIF9odHRwKHNlbGYsIHVybCwgZGF0YT1Ob25lLCBoZWFkZXJz'
    'PU5vbmUpOgogICAgICAgIHJlcSA9IHVybGxpYi5yZXF1ZXN0LlJlcXVlc3QodXJsLCBkYXRhPWRhdGEsIGhlYWRlcnM9aGVhZGVy'
    'cyBvciB7fSkKICAgICAgICBpbXBvcnQgc3NsCiAgICAgICAgY3R4ID0gc3NsLl9jcmVhdGVfdW52ZXJpZmllZF9jb250ZXh0KCkK'
    'ICAgICAgICByZXR1cm4gdXJsbGliLnJlcXVlc3QudXJsb3BlbihyZXEsIHRpbWVvdXQ9MjUsIGNvbnRleHQ9Y3R4KS5yZWFkKCkK'
    'CiAgICBkZWYgX2xvZ2luKHNlbGYpOgogICAgICAgIHRyeToKICAgICAgICAgICAgYm9keSA9IGpzb24uZHVtcHMoeyd1c2VybmFt'
    'ZSc6ICd0dl8lcycgJSBzZWxmLnVkaWRbOjEwXS5sb3dlcigpLAogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgJ3Bhc3N3'
    'b3JkJzogaGFzaGxpYi5tZDUoKCd0dicgKyBzZWxmLnVkaWQpLmVuY29kZSgpKS5oZXhkaWdlc3QoKSwKICAgICAgICAgICAgICAg'
    'ICAgICAgICAgICAgICAgICd1ZGlkJzogc2VsZi51ZGlkfSkuZW5jb2RlKCkKICAgICAgICAgICAgdHJ5OgogICAgICAgICAgICAg'
    'ICAgc2VsZi5faHR0cChIT1NUICsgJy9hcGkvZXgvdjMvdXNlci9yZWdpc3RlcicsIGJvZHksIHsKICAgICAgICAgICAgICAgICAg'
    'ICAnVXNlci1BZ2VudCc6IFVBLCAnQ29udGVudC1UeXBlJzogJ2FwcGxpY2F0aW9uL2pzb24nfSkKICAgICAgICAgICAgZXhjZXB0'
    'IEV4Y2VwdGlvbjoKICAgICAgICAgICAgICAgIHBhc3MKICAgICAgICAgICAgZCA9IHNlbGYuX2h0dHAoSE9TVCArICcvYXBpL2V4'
    'L3YzL3VzZXIvbG9naW4nLCBib2R5LCB7CiAgICAgICAgICAgICAgICAnVXNlci1BZ2VudCc6IFVBLCAnQ29udGVudC1UeXBlJzog'
    'J2FwcGxpY2F0aW9uL2pzb24nfSkKICAgICAgICAgICAgZGF0YSA9IGpzb24ubG9hZHMoZCkuZ2V0KCdkYXRhJykgb3Ige30KICAg'
    'ICAgICAgICAgc2VsZi5fdG9rZW4gPSAoZGF0YS5nZXQoJ3Rva2VuJykgb3IgKGRhdGEuZ2V0KCd1c2VyJykgb3Ige30pLmdldCgn'
    'dG9rZW4nKSBvciAnJykKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICBzZWxmLl90b2tlbiA9ICcnCgogICAg'
    'ZGVmIF96b25lKHNlbGYpOgogICAgICAgIHRyeToKICAgICAgICAgICAgdHMgPSBpbnQodGltZS50aW1lKCkgKiAxMDAwKQogICAg'
    'ICAgICAgICBybmQgPSBfcm5kKDE2KQogICAgICAgICAgICBzaWduID0gYmFzZTY0LmI2NGVuY29kZShzZWxmLl9yc2ExLmVuY3J5'
    'cHQoKHN0cih0cykgKyBybmQpLmVuY29kZSgpKSkuZGVjb2RlKCkKICAgICAgICAgICAgYm9keSA9IChfZigxLCAwLCBfdmFyaW50'
    'KHRzKSkgKyBfZigyLCAyLCBzaWduLmVuY29kZSgpKSArCiAgICAgICAgICAgICAgICAgICAgX2YoMywgMiwgcm5kLmVuY29kZSgp'
    'KSArIF9mKDQsIDIsIHJuZC5lbmNvZGUoKSkgKyBfZig1LCAyLCBybmQuZW5jb2RlKCkpKQogICAgICAgICAgICBQID0geydwbGF0'
    'JzogJ3R2JywgJ3ZPcyc6ICcxNicsICdfdk9zQ29kZSc6ICczNicsICd2QXBwJzogVkMsCiAgICAgICAgICAgICAgICAgJ3ZOYW1l'
    'JzogJzMuMC4yLjYnLCAncGtnJzogUEtHLAogICAgICAgICAgICAgICAgICdhcHBOYW1lJzogJyVFNiVBOSU5OCVFNiVCMSU4MScs'
    'CiAgICAgICAgICAgICAgICAgJ3VkaWQnOiBzZWxmLnVkaWQsICd1dWlkJzogc2VsZi51ZGlkLCAnY2hpZCc6ICcxMDAwMCcsCiAg'
    'ICAgICAgICAgICAgICAgJ2FuZHJvaWRJRCc6IHNlbGYudWRpZCwgJ25ldCc6ICcxJywgJ3lvdW5nJzogMCwgJ3RlbmFudElkJzog'
    'JyonLAogICAgICAgICAgICAgICAgICd2JzogMSwgJ2RldmljZSc6IDAsICdsYW5nJzogJ3poJywgJ2NvdW50cnknOiAnQ04nLCAn'
    'Y3B1JzogJ2FybTY0LXY4YSd9CiAgICAgICAgICAgIGQgPSBzZWxmLl9odHRwKEhPU1QgKyAnL2FwaS92NS9maW5kL2FwcC96b25l'
    'JywgYm9keSwgewogICAgICAgICAgICAgICAgJ1VzZXItQWdlbnQnOiBVQSwgJ0NvbnRlbnQtVHlwZSc6ICdhcHBsaWNhdGlvbi94'
    'LXByb3RvYnVmJywKICAgICAgICAgICAgICAgICdBY2NlcHQnOiAnYXBwbGljYXRpb24veC1wcm90b2J1ZicsICdDYWNoZS1Db250'
    'cm9sJzogJ25vLWNhY2hlJywKICAgICAgICAgICAgICAgICdwdWJsaWNQYXJhbXMnOiBqc29uLmR1bXBzKFAsIHNlcGFyYXRvcnM9'
    'KCcsJywgJzonKSl9KQogICAgICAgICAgICB0b3AgPSBfcGIoZCkKICAgICAgICAgICAgaW5uZXIgPSBbdiBmb3IgZm4sIHd0LCB2'
    'IGluIHRvcCBpZiBmbiA9PSAzIGFuZCB3dCA9PSAyXQogICAgICAgICAgICBpZiBub3QgaW5uZXI6CiAgICAgICAgICAgICAgICBy'
    'YWlzZSBWYWx1ZUVycm9yKCdubyBzZWNvbmRhcnkga2V5JykKICAgICAgICAgICAgc3RycyA9IHtmbjogdiBmb3IgZm4sIHd0LCB2'
    'IGluIF9wYihpbm5lclswXSkgaWYgd3QgPT0gMn0KICAgICAgICAgICAgc2VsZi5fcnNhMiA9IF9yc2FfcHVibGljKAogICAgICAg'
    'ICAgICAgICAgKHN0cnNbMV0gKyBzdHJzWzJdICsgc3Ryc1s0XSArIHN0cnNbNV0pLmRlY29kZSgpKQogICAgICAgIGV4Y2VwdCBF'
    'eGNlcHRpb246CiAgICAgICAgICAgIHNlbGYuX3JzYTIgPSBOb25lCgogICAgZGVmIF9oZHIoc2VsZik6CiAgICAgICAgdHMgPSBp'
    'bnQodGltZS50aW1lKCkgKiAxMDAwKQogICAgICAgIHJuZCA9IF9ybmQoMTYpCiAgICAgICAgc2lnID0gYmFzZTY0LmI2NGVuY29k'
    'ZShzZWxmLl9yc2EyLmVuY3J5cHQoKHN0cih0cykgKyBybmQgKyBWQykuZW5jb2RlKCkpKS5kZWNvZGUoKQogICAgICAgIGFvID0g'
    'YmFzZTY0LmI2NGVuY29kZShBRVMubmV3KFNBRkUsIEFFUy5NT0RFX0VDQikuZW5jcnlwdCgKICAgICAgICAgICAgX3BhZCgoc3Ry'
    'KHRzKSArIHJuZCkuZW5jb2RlKCksIDE2KSkpLmRlY29kZSgpCiAgICAgICAgSiA9IHsnY291bnRyeSc6ICdDTicsICd2TmFtZSc6'
    'ICczLjAuMi42JywgJ2NwdUlkJzogJycsICd5b3VuZyc6IDAsCiAgICAgICAgICAgICAnZmFjdHVyZXInOiAnT25lUGx1cycsICdw'
    'a2cnOiBQS0csICd1dWlkJzogc2VsZi51ZGlkLAogICAgICAgICAgICAgJ3Jlc29sdXRpb24nOiAnMTA4MHgyMjU2JywgJ21hYyc6'
    'ICcwMiUzQTAwJTNBMDAlM0EwMCUzQTAwJywKICAgICAgICAgICAgICdzaWcnOiBzaWcsICdhYmlkJzogJzc0NzAnLCAnbW9kZWwn'
    'OiAnUEpYMTEwJywgJ3BsYXQnOiAndHYnLAogICAgICAgICAgICAgJ3VkaWQnOiBzZWxmLnVkaWQsICdkcGknOiAnNDgwJywgJ25l'
    'dCc6ICcxJywgJ2xhbmcnOiAnemgnLAogICAgICAgICAgICAgJ3JhbmRvbV9zdHInOiBybmQsICdicmFuZCc6ICdPbmVQbHVzJywg'
    'J3RpbWVzdGFtcCc6IHRzLAogICAgICAgICAgICAgJ2RlbnNpdHknOiAnMy4wJywgJ2FwcE5hbWUnOiAnJUU2JUE5JTk4JUU2JUIx'
    'JTgxJywKICAgICAgICAgICAgICdjcHUnOiAnYXJtNjQtdjhhJywgJ2NoaWQnOiAnMTAwMDAnLCAnY2Fycmllcic6ICclRTglODEl'
    'OTQlRTklODAlOUEnLAogICAgICAgICAgICAgJ3NpZzInOiBhb1s6OF0sICd2JzogMSwgJ3NpZzMnOiBhb1s4Ol0sICd0ZW5hbnRJ'
    'ZCc6ICcqJywKICAgICAgICAgICAgICdfdk9zQ29kZSc6ICczNicsICd2T3MnOiAnMTYnLCAndkFwcCc6IFZDLCAnZGV2aWNlJzog'
    'MCwKICAgICAgICAgICAgICdhbmRyb2lkSUQnOiBzZWxmLnVkaWR9CiAgICAgICAgIyDlvZPliY3lrpjmlrkgQVBLIOeahOagvOW8'
    'j++8mnB1YmxpY1BhcmFtcyDnm7TmjqXmmK/mmI7mlocgSiBKU09OCiAgICAgICAgIyDvvIhCYXNlU3RhdGlzdGljc1BhcmFtc1V0'
    'aWxzLmEoKSDnu5/orqHlj4LmlbAgKyBOZXRTZWN1cml0eVBhcmFtc0hlbHBlci5hKCkKICAgICAgICAjICDov73liqAgdGltZXN0'
    'YW1wL3JhbmRvbV9zdHIvc2lnL3NpZzIvc2lnM++8ie+8jHRva2VuIOWNleeLrOi1sOivt+axguWktAogICAgICAgIGggPSB7J1Vz'
    'ZXItQWdlbnQnOiBVQSwgJ0FjY2VwdCc6ICdhcHBsaWNhdGlvbi9qc29uJywKICAgICAgICAgICAgICdDYWNoZS1Db250cm9sJzog'
    'J25vLWNhY2hlJywKICAgICAgICAgICAgICdwdWJsaWNQYXJhbXMnOiBqc29uLmR1bXBzKEosIHNlcGFyYXRvcnM9KCcsJywgJzon'
    'KSwKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgZW5zdXJlX2FzY2lpPUZhbHNlKX0KICAgICAgICBpZiBz'
    'ZWxmLl90b2tlbjoKICAgICAgICAgICAgaFsndG9rZW4nXSA9IHNlbGYuX3Rva2VuCiAgICAgICAgcmV0dXJuIGgKCiAgICAjIGV4'
    'L3YzIOWTjeW6lOeahCBkYXRhIOWtl+auteS4uuWPjOWxgiBBRVMg5Yqg5a+G5Liy77ya5YWIIFNBRkVDT0RFIOino++8jOWGjSBT'
    'QUZFIOinowogICAgZGVmIF9kZWNfZGF0YShzZWxmLCBkYXRhKToKICAgICAgICB0cnk6CiAgICAgICAgICAgIGlmIG5vdCBkYXRh'
    'IG9yIG5vdCBpc2luc3RhbmNlKGRhdGEsIHN0cik6CiAgICAgICAgICAgICAgICByZXR1cm4gZGF0YQogICAgICAgICAgICByMSA9'
    'IF91bnBhZChBRVMubmV3KFNBRkVDT0RFLmVuY29kZSgpLCBBRVMuTU9ERV9FQ0IpLmRlY3J5cHQoCiAgICAgICAgICAgICAgICBi'
    'YXNlNjQuYjY0ZGVjb2RlKGRhdGEpKSkKICAgICAgICAgICAgcjIgPSBfdW5wYWQoQUVTLm5ldyhTQUZFLCBBRVMuTU9ERV9FQ0Ip'
    'LmRlY3J5cHQoCiAgICAgICAgICAgICAgICBiYXNlNjQuYjY0ZGVjb2RlKHIxKSkpCiAgICAgICAgICAgIHJldHVybiBqc29uLmxv'
    'YWRzKHIyLmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpKQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgICAgIHJl'
    'dHVybiBOb25lCgogICAgIyDor6bmg4Uv5pKt5pS+6LWw55qE5piv44CMbWFwIOebtOS8oOOAjemAmumBk++8mk5ldFNlY3VyaXR5'
    'UGFyYW1zSGVscGVyLmcobWFwKSDlj6rlgZoKICAgICMgJ2s9diZrMj12Micg5ou85o6l77yI5LiN5YGaIHF1ZXJ5PSDlsIHoo4Xj'
    'gIHkuI3lgZrlj4zlsYIgQUVT77yJ77yMCiAgICAjIOWGjeeUsSBoKCkg6L+95Yqg5pe26Ze05oiz5ZCO5Y2V5bGCIEFFUyhTQUZF'
    'Q09ERSkg5Yqg5a+G44CCCiAgICBkZWYgX3NlY3VyZV9tYXAoc2VsZiwgcGFyYW0pOgogICAgICAgIHRzID0gaW50KHRpbWUudGlt'
    'ZSgpICogMTAwMCkKICAgICAgICBybmQgPSBfcm5kKDE2KQogICAgICAgIHBsYWluID0gKHBhcmFtICsgc3RyKHRzKSkuZW5jb2Rl'
    'KCkKICAgICAgICBjdCA9IEFFUy5uZXcoU0FGRUNPREUuZW5jb2RlKCksIEFFUy5NT0RFX0VDQikuZW5jcnlwdChfcGFkKHBsYWlu'
    'LCAxNikpCiAgICAgICAgYjY0ID0gYmFzZTY0LmI2NGVuY29kZShjdCkuZGVjb2RlKCkKICAgICAgICByZXR1cm4gKF9mKDEsIDIs'
    'IChybmQgKyBiNjRbOjRdKS5lbmNvZGUoKSkgKwogICAgICAgICAgICAgICAgX2YoMiwgMiwgYjY0WzQ6XS5lbmNvZGUoKSkgKwog'
    'ICAgICAgICAgICAgICAgX2YoMywgMiwgX3JuZCgyMCkuZW5jb2RlKCkpICsgX2YoNCwgMCwgX3ZhcmludCh0cykpICsKICAgICAg'
    'ICAgICAgICAgIF9mKDUsIDIsIHJuZC5lbmNvZGUoKSkpCgogICAgZGVmIF9zZWN1cmUoc2VsZiwgbWFwa3YpOgogICAgICAgICMg'
    'cHJvdG8vdjUg6L296I236ZyA5Y+M5bGCIEFFUyDnvJbnoIHlkI7ljIXmiJAgcXVlcnk9IOWPguaVsO+8iOingeW9k+WJjeWumOaW'
    'uSBBUEsKICAgICAgICAjIEV4dGVuZFV0aWxzS3QuZ2V0UmVxdWVzdFZpZGVvTGlzdFBhcmFtcyArIFJlc3BvbnNlRGVjb2RlTWFu'
    'YWdlci5lbmNvZGVRdWVyee+8iQogICAgICAgIGUxID0gYmFzZTY0LmI2NGVuY29kZShBRVMubmV3KFNBRkUsIEFFUy5NT0RFX0VD'
    'QikuZW5jcnlwdCgKICAgICAgICAgICAgX3BhZChtYXBrdi5lbmNvZGUoKSwgMTYpKSkuZGVjb2RlKCkKICAgICAgICBlMiA9IGJh'
    'c2U2NC5iNjRlbmNvZGUoQUVTLm5ldyhTQUZFQ09ERS5lbmNvZGUoKSwgQUVTLk1PREVfRUNCKS5lbmNyeXB0KAogICAgICAgICAg'
    'ICBfcGFkKGUxLmVuY29kZSgpLCAxNikpKS5kZWNvZGUoKQogICAgICAgIHBheWxvYWQgPSAncXVlcnk9JyArIGUyCiAgICAgICAg'
    'dHMgPSBpbnQodGltZS50aW1lKCkgKiAxMDAwKQogICAgICAgIHJuZDE2ID0gX3JuZCgxNikKICAgICAgICBwbGFpbiA9IChwYXls'
    'b2FkICsgc3RyKHRzKSkuZW5jb2RlKCkKICAgICAgICBjdCA9IEFFUy5uZXcoU0FGRUNPREUuZW5jb2RlKCksIEFFUy5NT0RFX0VD'
    'QikuZW5jcnlwdChfcGFkKHBsYWluLCAxNikpCiAgICAgICAgYjY0ID0gYmFzZTY0LmI2NGVuY29kZShjdCkuZGVjb2RlKCkKICAg'
    'ICAgICByZXR1cm4gKF9mKDEsIDIsIChybmQxNiArIGI2NFs6NF0pLmVuY29kZSgpKSArCiAgICAgICAgICAgICAgICBfZigyLCAy'
    'LCBiNjRbNDpdLmVuY29kZSgpKSArCiAgICAgICAgICAgICAgICBfZigzLCAyLCBfcm5kKDIwKS5lbmNvZGUoKSkgKyBfZig0LCAw'
    'LCBfdmFyaW50KHRzKSkgKwogICAgICAgICAgICAgICAgX2YoNSwgMiwgcm5kMTYuZW5jb2RlKCkpKQoKICAgICMgLS0tLSBBVkJv'
    'eCDosIPnlKjnuqblrprvvJpob21lQ29udGVudChydSwgZmlsdGVyKSDihpIgcnUuaG9tZUNvbnRlbnQoZmlsdGVyKQogICAgZGVm'
    'IGhvbWVDb250ZW50KHNlbGYsIGZpbHRlcj1GYWxzZSk6CiAgICAgICAgY2F0cyA9IFtdCiAgICAgICAgdHJ5OgogICAgICAgICAg'
    'ICBkID0gc2VsZi5faHR0cChIT1NUICsgJy9hcGkvdjMvZHJhbWEvZ2V0Q2F0ZWdvcnk/b3JkZXJCeT10eXBlX2lkJywKICAgICAg'
    'ICAgICAgICAgICAgICAgICAgICAgTm9uZSwgeydVc2VyLUFnZW50JzogVUEsICdBY2NlcHQnOiAnYXBwbGljYXRpb24vanNvbid9'
    'KQogICAgICAgICAgICBmb3IgYyBpbiAoanNvbi5sb2FkcyhkKS5nZXQoJ2RhdGEnKSBvciBbXSk6CiAgICAgICAgICAgICAgICBp'
    'ZiBzdHIoYy5nZXQoJ2lkJykpICE9ICcyOSc6CiAgICAgICAgICAgICAgICAgICAgY2F0cy5hcHBlbmQoeyd0eXBlX2lkJzogc3Ry'
    'KGNbJ2lkJ10pLAogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAndHlwZV9uYW1lJzogYy5nZXQoJ25hbWUnLCAnJyl9'
    'KQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgICAgIHBhc3MKICAgICAgICBpZiBub3QgY2F0czoKICAgICAgICAg'
    'ICAgY2F0cyA9IFt7J3R5cGVfaWQnOiAnMjEnLCAndHlwZV9uYW1lJzogJ+eUteW9sSd9LAogICAgICAgICAgICAgICAgICAgIHsn'
    'dHlwZV9pZCc6ICcyMicsICd0eXBlX25hbWUnOiAn5Ymn6ZuGJ30sCiAgICAgICAgICAgICAgICAgICAgeyd0eXBlX2lkJzogJzI1'
    'JywgJ3R5cGVfbmFtZSc6ICfliqjmvKsnfSwKICAgICAgICAgICAgICAgICAgICB7J3R5cGVfaWQnOiAnMjYnLCAndHlwZV9uYW1l'
    'JzogJ+e7vOiJuid9LAogICAgICAgICAgICAgICAgICAgIHsndHlwZV9pZCc6ICcyNycsICd0eXBlX25hbWUnOiAn55+t5YmnJ30s'
    'CiAgICAgICAgICAgICAgICAgICAgeyd0eXBlX2lkJzogJzI4JywgJ3R5cGVfbmFtZSc6ICfmvKvliacnfV0KICAgICAgICBjYXRz'
    'LmFwcGVuZCh7J3R5cGVfaWQnOiAnaGlzdG9yeScsICd0eXBlX25hbWUnOiAn5pyA6L+R5Zyo55yLJ30pCiAgICAgICAgcmV0dXJu'
    'IHsnY2xhc3MnOiBjYXRzfQoKICAgIGRlZiBob21lVmlkZW9Db250ZW50KHNlbGYpOgogICAgICAgIHRyeToKICAgICAgICAgICAg'
    'cmV0dXJuIHsnbGlzdCc6IHNlbGYuX2xpc3QoJ3BhZ2U9MSZwYWdlc2l6ZT0yNCcpfQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246'
    'CiAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXX0KCiAgICBkZWYgX3ZvZGlkcyhzZWxmKToKICAgICAgICB0cnk6CiAgICAg'
    'ICAgICAgIGQgPSBzZWxmLl9odHRwKEhPU1QgKyAnL2FwaS9leC92My9zZWN1cml0eS90YWcvbGlzdCcsIE5vbmUsIHNlbGYuX2hk'
    'cigpKQogICAgICAgICAgICB0YWdzID0gc2VsZi5fZGVjX2RhdGEoanNvbi5sb2FkcyhkKS5nZXQoJ2RhdGEnKSkgb3IgW10KICAg'
    'ICAgICAgICAgaWRzID0gW10KICAgICAgICAgICAgZm9yIHQgaW4gdGFnczoKICAgICAgICAgICAgICAgIGZvciBzZWMgaW4gKHQu'
    'Z2V0KCdzZWN0aW9ucycpIG9yIFtdKToKICAgICAgICAgICAgICAgICAgICBmb3IgdiBpbiAoc2VjLmdldCgndm9kTGlzdCcpIG9y'
    'IFtdKToKICAgICAgICAgICAgICAgICAgICAgICAgaWRzLmFwcGVuZChzdHIodi5nZXQoJ2lkJykpKQogICAgICAgICAgICByZXR1'
    'cm4gJywnLmpvaW4oaWRzWzo2XSkKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICByZXR1cm4gJycKCiAgICBk'
    'ZWYgX2xpc3Qoc2VsZiwgcXMpOgogICAgICAgIG91dCA9IFtdCiAgICAgICAgdHJ5OgogICAgICAgICAgICBpZiBub3Qgc2VsZi5f'
    'ZW5zdXJlKCk6CiAgICAgICAgICAgICAgICByZXR1cm4gb3V0CiAgICAgICAgICAgIGhoID0gc2VsZi5faGRyKCkKICAgICAgICAg'
    'ICAgaGhbJ0NvbnRlbnQtVHlwZSddID0gJ2FwcGxpY2F0aW9uL3gtcHJvdG9idWYnCiAgICAgICAgICAgIGhoWydBY2NlcHQnXSA9'
    'ICdhcHBsaWNhdGlvbi94LXByb3RvYnVmJwogICAgICAgICAgICBkID0gc2VsZi5faHR0cChIT1NUICsgJy9hcGkvcHJvdG8vdjUv'
    'ZHJhbWEvY2F0ZWdvcnknLAogICAgICAgICAgICAgICAgICAgICAgICAgICBzZWxmLl9zZWN1cmVfbWFwKHFzKSwgaGgpCiAgICAg'
    'ICAgICAgIHRvcCA9IF9wYihkKQogICAgICAgICAgICBjb2RlID0gW3YgZm9yIGZuLCB3dCwgdiBpbiB0b3AgaWYgZm4gPT0gMSBh'
    'bmQgd3QgPT0gMF0KICAgICAgICAgICAgaWYgKGNvZGVbMF0gaWYgY29kZSBlbHNlIDApICE9IDIwMDoKICAgICAgICAgICAgICAg'
    'IHJldHVybiBvdXQKICAgICAgICAgICAgZGF0YSA9IFt2IGZvciBmbiwgd3QsIHYgaW4gdG9wIGlmIGZuID09IDMgYW5kIHd0ID09'
    'IDJdCiAgICAgICAgICAgIGlmIG5vdCBkYXRhOgogICAgICAgICAgICAgICAgcmV0dXJuIG91dAogICAgICAgICAgICBmb3IgZm4s'
    'IHd0LCB2IGluIF9wYihkYXRhWzBdKToKICAgICAgICAgICAgICAgIGlmIGZuICE9IDEgb3Igd3QgIT0gMjoKICAgICAgICAgICAg'
    'ICAgICAgICBjb250aW51ZQogICAgICAgICAgICAgICAgaW5mbyA9IHsndm9kX2lkJzogJycsICd2b2RfbmFtZSc6ICcnLCAndm9k'
    'X3BpYyc6ICcnLCAndm9kX3JlbWFya3MnOiAnJ30KICAgICAgICAgICAgICAgIGZvciBmMiwgdzIsIHYyIGluIF9wYih2KToKICAg'
    'ICAgICAgICAgICAgICAgICBpZiBmMiA9PSAzIGFuZCB3MiA9PSAwOgogICAgICAgICAgICAgICAgICAgICAgICBpbmZvWyd2b2Rf'
    'aWQnXSA9IHN0cih2MikKICAgICAgICAgICAgICAgICAgICBlbGlmIGYyID09IDUgYW5kIHcyID09IDI6CiAgICAgICAgICAgICAg'
    'ICAgICAgICAgIGluZm9bJ3ZvZF9uYW1lJ10gPSB2Mi5kZWNvZGUoJ3V0Zi04JywgJ3JlcGxhY2UnKQogICAgICAgICAgICAgICAg'
    'ICAgIGVsaWYgZjIgPT0gMiBhbmQgdzIgPT0gMjoKICAgICAgICAgICAgICAgICAgICAgICAgY2FuZHMgPSBbdjMuZGVjb2RlKCd1'
    'dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgZm9yIGYzLCB3MywgdjMgaW4gX3BiKHYy'
    'KQogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICBpZiB3MyA9PSAyIGFuZCB2My5zdGFydHN3aXRoKGInaHR0cCcpXQog'
    'ICAgICAgICAgICAgICAgICAgICAgICBpZiBjYW5kczoKICAgICAgICAgICAgICAgICAgICAgICAgICAgIGluZm9bJ3ZvZF9waWMn'
    'XSA9IG5leHQoCiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgKHUgZm9yIHUgaW4gY2FuZHMgaWYgdS5zdGFydHN3aXRo'
    'KCdodHRwcycpKSwKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICBjYW5kc1swXSkKICAgICAgICAgICAgICAgICAgICBl'
    'bGlmIGYyID09IDEzIGFuZCB3MiA9PSAyOgogICAgICAgICAgICAgICAgICAgICAgICBpbmZvWyd2b2RfcmVtYXJrcyddID0gdjIu'
    'ZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgIGlmIGluZm9bJ3ZvZF9pZCddOgogICAgICAgICAgICAg'
    'ICAgICAgIG91dC5hcHBlbmQoaW5mbykKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICBwYXNzCiAgICAgICAg'
    'cmV0dXJuIG91dAoKICAgICMgLS0tLSBBVkJveCDosIPnlKjnuqblrprvvJpjYXRlZ29yeUNvbnRlbnQg55qEIGV4dGVuZCDkvKAg'
    'ZGljdAogICAgZGVmIGNhdGVnb3J5Q29udGVudChzZWxmLCB0aWQsIHBnLCBmaWx0ZXI9RmFsc2UsIGV4dGVuZD1Ob25lKToKICAg'
    'ICAgICB0cnk6CiAgICAgICAgICAgIHBnID0gaW50KHBnIG9yIDEpCiAgICAgICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICAg'
    'ICAgcGcgPSAxCiAgICAgICAgdHJ5OgogICAgICAgICAgICBpZiBzdHIodGlkKSA9PSAnaGlzdG9yeSc6CiAgICAgICAgICAgICAg'
    'ICByZXR1cm4geydsaXN0Jzogc2VsZi5faGlzdG9yeV9saXN0KCksICdwYWdlJzogMSwKICAgICAgICAgICAgICAgICAgICAgICAg'
    'J3BhZ2Vjb3VudCc6IDEsICdsaW1pdCc6IDQwLCAndG90YWwnOiA0MH0KICAgICAgICAgICAgcXMgPSAncGFnZT0lZCZwYWdlc2l6'
    'ZT0yNCZ0eXBlSWQxPSVzJyAlIChwZywgdGlkKQogICAgICAgICAgICByZXR1cm4geydsaXN0Jzogc2VsZi5fbGlzdChxcyksICdw'
    'YWdlJzogcGcsCiAgICAgICAgICAgICAgICAgICAgJ3BhZ2Vjb3VudCc6IDk5OSwgJ2xpbWl0JzogMjQsICd0b3RhbCc6IDk5OTk5'
    'fQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXSwgJ3BhZ2UnOiAxLCAncGFn'
    'ZWNvdW50JzogMSwgJ2xpbWl0JzogMjQsICd0b3RhbCc6IDB9CgogICAgZGVmIF9oaXN0b3J5X2xpc3Qoc2VsZik6CiAgICAgICAg'
    'b3V0ID0gW10KICAgICAgICB0cnk6CiAgICAgICAgICAgIGQgPSBzZWxmLl9odHRwKEhPU1QgKyAnL2FwaS9leC92My91c2VyL2hp'
    'c3Rvcnk/dXNlcm5hbWU9ZnpjcnltJywKICAgICAgICAgICAgICAgICAgICAgICAgICAgTm9uZSwgeydVc2VyLUFnZW50JzogVUEs'
    'ICdBY2NlcHQnOiAnYXBwbGljYXRpb24vanNvbid9KQogICAgICAgICAgICBmb3IgaXQgaW4gKGpzb24ubG9hZHMoZCkuZ2V0KCdk'
    'YXRhJykgb3IgW10pOgogICAgICAgICAgICAgICAgdmlkID0gaXQuZ2V0KCd2aWRlb0lkJywgJycpCiAgICAgICAgICAgICAgICBp'
    'ZiAnfCcgaW4gdmlkOgogICAgICAgICAgICAgICAgICAgIGZybSwgdXJsID0gdmlkLnNwbGl0KCd8JywgMSkKICAgICAgICAgICAg'
    'ICAgICAgICBvdXQuYXBwZW5kKHsKICAgICAgICAgICAgICAgICAgICAgICAgJ3ZvZF9pZCc6ICdoJCVzJCVzJyAlIChmcm0sIHVy'
    'bCksCiAgICAgICAgICAgICAgICAgICAgICAgICd2b2RfbmFtZSc6IGl0LmdldCgndmlkZW9OYW1lJywgJycpLAogICAgICAgICAg'
    'ICAgICAgICAgICAgICAndm9kX3BpYyc6IGl0LmdldCgndmlkZW9Db3ZlcicsICcnKSwKICAgICAgICAgICAgICAgICAgICAgICAg'
    'J3ZvZF9yZW1hcmtzJzogJyVzwrfnrKwlc+mbhicgJSAoZnJtLCBpdC5nZXQoJ3ZpZGVvUGFydCcsICcnKSksCiAgICAgICAgICAg'
    'ICAgICAgICAgfSkKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICBwYXNzCiAgICAgICAgcmV0dXJuIG91dAoK'
    'ICAgICMgLS0tLSBBVkJveCDosIPnlKjnuqblrprvvJpkZXRhaWxDb250ZW50IOeahCBpZHMg5LygIGxpc3QKICAgIGRlZiBkZXRh'
    'aWxDb250ZW50KHNlbGYsIGlkcyk6CiAgICAgICAgdHJ5OgogICAgICAgICAgICBpZHMgPSBsaXN0KGlkcyBvciBbXSkKICAgICAg'
    'ICAgICAgaWYgbm90IGlkczoKICAgICAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXX0KICAgICAgICBleGNlcHQgRXhjZXB0'
    'aW9uOgogICAgICAgICAgICByZXR1cm4geydsaXN0JzogW119CiAgICAgICAgb3V0ID0geyd2b2RfaWQnOiBpZHNbMF19CiAgICAg'
    'ICAgc2VsZi5fY3VyX2lkID0gaWRzWzBdCiAgICAgICAgaWYgaWRzWzBdLnN0YXJ0c3dpdGgoJ2gkJyk6CiAgICAgICAgICAgIF8s'
    'IGZybSwgdXJsID0gaWRzWzBdLnNwbGl0KCckJywgMikKICAgICAgICAgICAgcmV0dXJuIHsnbGlzdCc6IFtkaWN0KG91dCwgdm9k'
    'X25hbWU9J+e7p+e7reingueciycsCiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgdm9kX3BsYXlfZnJvbT1mcm0s'
    'CiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgdm9kX3BsYXlfdXJsPSfmraPniYckJXMnICUgdXJsLAogICAgICAg'
    'ICAgICAgICAgICAgICAgICAgICAgICAgICAgIHZvZF9waWM9JycsCiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAg'
    'dm9kX2NvbnRlbnQ9J+aSreaUvuWOhuWPssK357q/6LevOicgKyBmcm0pXX0KICAgICAgICB0cnk6CiAgICAgICAgICAgIGlmIG5v'
    'dCBzZWxmLl9lbnN1cmUoKToKICAgICAgICAgICAgICAgIHJhaXNlIFZhbHVlRXJyb3IoJ3NlY29uZGFyeSBrZXkgdW5hdmFpbGFi'
    'bGUnKQogICAgICAgICAgICBoaCA9IHNlbGYuX2hkcigpCiAgICAgICAgICAgIGhoWydDb250ZW50LVR5cGUnXSA9ICdhcHBsaWNh'
    'dGlvbi94LXByb3RvYnVmJwogICAgICAgICAgICBoaFsnQWNjZXB0J10gPSAnYXBwbGljYXRpb24veC1wcm90b2J1ZicKICAgICAg'
    'ICAgICAgZCA9IHNlbGYuX2h0dHAoSE9TVCArICcvYXBpL3Byb3RvL3Y1L2RyYW1hL2dldERldGFpbCcsCiAgICAgICAgICAgICAg'
    'ICAgICAgICAgICAgIHNlbGYuX3NlY3VyZV9tYXAoJ2lkPScgKyBpZHNbMF0pLCBoaCkKICAgICAgICAgICAgdG9wID0gX3BiKGQp'
    'CiAgICAgICAgICAgIGNvZGUgPSBbdiBmb3IgZm4sIHd0LCB2IGluIHRvcCBpZiBmbiA9PSAxIGFuZCB3dCA9PSAwXQogICAgICAg'
    'ICAgICBpZiAoY29kZVswXSBpZiBjb2RlIGVsc2UgMCkgIT0gMjAwOgogICAgICAgICAgICAgICAgcmV0dXJuIHsnbGlzdCc6IFtd'
    'fQogICAgICAgICAgICBkYXRhID0gW3YgZm9yIGZuLCB3dCwgdiBpbiB0b3AgaWYgZm4gPT0gMyBhbmQgd3QgPT0gMl0KICAgICAg'
    'ICAgICAgaWYgbm90IGRhdGE6CiAgICAgICAgICAgICAgICByZXR1cm4geydsaXN0JzogW119CiAgICAgICAgICAgIGRkID0gX3Bi'
    'KGRhdGFbMF0pCiAgICAgICAgICAgIGVwcyA9IFtdCiAgICAgICAgICAgIGZvciBmbiwgd3QsIHYgaW4gZGQ6CiAgICAgICAgICAg'
    'ICAgICBpZiB3dCA9PSAyIGFuZCBmbiA9PSAyOToKICAgICAgICAgICAgICAgICAgICBlcCA9IHt9CiAgICAgICAgICAgICAgICAg'
    'ICAgZm9yIGYzLCB3MywgdjMgaW4gX3BiKHYpOgogICAgICAgICAgICAgICAgICAgICAgICBpZiB3MyA9PSAyOgogICAgICAgICAg'
    'ICAgICAgICAgICAgICAgICAgZXBbZjNdID0gdjMuZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgICAg'
    'ICBpZiBlcC5nZXQoNCk6CiAgICAgICAgICAgICAgICAgICAgICAgIGVwcy5hcHBlbmQoZXApCiAgICAgICAgICAgICAgICAgICAg'
    'Y29udGludWUKICAgICAgICAgICAgICAgIGlmIHd0ICE9IDI6CiAgICAgICAgICAgICAgICAgICAgaWYgZm4gPT0gMTggYW5kICd2'
    'b2RfeWVhcicgbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICAgICAgb3V0Wyd2b2RfeWVhciddID0gc3RyKHYpCiAgICAg'
    'ICAgICAgICAgICAgICAgY29udGludWUKICAgICAgICAgICAgICAgIGlmIGZuID09IDkgYW5kICd2b2RfbmFtZScgbm90IGluIG91'
    'dDoKICAgICAgICAgICAgICAgICAgICBvdXRbJ3ZvZF9uYW1lJ10gPSB2LmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpCiAgICAg'
    'ICAgICAgICAgICBlbGlmIGZuID09IDEgYW5kICd2b2RfYXJlYScgbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXRb'
    'J3ZvZF9hcmVhJ10gPSB2LmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpCiAgICAgICAgICAgICAgICBlbGlmIGZuID09IDIgYW5k'
    'ICd2b2RfcGljJyBub3QgaW4gb3V0OgogICAgICAgICAgICAgICAgICAgIGNhbmRzID0gW10KICAgICAgICAgICAgICAgICAgICBm'
    'b3IgZjMsIHczLCB2MyBpbiBfcGIodik6CiAgICAgICAgICAgICAgICAgICAgICAgIGlmIHczID09IDI6CiAgICAgICAgICAgICAg'
    'ICAgICAgICAgICAgICB0ID0gdjMuZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgICAgICAgICAgICAg'
    'IGlmIHQuc3RhcnRzd2l0aCgnaHR0cCcpOgogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIGNhbmRzLmFwcGVuZCh0KQog'
    'ICAgICAgICAgICAgICAgICAgIGlmIGNhbmRzOgogICAgICAgICAgICAgICAgICAgICAgICBvdXRbJ3ZvZF9waWMnXSA9IG5leHQo'
    'KHUgZm9yIHUgaW4gY2FuZHMKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgaWYgdS5zdGFy'
    'dHN3aXRoKCdodHRwcycpKSwgY2FuZHNbMF0pCiAgICAgICAgICAgICAgICBlbGlmIGZuID09IDYgYW5kICd2b2RfY29udGVudCcg'
    'bm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXRbJ3ZvZF9jb250ZW50J10gPSByZS5zdWIoCiAgICAgICAgICAgICAg'
    'ICAgICAgICAgIHInPFtePl0rPicsICcnLCB2LmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpKQogICAgICAgICAgICAgICAgZWxp'
    'ZiBmbiA9PSAxMiBhbmQgJ3ZvZF9kaXJlY3Rvcicgbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXRbJ3ZvZF9kaXJl'
    'Y3RvciddID0gdi5kZWNvZGUoJ3V0Zi04JywgJ3JlcGxhY2UnKQogICAgICAgICAgICAgICAgZWxpZiBmbiA9PSAyNSBhbmQgJ3Zv'
    'ZF9hY3Rvcicgbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXRbJ3ZvZF9hY3RvciddID0gdi5kZWNvZGUoJ3V0Zi04'
    'JywgJ3JlcGxhY2UnKQogICAgICAgICAgICAgICAgZWxpZiBmbiA9PSAyNiBhbmQgJ3ZvZF9yZW1hcmtzJyBub3QgaW4gb3V0Ogog'
    'ICAgICAgICAgICAgICAgICAgIG91dFsndm9kX3JlbWFya3MnXSA9IHYuZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAg'
    'ICAgICAgICAgIGVsaWYgZm4gPT0gMjggYW5kICd2b2Rfbm90ZScgbm90IGluIG91dDoKICAgICAgICAgICAgICAgICAgICBvdXRb'
    'J3ZvZF9ub3RlJ10gPSB2LmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpCiAgICAgICAgICAgICMg5YiG6ZuGIC0+IOe6v+i3rwog'
    'ICAgICAgICAgICBsaW5lcyA9IHt9CiAgICAgICAgICAgIG9yZGVyID0gW10KICAgICAgICAgICAgZm9yIGVwIGluIGVwczoKICAg'
    'ICAgICAgICAgICAgIHRpdGxlID0gZXAuZ2V0KDIpIG9yIGVwLmdldCgzKSBvciAnJwogICAgICAgICAgICAgICAgcHRoID0gZXAu'
    'Z2V0KDQpIG9yICcnCiAgICAgICAgICAgICAgICBzcmMgPSBlcC5nZXQoOSkgb3IgJycKICAgICAgICAgICAgICAgIHNyY19jbiA9'
    'IGVwLmdldCgxMCkgb3IgJycKICAgICAgICAgICAgICAgIGxpbmUgPSBzcmNfY24gb3Igc3JjIG9yICfmraPniYcnCiAgICAgICAg'
    'ICAgICAgICBpZiBsaW5lIG5vdCBpbiBsaW5lczoKICAgICAgICAgICAgICAgICAgICBsaW5lc1tsaW5lXSA9IFtdCiAgICAgICAg'
    'ICAgICAgICAgICAgb3JkZXIuYXBwZW5kKGxpbmUpCiAgICAgICAgICAgICAgICBpZiByZS5tYXRjaChyJyg/aSkuKlwuKG1wNHxt'
    'M3U4fGZsdnxta3Z8YXZpfHRzfG1vdnxtcGR8bTRhfHdtdiknCiAgICAgICAgICAgICAgICAgICAgICAgICAgICByJyhcPy4qKT8k'
    'JywgcHRoKToKICAgICAgICAgICAgICAgICAgICBlcF91cmwgPSBwdGgKICAgICAgICAgICAgICAgIGVsc2U6CiAgICAgICAgICAg'
    'ICAgICAgICAgZXBfdXJsID0gYmFzZTY0LmI2NGVuY29kZShqc29uLmR1bXBzKAogICAgICAgICAgICAgICAgICAgICAgICB7J3Zv'
    'ZFBsYXlGcm9tJzogc3JjLCAncGxheVVybCc6IHB0aH0sCiAgICAgICAgICAgICAgICAgICAgICAgIHNlcGFyYXRvcnM9KCcsJywg'
    'JzonKSkuZW5jb2RlKCkpLmRlY29kZSgpCiAgICAgICAgICAgICAgICBtbSA9IHJlLm1hdGNoKHInXuesrD8wKihcZHsxLDR9KVvp'
    'm4bor53mnJ9dKD865a6M57uTKT8kJywgdGl0bGUpCiAgICAgICAgICAgICAgICBpZiBtbToKICAgICAgICAgICAgICAgICAgICB0'
    'aXRsZSA9IG1tLmdyb3VwKDEpCiAgICAgICAgICAgICAgICBsaW5lc1tsaW5lXS5hcHBlbmQoJyVzJCVzJyAlICh0aXRsZSBvciAn'
    '5q2j54mHJywgZXBfdXJsKSkKICAgICAgICAgICAgIyDnur/ot6/mjpLluo/vvIgyMDI2LTEwLTMxIOeUqOaIt+imgeaxgu+8ie+8'
    'mgogICAgICAgICAgICAjIOaKiiDoh6rlu7o0Sy0yIC8g6Ieq5bu6NEstMyAvIOiHquW7ujRLLTQg5o6S5Yiw5pyA5YmN6Z2i77yM'
    'SkQ0SyDntKfpmo/lhbblkI7vvIwKICAgICAgICAgICAgIyDlhbbkvZnnur/ot6/vvIjotoXpq5jmuIUgLyDok53lhYkgLyDlhbbk'
    'u5bvvInkv53mjIHljp/mnInnm7jlr7npobrluo/kuI3lj5jjgIIKICAgICAgICAgICAgZGVmIF9saW5lX3Jhbmsobm0pOgogICAg'
    'ICAgICAgICAgICAgaWYgbm0uc3RhcnRzd2l0aCgn6Ieq5bu6NEsnKToKICAgICAgICAgICAgICAgICAgICByZXR1cm4gKDAsIG5t'
    'KQogICAgICAgICAgICAgICAgaWYgbm0gPT0gJ0pENEsnOgogICAgICAgICAgICAgICAgICAgIHJldHVybiAoMSwgbm0pCiAgICAg'
    'ICAgICAgICAgICByZXR1cm4gKDIsIDAgaWYgJ+i2hemrmOa4hScgaW4gbm0gZWxzZQogICAgICAgICAgICAgICAgICAgICAgICAx'
    'IGlmICfok53lhYknIGluIG5tIGVsc2UgMiwgbm0pCiAgICAgICAgICAgIG9yZGVyLnNvcnQoa2V5PV9saW5lX3JhbmspCiAgICAg'
    'ICAgICAgIGlmIGxpbmVzOgogICAgICAgICAgICAgICAgb3V0Wyd2b2RfcGxheV9mcm9tJ10gPSAnJCQkJy5qb2luKG9yZGVyKQog'
    'ICAgICAgICAgICAgICAgb3V0Wyd2b2RfcGxheV91cmwnXSA9ICckJCQnLmpvaW4oJyMnLmpvaW4obGluZXNbbm1dKQogICAgICAg'
    'ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIGZvciBubSBpbiBvcmRlcikKICAgICAgICAgICAgICAgIG91'
    'dFsndm9kX3JlbWFya3MnXSA9IG91dC5nZXQoJ3ZvZF9yZW1hcmtzJykgb3IgKAogICAgICAgICAgICAgICAgICAgICflhajpm4Yn'
    'IGlmIGVwcyBlbHNlICcnKQogICAgICAgICAgICBvdXQuc2V0ZGVmYXVsdCgndm9kX25hbWUnLCAnJykKICAgICAgICAgICAgb3V0'
    'LnNldGRlZmF1bHQoJ3ZvZF9waWMnLCAnJykKICAgICAgICAgICAgcmV0dXJuIHsnbGlzdCc6IFtvdXRdfQogICAgICAgIGV4Y2Vw'
    'dCBFeGNlcHRpb246CiAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbb3V0XSBpZiBvdXQuZ2V0KCd2b2RfbmFtZScpIGVsc2Ug'
    'W119CgogICAgZGVmIHNlYXJjaENvbnRlbnQoc2VsZiwga2V5LCBxdWljaywgcGc9IjEiKToKICAgICAgICB0cnk6CiAgICAgICAg'
    'ICAgIHBnID0gaW50KHBnIG9yIDEpCiAgICAgICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICAgICAgcGcgPSAxCiAgICAgICAg'
    'dHJ5OgogICAgICAgICAgICBpZiBub3Qgc2VsZi5fZW5zdXJlKCk6CiAgICAgICAgICAgICAgICByZXR1cm4geydsaXN0JzogW10s'
    'ICdwYWdlJzogcGd9CiAgICAgICAgICAgIGhoID0gc2VsZi5faGRyKCkKICAgICAgICAgICAgaGhbJ0NvbnRlbnQtVHlwZSddID0g'
    'J2FwcGxpY2F0aW9uL3gtcHJvdG9idWYnCiAgICAgICAgICAgIGhoWydBY2NlcHQnXSA9ICdhcHBsaWNhdGlvbi94LXByb3RvYnVm'
    'JwogICAgICAgICAgICBxcyA9ICdwYWdlPSVzJnBhZ2VzaXplPTI0JnNlYXJjaEtleXM9JXMnICUgKHBnLCBrZXkpCiAgICAgICAg'
    'ICAgIGQgPSBzZWxmLl9odHRwKEhPU1QgKyAnL2FwaS9wcm90by92NS9kcmFtYS9zZWFyY2gnLAogICAgICAgICAgICAgICAgICAg'
    'ICAgICAgICBzZWxmLl9zZWN1cmVfbWFwKHFzKSwgaGgpCiAgICAgICAgICAgIHRvcCA9IF9wYihkKQogICAgICAgICAgICBjb2Rl'
    'ID0gW3YgZm9yIGZuLCB3dCwgdiBpbiB0b3AgaWYgZm4gPT0gMSBhbmQgd3QgPT0gMF0KICAgICAgICAgICAgaWYgKGNvZGVbMF0g'
    'aWYgY29kZSBlbHNlIDApICE9IDIwMDoKICAgICAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXSwgJ3BhZ2UnOiBwZ30KICAg'
    'ICAgICAgICAgZGF0YXMgPSBbdiBmb3IgZm4sIHd0LCB2IGluIHRvcCBpZiBmbiA9PSAzIGFuZCB3dCA9PSAyXQogICAgICAgICAg'
    'ICBpZiBub3QgZGF0YXM6CiAgICAgICAgICAgICAgICByZXR1cm4geydsaXN0JzogW10sICdwYWdlJzogcGd9CiAgICAgICAgICAg'
    'IG91dCA9IFtdCiAgICAgICAgICAgIGZvciBmbiwgd3QsIHYgaW4gX3BiKGRhdGFzWzBdKToKICAgICAgICAgICAgICAgIGlmIHd0'
    'ICE9IDIgb3IgZm4gPT0gMCBvciBmbiA+IDEwMDoKICAgICAgICAgICAgICAgICAgICBjb250aW51ZQogICAgICAgICAgICAgICAg'
    'aXRlbSA9IHsndm9kX2lkJzogJycsICd2b2RfbmFtZSc6ICcnLCAndm9kX3BpYyc6ICcnLAogICAgICAgICAgICAgICAgICAgICAg'
    'ICAndm9kX3JlbWFya3MnOiAnJ30KICAgICAgICAgICAgICAgIGZvciBmMywgdzMsIHYzIGluIF9wYih2KToKICAgICAgICAgICAg'
    'ICAgICAgICBpZiB3MyAhPSAyIGFuZCBub3QgKGYzID09IDMgYW5kIHczID09IDApOgogICAgICAgICAgICAgICAgICAgICAgICBj'
    'b250aW51ZQogICAgICAgICAgICAgICAgICAgIHRyeToKICAgICAgICAgICAgICAgICAgICAgICAgaWYgZjMgPT0gMyBhbmQgdzMg'
    'PT0gMDoKICAgICAgICAgICAgICAgICAgICAgICAgICAgIGl0ZW1bJ3ZvZF9pZCddID0gc3RyKHYzKQogICAgICAgICAgICAgICAg'
    'ICAgICAgICBlbGlmIGYzID09IDU6CiAgICAgICAgICAgICAgICAgICAgICAgICAgICBpdGVtWyd2b2RfbmFtZSddID0gdjMuZGVj'
    'b2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgICAgICAgICAgZWxpZiBmMyA9PSAyOgogICAgICAgICAgICAg'
    'ICAgICAgICAgICAgICAgIyDmtbfmiqUgYjY05LiyOiDlj5blhoXpg6hodHRwCiAgICAgICAgICAgICAgICAgICAgICAgICAgICBj'
    'YW5kcyA9IFt4LmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpCiAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICBm'
    'b3IgXywgdzQsIHggaW4gX3BiKHYzKQogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgaWYgdzQgPT0gMiBhbmQg'
    'eC5zdGFydHN3aXRoKGInaHR0cCcpXQogICAgICAgICAgICAgICAgICAgICAgICAgICAgaWYgY2FuZHM6CiAgICAgICAgICAgICAg'
    'ICAgICAgICAgICAgICAgICAgaXRlbVsndm9kX3BpYyddID0gbmV4dCgKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAg'
    'ICAgKHUgZm9yIHUgaW4gY2FuZHMgaWYgdS5zdGFydHN3aXRoKCdodHRwcycpKSwKICAgICAgICAgICAgICAgICAgICAgICAgICAg'
    'ICAgICAgICAgY2FuZHNbMF0pCiAgICAgICAgICAgICAgICAgICAgICAgIGVsaWYgZjMgPT0gMTM6CiAgICAgICAgICAgICAgICAg'
    'ICAgICAgICAgICBpdGVtWyd2b2RfcmVtYXJrcyddID0gdjMuZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAg'
    'ICAgICAgICAgICAgZWxpZiBmMyA9PSA0OgogICAgICAgICAgICAgICAgICAgICAgICAgICAgaXRlbVsndm9kX2NvbnRlbnQnXSA9'
    'IHYzLmRlY29kZSgKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAndXRmLTgnLCAncmVwbGFjZScpWzoxMDBdCiAgICAg'
    'ICAgICAgICAgICAgICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICAgICAgICAgICAgICAgICAgcGFzcwogICAgICAgICAgICAg'
    'ICAgaWYgaXRlbVsndm9kX2lkJ10gYW5kIGl0ZW1bJ3ZvZF9uYW1lJ106CiAgICAgICAgICAgICAgICAgICAgb3V0LmFwcGVuZChp'
    'dGVtKQogICAgICAgICAgICByZXR1cm4geydsaXN0Jzogb3V0LCAncGFnZSc6IHBnfQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246'
    'CiAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXSwgJ3BhZ2UnOiAxfQoKICAgICMgLS0tLSBBVkJveCDosIPnlKjnuqblrprv'
    'vJpwbGF5ZXJDb250ZW50IOeahCB2aXBGbGFncyDkvKAgbGlzdAogICAgZGVmIHBsYXllckNvbnRlbnQoc2VsZiwgZmxhZywgaWQs'
    'IHZpcEZsYWdzPU5vbmUpOgogICAgICAgIHVybCA9IGlkIG9yICcnCiAgICAgICAgdHJ5OgogICAgICAgICAgICBpZiBpZCBhbmQg'
    'bm90IGlkLnN0YXJ0c3dpdGgoJ2h0dHAnKSBhbmQgbm90IGlkLnN0YXJ0c3dpdGgoJ2gkJyk6CiAgICAgICAgICAgICAgICBqbSA9'
    'IGpzb24ubG9hZHMoYmFzZTY0LmI2NGRlY29kZShpZCkpCiAgICAgICAgICAgICAgICBwZiA9IGptLmdldCgndm9kUGxheUZyb20n'
    'LCAnJykKICAgICAgICAgICAgICAgIHB1ID0gam0uZ2V0KCdwbGF5VXJsJywgJycpCiAgICAgICAgICAgICAgICBpZiBub3Qgc2Vs'
    'Zi5fZW5zdXJlKCk6CiAgICAgICAgICAgICAgICAgICAgcmFpc2UgVmFsdWVFcnJvcignc2Vjb25kYXJ5IGtleSB1bmF2YWlsYWJs'
    'ZScpCiAgICAgICAgICAgICAgICBoaCA9IHNlbGYuX2hkcigpCiAgICAgICAgICAgICAgICBoaFsnQ29udGVudC1UeXBlJ10gPSAn'
    'YXBwbGljYXRpb24veC1wcm90b2J1ZicKICAgICAgICAgICAgICAgIGhoWydBY2NlcHQnXSA9ICdhcHBsaWNhdGlvbi94LXByb3Rv'
    'YnVmJwogICAgICAgICAgICAgICAgcXMgPSAndm9kUGxheUZyb209JXMmcGxheVVybD0lcycgJSAoCiAgICAgICAgICAgICAgICAg'
    'ICAgdXJsbGliLnBhcnNlLnF1b3RlKHBmKSwgdXJsbGliLnBhcnNlLnF1b3RlKHB1LCBzYWZlPScnKSkKICAgICAgICAgICAgICAg'
    'IGQgPSBzZWxmLl9odHRwKEhPU1QgKyAnL2FwaS9wcm90by92NS92aWRlb1VzYWJsZVVybCcsCiAgICAgICAgICAgICAgICAgICAg'
    'ICAgICAgICAgICBzZWxmLl9zZWN1cmVfbWFwKHFzKSwgaGgpCiAgICAgICAgICAgICAgICB0b3AgPSBfcGIoZCkKICAgICAgICAg'
    'ICAgICAgIGNvZGUgPSBbdiBmb3IgZm4sIHd0LCB2IGluIHRvcCBpZiBmbiA9PSAxIGFuZCB3dCA9PSAwXQogICAgICAgICAgICAg'
    'ICAgaWYgKGNvZGVbMF0gaWYgY29kZSBlbHNlIDApID09IDIwMDoKICAgICAgICAgICAgICAgICAgICBkYXRhID0gW3YgZm9yIGZu'
    'LCB3dCwgdiBpbiB0b3AgaWYgZm4gPT0gMyBhbmQgd3QgPT0gMl0KICAgICAgICAgICAgICAgICAgICBpZiBkYXRhOgogICAgICAg'
    'ICAgICAgICAgICAgICAgICBnb3QgPSAnJwogICAgICAgICAgICAgICAgICAgICAgICBmb3IgZm4sIHd0LCB2IGluIF9wYihkYXRh'
    'WzBdKToKICAgICAgICAgICAgICAgICAgICAgICAgICAgIGlmIGZuID09IDEgYW5kIHd0ID09IDI6CiAgICAgICAgICAgICAgICAg'
    'ICAgICAgICAgICAgICAgdCA9IHYuZGVjb2RlKCd1dGYtOCcsICdyZXBsYWNlJykKICAgICAgICAgICAgICAgICAgICAgICAgICAg'
    'ICAgICBpZiB0LnN0YXJ0c3dpdGgoJ2h0dHAnKToKICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgZ290ID0gdAog'
    'ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICBicmVhawogICAgICAgICAgICAgICAgICAgICAgICBpZiBub3QgZ290'
    'OgogICAgICAgICAgICAgICAgICAgICAgICAgICAgbW0gPSByZS5zZWFyY2gocmInaHR0cHM/Oi8vW1x4MjEtXHg3ZV0rJywgZGF0'
    'YVswXSkKICAgICAgICAgICAgICAgICAgICAgICAgICAgIGlmIG1tOgogICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIGdv'
    'dCA9IG1tLmdyb3VwKDApLmRlY29kZSgndXRmLTgnLCAncmVwbGFjZScpCiAgICAgICAgICAgICAgICAgICAgICAgIGlmIGdvdDoK'
    'ICAgICAgICAgICAgICAgICAgICAgICAgICAgIHVybCA9IGdvdAogICAgICAgICAgICBlbGlmIG5vdCB1cmwuc3RhcnRzd2l0aCgn'
    'aHR0cCcpOgogICAgICAgICAgICAgICAgdXJsID0gJ2h0dHA6Ly8nCiAgICAgICAgZXhjZXB0IEV4Y2VwdGlvbjoKICAgICAgICAg'
    'ICAgcGFzcwogICAgICAgIHJldHVybiB7J3BhcnNlJzogMCwgJ3BsYXlVcmwnOiAnJywgJ3VybCc6IHVybCwKICAgICAgICAgICAg'
    'ICAgICdoZWFkZXInOiB7J1VzZXItQWdlbnQnOiBVQX19CgogICAgZGVmIGxvY2FsUHJveHkoc2VsZiwgdXJsKToKICAgICAgICB0'
    'cnk6CiAgICAgICAgICAgIHJldHVybiB1cmwKICAgICAgICBleGNlcHQgRXhjZXB0aW9uOgogICAgICAgICAgICByZXR1cm4gTm9u'
    'ZQoKICAgIGRlZiBsaXZlQ29udGVudChzZWxmLCBmaWx0ZXI9RmFsc2UpOgogICAgICAgIHRyeToKICAgICAgICAgICAgcmV0dXJu'
    'IHsnbGlzdCc6IFtdfQogICAgICAgIGV4Y2VwdCBFeGNlcHRpb246CiAgICAgICAgICAgIHJldHVybiB7J2xpc3QnOiBbXX0KCiAg'
    'ICBkZWYgaXNWaWRlb0Zvcm1hdChzZWxmLCB1cmwpOgogICAgICAgIHJldHVybiBUcnVlCgogICAgZGVmIGlzVGV4dEZvcm1hdChz'
    'ZWxmLCB1cmwpOgogICAgICAgIHJldHVybiBGYWxzZQoKICAgIGRlZiBkZXN0cm95KHNlbGYpOgogICAgICAgIHRyeToKICAgICAg'
    'ICAgICAgc2VsZi5fcmVhZHkgPSBGYWxzZQogICAgICAgICAgICBzZWxmLl90cmllZCA9IFRydWUKICAgICAgICBleGNlcHQgRXhj'
    'ZXB0aW9uOgogICAgICAgICAgICBwYXNzCg=='
)


def _jz_module():
    """加载橘汁客户端（base64 解出源码，exec 到独立命名空间）。"""
    if _JZ_G:
        return _JZ_G
    try:
        src = base64.b64decode(''.join(_JZ_SRC_B64)).decode('utf-8')
        g = {'__name__': 'xfy4k'}
        exec(compile(src, 'xfy4k', 'exec'), g)
        _JZ_G.update(g)
    except Exception as e:
        print('[jz4k] load fail', e)
    return _JZ_G


def _jz_spider(wait_sec=0):
    """返回已登录的橘汁 Spider 实例，失败返回 None（带 60 秒冷却）。

    wait_sec > 0 时最多等这么久（用后台线程 join 实现），
    避免橘汁网关挂了把详情拖死。
    """
    if not JZ4K_ON:
        return None
    if _JZ_SP['obj'] is not None and _JZ_SP['ok']:
        return _JZ_SP['obj']
    if wait_sec <= 0:
        return _jz_spider_once()
    box = {}

    def run():
        box['sp'] = _jz_spider_once()

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(wait_sec)
    except Exception:
        return None
    return box.get('sp')


def _jz_spider_once():
    with _JZ_LOCK2:
        if _JZ_SP['obj'] is not None and _JZ_SP['ok']:
            return _JZ_SP['obj']
        now = time.time()
        if now - _JZ_SP['tried'] < 60:
            return None
        _JZ_SP['tried'] = now
        g = _jz_module()
        if not g:
            return None
        try:
            sp = g['Spider']()
            sp.init('')
            if sp._ensure():
                _JZ_SP['obj'] = sp
                _JZ_SP['ok'] = True
                return sp
        except Exception:
            pass
        return None



def _jz_warm():
    """后台登录橘汁：源初始化时调一次，避免首次打开详情时现场等 2~3 秒。"""
    if not JZ4K_ON:
        return

    def run():
        try:
            _jz_spider()
        except Exception:
            pass
        finally:
            _JZ_SP['warming'] = False

    if _JZ_SP['ok'] or _JZ_SP['obj'] is not None:
        return
    if _JZ_SP['warming']:
        return
    _JZ_SP['warming'] = True
    try:
        threading.Thread(target=run, daemon=True).start()
    except Exception:
        _JZ_SP['warming'] = False


def _jz_ready():
    """只在「已登录」时返回实例；未登录就触发后台登录并立即返回 None。

    详情页用它：宁可这次少一条 4K 线，也不让用户等 3 秒。
    """
    if _JZ_SP['obj'] is not None and _JZ_SP['ok']:
        return _JZ_SP['obj']
    _jz_warm()
    return None


def _jz_live_list(page=1, pagesize=48):
    """拉橘汁直播频道列表（typeId1=25 是直播分类，源作者误当成动漫了）。

    返回 [{'vod_id','vod_name','vod_pic','vod_remarks'}]，失败返回 []。
    """
    key = 'jzlive2:%s' % page
    hit = _cget(key, LIVE_TTL)
    if hit is not None:
        return hit
    sp = _jz_spider(12)
    if sp is None:
        return []
    try:
        hh = sp._hdr()
        hh['Content-Type'] = 'application/x-protobuf'
        hh['Accept'] = 'application/x-protobuf'
        qs = 'page=%d&pagesize=%d&typeId1=%s' % (page, pagesize, JZ_LIVE_TID)
        d = sp._http(_jz_host(sp) + '/api/proto/v5/drama/category',
                     sp._secure_map(qs), hh)
        top = _jz_pb_of(sp, d)
        datas = [v for fn, wt, v in top if fn == 3 and wt == 2]
        out = []
        if not datas:
            return []
        for fn, wt, v in _jz_pb_of(sp, datas[0]):
            if wt != 2:
                continue
            it = {}
            for f3, w3, v3 in _jz_pb_of(sp, v):
                if w3 == 0:
                    it['f%d' % f3] = v3
                elif w3 == 2:
                    try:
                        it['f%d' % f3] = v3.decode('utf-8', 'replace')
                    except Exception:
                        pass
            nm = it.get('f5')
            vid = it.get('f3')
            if not nm or not vid:
                continue
            out.append({'vod_id': 'live-' + str(vid), 'vod_name': str(nm),
                        'vod_pic': str(it.get('f2') or ''),
                        'vod_remarks': '直播'})
        _cset(key, out, True)
        return out
    except Exception:
        return []


def _jz_host(sp):
    """橘汁网关地址：优先用模块内的 HOST，跟随它换域名。"""
    try:
        g = _jz_module()
        h = g.get('HOST')
        if h:
            return h
    except Exception:
        pass
    return JZ_HOST


def _jz_pb_of(sp, buf):
    """复用橘汁模块里的 protobuf 解析器。"""
    g = _jz_module()
    return g['_pb'](buf)


def _jz_live_episodes(vid):
    """取直播频道的所有台（一个频道内含多个电视台）。"""
    key = 'jzliveep2:%s' % vid
    hit = _cget(key, LIVE_TTL)
    if hit is not None:
        return hit
    sp = _jz_spider(12)
    if sp is None:
        return []
    try:
        d = sp.detailContent([str(vid)])
        vods = d.get('list') or []
        if not vods:
            return []
        v = vods[0]
        froms = (v.get('vod_play_from') or '').split('$$$')
        urls = (v.get('vod_play_url') or '').split('$$$')
        cells = []
        for i, f in enumerate(froms):
            if i >= len(urls):
                continue
            for c in urls[i].split('#'):
                if '$' in c:
                    cells.append(c)
        _cset(key, cells, True)
        return cells
    except Exception:
        return []


def _live_detail(lvid):
    """直播频道详情：把频道内所有台做成一条「直播」线路。"""
    cells = _jz_live_episodes(lvid)
    if not cells:
        return {"list": []}
    name = "直播频道"
    try:
        for it in _jz_live_list(1):
            if str(it.get("vod_id")) == str(lvid):
                name = it.get("vod_name") or name
                break
    except Exception:
        pass
    eps = []
    for i, c in enumerate(cells):
        ename = c.split("$", 1)[0] or ("台%d" % (i + 1))
        eps.append("%s$live|%s|%d" % (ename, lvid, i))
    return {"list": [{
        "vod_id": "live-" + str(lvid),
        "vod_name": name,
        "vod_pic": "",
        "vod_remarks": "%d 个台" % len(cells),
        "vod_content": "直播频道（来源：橘汁）",
        "vod_play_from": "直播",
        "vod_play_url": "#".join(eps),
    }]}


def _jz_has4k(vods):
    """橘汁详情里找「自建4K」那条线路的 episodes。"""
    for v in vods:
        froms = (v.get('vod_play_from') or '').split('$$$')
        urls = (v.get('vod_play_url') or '').split('$$$')
        for i, fname in enumerate(froms):
            if '4K' not in fname.upper():
                continue
            if i >= len(urls):
                continue
            eps = [c for c in urls[i].split('#') if '$' in c]
            if eps:
                return [c.split('$', 1)[1] for c in eps]
    return []


def _jz_lookup(name, want_eps, wait=False):
    """按 片名+集数 在橘汁找同名含4K条目，返回 4K 线路的 token 列表。

    wait=False（详情页）：只用已登录实例，不现场登录，避免拖慢详情。
    wait=True（播放时）：允许现场登录，多等 2 秒换一条 4K 线。
    """
    key = 'jz4k3:%s|%d' % (name.strip(), want_eps)
    hit = _cget(key, JZ_TTL)
    if hit is not None:
        return hit
    sp = _jz_spider(12) if wait else _jz_ready()
    if sp is None:
        # None = 网关还没就绪（未知），跟"确认没 4K"的 [] 区分开。
        # 详情页靠这个决定要不要缓存，避免把"暂无4K"锁 6 小时。
        return None
    try:
        r = sp.searchContent(name, False, 1)
        for it in (r.get('list') or [])[:20]:
            if str(it.get('vod_name') or '').strip() != name.strip():
                continue
            d = sp.detailContent([it['vod_id']])
            vods = d.get('list') or []
            toks = _jz_has4k(vods)
            if not toks:
                continue
            # want_eps > 0 时必须集数吻合（容差 3），否则会拿错片
            # （例：凡人修仙传 有动漫201集 和 剧版30集，两个同名）
            if want_eps and abs(len(toks) - want_eps) > 3:
                continue
            _cset(key, toks, True)
            return toks
    except Exception:
        pass
    # 空结果只放内存短缓存（60 秒），不落盘 —— 否则一次网络抖动会让
    # 这部片 6 小时都没有 4K 线。
    _cset(key, [], False)
    return []


class Spider(BaseSpider):
    def __init__(self, *args, **kwargs):
        # 安卓壳 / drpy-node T4 可能传入 t4_api、query_params 等额外关键字参数，
        # 不吸收会 TypeError。这里全部吞掉，不影响本脚本逻辑。
        self.t4_api = kwargs.pop("t4_api", None)
        self.query_params = kwargs.pop("query_params", None)
        self.extend = ""

    def getName(self):
        return BRAND

    def isVideoFormat(self, url):
        return bool(re.search(r"\.(m3u8|mp4)(\?|$)", str(url or ""), re.I))

    def manualVideoCheck(self):
        return False

    def getDependence(self):
        # 本脚本不依赖框架注入任何模块：
        # 网络走标准库 urllib，加密只用 Crypto(pycryptodome) 且有纯 Python 兜底，
        # 基类方法一个都不调用。故返回空列表是准确的。
        return []

    def init(self, extend=""):
        self.extend = extend if extend is not None else ""
        self._first_ep_warmed = set()
        # 后台预登录 4K 网关，等用户点进详情时通常已就绪
        try:
            _jz_warm()
        except Exception:
            pass
        # 安卓壳可能在 init 后才把模块对象塞进 extend 列表，这里顺手接一下，
        # 保证与 T4 依赖注入风格兼容（本脚本不强制要求）。
        if isinstance(extend, list):
            for lib in extend:
                if ".Spider" in str(type(lib)):
                    self.t4_api = self.t4_api or lib
                    break

    # ---------------------------- 取流 -------------------------
    def _play_once(self, vid, idx, ji, vuk, y=0):
        """取指定线路（y）的直链。返回 (urls, 原因, 是否广告拦截, 该线是否不存在)。"""
        # t/isjiid 的组合：站点对不同片源认不同组合，逐个试，命中即返回。
        # 注意 y 不参与组合——y 是线路号，由调用方指定。
        for t, isjiid in ((0, 0), (0, 1), (2, 0), (2, 1)):
            qs = ("/vc/api/video/playurl?sid=%s&ji=%s&jiIndex=%d&t=%d&y=%d&isjiid=%d"
                  "&androidId=%s&modelName=%s&newDeviceCode=%s&b=%s&version=%s"
                  "&baoming=%s&channel=%s") % (
                vid, _enc(ji if ji != "" else idx), idx, t, y, isjiid,
                _enc(DEV["dc"]), _enc(MODEL), _enc(DEV["ndev"]), _enc(DEV["b"]),
                _enc(VER), _enc(PKG), CHANNEL)
            code, text = _http(HOST + qs, headers={"vuk": vuk}, timeout=TIMEOUT)
            obj = _jparse(decrypt_text(text))
            if not obj:
                continue
            urls = pick_urls(obj)
            if urls:
                return urls, "", False, False
            data = obj.get("data") or {}
            hint = str(obj.get("msg") or data.get("tishi") or "").strip()
            inner = data.get("code")
            # 10410 = 该片没有这条线路（y 超范围），换 t 也没用，直接放弃这条线
            if inner == 10410:
                return [], "", False, True
            # 10408 = 该片源本身无直链（片库里有条目但没买版权/已下线）
            if inner == 10408:
                return [], "该片源无版权或已下线（10408）", False, False
            if int(obj.get("code") or 0) == 10306 or "广告" in hint:
                return [], hint or "站点要求观看广告（10306）", True, False
            if hint and hint not in ("success", "ok", "获取成功"):
                hint_out = hint
        return [], "", False, False

    def _lines_of(self, vid):
        """探测某部影片有哪些线路（y=0..3）。结果缓存 6 小时。

        每条线路要烧一个设备号额度，所以这里只探"有没有这条线"，
        真正取链时再用新设备号。探测结果决定详情里给用户显示几条线路。
        """
        key = "lines:" + str(vid)
        hit = _cget(key, LINE_TTL)
        if hit is not None:
            return hit
        found = []
        vuk = _md5(str(vid) + VUK_MIDDLE + VUK_KEY)
        for y in range(LINE_MAX):
            with DEV_LOCK:
                DEV["dc"] = device_code("probe")
                DEV["b"] = ""
                DEV["uid"] = 0
                DEV["ndev"] = ""
                DEV["inited"] = False
            if not ensure_device(False):
                continue
            urls, _why, _ad, no_line = self._play_once(vid, 0, "1", vuk, y)
            if urls:
                found.append(y)
            elif no_line:
                # 这条线不存在，后面的 y 一般也不存在，直接停
                break
            # 有链但取失败（比如额度/临时故障）也算这条线存在
            elif not no_line and y == 0:
                found.append(y)
        _cset(key, found, True)
        return found

    def play_url(self, vid, idx, ji, want_y=None):
        """取直链。want_y 指定线路；不指定则按 0..3 顺序试，第一个成功即用。"""
        key = "pl:%s|%s|%s|%s" % (vid, idx, ji, "" if want_y is None else want_y)
        hit = _cget(key, PL_TTL)
        if hit:
            # 缓存命中先探活：直链带 sign/expires，过期后播放器只会黑屏。
            # 探活很便宜（Range 1KB），比让用户看黑屏再手动重试划算。
            if _alive(hit):
                return hit, ""
            _CACHE.pop(key, None)
        vuk = _md5(str(vid) + VUK_MIDDLE + VUK_KEY)
        msg = ""
        # 站点规则：每个设备号只免费给 1 条直链，第 2 次起返回 66.m3u8 占位。
        # 所以每次取链都换一个全新设备号（等价于「看广告换额度」，但省掉 30s）。
        # ponytail: 直接换号，不跑广告回调——广告那 5 个请求换来的额度只有 1 次，
        #           换号同样 1 次且少 5 个请求。若站点开始按 IP 限流再启用 unlock_ad。
        ys = [want_y] if want_y is not None else list(range(LINE_MAX))
        for y in ys:
            for attempt in range(2):
                with DEV_LOCK:
                    DEV["dc"] = device_code("rotate")
                    DEV["b"] = ""
                    DEV["uid"] = 0
                    DEV["ndev"] = ""
                    DEV["inited"] = False
                    DEV["unlocked"] = False
                if not ensure_device(False):
                    msg = msg or "设备注册失败，无法取直链"
                    continue
                urls, why, _ad_block, no_line = self._play_once(vid, idx, ji, vuk, y)
                if urls:
                    _cset(key, urls[0], True)
                    if len(urls) > 1:
                        _cset(key + ":alt", urls[1:4], True)
                    return urls[0], ""
                msg = why or msg
                if no_line:
                    # 这条线不存在，换下一条
                    break
                time.sleep(0.3 * (attempt + 1))
            if want_y is not None:
                break
        # 全失败：若还有旧缓存（哪怕过期）就先给旧的，播放器能试一把
        stale = _CACHE.get(key)
        if stale and stale[1]:
            return stale[1], ""
        return "", msg or "直链获取失败"

    def _warm_first(self, vid, idx, ji):
        """已废弃：预取下一集会白烧一个设备号额度（每号只能换 1 条直链）。

        保留空实现而不是删掉，是因为 playerContent 里还有调用点；
        真要预取必须换用「同一设备号」的额度，而那样第二次必然拿到 66.m3u8。
        结论：不预取。点哪集取哪集，靠 PL_TTL 缓存复用。
        """
        return

    # ---------------------------- 入口 -------------------------
    def homeContent(self, filter):
        result = {"class": [{"type_id": tid, "type_name": name} for tid, name in CLASSES]}
        if LIVE_ON:
            result["class"].append({"type_id": LIVE_TID, "type_name": "📺直播"})
        if filter:
            result["filters"] = _FILTER
        return result

    def homeVideoContent(self):
        hit = _cget("home", HOME_TTL)
        if hit:
            return hit
        code, text = _http(HOST + home_path(), timeout=TIMEOUT)
        blocks = _jparse(decrypt_text(text))
        out, seen = [], set()

        def push(arr, def_type):
            for vod in parse_list(arr, def_type):
                if vod["vod_id"] in seen:
                    continue
                seen.add(vod["vod_id"])
                out.append(vod)

        if isinstance(blocks, list):
            for b in blocks:
                b = b if isinstance(b, dict) else {}
                title = str(b.get("title") or b.get("mokuaiming") or "")
                def_type = ""
                for tid, _ in CLASSES:
                    if tid in title:
                        def_type = tid
                data = b.get("data") if isinstance(b.get("data"), list) else []
                push(data[:6] if title == "轮播图" else data, def_type)
        result = {"list": out[:60]}
        if result["list"]:
            _cset("home", result)
        ensure_device(True)
        return result

    def categoryContent(self, tid, pg, filter, extend):
        page = _as_page(pg)
        if LIVE_ON and str(tid) == LIVE_TID:
            lst = _jz_live_list(page)
            return {"page": page, "pagecount": page + 1 if lst else page,
                    "limit": len(lst), "total": len(lst), "list": lst}
        type_ = str(tid or "").strip()
        if type_ not in [c[0] for c in CLASSES]:
            type_ = "剧集"
        ext = _as_dict(extend)          # 安卓传字符串 / 桌面传 dict，统一成 dict
        cls = str(ext.get("cls") or "全部").strip() or "全部"
        region = str(ext.get("region") or "全部").strip() or "全部"
        year = str(ext.get("year") or "全部").strip() or "全部"
        sort = str(ext.get("sort") or "最新").strip()
        if sort not in ("最热", "评分"):
            sort = "最新"
        key = "list:%s|%s|%s|%s|%s:%d" % (type_, cls, region, year, sort, page)
        hit = _cget(key, LIST_TTL)
        if hit:
            return hit
        code, text = _http(HOST + cat_path(type_, cls, region, year, sort, page), timeout=TIMEOUT)
        arr = _jparse(decrypt_text(text))
        lst = parse_list(arr, type_)
        empty = not isinstance(arr, list) or not arr
        full = len(lst) >= PAGE_SIZE
        pagecount = page if empty else (page + 1 if full else page)
        result = {"page": page, "pagecount": pagecount, "limit": len(lst),
                  "total": 0 if empty else page * PAGE_SIZE, "list": lst}
        if lst:
            _cset(key, result)
        return result

    def searchContent(self, key, quick=False, pg="1"):
        kw = str(key or "").strip()
        page = _as_page(pg)
        if not kw:
            return {"page": 1, "pagecount": 1, "limit": 0, "total": 0, "list": []}
        ckey = "search:%s:%d" % (kw, page)
        hit = _cget(ckey, 90)
        if hit:
            return hit
        code, text = _http(HOST + search_path(kw, page), timeout=TIMEOUT)
        arr = _jparse(decrypt_text(text))
        lst = parse_list(arr)
        result = {"page": page, "pagecount": page, "limit": len(lst),
                  "total": len(lst), "list": lst}
        if lst:
            _cset(ckey, result)
        return result

    def searchContentPage(self, key, quick=False, pg=1):
        """FongMi 搜索翻页实际调用这个方法，缺了会导致搜索结果只有第一页。"""
        return self.searchContent(key, quick, pg)

    def detailContent(self, ids):
        raw_id = str((ids[0] if isinstance(ids, (list, tuple)) and ids else ids) or "")
        if LIVE_ON and raw_id.startswith("live-"):
            return _live_detail(raw_id[5:])
        # 兼容：万一壳子把前缀吃掉，只要这个 id 在直播频道列表里就按直播处理
        if LIVE_ON and raw_id.isdigit():
            try:
                for it in _jz_live_list(1):
                    if str(it.get("vod_id")).replace("live-", "") == raw_id:
                        return _live_detail(raw_id)
            except Exception:
                pass
        vid = re.sub(r"\D", "", raw_id)
        if not vid:
            return {"list": []}
        key = "detail7:" + vid
        hit = _cget(key, DETAIL_TTL)
        if hit:
            return {"list": [hit[0]]}
        code, text = _http(HOST + detail_path(vid), timeout=TIMEOUT)
        detail = _jparse(decrypt_text(text))
        if not isinstance(detail, dict) or not (detail.get("videoName") or detail.get("name")):
            # 拿不到就退回缓存里的旧版本（哪怕过期），总比列表空白强
            stale = _CACHE.get(key)
            if stale:
                return {"list": [stale[1][0]]}
            return {"list": []}
        # 探线路：决定详情里显示几条线。探测结果缓存 6 小时，不每次都探。
        try:
            lines = self._lines_of(vid)
        except Exception:
            lines = [0]
        if not lines:
            lines = [0]
        vod, play, _total = build_vod(detail, vid, lines=lines)
        # 4K 增强：按 片名+集数 去橘汁找同名含4K条目，找到就多挂一条线。
        # 失败静默（橘汁挂了/没这部/没4K），主源功能不受影响。
        _jz_ok = True
        try:
            if JZ4K_ON and play:
                nm = vod.get("vod_name") or ""
                want = len(play)
                # wait=True：等橘汁登录（最多 12 秒）。首次详情多花 2~3 秒，
                # 换来第一次就有 4K 线路，之后走缓存。
                toks = _jz_lookup(nm, want, wait=True)
                # 注意：这里**不能**退化成 want=0 兜底。
                # 同名不同版本的片很多（凡人修仙传：动漫201集 / 剧版30集），
                # 不限集数会拿错片 —— 表现为 4K 线路集数对不上、播放全失败。
                if toks is None:
                    # 网关未就绪：本次不加 4K，并且（关键）不缓存详情，
                    # 否则这次"没 4K"会被缓存 6 小时。
                    _jz_ok = False
                if toks:
                    # 集数按 trgfd 的来，token 按顺序对齐；多出的截掉、少的复用最后一个
                    cells = []
                    for i, ep in enumerate(play[:len(toks)]):
                        ename = clean_text((ep or {}).get("name") or "") or ("第%d集" % (i + 1))
                        cells.append("%s$%s|%s|%d|%d" % (
                            ename, JZ_LINE_KEY, nm, want, i))
                    if cells:
                        vod["vod_play_from"] = (vod.get("vod_play_from") or "") + "$$$" + JZ_LINE_NAME
                        vod["vod_play_url"] = (vod.get("vod_play_url") or "") + "$$$" + "#".join(cells)
        except Exception:
            pass
        # 去重 + 4K 提前：用每条线首集直链当指纹，同源只留一条。
        # 这一步要逐线取链（烧设备号），所以结果随详情一起缓存 6 小时，
        # 不会每次打开详情都重算。
        try:
            if DEDUP_ON and vod.get("vod_play_from"):
                froms = (vod.get("vod_play_from") or "").split("$$$")
                urls = (vod.get("vod_play_url") or "").split("$$$")
                sigs = []
                for i, f in enumerate(froms):
                    if i >= len(urls):
                        sigs.append((f, ""))
                        continue
                    cells = [c for c in urls[i].split("#") if "$" in c]
                    sigs.append((f, _line_sig(self, vid, [{"url": c.split("$", 1)[1]}
                                                         for c in cells[:1]])))
                if any(x[1] for x in sigs):
                    vod = _dedup_and_order(vod, sigs)
        except Exception:
            pass
        if not _jz_ok:
            # 不缓存，让下次详情重新尝试拿 4K 线路
            return {"list": [vod]}
        _cset(key, (vod, play), True)
        # 不在这里注册设备：注册只为取直链，详情阶段用不到，
        # 提前注册等于白占一个设备号（每号只能换 1 条直链）。
        return {"list": [vod]}

    def playerContent(self, flag, id, vipFlags=None):
        raw = str(id or "").strip()
        # 4K 线路：xfy4k|片名|集下标   —— 懒解析，只在真正播放时才打橘汁网关
        if LIVE_ON and raw.startswith("live|"):
            try:
                parts = raw.split("|")
                lvid = parts[1] if len(parts) > 1 else ""
                idx = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                cells = _jz_live_episodes(lvid)
                if not cells:
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                            "header": dict(PLAY_HEADERS), "msg": "直播列表为空"}
                if idx >= len(cells):
                    idx = len(cells) - 1
                tok = cells[idx].split("$", 1)[1]
                sp = _jz_spider(12)
                if sp is None:
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                            "header": dict(PLAY_HEADERS), "msg": "直播网关未就绪"}
                u = ""
                for _try in range(3):
                    r = sp.playerContent("直播", tok)
                    u = (r or {}).get("url") or ""
                    if u.startswith("http"):
                        break
                    time.sleep(0.3 * (_try + 1))
                if u.startswith("http"):
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": u,
                            "header": dict(PLAY_HEADERS)}
                return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                        "header": dict(PLAY_HEADERS), "msg": "直播取流失败"}
            except Exception as e:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                        "header": dict(PLAY_HEADERS), "msg": "直播异常:%s" % str(e)[:40]}
        if raw.startswith(JZ_LINE_KEY + "|"):
            try:
                parts = raw.split("|")
                # 格式：xfy4k|片名|集数|下标
                name = parts[1] if len(parts) > 1 else ""
                want = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                idx = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                toks = _jz_lookup(name, want, wait=True)
                if not toks:
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                            "header": dict(PLAY_HEADERS),
                            "msg": "该片无 4K 线路"}
                if idx >= len(toks):
                    idx = len(toks) - 1
                sp = _jz_spider()
                if sp is None:
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                            "header": dict(PLAY_HEADERS),
                            "msg": "4K 网关未就绪"}
                u = ""
                # 网关偶发抽风：同一 token 重试 3 次（每次约 0.5s，总开销可接受）
                for _try in range(3):
                    r = sp.playerContent(JZ_LINE_NAME, toks[idx])
                    u = (r or {}).get("url") or ""
                    if u.startswith("http"):
                        break
                    time.sleep(0.4 * (_try + 1))
                if u.startswith("http"):
                    return {"parse": 0, "jx": 0, "playUrl": "", "url": u,
                            "header": dict(PLAY_HEADERS)}
                # 这一集失败：清掉整部片的 token 缓存，下次重新拉（网关偶发抽风）
                try:
                    _CACHE.pop("jz4k:%s|%d" % (name.strip(), want), None)
                except Exception:
                    pass
                return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                        "header": dict(PLAY_HEADERS),
                        "msg": "4K 解析失败"}
            except Exception as e:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                        "header": dict(PLAY_HEADERS),
                        "msg": "4K 异常:%s" % str(e)[:40]}
        # 集标识格式：vid|idx|ji|y
        #   ji 从 1 开始，直接对应片源文件名
        #   y  是线路号（0~3），空表示"按 0..3 顺序试，第一条能用的就用"
        m = re.match(r"^(\d+)\|(\d+)\|(\d*)(?:\|(\d*))?$", raw)
        if m:
            vid, idx, ji = m.group(1), int(m.group(2)), m.group(3)
            ytxt = m.group(4)
            want_y = int(ytxt) if (ytxt not in (None, "")) else None
            try:
                url, msg = self.play_url(vid, idx, ji, want_y)
            except Exception as e:
                url, msg = "", "取链异常：%s" % str(e)[:60]
            if url:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": url,
                        "header": dict(PLAY_HEADERS)}
            alt = _cget("pl:%s|%s|%s|%s:alt" % (vid, idx, ji, "" if want_y is None else want_y), PL_TTL)
            if alt:
                return {"parse": 0, "jx": 0, "playUrl": "", "url": alt[0],
                        "header": dict(PLAY_HEADERS)}
            return {"parse": 0, "jx": 0, "playUrl": "", "url": "",
                    "header": dict(PLAY_HEADERS), "msg": msg}
        if re.match(r"^https?://", raw, re.I):
            return {"parse": 0, "jx": 0, "playUrl": "", "url": raw, "header": dict(PLAY_HEADERS)}
        return {"parse": 0, "jx": 0, "playUrl": "", "url": "", "header": dict(PLAY_HEADERS),
                "msg": "无效播放标识"}


if __name__ == "__main__":
    # 最小自检：python 小鸡看看.py   —— 断网/改域名时会在这里炸，而不是在电视上炸
    import sys
    sp = Spider()
    sp.init("")

    def check(name, cond, extra=""):
        print("%-6s %s %s" % ("OK" if cond else "FAIL", name, extra))
        if not cond:
            sys.exit(1)

    # 1) 搜索（明文）
    r = sp.searchContent("凡人修仙传", False, "1")
    lst = r.get("list") or []
    check("搜索返回结果", len(lst) > 0, "%d 条" % len(lst))

    # 2) 详情（密文，验密钥池仍有效）
    vid = lst[0]["vod_id"] if lst else "7320"
    d = sp.detailContent([vid])
    vods = d.get("list") or []
    check("详情解密成功", bool(vods) and bool(vods[0].get("vod_name")),
          "%s / %s" % (vid, vods[0].get("vod_name") if vods else "空"))
    vod0 = vods[0] if vods else {}
    froms = (vod0.get("vod_play_from") or "").split("$$$")
    play_url = vod0.get("vod_play_url", "")
    urls_block = play_url.split("$$$")
    check("详情含分集", "$" in (urls_block[0] if urls_block else ""),
          (urls_block[0] if urls_block else "")[:50])
    check("多线路", len(froms) >= 2, "%d 条线路: %s" % (len(froms), "/".join(froms)))

    # 3) 详情缓存：第二次必须命中（不再请求网络）
    t0 = time.time()
    d2 = sp.detailContent([vid])
    cost = (time.time() - t0) * 1000
    check("详情缓存命中", bool(d2.get("list")) and cost < 200, "%.0fms" % cost)

    # 4) 每条线路都能取到链（核心：点哪个源就请求哪个源）
    got = {}
    for y, block in enumerate(urls_block):
        eps = [c for c in block.split("#") if "$" in c]
        if not eps:
            continue
        token = eps[0].split("$", 1)[1]
        p = sp.playerContent(froms[y] if y < len(froms) else "", token)
        u = p.get("url") or ""
        if u.startswith("http") and "66.m3u8" not in u:
            got[y] = u
    check("各线路可取链", len(got) >= 2,
          "%d/%d 条: %s" % (len(got), len(urls_block),
                            ",".join(str(k) for k in sorted(got))))

    # 5) 不同线路拿到的是不同直链（否则就是没真的切源）
    check("线路直链互不相同", len(set(got.values())) == len(got),
          "%d 条不同" % len(set(got.values())))

    # 6) 指定线路必须命中该线路（不能悄悄回退到别的线）
    if 0 in got and 1 in got:
        eps0 = [c for c in urls_block[0].split("#") if "$" in c]
        tk = eps0[0].split("$", 1)[1]
        p = sp.playerContent(froms[0], tk)
        check("指定线路生效", (p.get("url") or "") == got[0], "")

    print("\n全部通过")


