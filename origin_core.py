import http.cookiejar, json, os, re, subprocess, time, urllib.parse, urllib.request
from Crypto.Cipher import AES

BASE = "https://www.origincoaching.co.in"
DEFAULT_COURSE_ID = os.getenv("ORIGIN_COURSE_ID", "69479521f7af6805fa241228")

VIDEO_VARIANT = "hls_1M_.m3u8"
AUDIO_VARIANT = "hls_audio_.m3u8"


class OriginSession:
    def __init__(self, email: str, password: str, course_id: str = DEFAULT_COURSE_ID):
        self.email = email.strip()
        self.password = password.strip()
        self.course_id = course_id.strip() or DEFAULT_COURSE_ID
        self.opener = self._make_opener()
        self.apk_key = self._fetch_apk_key()
        self.auth_token = self._fetch_auth_token()

    def _make_opener(self) -> urllib.request.OpenerDirector:
        cj = http.cookiejar.CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        op.addheaders = [
            ("User-Agent", "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36"),
            ("Referer", f"{BASE}/s/courses/{self.course_id}/take"),
        ]
        op.open(f"{BASE}/t/public/login?v3&type=phoneOtp&url=", timeout=30).read()
        time.sleep(0.2)
        op.open(
            urllib.request.Request(
                f"{BASE}/s/authenticate",
                data=urllib.parse.urlencode({
                    "email": self.email,
                    "password": self.password,
                    "age": "",
                    "url": "/t/u/myprofile",
                }).encode("utf-8"),
                method="POST",
            ),
            timeout=30,
        ).read()
        return op

    def fetch_bytes(self, url: str, headers: dict | None = None, retries: int = 5, timeout: int = 45) -> bytes:
        last_err = None
        for attempt in range(1, retries + 1):
            try:
                req = urllib.request.Request(url, headers=headers or {})
                return self.opener.open(req, timeout=timeout).read()
            except Exception as e:
                last_err = e
                time.sleep(min(2 ** attempt, 12))
                if attempt >= 2:
                    try:
                        self.opener = self._make_opener()
                    except Exception:
                        pass
        raise last_err

    def _fetch_apk_key(self) -> bytes:
        html = self.fetch_bytes(f"{BASE}/s/courses/{self.course_id}/take", timeout=30).decode("utf-8", "ignore")
        m = re.search(r'apkId\s*=\s*"([0-9a-fA-F]+)"', html)
        if not m:
            raise RuntimeError("apkId nahi mila (login ya course_id check karo)")
        return bytes.fromhex(m.group(1)[32:])

    def _fetch_auth_token(self) -> str:
        try:
            data = json.loads(self.fetch_bytes(f"{BASE}/s/microservice/token", timeout=25).decode("utf-8", "ignore"))
            return data.get("token", "")
        except Exception:
            return ""

    @staticmethod
    def _unpad_pkcs7(data: bytes) -> bytes:
        if not data:
            return data
        pad = data[-1]
        if 1 <= pad <= 16 and len(data) >= pad and all(b == pad for b in data[-pad:]):
            return data[:-pad]
        return data

    def _decrypt_m3u8(self, m3u8_url: str, out_ts: str, progress_cb=None, label: str = "VIDEO") -> bool:
        try:
            txt = self.fetch_bytes(m3u8_url, retries=4, timeout=30).decode("utf-8", "ignore")
        except Exception:
            return False

        def derive_key(key_uri: str) -> bytes:
            f = self.fetch_bytes(urllib.parse.urljoin(m3u8_url, key_uri), retries=4, timeout=25)
            s1 = AES.new(self.apk_key, AES.MODE_ECB).decrypt(f[0:16])
            return AES.new(s1, AES.MODE_ECB).decrypt(f[32:48])

        cur_key = None
        cur_iv = None
        segs = []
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

        with open(out_ts, "wb") as out:
            for idx, (seg_name, k, iv) in enumerate(segs):
                raw = self.fetch_bytes(urllib.parse.urljoin(m3u8_url, seg_name), retries=5, timeout=45)
                clean = self._unpad_pkcs7(AES.new(k, AES.MODE_CBC, iv).decrypt(raw)) if (k and iv) else raw
                out.write(clean)
                if progress_cb and ((idx + 1) % 75 == 0 or (idx + 1) == len(segs)):
                    progress_cb(f"{label}: {idx + 1}/{len(segs)}")
        return True

    def scan_sections_and_videos(self) -> dict[str, list[dict]]:
        html = self.fetch_bytes(f"{BASE}/s/courses/{self.course_id}/take", timeout=25).decode("utf-8", "ignore")
        candidate_ids = [x for x in dict.fromkeys(re.findall(r"\b([0-9a-fA-F]{24})\b", html)) if x != self.course_id]

        sections: dict[str, list[dict]] = {"General / Lectures": []}
        for vid in candidate_ids[:35]:
            try:
                raw = self.opener.open(
                    urllib.request.Request(
                        f"{BASE}/s/courses/{self.course_id}/videos/{vid}/get",
                        headers={"Authorization": self.auth_token} if self.auth_token else {},
                    ),
                    timeout=12,
                ).read().decode("utf-8", "ignore")
                data = json.loads(raw)
                surl = ((data.get("spayee:resource") or {}).get("spayee:streamUrl") or "").strip()
                if surl:
                    title = (data.get("title") or data.get("name") or f"Lecture {len(sections['General / Lectures']) + 1}").strip()
                    sec_name = (
                        data.get("sectionName")
                        or data.get("chapterName")
                        or data.get("folderName")
                        or "General / Lectures"
                    ).strip()
                    sections.setdefault(sec_name, []).append({"id": vid, "title": title})
            except Exception:
                continue

        return {k: v for k, v in sections.items() if v}

    def build_lecture_mp4(self, vid: str, work_dir: str, progress_cb=None) -> tuple[str, str]:
        if not re.fullmatch(r"[0-9a-fA-F]{24}", vid):
            raise ValueError("Invalid 24-hex VIDEO_ID")

        os.makedirs(work_dir, exist_ok=True)
        if progress_cb:
            progress_cb("Fetching stream metadata...")

        info = json.loads(
            self.fetch_bytes(
                f"{BASE}/s/courses/{self.course_id}/videos/{vid}/get",
                headers={"Authorization": self.auth_token} if self.auth_token else {},
            ).decode("utf-8", "ignore")
        )
        stream_url = ((info.get("spayee:resource") or {}).get("spayee:streamUrl") or "").strip()
        if not stream_url:
            raise RuntimeError("streamUrl nahi mila is video ke liye")

        title = (info.get("title") or info.get("name") or vid).strip()
        base_dir = stream_url.rsplit("/", 1)[0] + "/"

        v_ts = os.path.join(work_dir, f"{vid}_v.ts")
        a_ts = os.path.join(work_dir, f"{vid}_a.ts")
        v_mp4 = os.path.join(work_dir, f"{vid}_v.mp4")
        final_mp4 = os.path.join(work_dir, f"{vid}_final.mp4")

        if not self._decrypt_m3u8(urllib.parse.urljoin(base_dir, VIDEO_VARIANT), v_ts, progress_cb, "VIDEO"):
            raise RuntimeError("Video decryption fail hua")

        subprocess.run(
            ["ffmpeg", "-y", "-i", v_ts, "-c", "copy", "-bsf:a", "aac_adtstoasc", v_mp4],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        has_audio = self._decrypt_m3u8(urllib.parse.urljoin(base_dir, AUDIO_VARIANT), a_ts, progress_cb, "AUDIO")
        if progress_cb:
            progress_cb("Merging audio & video with ffmpeg...")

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

        return final_mp4, title
