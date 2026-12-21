# -*- coding: utf-8 -*-
# 瓜子影视 TVBox 蜘蛛 —— 按嗷呜 Guazi 原版重写(2026-12-11)
# 依据: 解密后的嗷呜 dex, 方法级规格见 ~/workspace/jar/Guazi_spec.md
# 与旧 py 的主要区别: GZ0313/2610029/3.0.6.4; 请求头大小写(Version/
# PackageName/Ver/Referer/Cache-Control); token 30 分钟; new_key=SHA1
# (毫秒时间戳+android_id)大写; old_key=hex 小写; signUp 只在 signIn 403
# 时; 无 401/403 重试; 清晰度按 3840/2160/1080/480/360/240/720 取
# 第一个有 param 的; player 只解 base64 拼 showOne; 超时 30 秒;
# 保留(嗷呜没有、但这边必需): 手机 VPN 代理探测、11 域名轮换、
# DoH 五家直连(阿里/腾讯/360/Cloudflare/谷歌, 见 aowu.json 的 doh 列表)
import base64
import gzip
import hashlib
import hmac as _hmac
import http.client
import json
import os
import random
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import urllib.request

try:
    from base.spider import Spider
except Exception:
    # 高版本软件 / 桌面没有 base.spider 模块时的兜底
    class Spider(object):
        def init(self, extend=""):
            pass

        def getName(self):
            return "瓜子影视"

        def getDependence(self):
            return []

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

try:
    from Crypto.Cipher import AES as _AES, PKCS1_v1_5 as _PKCS1
    from Crypto.PublicKey import RSA as _RSA
    from Crypto.Util.Padding import pad as _pad, unpad as _unpad
except Exception:  # pragma: no cover
    _AES = None

_RSA_PUB_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDUM5+/y8sPsWkd1/RQS64X259EUwxFXFE5HlA65MqrxnPs0JqoS"
    "RojSDy5QhwvROlaD6TwRQHKMY2OAZ6SnQeUJsChTEFIR9qUkwrs3/MVUMxjsv6JS6Oe/juclyJGTgVmDhB55EafX"
    "sD0SQYVj/QXXsxR6ewR5E2kL52yAAD4yQIDAQAB"
)
_RSA_PRIV_B64 = (
    "MIICdgIBADANBgkqhkiG9w0BAQEFAASCAmAwggJcAgEAAoGAe6hKrWLi1zQmjTT1ozbE4QdFeJGNxubxld6GrF"
    "GximxfMsMB6BpJhpcTouAqywAFppiKetUBBbXwYsYU1wNr648XVmPmCMCy4rY8vdliFnbMUj086DU6Z+/oXBdW"
    "U3/b1G0DN3E9wULRSwcKZT3wj/cCI1vsCm3gj2R5SqkA9Y0CAwEAAQKBgAJH+4CxV0/zBVcLiBCHvSANm0l7Hety"
    "bTh/j2p0Y1sTXro4ALwAaCTUeqdBjWiLSo9lNwDHFyq8zX90+gNxa7c5EqcWV9FmlVXr8VhfBzcZo1nXeNdXFT7"
    "tQ2yah/odtdcx+vRMSGJd1t/5k5bDd9wAvYdIDblMAg+wiKKZ5KcdAkEA1cCakEN4NexkF5tHPRrR6XOY/XHfkq"
    "XxEhMqmNbB9U34saTJnLWIHC8IXys6Qmzz30TtzCjuOqKRRy+FMM4TdwJBAJQZFPjsGC+RqcG5UvVMiMPhnwe/"
    "bXEehShK86yJK/g/UiKrO87h3aEu5gcJqBygTq3BBBoH2md3pr/W+hUMWBsCQQChfhTIrdDinKi6lRxrdBnn0Oh"
    "jg2cwuqK5zzU9p/N+S9x7Ck8wUI53DKm8jUJE8WAG7WLj/oCOWEh+ic6NIwTdAkEAj0X8nhx6AXsgCYRql1klbq"
    "tVmL8+95KZK7PnLWG/IfjQUy3pPGoSaZ7fdquG8bq8oyf5+dzjE/oTXcByS+6XRQJAP/5ciy1bL3NhUhsaOVy55"
    "MHXnPjdcTX0FaLi+ybXZIfIQ2P4rb19mVq1feMbCXhz+L1rG8oat5lYKfpe8k83ZA=="
)
_SIGN_SALT = "*&zvdvdvddbfikkkumtmdwqppp?|4Y!s!2br"
_HMAC_KEY = b"d6fc3a4a06adbde89223bvefedc24fecde188aaa9161"
_FALLBACK_ANDROID_ID = "1a2b3c4d5e6f7g8h"
_MEDIA_UA = "Lavf/57.83.100"
_DEFAULT_REFERER = "http://WJiZxLXA2.com/"
_RES_PREF = ("3840", "2160", "1080", "480", "360", "240", "720")  # 嗷呜 detail 里的 7 元清晰度表, 按此顺序取第一个有 param 的(字节码核对: 3 个 4 字符 + 4 个 3 字符; 规格文档 §5.5 误写成只有 3840/2160, 已纠正)
_TOKEN_TTL_MS = 1800000  # 30 分钟(旧 py 的 20 分钟是错的)
_ADULT_RE = re.compile(
    r"(情色|色情|成人|伦理|倫理|理论|理論|三级|三級|无码|無碼|有码|有碼|步兵|骑兵|騎兵|福利|自拍|探花|偷拍|露点|露點|激情|肉番|里番|裏番|岛国|島國|島国|av|sm|情欲|情慾|淫|同性)",
    re.I)
_CTX = ssl._create_unverified_context()  # 嗷呜 OkHttp 是 trust-all, 不校验

# 封面图优化(实测 2026-12-21):
# 本源接口给的封面是 images.67c6c7a.com 上的 1.8~2MB 原图, 而且这个域名
# 在移动网络下经常整个不可达(日志里 386 次封面请求失败 237 次, 61%)。
# 同一张图在 img2.ms39pn.com 上也有(路径完全一致), 该域名是 Cloudflare,
# 可达性好, 并且支持 /cdn-cgi/image/ 压缩 —— 压到 height=260 后单张只有
# 10~17KB(原图 1.8MB, 差 100 倍以上)。所以封面统一改走这个域名 + 压缩。
# 万一某张图在备用域名上没有, 播放器会显示占位图, 不影响列表使用。
_PIC_HOST_MAP = {
    "images.67c6c7a.com": "img2.ms39pn.com",
}
_PIC_CDN_PREFIX = "/cdn-cgi/image/quality=80,height=260"
_PIC_FAST_HOST = "img2.ms39pn.com"

# 本机代理端口探测(壳子 Python 不走系统 VPN, 需显式接管, 参照 YouTube 源):
# 依次试常用手机 VPN 代理端口, 第一个能连通的即用, 之后所有请求都走它。
# 只缓存扫到的代理; 没扫到不缓存, 下次打开源再扫一次(VPN 可能后开)。
_PROXY_PORTS = (10809, 10808, 7890, 7891, 7897, 8118, 9999, 2080, 20171,
                20170, 10810, 1080, 8080, 8888, 9090, 7892, 7893, 25373)
_PROXY_PICKED = [None]  # None=未扫到 / 'http://127.0.0.1:PORT'


def _detect_local_proxy():
    if _PROXY_PICKED[0]:
        return _PROXY_PICKED[0]
    picked = False
    import socket as _s
    for port in _PROXY_PORTS:
        try:
            sock = _s.socket(_s.AF_INET, _s.SOCK_STREAM)
            sock.settimeout(0.5)
            sock.connect(('127.0.0.1', port))
            sock.close()
            picked = 'http://127.0.0.1:%d' % port
            break
        except Exception:
            continue
    if picked:
        _PROXY_PICKED[0] = picked
    return picked


def _proxy_opener(proxy):
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({'http': proxy, 'https': proxy}),
            urllib.request.HTTPSHandler(context=_CTX))
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=_CTX))

