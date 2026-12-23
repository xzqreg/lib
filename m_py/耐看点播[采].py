# -*- coding: utf-8 -*-
"""
耐看点播 nkdvd.cc · TVBox / FongMi / hipy PY 源

2026-12-23 修复：
  1. 播放源错误（核心）：/player/api.php 返回的 data.url 有两种加密方式，
     data.urlmode==1 用旧算法（md5("test") XOR + 分段重排），
     data.urlmode==2 用新算法（自定义 62 字符表 Decode2），旧代码只认 mode 1，
     导致 mode 2 的线路（ffm3u8 等）解不出来 / 解错。
  2. 线路名错位：原来把 "选择播放源" 当成第一个线路名，且按 sid 排序，
     现在按详情页 tab 顺序（data-dropdown-value）与面板顺序一一配对。
  3. 集数混入"立即播放"按钮/重复链接：现在只解析 module-play-list-content 里的
     module-play-list-link。
  4. 补默认参数 / getDependence / searchContentPage / destroy，兼容安卓 4 壳。
"""
import re
import json
import base64
import hashlib
import urllib.parse

import requests

try:
    from base.spider import Spider as BaseSpider
except Exception:
    class BaseSpider(object):
        def getDependence(self):
            return []

        def destroy(self):
            return None


# urlmode==2 的自定义字符表（来自播放页 JS Decode2）
_DECODE2_ALPHABET = "PXhw7UT1B0a9kQDKZsjIASmOezxYG4CHo5Jyfg2b8FLpEvRr3WtVnlqMidu6cN"


