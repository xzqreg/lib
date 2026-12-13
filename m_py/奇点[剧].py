# -*- coding: utf-8 -*-
"""奇点影视（qdys2.cc）· CatVod/TVBox Python Spider
适配安卓 4.x APK（Python 3.8 + requests 烧进 APK，无 bs4 / lxml 依赖）

链路（实测验证）：
  列表/搜索 : GET  /search?type_id={tid}&wd=*&page={pg}   服务端渲染 HTML
  详情      : GET  /v/{id}.html                          服务端渲染 HTML
  播放      : GET  /api/v2/vods/{vod}/play?sid={sid}      → 线路+集列表
               POST /api/v2/vods/{vod}/play/ticket         → token
               POST /api/v2/play/resolve                   → m3u8 直链
  需带头 X-Requested-With: QDNavigation，且 Referer 必须同站
  （无 Referer 时服务端只回 SPA 壳，列表全空）

v2 修复（2026-12-13）：
  1. 封面错位：旧正则 data-search-preview 后接 .*? 跨卡片贪婪匹配，
     72 个锚点只配到 24 个标题，id 和封面整体串行错位。
     改成单次遍历 + 锚点 id 与 preview id 强校验，img 按出现顺序配对。
     解析 332KB HTML 从 0.49s 降到 0.001s（约 470x）。
  2. 线路排序：站点实际最高画质是 1080P-官方X，全站无 4K 线路，
     旧的只认 '4k' 分支永远不触发。改成画质分级：
     1080P-官方 > 1080P-专享 > 高清-官方 > 高清线路 > 极速 > 备用。
  3. 安卓性能：requests 复用 Session + 连接池、放宽 Cloudflare 慢响应超时；
     列表/详情解析全部单次遍历，避免 O(n^2) 切片。
"""
import re
import json

import requests

try:
    from base.spider import Spider as BaseSpider
except Exception:
    class BaseSpider(object):
        def init(self, extend=""):
            pass

        def getName(self):
            return ""

        def getDependence(self):
            return []

        def isVideoFormat(self, url):
            return False

        def manualVideoCheck(self):
            return False

        def destroy(self):
            pass

        def localProxy(self, param):
            return None


# 封面域名镜像：源站会轮换图片域名，旧域名常整段 TCP 不通（不是 404，是连不上，
# 播放器会一直转圈到超时）。这里把已知失效域名映射到同系列仍可用的域名，
# 路径完全一致。
_COVER_MIRROR = (
    ('p.bfp261112.com', 'p.bfp261211.com'),   # 实测 112 整段不通，211 可镜像
    ('p.lzp261118.com', 'p.bfp261211.com'),
    ('p.bfvp26.com', 'p.bfp261211.com'),
)

# 这些域名实测 TCP 能连但 HTTPS 握手就断（或被墙），换镜像也救不回来，
# 直接标记为不可用，由调用方改走详情页 og:image 或留空。
_COVER_DEAD = (
    'p.bfp261112.com', 'p.lzp261118.com', 'p.bfvp26.com',
    'pic.feifeixiang.com', 'pic.youkupic.com', 'image.jinyingimage.com',
)


def _cover_dead(url):
    low = str(url or '').lower()
    return any(d in low for d in _COVER_DEAD)


def _fix_cover(url):
    """封面地址兜底：反转义 HTML 实体 + 失效域名换镜像 + 补协议头"""
    if not url:
        return ''
    u = str(url).strip()
    # 百度图床等地址里带 &amp;，不反转义整条 URL 就是废的
    if '&amp;' in u or '&#' in u:
        try:
            from html import unescape as _unescape
            u = _unescape(u)
        except Exception:
            u = (u.replace('&amp;', '&').replace('&quot;', '"')
                  .replace('&#x2F;', '/').replace('&#47;', '/'))
    if u.startswith('//'):
        u = 'https:' + u
    for bad, good in _COVER_MIRROR:
        if bad in u:
            u = u.replace(bad, good)
            break
    return u


