# -*- coding: utf-8 -*-
"""奇点影视（qdys2.cc）· CatVod/TVBox Python Spider
适配安卓 4.x APK（Python 3.8 + requests 烧进 APK，无 bs4 依赖）

链路（实测验证）：
  列表/搜索 : GET  /search?type_id={tid}&wd=*&page={pg}   服务端渲染 HTML
  详情      : GET  /v/{id}.html                          服务端渲染 HTML
  播放      : GET  /api/v2/vods/{vod}/play?sid={sid}      → 线路+集列表
              POST /api/v2/vods/{vod}/play/ticket         → token
              POST /api/v2/play/resolve                   → m3u8 直链
  需带头 X-Requested-With: QDNavigation，且 Referer 必须同站
  （无 Referer 时服务端只回 SPA 壳，列表全空）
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

        def isVideoFormat(self, url):
            return False

        def manualVideoCheck(self):
            return False

        def destroy(self):
            pass

        def localProxy(self, param):
            return None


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

    CLASS_FILTERS = {
        '1': ['喜剧', '爱情', '恐怖', '动作', '科幻', '剧情', '战争', '警匪', '犯罪',
              '动画', '奇幻', '武侠', '冒险', '枪战', '悬疑', '惊悚', '经典', '青春',
              '文艺', '微电影', '古装', '历史', '运动', '农村', '儿童', '网络电影'],
        '2': ['国产剧', '欧美剧', '香港剧', '韩国剧', '台湾剧', '日本剧', '海外剧',
              '泰国剧', '剧情', '爱情', '喜剧', '悬疑', '犯罪', '古装', '动作',
              '奇幻', '惊悚', '家庭', '历史'],
    }
    AREA_FILTERS = ['大陆', '香港', '台湾', '美国', '韩国', '日本', '泰国', '英国']
    YEARS = [str(y) for y in range(2026, 2016, -1)]

    def __init__(self):
        self.host = self.HOST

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
        pass

    def init(self, extend=''):
        try:
            if isinstance(extend, dict):
                base = str(extend.get('base') or '').strip().rstrip('/')
                if base.startswith('http'):
                    self.host = base
                return
            if isinstance(extend, str) and extend.strip().startswith('{'):
                cfg = json.loads(extend)
                base = str(cfg.get('base') or '').strip().rstrip('/')
                if base.startswith('http'):
                    self.host = base
        except Exception:
            pass

    def _session(self):
        s = requests.Session()
        s.headers.update({
            'User-Agent': self.UA,
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'X-Requested-With': 'QDNavigation',
            # 无 Referer 时服务端只回 SPA 壳（22KB），带同站 Referer 才渲染 SSR 列表（333KB）
            'Referer': self.host + '/',
        })
        return s

    def _get(self, path, params=None):
        s = getattr(self, '_sess', None)
        if s is None:
            s = self._sess = self._session()
        r = s.get(self.host + path, params=params, timeout=15)
        return r

    def _post_json(self, path, body):
        s = getattr(self, '_sess', None)
        if s is None:
            s = self._sess = self._session()
        r = s.post(self.host + path, json=body,
                   headers={'Content-Type': 'application/json',
                            'Origin': self.host,
                            'Referer': self.host + '/'}, timeout=15)
        try:
            return r.json()
        except Exception:
            return {}

    @staticmethod
    def _clean(t):
        return re.sub(r'\s+', ' ', str(t or '')).strip()

    # ---------- 列表解析 ----------
    def _parse_cards(self, html):
        """搜索/分类 SSR HTML → 卡片列表。海报取卡片前最近的 img src。"""
        if not html:
            return []
        cards = []
        anchor_re = re.compile(
            r'<a href="/v/(\d+)-[^"]*"[^>]*data-search-preview[^>]*>.*?'
            r'<h3[^>]*>([^<]+)</h3>.*?'
            r'<p class="movie-text-fit-single[^"]*">([^<]*)</p>',
            re.S)
        src_re = re.compile(r'src="(https?://[^"]+)"')
        for m in anchor_re.finditer(html):
            vod_id, title, meta = m.group(1), self._clean(m.group(2)), self._clean(m.group(3))
            pre = html[:m.start()]
            imgs = src_re.findall(pre)
            pic = imgs[-1] if imgs else ''
            tail = html[m.end():m.end() + 900]
            actors = ''
            am = re.search(r'<p class="search-card-actors">([^<]*)</p>', tail)
            if am:
                actors = self._clean(am.group(1))
            area = ''
            am = re.search(r'<span class="movie-meta-chip">([^<]*)</span>', tail)
            if am:
                area = self._clean(am.group(1))
            remark = ''
            rm = re.search(r'<span class="movie-poster-label search-card-remarks">([^<]*)</span>', tail)
            if rm:
                remark = self._clean(rm.group(1))
            if vod_id and title:
                cards.append({
                    'vod_id': vod_id, 'vod_name': title,
                    'vod_pic': pic, 'vod_remarks': remark or meta,
                    'vod_year': (meta.split('·')[0] or '').strip(),
                    'vod_area': area, 'vod_actor': actors,
                })
        return cards

    # ---------- TVBox 方法 ----------
    def homeContent(self, filter=False):
        filters = {}
        if filter:
            def opts(vals):
                return [{'n': v, 'v': v} for v in vals]
            for c in self.CLASSES:
                tid = c['type_id']
                items = []
                if tid in self.CLASS_FILTERS:
                    items.append({'key': 'class', 'name': '类型', 'value': opts(self.CLASS_FILTERS[tid])})
                items.append({'key': 'area', 'name': '地区', 'value': opts(self.AREA_FILTERS)})
                items.append({'key': 'year', 'name': '年份', 'value': opts(self.YEARS)})
                filters[tid] = items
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
        params = {'type_id': str(tid), 'wd': '*', 'page': str(pg)}
        for k in ('class', 'area', 'year'):
            v = ext.get(k)
            if v and str(v) not in ('全部', ''):
                params[k] = str(v)
        try:
            r = self._get('/search', params)
            cards = self._parse_cards(r.text)
            return {'list': cards, 'page': pg,
                    'pagecount': max(pg + 1, 9999) if cards else pg,
                    'limit': len(cards) or 72, 'total': 767149 if not cards else pg * 72 + len(cards)}
        except Exception:
            return {'list': [], 'page': pg, 'pagecount': pg,
                    'limit': 72, 'total': 0}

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
            for tm in re.finditer(r'data-target="#ewave-playlist-(\d+)"[^>]*data-label="([^"]+)"', html):
                line_names[tm.group(1)] = self._clean(tm.group(2))
            froms, urls = [], []
            groups = {}
            order = []
            for pm in re.finditer(
                    r'<a[^>]*href="/p/%s-(\d+)-(\d+)\.html"[^>]*>([^<]*)</a>' % vid, html):
                sid, nid, ep_name = pm.group(1), pm.group(2), self._clean(pm.group(3))
                if sid not in groups:
                    groups[sid] = {}
                    order.append(sid)
                groups[sid][int(nid)] = ep_name.replace('$', ' ').replace('#', ' ') or '第%d集' % int(nid)
            for sid in order:
                eps = sorted(groups[sid].items())
                froms.append(line_names.get(sid, '线路%s' % sid))
                urls.append('#'.join('%s$%s/p/%s-%s-%d.html' % (n, self.host, vid, sid, no)
                                     for no, n in eps))
            # 4K 线路提前：名字含 4K 的排最前，其余保持原顺序
            idx4k = [i for i, n in enumerate(froms) if '4k' in n.lower()]
            idx_rest = [i for i, n in enumerate(froms) if '4k' not in n.lower()]
            if idx4k and idx4k != [0]:
                pick = idx4k + idx_rest
                froms = [froms[i] for i in pick]
                urls = [urls[i] for i in pick]
            if not froms:
                return {'list': []}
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
                    'pagecount': max(pg + 1, 2) if cards else pg,
                    'limit': len(cards) or 20, 'total': len(cards)}
        except Exception:
            return {'list': [], 'page': pg, 'limit': 20, 'total': 0}

    def searchContentPage(self, key, quick=False, pg=1):
        return self.searchContent(key, quick, str(max(1, int(pg or 1))))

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
            line = lines[0]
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
        d = sp.detailContent([c['list'][0]['vod_id']])
        v = (d.get('list') or [{}])[0]
        print('详情 %s 线路=%s' % (v.get('vod_name'), (v.get('vod_play_from') or '')[:20]))
        seg = (v.get('vod_play_url') or '').split('$$$')[0].split('#')[0]
        pid = seg.split('$')[-1]
        pc = sp.playerContent('', pid)
        print('播放 parse=%s url=%s...' % (pc.get('parse'), (pc.get('url') or '')[:60]))
    s = sp.searchContent('庆余年')
    print('搜索 %d 条' % len(s.get('list') or []))