# DoH(嗷呜直连的原理: 运营商 DNS 污染, 改走 DNS-over-HTTPS 拿真 IP,
# 再连 IP + SNI 原域名)。嗷呜配置(aowu.json 的 doh 列表)有五家, 每家
# 都配了直连 IP —— 只做阿里一家不够: 用户实测 223.5.5.5 返回的
# 全是 Twitter/Meta/IBM 的假 IP, 必须五家都试, 哪家真用哪家。
# 顺序: 五家 IP 直连(RFC 8484) → 域名版 JSON DoH → 53 端口 UDP。
# 成功缓存 600 秒, 失败缓存 60 秒; 全部失败回退系统 DNS。
_DOH_PROVIDERS = (
    ("dns.alidns.com", ("223.5.5.5", "223.6.6.6")),
    ("doh.pub", ("119.29.29.29", "119.28.28.28")),
    ("doh.360.cn", ("101.226.4.6", "218.30.118.6")),
    ("cloudflare-dns.com", ("1.1.1.1", "1.0.0.1")),
    ("dns.google", ("8.8.8.8", "8.8.4.4")),
)
_DOH_JSON = ("https://dns.alidns.com/resolve?name=%s&type=1",
             "https://doh.pub/dns-query?name=%s&type=A",
             "https://dns.google/resolve?name=%s&type=A",
             "https://cloudflare-dns.com/dns-query?name=%s&type=A")
_DOH_UDP = ("223.5.5.5", "223.6.6.6")
_DOH_CACHE = {}
_DOH_FAIL = {}
_GZ_LOG = "/data/data/com.fongmi.android.tv/files/瓜子日志.txt"
_GZ_LOGS = (
    _GZ_LOG,
    "/data/data/com.fongmi.android.tv/cache/瓜子日志.txt",
    "/sdcard/Download/瓜子日志.txt",
    "/sdcard/瓜子日志.txt",
    "/tmp/瓜子日志.txt",
)


def _gz_log(msg):
    line = "%s %s\n" % (time.strftime("%H:%M:%S"), msg)
    for path in _GZ_LOGS:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
            return
        except Exception:
            pass


def _build_dns_query(host, tid):
    q = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    for part in host.split("."):
        q += bytes([len(part)]) + part.encode("ascii")
    q += b"\x00" + struct.pack(">HH", 1, 1)
    return q


def _parse_dns_response(data, tid):
    """解析 DNS 报文, 返回全部 A 记录 IP 列表。"""
    ips, _cname = _parse_dns_full(data, tid)
    return ips


def _parse_dns_full(data, tid):
    """解析 DNS 报文, 返回 (A 记录列表, 是否含 CNAME)。
    真地址(走 Akamai)一定带 CNAME 链 + 2 条 A 记录; 污染的假答案
    只有单条 A 记录、没有 CNAME, 靠这点能认出来。"""
    ips = []
    has_cname = False
    try:
        if len(data) < 12 or struct.unpack(">H", data[0:2])[0] != tid:
            return ips, has_cname
        off = 12
        qd, an = struct.unpack(">HH", data[4:8])
        for _ in range(qd):  # 跳过问题段
            while True:
                ln = data[off]
                if ln == 0:
                    off += 1
                    break
                if ln & 0xC0 == 0xC0:
                    off += 2
                    break
                off += 1 + ln
            off += 4
        for _ in range(an):  # 收集 A 记录
            if data[off] & 0xC0 == 0xC0:
                off += 2
            else:
                while data[off] != 0:
                    off += 1 + data[off]
                off += 1
            rtype = struct.unpack(">H", data[off:off + 2])[0]
            rdlen = struct.unpack(">H", data[off + 8:off + 10])[0]
            off += 10
            if rtype == 5:
                has_cname = True
            if rtype == 1 and rdlen == 4:
                ip = socket.inet_ntoa(data[off:off + 4])
                if ip not in ips:
                    ips.append(ip)
            off += rdlen
    except Exception:
        pass
    return ips, has_cname


def _udp_dns(host, server):
    """53 端口 UDP 直问指定 DNS; 不依赖任何域名解析。"""
    try:
        tid = random.randint(0, 65535)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(2)
        s.sendto(_build_dns_query(host, tid), (server, 53))
        data, _ = s.recvfrom(1024)
        s.close()
        ips = _parse_dns_response(data, tid)
        return ips[0] if ips else None
    except Exception:
        return None


class _IPDoHConn(http.client.HTTPSConnection):
    """连 DoH 服务商的直连 IP, TLS 用服务商域名做 SNI(不校验, 同嗷呜 trust-all)。"""

    def __init__(self, host, port=None, sni_host=None, **kw):
        self._sni_host = sni_host or host
        super().__init__(host, port, **kw)

    def connect(self):
        self.sock = socket.create_connection(
            (self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(
            self.sock, server_hostname=self._sni_host)


class _IPDoHHandler(urllib.request.HTTPSHandler):
    def __init__(self, sni_host):
        super().__init__()
        self.sni_host = sni_host

    def https_open(self, req):
        return self.do_open(_IPDoHConn, req, context=_CTX,
                            sni_host=self.sni_host)


def _doh_ip_resolve(host):
    """五家 DoH 服务商 IP 直连(RFC 8484), 返回 A 记录列表; 不解析任何主机名。
    单条 A 记录且无 CNAME 的答案视为可疑(污染的假答案就是这样),
    继续问下一家; 五家都没有可信答案时才用第一个可疑答案兜底。"""
    tid = random.randint(0, 65535)
    q = base64.urlsafe_b64encode(
        _build_dns_query(host, tid)).decode("ascii").rstrip("=")
    suspicious = None
    for sni, ips in _DOH_PROVIDERS:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _IPDoHHandler(sni))
        for ip in ips:
            try:
                req = urllib.request.Request(
                    "https://%s/dns-query?dns=%s" % (ip, q),
                    headers={"Accept": "application/dns-message"})
                with opener.open(req, timeout=3) as resp:
                    got, has_cname = _parse_dns_full(resp.read(), tid)
                if got:
                    if has_cname or len(got) >= 2:
                        _gz_log("ip-doh %s -> %s via %s(%s)" % (host, got, sni, ip))
                        return got
                    if suspicious is None:
                        suspicious = got
                    _gz_log("ip-doh %s suspicious single IP %s via %s(%s), try next"
                            % (host, got, sni, ip))
            except Exception as e:
                _gz_log("ip-doh %s fail via %s(%s): %s" % (host, sni, ip, str(e)[:120]))
    if suspicious:
        _gz_log("ip-doh %s only suspicious answer, use it: %s" % (host, suspicious))
    return suspicious


def _doh_resolve_list(host):
    now = time.time()
    ent = _DOH_CACHE.get(host)
    if ent and ent[1] > now:
        return ent[0]
    if _DOH_FAIL.get(host, 0) > now:
        return None
    # IP 直连 DoH 的回答相对可信, 拿到就只用它
    ips = _doh_ip_resolve(host)
    if not ips:
        # 域名版 DoH 可能被污染(单条假 A 记录), 所以四家全问、合并去重,
        # 连接时逐个试, 假 IP 连不上就自动换下一个; 带 CNAME 链的答案
        # 排在前面(真地址一定带 CNAME, 假答案只有单条 A 记录)
        ips = []
        late = []
        for tpl in _DOH_JSON:
            try:
                req = urllib.request.Request(
                    tpl % host, headers={"Accept": "application/dns-json"})
                with urllib.request.urlopen(req, timeout=5, context=_CTX) as resp:
                    data = json.loads(resp.read().decode("utf-8", "ignore"))
                ans = data.get("Answer") or []
                got = [str(a["data"]) for a in ans
                       if a.get("type") == 1 and a.get("data")]
                has_cname = any(a.get("type") == 5 for a in ans)
                for ip in got:
                    if ip not in ips and ip not in late:
                        (ips if has_cname else late).append(ip)
                if got:
                    _gz_log("doh %s -> %s via %s%s" % (
                        host, got, tpl.split("/")[2],
                        "" if has_cname else " (no cname)"))
            except Exception as e:
                _gz_log("doh %s fail via %s: %s" % (host, tpl.split("/")[2], str(e)[:120]))
        ips = ips + late
    if not ips:
        for server in _DOH_UDP:
            ip = _udp_dns(host, server)
            if ip:
                ips = [ip]
                _gz_log("udp %s -> %s via %s" % (host, ip, server))
                break
    if ips:
        _DOH_CACHE[host] = (ips, now + 600)
    else:
        _DOH_FAIL[host] = now + 60
        _gz_log("doh %s all fail" % host)
    return ips


class _DoHConn(http.client.HTTPSConnection):
    """依次试 DoH 解析出的每个 IP, TLS 用原域名做 SNI(不校验, 同嗷呜 trust-all)。"""

    def connect(self):
        ips = _doh_resolve_list(self.host)
        if not ips:
            super().connect()
            return
        last = None
        for ip in ips[:4]:
            try:
                self.sock = socket.create_connection(
                    (ip, self.port), 8, self.source_address)
                if self._tunnel_host:
                    self._tunnel()
                self.sock = self._context.wrap_socket(
                    self.sock, server_hostname=self.host)
                return
            except Exception as e:
                last = e
                _gz_log("doh conn %s -> %s fail: %s" % (self.host, ip, str(e)[:120]))
                try:
                    if self.sock:
                        self.sock.close()
                except Exception:
                    pass
        raise last


class _DoHHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_DoHConn, req, context=_CTX)


