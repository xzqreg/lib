# coding: utf-8
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '小柠檬',
  lang: 'hipy'
})
"""
"""
小柠檬 App（com.jinrisyxj.measure.xnme 2.2.1 / b6cd3b470.xnm102.com:12345）TVBox / hipy 源

协议（逆向所得，与「小柚子」同一套框架）：
  POST /nxnm.php/v7/logs
  body = base64url( IV(16) || AES-128-CBC/PKCS7( {"method":..,"data":..,"csrf":毫秒} ) )
  响应 = 信封：base64(A段诱饵) + base64(IV||密文) + base64("xddappsecretkey"+len(A段b64))
        解密后明文前 16 字节不可恢复（JSON 头），用 _rebuild_json 按锚点拼回

依赖：仅标准库（纯 Python AES-128-CBC + http.client）——高版本软件/安卓4 都能跑

安卓 4.x APK 适配（依据 rev_4k/安卓四依赖.txt）：
  - 运行环境 CPython 3.8.0 / 仅 armeabi-v7a / 无 pip；APK 内置 requests + pycryptodome
  - 只依赖 requests + Crypto，**不再回退 cryptography**（APK 里没有，且用就崩）
  - 全文件 Python 3.8 语法（无 list[int]/X|Y/removeprefix/match-case/functools.cache/zoneinfo）
  - class Spider 继承 base.spider.Spider（保留 object 兜底）
  - __init__ 吸收 t4_api / query_params 等额外参数，避免 TypeError
  - extend 兼容安卓传的 JSON 字符串与桌面传的 dict（_safe_dict）
  - 补齐 searchContentPage()（FongMi 搜索翻页实际走这个方法）
  - 只调用 base.spider.Spider 里那批方法，不碰 fetch/post/html/xpText 等基类辅助
  - playerContent 返回 {parse, playUrl, url, header, jx}，与能在安卓4跑的 4kys.py 一致
