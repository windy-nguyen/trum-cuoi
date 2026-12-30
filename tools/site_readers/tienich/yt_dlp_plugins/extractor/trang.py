"""Extra page reader for yt-dlp: finds the video on pages that yt-dlp cannot read by itself, and the pictures of a post.

It only answers to addresses written as "trang:<address of the page>". The app writes them that way
(see tools/youtube_engine.py) for Douyin, Xiaohongshu, Kuaishou, Threads, Instagram posts, Rumble Shorts, The Guardian and Vietnamese news sites, or
when a page could not be read. So it has no part in downloads from YouTube, Facebook and every other
site that yt-dlp knows. All it uses is what the page shows to anyone who opens it without an account.
"""

import contextlib
import json
import re
import urllib.parse

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError, UnsupportedError, extract_attributes, float_or_none, int_or_none, unescapeHTML

PHONE = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
    "Accept-Language": "zh-CN,zh;q=0.9,vi;q=0.8,en;q=0.7",
}
COMPUTER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "vi,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}


def _walk(node):
    """Every dict inside a JSON value, the outer ones first."""
    queue = [node]
    for item in queue:  # grows while it is read
        if isinstance(item, dict):
            yield item
            queue.extend(item.values())
        elif isinstance(item, list):
            queue.extend(item)


def _dig(node, *path):
    """node[a][b]..., or None as soon as something is missing."""
    for key in path:
        try:
            node = node[key]
        except (KeyError, IndexError, TypeError):
            return None
    return node


def _seconds(milliseconds):
    return float_or_none(milliseconds, scale=1000) or None


def _title(*texts):
    for text in texts:
        words = re.sub(r"\[话题\]", "", str(text or ""))  # Xiaohongshu writes tags as #word[话题]#
        words = " ".join(re.sub(r"(#[^#\s]+)#", r"\1 ", words).split())
        if words:
            return words[:200]
    return None


def _picture(address):
    """A picture in the shape of a video file. The app knows it by this format_id (tools/youtube_engine.py)."""
    kind = re.search(r"[=_]dst-(\w+)", address) or re.search(r"\.(\w+)(?:\?|$)", address)  # "..._n.png?stp=dst-jpg_e35" is a JPEG
    ext = next((x for x in ("png", "webp", "heic", "gif") if kind and kind[1].startswith(x)), "jpg")
    return [{"url": address, "format_id": "picture", "ext": ext}]


