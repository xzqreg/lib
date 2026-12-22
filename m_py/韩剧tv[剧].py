# -*- coding: utf-8 -*-
"""
@header({
  searchable: 1,
  filterable: 1,
  quickSearch: 1,
  title: '韩剧TV',
  lang: 'hipy'
})
"""
"""
韩剧TV  hanju-1.com  TVBox / FongMi / hipy PY 源

站点结构（2026-12 实测）：
  首页            /                       卡片 div.content-card
  分类列表        /nf-show/{tid}.html      筛选 /nf-show/{tid}/area/xx/year/xx/class/xx/lang/xx/by/time/page/N.html
  详情            /nf-detail/{vid}.html    JSON-LD + 播放列表 ul.nav + div.listitem
  播放            /nf-play/{vid}-{sid}-{idx}.html   内嵌 var player_aaaa={...}（encrypt=0）
  搜索            /index.php/ajax/suggest?mid=1&wd=xx&limit=NN   JSON（站点 /vodsearch.html 有滑块验证，不能用）
  列表 JSON       /index.php/ajax/data?mid=1&tid=xx&page=N&limit=NN（不支持筛选/排序，仅作兜底）

安卓 4.x 兼容（参考 4kys.py）：
  - 文件头带 @header({...}) 元信息块，lang: 'hipy'
  - class Spider 继承 base.spider.Spider，ImportError 时用同签名空壳兜底
  - 补 getDependence() / searchContentPage() / destroy()
  - __init__ 吸收 query_params / t4_api 等额外参数，避免 TypeError
  - extend 兼容 JSON 字符串（安卓传 str，桌面传 dict）
  - getDependence 返回 []（APK 已烧进 requests，不让壳去 pip 装）
  - 只用 requests + 标准库，Python 3.8 语法
"""
import json
import re

import requests
from urllib.parse import quote
from urllib.parse import unquote

try:
    from base.spider import Spider as BaseSpider
except Exception:
    class BaseSpider(object):
        def getDependence(self):
            return []

        def searchContentPage(self, key, pg="1"):
            return self.searchContent(key, False, pg)

        def destroy(self):
            return None


