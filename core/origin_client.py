import http.cookiejar
import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Optional
from Crypto.Cipher import AES

from config import ALLOWED_QUALITIES, DEFAULT_COURSE_ID, DEFAULT_QUALITY
from utils.thumbnail import download_valid_thumbnail

BASE = "https://www.origincoaching.co.in"
AUDIO_VARIANT = "hls_audio_.m3u8"

QUALITY_TO_PLAYLIST: dict[str, list[str]] = {
    "360p": ["hls_360k_.m3u8", "hls_400k_.m3u8", "hls_500k_.m3u8", "hls_1M_.m3u8"],
    "480p": ["hls_1M_.m3u8", "hls_800k_.m3u8", "hls_720p_.m3u8", "hls_500k_.m3u8"],
    "720p": ["hls_1500k_.m3u8", "hls_2M_.m3u8", "hls_1M_.m3u8"],
    "1080p": ["hls_2500k_.m3u8", "hls_3M_.m3u8", "hls_1M_.m3u8"],
}


class OriginClient:
    """Authorized session client for automatic batch discovery, section/lecture browsing, and media assembly."""

    def __init__(self, email: str, password: str, course_id: Optional[str] = None):
        self.email = email.strip()
        self.password = password
        self.course_id = (course_id or "").strip()
        self.opener = self._authenticate()
        self.auth_token = self._fetch_auth_token()
        self._apk_key_cache: dict[str, bytes] = {}
        if self.course_id:
            self._apk_key_cache[self.course_id] = self._fetch_apk_key(self.course_id)

    def _authenticate(self) -> urllib.request.OpenerDirector:
        if not self.email or not self.password:
            raise ValueError("Email and password are required.")
        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        referer_id = self.course_id or DEFAULT_COURSE_ID
        op.addheaders = [
            ("User-Agent", "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"),
            ("Referer", f"{BASE}/s/courses/{referer_id}/take"),
        ]
        op.open(f"{BASE}/t/public/login?v3&type=phoneOtp&url=", timeout=30).read()
        time.sleep(0.2)
        resp = op.open(
            urllib.request.Request(
                f"{BASE}/s/authenticate",
                data=urllib.parse.urlencode(
                    {
                        "email": self.email,
                        "password": self.password,
                        "age": "",
                        "url": "/t/u/myprofile",
                    }
                ).encode("utf-8"),
                method="POST",
            ),
            timeout=30,
        ).read()
        body_text = resp.decode("utf-8", "ignore")
        if not body_text and not cj:
            raise RuntimeError("Authentication failed. Please check credentials.")
        return op

    def fetch_bytes(self, url: str, headers: Optional[dict[str, str]] = None, retries: int = 5, timeout: int = 45) -> bytes:
        last_err: Optional[Exception] = None
        for attempt in range(1, retries + 1):
            try:
                req = urllib.request.Request(url, headers=headers or {})
                return self.opener.open(req, timeout=timeout).read()
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 12))
                if attempt >= 2:
                    try:
                        self.opener = self._authenticate()
                    except Exception:
                        pass
        assert last_err is not None
        raise last_err

    def _get_apk_key(self, target_course_id: str) -> bytes:
        cid = (target_course_id or self.course_id).strip()
        if not cid:
            raise RuntimeError("No course selected.")
        if cid in self._apk_key_cache:
            return self._apk_key_cache[cid]
        html_doc = self.fetch_bytes(f"{BASE}/s/courses/{cid}/take", timeout=30).decode("utf-8", "ignore")
        m = re.search(r'apkId\s*=\s*"([0-9a-fA-F]+)"', html_doc)
        if not m:
            raise RuntimeError("Unable to verify course access.")
        key = bytes.fromhex(m.group(1)[32:])
        self._apk_key_cache[cid] = key
        return key

    def _fetch_apk_key(self, target_course_id: Optional[str] = None) -> bytes:
        return self._get_apk_key(target_course_id or self.course_id)

    def _fetch_auth_token(self) -> str:
        try:
            data = json.loads(self.fetch_bytes(f"{BASE}/s/microservice/token", timeout=25).decode("utf-8", "ignore"))
            return str(data.get("token", "") or "")
        except Exception:
            return ""

    def select_batch(self, new_course_id: str, batch_title: str = "") -> "OriginClient":
        cid = new_course_id.strip()
        self.course_id = cid
        self._get_apk_key(cid)
        return self

    def switch_course(self, new_course_id: str) -> "OriginClient":
        return self.select_batch(new_course_id)

    def _extract_title_from_html(self, html_doc: str, fallback_id: str) -> str:
        for pattern in (
            r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
            r'<h1[^>]*>([^<]+)</h1>',
            r'<title[^>]*>([^<]+)</title>',
        ):
            m = re.search(pattern, html_doc, re.IGNORECASE)
            if m:
                raw = re.sub(r"\s+", " ", m.group(1)).strip()
                cleaned = re.sub(r"\s*[-|–]\s*Origin Coaching.*$", "", raw, flags=re.IGNORECASE).strip()
                if cleaned and cleaned.lower() not in {"login", "course", "home", "dashboard"}:
                    return cleaned
        return "Enrolled Course"

    def _extract_thumb_from_html(self, html_doc: str) -> str:
        for pattern in (
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'(https?://[^"\'\s>]+\.(?:jpg|jpeg|png|webp))',
        ):
            m = re.search(pattern, html_doc, re.IGNORECASE)
            if m:
                url = m.group(1).strip()
                if url.startswith("http://") or url.startswith("https://"):
                    return url
        return ""

    def discover_batches(self) -> list[dict[str, Any]]:
        batches: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        headers = {"Authorization": self.auth_token} if self.auth_token else {}

        candidate_endpoints = [
            f"{BASE}/s/mycourses",
            f"{BASE}/s/courses",
            f"{BASE}/t/u/myprofile",
        ]
        if self.course_id:
            candidate_endpoints.append(f"{BASE}/s/courses/{self.course_id}/take")
        elif DEFAULT_COURSE_ID:
            candidate_endpoints.append(f"{BASE}/s/courses/{DEFAULT_COURSE_ID}/take")

        for ep in candidate_endpoints:
            try:
                raw = self.opener.open(urllib.request.Request(ep, headers=headers), timeout=15).read().decode("utf-8", "ignore")
                try:
                    parsed = json.loads(raw)
                    self._collect_batches_from_json(parsed, batches, seen_ids)
                except Exception:
                    for cid in re.findall(r"/courses/([0-9a-fA-F]{24})", raw):
                        if cid not in seen_ids:
                            seen_ids.add(cid)
                            batches.append({"id": cid, "title": "", "thumbnail": ""})
            except Exception:
                continue

        enriched: list[dict[str, Any]] = []
        for idx, b in enumerate(batches[:15], start=1):
            cid = b["id"]
            title = (b.get("title") or "").strip()
            thumb = (b.get("thumbnail") or "").strip()
            if not title or not thumb:
                try:
                    page = self.opener.open(
                        urllib.request.Request(f"{BASE}/s/courses/{cid}/take", headers=headers),
                        timeout=12,
                    ).read().decode("utf-8", "ignore")
                    if not title:
                        title = self._extract_title_from_html(page, cid)
                    if not thumb:
                        thumb = self._extract_thumb_from_html(page)
                except Exception:
                    pass
            if not title:
                title = f"Course Batch {idx}"
            enriched.append({"id": cid, "title": title, "thumbnail": thumb})

        if enriched and not self.course_id:
            self.course_id = enriched[0]["id"]
            try:
                self._get_apk_key(self.course_id)
            except Exception:
                pass

        return enriched

    def _collect_batches_from_json(self, obj: Any, out: list[dict[str, Any]], seen: set[str]) -> None:
        if isinstance(obj, dict):
            cid = obj.get("courseId") or obj.get("batchId") or obj.get("id") or obj.get("_id")
            title = obj.get("courseTitle") or obj.get("batchName") or obj.get("title") or obj.get("name")
            thumb = obj.get("thumbnail") or obj.get("image") or obj.get("coverImage") or obj.get("poster") or ""
            if isinstance(cid, str) and re.fullmatch(r"[0-9a-fA-F]{24}", cid.strip()) and isinstance(title, str) and title.strip():
                clean_id = cid.strip()
                if clean_id not in seen and any(
                    k in obj for k in ("courseTitle", "batchName", "sections", "chapters", "subjects", "modules", "course")
                ):
                    seen.add(clean_id)
                    out.append({
                        "id": clean_id,
                        "title": title.strip(),
                        "thumbnail": thumb.strip() if isinstance(thumb, str) else "",
                    })
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    self._collect_batches_from_json(v, out, seen)
        elif isinstance(obj, list):
            for item in obj:
                self._collect_batches_from_json(item, out, seen)

    def _walk_structure(
        self,
        obj: Any,
        cur_subject: str,
        cur_section: str,
        meta_map: dict[str, dict[str, str]],
        batch_holder: dict[str, str],
    ) -> None:
        if isinstance(obj, dict):
            if not batch_holder.get("name"):
                bname = obj.get("courseTitle") or obj.get("batchName") or obj.get("courseName")
                if isinstance(bname, str) and bname.strip():
                    batch_holder["name"] = bname.strip()

            subj = obj.get("subjectName") or obj.get("subject") or ""
            if isinstance(subj, dict):
                subj = subj.get("title") or subj.get("name") or ""
            next_subj = str(subj).strip() or cur_subject

            sec = (
                obj.get("sectionName")
                or obj.get("chapterName")
                or obj.get("moduleName")
                or obj.get("folderName")
                or obj.get("section")
                or obj.get("chapter")
                or ""
            )
            if isinstance(sec, dict):
                sec = sec.get("title") or sec.get("name") or ""
            next_sec = str(sec).strip() or cur_section

            for key in ("id", "_id", "videoId", "contentId", "lectureId", "itemId"):
                val = obj.get(key)
                if isinstance(val, str) and re.fullmatch(r"[0-9a-fA-F]{24}", val.strip()) and val.strip() != self.course_id:
                    vid = val.strip()
                    entry = meta_map.setdefault(vid, {})
                    if next_subj and not entry.get("subject"):
                        entry["subject"] = next_subj
                    if next_sec and not entry.get("section"):
                        entry["section"] = next_sec
                    title = obj.get("title") or obj.get("name") or obj.get("lectureTitle")
                    if isinstance(title, str) and title.strip() and not entry.get("title"):
                        entry["title"] = title.strip()
                    topic = obj.get("topic") or obj.get("subTitle") or obj.get("description") or title
                    if isinstance(topic, str) and topic.strip() and not entry.get("topic"):
                        entry["topic"] = topic.strip()[:140]
                    dur = obj.get("duration") or obj.get("durationFormatted") or obj.get("length") or ""
                    if dur and not entry.get("duration"):
                        entry["duration"] = str(dur).strip()
                    thumb = obj.get("thumbnail") or obj.get("thumb") or obj.get("poster") or obj.get("image") or ""
                    if isinstance(thumb, str) and thumb.strip() and not entry.get("thumbnail"):
                        entry["thumbnail"] = thumb.strip()

            for v in obj.values():
                if isinstance(v, (dict, list)):
                    self._walk_structure(v, next_subj, next_sec, meta_map, batch_holder)
        elif isinstance(obj, list):
            for item in obj:
                self._walk_structure(item, cur_subject, cur_section, meta_map, batch_holder)

    def scan_catalog(self) -> dict[str, Any]:
        if not self.course_id:
            batches = self.discover_batches()
            if batches:
                self.course_id = batches[0]["id"]
            elif DEFAULT_COURSE_ID:
                self.course_id = DEFAULT_COURSE_ID
            else:
                raise RuntimeError("No course available for this account.")

        meta_map: dict[str, dict[str, str]] = {}
        candidate_ids: list[str] = []
        batch_holder: dict[str, str] = {"name": ""}
        batch_thumb = ""

        headers = {"Authorization": self.auth_token} if self.auth_token else {}
        routes = [
            f"{BASE}/s/courses/{self.course_id}/take",
            f"{BASE}/s/courses/{self.course_id}/outline",
            f"{BASE}/s/courses/{self.course_id}/chapters",
            f"{BASE}/s/courses/{self.course_id}/sections",
            f"{BASE}/s/courses/{self.course_id}/subjects",
            f"{BASE}/s/courses/{self.course_id}/contents",
            f"{BASE}/s/courses/{self.course_id}/items",
        ]

        for route in routes:
            try:
                body = self.opener.open(urllib.request.Request(route, headers=headers), timeout=15).read().decode("utf-8", "ignore")
                if not batch_holder.get("name"):
                    title_guess = self._extract_title_from_html(body, self.course_id)
                    if title_guess != "Enrolled Course":
                        batch_holder["name"] = title_guess
                if not batch_thumb:
                    batch_thumb = self._extract_thumb_from_html(body)
                for hex_id in re.findall(r"\b([0-9a-fA-F]{24})\b", body):
                    if hex_id != self.course_id and hex_id not in candidate_ids:
                        candidate_ids.append(hex_id)
                try:
                    parsed = json.loads(body)
                    self._walk_structure(parsed, "", "", meta_map, batch_holder)
                except Exception:
                    pass
            except Exception:
                continue

        sections: dict[str, list[dict[str, Any]]] = {}
        seen_vids: set[str] = set()

        for vid in candidate_ids[:150]:
            try:
                raw = self.opener.open(
                    urllib.request.Request(f"{BASE}/s/courses/{self.course_id}/videos/{vid}/get", headers=headers),
                    timeout=10,
                ).read().decode("utf-8", "ignore")
                data = json.loads(raw)
                surl = ((data.get("spayee:resource") or {}).get("spayee:streamUrl") or "").strip()
                if not surl or vid in seen_vids:
                    continue
                seen_vids.add(vid)

                hint = meta_map.get(vid, {})
                title = (data.get("title") or data.get("name") or hint.get("title") or f"Lecture {len(seen_vids)}").strip()
                topic = (data.get("topic") or data.get("subTitle") or hint.get("topic") or title).strip()
                sec_name = (
                    data.get("sectionName")
                    or data.get("chapterName")
                    or data.get("subjectName")
                    or data.get("folderName")
                    or hint.get("section")
                    or hint.get("subject")
                )
                if not sec_name or not str(sec_name).strip():
                    sec_name = "General Lectures"
                sec_name = str(sec_name).strip()

                duration = str(data.get("duration") or data.get("durationFormatted") or hint.get("duration") or "").strip()
                thumb = (
                    data.get("thumbnail")
                    or data.get("poster")
                    or data.get("image")
                    or hint.get("thumbnail")
                    or batch_thumb
                    or ""
                )
                lecture_obj = {
                    "id": vid,
                    "title": title,
                    "topic": topic,
                    "section": sec_name,
                    "duration": duration,
                    "thumbnail": thumb.strip() if isinstance(thumb, str) else "",
                    "stream_url": surl,
                }
                sections.setdefault(sec_name, []).append(lecture_obj)
            except Exception:
                continue

        batch_title = batch_holder.get("name") or "Selected Batch"
        return {
            "course_id": self.course_id,
            "batch_name": batch_title,
            "thumbnail": batch_thumb,
            "sections": sections,
        }

    @staticmethod
    def _unpad_pkcs7(data: bytes) -> bytes:
        if not data:
            return data
        pad = data[-1]
        if 1 <= pad <= 16 and len(data) >= pad and all(b == pad for b in data[-pad:]):
            return data[:-pad]
        return data

    def _resolve_video_variant(self, base_dir: str, preferred_quality: str) -> tuple[str, str]:
        q = preferred_quality if preferred_quality in ALLOWED_QUALITIES else DEFAULT_QUALITY
        candidates = QUALITY_TO_PLAYLIST.get(q, QUALITY_TO_PLAYLIST[DEFAULT_QUALITY])
        for cand in candidates:
            url = urllib.parse.urljoin(base_dir, cand)
            try:
                self.fetch_bytes(url, retries=2, timeout=12)
                resolved_q = "360p" if "360" in cand or "400" in cand else (
                    "720p" if "1500" in cand or "720" in cand else (
                        "1080p" if "2500" in cand or "3M" in cand else DEFAULT_QUALITY
                    )
                )
                return url, resolved_q
            except Exception:
                continue
        return urllib.parse.urljoin(base_dir, "hls_1M_.m3u8"), DEFAULT_QUALITY

    def _decrypt_m3u8(
        self,
        apk_key: bytes,
        m3u8_url: str,
        out_ts: str,
        progress_cb: Optional[Callable[[str], None]] = None,
        label: str = "VIDEO",
    ) -> bool:
        try:
            txt = self.fetch_bytes(m3u8_url, retries=4, timeout=30).decode("utf-8", "ignore")
        except Exception:
            return False

        def derive_key(key_uri: str) -> bytes:
            f = self.fetch_bytes(urllib.parse.urljoin(m3u8_url, key_uri), retries=4, timeout=25)
            s1 = AES.new(apk_key, AES.MODE_ECB).decrypt(f[0:16])
            return AES.new(s1, AES.MODE_ECB).decrypt(f[32:48])

        cur_key: Optional[bytes] = None
        cur_iv: Optional[bytes] = None
        segs: list[tuple[str, Optional[bytes], Optional[bytes]]] = []

        for line in txt.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("#EXT-X-KEY"):
                km = re.search(r'URI="([^"]+)"', line)
                im = re.search(r'IV=0x([0-9a-fA-F]+)', line)
                if km:
                    cur_key = derive_key(km.group(1))
                if im:
                    cur_iv = bytes.fromhex(im.group(1))
            elif not line.startswith("#"):
                segs.append((line, cur_key, cur_iv))

        if not segs:
            return False

        results: dict[int, bytes] = {}
        done_count = 0
        total_segs = len(segs)

        def _dl_one(item: tuple[int, tuple[str, Optional[bytes], Optional[bytes]]]) -> tuple[int, bytes]:
            i, (seg_name, k, iv) = item
            raw = self.fetch_bytes(urllib.parse.urljoin(m3u8_url, seg_name), retries=4, timeout=35)
            clean = self._unpad_pkcs7(AES.new(k, AES.MODE_CBC, iv).decrypt(raw)) if (k and iv) else raw
            return i, clean

        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_dl_one, pair) for pair in enumerate(segs)]
            for fut in as_completed(futs):
                i, clean_bytes = fut.result()
                results[i] = clean_bytes
                done_count += 1
                if progress_cb and (done_count % 100 == 0 or done_count == total_segs):
                    progress_cb(f"{label}: {done_count}/{total_segs}")

        with open(out_ts, "wb") as out:
            for i in range(total_segs):
                out.write(results[i])
        return True

    def prepare_lecture_media(
        self,
        vid: str,
        work_dir: str,
        quality: str = DEFAULT_QUALITY,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9a-fA-F]{24}", vid):
            raise ValueError("Invalid lecture reference.")

        if not self.course_id:
            raise RuntimeError("Please select a batch first.")

        apk_key = self._get_apk_key(self.course_id)
        os.makedirs(work_dir, exist_ok=True)
        if progress_cb:
            progress_cb("Loading lecture details...")

        info = json.loads(
            self.fetch_bytes(
                f"{BASE}/s/courses/{self.course_id}/videos/{vid}/get",
                headers={"Authorization": self.auth_token} if self.auth_token else {},
            ).decode("utf-8", "ignore")
        )
        stream_url = ((info.get("spayee:resource") or {}).get("spayee:streamUrl") or "").strip()
        if not stream_url:
            raise RuntimeError("Stream source unavailable for this lecture.")

        title = (info.get("title") or info.get("name") or "Lecture").strip()
        topic = (info.get("topic") or info.get("subTitle") or title).strip()
        thumb_url = info.get("thumbnail") or info.get("poster") or info.get("image") or ""
        thumb_path = download_valid_thumbnail(
            thumb_url,
            os.path.join(work_dir, f"{vid}_thumb.jpg"),
            opener=self.opener,
        )

        base_dir = stream_url.rsplit("/", 1)[0] + "/"
        video_url, actual_quality = self._resolve_video_variant(base_dir, quality)
        if progress_cb and actual_quality != quality:
            progress_cb(f"Requested {quality} unavailable; using {actual_quality}...")

        v_ts = os.path.join(work_dir, f"{vid}_v.ts")
        a_ts = os.path.join(work_dir, f"{vid}_a.ts")
        v_mp4 = os.path.join(work_dir, f"{vid}_v.mp4")
        final_mp4 = os.path.join(work_dir, f"{vid}_final.mp4")

        if not self._decrypt_m3u8(apk_key, video_url, v_ts, progress_cb, "VIDEO"):
            raise RuntimeError("Failed to prepare video stream.")

        subprocess.run(
            ["ffmpeg", "-y", "-i", v_ts, "-c", "copy", "-bsf:a", "aac_adtstoasc", v_mp4],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        has_audio = self._decrypt_m3u8(apk_key, urllib.parse.urljoin(base_dir, AUDIO_VARIANT), a_ts, progress_cb, "AUDIO")
        if progress_cb:
            progress_cb("Merging audio and video...")

        if has_audio:
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-i", v_mp4, "-i", a_ts,
                    "-c:v", "copy", "-c:a", "aac",
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-shortest", final_mp4,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:
            os.replace(v_mp4, final_mp4)

        for tmp in (v_ts, a_ts, v_mp4):
            if os.path.exists(tmp):
                os.remove(tmp)

        return {
            "mp4_path": final_mp4,
            "thumb_path": thumb_path,
            "title": title,
            "topic": topic,
            "quality": actual_quality,
            "requested_quality": quality,
        }