class TrangIE(InfoExtractor):
    IE_NAME = "trang"
    IE_DESC = False
    _VALID_URL = r"trang:(?P<url>https?://\S+)"

    def _real_extract(self, url):
        page_url = self._match_valid_url(url).group("url")
        host = "." + (urllib.parse.urlparse(page_url).hostname or "").lower()
        for names, read in (
            ((".douyin.com", ".iesdouyin.com"), self._douyin),
            ((".xiaohongshu.com", ".xhslink.com", ".rednote.com"), self._xiaohongshu),
            ((".kuaishou.com", ".gifshow.com", ".chenzhongtech.com"), self._kuaishou),
            ((".threads.com", ".threads.net"), self._threads),
            ((".instagram.com",), self._instagram),
            ((".rumble.com",), self._rumble),
            ((".theguardian.com",), self._guardian),
        ):
            if host.endswith(names):
                return read(page_url)
        return self._article(page_url)

    # ---- helpers

    def _open(self, url, headers):
        page, answer = self._download_webpage_handle(url, None, headers=headers, note="Reading the page")
        return page, answer.url

    def _open_until(self, good, url, headers):
        """The page as soon as good(page, address) finds something in it. These sites answer with an empty
        page now and then, or for a while after many visits: ask once more, then leave them alone."""
        for pause in (2, 0):
            page, final_url = self._open(url, headers)
            result = good(page, final_url)
            if result:
                return result, final_url
            if pause:
                self._sleep(pause, None)
        raise ExtractorError("The page came back empty: Too Many Requests", expected=True)

    def _state(self, page, name):
        """The JSON that a page keeps in a script: window.<name> = {...}"""
        found = re.search(rf"{name}\s*=\s*(?={{)", page)
        if not found:
            return None
        text = page[found.end():].partition("</script>")[0]
        try:
            return json.JSONDecoder().raw_decode(re.sub(r"(?<=[:\[,])\s*undefined(?=\s*[,}\]])", "null", text))[0]
        except ValueError:
            return None

    def _no_video(self):
        return ExtractorError("There is no video in this post", expected=True)

    def _gone(self):
        return ExtractorError("This clip is no longer available", expected=True)

    # ---- sites

    def _douyin(self, page_url):
        number = r"(?:/(?:video|note|slides)/|modal_id=|aweme_id=|item_ids=)(\d{15,})"
        found = re.search(number, page_url)
        if not found and not re.match(r"https?://v\.", page_url):  # a profile, a search...
            raise UnsupportedError(page_url)

        def read(page, address):
            nonlocal found
            found = found or re.search(number, address)
            if not found:  # a short link to a profile or a live
                raise UnsupportedError(page_url)
            return self._state(page, r"window\._ROUTER_DATA")

        state, _ = self._open_until(read, f"https://www.iesdouyin.com/share/video/{found.group(1)}/" if found else page_url, PHONE)
        clip = found.group(1)
        post = next((x for x in _walk(state) if str(x.get("aweme_id")) == clip and x.get("video")), None)
        if post is None:
            raise self._gone()
        address = _dig(post, "video", "play_addr", "url_list", 0)
        if post.get("images") or not address:
            raise self._no_video()
        author = _dig(post, "author", "nickname")
        return {
            "id": clip,
            "title": _title(post.get("desc"), f"Video của {author or 'Douyin'}"),
            "uploader": author,
            "duration": _seconds(_dig(post, "video", "duration")),
            "thumbnail": _dig(post, "video", "cover", "url_list", 0),
            "webpage_url": f"https://www.douyin.com/video/{clip}",
            "url": address,
            "ext": "mp4",
            "http_headers": PHONE,
        }

    def _xiaohongshu(self, page_url):
        note_id = r"/(?:item|explore|profile/\w+)/([0-9a-f]{24})"
        state, final_url = self._open_until(lambda page, _: self._state(page, r"window\.__INITIAL_STATE__"), page_url, PHONE)
        found = re.search(note_id, final_url) or re.search(note_id, page_url)
        if not found:
            raise UnsupportedError(page_url)
        number = found.group(1)
        notes = [x for x in _walk(state) if number in (x.get("noteId"), x.get("id")) and x.get("type")]
        if not notes:
            raise self._gone()
        note = next((x for x in notes if _dig(x, "video", "media", "stream")), None)
        if note is None:
            raise self._no_video()
        video, formats, length = note["video"], [], None
        for codec, streams in video["media"]["stream"].items():
            for stream in streams or []:
                address = stream.get("masterUrl") or _dig(stream, "backupUrls", 0)
                if not address:
                    continue
                length = length or _seconds(stream.get("duration"))
                formats.append({
                    "url": address,
                    "format_id": f"{codec}-{stream.get('streamType', len(formats))}",
                    "ext": "mp4",
                    "vcodec": codec,
                    "acodec": stream.get("audioCodec") or "aac",
                    "width": int_or_none(stream.get("width")),
                    "height": int_or_none(stream.get("height")),
                    "fps": int_or_none(stream.get("fps")),
                    "tbr": float_or_none(stream.get("avgBitrate"), scale=1000),
                    "filesize": int_or_none(stream.get("size")),
                })
        key = _dig(video, "consumer", "originVideoKey")
        if key:  # the file as it was uploaded: often 1080p while the streams are 720p
            address = f"https://sns-video-bd.xhscdn.com/{key}"
            answer = self._request_webpage(address, number, note="Checking the original file", errnote=False, fatal=False)
            if answer:
                size = _dig(json.loads(video["mediaV2"]), "video") if isinstance(video.get("mediaV2"), str) else None
                formats.append({
                    "url": address,
                    "format_id": "original",
                    "ext": "mp4",
                    "width": int_or_none(_dig(size, "width")),
                    "height": int_or_none(_dig(size, "height")),
                    "filesize": int_or_none(answer.headers.get("Content-Length")),
                })
                answer.close()
        if not formats:
            raise self._no_video()
        author = _dig(note, "user", "nickName") or _dig(note, "user", "nickname")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(final_url).query)
        keep = {k: query[k][0] for k in ("xsec_token", "xsec_source") if query.get(k)}
        return {
            "id": number,
            "title": _title(note.get("title"), note.get("desc"), f"Video của {author or 'Xiaohongshu'}"),
            "uploader": author,
            "duration": length,
            "thumbnail": _dig(note, "cover", "url") or _dig(note, "imageList", 0, "url"),
            "webpage_url": f"https://www.xiaohongshu.com/explore/{number}" + (f"?{urllib.parse.urlencode(keep)}" if keep else ""),
            "formats": formats,
            "http_headers": PHONE,
        }

    def _kuaishou(self, page_url):
        found = re.search(r"/(?:short-video|fw/photo|photo)/(\w{10,})", page_url)
        address = f"https://v.m.chenzhongtech.com/fw/photo/{found.group(1)}" if found else page_url
        state, final_url = self._open_until(lambda page, _: self._state(page, r"window\.INIT_STATE"), address, PHONE)
        found = found or re.search(r"/(?:short-video|fw/photo|photo)/(\w{10,})", final_url)
        if not found:
            raise UnsupportedError(page_url)
        posts = [x["photo"] for x in _walk(state) if _dig(x, "photo", "mainMvUrls") is not None]
        # Should the page also hold other clips: `share_info` says which one is which
        code = lambda x: (re.search(r"photoId=(\w+)", str(x.get("share_info"))) or [None, None])[1]
        post = next((x for x in posts if code(x) is None or found.group(1) in (code(x), str(x.get("photoId")))), None)
        if post is None:
            raise self._gone()
        address = _dig(post, "mainMvUrls", 0, "url")
        if not address or post.get("singlePicture") or re.search(r"ATLAS|PICTURE", str(post.get("photoType"))):
            raise self._no_video()
        formats = []
        for group in _dig(post, "manifest", "adaptationSet") or []:
            for part in group.get("representation") or []:
                if part.get("url"):
                    formats.append({
                        "url": part["url"],
                        "format_id": str(part.get("qualityType") or part.get("id") or len(formats)),
                        "ext": "mp4",
                        "vcodec": part.get("videoCodec"),
                        "width": int_or_none(part.get("width")),
                        "height": int_or_none(part.get("height")),
                        "fps": int_or_none(part.get("frameRate")),
                        "tbr": int_or_none(part.get("avgBitrate")),
                        "filesize": int_or_none(part.get("fileSize")),
                    })
        author = post.get("userName")
        return {
            "id": found.group(1),
            "title": _title(post.get("caption"), f"Video của {author or 'Kuaishou'}"),
            "uploader": author,
            "duration": _seconds(post.get("duration")),
            "thumbnail": _dig(post, "coverUrls", 0, "url"),
            "webpage_url": f"https://www.kuaishou.com/short-video/{found.group(1)}",
            "formats": formats or [{"url": address, "format_id": "main", "ext": "mp4"}],
            "http_headers": PHONE,
        }

    def _threads(self, page_url):
        page, final_url = self._open(page_url, COMPUTER)
        found = re.search(r"/(?:post|t)/([\w-]{8,})", final_url) or re.search(r"/(?:post|t)/([\w-]{8,})", page_url)
        if not found:
            raise UnsupportedError(page_url)
        code, posts = found.group(1), []
        for script in re.findall(r"<script[^>]+type=[\"']application/json[\"'][^>]*>(.*?)</script>", page, re.S):
            if f'"{code}"' in script and '"video_versions"' in script:
                try:
                    posts += [x for x in _walk(json.loads(script)) if x.get("code") == code and "video_versions" in x]
                except ValueError:
                    continue
        if not posts:
            raise self._gone() if "video_versions" not in page else UnsupportedError(page_url)
        # What the post shows, else what the post that it quotes shows. Pictures of its own do not keep us from the video of that one
        plays = lambda x: x.get("video_versions")
        shows = lambda x: plays(x) or (not x.get("carousel_media") and _dig(x, "image_versions2", "candidates", 0, "url"))  # one of several has its own picture
        parts = []
        for post in posts:
            parts = [x for x in post.get("carousel_media") or [post] if shows(x)]
            if not parts:
                parts = [x for x in _walk(post) if shows(x)]
            elif not any(map(plays, parts)):
                parts += [x for x in _walk(post) if plays(x)]
            if parts:
                break
        if not parts:
            raise self._no_video()
        author = _dig(post, "user", "username")
        title = _title(_dig(post, "caption", "text"), f"Bài của {author or 'Threads'}")
        address = f"https://www.threads.com/@{author}/post/{code}" if author else final_url
        entries, seen = [], set()
        for part in parts:
            picture = _dig(part, "image_versions2", "candidates", 0, "url")  # the largest one stands first
            files = {urllib.parse.urlparse(x["url"]).path: x["url"] for x in part.get("video_versions") or [{"url": picture}] if x.get("url")}
            if not files or seen & set(files):
                continue
            seen |= set(files)
            formats = [{"url": x, "format_id": f"mp4-{i}", "ext": "mp4", "width": int_or_none(part.get("original_width")),
                        "height": int_or_none(part.get("original_height"))} for i, x in enumerate(files.values())] if part.get("video_versions") else _picture(picture)
            if part.get("video_dash_manifest"):
                sizes = self._parse_xml(part["video_dash_manifest"], code, fatal=False)
                formats += self._parse_mpd_formats(sizes, mpd_id="dash") if sizes is not None else []
            entries.append({
                "id": f"{code}_{len(entries) + 1}" if len(parts) > 1 else code,
                "title": title,
                "uploader": author,
                "duration": float_or_none(part.get("video_duration")),
                "thumbnail": picture,
                "webpage_url": address,
                "formats": formats,
            })
        if len(entries) == 1:
            return entries[0]
        return self.playlist_result(entries, code, title, webpage_url=address)

    def _instagram(self, page_url):
        """A post of videos, pictures or both. yt-dlp finds all of it, but has no use for a picture."""
        from yt_dlp.extractor.instagram import InstagramIE  # not above: without it the other sites still work

        if not InstagramIE.suitable(page_url):  # instagram.com/share/p/... leads to the post
            page_url = self._open(page_url, COMPUTER)[1]
        if not InstagramIE.suitable(page_url):
            raise UnsupportedError(page_url)
        reader, kinds = InstagramIE(self._downloader), []
        read = reader._extract_product_media

        def look(media):
            kinds.append(media.get("media_type"))  # 1 is a picture, 2 a video
            return read(media)

        reader._extract_product_media, reader.raise_no_formats = look, lambda *_, **__: None
        post = reader.extract(page_url)
        # A video can come without its file. It also has a picture, but nobody wants its cover in the place of it
        parts = [x for x, kind in zip(post.get("entries") or [post], kinds) if x.get("formats") or (x.get("thumbnails") and kind != 2)]
        if not parts:
            raise ExtractorError("Instagram shows this video to registered users only", expected=True)
        code = post["id"]
        title, address = _title(post.get("description"), f"Bài của {post.get('channel') or 'Instagram'}"), f"https://www.instagram.com/p/{code}/"
        for n, part in enumerate(parts, 1):
            part.update({
                "id": f"{code}_{n}" if len(parts) > 1 else code,
                "title": title,
                "webpage_url": address,
                "formats": part.get("formats") or _picture(part["thumbnails"][-1]["url"]),  # the best one stands last
            })
        if len(parts) == 1:
            return parts[0]
        return self.playlist_result(parts, code, title, webpage_url=address)

    def _rumble(self, page_url):
        """A vertical clip ("Shorts"). Its page also holds the next clips of the feed, others every time."""
        page, final_url = self._open(page_url, COMPUTER)
        found = re.search(r"/shorts/(v\w+)", final_url)
        if not found:
            raise UnsupportedError(page_url)
        code, clip = found.group(1), None
        for script in re.findall(r"<script[^>]+type=[\"']?application/json[\"']?[^>]*>(.*?)</script>", page, re.S):
            if f'"{code}"' in script and '"videos"' in script:
                with contextlib.suppress(ValueError):
                    clip = clip or next((x for x in _walk(json.loads(script)) if x.get("permalink_id") == code and x.get("videos")), None)
        if clip is None:
            raise self._gone()
        width, height = int_or_none(clip.get("video_width")), int_or_none(clip.get("video_height"))
        formats = []
        for file in clip["videos"]:
            side = int_or_none(file.get("res"))
            if not side or file.get("type") != "mp4" or not file.get("url"):
                continue
            share = side / min(width, height) if width and height else 0
            formats.append({
                "url": file["url"],
                "format_id": f"mp4-{side}",
                "ext": "mp4",
                "width": round(width * share) if share else None,
                "height": round(height * share) if share else None,
                "tbr": int_or_none(file.get("bitrate_kbps")),
            })
        if not formats:
            raise UnsupportedError(page_url)
        author = _dig(clip, "by", "name")
        return {
            "id": code,
            "title": _title(clip.get("title"), f"Video của {author or 'Rumble'}"),
            "uploader": author,
            "duration": int_or_none(clip.get("duration")),
            "thumbnail": clip.get("thumb"),
            "webpage_url": f"https://rumble.com/shorts/{code}",
            "formats": formats,
        }

    def _guardian(self, page_url):
        """The Guardian turns yt-dlp away, but not a program that says its own name. Its older videos stand in a <video>
        with several files, the newer ones as addresses in the page, and some are only on YouTube."""
        page, final_url = self._open(page_url, {"User-Agent": "TrumCuoi"})
        text = unescapeHTML(page).replace("\\/", "/")
        groups = [re.findall(r'<source[^>]+src="([^"]+)"', unescapeHTML(x)) for x in re.findall(r"<video\b.*?</video>", page, re.S)]
        groups = [files for files in groups if any(re.search(r"\.mp4|\.m3u8|format=video/mp4$", x) for x in files)]
        for master in dict.fromkeys(re.findall(r"https://uploads\.guim\.co\.uk/[^\s\"'<>\\]+?\.m3u8", text)):
            stem = master.removesuffix(".m3u8")
            groups.append([master, *dict.fromkeys(re.findall(re.escape(stem) + r"_\d+[wh][^\s\"'<>\\]*?\.mp4", text))])
        title = _title(self._og_search_title(page, default=None), self._html_extract_title(page, default=None))
        entries = []
        for files in groups:
            name = re.sub(r"[_-](?:desk|720|16x9)$", "", urllib.parse.unquote(urllib.parse.urlparse(next((x for x in files if x.endswith(".m3u8")), files[0])).path.rpartition("/")[2].rpartition(".")[0]))
            name = re.sub(r".*--(?=[0-9a-f]{8}-)", "", name) or "video"
            formats = []
            for i, address in enumerate(files):
                if address.endswith(".m3u8"):
                    found = self._extract_m3u8_formats(address, name, "mp4", m3u8_id="hls", fatal=False)
                    for x in found:
                        if not x.get("height") and (x.get("tbr") or 0) > 800:  # up to 2014 the list does not say how large they are
                            x.update(width=1024, height=576)
                    formats += found
                elif re.search(r"\.mp4$|format=video/mp4$", address):
                    size = re.search(r"_(\d+)([wh])[^/]*$", address)
                    wide = {"width": int(size[1])} if size and size[2] == "w" else {"height": int(size[1])} if size else {"width": 1280, "height": 720} if "-720.mp4" in address else {"width": 640, "height": 360}
                    formats.append({"url": address, "format_id": f"mp4-{i}", "ext": "mp4", **wide})
            if formats and all(x["id"] != name for x in entries):
                entries.append({
                    "id": name,
                    "title": title,
                    "uploader": "The Guardian",
                    "thumbnail": self._og_search_thumbnail(page, default=None),
                    "webpage_url": final_url,
                    "formats": formats,
                })
        for code in dict.fromkeys(re.findall(r'"assetId":\s*"([\w-]{11})"', text)):
            entries.append(self.url_result(f"https://www.youtube.com/watch?v={code}", "Youtube", code, title))
        if not entries:
            raise self._no_video()
        return entries[0] if len(entries) == 1 else self.playlist_result(entries, entries[0]["id"], title, webpage_url=final_url)

    def _article(self, page_url):
        """News sites built with the same system (Tuổi Trẻ, Thanh Niên, Người Lao Động, VTV...), then any other page."""
        page, final_url = self._open(page_url, COMPUTER)
        files = {}
        for tag in re.findall(r"<[a-z]+\s[^<>]*\btype=[\"']VideoStream[\"'][^<>]*>", page):
            about = extract_attributes(tag)
            address = about.get("data-vid") or ""
            if not address and about.get("data-src"):  # a player with the name of the file in its address
                query = urllib.parse.parse_qs(urllib.parse.urlparse(unescapeHTML(about["data-src"])).query)
                name = re.sub(r"^[a-z]+/", "", (query.get("vid") or [""])[0])
                address = urllib.parse.urljoin(about["data-src"], "/" + name) if name else ""
            address = re.sub(r"^(?://|(?!https?://))", "https://", address.strip()) if address.strip() else ""
            if re.search(r"\.(?:mp4|m3u8)$", urllib.parse.urlparse(address).path):
                files.setdefault(address, about.get("data-thumb"))
        if not files:  # any other page: its only video address, if there is exactly one
            text = unescapeHTML(page).replace("\\/", "/").replace("\\u002F", "/").replace("\\u0026", "&")
            found = re.findall(r"(?:https?:)?//[^\s\"'<>\\]+?\.(?:mp4|m3u8)(?:\?[^\s\"'<>\\]*)?(?=[\"'<\s\\])", text)
            files = {urllib.parse.urljoin(final_url, x): None for x in found if not re.search(r"\.gif\.mp4|/ads?/|thumb|preview", x)}
            if len(files) != 1:
                raise UnsupportedError(page_url)
        visitor = {"Referer": final_url, "User-Agent": COMPUTER["User-Agent"]}
        first = next(iter(files))
        files = {x: thumb for x, thumb in files.items() if self._is_valid_url(x, None, headers=visitor)}
        if not files:  # the address is on the page, but only the player of the site may open it
            self._request_webpage(first, None, headers=visitor)  # says so if the file is gone or the network is down
            raise ExtractorError("This site keeps its videos from download tools (HTTP Error 403)", expected=True)
        title = _title(self._og_search_title(page, default=None), self._html_extract_title(page, default=None), final_url)
        picture = self._og_search_thumbnail(page, default=None)
        entries = []
        for address, thumb in files.items():
            name = urllib.parse.unquote(urllib.parse.urlparse(address).path.rpartition("/")[2].rpartition(".")[0])
            number = re.search(r"\d{6,}$", name)
            entry = {
                "id": number.group() if number else (name or "video"),
                "title": title,
                "uploader": re.sub(r"^www\.", "", urllib.parse.urlparse(page_url).hostname or ""),
                "thumbnail": thumb or picture,
                "webpage_url": final_url,
                "http_headers": visitor,
            }
            if any(x["id"] == entry["id"] for x in entries):  # /1/index.m3u8 and /2/index.m3u8
                entry["id"] += f"_{len(entries) + 1}"
            if address.partition("?")[0].endswith(".m3u8"):
                entry["formats"] = self._extract_m3u8_formats(address, entry["id"], "mp4", headers=visitor)
            else:
                entry.update(url=address, ext="mp4")
            entries.append(entry)
        if len(entries) == 1:
            return entries[0]
        return self.playlist_result(entries, entries[0]["id"], title, webpage_url=final_url)