"""
import base64
import json
import os
import re
import time
import gzip
import ssl
import http.client
from urllib.parse import quote, urljoin, urlsplit

try:
    from base.spider import Spider as BaseSpider
except Exception:
    BaseSpider = object

# 纯标准库实现（不再依赖 requests / pycryptodome，高版本软件也能跑）
AES = None

# ============================ 协议常量 ============================
BASE = 'http://b6cd3b470.xnm102.com:12345'
KEY = bytes.fromhex('ec4a942193a76dbdeb25362c9bb6a1f4')       # AES-128（内存扫描所得）
TAIL_MARK = b'eGRkYXBwc2VjcmV0a2V5'                           # base64("xddappsecretkey")
SIGN = '1dda11e52ac41872c38e906c12f8d67c'                      # md5(官方 APK 的 META-INF/CERT.RSA)
APK_PATH = '/data/user/0/com.jinrisyxj.measure.xnme/files/origin.apk'
APK_LEN = 44084746

HEADERS = {
    'user-agent': 'Dart/3.13 (dart:io)',
    'version': '2.2.1',
    'version-number': '121',
    'pk-id': 'com.jinrisyxj.measure.xnme',
    'build-time': '1792425247488',
    'platform': 'android',
    'platform-version': 'RMX6688_15.0.1.572(CN01)',
    'content-type': 'text/plain',
    'accept-encoding': 'gzip',
}

ORDER = ['最新', '最热', '好评']
EXT_NAME = {'class': '剧情', 'area': '地区', 'lang': '语言', 'year': '年份',
            'version': '版本', 'state': '状态'}
FILTER_KEYS = ('class', 'area', 'lang', 'year', 'version', 'state')

WITH_LIVE = True          # 直播（tid=28）实测有播放地址


# ============================ 纯标准库 AES-128-CBC ============================
def _xt(a):
    a <<= 1
    return (a ^ 0x1b) & 0xff if a & 0x100 else a


def _gmul(a, b):
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = _xt(a)
        b >>= 1
    return r


def _gpow(a, n):
    r = 1
    while n:
        if n & 1:
            r = _gmul(r, a)
        a = _gmul(a, a)
        n >>= 1
    return r


def _mk_sbox():
    box = [0] * 256
    for i in range(256):
        x = _gpow(i, 254) if i else 0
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


def _aes_expand(key):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rc = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= rc
            rc = _xt(rc)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w, nr


def _aes_block(w, nr, blk):
    s = [[blk[4 * c + r] ^ w[c][r] for c in range(4)] for r in range(4)]
    for rnd in range(1, nr + 1):
        s = [[_SBOX[s[r][c]] for c in range(4)] for r in range(4)]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]
        if rnd != nr:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3]
                s[1][c] = a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3]
                s[2][c] = a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3)
                s[3][c] = _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[rnd * 4 + c][r]
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)


def _aes_inv_block(w, nr, blk):
    s = [[blk[4 * c + r] ^ w[nr * 4 + c][r] for c in range(4)] for r in range(4)]
    for rnd in range(nr - 1, -1, -1):
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]
        s = [[_INV_SBOX[s[r][c]] for c in range(4)] for r in range(4)]
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[rnd * 4 + c][r]
        if rnd != 0:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _gmul(a[0], 14) ^ _gmul(a[1], 11) ^ _gmul(a[2], 13) ^ _gmul(a[3], 9)
                s[1][c] = _gmul(a[0], 9) ^ _gmul(a[1], 14) ^ _gmul(a[2], 11) ^ _gmul(a[3], 13)
                s[2][c] = _gmul(a[0], 13) ^ _gmul(a[1], 9) ^ _gmul(a[2], 14) ^ _gmul(a[3], 11)
                s[3][c] = _gmul(a[0], 11) ^ _gmul(a[1], 13) ^ _gmul(a[2], 9) ^ _gmul(a[3], 14)
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)


def _cbc_encrypt(pt, iv):
    w, nr = _aes_expand(KEY)
    out = bytearray()
    prev = iv
    for off in range(0, len(pt), 16):
        blk = pt[off:off + 16]
        x = bytes(a ^ b for a, b in zip(blk, prev))
        c = _aes_block(w, nr, x)
        out.extend(c)
        prev = c
    return bytes(out)


def _cbc_decrypt(ct, iv):
    w, nr = _aes_expand(KEY)
    out = bytearray()
    prev = iv
    for off in range(0, len(ct), 16):
        blk = ct[off:off + 16]
        p = _aes_inv_block(w, nr, blk)
        out.extend(bytes(a ^ b for a, b in zip(p, prev)))
        prev = blk
    return bytes(out)


# ============================ 加解密 ============================
def _need_aes():
    return


def _b64d(s):
    s = s.replace(b'-', b'+').replace(b'_', b'/')
    s = re.sub(rb'[^A-Za-z0-9+/=]', b'', s)
    return base64.b64decode(s + b'=' * (-len(s) % 4))


def _pkcs7(b):
    n = 16 - len(b) % 16
    return b + bytes([n]) * n


def encrypt_body(pt_bytes):
    iv = os.urandom(16)
    ct = _cbc_encrypt(_pkcs7(pt_bytes), iv)
    return base64.urlsafe_b64encode(iv + ct).decode().rstrip('=')


def _rebuild_json(text):
    """明文前 16 字节（JSON 头）丢了，按前缀/锚点拼回 dict"""
    cands = []
    if text.startswith('":[') or text.startswith('":{'):
        cands.append('{"code":1,"data"' + text)
    for pre in ('{"code":1,"msg":', '{"code":1,"data"', '{"code":1,'):
        cands.append(pre + text)
    for anchor in ('"data"', '"banners"', '"videos"', '"vod_info"', '"list"'):
        i = text.find(anchor)
        if i < 0:
            continue
        if anchor == '"data"':
            cands.append('{"code":1,"msg":"",' + text[i:])
        else:
            cands.append('{"code":1,"data":{' + text[i:])
    for s in cands:
        try:
            j = json.loads(s)
        except Exception:
            continue
        if isinstance(j, dict):
            return j
    return None


def decrypt_envelope(raw):
    """信封 → dict；解不开返回 {'_partial': 明文} 供调用方兜底"""
    txt = raw.strip() if isinstance(raw, (bytes, bytearray)) else str(raw).encode()
    if txt[:1] == b'{':
        try:
            return json.loads(txt.decode('utf-8'))
        except Exception:
            return {'_partial': txt.decode('utf-8', 'replace')}
    ti = txt.find(TAIL_MARK)
    if ti < 0:
        return {'_raw': txt[:300].decode('utf-8', 'replace')}
    tail = _b64d(txt[ti:])
    m = re.search(rb'(\d+)$', tail)
    if not m:
        return {'_raw': txt[:300].decode('utf-8', 'replace')}
    L = int(m.group(1))
    try:
        ct = _b64d(txt[L:ti])
    except Exception:
        return {'_raw': txt[:300].decode('utf-8', 'replace')}
    if len(ct) < 48:                       # 诱饵/错误信封：密文太短，直接当失败
        return {'_short': len(ct)}
    p = len(ct) % 16
    iv = ct[12:28] if len(ct) >= 28 else bytes(16)
    try:
        pt = _cbc_decrypt(ct[p:], iv)
    except Exception:
        return {'_raw': txt[:300].decode('utf-8', 'replace')}
    n = pt[-1] if pt else 0
    if 1 <= n <= 16 and pt[-n:] == bytes([n]) * n:
        pt = pt[:-n]
    text = pt[16:].decode('utf-8', 'replace')
    j = _rebuild_json(text)
    if j is None:
        return {'_partial': text}
    return j


# ============================ 纯标准库 HTTP 会话（替代 requests） ============================
class _Resp(object):
    def __init__(self, status, headers, content, url=''):
        self.status_code = status
        self.headers = headers or {}
        self.content = content or b''
        self.url = url

    @property
    def text(self):
        return self.content.decode('utf-8', 'replace')

    def json(self):
        return json.loads(self.content.decode('utf-8', 'replace'))

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError('HTTP %d' % self.status_code)

    @property
    def raw(self):
        import io as _io
        return _io.BytesIO(self.content)

    def close(self):
        pass


class _Session(object):
    def __init__(self):
        self.headers = {}

    def close(self):
        pass

    def _req(self, method, url, data=None, headers=None, timeout=20,
             stream=False, allow_redirects=True, limit=5):
        h = dict(self.headers)
        if headers:
            h.update(headers)
        u = url
        for _ in range(max(1, limit)):
            try:
                pu = urlsplit(u)
            except Exception:
                return _Resp(599, {}, b'', u)
            scheme = (pu.scheme or 'http').lower()
            host = pu.hostname
            if not host:
                return _Resp(599, {}, b'', u)
            port = pu.port or (443 if scheme == 'https' else 80)
            path = pu.path or '/'
            if pu.query:
                path += '?' + pu.query
            try:
                if scheme == 'https':
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                    conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
                else:
                    conn = http.client.HTTPConnection(host, port, timeout=timeout)
                conn.request(method, path, body=data, headers=h)
                r = conn.getresponse()
                body = r.read()
                status = r.status
                hdrs = {k.lower(): v for k, v in r.getheaders()}
                conn.close()
            except Exception:
                return _Resp(599, {}, b'', u)
            if allow_redirects and status in (301, 302, 303, 307, 308) and hdrs.get('location'):
                u = urljoin(u, hdrs['location'])
                if status == 303:
                    method, data = 'GET', None
                continue
            if hdrs.get('content-encoding', '').lower() == 'gzip':
                try:
                    body = gzip.decompress(body)
                except Exception:
                    pass
            return _Resp(status, hdrs, body, u)
        return _Resp(599, {}, b'', u)

    def post(self, url, data=None, timeout=20, **kw):
        return self._req('POST', url, data=data, timeout=timeout, **kw)

    def get(self, url, timeout=20, headers=None, stream=False, allow_redirects=True, **kw):
        return self._req('GET', url, data=None, headers=headers, timeout=timeout,
                         stream=stream, allow_redirects=allow_redirects)


class Spider(BaseSpider):

    def __init__(self, *args, **kwargs):
        # 安卓壳 / T4 可能传 t4_api、query_params 等额外参数，全部吞掉避免 TypeError
        self.t4_api = kwargs.pop('t4_api', None)
        self.query_params = kwargs.pop('query_params', None)
        self.session = _Session()
        self.session.headers.update(HEADERS)
        self._detail_cache = {}
        self._nav_cache = None
        self.extend = ''

    # ---------------------------- 基础 ----------------------------
    def getName(self):
        return '小柠檬'

    def getDependence(self):
        return []      # 纯标准库，无第三方依赖

    def init(self, extend=''):
        self.extend = extend if extend is not None else ''
        # extend 可能是模块注入列表（T4 风格），顺手接一下；本脚本不强制需要
        if isinstance(extend, list):
            for lib in extend:
                if '.Spider' in str(type(lib)):
                    self.t4_api = self.t4_api or lib
                    break

    def destroy(self):
        try:
            self.session.close()
        except Exception:
            pass

    def _rpc(self, method, data=None, retry=3):
        """调 RPC；信封偶发解不干净时重试"""
        _need_aes()
        payload = {'method': method, 'data': data if data is not None else {},
                   'csrf': int(time.time() * 1000)}
        body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
        last = {}
        for _ in range(max(1, retry)):
            try:
                r = self.session.post(BASE + '/nxnm.php/v7/logs', data=encrypt_body(body), timeout=25)
                r.raise_for_status()
                j = decrypt_envelope(r.content)
            except Exception:
                j = {}
            if isinstance(j, dict) and ('code' in j or 'data' in j or 'msg' in j):
                return j
            last = j
        return last if isinstance(last, dict) else {}

    def _nav(self):
        if self._nav_cache:
            return self._nav_cache
        data = []
        for _ in range(4):                  # 信封偶发解不干净，nav 空就重试
            j = self._rpc('nav', {'token': ''}, retry=2)
            data = j.get('data') or []
            if data:
                break
            time.sleep(0.5)
        self._nav_cache = data
        return self._nav_cache

    # ---------------------------- 首页 ----------------------------
    def homeContent(self, filter=False):
        classes, filters = [], {}
        try:
            nav = self._nav()
        except Exception as e:
            return {'class': [], 'filters': {}, 'list': [], 'msg': str(e)}
        for t in nav:
            tid = str(t.get('type_id'))
            if tid == '28' and not WITH_LIVE:
                continue
            classes.append({'type_id': tid, 'type_name': t.get('type_name') or tid})
            ext = t.get('type_extend') or {}
            fl = []
            for k in FILTER_KEYS:
                vals = (ext.get(k) or '').strip()
                if not vals:
                    continue
                opts = [{'n': '全部', 'v': ''}]
                for v in vals.split(','):
                    v = v.strip()
                    if v:
                        opts.append({'n': v, 'v': v})
                fl.append({'key': k, 'name': EXT_NAME.get(k, k), 'value': opts})
            fl.append({'key': 'by', 'name': '排序',
                       'value': [{'n': o, 'v': o} for o in ORDER]})
            filters[tid] = fl
        return {'class': classes, 'filters': filters}

    def homeVideoContent(self):
        try:
            j = self._rpc('index_recommend', {'token': ''})
        except Exception:
            return {'list': []}
        data = j.get('data') or {}
        vods, seen = [], set()
        for g in (data.get('videos') or []):
            for it in (g.get('vlist') or []):
                vid = str(it.get('vod_id'))
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                vods.append({'vod_id': vid,
                             'vod_name': it.get('vod_name') or '',
                             'vod_pic': it.get('vod_pic') or '',
                             'vod_remarks': it.get('vod_remarks') or ''})
        return {'list': vods}

    # ---------------------------- 分类 ----------------------------
    def categoryContent(self, tid='1', pg='1', filter=False, extend=None):
        ext = self._safe_dict(extend)
        page = int(pg) if str(pg).isdigit() else 1
        params = {
            'pg': page,
            'tid': int(tid) if str(tid).isdigit() else tid,
            'class': ext.get('class', '') or '',
            'area': ext.get('area', '') or '',
            'lang': ext.get('lang', '') or '',
            'year': ext.get('year', '') or '',
            'order': ext.get('by', '') or '最新',
            'token': '',
        }
        try:
            j = self._rpc('video_list', params)
        except Exception:
            j = {}
        vlist = []
        for it in (j.get('data') or []):
            vlist.append({'vod_id': str(it.get('vod_id')),
                          'vod_name': it.get('vod_name') or '',
                          'vod_pic': it.get('vod_pic') or '',
                          'vod_remarks': it.get('vod_remarks') or ''})
        limit = int(j.get('limit') or 0) or (len(vlist) or 20)
        total = int(j.get('total') or 0)
        pagecount = max(1, (total + limit - 1) // limit) if total else page + (1 if vlist else 0)
        return {'list': vlist, 'page': page, 'pagecount': pagecount,
                'limit': limit, 'total': total or pagecount * limit}

    # ---------------------------- 详情 ----------------------------
    def detailContent(self, ids=None):
        ids = self._safe_list(ids)
        if not ids:
            return {'list': []}
        vod_id = str(ids[0]).split('$')[0].split('|')[0]
        cache = self._detail_cache.get(vod_id)
        if cache is None:
            vi = {}
            for _ in range(6):              # 信封偶发解不干净，重试到拿到 vod_info
                try:
                    j = self._rpc('video_detail', {'id': int(vod_id) if vod_id.isdigit() else vod_id,
                                                   'sign_md5': SIGN, 'apk_path': APK_PATH,
                                                   'apk_length': APK_LEN, 'token': ''}, retry=2)
                except Exception:
                    j = {}
                vi = (j.get('data') or {}).get('vod_info') or {}
                if vi:
                    break
                time.sleep(0.5)
            if not vi:
                return {'list': []}
            cache = self._build_detail(vi)
            self._detail_cache[vod_id] = cache
        return {'list': [cache]}

    def _build_detail(self, vi):
        lines = vi.get('vod_url_with_player') or []
        froms, urls = [], []
        for ln in lines:
            name = ln.get('name') or ln.get('code') or '线路'
            raw = str(ln.get('url') or '')
            api = str(ln.get('parse_api') or '')
            code = str(ln.get('code') or '')
            ua = str(ln.get('headers') or '')
            if not raw:
                continue
            eps = []
            for seg in raw.split('#'):
                seg = seg.strip()
                if not seg:
                    continue
                ep, u = seg.split('$', 1) if '$' in seg else ('播放', seg)
                if not u:
                    continue
                if not u.startswith('http') and api.startswith('http'):
                    # 私有码：p2|<player_code>|<parse_api>|<token>|<headers>
                    u = 'p2|%s|%s|%s|%s' % (code, api, u, ua)
                eps.append('%s$%s' % (ep, u))
            if not eps:
                continue
            froms.append(name)
            urls.append('#'.join(eps))
        if not froms:
            froms, urls = ['默认'], ['']
        return {
            'vod_id': str(vi.get('vod_id')),
            'vod_name': vi.get('vod_name') or '',
            'vod_pic': vi.get('vod_pic') or '',
            'type_name': vi.get('vod_class') or '',
            'vod_year': str(vi.get('vod_year') or ''),
            'vod_area': vi.get('vod_area') or '',
            'vod_lang': vi.get('vod_lang') or '',
            'vod_remarks': vi.get('vod_remarks') or '',
            'vod_actor': vi.get('vod_actor') or '',
            'vod_director': vi.get('vod_director') or '',
            'vod_content': re.sub(r'<[^>]+>', '', vi.get('vod_content') or '').strip(),
            'vod_play_from': '$$$'.join(froms),
            'vod_play_url': '$$$'.join(urls),
        }

    # ---------------------------- 搜索 ----------------------------
    def searchContent(self, key='', quick=False, pg='1'):
        page = int(pg) if str(pg).isdigit() else 1
        try:
            j = self._rpc('search', {'text': key, 'pg': page, 'token': ''})
        except Exception:
            j = {}
        out = []
        for it in (j.get('data') or []):
            out.append({'vod_id': str(it.get('vod_id')),
                        'vod_name': it.get('vod_name') or '',
                        'vod_pic': it.get('vod_pic') or '',
                        'vod_remarks': it.get('vod_remarks') or ''})
        return {'list': out}

    def searchContentPage(self, key='', quick=False, pg='1'):
        return self.searchContent(key, quick, pg)

    # ---------------------------- 播放 ----------------------------
    def playerContent(self, flag='', id='', vipFlags=None):
        # 顶部不带 Referer：私有线路的 CDN 对 Referer 敏感（带错直接 403），只给 UA
        header = {'User-Agent': HEADERS['user-agent']}
        url = str(id or '')
        if '$' in url:
            url = url.split('$', 1)[1]
        if not url:
            return {'parse': 1, 'jx': 0, 'playUrl': '', 'url': '', 'header': header}

        if url.startswith('p2|'):
            parts = url.split('|', 4)
            if len(parts) >= 4:
                code, api, token = parts[1], parts[2], parts[3]
                ua = parts[4] if len(parts) > 4 else ''
                real = self._resolve_secret(api, token, code, ua)
                if real:
                    if ':' in ua:
                        header = {'User-Agent': ua.split(':', 1)[1].strip()}
                    return {'parse': 0, 'jx': 0, 'playUrl': '', 'url': real, 'header': header}
                return {'parse': 1, 'jx': 0, 'playUrl': '', 'url': api + quote(token, safe=''),
                        'header': header}
            return {'parse': 1, 'jx': 0, 'playUrl': '', 'url': url.split('|')[-1], 'header': header}

        if not url.startswith('http'):
            return {'parse': 1, 'jx': 0, 'playUrl': '', 'url': url, 'header': header}
        if self._looks_media(url) or self._probe_media(url, header):
            return {'parse': 0, 'jx': 0, 'playUrl': '', 'url': url, 'header': header}
        return {'parse': 1, 'jx': 0, 'playUrl': '', 'url': url, 'header': header}

    @staticmethod
    def _looks_media(url):
        low = url.lower()
        return any(ext in low for ext in
                   ('.m3u8', '.mp4', '.flv', '.mkv', '.ts', '.mov', '.m4v', '.webm'))

    def _probe_media(self, url, header):
        cache = self.__dict__.setdefault('_probe_cache', {})
        if url in cache:
            return cache[url]
        ok = False
        try:
            r = self.session.get(url, timeout=8, headers=header, stream=True, allow_redirects=True)
            ct = (r.headers.get('Content-Type') or '').lower()
            if 'mpegurl' in ct or ct.startswith('video/'):
                ok = True
            elif 'text/' in ct or 'json' in ct:
                head = r.raw.read(512) if r.raw else b''
                ok = b'#EXTM3U' in head
            r.close()
        except Exception:
            ok = False
        cache[url] = ok
        return ok

    def _resolve_secret(self, api, token, player_code='', ua=''):
        """私有码线路：
        1) RPC secret_parse_api_url 换出解析接口要的 token（data/msg/url 字段都可能承载）
        2) GET <parse_api><token> → {"code":200,"url":"…m3u8"}
        信封头 16 字节丢失会吃掉 token 前几位，所以多试几次 + 多候选值。
        """
        if not api.startswith('http'):
            return ''
        header = {'User-Agent': ua.split(':', 1)[1].strip() if ':' in ua else HEADERS['user-agent']}
        apis = [api]
        for extra in ({}, {'type': '1'}):
            for _attempt in range(8):
                try:
                    payload = {'url': token, 'player_code': player_code, 'token': ''}
                    payload.update(extra)
                    j = self._rpc('secret_parse_api_url', payload, retry=1)
                except Exception:
                    continue
                cands = []
                for k in ('data', 'msg', 'url'):
                    v = j.get(k)
                    if isinstance(v, str) and len(v) > 20:
                        cands.append(v)
                txt = j.get('_partial') or ''
                if txt:
                    m0 = re.match(r'^"([A-Za-z0-9+/=]{20,})"', txt)
                    if m0:
                        cands.append(m0.group(1))
                    for mm in re.finditer(r'"(?:data|msg|url)":"([A-Za-z0-9+/=]+)"', txt):
                        cands.append(mm.group(1))
                for v in cands:
                    if not v or len(v) % 4 or not re.fullmatch(r'[A-Za-z0-9+/=]+', v):
                        continue
                    for a in apis:
                        for u in (a + v, a + quote(v, safe='=')):
                            try:
                                r = self.session.get(u, timeout=20, headers=header)
                                jj = r.json()
                                real = (jj or {}).get('url') or ''
                                if isinstance(real, str) and real.startswith('http'):
                                    return real
                            except Exception:
                                pass
        return ''

    def localProxy(self, params):
        return [404, 'text/plain', '', {}]

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False

    # ---------------------------- 工具 ----------------------------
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
        return [str(v)] if str(v) else []


if __name__ == '__main__':
    import sys
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sp = Spider()
    sp.init('')
    hc = sp.homeContent(True)
    print('[home] classes:', [(c['type_id'], c['type_name']) for c in hc['class']])
    print('[home] filters for', hc['class'][0]['type_id'] if hc['class'] else '-',
          ':', [f['key'] for f in (hc['filters'].get(hc['class'][0]['type_id']) if hc['class'] else [])])
    hv = sp.homeVideoContent()
    print('[home] videos:', len(hv['list']), hv['list'][0] if hv['list'] else None)
    cc = sp.categoryContent('21', '1', True, {})
    print('[cate]', len(cc['list']), 'page', cc['page'], 'pagecount', cc['pagecount'])
    sc = sp.searchContent('凡人', False, '1')
    print('[search]', len(sc['list']), sc['list'][0]['vod_name'] if sc['list'] else None)
    if sc['list']:
        dt = sp.detailContent([sc['list'][0]['vod_id']])['list'][0]
        print('[detail]', dt['vod_name'], '| from:', dt['vod_play_from'])
        for i, froms in enumerate(dt['vod_play_from'].split('$$$')):
            first = dt['vod_play_url'].split('$$$')[i].split('#')[0]
            u = first.split('$', 1)[1] if '$' in first else first
            pr = sp.playerContent(froms, u)
            print('  [play]', froms, '->', pr['parse'], str(pr['url'])[:100])