class Spider(BaseSpider):

    HOST = "https://hanju-1.com"
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
    PAGE_SIZE = 24
    MAX_PAGECOUNT = 999
    SEARCH_LIMIT = 100         # suggest 接口一次取多少条（不分页，本地切片）
    SEARCH_PAGE = 20

    # 线路 code → 显示名（player_aaaa.from）
    FROM_NAME = {
        "bfzym3u8": "蓝光源1",
        "dyttm3u8": "蓝光源2",
        "jjm3u8": "蓝光源3",
    }

    # 年份选项
    YEARS = [str(y) for y in range(2026, 1999, -1)]

    AREAS = ["大陆", "韩国", "香港", "台湾", "美国", "法国", "英国", "日本",
             "德国", "泰国", "印度", "意大利", "西班牙", "加拿大", "其他"]
    LANGS1 = ["国语", "英语", "粤语", "闽南语", "韩语", "日语", "法语", "德语", "其它"]
    LANGS = ["国语", "英语", "粤语", "闽南语", "韩语", "日语", "其它"]
    CLASS_TV = ["古装", "战争", "青春", "偶像", "喜剧", "家庭", "犯罪", "动作",
                "奇幻", "剧情", "历史", "经典", "乡村", "情景", "商战", "网剧", "其他"]
    CLASS_ZONGYI = ["选秀", "情感", "访谈", "播报", "旅游", "音乐", "美食", "纪实",
                    "曲艺", "生活", "游戏互动", "财经", "求职"]
    CLASS_DONG = ["情感", "科幻", "热血", "推理", "搞笑", "冒险", "萝莉", "校园", "动作",
                  "机战", "运动", "战争", "少年", "少女", "社会", "原创", "亲子", "益智", "励志", "其他"]

    # 主分类 → 子分类（子分类 id 直接当 type_id 用）
    SUBS = {
        "1": [("1", "全部"), ("6", "动作片"), ("7", "喜剧片"), ("8", "爱情片"),
              ("9", "科幻片"), ("10", "恐怖片"), ("11", "剧情片"), ("12", "战争片"),
              ("19", "动画片")],
        "2": [("2", "全部"), ("15", "日韩剧"), ("13", "国产剧"), ("14", "港台剧"),
              ("16", "欧美剧"), ("37", "泰国剧"), ("23", "短剧"), ("38", "纪录片")],
        "3": [("3", "全部"), ("25", "日韩综艺"), ("24", "大陆综艺"),
              ("26", "港台综艺"), ("27", "欧美综艺")],
        "4": [("4", "全部"), ("29", "日韩动漫"), ("28", "国产动漫"),
              ("30", "港台动漫"), ("31", "欧美动漫"), ("39", "AI漫剧")],
        "23": [("23", "全部"), ("15", "日韩剧"), ("13", "国产剧"), ("14", "港台剧"),
               ("16", "欧美剧"), ("37", "泰国剧"), ("23", "短剧"), ("38", "纪录片")],
        "38": [("38", "全部"), ("15", "日韩剧"), ("13", "国产剧"), ("14", "港台剧"),
               ("16", "欧美剧"), ("37", "泰国剧"), ("23", "短剧"), ("38", "纪录片")],
        "39": [("39", "全部"), ("29", "日韩动漫"), ("28", "国产动漫"),
               ("30", "港台动漫"), ("31", "欧美动漫"), ("39", "AI漫剧")],
        "15": [("15", "全部"), ("15", "日韩剧"), ("13", "国产剧"), ("14", "港台剧"),
               ("16", "欧美剧"), ("37", "泰国剧"), ("23", "短剧"), ("38", "纪录片")],
    }

    CLASSES = [
        {"type_id": "15", "type_name": "日韩剧"},
        {"type_id": "1", "type_name": "电影"},
        {"type_id": "2", "type_name": "电视剧"},
        {"type_id": "3", "type_name": "综艺"},
        {"type_id": "4", "type_name": "动漫"},
        {"type_id": "23", "type_name": "短剧"},
        {"type_id": "38", "type_name": "纪录片"},
        {"type_id": "39", "type_name": "AI漫剧"},
    ]

    SORTS = [("", "默认"), ("time", "最新"), ("hits", "最热"), ("score", "评分")]

    # 壳的实例化方式不统一：有的 Spider()、有的 Spider(extend)、有的 Spider(query_params, api)
    # 所以 __init__ 必须吃掉所有参数，真正的配置放在 init() 里做。
    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        # 壳的实例化方式不统一：Spider() / Spider(extend) / Spider(query_params, t4_api)
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self.host = self.HOST
        self.headers = {
            "User-Agent": self.UA,
            "Referer": self.HOST + "/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        self.session = requests.Session()
        self.session.headers.update(self.headers)
        self.extend = ""
        self.img_proxy = False
        for a in (query_params, t4_api):
            if isinstance(a, str) and a.strip():
                self.extend = a
                break
            if isinstance(a, dict) and a:
                self.extend = a
                break

    def init(self, extend=""):
        if extend:
            self.extend = extend
        # extend 允许三种写法：空 / 纯域名URL / JSON字符串或dict
        raw = self.extend
        if isinstance(raw, str):
            s = raw.strip()
            if s.startswith("http") and "{" not in s:
                self.host = s.rstrip("/")
                self.headers["Referer"] = self.host + "/"
                self.session.headers.update(self.headers)
                return
        ext = self._safe_dict(self.extend)
        self.img_proxy = bool(ext.get("imgProxy") or ext.get("img_proxy"))
        host = str(ext.get("host") or ext.get("site") or "").strip()
        if host.startswith("http"):
            self.host = host.rstrip("/")
            self.headers["Referer"] = self.host + "/"
            self.session.headers.update(self.headers)

    def getName(self):
        return "韩剧TV"

    def getDependence(self):
        """APK 已烧进 requests，不需要下载额外依赖。"""
        return []

    def destroy(self):
        try:
            self.session.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _safe_dict(v):
        if v is None:
            return {}
        if isinstance(v, dict):
            return v
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return {}
            try:
                d = json.loads(s)
                return d if isinstance(d, dict) else {}
            except Exception:
                return {}
        return {}

    @staticmethod
    def _safe_list(v):
        if v is None:
            return []
        if isinstance(v, list):
            return v
        if isinstance(v, tuple):
            return list(v)
        if isinstance(v, str):
            return [v] if v.strip() else []
        return [str(v)]

    @staticmethod
    def _clean(s):
        if not s:
            return ""
        s = re.sub(r"<[^>]+>", "", str(s))
        s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
        s = s.replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">")
        return re.sub(r"\s+", " ", s).strip()

    def _get(self, url, **kw):
        kw.setdefault("timeout", 15)
        try:
            r = self.session.get(url, **kw)
        except requests.exceptions.SSLError:
            # 安卓4 的 OpenSSL 证书链偶尔校验失败，降级跳过校验再试
            kw["verify"] = False
            r = self.session.get(url, **kw)
        r.encoding = "utf-8"
        return r

    # ------------------------------------------------------------ 筛选项
    def _sub_options(self, tid):
        subs = self.SUBS.get(str(tid)) or [("", "全部")]
        return [{"n": n, "v": v} for v, n in subs]

    def _class_options(self, tid):
        tid = str(tid)
        if tid in ("1", "6", "7", "8", "9", "10", "11", "12", "19"):
            return []
        if tid in ("3", "24", "25", "26", "27"):
            names = self.CLASS_ZONGYI
        elif tid in ("4", "28", "29", "30", "31", "39"):
            names = self.CLASS_DONG
        else:
            names = self.CLASS_TV
        return [{"n": n, "v": n} for n in names]

    def _filter_options(self, key, tid):
        if key == "type":
            return self._sub_options(tid)
        if key == "area":
            return [{"n": n, "v": n} for n in self.AREAS]
        if key == "year":
            return [{"n": y, "v": y} for y in self.YEARS]
        if key == "class":
            return self._class_options(tid)
        if key == "lang":
            names = self.LANGS1 if str(tid) in ("1", "6", "7", "8", "9", "10", "11", "12", "19") else self.LANGS
            return [{"n": n, "v": n} for n in names]
        if key == "sort":
            return [{"n": n, "v": v} for v, n in self.SORTS]
        return []

    def _filter_keys_for(self, tid):
        tid = str(tid)
        if tid in ("1", "6", "7", "8", "9", "10", "11", "12", "19"):
            return ["type", "area", "year", "lang", "sort"]
        return ["type", "year", "class", "lang", "sort"]

    def _build_filter_objects(self, tid):
        name_map = {"type": "类型", "area": "地区", "year": "年份",
                    "class": "剧情", "lang": "语言", "sort": "排序"}
        out = []
        for k in self._filter_keys_for(tid):
            opts = [{"n": "全部", "v": ""}] + self._filter_options(k, tid) if k != "sort" else self._filter_options(k, tid)
            out.append({"key": k, "name": name_map[k], "value": opts})
        return out

    def _build_filters_dict(self, tid):
        out = {}
        for k in self._filter_keys_for(tid):
            opts = [{"n": "全部", "v": ""}] + self._filter_options(k, tid) if k != "sort" else self._filter_options(k, tid)
            out[k] = opts
        return out

    # ------------------------------------------------------------ 首页
    def homeContent(self, filter=False):
        classes = [dict(c) for c in self.CLASSES]
        filters = {}
        try:
            for c in classes:
                filters[c["type_id"]] = self._build_filter_objects(c["type_id"])
        except Exception:
            filters = {}
        result = {"class": classes, "filters": filters}
        try:
            result["list"] = self.homeVideoContent().get("list", [])
        except Exception:
            result["list"] = []
        return result

    def homeVideoContent(self):
        try:
            r = self._get(self.host + "/")
            videos = self._parse_cards(r.text)
            if not videos:
                videos = self._api_list("1", 1, 30)
            return {"list": videos[:60]}
        except Exception:
            return {"list": []}

    # ------------------------------------------------------------ 分类
    def categoryContent(self, tid="1", pg="1", filter=False, extend=None):
        tid = str(tid or "1")
        try:
            pg_num = int(pg or 1)
        except Exception:
            pg_num = 1
        if pg_num < 1:
            pg_num = 1
        ext = self._safe_dict(extend)

        # type 筛选 = 切到子分类 id
        real_tid = str(ext.get("type") or "").strip() or tid
        if not re.match(r"^\d+$", real_tid):
            real_tid = tid

        segs = []
        area = str(ext.get("area") or "").strip()
        year = str(ext.get("year") or "").strip()
        cls = str(ext.get("class") or "").strip()
        lang = str(ext.get("lang") or "").strip()
        by = str(ext.get("sort") or "").strip()
        if area:
            segs.append("area/" + quote(area, safe=""))
        if year:
            segs.append("year/" + quote(year, safe=""))
        if cls:
            segs.append("class/" + quote(cls, safe=""))
        if lang:
            segs.append("lang/" + quote(lang, safe=""))
        if by in ("time", "hits", "score"):
            segs.append("by/" + by)
        if pg_num > 1:
            segs.append("page/%d" % pg_num)

        path = "/nf-show/%s" % real_tid
        if segs:
            path += "/" + "/".join(segs)
        url = self.host + path + ".html"

        videos = []
        try:
            r = self._get(url)
            if r.status_code == 200:
                videos = self._parse_cards(r.text)
            if not videos and pg_num == 1 and not segs:
                videos = self._api_list(real_tid, pg_num, self.PAGE_SIZE)
        except Exception:
            videos = []

        if len(videos) >= 20:
            pagecount = min(pg_num + 1, self.MAX_PAGECOUNT)
        else:
            pagecount = pg_num if videos else 1

        return {
            "list": videos,
            "page": pg_num,
            "pagecount": pagecount,
            "limit": self.PAGE_SIZE,
            "total": pagecount * self.PAGE_SIZE,
            "filters": self._safe_filters(tid),
        }

    def _safe_filters(self, tid):
        try:
            return self._build_filters_dict(tid)
        except Exception:
            return {}

    # ------------------------------------------------------------ 详情
    def detailContent(self, ids=None):
        ids = self._safe_list(ids)
        if not ids:
            return {"list": []}
        vod_id = str(ids[0]).split("|")[0].strip()
        if not re.match(r"^\d+$", vod_id):
            m = re.search(r"(\d+)", vod_id)
            if not m:
                return {"list": []}
            vod_id = m.group(1)

        try:
            r = self._get("%s/nf-detail/%s.html" % (self.host, vod_id))
            html = r.text
        except Exception:
            return {"list": []}

        name = pic = year = area = lang = actor = director = desc = remarks = ""
        # JSON-LD 优先
        m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        if m:
            try:
                data = json.loads(m.group(1))
                graph = data.get("@graph") or []
                for g in graph:
                    if g.get("@type") in ("TVSeries", "Movie", "CreativeWork"):
                        name = g.get("name") or name
                        pic = g.get("image") or pic
                        desc = g.get("description") or desc
                        acts = g.get("actor") or []
                        if isinstance(acts, list):
                            actor = ",".join([a.get("name", "") for a in acts if isinstance(a, dict)])
                        dirs = g.get("director") or []
                        if isinstance(dirs, list):
                            director = ",".join([d.get("name", "") for d in dirs if isinstance(d, dict)])
                        break
            except Exception:
                pass

        if not name:
            m = re.search(r'<h1 class="title">([^<]+)</h1>', html)
            if m:
                name = self._clean(m.group(1))
        if not pic:
            m = re.search(r'data-original="([^"]+)"', html) or re.search(r'<img[^>]+src="([^"]+)"', html)
            if m:
                pic = m.group(1)
        if pic and pic.startswith("//"):
            pic = "https:" + pic
        if pic and pic.startswith("/"):
            pic = self.host + pic

        tags = re.findall(r'<a class="tag" href="([^"]*)">([^<]+)</a>', html)
        genre = ""
        for href, txt in tags:
            txt = self._clean(txt)
            if re.match(r"^(19|20)\d\d$", txt):
                year = year or txt
            elif not genre:
                genre = txt
        if genre and not area:
            area = genre
        m = re.search(r'<div class="director text-overflow"><div class="name">主演:</div>(.*?)</div>', html, re.S)
        if m and not actor:
            actor = self._clean(m.group(1))
        m = re.search(r'<div class="director text-overflow"><div class="name">导演:</div>(.*?)</div>', html, re.S)
        if m and not director:
            director = self._clean(m.group(1))
        m = re.search(r'<div class="director text-overflow"><div class="name">更新:</div>(.*?)</div>', html, re.S)
        if m:
            upd = self._clean(m.group(1))
            md = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", upd)
            remarks = ("%s月%s日更新" % (md.group(2), md.group(3))) if md else upd[:12]
        m = re.search(r'<div class="item-top">([^<]+)</div><div class="item-bottom">语言</div>', html)
        if m:
            lang = self._clean(m.group(1))
        m = re.search(r'<div class="item-top"><span[^>]*></span><div class="score">([^<]+)</div>', html)
        if m:
            score = self._clean(m.group(1))
            if score and score not in ("0.0", "0"):
                desc = ("评分:%s  " % score) + desc
        # 页面简介优先（JSON-LD 的 description 多为 SEO 套话）
        m = re.search(r'wrapper_more_text">(?:<label[^>]*></label>)?(.*?)</div></div></div>', html, re.S)
        if m:
            intro = self._clean(m.group(1))
            if intro:
                desc = intro

        play_from, play_url = self._parse_playlist(html, vod_id)

        return {"list": [{
            "vod_id": vod_id,
            "vod_name": name or ("影片" + vod_id),
            "vod_pic": self._pic(pic),
            "vod_year": year,
            "vod_area": area,
            "vod_lang": lang,
            "vod_actor": actor,
            "vod_director": director,
            "vod_remarks": remarks,
            "vod_content": desc,
            "vod_play_from": play_from,
            "vod_play_url": play_url,
        }]}

    def _parse_playlist(self, html, vod_id):
        """按详情页导航顺序分组集数：/nf-play/{vid}-{sid}-{idx}.html"""
        # sid → 显示名（导航 li 的顺序就是线路顺序）
        label_map = {}
        order = []
        for m in re.finditer(r'href="#playlist(\d+)"[^>]*class="[^"]*swiper-slide-text[^"]*">([^<]+)', html):
            sid = m.group(1)
            label = self._clean(re.sub(r'<[^>]+>', "", m.group(2)))
            label_map[sid] = label
            if sid not in order:
                order.append(sid)

        groups = {}
        seq = []
        pat = re.compile(r'<div class="listitem">\s*<a href="/nf-play/' + re.escape(vod_id) + r'-(\d+)-(\d+)\.html"[^>]*>(.*?)</a>', re.S)
        for m in pat.finditer(html):
            sid, idx, ep = m.group(1), int(m.group(2)), self._clean(m.group(3))
            if sid not in groups:
                groups[sid] = []
                if sid not in seq:
                    seq.append(sid)
            groups[sid].append((idx, ep or ("第%d集" % idx)))

        # 兜底：任何形式的播放链接
        if not groups:
            for m in re.finditer(r'/nf-play/' + re.escape(vod_id) + r'-(\d+)-(\d+)\.html', html):
                sid, idx = m.group(1), int(m.group(2))
                if sid not in groups:
                    groups[sid] = []
                    if sid not in seq:
                        seq.append(sid)
                groups[sid].append((idx, "第%d集" % idx))

        if not order:
            order = list(seq)
        for sid in seq:
            if sid not in order:
                order.append(sid)

        froms, urls = [], []
        for sid in order:
            eps = groups.get(sid) or []
            if not eps:
                continue
            eps.sort(key=lambda x: x[0])
            seen = set()
            items = []
            for idx, ep in eps:
                if idx in seen:
                    continue
                seen.add(idx)
                items.append("%s$%s|%s|%d" % (ep, vod_id, sid, idx))
            label = label_map.get(sid) or self.FROM_NAME.get(sid) or ("线路" + sid)
            froms.append(label)
            urls.append("#".join(items))
        return "$$$".join(froms), "$$$".join(urls)

    # ------------------------------------------------------------ 搜索
    def searchContent(self, key="", quick=False, pg="1"):
        key = (key or "").strip()
        if not key:
            return {"list": []}
        try:
            pg_num = int(pg or 1)
        except Exception:
            pg_num = 1
        if pg_num < 1:
            pg_num = 1

        all_items = []
        try:
            r = self._get(self.host + "/index.php/ajax/suggest",
                          params={"mid": 1, "wd": key, "limit": self.SEARCH_LIMIT},
                          headers={"X-Requested-With": "XMLHttpRequest"})
            data = r.json()
            for it in (data.get("list") or []):
                vid = str(it.get("id") or "").strip()
                if not vid:
                    continue
                pic = it.get("pic") or ""
                if pic.startswith("//"):
                    pic = "https:" + pic
                all_items.append({
                    "vod_id": vid,
                    "vod_name": it.get("name") or "",
                    "vod_pic": self._pic(pic),
                    "vod_remarks": "",
                })
        except Exception:
            all_items = []

        # suggest 无真实分页：本地按 20 条切片
        start = (pg_num - 1) * self.SEARCH_PAGE
        items = all_items[start:start + self.SEARCH_PAGE]
        pagecount = (len(all_items) + self.SEARCH_PAGE - 1) // self.SEARCH_PAGE
        if pagecount < 1:
            pagecount = 1
        return {"list": items, "page": pg_num, "pagecount": pagecount}

    def searchContentPage(self, *args, **kwargs):
        """安卓 base.Spider 的搜索分页入口，不同壳调用参数个数不一致。"""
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

    # ------------------------------------------------------------ 播放
    def playerContent(self, flag="", id="", vipFlags=None):
        header = {"User-Agent": self.UA, "Referer": self.host + "/"}
        raw = str(id or "").strip()
        if not raw:
            return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "空 id"}

        parts = raw.split("|")
        vod_id = parts[0].strip()
        if not re.match(r"^\d+$", vod_id):
            m = re.search(r"(\d+)", vod_id)
            if not m:
                return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": "id 格式错误"}
            vod_id = m.group(1)
        sid = parts[1].strip() if len(parts) > 1 else "1"
        idx = parts[2].strip() if len(parts) > 2 else "1"

        cand = [(sid, idx)]
        # 换线路兜底：同一集在其他 sid 上再试
        for other in ("1", "2", "3"):
            if other != sid:
                cand.append((other, idx))

        last_err = ""
        for s_id, s_idx in cand:
            try:
                url = self._play_url(vod_id, s_id, s_idx)
            except Exception as e:
                last_err = str(e)[:60]
                url = ""
            if url:
                return {"parse": 0, "playUrl": "", "url": url, "header": header}

        return {"parse": 1, "playUrl": "", "url": "", "header": header, "msg": last_err or "未取到播放地址"}

    def _play_url(self, vod_id, sid, idx):
        page = "%s/nf-play/%s-%s-%s.html" % (self.host, vod_id, sid, idx)
        r = self._get(page)
        if r.status_code != 200:
            return ""
        m = re.search(r'var\s+player_aaaa\s*=\s*(\{.*?\})\s*</script>', r.text, re.S)
        if not m:
            return ""
        try:
            data = json.loads(m.group(1))
        except Exception:
            return ""
        url = (data.get("url") or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        if url.startswith("\\/"):
            url = url.replace("\\/", "/")
        if not url.startswith("http"):
            return ""
        if data.get("encrypt") and str(data.get("encrypt")) not in ("0", "false", "False"):
            # encrypt=1 的线路本站未出现，按播放页交给壳解析
            return ""
        return url

    # ------------------------------------------------------------ 解析
    def _parse_cards(self, html):
        """列表/首页卡片解析：href 在 content-card 外面，必须按 <a> 整块解析，
        不能按 content-card 切块（会错位一格，把下一部的 id 配给当前标题）。"""
        videos, seen = [], set()
        # 主策略：每个 <a href="/nf-detail/ID.html"> ... </a> 是一张卡片
        pat = re.compile(r'<a\s+href="/nf-detail/(\d+)\.html"[^>]*>(.*?)</a>', re.S)
        for m in pat.finditer(html):
            vid = m.group(1)
            if vid in seen:
                continue
            body = m.group(2)
            if 'content-card' not in body and 'card-info' not in body:
                continue
            nm = (re.search(r'<div class="card-info"><div><div class="title">([^<]*)</div>', body)
                  or re.search(r'<div class="title">([^<]*)</div>', body)
                  or re.search(r'alt="([^"]+?)封面图"', body)
                  or re.search(r'title="([^"]+)"', body))
            if not nm:
                continue
            pic = re.search(r'<img[^>]+src="([^"]+)"', body)
            rem = re.search(r'<div class="role">([^<]*)</div>', body)
            seen.add(vid)
            videos.append({
                "vod_id": vid,
                "vod_name": self._clean(nm.group(1)),
                "vod_pic": self._pic(pic.group(1) if pic else ""),
                "vod_remarks": self._clean(rem.group(1)) if rem else "",
            })

        # 兜底：老式结构，id 和标题在同一个 a 内
        if not videos:
            for m in re.finditer(r'<a[^>]+href="/nf-detail/(\d+)\.html"[^>]*>(.*?)</a>', html, re.S):
                vid = m.group(1)
                if vid in seen:
                    continue
                body = m.group(2)
                nm = (re.search(r'<div class="title">([^<]*)</div>', body)
                      or re.search(r'alt="([^"]+?)封面图"', body)
                      or re.search(r'title="([^"]+)"', body))
                if not nm:
                    continue
                pic = re.search(r'<img[^>]+src="([^"]+)"', body)
                seen.add(vid)
                videos.append({
                    "vod_id": vid,
                    "vod_name": self._clean(nm.group(1)),
                    "vod_pic": self._pic(pic.group(1) if pic else ""),
                    "vod_remarks": "",
                })
        return videos

    def _api_list(self, tid, pg, limit):
        """JSON 兜底列表（不支持筛选/排序）"""
        try:
            r = self._get(self.host + "/index.php/ajax/data",
                          params={"mid": 1, "tid": str(tid), "page": str(pg), "limit": str(limit)},
                          headers={"X-Requested-With": "XMLHttpRequest"})
            data = r.json()
        except Exception:
            return []
        out = []
        for it in (data.get("list") or []):
            vid = str(it.get("vod_id") or "")
            if not vid:
                continue
            pic = it.get("vod_pic") or ""
            if pic.startswith("//"):
                pic = "https:" + pic
            out.append({
                "vod_id": vid,
                "vod_name": it.get("vod_name") or "",
                "vod_pic": self._pic(pic),
                "vod_remarks": it.get("vod_remarks") or "",
            })
        return out

    # ------------------------------------------------------------ 其它
    def localProxy(self, param):
        """图片代理：壳自己下载图片解不了 webp 时，由 Python 取回后原样返回。
        返回值必须是 [status, content_type, body, headers]，body 在下标 2。"""
        try:
            p = param
            if isinstance(p, str):
                s = p.strip()
                if s.startswith("{"):
                    p = self._safe_dict(s)
                else:
                    p = self._qs_dict(s)
            if not isinstance(p, dict):
                p = {}
            url = str(p.get("url") or p.get("u") or "").strip()
            if not url:
                return [404, "text/plain", "", {}]
            if "%" in url and "://" not in url:
                url = unquote(url)
            elif url.count("%") > 3:
                url = unquote(url)
            if url.startswith("//"):
                url = "https:" + url
            if not url.startswith("http"):
                return [404, "text/plain", "", {}]
            r = self.session.get(url, timeout=15, headers={
                "User-Agent": "okhttp/3.12.0",
                "Referer": self.host + "/",
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
            })
            body = r.content or b""
            if not body:
                return [404, "text/plain", "", {}]
            sniff = self._sniff_img(body)
            ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            # 只认真正的图片字节，HTML/错误页一律 404（否则壳会把 HTML 当封面渲染）
            if not sniff and not ctype.startswith("image/"):
                return [404, "text/plain", "", {}]
            return [200, sniff or ctype or "image/jpeg", body, {}]
        except Exception:
            return [404, "text/plain", "", {}]

    @staticmethod
    def _qs_dict(s):
        out = {}
        s = (s or "").lstrip("?")
        for kv in s.split("&"):
            if not kv:
                continue
            if "=" in kv:
                k, v = kv.split("=", 1)
                out[unquote(k)] = unquote(v)
            else:
                out[unquote(kv)] = ""
        return out

    @staticmethod
    def _sniff_img(b):
        if not b:
            return ""
        if b[:3] == b"\xff\xd8\xff":
            return "image/jpeg"
        if b[:8] == b"\x89PNG\r\n\x1a\n":
            return "image/png"
        if b[:6] in (b"GIF87a", b"GIF89a"):
            return "image/gif"
        if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
            return "image/webp"
        return ""

    def _pic(self, url):
        """imgProxy 打开时把封面转成壳代理地址（旧设备解不了 webp 时用）"""
        url = (url or "").strip()
        if not self.img_proxy or not url.startswith("http"):
            return url
        try:
            base = self.getProxyUrl(False)
        except Exception:
            base = ""
        if not base:
            return url
        sep = "&" if "?" in base else "?"
        return base + sep + "url=" + quote(url, safe="") + "&type=img"

    def isVideoFormat(self, url):
        u = str(url or "").lower()
        return ".m3u8" in u or ".mp4" in u

    def manualVideoCheck(self):
        return False


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sp = Spider()
    sp.init("")
    try:
        hc = sp.homeContent(True)
        print("0. home classes:", [c["type_name"] for c in hc["class"]])
        print("0b. filters[1] 是 list:", isinstance(hc["filters"]["1"], list))
        hv = sp.homeVideoContent()
        print("1. homeVideoContent:", len(hv.get("list", [])), hv.get("list", [{}])[0].get("vod_name"))
        res = sp.categoryContent("15", "1", True, {"year": "2026"})
        print("2. category p1:", len(res["list"]), "pagecount:", res["pagecount"],
              "| filters 是 dict:", isinstance(res["filters"], dict))
        print("2b. first:", res["list"][0] if res["list"] else None)
        res2 = sp.categoryContent("15", "2", True, '{"year":"2026"}')
        print("3. category p2(JSON extend):", len(res2["list"]), res2["list"][0]["vod_name"] if res2["list"] else None)
        print("3b. category extend=None:", len(sp.categoryContent("1", "1", True, None)["list"]))
        print("3c. category 子类 type 筛选:", len(sp.categoryContent("2", "1", True, {"type": "13"})["list"]))
        det = sp.detailContent(["174477"])
        v = det["list"][0] if det["list"] else {}
        print("4. detail:", v.get("vod_name"), "|", v.get("vod_play_from"))
        print("4b. 集数:", [len(x.split("#")) for x in (v.get("vod_play_url") or "").split("$$$")])
        print("5. detail ids=str:", len(sp.detailContent("174477")["list"]))
        se = sp.searchContent("碰撞")
        print("6. search:", len(se["list"]), se["list"][0] if se["list"] else None)
        pid = ""
        if v.get("vod_play_url"):
            first = v["vod_play_url"].split("$$$")[0].split("#")[0]
            pid = first.split("$")[1] if "$" in first else ""
        pr = sp.playerContent("", pid)
        print("7. player parse:", pr.get("parse"), pr.get("url"))
        print("8. localProxy:", sp.localProxy({}))
    finally:
        sp.destroy()