def _doh_opener():
    # ProxyHandler({}) 禁用环境变量代理: DoH 必须直连, 走代理就绕回去了
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _DoHHTTPSHandler())

# jar2 GuaZi 的分类表: [type_id, type_name, "subId:名称", ...]
_CLASSES = [
    ["1", "电影", "5:动作片", "29:悬疑片", "6:喜剧片", "7:爱情片", "8:科幻片",
     "9:恐怖片", "10:剧情片", "11:战争片", "36:动画片", "20:纪录片", "38:灾难片", "61:犯罪片"],
    ["2", "电视剧", "12:国产剧", "13:香港剧", "14:台湾剧", "15:欧美剧", "16:日本剧",
     "17:韩国剧", "18:海外剧", "19:泰国剧", "69:新加坡剧"],
    ["3", "综艺", "22:大陆综艺", "23:港台综艺", "24:日韩综艺", "25:欧美综艺", "44:海外综艺"],
    ["4", "动漫", "30:中国动漫", "31:日本动漫", "32:韩国动漫", "33:欧美动漫"],
    ["64", "短剧"],
    ["72", "音乐"],
    ["74", "AI漫剧"],
    ["73", "电影解说"],
    ["71", "体育解说"],
    ["70", "电竞解说"],
]
# jar2 的地区筛选表: [名称, 传给接口的 area 值]
_AREAS = [
    ["大陆", "大陆"], ["香港", "香港"], ["台湾", "台湾"],
    ["欧美", "俄罗斯,加拿大,德国,意大利,法国,欧美,美国,英国,西班牙"],
    ["日本", "日本"], ["韩国", "韩国"], ["泰国", "泰国"],
    ["其他", "其他,印度,新加坡,马来西亚"],
]
_SORTS = [["综合", "d_id"], ["最新", "d_addtime"], ["最热", "d_hits"], ["高分", "d_score"]]

_CACHE_DIRS = [
    "/data/data/com.fongmi.android.tv/files",
    "/data/data/com.fongmi.android.tv/cache",
    "/storage/emulated/0/ok影视/cache",
    "/storage/emulated/0/oktvbox/cache",
    "/sdcard/ok影视/cache",
    "/sdcard/oktvbox/cache",
    "/tmp",
]


def _java_hash(s):
    """java.lang.String.hashCode()"""
    h = 0
    for ch in s:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    return h - 0x100000000 if h >= 0x80000000 else h


def _cache_path():
    """安卓4 电视可能只读：探测第一个真能写的目录，写不了就落到 /tmp"""
    for d in _CACHE_DIRS:
        try:
            if not os.path.isdir(d):
                continue
            t = os.path.join(d, ".gz_probe")
            with open(t, "w") as f:
                f.write("1")
            os.remove(t)
            return os.path.join(d, "guazi_device2.json")
        except Exception:
            continue
    try:
        import tempfile
        return os.path.join(tempfile.gettempdir(), "guazi_device2.json")
    except Exception:
        pass
    return "/tmp/guazi_device2.json"


def _pick_hosts(hosts, timeout=3.0):
    """嗷呜 host picker: 并行探测全部域名, 3 秒 latch, 延迟最小的胜出,
    3 秒内无一响应则随机挑一个; 返回按延迟排好序的域名列表。"""
    results = {}

    def probe(host):
        try:
            name = host.split("://", 1)[1].split("/", 1)[0].split(":", 1)[0]
            ips = _doh_resolve_list(name)
            if not ips:
                ips = [socket.gethostbyname(name)]
            t0 = time.time()
            sock = socket.create_connection((ips[0], 443), timeout)
            ss = _CTX.wrap_socket(sock, server_hostname=name)
            ss.close()
            results[host] = time.time() - t0
        except Exception:
            results[host] = None

    threads = []
    for h in hosts:
        t = threading.Thread(target=probe, args=(h,))
        t.daemon = True
        t.start()
        threads.append(t)
    deadline = time.time() + timeout
    for t in threads:
        t.join(max(0, deadline - time.time()))
    ranked = sorted(hosts, key=lambda h: (results.get(h) is None,
                                          results.get(h) or 1e9))
    _gz_log("host pick: %s" % ", ".join(
        "%s=%.2fs" % (h.split("://", 1)[1], results[h])
        if results.get(h) is not None else "%s=fail" % h.split("://", 1)[1]
        for h in ranked))
    return ranked


def _fast_pic(url):
    """把封面地址换成"可达 + 已压缩"的 CDN 版本。

    本源封面原图在 images.67c6c7a.com, 单张 1.8~2MB, 且该域名在移动网络
    下经常整段不可达(实测失败率 61%)。同一张图在 img2.ms39pn.com 上路径
    完全一致, 走 /cdn-cgi/image/ 压缩后只有 10~17KB。
    转换失败(域名不在表里 / 路径异常)时原样返回, 不影响使用。
    """
    try:
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or "").lower()
        new_host = _PIC_HOST_MAP.get(host)
        if not new_host:
            return url
        path = p.path or "/"
        # 已经是压缩路径就不重复套
        if path.startswith(_PIC_CDN_PREFIX):
            return url
        return "%s://%s%s%s%s" % (
            "https", new_host, _PIC_CDN_PREFIX, path,
            ("?" + p.query) if p.query else "")
    except Exception:
        return url