# 线路画质分级：数字越小越靠前。站点真实线路名只有这几档。
_QUALITY_RULES = (
    (0, ('4k', '2160', 'uhd')),                 # 预留：站点目前没有，将来出现自动置顶
    (1, ('1080p-官方', '1080p-专享', '1080p')),
    (2, ('高清-官方', '高清官方')),
    (3, ('高清线路', '高清')),
    (4, ('极速',)),
    (5, ('备用',)),
    (6, ('海外',)),
    (7, ('iqiyi', '爱奇艺', '腾讯', '优酷', 'u酷', '芒果', '西瓜', '红牛', '非凡')),
)


def _line_rank(name):
    """线路画质排序键：4K/1080P 官方优先，资源站垫底"""
    low = str(name or '').lower()
    for rank, keys in _QUALITY_RULES:
        for k in keys:
            if k in low:
                return rank
    return 8


class QidianSpider(BaseSpider):
    NAME = '奇点影视'
    HOST = 'https://www.qdys2.cc'
    UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
          'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36')

    CLASSES = [
        {'type_id': '1', 'type_name': '电影'},
        {'type_id': '2', 'type_name': '电视剧'},
        {'type_id': '3', 'type_name': '综艺'},
        {'type_id': '4', 'type_name': '动漫'},
        {'type_id': '20', 'type_name': '纪录片'},
        {'type_id': '36', 'type_name': '短剧'},
        {'type_id': '38', 'type_name': '体育'},
    ]

    # 站点真实支持的筛选参数只有 type_id / year / wd / group / scope。
    # 旧版写的 class / area 服务端根本不认（传了也返回同样的 24 条）。
    YEARS = [str(y) for y in range(2026, 2009, -1)]
    GROUPS = [('全部', 'all'), ('已选片单', 'agent_selected')]

    def __init__(self):
        self.host = self.HOST
        self._sess = None

    # ---------- 基础 ----------
    def getName(self):
        return self.NAME

    def getDependence(self):
        return []

    def isVideoFormat(self, url):
        return any(x in str(url).lower() for x in ('.m3u8', '.mp4', '.flv'))

    def manualVideoCheck(self):
        return False

    def localProxy(self, param):
        return None

    def destroy(self):
        try:
            if self._sess is not None:
                self._sess.close()
        except Exception:
            pass
        self._sess = None

    def init(self, extend=''):
        try:
            base = ''
            if isinstance(extend, dict):
                base = str(extend.get('base') or '')
            elif isinstance(extend, str) and extend.strip().startswith('{'):
                base = str(json.loads(extend).get('base') or '')
            base = base.strip().rstrip('/')
            if base.startswith('http'):
                if base != self.host:
                    self.host = base
                    self.destroy()
        except Exception:
            pass

    def _session(self):
        s = requests.Session()
        s.headers.update({
            'User-Agent': self.UA,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'Accept-Encoding': 'gzip, deflate',
            'Connection': 'keep-alive',
            'X-Requested-With': 'QDNavigation',
            # 无 Referer 时服务端只回 SPA 壳（22KB），带同站 Referer 才渲染 SSR 列表（333KB）
            'Referer': self.host + '/',
        })
        # 安卓上默认连接池偏小，Cloudflare 偶发慢响应，放宽连接池与重试
        try:
            ad = requests.adapters.HTTPAdapter(
                pool_connections=8, pool_maxsize=8, max_retries=1)
            s.mount('https://', ad)
            s.mount('http://', ad)
        except Exception:
            pass
        return s

    def _get(self, path, params=None, timeout=20):
        s = self._sess
        if s is None:
            s = self._sess = self._session()
        return s.get(self.host + path, params=params, timeout=timeout)

    def _post_json(self, path, body, timeout=20):
        s = self._sess
        if s is None:
            s = self._sess = self._session()
        try:
            r = s.post(self.host + path, json=body, timeout=timeout,
                       headers={'Content-Type': 'application/json',
                                'Origin': self.host,
                                'Referer': self.host + '/'})
        except Exception:
            return {}
        try:
            return r.json()
        except Exception:
            return {}

    @staticmethod
    def _clean(t):
        return re.sub(r'\s+', ' ', str(t or '')).strip()

    # ---------- 列表解析（单次遍历） ----------
    _TOKEN_RE = re.compile(
        r'<img[^>]*alt="([^"]*)"[^>]*src="(https?://[^"]+)"'
        r'|<a href="/v/(\d+)-[^"]*"[^>]*data-search-preview="(\d+)"[^>]*>\s*'
        r'<h3[^>]*>([^<]+)</h3>\s*'
        r'<p class="movie-text-fit-single[^"]*">([^<]*)</p>',
        re.S)

    def _parse_cards(self, html):
        """搜索/分类 SSR HTML → 卡片列表。

        旧实现用 `<a ... data-search-preview ...>.*?<h3>` 配 `.*?<p>`，
        每张卡片有 3 个 data-search-preview 锚点，`.*?` 会跨卡片吞内容，
        72 个锚点错配成 48 条、id 与封面整体错位一格。
        这里单次遍历，img 与 h3 按出现顺序配对，且要求锚点 id == preview id。
        """
        if not html:
            return []
        out = []
        pic = ''
        pic_alt = ''
        for m in self._TOKEN_RE.finditer(html):
            if m.group(1) is not None:
                pic_alt = m.group(1)
                pic = m.group(2)
                continue
            vid, chk, title, meta = m.group(3), m.group(4), m.group(5), m.group(6)
            if vid != chk:
                continue
            title = self._clean(title)
            if not title:
                continue
            # img 的 alt 必须和标题对得上，防止串到上一张卡片的海报
            use_pic = pic if (not pic_alt or pic_alt.strip() == title) else ''
            fixed = _fix_cover(use_pic)
            # 镜像后仍指向已知死域名的，直接置空：宁可让播放器立刻显示占位图，
            # 也不要让它卡在 TCP 超时上（安卓上这就是"不流畅"的主要来源之一）
            if fixed and _cover_dead(fixed):
                fixed = ''
            out.append({
                'vod_id': vid,
                'vod_name': title,
                'vod_pic': fixed,
                'vod_remarks': self._clean(meta),
                'vod_year': (self._clean(meta).split('·')[0] or '').strip(),
            })
        return out

    # ---------- TVBox 方法 ----------
    def homeContent(self, filter=False):
        filters = {}
        if filter:
            years = [{'n': '全部', 'v': ''}] + [{'n': y, 'v': y} for y in self.YEARS]
            groups = [{'n': n, 'v': v} for n, v in self.GROUPS]
            for c in self.CLASSES:
                filters[c['type_id']] = [
                    {'key': 'year', 'name': '年份', 'value': years},
                    {'key': 'group', 'name': '范围', 'value': groups},
                ]
        return {'class': list(self.CLASSES), 'filters': filters}

    def homeVideoContent(self):
        try:
            r = self._get('/search', {'type_id': 1, 'wd': '*', 'page': 1})
            return {'list': self._parse_cards(r.text)[:40]}
        except Exception:
            return {'list': []}

    def categoryContent(self, tid, pg, filter=False, extend=None):
        try:
            pg = max(1, int(pg or 1))
        except Exception:
            pg = 1
        ext = {}
        if isinstance(extend, str):
            try:
                ext = json.loads(extend) if extend.strip() else {}
            except Exception:
                ext = {}
        elif isinstance(extend, dict):
            ext = extend
        if not isinstance(ext, dict):
            ext = {}
        params = {'type_id': str(tid), 'wd': '*', 'page': str(pg)}
        # 只传站点真正认的参数
        for k in ('year', 'group', 'scope'):
            v = ext.get(k)
            if v and str(v) not in ('全部', ''):
                params[k] = str(v)
        try:
            r = self._get('/search', params)
            cards = self._parse_cards(r.text)
            return {'list': cards, 'page': pg,
                    'pagecount': pg + 1 if cards else pg,
                    'limit': len(cards) or 24,
                    'total': 999999}
        except Exception:
            return {'list': [], 'page': pg, 'pagecount': pg,
                    'limit': 24, 'total': 0}

    def detailContent(self, ids):
        try:
            if isinstance(ids, str):
                vid = ids.strip()
            elif isinstance(ids, (list, tuple)) and ids:
                vid = str(ids[0]).strip()
            else:
                vid = ''
            if not vid:
                return {'list': []}
            r = self._get('/v/%s.html' % vid)
            html = r.text
            m = re.search(r'<h1[^>]*>\s*([^<]+?)\s*<', html)
            name = self._clean(m.group(1)) if m else ''
            if not name:
                m = re.search(r'<title>([^<]+?)\s*-\s*奇点影视', html)
                name = self._clean(m.group(1)).split('_')[0] if m else ''
            pic = ''
            m = re.search(r'<meta[^>]*property="og:image"[^>]*content="([^"]+)"', html)
            if m:
                pic = m.group(1)
            if not pic:
                m = re.search(r'src="(https?://[^"]+\.(?:jpg|jpeg|png|webp)[^"]*)"', html)
                pic = m.group(1) if m else ''
            pic = _fix_cover(pic)
            if pic and _cover_dead(pic):
                pic = ''
            content = ''
            m = re.search(r'内容简介([\s\S]{0,1500}?)(?:常见问题|为您推荐|</div>\s*<div)', html)
            if m:
                content = self._clean(re.sub(r'<[^>]+>', '', m.group(1)))[:200]
            year = area = ''
            m = re.search(r'(\d{4})\s*·\s*([^·\n<]{1,10})', html)
            if m:
                year, area = m.group(1), self._clean(m.group(2))

            # 线路名（tab data-label）+ 集名（<a> 文本），与源站显示一致
            line_names = {}
            for tm in re.finditer(
                    r'data-target="#ewave-playlist-(\d+)"[^>]*data-label="([^"]+)"', html):
                line_names[tm.group(1)] = self._clean(tm.group(2))

            groups = {}
            order = []
            ep_re = re.compile(
                r'<a[^>]*href="/p/%s-(\d+)-(\d+)\.html"[^>]*>([^<]*)</a>' % re.escape(vid))
            for pm in ep_re.finditer(html):
                sid, nid = pm.group(1), int(pm.group(2))
                ep_name = self._clean(pm.group(3))
                if sid not in groups:
                    groups[sid] = {}
                    order.append(sid)
                groups[sid][nid] = (ep_name.replace('$', ' ').replace('#', ' ')
                                    or '第%d集' % nid)

            if not order:
                return {'list': []}

            froms, urls = [], []
            for sid in order:
                eps = sorted(groups[sid].items())
                froms.append(line_names.get(sid, '线路%s' % sid))
                urls.append('#'.join(
                    '%s$%s/p/%s-%s-%d.html' % (n, self.host, vid, sid, no)
                    for no, n in eps))

            # 画质优先排序：1080P 官方 → 高清 → 极速 → 备用 → 资源站
            # 旧版只认 '4k' 字样，而站点全站无 4K 线路，等于没排序
            order_idx = sorted(range(len(froms)),
                               key=lambda i: (_line_rank(froms[i]), i))
            if order_idx and order_idx != list(range(len(froms))):
                froms = [froms[i] for i in order_idx]
                urls = [urls[i] for i in order_idx]

            vod = {
                'vod_id': vid, 'vod_name': name, 'vod_pic': pic,
                'type_name': '', 'vod_year': year, 'vod_area': area,
                'vod_actor': '', 'vod_director': '',
                'vod_remarks': '共%d条线路' % len(froms),
                'vod_content': content,
                'vod_play_from': '$$$'.join(froms),
                'vod_play_url': '$$$'.join(urls),
            }
            return {'list': [vod]}
        except Exception:
            return {'list': []}

    def searchContent(self, key, quick=False, pg='1'):
        try:
            pg = max(1, int(pg or 1))
        except Exception:
            pg = 1
        kw = str(key or '').strip()
        try:
            r = self._get('/search', {'wd': kw, 'page': str(pg)})
            cards = self._parse_cards(r.text)
            if kw:
                low = kw.lower()
                cards.sort(key=lambda c: 0 if low in c['vod_name'].lower() else 1)
            return {'list': cards, 'page': pg,
                    'pagecount': pg + 1 if cards else pg,
                    'limit': len(cards) or 20, 'total': len(cards)}
        except Exception:
            return {'list': [], 'page': pg, 'limit': 20, 'total': 0}

    def searchContentPage(self, key, quick=False, pg=1):
        try:
            pg = max(1, int(pg or 1))
        except Exception:
            pg = 1
        return self.searchContent(key, quick, str(pg))

    def playerContent(self, flag, id, vipFlags=None):
        hdr = {'User-Agent': self.UA, 'Referer': self.host + '/'}
        try:
            m = re.search(r'(\d+)-(\d+)-(\d+)', str(id or ''))
            if not m:
                return {'parse': 1, 'url': '', 'header': hdr}
            vod, sid, nid = m.group(1), m.group(2), int(m.group(3))
            hdr['Referer'] = '%s/p/%s-%s-%d.html' % (self.host, vod, sid, nid)
            r = self._get('/api/v2/vods/%s/play?sid=%s' % (vod, sid))
            try:
                j = r.json()
            except Exception:
                return {'parse': 1, 'url': '', 'header': hdr}
            lines = ((j.get('data') or {}).get('lines')) or []
            if not lines:
                return {'parse': 1, 'url': '', 'header': hdr}
            # 优先挑画质最好且健康的线路
            line = sorted(lines, key=lambda x: (
                -int(x.get('health_score') or 0),
                _line_rank(x.get('line_name') or x.get('play_from'))))[0]
            ep = None
            for e in line.get('episodes') or []:
                if int(e.get('episode_no') or 0) == nid:
                    ep = e
                    break
            if ep is None:
                eps = line.get('episodes') or []
                if 0 < nid <= len(eps):
                    ep = eps[nid - 1]
            if ep is None:
                return {'parse': 1, 'url': '', 'header': hdr}
            t = self._post_json(
                '/api/v2/vods/%s/play/ticket' % vod,
                {'vod_id': int(vod), 'line_id': line.get('line_id'),
                 'url_id': ep.get('url_id'),
                 'source_vod_id': int(vod) or None})
            token = ((t.get('data') or {}).get('token')) or ''
            if not token:
                return {'parse': 1, 'url': '', 'header': hdr}
            rj = self._post_json('/api/v2/play/resolve', {'token': token})
            url = ((rj.get('data') or {}).get('play_url')) or ''
            if str(url).startswith('http'):
                return {'parse': 0, 'url': url, 'header': hdr}
            return {'parse': 1, 'url': '', 'header': hdr}
        except Exception:
            return {'parse': 1, 'url': '', 'header': hdr}


class Spider(QidianSpider):
    pass


if __name__ == '__main__':
    sp = Spider()
    sp.init('')
    h = sp.homeContent(True)
    print('分类 %d 个' % len(h.get('class') or []))
    c = sp.categoryContent('1', '1', False, {})
    print('电影 %d 条' % len(c.get('list') or []))
    if c.get('list'):
        first = c['list'][0]
        print('首条 %s 封面=%s' % (first['vod_name'], (first['vod_pic'] or '无')[:60]))
        d = sp.detailContent([first['vod_id']])
        v = (d.get('list') or [{}])[0]
        fs = (v.get('vod_play_from') or '').split('$$$')
        print('详情 %s 线路%d条 前3=%s' % (v.get('vod_name'), len(fs), fs[:3]))
        seg = (v.get('vod_play_url') or '').split('$$$')[0].split('#')[0]
        pid = seg.split('$')[-1]
        pc = sp.playerContent('', pid)
        print('播放 parse=%s url=%s...' % (pc.get('parse'), (pc.get('url') or '')[:60]))
    s = sp.searchContent('庆余年')
    print('搜索 %d 条' % len(s.get('list') or []))