class Spider(BaseSpider):
    def __init__(self, query_params=None, t4_api=None, *args, **kwargs):
        try:
            super(Spider, self).__init__()
        except Exception:
            pass
        self.name = "耐看点播"
        self.host = "https://nkdvd.cc"
        self.limit = 40
        self.extend = ""
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0 Mobile Safari/537.36",
            "Referer": self.host + "/",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        self.classes = [
            {"type_id": "20", "type_name": "电影"},
            {"type_id": "21", "type_name": "剧集"},
            {"type_id": "22", "type_name": "动漫"},
            {"type_id": "23", "type_name": "综艺"},
            {"type_id": "24", "type_name": "纪录片"},
            {"type_id": "25", "type_name": "爽剧"},
        ]
        self.filters = {
            c["type_id"]: [
                {"key": "area", "name": "地区", "value": [{"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"}, {"n": "香港", "v": "香港"}, {"n": "台湾", "v": "台湾"}, {"n": "美国", "v": "美国"}, {"n": "韩国", "v": "韩国"}, {"n": "日本", "v": "日本"}, {"n": "泰国", "v": "泰国"}, {"n": "英国", "v": "英国"}]},
                {"key": "year", "name": "年份", "value": [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 2016, -1)]},
                {"key": "order", "name": "排序", "value": [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "评分", "v": "score"}]},
            ] for c in self.classes
        }

    def getName(self):
        return self.name

    def getDependence(self):
        return []

    def init(self, extend=""):
        self.extend = extend or ""
        try:
            ext = self._safe_dict(extend)
            host = str(ext.get("host") or ext.get("site") or "").strip()
            if host.startswith("http"):
                self.host = host.rstrip("/")
                self.headers["Referer"] = self.host + "/"
        except Exception:
            pass

    def destroy(self):
        return None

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

    def _get(self, url, referer=None):
        try:
            h = dict(self.headers)
            h["Referer"] = referer or self.host + "/"
            r = requests.get(url, headers=h, timeout=15, verify=False)
            r.encoding = r.apparent_encoding or "utf-8"
            return r.text
        except Exception as e:
            print("[%s] 错误: 请求失败 - %s" % (self.name, e))
            return ""

    def _fix(self, u):
        if not u:
            return ""
        if u.startswith("//"):
            return "https:" + u
        if u.startswith("/"):
            return self.host + u
        return u

    def _clean(self, t):
        return re.sub(r"<[^>]+>|\s+", " ", t or "").strip()

    def _attr(self, html, key):
        m = re.search(key + r'=["\']([^"\']+)', html or "", re.I)
        return m.group(1) if m else ""

    def _parse_list(self, html):
        videos, seen = [], set()
        if not html:
            return videos
        blocks = re.findall(r'<a[^>]+href=["\']/video/\d+\.html["\'][\s\S]*?</a>', html, re.I)
        if not blocks:
            blocks = re.findall(r'<a[^>]+href=["\'][^"\']*/video/\d+\.html["\'][\s\S]*?<img[\s\S]*?</a>', html, re.I)
        for b in blocks:
            try:
                m = re.search(r'/video/(\d+)\.html', b)
                if not m or m.group(1) in seen:
                    continue
                seen.add(m.group(1))
                img = re.search(r'<img[\s\S]*?>', b, re.I)
                img = img.group(0) if img else ""
                name = self._attr(b, "title") or self._attr(img, "alt") or self._clean("".join(re.findall(r'<div[^>]+class=["\'][^"\']*title[^"\']*["\'][^>]*>([\s\S]*?)</div>', b, re.I)))
                pic = self._fix(self._attr(img, "data-original") or self._attr(img, "data-src") or self._attr(img, "src"))
                remark = self._clean("".join(re.findall(r'<div[^>]+class=["\'][^"\']*note[^"\']*["\'][^>]*>([\s\S]*?)</div>', b, re.I)))
                if name:
                    videos.append({"vod_id": m.group(1), "vod_name": name, "vod_pic": pic, "vod_remarks": remark})
            except Exception:
                continue
        return videos

    def homeContent(self, filter=False):
        try:
            return {"class": self.classes, "list": self._parse_list(self._get(self.host + "/")), "filters": self.filters}
        except Exception as e:
            print("[%s] 错误: 首页获取失败 - %s" % (self.name, e))
            return {"class": self.classes, "list": [], "filters": self.filters}

    def homeVideoContent(self):
        try:
            return {"list": self._parse_list(self._get(self.host + "/"))}
        except Exception:
            return {"list": []}

    def categoryContent(self, tid="20", pg="1", filter=False, extend=None):
        try:
            pg = int(pg or 1)
            ext = self._safe_dict(extend)
            area = ext.get("area", "")
            year = ext.get("year", "")
            order = ext.get("order", "")
            if area or year or order:
                parts = ["id/%s" % tid]
                if area:
                    parts.append("area/" + urllib.parse.quote(str(area)))
                if year:
                    parts.append("year/" + urllib.parse.quote(str(year)))
                if order:
                    parts.append("by/" + urllib.parse.quote(str(order)))
                if pg > 1:
                    parts.append("page/%d" % pg)
                url = self.host + "/vodshow/" + "/".join(parts) + ".html"
            else:
                url = ("%s/type/%s.html" % (self.host, tid)) if pg == 1 else ("%s/vodshow/id/%s/page/%d.html" % (self.host, tid, pg))
            videos = self._parse_list(self._get(url))
            pagecount = pg + 1 if len(videos) >= 20 else pg
            return {"list": videos, "page": pg, "pagecount": min(pagecount, 999), "limit": self.limit, "total": min(pagecount, 999) * self.limit}
        except Exception as e:
            print("[%s] 错误: 分类爬取失败 - %s" % (self.name, e))
            return {"list": [], "page": 1, "pagecount": 1, "limit": self.limit, "total": 0}

    def detailContent(self, ids=None):
        res = {"list": []}
        for vid in self._safe_list(ids):
            try:
                vid = str(vid).strip()
                html = self._get("%s/video/%s.html" % (self.host, vid))
                if not html:
                    continue
                name = self._clean((re.search(r'<h1[^>]*>([\s\S]*?)</h1>', html, re.I) or re.search(r'<title>([\s\S]*?)(?:详情介绍|在线观看|-)', html, re.I) or ["", ""])[1])
                poster = re.search(r'<div[^>]+class=["\'][^"\']*module-info-poster[\s\S]*?<img[\s\S]*?>', html, re.I)
                poster = poster.group(0) if poster else ""
                pic = self._fix(self._attr(poster, "data-original") or self._attr(poster, "data-src") or self._attr(poster, "src"))
                content = self._clean((re.search(r'<div[^>]+class=["\'][^"\']*module-info-introduction-content[\s\S]*?>([\s\S]*?)</div>', html, re.I) or re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)', html, re.I) or ["", ""])[1])
                play_from, play_url = self._parse_detail_play(html, vid)
                print("[%s] 详情页提取到 %d 个播放源" % (self.name, len(play_from)))
                res["list"].append({"vod_id": vid, "vod_name": name, "vod_pic": pic, "vod_content": content, "vod_play_from": "$$$".join(play_from), "vod_play_url": "$$$".join(play_url)})
            except Exception as e:
                print("[%s] 错误: 详情解析失败 - %s" % (self.name, e))
                continue
        return res

    def _parse_detail_play(self, html, vid):
        """按页面 tab 顺序 + 面板顺序配对，只取 module-play-list-link。"""
        # 1) 线路标签：data-dropdown-value（如 BF/FF/YZ/RY/LZ）
        tabs = []
        for m in re.finditer(r'<div[^>]+data-dropdown-value=["\']([^"\']+)["\'][^>]*>([\s\S]*?)</div>', html, re.I):
            code = m.group(1).strip()
            body = m.group(2)
            sm = re.search(r'<span[^>]*>([\s\S]*?)</span>', body, re.I)
            label = self._clean(sm.group(1)) if sm else self._clean(body)
            tabs.append(label or code)

        # 2) 每个面板的剧集（module-play-list-content 块）
        panels = re.findall(r'<div[^>]+class=["\'][^"\']*module-play-list-content[^"\']*["\'][^>]*>([\s\S]*?)</div>', html, re.I)

        groups = []      # [(sid, [(idx, ep)])]
        seen_sids = set()
        for block in panels:
            links = re.findall(r'<a[^>]+href=["\']([^"\']*/player/' + re.escape(vid) + r'-(\d+)-(\d+)\.html)["\'][^>]*>([\s\S]*?)</a>', block, re.I)
            if not links:
                continue
            sid = links[0][1]
            if sid in seen_sids:
                continue
            seen_sids.add(sid)
            eps = []
            seen_idx = set()
            for href, s, idx, body in links:
                idx_i = int(idx)
                if idx_i in seen_idx:
                    continue
                seen_idx.add(idx_i)
                sm = re.search(r'<span[^>]*>([\s\S]*?)</span>', body, re.I)
                ep = self._clean(sm.group(1)) if sm else self._clean(body)
                eps.append((idx_i, ep or ("第%d集" % idx_i), href))
            eps.sort(key=lambda x: x[0])
            groups.append((sid, eps))

        # 3) 兜底：页面没有面板结构时，按所有 player 链接分组
        if not groups:
            by_sid = {}
            for m in re.finditer(r'<a[^>]+href=["\']([^"\']*/player/' + re.escape(vid) + r'-(\d+)-(\d+)\.html)["\'][^>]*>([\s\S]*?)</a>', html, re.I):
                href, sid, idx, body = m.group(1), m.group(2), int(m.group(3)), m.group(4)
                sm = re.search(r'<span[^>]*>([\s\S]*?)</span>', body, re.I)
                ep = self._clean(sm.group(1)) if sm else self._clean(body)
                if ep == "立即播放":
                    continue
                by_sid.setdefault(sid, {})
                if idx not in by_sid[sid]:
                    by_sid[sid][idx] = (ep or ("第%d集" % idx), href)
            for sid, d in by_sid.items():
                groups.append((sid, [(idx, d[idx][0], d[idx][1]) for idx in sorted(d)]))

        play_from, play_url = [], []
        for i, (sid, eps) in enumerate(groups):
            if i < len(tabs) and tabs[i]:
                label = tabs[i]
            else:
                label = "线路%s" % sid
            play_from.append(label)
            play_url.append("#".join("%s$%s" % (ep, self._fix(href)) for _, ep, href in eps))
        return play_from, play_url

    def searchContent(self, key="", quick=False, pg="1"):
        try:
            pg = int(pg or 1)
            q = urllib.parse.quote(key)
            url = ("%s/vodsearch/%s-------------.html" % (self.host, q)) if pg == 1 else ("%s/vodsearch/%s----------%d---.html" % (self.host, q, pg))
            return {"list": self._parse_list(self._get(url)), "page": pg, "pagecount": 99}
        except Exception as e:
            print("[%s] 错误: 搜索失败 - %s" % (self.name, e))
            return {"list": [], "page": 1, "pagecount": 1}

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

    # ------------------------------------------------------------ 播放地址解码
    def _decode_mode1(self, s):
        """data.urlmode==1：md5("test") XOR + 分段重排（旧算法）"""
        try:
            key = hashlib.md5(b"test").hexdigest()
            raw = base64.b64decode(s)
            code = "".join(chr(b ^ ord(key[i % len(key)])) for i, b in enumerate(raw))
            parts = base64.b64decode(code).decode("utf-8").split("/")
            a = json.loads(base64.b64decode(parts[0]).decode("utf-8"))
            b = json.loads(base64.b64decode(parts[1]).decode("utf-8"))
            mid = ""
            for i, x in enumerate(parts):
                if i not in (0, 1):
                    mid += x + ("" if i + 1 == len(parts) else "/")
            dec = base64.b64decode(mid + "===").decode("utf-8")
            return "".join(a[b.index(ch)] if ch in b else ch for ch in dec)
        except Exception as e:
            print("[%s] 错误: mode1 直链解码失败 - %s" % (self.name, e))
            return ""

    def _decode_mode2(self, s):
        """data.urlmode==2：atob 后按 62 字符自定义表每 3 字节取 1 字节映射。"""
        try:
            raw = base64.b64decode(s).decode("latin-1")
            out = []
            i = 1
            n = len(raw)
            alph = _DECODE2_ALPHABET
            while i < n:
                ch = raw[i]
                idx = alph.find(ch)
                if idx == -1:
                    out.append(ch)
                else:
                    out.append(alph[(idx + 59) % 62])
                i += 3
            return "".join(out)
        except Exception as e:
            print("[%s] 错误: mode2 直链解码失败 - %s" % (self.name, e))
            return ""

    def _decode_any(self, enc, mode):
        if not enc:
            return ""
        order = [self._decode_mode2, self._decode_mode1] if str(mode) == "2" else [self._decode_mode1, self._decode_mode2]
        for fn in order:
            try:
                real = fn(enc)
            except Exception:
                real = ""
            if real and real.startswith("http"):
                return real
        return ""

    def playerContent(self, flag="", id="", vipFlags=None):
        try:
            url = self._fix(id)
            if "/player/" in url:
                html = self._get(url, self.host + "/")
                m = re.search(r'player_aaaa\s*=\s*(\{[\s\S]*?\})\s*</script>', html)
                if m:
                    data = json.loads(m.group(1))
                    vid = data.get("url", "")
                    if data.get("encrypt") == "1":
                        vid = urllib.parse.unquote(vid)
                    elif data.get("encrypt") == "2":
                        vid = urllib.parse.unquote(base64.b64decode(vid).decode("utf-8"))
                    h = dict(self.headers)
                    h.update({
                        "Referer": self.host + "/player/?vid=" + urllib.parse.quote(vid, safe=""),
                        "Origin": self.host,
                        "X-Requested-With": "XMLHttpRequest",
                    })
                    r = requests.post(self.host + "/player/api.php", headers=h, data={"vid": vid}, timeout=15, verify=False)
                    j = r.json()
                    payload = j.get("data") or {}
                    enc = payload.get("url") or ""
                    mode = payload.get("urlmode", 0)
                    real = self._decode_any(enc, mode)
                    if real:
                        url = real
            print("[%s] 播放解析: %s -> %s..." % (self.name, flag, url[:80]))
            return {"parse": 0, "playUrl": "", "url": url, "header": {"User-Agent": self.headers["User-Agent"], "Referer": self.host + "/"}}
        except Exception as e:
            print("[%s] 错误: 播放解析失败 - %s" % (self.name, e))
            return {"parse": 1, "playUrl": "", "url": self._fix(id), "header": self.headers}

    def localProxy(self, params):
        return [404, "text/plain", ""]

    def isVideoFormat(self, url):
        return False

    def manualVideoCheck(self):
        return False