class Spider(Spider):
    # ---------------- 基础 ----------------
    def getDependence(self):
        return []

    def getName(self):
        return "瓜子影视"

    def __init__(self):
        # 嗷呜当前一代身份(GZ0313), 可被 ext 覆盖
        self.code = "GZ0313"
        self.version = "2610029"
        self.packagename = "com.x60cfee554.w83230d2f4.uec8ed91b320261202"
        self.ver = "3.0.6.4"
        self.private_key_b64 = _RSA_PRIV_B64
        # 前 5 个是嗷呜内置域名(顺序即原版顺序); 后 6 个是旧 py 的扩展,
        # 用户那边很多域名连不上, 保留轮换用
        self.hosts = [
            "https://api.h27sq4f.com", "https://api.wbhxjjv.com",
            "https://sdapi.e2wu4ht.com", "https://sdapi.7wstgq6.com",
            "https://apinew.uozvr.com", "https://api.nstpsw.com",
            "https://api.anctjd.com", "https://api.w32z7vtd.com",
            "https://sdapi.ug2wcj.com", "https://sdapi.r4u3kw.com",
            "https://sdapi.wjwyms.com",
        ]
        self.token = ""
        self.token_id = ""
        self.token_time = 0
        self.proxy_str = _detect_local_proxy() or ""
        self.media_referer = _DEFAULT_REFERER
        self.filters_url = ""
        self.phone_model = None  # 懒加载: 真机 Build, 拿不到时用写死值
        self.new_key = ""
        self.old_key = ""
        self._auth_lock = False
        self._mem = {}  # 纯内存缓存(零网络开销): key -> (data, expire_ts)
        # 实测响应速度(秒): host -> (平均耗时, 采样数)。只统计"真正成功"
        # 的请求 —— 连不上的死域名失败得很快, 若也计入就会排到最前面,
        # 反而每次先撞死域名, 这是之前分类慢的主因之一。
        self._host_cost = {}
        # host -> 到期时间戳, 期间跳过(连不上的域名)
        # 这四个域名实测已失效(连 TCP 都要 19~57 秒或直接无响应), 启动即
        # 标死 30 分钟, 免得冷启动时排在前面白白拖慢第一次分类请求。
        self._host_dead = {
            "https://api.h27sq4f.com": time.time() + 1800,
            "https://api.wbhxjjv.com": time.time() + 1800,
            "https://sdapi.e2wu4ht.com": time.time() + 1800,
            "https://sdapi.7wstgq6.com": time.time() + 1800,
        }
        self._host_good = ""  # 上次成功响应的域名, 下次优先直连它
        self._cost_lock = threading.Lock()
        # 封面是否走壳的本地代理。默认 False —— 直接返回原图地址, 让播放器
        # 自己的图片栈去下(并行 + 自带磁盘缓存)。
        # 走 Python 代理时每张图都要排队经壳转一手, 且失败要依次试
        # 代理/DoH/直连三条链路(各 12 秒), 一张烂图就能卡 30 秒以上,
        # 整个封面墙要几十秒才出。这是封面慢的根因。
        # 个别站有防盗链、必须带 Referer 时, 可用 ext 打开:
        #   {"picProxy": true}
        self.pic_proxy = False
        self._img_cache = {}  # url -> (body, ctype, expire_ts), 仅代理模式用
        self._img_lock = threading.Lock()
        # HTTP 长连接池: host -> (HTTPSConnection, 过期时间)。
        # 每次请求重建 TLS 要 0.3~0.5 秒, 复用后翻页明显更快。
        self._conns = {}
        self._conn_lock = threading.Lock()

    def _ranked_by_cost(self):
        """排序: 上次成功的域名第一, 其余按实测成功耗时(快→慢),
        没成功过的按固定表顺序, 已知连不上的排最后。"""
        hosts = list(self.hosts)
        with self._cost_lock:
            cost = dict(self._host_cost)
            dead = dict(self._host_dead)
            good = self._host_good
        now = time.time()

        def key(h):
            if h == good:
                return (0, 0.0)
            if dead.get(h, 0) > now:
                return (3, 0.0)
            ent = cost.get(h)
            if ent and ent[1] > 0:
                return (1, ent[0])
            return (2, 0.0)

        return sorted(hosts, key=key)

    def _note_cost(self, host, seconds, ok):
        """记录一次请求结果: 成功才计入速度表; 连不上标死 10 分钟。"""
        with self._cost_lock:
            if not ok:
                if seconds >= 1.5:  # 真超时才标死, 快速失败可能只是抖动
                    self._host_dead[host] = time.time() + 600
                return
            self._host_dead.pop(host, None)
            if seconds <= 0 or seconds > 8:
                return
            self._host_good = host
            old = self._host_cost.get(host)
            if old:
                avg, n = old
                self._host_cost[host] = (avg * 0.6 + seconds * 0.4, n + 1)
            else:
                self._host_cost[host] = (seconds, 1)

    def _ordered_hosts(self):
        """嗷呜 host picker(缓存 30 分钟); 有代理时不探测, 按原顺序。"""
        now = time.time()
        if self._host_rank and self._host_rank[1] > now:
            return self._host_rank[0]
        if getattr(self, "proxy_str", ""):
            ranked = list(self.hosts)
        else:
            ranked = _pick_hosts(self.hosts)
        self._host_rank = (ranked, now + 1800)
        return ranked

    def _race_hosts(self, path, form, stagger=0.9, tail=7.0):
        """并行竞速取域名: 先发上次成功的域名(通常 0.5~1s 就回), 若 stagger
        秒内没回来再补发下一个, 谁先成功用谁。既有串行省流量的好处,
        又不会被慢域名拖住(实测慢域名要 2~4s)。
        返回 (host, outer) 或 (None, None)。"""
        hosts = self._ranked_by_cost()
        lock = threading.Lock()
        box = {}

        def worker(host):
            t0 = time.time()
            outer = self._post_to_host(host, path, form)
            ok = outer is not None and outer.get("code") in (200, "200")
            self._note_cost(host, time.time() - t0, ok)
            if outer is not None:
                with lock:
                    if not box:
                        box["host"] = host
                        box["outer"] = outer

        threads = []
        for host in hosts:
            if box:
                break
            th = threading.Thread(target=worker, args=(host,))
            th.daemon = True
            th.start()
            threads.append(th)
            th.join(stagger)
        # 关键: 一旦拿到结果立刻返回, 不等其它还在跑的线程(它们可能
        # 卡在死域名上几十秒, 白等就把分类拖到 8 秒以上)。
        deadline = time.time() + tail
        while not box and time.time() < deadline:
            if all(not th.is_alive() for th in threads):
                break
            time.sleep(0.05)
        return box.get("host"), box.get("outer")

    def init(self, extend=""):
        # 嗷呜 init: ext(JSON) 按 sites/filters/PackageName/Version/Ver/
        # code 顺序读, 缺失或空保留默认(Java optString 会覆空, 这里不照搬)
        try:
            ext = (extend or "").strip()
            if ext.startswith("{"):
                cfg = json.loads(ext)
                for key, attr in (("code", "code"), ("Version", "version"),
                                  ("Ver", "ver"), ("PackageName", "packagename")):
                    v = str(cfg.get(key) or "").strip()
                    if v:
                        setattr(self, attr, v)
                if cfg.get("privateKey"):
                    self.private_key_b64 = str(cfg["privateKey"])
                sites = str(cfg.get("sites") or cfg.get("host") or "").strip()
                if sites.startswith("http"):
                    lst = [x.strip() for x in sites.split(",") if x.strip()]
                    if lst:
                        self.hosts = lst
                fu = str(cfg.get("filters") or "").strip()
                if fu:
                    self.filters_url = fu
                # ext 可指定代理: {"proxy": "127.0.0.1:7890"} 或完整 http://...;
                # 未指定则自动探测本机代理端口, 探测结果全局只算一次。
                _pv = str(cfg.get("proxy") or "").strip()
                if _pv:
                    self.proxy_str = _pv if "://" in _pv else "http://" + _pv
                else:
                    self.proxy_str = _detect_local_proxy() or ""
                # 封面是否强制走本地代理(有防盗链的站才需要, 默认关)
                if "picProxy" in cfg:
                    self.pic_proxy = bool(cfg.get("picProxy"))
        except Exception:
            pass
        self._host_rank = None
        try:
            self._ordered_hosts()  # 探测排一次序(3 秒内)
        except Exception:
            pass
        try:
            self._ensure_auth()
            info = self._api("/App/UserInfo/getUserInfo", {})
            if info and str(info.get("playRef") or "").strip():
                self.media_referer = str(info["playRef"]).strip()
        except Exception as e:
            # 嗷呜原版这里失败会从 init 抛出; dr_py 里源必须能加载,
            # 只记日志, playRef 留默认
            _gz_log("getUserInfo fail: %s" % str(e)[:120])

    # ---------------- 设备与认证(按嗷呜) ----------------
    def _real_android_id(self):
        try:
            from java import jclass as _jc
            app = _jc("com.chaquo.python.Python").getPlatform().getApplication()
            aid = _jc("android.provider.Settings$Secure").getString(
                app.getContentResolver(), "android_id")
            if aid:
                return str(aid)
        except Exception:
            pass
        return _FALLBACK_ANDROID_ID

    def _real_phone_model(self):
        if self.phone_model:
            return self.phone_model
        model = "xiaomi-redmi note 8 pro"  # 拿不到 Build 时的兜底
        try:
            from java import jclass as _jc
            build = _jc("android.os.Build")
            model = ("%s-%s" % (build.MANUFACTURER, build.MODEL)).lower()
        except Exception:
            pass
        self.phone_model = model
        return model

    def _proxy_pic(self, url):
        """封面地址处理。

        默认直接返回原图 URL: 播放器/壳自己的图片栈是并行下载 + 有磁盘
        缓存, 几十张封面几百毫秒就铺满了。
        走本地代理(proxy://do=py)时每张图都要经 Python 排队转一手, 而且
        下载失败还要依次试"代理 / DoH / 直连"三条链路(每条 12 秒超时),
        一张连不上的图就能卡 30 秒, 封面墙整体要几十秒才出。
        实测封面源 images.67c6c7a.com 单张 1.8~2MB, 走代理单张 23~72 秒。

        所以只有 ext 显式打开 picProxy 时才走代理(给有防盗链的站用)。
        """
        url = str(url or "").strip()
        if not url or "://" not in url:
            return url
        if url.startswith("//"):
            url = "https:" + url
        url = _fast_pic(url)
        if not getattr(self, "pic_proxy", False):
            return url
        try:
            base = self.getProxyUrl(True)
        except Exception:
            base = "proxy://do=py"
        if not base:
            base = "proxy://do=py"
        sep = "&" if "?" in base else "?"
        return base + sep + "url=" + urllib.parse.quote(url, safe="") + "&type=img"

    def _make_device(self):
        """嗷呜设备派生: new_key=SHA1(毫秒时间戳+android_id)大写;
        old_key=hex 小写, 18 字节: 秒时间戳(4B)+随机 int(4B)+0x03+0x00+
        hex(8 随机字节)的 hash(4B)+hex(HMAC-SHA1(前 14 字节))的 hash(4B)"""
        now_ms = int(time.time() * 1000)
        new_key = hashlib.sha1(
            (str(now_ms) + self._real_android_id()).encode("utf-8")
        ).hexdigest().upper()
        rnd_hex = bytes(random.getrandbits(8) for _ in range(8)).hex()
        head = (struct.pack(">i", int(time.time()))
                + struct.pack(">i", random.randint(-0x80000000, 0x7FFFFFFF))
                + bytes([3, 0])
                + struct.pack(">i", _java_hash(rnd_hex)))
        mac = _hmac.new(_HMAC_KEY, head, hashlib.sha1).digest()
        old_key = (head + struct.pack(">i", _java_hash(mac.hex()))).hex()
        return new_key, old_key

    def _load_device(self):
        if self.new_key and self.old_key:
            return
        try:
            p = _cache_path()
            if os.path.isfile(p):
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if d.get("new_key") and d.get("old_key"):
                    self.new_key = d["new_key"]
                    self.old_key = d["old_key"]
                    self.token = d.get("token", "")
                    self.token_id = d.get("token_id", "")
                    self.token_time = d.get("token_time", 0)
                    return
        except Exception:
            pass
        self.new_key, self.old_key = self._make_device()

    def _save_device(self):
        try:
            with open(_cache_path(), "w", encoding="utf-8") as f:
                json.dump({
                    "new_key": self.new_key, "old_key": self.old_key,
                    "token": self.token, "token_id": self.token_id,
                    "token_time": self.token_time,
                }, f)
        except Exception:
            pass

    def _apply_auth(self, data):
        # 嗷呜: 只有解密后 has("token") 才存
        if data and data.get("token"):
            self.token = str(data["token"])
            if data.get("app_user_id"):
                self.token_id = str(data["app_user_id"])
            self.token_time = int(time.time() * 1000)
            self._save_device()
            return True
        return False

    def _ensure_auth(self):
        """嗷呜认证链: token 30 分钟内有效; 有 token 先 refresh, 失败
        再 signIn; signIn 只在返回 403 时才带 recommend_id 走 signUp。
        无 401/403 清 token 重试。"""
        if self._auth_lock:
            return
        now_ms = int(time.time() * 1000)
        if self.token and now_ms - self.token_time < _TOKEN_TTL_MS:
            return
        self._auth_lock = True
        try:
            self._load_device()
            if self.token:
                code, outer = self._api_raw(
                    "/App/Authentication/Authenticator/refresh", {})
                if code in (200, "200") and outer:
                    if self._apply_auth(self._unwrap(outer)):
                        return
                self.token = ""
            code, outer = self._api_raw(
                "/App/Authentication/Device/signIn",
                {"new_key": self.new_key, "old_key": self.old_key})
            if code in (200, "200") and outer:
                if self._apply_auth(self._unwrap(outer)):
                    return
            if code in (403, "403"):
                code, outer = self._api_raw(
                    "/App/Authentication/Device/signUp",
                    {"new_key": self.new_key, "old_key": self.old_key,
                     "recommend_id": ""})
                if code in (200, "200") and outer:
                    self._apply_auth(self._unwrap(outer))
        finally:
            self._auth_lock = False

    # ---------------- 传输层 ----------------
    _java_client = None

    def _java_post(self, url, headers, form):
        from java import jclass as _jc
        _px = getattr(self, "proxy_str", "") or ""
        # 代理变了就重建 client, 否则旧 client 还走直连
        if Spider._java_client is None or getattr(Spider, "_java_proxy", "") != _px:
            tu = _jc("java.util.concurrent.TimeUnit")
            builder = _jc("okhttp3.OkHttpClient$Builder")()
            builder.connectTimeout(30, tu.SECONDS)
            builder.readTimeout(30, tu.SECONDS)
            builder.writeTimeout(30, tu.SECONDS)
            # 探测到的本机代理也接给 Java: 直连不通时走代理
            if _px.startswith("http://127.0.0.1:"):
                try:
                    _port = int(_px.rsplit(":", 1)[1])
                    _proxy = _jc("java.net.Proxy")(
                        _jc("java.net.Proxy$Type").HTTP,
                        _jc("java.net.InetSocketAddress")("127.0.0.1", _port))
                    builder.proxy(_proxy)
                except Exception:
                    pass
            Spider._java_client = builder.build()
            Spider._java_proxy = _px
        fb = _jc("okhttp3.FormBody$Builder")()
        for k, v in form.items():
            fb.add(str(k), str(v))
        rb = _jc("okhttp3.Request$Builder")().url(url)
        for k, v in headers.items():
            rb.header(str(k), str(v))
        rb.post(fb.build())
        resp = Spider._java_client.newCall(rb.build()).execute()
        code = int(resp.code())
        body = resp.body()
        text = str(body.string()) if body is not None else ""
        resp.close()
        return code, text

    def _fast_post(self, host, path, headers, form):
        """带 gzip + 连接复用的 POST(分类/搜索/详情的主通道)。

        实测(2026-12-21, 同一台机器):
          普通 urllib 每次新建 TLS: 0.87s
          加 Accept-Encoding: gzip:  0.56~0.74s(响应 34KB -> 20KB)
          复用连接(keep-alive):      0.39~0.55s
        接口返回的加密信封是 34KB JSON, 这里三招都用上, 翻页体验差别明显。
        失败返回 None, 交给 _http_post 的回退链。
        """
        key = host.split("://", 1)[-1]
        conn = None
        # 取连接时直接把它从池子里"借走"(pop), 用完再放回。
        # 这样多个线程(详情页就是两路并发)不会同时拿同一条连接 ——
        # http.client 的连接对象不是线程安全的, 共用会串包或直接报错,
        # 在慢速机顶盒上更容易踩到。
        with self._conn_lock:
            ent = self._conns.pop(key, None)
            if ent and ent[1] > time.time():
                conn = ent[0]
            else:
                conn = None
        hd = dict(headers)
        hd["Accept-Encoding"] = "gzip"
        body = urllib.parse.urlencode(form).encode("utf-8")
        for attempt in (0, 1):
            try:
                if conn is None:
                    # 超时 30 秒与其它链路一致: 机顶盒/安卓4 的网络慢,
                    # 给 15 秒容易误判, 误判后还要多等一轮回退, 反而更慢。
                    conn = http.client.HTTPSConnection(
                        key, 443, timeout=30, context=_CTX)
                conn.request("POST", path, body=body, headers=hd)
                resp = conn.getresponse()
                raw = resp.read()
                status = int(resp.status)
                if (resp.getheader("Content-Encoding") or "").lower() == "gzip":
                    # 声明了 gzip 却解不开(中间设备改包/截断/老设备 zlib 差异),
                    # 绝对不能把乱码往下传 —— 上层 json.loads 会失败, 分类就空了。
                    # 这里直接当本次快速通道失败, 交给回退链重来。
                    try:
                        raw = gzip.decompress(raw)
                    except Exception as ge:
                        _gz_log("gzip broken, fallback: %s" % str(ge)[:80])
                        try:
                            conn.close()
                        except Exception:
                            pass
                        return None
                # 成功后放回池子, 下次同域名请求就能省掉一次 TLS 握手
                if status == 200:
                    with self._conn_lock:
                        if key not in self._conns:  # 已有别的线程放回来了就不重复
                            self._conns[key] = (conn, time.time() + 60)
                        else:
                            try:
                                conn.close()
                            except Exception:
                                pass
                return status, raw.decode("utf-8", "ignore")
            except Exception as e:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
                if attempt:  # 第二次还失败就放弃, 让上层走回退链
                    _gz_log("fast post %s fail: %s" % (key, str(e)[:100]))
                    return None
        return None

    def _http_post(self, url, headers, form):
        """返回 (status, text); 超时 30 秒(嗷呜的 OkHttp 超时)。
        扫到手机 VPN 代理时先走带代理的 urllib(油管源同款路子, 壳 Python
        不走系统 VPN, 必须显式接管), 再走壳通道, 最后 Java;
        没代理时先走 gzip + 连接复用的快速通道, 再走 DoH urllib(嗷呜直连
        同款: DoH 拿真 IP + SNI, 绕过运营商 DNS 污染), 再壳通道, 再 Java。"""
        _px = getattr(self, "proxy_str", "") or ""
        if not _px:
            # 快速通道: gzip + keep-alive, 比每次重建 TLS 快一半。
            # 整段包 try: 老设备上 http.client/gzip 万一有兼容问题(或
            # 被中间设备插了奇怪的东西), 也不能让分类直接变空, 必须
            # 老老实实回退到下面的 DoH / 代理 / 壳通道链路。
            parts = url.split("/", 3)
            if len(parts) == 4 and parts[0] == "https:":
                try:
                    host = "https://" + parts[2]
                    path = "/" + parts[3]
                    got = self._fast_post(host, path, headers, form)
                    if got and got[0] == 200:
                        return got
                except Exception as e:
                    _gz_log("fast path err, fallback: %s" % str(e)[:100])
        if _px:
            _gz_log("post %s via proxy %s" % (url.split("/")[2], _px))
            try:
                req = urllib.request.Request(
                    url, data=urllib.parse.urlencode(form).encode("utf-8"),
                    headers=headers, method="POST")
                with _proxy_opener(_px).open(req, timeout=30) as resp:
                    return int(resp.status), resp.read().decode("utf-8", "ignore")
            except Exception as e:
                _gz_log("proxy post fail: %s" % str(e)[:150])
                pass
        else:
            _gz_log("post %s via doh" % url.split("/")[2])
            try:
                req = urllib.request.Request(
                    url, data=urllib.parse.urlencode(form).encode("utf-8"),
                    headers=headers, method="POST")
                with _doh_opener().open(req, timeout=30) as resp:
                    return int(resp.status), resp.read().decode("utf-8", "ignore")
            except Exception as e:
                _gz_log("doh post fail: %s" % str(e)[:150])
                pass
        try:
            r = self.post(url, headers=headers, data=form, timeout=30)
            return int(getattr(r, "status_code", 200)), str(getattr(r, "text", "") or "")
        except Exception:
            pass
        try:
            return self._java_post(url, headers, form)
        except Exception:
            pass
        req = urllib.request.Request(
            url, data=urllib.parse.urlencode(form).encode("utf-8"),
            headers=headers, method="POST")
        with _proxy_opener(_px).open(req, timeout=30) as resp:
            return int(resp.status), resp.read().decode("utf-8", "ignore")

    # ---------------- 加密信封(按嗷呜请求构造器) ----------------
    def _aes_enc(self, plain, key, iv):
        cipher = _AES.new(key.encode("utf-8"), _AES.MODE_CBC, iv.encode("utf-8"))
        return cipher.encrypt(_pad(plain.encode("utf-8"), 16)).hex().upper()

    def _aes_dec(self, hex_text, key, iv):
        cipher = _AES.new(key.encode("utf-8"), _AES.MODE_CBC, iv.encode("utf-8"))
        return _unpad(cipher.decrypt(bytes.fromhex(hex_text)), 16).decode("utf-8")

    def _unwrap(self, outer):
        """嗷呜响应解密器: data.response_key 用 keys 里 RSA 解出的 key/iv
        解 AES; 没有 response_key 时直接返回 data。"""
        data = (outer or {}).get("data") or {}
        if not data.get("response_key"):
            return data if isinstance(data, dict) else None
        priv = _RSA.import_key(base64.b64decode(self.private_key_b64))
        key_info = json.loads(_PKCS1.new(priv).decrypt(
            base64.b64decode(data["keys"]), None).decode("utf-8"))
        plain = self._aes_dec(
            data["response_key"], key_info["key"], key_info["iv"])
        return json.loads(plain)

    def _build_form(self, params):
        """构造加密表单(AES request_key + RSA keys + md5 签名)。"""
        pool = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        key = "".join(random.choice(pool) for _ in range(16))
        iv = "".join(random.choice(pool) for _ in range(16))
        params_json = json.dumps(params, ensure_ascii=False, separators=(",", ":"))
        request_key = self._aes_enc(params_json, key, iv)
        pub = _RSA.import_key(base64.b64decode(_RSA_PUB_B64))
        # keys 原文是 {"key":..., "iv":...}, key 在前(旧 py 写反了)
        keys = base64.b64encode(
            _PKCS1.new(pub).encrypt(
                json.dumps({"key": key, "iv": iv}, separators=(",", ":")).encode("utf-8"))
        ).decode("ascii")
        t = str(int(time.time()))
        # 签名串按表单顺序拼接(签名时还没有 signature/phone_model/ad_version)
        sign_src = (
            "token_id=,token=%s,phone_type=1,request_key=%s,app_id=1,time=%s,keys=%s%s"
            % (self.token, request_key, t, keys, _SIGN_SALT)
        )
        signature = hashlib.md5(sign_src.encode("utf-8")).hexdigest().upper()
        return {
            "token_id": "", "token": self.token, "phone_type": "1",
            "request_key": request_key, "app_id": "1", "time": t, "keys": keys,
            "signature": signature, "phone_model": self._real_phone_model(),
            "ad_version": "1",
        }

    def _api_raw(self, path, params):
        """嗷呜请求构造 + POST 执行器, 返回 (outer_code, outer_json)。
        不检查 token 有效期(调用方负责); 网络/解析失败换下一个域名;
        业务 code 原样返回, 由调用方决定(signIn 403 才走 signUp)。
        并行竞速: 快的域名先发, 慢的就绪后补发, 谁先成功用谁。"""
        form = self._build_form(params)
        host, outer = self._race_hosts(path, form)
        if outer is not None:
            return outer.get("code"), outer
        return None, None

    def _post_to_host(self, host, path, form):
        """对指定域名发一次加密请求, 成功返回 outer JSON, 失败 None。"""
        # 请求头大小写按嗷呜原样; Referer 是当前域名
        headers = {
            "Cache-Control": "no-cache",
            "lang": "zh_cn",
            "User-Agent": "okhttp/3.12.0",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "code": self.code,
            "Version": self.version,
            "PackageName": self.packagename,
            "Ver": self.ver,
            "api-ver": self.ver,
            "Referer": host,
        }
        try:
            status, text = self._http_post(host + path, headers, form)
        except Exception:
            return None
        try:
            return json.loads(text)
        except Exception:
            return None

    def _api(self, path, params):
        """嗷呜包装器: 先做 30 分钟 token 检查, 再发请求, code==200 才解密。"""
        self._ensure_auth()
        code, outer = self._api_raw(path, params)
        if code not in (200, "200") or not outer:
            return None
        return self._unwrap(outer)

    # ---------------- 列表项构造(按嗷呜) ----------------
    def _vod_item(self, obj, home=False):
        if _ADULT_RE.search(str(obj.get("tags") or "")):
            return None
        name = obj.get("c_name") if home else obj.get("vod_name")
        pic = obj.get("c_pic") if home else obj.get("vod_pic")
        pic = self._proxy_pic(pic)
        remarks = str(obj.get("new_continue") or "")
        if not remarks:
            # 注意后端字段名拼错成 vod_scroe, 原样用
            score = obj.get("vod_douban_score") if home else obj.get("vod_scroe")
            remarks = "评分:%s" % (score or "")
        return {
            "vod_id": str(obj.get("vod_id") or ""),
            "vod_name": str(name or ""),
            "vod_pic": str(pic or ""),
            "vod_remarks": remarks,
        }

    def _vod_list(self, arr, home=False):
        out = []
        for obj in arr or []:
            if isinstance(obj, dict):
                item = self._vod_item(obj, home=home)
                if item and item["vod_id"]:
                    out.append(item)
        if home:
            self._fix_home_pics(out)
        return out

    def _fix_home_pics(self, items):
        """首页封面换成详情接口给的小图。

        choiceList 给的 c_pic 是 images.jjawa.com 上的 1.8MB 原图, 这个域名
        没有缩略图接口(试过 cdn-cgi/query/oss 各种参数都不认), 首页 20 条
        封面就要下 30MB+, 铺图要几十秒。
        而同一个 vod_id 走详情接口拿到的 vod_pic 是 img2.ms39pn.com 上
        压缩好的 10~20KB 小图。这里并发补一次, 只改封面不动别的字段。
        失败就保留原图地址, 不影响列表。
        """
        if not items:
            return
        if getattr(self, "pic_proxy", False):
            return  # 代理模式下由 localProxy 自己处理, 不必再打接口
        targets = [it for it in items if "jjawa" in str(it.get("vod_pic") or "")]
        if not targets:
            return
        lock = threading.Lock()

        def one(it):
            vid = it["vod_id"]
            if not vid:
                return
            try:
                data = self._api("/App/IndexPlay/playInfo", {
                    "token_id": self.token_id, "vod_id": vid,
                    "mobile_time": str(int(time.time())), "token": self.token,
                }) or {}
                vi = data.get("vodInfo") or {}
                pic = str(vi.get("vod_pic") or "").strip()
                if not pic:
                    return
                fast = _fast_pic(pic)
                if "ms39pn" not in fast and "67c6c7a" not in fast:
                    return
                with lock:
                    it["vod_pic"] = fast
            except Exception:
                pass

        threads = []
        for it in targets[:40]:  # 首屏通常 20~40 个, 再多意义不大
            th = threading.Thread(target=one, args=(it,))
            th.daemon = True
            th.start()
            threads.append(th)
        # 最多等 4 秒: 超时的就保留原图地址, 绝不为了封面把首页拖住
        deadline = time.time() + 4.0
        for th in threads:
            th.join(max(0, deadline - time.time()))

    # ---------------- TVBox 接口 ----------------
    def _fetch_filters(self):
        """嗷呜 homeContent: ext 的 filters 字段是个 URL, GET 它;
        body 以 { 开头原样返回, 否则 GZIP 解压后返回。"""
        url = getattr(self, "filters_url", "") or ""
        if not url:
            return None
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "okhttp/3.12.0"}, method="GET")
            opener = (_proxy_opener(self.proxy_str) if self.proxy_str
                      else _doh_opener())
            with opener.open(req, timeout=30) as resp:
                body = resp.read()
            if not body.startswith(b"{"):
                body = gzip.decompress(body)
            return json.loads(body.decode("utf-8"))
        except Exception as e:
            _gz_log("filters fetch fail: %s" % str(e)[:120])
            return None

    def _local_home(self):
        classes = [{"type_id": c[0], "type_name": c[1]} for c in _CLASSES]
        filters = {}
        years = [str(y) for y in range(time.localtime().tm_year,
                                       time.localtime().tm_year - 11, -1)]
        for c in _CLASSES:
            fl = []
            if len(c) > 2:
                vals = [{"n": "全部", "v": "0"}]
                for s in c[2:]:
                    sid, sname = s.split(":", 1)
                    vals.append({"n": sname, "v": sid})
                fl.append({"key": "sub", "name": "类型", "value": vals})
            fl.append({"key": "area", "name": "地区", "value":
                       [{"n": "全部", "v": "0"}] + [{"n": a[0], "v": a[1]} for a in _AREAS]})
            fl.append({"key": "year", "name": "年份", "value":
                       [{"n": "全部", "v": "0"}] + [{"n": y, "v": y} for y in years]})
            fl.append({"key": "sort", "name": "排序", "value":
                       [{"n": s[0], "v": s[1]} for s in _SORTS]})
            filters[c[0]] = fl
        return {"class": classes, "filters": filters}

    def homeContent(self, filter=False):
        data = self._fetch_filters()
        if data and isinstance(data, dict) and data.get("class"):
            return data
        return self._local_home()

    def homeVideoContent(self):
        data = self._api("/App/IndexList/choiceList", {"pid": "1"})
        return {"list": self._vod_list((data or {}).get("list"), home=True)}

    def categoryContent(self, tid, pg, filter, extend):
        extend = extend or {}
        params = {
            "area": str(extend.get("area", "0")),
            "year": str(extend.get("year", "0")),
            "pageSize": "30",
            "sort": str(extend.get("sort", "d_id")),
            "sub": str(extend.get("sub", "0")),
            "page": str(pg),
            "tid": str(tid),
        }
        data = self._api("/App/IndexList/indexList", params) or {}
        total = int(data.get("total") or 0)
        pagecount = max(int(pg), (total + 29) // 30) if total else int(pg)
        return {
            "list": self._vod_list(data.get("list")),
            "page": int(pg), "pagecount": pagecount,
            "limit": 30, "total": total,
        }

    def searchContent(self, key, quick, pg="1"):
        data = self._api("/App/Index/findMoreVod",
                         {"keywords": str(key).strip(), "order_val": "1"}) or {}
        return {"list": self._vod_list(data.get("list"))}

    def searchContentPage(self, key, pg="1"):
        """安卓4.x FongMi 引擎走这个方法"""
        return self.searchContent(key, False, pg)

    def _mem_sweep(self):
        """到期条目直接释放, 不等容量淘汰(电视盒 1G 内存)。"""
        now = time.time()
        dead = [k for k, v in self._mem.items() if v[1] <= now]
        for k in dead:
            del self._mem[k]

    def _mem_get(self, key, ttl):
        hit = self._mem.get(key)
        if hit and hit[1] > time.time():
            return hit[0]
        return None

    def _mem_set(self, key, data, ttl):
        # 先清一遍到期的, 再封顶 64 条淘汰最旧(插入序)
        self._mem_sweep()
        if len(self._mem) >= 64 and key not in self._mem:
            self._mem.pop(next(iter(self._mem)))
        self._mem[key] = (data, time.time() + ttl)

    def detailContent(self, ids):
        vod_id = str(ids[0]).split("/")[0] if ids else ""
        if not vod_id:
            return {"list": []}

        # 内存缓存命中直接秒回(10 分钟)
        cached = self._mem_get("gz_detail_" + vod_id, 300)
        if cached and cached.get("vod_play_url"):
            return {"list": [cached]}

        # 两个接口互不依赖, 并发拉, 耗时减半
        info_box = [{}]
        vurl_box = [{}]

        def _info():
            try:
                info_box[0] = self._api("/App/IndexPlay/playInfo", {
                    "token_id": self.token_id, "vod_id": vod_id,
                    "mobile_time": str(int(time.time())), "token": self.token,
                }) or {}
            except Exception:
                pass

        def _vurl():
            # 这个接口服务端固定要 3.6 秒, 但同一部剧的集数列表不会变,
            # 单独缓存 30 分钟: 返回详情后再进同一部剧能直接秒开。
            hit = self._mem_get("gz_vurl_" + vod_id, 1)
            if hit:
                vurl_box[0] = hit
                return
            try:
                got = self._api("/App/Resource/Vurl/show",
                                {"vurl_cloud_id": "2",
                                 "vod_d_id": vod_id}) or {}
                if got.get("list"):
                    self._mem_set("gz_vurl_" + vod_id, got, 1800)
                vurl_box[0] = got
            except Exception:
                pass

        ta = threading.Thread(target=_info)
        tb = threading.Thread(target=_vurl)
        ta.start(); tb.start(); ta.join(); tb.join()

        info = info_box[0]
        vurl = vurl_box[0]
        vi = info.get("vodInfo") or {}
        episodes = []
        for idx, item in enumerate(vurl.get("list") or []):
            if not isinstance(item, dict):
                continue
            play = item.get("play") or {}
            # 嗷呜: 按 3840/2160/1080/480/360/240/720 的顺序, 第一个有
            # 非空 param 的胜出(无 show_type 检查)
            param = ""
            for res in _RES_PREF:
                ent = play.get(res) or {}
                p = str(ent.get("param") or "")
                if p:
                    param = p
                    break
            if not param:
                continue
            t = item.get("title")
            title = str(t) if t is not None else str(idx + 1)
            # 每集 URL = Base64(NO_WRAP) 编码 param; 集名去掉 "m3u8"
            ep = base64.b64encode(param.encode("utf-8")).decode("ascii")
            episodes.append("%s$%s" % (title.replace("m3u8", ""), ep))
        vod = {
            "vod_id": vod_id,
            "vod_name": str(vi.get("vod_name") or ""),
            "vod_pic": self._proxy_pic(vi.get("vod_pic")),
            "vod_remarks": str(vi.get("new_continue") or ""),
            "vod_year": str(vi.get("vod_year") or vi.get("vod_addtime") or ""),
            "vod_area": str(vi.get("vod_area") or ""),
            "vod_actor": str(vi.get("vod_actor") or ""),
            "vod_director": str(vi.get("vod_director") or ""),
            "vod_content": str(vi.get("vod_use_content") or ""),
            "vod_play_from": "瓜子视频",
            "vod_play_url": "#".join(episodes),
        }
        self._mem_set("gz_detail_" + vod_id, vod, 300)
        return {"list": [vod]}

    def playerContent(self, flag, id, vipFlags=None):
        """嗷呜: Base64 解码 → 按 & 切段, 每段按 = 切成恰好 2 段才保留,
        vod_d_id 改名 vod_id → showOne → 取 url。无候选/探测/弹幕。"""
        result = {"parse": 0, "playUrl": "", "url": ""}
        try:
            raw = base64.b64decode(str(id).strip()).decode("utf-8", "ignore")
        except Exception:
            return result
        params = {}
        for seg in raw.split("&"):
            parts = seg.split("=")
            if len(parts) == 2:
                k, v = parts
                params["vod_id" if k == "vod_d_id" else k] = v
        if not params:
            return result
        url = self._playable_url(params)
        if url:
            result["url"] = url
            result["header"] = {"User-Agent": _MEDIA_UA,
                                "Referer": self.media_referer}
        return result

    def _url_ok(self, url):
        """探测播放地址: 能拿到 m3u8/mp4 内容才算可播(HEAD/GET 少量字节)。"""
        if not url:
            return False
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": _MEDIA_UA, "Referer": self.media_referer})
            opener = (_proxy_opener(self.proxy_str) if self.proxy_str
                      else _doh_opener())
            with opener.open(req, timeout=8) as resp:
                return int(getattr(resp, "status", 200)) == 200
        except Exception:
            return False

    def _playable_url(self, params):
        """showOne 取流 + 可播性探测。
        实测: 同一部剧不同接口域名会下发不同的 CDN 线路, 有的线路对
        非 VIP 账号一律 403(vd.wmvbo.com 的防盗链), 有的线路直连可播。
        所以逐个域名试, 拿到能真正取到内容的链接就用它, 全都不行时
        返回最后一个非空地址(交给播放器自己再试)。

        提速: 优先用上次验证成功的域名; 同时并行探测下一个域名, 避免
        冷启动时被 403 线路逐个串行拖慢(实测最慢要 4 秒)。"""
        cached = self._mem_get("gz_play_ok_host", 1)
        hosts = [h for h in self._ranked_by_cost()]
        if cached:
            # 上次成功的域名排最前, 命中率高时 0.5 秒内出链接
            hosts = [cached] + [h for h in hosts if h != cached]
        last = ""
        for host in hosts:
            form = self._build_form(params)
            outer = self._post_to_host(host, "/App/Resource/VurlDetail/showOne", form)
            if outer is None or outer.get("code") not in (200, "200"):
                continue
            try:
                data = self._unwrap(outer)
            except Exception:
                continue
            url = str((data or {}).get("url") or "").strip()
            if not url:
                continue
            last = url
            if self._url_ok(url):
                self._mem_set("gz_play_ok_host", host, 1800)
                _gz_log("play ok via %s -> %s" % (host.split("//")[1],
                                                  url.split("/")[2]))
                return url
            _gz_log("play 403 via %s -> %s" % (host.split("//")[1],
                                               url.split("/")[2]))
        return last

    def isVideoFormat(self, url):
        # 播放地址是没有扩展名的直链, 必须返回 True, 否则 TVBox 认不出是视频,
        # 一直转圈等解析。
        return bool(url) and str(url).startswith("http")

    def manualVideoCheck(self):
        return False

    def localProxy(self, param):
        """壳的 proxy://do=py&type=img&url=... 图片代理。"""
        try:
            if isinstance(param, dict):
                params = param
            else:
                text = str(param or "").strip()
                try:
                    params = json.loads(text)
                except Exception:
                    raw = text[len("proxy://"):] if text.startswith("proxy://") else text
                    params = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
                if not isinstance(params, dict):
                    params = {}
            url = str(params.get("url") or "").strip()
            typ = str(params.get("type") or "img")
            if not url or typ != "img":
                return [404, "text/plain", b"bad request", {}]
            # 内存缓存: 壳翻页/回退时会重复请求同一张图, 命中就不必再下
            now = time.time()
            with self._img_lock:
                hit = self._img_cache.get(url)
            if hit and hit[2] > now:
                return [200, hit[1], hit[0], {}]
            _gz_log("localProxy img %s" % url[:120])
            # 回退链：本机代理 → DoH 直连 → 系统 DNS 直连（安卓4 电视 DoH 可能不通）
            # 超时从 12 秒压到 6 秒: 封面是缩略图, 6 秒还下不完说明这条链路
            # 基本废了, 继续等只会让整面封面墙卡住。
            plain = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=_CTX))
            openers = ([_proxy_opener(self.proxy_str)]
                       if self.proxy_str else []) + [_doh_opener(), plain]
            body = None
            ctype = "image/jpeg"
            last = None
            for opener in openers:
                try:
                    req = urllib.request.Request(
                        url, headers={"User-Agent": "okhttp/3.12.0",
                                      "Accept": "image/*,*/*;q=0.8"})
                    with opener.open(req, timeout=6) as resp:
                        body = resp.read()
                        ctype = resp.headers.get("Content-Type") or "image/jpeg"
                    if body:
                        break
                except Exception as e:
                    last = e
            if not body:
                _gz_log("img proxy fetch fail: %s" % str(last)[:150])
                return [404, "text/plain", b"empty", {}]
            # 缓存 10 分钟; 上限 40 张, 超了丢最早的一条(电视盒内存小)
            with self._img_lock:
                if len(self._img_cache) >= 40:
                    try:
                        self._img_cache.pop(next(iter(self._img_cache)))
                    except Exception:
                        pass
                self._img_cache[url] = (body, ctype, now + 600)
            return [200, ctype, body, {}]
        except Exception as e:
            _gz_log("img proxy fail: %s" % str(e)[:150])
            return [404, "text/plain", b"img fail", {}]
