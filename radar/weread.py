"""微信读书扫码登录与公众号文章目录读取。

二维码登录协议、移动端公众号文章接口的实现思路参考了 MIT 协议的开源项目 WechRss
(https://github.com/johamwon/wechrss)，并做了精简与本地持久化，便于 PaperRadar 直接复用。
本项目不使用验证码绕过、代理池或高频重试；遇到风控会失败并提示用户。
"""
from __future__ import annotations

import base64
import hashlib
import html as html_lib
import io
import json
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import qrcode
import requests
from bs4 import BeautifulSoup

from .config import DATA_DIR
from .util import RateLimiter, clean_text, iso_now, parse_datetime

WEREAD_BASE = "https://i.weread.qq.com"
WX_APPID = "wxab9b71ad2b90ff34"
WX_SCOPE = "snsapi_userinfo,snsapi_timeline,snsapi_friend"
PROFILE_NAME = "eink-2.1.2"
DEVICE_NAME = "BOOX"
DEVICE_TYPE = 3
VERSION_HEADERS = {
    "baseapi": "30",
    "appver": "2.1.2.10245900",
    "basever": "2.1.2.10245900",
    "osver": "11",
    "channelId": "900",
    "User-Agent": "WeRead/2.1.2 WRBrand/Onyx wr_eink Dalvik/2.1.0 (Linux; U; Android 11; BOOX Build/onyx)",
}
ARTICLE_UA = "WeRead/9.2.3 WRBrand/huawei Dalvik/2.1.0 (Linux; U; Android 12; BRA-AL00 Build/W528JS)"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
WEB_BASE = "https://weread.qq.com"
MP_BASE = "https://mp.weixin.qq.com"
CREDENTIALS_PATH = DATA_DIR / "weread_credentials.json"
SEEN_PATH = DATA_DIR / "weread_seen.json"


class WeReadError(RuntimeError):
    pass


class WeReadAuthError(WeReadError):
    pass


class WeReadRiskError(WeReadError):
    pass


class QRExpiredError(WeReadError):
    pass


class QRDeclinedError(WeReadError):
    pass


# ---------------------------------------------------------------------------
# 凭证
# ---------------------------------------------------------------------------

@dataclass
class WeReadCredentials:
    vid: str
    accessToken: str
    refreshToken: str = ""
    deviceId: str = ""
    deviceName: str = DEVICE_NAME
    profile: str = PROFILE_NAME
    skey: str = ""
    wxAccessToken: str = ""
    guestToken: str = ""
    syncKey: int = 0
    name: str = ""
    updatedAt: int = 0

    def as_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["updatedAt"] = int(self.updatedAt or time.time())
        return data

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "WeReadCredentials":
        return cls(
            vid=str(data.get("vid") or data.get("v_id") or "").strip(),
            accessToken=str(data.get("accessToken") or data.get("access_token") or "").strip(),
            refreshToken=str(data.get("refreshToken") or data.get("refresh_token") or "").strip(),
            deviceId=str(data.get("deviceId") or data.get("device_id") or "").strip(),
            deviceName=str(data.get("deviceName") or data.get("device_name") or DEVICE_NAME).strip() or DEVICE_NAME,
            profile=str(data.get("profile") or PROFILE_NAME).strip() or PROFILE_NAME,
            skey=str(data.get("skey") or "").strip(),
            wxAccessToken=str(data.get("wxAccessToken") or data.get("wx_access_token") or "").strip(),
            guestToken=str(data.get("guestToken") or data.get("guest_token") or "").strip(),
            syncKey=int(data.get("syncKey") or data.get("sync_key") or 0),
            name=str(data.get("name") or "").strip(),
            updatedAt=int(data.get("updatedAt") or data.get("updated_at") or 0),
        )

    @property
    def can_refresh(self) -> bool:
        return bool(self.refreshToken and self.deviceId)


class CredentialStore:
    def __init__(self, path: Path | None = None):
        self.path = path or CREDENTIALS_PATH

    def load(self) -> WeReadCredentials | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return WeReadCredentials.from_mapping(data)
        except Exception:
            return None

    def save(self, credentials: WeReadCredentials) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(credentials.as_json(), ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.replace(self.path)
        except Exception:
            # Windows 上目标文件占用时，退回普通写入
            self.path.write_text(json.dumps(credentials.as_json(), ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                tmp.unlink()
            except Exception:
                pass

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class SeenStore:
    """记录每个公众号最近一次封面接口返回的文章元信息，用于跨运行跳过重复详情请求。"""

    def __init__(self, path: Path | None = None):
        self.path = path or SEEN_PATH

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.replace(self.path)
        except Exception:
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                tmp.unlink()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 扫码认证
# ---------------------------------------------------------------------------

def _digits(length: int) -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(length))


def new_device_id() -> str:
    return "eink334691225" + str(secrets.randbits(63)).zfill(19)


def new_install_id() -> str:
    return "eink31" + _digits(26)


def signature(timestamp_ms: int, device_id: str, random_value: int) -> str:
    raw = f"{timestamp_ms}{device_id}{random_value}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def qr_data_uri(text: str) -> str:
    qr = qrcode.QRCode(version=None, box_size=8, border=3)
    qr.add_data(text)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


@dataclass
class QRRequest:
    uuid: str
    confirm_url: str
    qr_data_uri: str


@dataclass
class PollResult:
    status: str
    errcode: int
    wx_code: str = ""


@dataclass
class SessionInitResult:
    guest_token: str = ""
    sync_key: int = 0
    warnings: list[str] = field(default_factory=list)


class WeReadAuthClient:
    def __init__(self, *, timeout: float = 25.0):
        self.timeout = timeout
        self.session = requests.Session()

    @staticmethod
    def auth_headers(credentials: WeReadCredentials) -> dict[str, str]:
        headers = dict(VERSION_HEADERS)
        headers.update({"vid": credentials.vid, "accessToken": credentials.accessToken})
        return headers

    @staticmethod
    def _payload_error(payload: dict[str, Any]) -> tuple[int, str]:
        code = payload.get("errcode", payload.get("errCode", 0))
        try:
            code = int(code or 0)
        except (TypeError, ValueError):
            code = 0
        msg = str(payload.get("errmsg") or payload.get("errMsg") or "")
        return code, msg

    def request_qr(self) -> QRRequest:
        ticket_response = self.session.get(
            f"{WEREAD_BASE}/wxticket",
            params={"nonceStr": "weread"},
            headers=VERSION_HEADERS,
            timeout=self.timeout,
        )
        ticket_response.raise_for_status()
        ticket = ticket_response.json()
        sig = ticket.get("signature")
        timestamp = ticket.get("timeStamp")
        if not isinstance(sig, str) or not sig or timestamp is None:
            raise WeReadAuthError("微信读书二维码 ticket 获取失败")
        qr_response = self.session.get(
            "https://open.weixin.qq.com/connect/sdk/qrconnect",
            params={
                "appid": WX_APPID,
                "noncestr": "weread",
                "timestamp": str(timestamp),
                "scope": WX_SCOPE,
                "signature": sig,
            },
            headers={"User-Agent": VERSION_HEADERS["User-Agent"]},
            timeout=self.timeout,
        )
        qr_response.raise_for_status()
        payload = qr_response.json()
        errcode = int(payload.get("errcode", -1))
        uuid = payload.get("uuid")
        if errcode != 0 or not isinstance(uuid, str) or not uuid:
            raise WeReadAuthError(f"微信二维码生成失败: {errcode}")
        confirm_url = f"https://open.weixin.qq.com/connect/confirm?uuid={unquote(uuid)}"
        return QRRequest(uuid=uuid, confirm_url=confirm_url, qr_data_uri=qr_data_uri(confirm_url))

    def poll_qr_once(self, uuid: str, *, last: int | None = None, timeout: float | None = None) -> PollResult:
        params: dict[str, Any] = {"f": "json", "uuid": uuid}
        if last is not None:
            params["last"] = str(last)
        response = self.session.get(
            "https://long.open.weixin.qq.com/connect/l/qrconnect",
            params=params,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=timeout or min(self.timeout, 25.0),
        )
        response.raise_for_status()
        payload = response.json()
        code = int(payload.get("wx_errcode") or 0)
        wx_code = str(payload.get("wx_code") or "")
        if code == 405:
            if not wx_code:
                raise WeReadAuthError("扫码已确认，但微信没有返回登录 code")
            return PollResult("confirmed", code, wx_code)
        if code == 404:
            return PollResult("scanned", code)
        if code == 408:
            return PollResult("waiting", code)
        if code == 402:
            raise QRExpiredError("二维码已过期，请重新生成")
        if code == 403:
            raise QRDeclinedError("你在微信中取消了登录，请重新生成二维码")
        raise WeReadAuthError(f"未知扫码状态: {code}")

    def exchange_qr(self, wx_code: str, *, device_id: str | None = None) -> WeReadCredentials:
        device_id = device_id or new_device_id()
        timestamp = int(time.time() * 1000)
        random_value = secrets.randbelow(1000)
        body = {
            "appFirstInstall": 1,
            "code": wx_code,
            "deviceId": device_id,
            "deviceName": DEVICE_NAME,
            "installId": new_install_id(),
            "isAutoLogout": 0,
            "isFromQrcode": 1,
            "random": random_value,
            "signature": signature(timestamp, device_id, random_value),
            "timestamp": timestamp,
            "trackId": "",
            "deviceType": DEVICE_TYPE,
        }
        headers = dict(VERSION_HEADERS)
        headers["Content-Type"] = "application/json; charset=UTF-8"
        response = self.session.post(
            f"{WEREAD_BASE}/login",
            headers=headers, allow_redirects=False,
            data=json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout,
        )
        payload = response.json()
        code, msg = self._payload_error(payload)
        access_token = str(payload.get("accessToken") or "")
        refresh_token = str(payload.get("refreshToken") or "")
        if not response.ok or not access_token or not refresh_token:
            raise WeReadAuthError(f"微信读书登录失败: {code or response.status_code}".strip())
        user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        credentials = WeReadCredentials(
            vid=str(payload.get("vid") or ""),
            accessToken=access_token,
            refreshToken=refresh_token,
            deviceId=device_id,
            deviceName=DEVICE_NAME,
            profile=PROFILE_NAME,
            skey=str(payload.get("skey") or ""),
            wxAccessToken=str(payload.get("wxAccessToken") or ""),
            name=str(user.get("name") or ""),
            updatedAt=int(time.time()),
        )
        if not credentials.vid.isdigit() or not credentials.accessToken:
            raise WeReadAuthError("登录结果缺少有效 VID/accessToken")
        return credentials

    def refresh(self, credentials: WeReadCredentials) -> WeReadCredentials:
        if not credentials.can_refresh:
            raise WeReadAuthError("当前凭证缺少 refreshToken/deviceId，请重新扫码")
        timestamp = int(time.time() * 1000)
        random_value = secrets.randbelow(1000) + 1
        body = {
            "deviceId": credentials.deviceId,
            "deviceName": credentials.deviceName or DEVICE_NAME,
            "inBackground": 0,
            "kickType": 1,
            "random": random_value,
            "refCgi": "",
            "refreshToken": credentials.refreshToken,
            "signature": signature(timestamp, credentials.deviceId, random_value),
            "timestamp": timestamp,
            "trackId": "",
            "deviceType": DEVICE_TYPE,
        }
        headers = dict(VERSION_HEADERS)
        headers["Content-Type"] = "application/json; charset=UTF-8"
        response = self.session.post(
            f"{WEREAD_BASE}/login",
            headers=headers, allow_redirects=False,
            data=json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout,
        )
        payload = response.json()
        access_token = str(payload.get("accessToken") or "")
        if not response.ok or not access_token:
            code, msg = self._payload_error(payload)
            raise WeReadAuthError(f"凭证续期失败: {code or response.status_code}".strip())
        new_vid = str(payload.get("vid") or credentials.vid)
        if new_vid != credentials.vid:
            raise WeReadAuthError("续期返回了不同账号的 VID，已拒绝覆盖本地凭证")
        user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        return WeReadCredentials(
            vid=credentials.vid,
            accessToken=access_token,
            refreshToken=str(payload.get("refreshToken") or credentials.refreshToken),
            deviceId=credentials.deviceId,
            deviceName=credentials.deviceName or DEVICE_NAME,
            profile=credentials.profile or PROFILE_NAME,
            skey=str(payload.get("skey") or credentials.skey),
            wxAccessToken=str(payload.get("wxAccessToken") or credentials.wxAccessToken),
            guestToken=credentials.guestToken,
            syncKey=credentials.syncKey,
            name=str(user.get("name") or credentials.name),
            updatedAt=int(time.time()),
        )

    def initialize_feature(self, credentials: WeReadCredentials) -> SessionInitResult:
        result = SessionInitResult()
        try:
            response = self.session.get(
                f"{WEREAD_BASE}/feature",
                params={"synckey": max(int(credentials.syncKey or 0), 0)},
                headers=self.auth_headers(credentials), allow_redirects=False,
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
            code, msg = self._payload_error(payload)
            if code:
                result.warnings.append(f"feature 初始化返回 {code}")
                return result
            feature = payload.get("feature") if isinstance(payload.get("feature"), dict) else {}
            result.guest_token = str(feature.get("guest_token") or "")
            result.sync_key = int(payload.get("synckey") or 0)
        except Exception as exc:
            result.warnings.append("账号初始化失败")
        return result


class QRLoginManager:
    """进程内扫码状态机；不通过 API 暴露 token。"""

    ACTIVE = {"requesting", "waiting", "scanned", "exchanging", "initializing"}

    def __init__(self, store: CredentialStore, *, deadline_seconds: int = 300):
        self.store = store
        self.auth = WeReadAuthClient()
        self.deadline_seconds = max(60, int(deadline_seconds))
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "status": "idle",
            "message": "",
            "qr": "",
            "confirmUrl": "",
            "startedAt": 0,
            "expiresAt": 0,
            "account": "",
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _update(self, **values: Any) -> None:
        with self._lock:
            self._state.update(values)

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._state.get("status") in self.ACTIVE:
                return dict(self._state)
            self._cancel = threading.Event()
            self._state = {
                "status": "requesting",
                "message": "正在生成微信登录二维码…",
                "qr": "",
                "confirmUrl": "",
                "startedAt": int(time.time()),
                "expiresAt": int(time.time()) + self.deadline_seconds,
                "account": "",
            }
        self._thread = threading.Thread(target=self._run, name="weread-qr-login", daemon=True)
        self._thread.start()
        return self.status()

    def cancel(self) -> None:
        self._cancel.set()
        if self.status().get("status") in self.ACTIVE:
            self._update(status="cancelled", message="已取消扫码", qr="", confirmUrl="")

    def _run(self) -> None:
        try:
            qr = self.auth.request_qr()
            deadline = time.time() + self.deadline_seconds
            self._update(
                status="waiting",
                message="请使用微信扫码并在手机上确认登录",
                qr=qr.qr_data_uri,
                confirmUrl=qr.confirm_url,
                expiresAt=int(deadline),
            )
            last: int | None = None
            while not self._cancel.is_set():
                if time.time() >= deadline:
                    raise QRExpiredError("二维码登录超时，请重新生成")
                try:
                    poll = self.auth.poll_qr_once(qr.uuid, last=last, timeout=20)
                except requests.Timeout:
                    continue
                last = poll.errcode
                if poll.status == "waiting":
                    continue
                if poll.status == "scanned":
                    self._update(status="scanned", message="已扫码，请在微信中确认登录")
                    continue
                if poll.status == "confirmed":
                    self._update(status="exchanging", message="已确认，正在建立微信读书会话…")
                    credentials = self.auth.exchange_qr(poll.wx_code)
                    self._update(status="initializing", message="登录成功，正在初始化账号状态…")
                    init = self.auth.initialize_feature(credentials)
                    if init.guest_token:
                        credentials.guestToken = init.guest_token
                    if init.sync_key:
                        credentials.syncKey = init.sync_key
                    self.store.save(credentials)
                    suffix = "；" + "；".join(init.warnings[:2]) if init.warnings else ""
                    self._update(
                        status="success",
                        message=f"登录成功{suffix}",
                        qr="",
                        confirmUrl="",
                        account=credentials.name or credentials.vid,
                    )
                    return
            if self.status().get("status") in self.ACTIVE:
                self._update(status="cancelled", message="已取消扫码", qr="", confirmUrl="")
        except QRExpiredError as exc:
            self._update(status="expired", message=str(exc), qr="", confirmUrl="")
        except QRDeclinedError as exc:
            self._update(status="declined", message=str(exc), qr="", confirmUrl="")
        except Exception as exc:
            self._update(status="error", message="扫码登录失败，请检查网络后重新扫码", qr="", confirmUrl="")

    def reset_after_success(self) -> None:
        if self.status().get("status") == "success":
            self._update(status="idle", message="", qr="", confirmUrl="", account="")


# ---------------------------------------------------------------------------
# 公众号文章目录
# ---------------------------------------------------------------------------

def normalize_book_id(value: str) -> str:
    value = (value or "").strip()
    if value.startswith("MP_WXS_"):
        suffix = value.removeprefix("MP_WXS_")
        if not suffix.isdigit():
            raise WeReadError("MP_WXS_ 后必须是数字公众号 ID")
        return value
    if value.isdigit():
        return f"MP_WXS_{value}"
    raise WeReadError("book id 应为 MP_WXS_<数字> 或纯数字")


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_publish_time(value: Any) -> int:
    ts = _to_int(value, 0)
    if ts > 1e12:
        ts //= 1000
    return ts


def _normalize_original_token(value: str) -> str:
    """微信读书会把文章短链 token 里的下划线写成 ~，拼 mp.weixin 短链时必须还原成 _。"""
    return unquote((value or "").strip()).replace("~", "_")


def _token_from_review_id(review_id: str, book_id: str) -> str:
    review_id = (review_id or "").strip()
    prefix = f"{book_id}_" if book_id else ""
    if prefix and review_id.startswith(prefix):
        token = review_id[len(prefix):]
    else:
        parts = review_id.split("_", 3)
        token = parts[3] if len(parts) == 4 and parts[1].upper() == "WXS" else ""
    token = _normalize_original_token(token)
    return token if re.match(r"^[A-Za-z0-9_\-]+$", token) and len(token) >= 6 else ""


def _fix_article_urls(url: str, original_id: str) -> tuple[str, str]:
    """返回 (展示/原文链接, 用于抓正文的链接)。优先使用 short token。"""
    original_id = (original_id or "").strip()
    short_url = ""
    if original_id:
        if original_id.startswith(("http://", "https://")):
            short_url = original_id
        elif original_id.startswith("/s"):
            short_url = MP_BASE + original_id
        elif "__biz=" in original_id or original_id.startswith("?"):
            short_url = f"{MP_BASE}/s?{original_id.lstrip('?')}"
        else:
            token = _normalize_original_token(original_id)
            if re.match(r"^[A-Za-z0-9_\-]+$", token) and len(token) >= 6:
                short_url = f"{MP_BASE}/s/{token}"
    display_url = short_url or url or ""
    fetch_url = short_url or url or ""
    return display_url, fetch_url


def _parse_article_entry(entry: dict[str, Any], book_id: str, group_time: int = 0) -> dict[str, Any] | None:
    review = entry.get("review") if isinstance(entry.get("review"), dict) else entry
    review_id = str(review.get("reviewId") or entry.get("reviewId") or "").strip()
    mp_info = review.get("mpInfo") if isinstance(review.get("mpInfo"), dict) else {}
    title = clean_text(str(review.get("title") or mp_info.get("title") or ""))
    if not review_id or not title:
        return None
    url_guess = ""
    for candidate in (
        mp_info.get("doc_url"), mp_info.get("docUrl"), mp_info.get("url"),
        review.get("url"),
    ):
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            url_guess = candidate
            break
    original_id = str(mp_info.get("originalId") or review.get("originalId") or "").strip()
    if not original_id:
        original_id = _token_from_review_id(review_id, book_id)
    display_url, fetch_url = _fix_article_urls(url_guess, original_id)
    publish_ts = _to_publish_time(mp_info.get("time") or review.get("createTime") or group_time)
    return {
        "review_id": review_id,
        "title": title,
        "url": display_url,
        "fetch_url": fetch_url,
        "summary": clean_text(str(mp_info.get("content") or review.get("content") or "")),
        "cover_url": str(mp_info.get("pic_url") or mp_info.get("picUrl") or ""),
        "published_at": publish_ts,
        "original_id": original_id,
        "author": str(mp_info.get("mp_name") or mp_info.get("mpName") or ""),
        "book_id": book_id,
        "raw": entry,
    }


def parse_articles_payload(payload: dict[str, Any], book_id: str) -> list[dict[str, Any]]:
    code = _to_int(payload.get("errcode") or payload.get("errCode"), 0)
    if code:
        msg = str(payload.get("errmsg") or payload.get("errMsg") or "")
        if code in {-2041, -2010}:
            raise WeReadRiskError(f"微信读书返回风控/限频错误 {code}")
        if code == -2012:
            raise WeReadAuthError(f"微信读书登录状态失效: {code}")
        raise WeReadError(f"微信读书接口错误 {code}")

    result: list[dict[str, Any]] = []
    data = payload.get("data")
    if isinstance(data, list):
        for entry in data:
            if not isinstance(entry, dict):
                continue
            article = _parse_article_entry(entry, book_id)
            if article:
                result.append(article)
        result.sort(key=lambda x: x["published_at"], reverse=True)
        return result

    reviews = payload.get("reviews") or []
    if isinstance(reviews, list):
        for group in reviews:
            if not isinstance(group, dict):
                continue
            group_time = _to_int(group.get("createTime"), 0)
            for sub in group.get("subReviews") or []:
                if not isinstance(sub, dict):
                    continue
                article = _parse_article_entry(sub, book_id, group_time=group_time)
                if article:
                    result.append(article)
        result.sort(key=lambda x: x["published_at"], reverse=True)
    return result


def _raise_weread_error(payload: dict[str, Any]) -> None:
    code = _to_int(payload.get("errcode") or payload.get("errCode"), 0)
    if not code:
        return
    msg = str(payload.get("errmsg") or payload.get("errMsg") or "")
    if code in {-2041, -2010}:
        raise WeReadRiskError(f"微信读书返回错误 {code}")
    if code in {-2012, -2013}:
        raise WeReadAuthError(f"微信读书登录状态失效: {code}")
    raise WeReadError(f"微信读书接口错误 {code}")


def _find_mp_wxs_id(value: Any) -> str:
    if isinstance(value, str):
        match = re.search(r"MP_WXS_\d+", value)
        return match.group(0) if match else ""
    if isinstance(value, dict):
        for item in value.values():
            found = _find_mp_wxs_id(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_mp_wxs_id(item)
            if found:
                return found
    return ""


def parse_public_account_search(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """解析 /store/search scope=2 的公众号搜索结果。"""
    _raise_weread_error(payload)
    entries = payload.get("books") or []
    if not isinstance(entries, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        info = entry.get("bookInfo") if isinstance(entry.get("bookInfo"), dict) else {}
        record = entry.get("recordInfo") if isinstance(entry.get("recordInfo"), dict) else {}
        book_id = _find_mp_wxs_id(entry)
        if not book_id or book_id in seen:
            continue
        title_candidates = [
            info.get("title"), info.get("name"), info.get("bookName"),
            entry.get("title"), record.get("title"), record.get("name"),
        ]
        title = next((clean_text(str(x)) for x in title_candidates if x and clean_text(str(x))), "")
        if not title:
            continue
        intro_candidates = [
            info.get("intro"), info.get("introduction"), info.get("desc"),
            info.get("description"), record.get("recordDesc"), entry.get("reason"),
        ]
        intro = next((clean_text(str(x)) for x in intro_candidates if x and clean_text(str(x))), "")
        cover_candidates = [info.get("cover"), info.get("coverUrl"), info.get("picUrl"), entry.get("cover")]
        cover = next((str(x).strip() for x in cover_candidates if isinstance(x, str) and x.strip()), "")
        seen.add(book_id)
        result.append(
            {
                "book_id": book_id,
                "name": title,
                "intro": truncate_text(intro, 240),
                "cover": cover,
                "author": clean_text(str(info.get("author") or record.get("word") or "")),
                "source": "weread",
                "provider": "weread",
            }
        )
    return result


def truncate_text(text: str, length: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= length else text[: max(0, length - 1)].rstrip() + "…"


class WeReadClient:
    def __init__(self, credentials: WeReadCredentials, *, min_interval: float = 2.3, timeout: float = 25.0):
        if not credentials or not credentials.accessToken or not credentials.vid.isdigit():
            raise WeReadAuthError("没有有效的微信读书凭证，请先扫码登录")
        self.credentials = credentials
        self.timeout = timeout
        self.session = requests.Session()
        headers = {
            "accessToken": credentials.accessToken,
            "vid": str(credentials.vid),
            "User-Agent": ARTICLE_UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            **VERSION_HEADERS,
        }
        # 认证字段必须以当前凭证为准
        headers["accessToken"] = credentials.accessToken
        headers["vid"] = str(credentials.vid)
        self.session.headers.update(headers)
        self.limiter = RateLimiter(min_interval)
        self._request_lock = threading.Lock()
        self._chapters_deprecated = False
        self.last_cover_by_book: dict[str, dict[str, Any]] = {}

        # Web 端接口（/api/mp/cover 等）使用登录 Cookie 鉴权
        self.web_session = requests.Session()
        self.web_session.headers.update(
            {
                "User-Agent": BROWSER_UA,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": f"{WEB_BASE}/",
            }
        )
        for name, value in (
            ("wr_vid", str(credentials.vid)),
            ("wr_skey", credentials.skey or credentials.accessToken),
        ):
            if value:
                self.web_session.cookies.set(name, value, domain="weread.qq.com")

    def _get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._request_lock:
            self.limiter.wait()
            response = self.session.get(WEREAD_BASE + path, params=params, timeout=self.timeout, allow_redirects=False)
        if response.status_code in {401, 403}:
            raise WeReadAuthError(f"HTTP {response.status_code}: 登录状态可能已失效")
        if response.status_code == 429:
            raise WeReadRiskError("HTTP 429: 请求过于频繁")
        try:
            payload = response.json()
        except ValueError as exc:
            raise WeReadError(f"微信读书接口返回非 JSON (HTTP {response.status_code})") from exc
        if not isinstance(payload, dict):
            raise WeReadError("微信读书接口返回格式异常")
        _raise_weread_error(payload)
        if not response.ok:
            raise WeReadError(f"微信读书接口 HTTP {response.status_code}")
        return payload

    def _get_web_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        with self._request_lock:
            self.limiter.wait()
            response = self.web_session.get(WEB_BASE + path, params=params, timeout=self.timeout, allow_redirects=False)
        if response.status_code in {401, 403}:
            raise WeReadAuthError(f"HTTP {response.status_code}: 登录状态可能已失效")
        if response.status_code == 429:
            raise WeReadRiskError("HTTP 429: 请求过于频繁")
        try:
            payload = response.json()
        except ValueError as exc:
            raise WeReadError(f"微信读书接口返回非 JSON (HTTP {response.status_code})") from exc
        if not isinstance(payload, dict):
            raise WeReadError("微信读书接口返回格式异常")
        code = _to_int(payload.get("errCode") if "errCode" in payload else payload.get("errcode"), 0)
        if code:
            if code in {-2010, -2012, -2013}:
                raise WeReadAuthError(f"微信读书登录状态失效: {code}")
            if code in {-2041}:
                raise WeReadRiskError(f"微信读书返回错误 {code}")
            raise WeReadError(f"微信读书接口错误 {code}")
        if not response.ok:
            raise WeReadError(f"微信读书接口 HTTP {response.status_code}")
        return payload

    def _get_articles_via_cover(
        self,
        book_id: str,
        *,
        known_entries: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """旧版 /mp/chapters 下线后，用 Web 封面接口取最新文章，再用 /review/single 补全元信息。"""
        cover = self._get_web_json("/api/mp/cover", {"bookId": book_id})
        review_id = str(cover.get("reviewId") or "").strip()
        if not review_id:
            return []
        known = known_entries.get(review_id) if known_entries else None
        if known is not None:
            # 该文章已入库：封面接口的 reviewId 足够还原文章身份，不再请求 /review/single
            token = _token_from_review_id(review_id, book_id)
            known_url = str(known.get("url") or "").strip()
            if known_url:
                display_url = known_url
                _, fetch_url = _fix_article_urls(known_url, token)
            else:
                display_url, fetch_url = _fix_article_urls("", token)
            published = parse_datetime(known.get("published_at"))
            article = {
                "review_id": review_id,
                "title": clean_text(str(cover.get("title") or known.get("title") or "")),
                "url": display_url,
                "fetch_url": fetch_url or display_url,
                "summary": "",
                "cover_url": str(cover.get("pic") or ""),
                "published_at": int(published.timestamp()) if published else 0,
                "original_id": token,
                "author": str(cover.get("name") or ""),
                "book_id": book_id,
                "raw": {"cover": cover, "cached": True},
            }
            self.last_cover_by_book[book_id] = article
            return [article]
        payload = self.get_review_single(review_id)
        review = payload.get("review") if isinstance(payload.get("review"), dict) else {}
        review = dict(review or {})
        mp_info = dict(review.get("mpInfo") or {}) if isinstance(review.get("mpInfo"), dict) else {}
        mp_info.setdefault("title", str(cover.get("title") or ""))
        mp_info.setdefault("mp_name", str(cover.get("name") or ""))
        mp_info.setdefault("pic_url", str(cover.get("pic") or ""))
        if not mp_info.get("originalId"):
            token = _token_from_review_id(review_id, book_id)
            if token:
                mp_info["originalId"] = token
        review["reviewId"] = str(review.get("reviewId") or review_id)
        review["mpInfo"] = mp_info
        article = _parse_article_entry({"reviewId": review_id, "review": review}, book_id)
        if not article:
            return []
        self.last_cover_by_book[book_id] = article
        return [article]

    def get_articles(
        self,
        book_id: str,
        *,
        count: int = 20,
        offset: int | None = None,
        synckey: int = 0,
        known_entries: dict[str, dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        book_id = normalize_book_id(book_id)
        count = max(1, min(int(count), 50))
        if self._chapters_deprecated:
            return self._get_articles_via_cover(book_id, known_entries=known_entries) if offset in (None, 0) else []
        if offset is None:
            params = {"bookId": book_id, "count": count, "synckey": max(int(synckey), 0)}
        else:
            params = {"bookId": book_id, "count": count, "offset": max(int(offset), 0)}
        try:
            payload = self._get_json("/mp/chapters", params)
            return parse_articles_payload(payload, book_id)
        except WeReadRiskError:
            # 微信读书已下线旧的移动端文章目录接口（-2041），改走当前可用的 Web 接口
            self._chapters_deprecated = True
            if offset not in (None, 0):
                return []
            return self._get_articles_via_cover(book_id, known_entries=known_entries)

    def get_review_single(self, review_id: str) -> dict[str, Any]:
        payload = self._get_json(
            "/review/single",
            {
                "reviewId": str(review_id),
                "commentsCount": 10,
                "commentsDirection": 0,
                "likesCount": 10,
                "likesDirection": 0,
                "synckey": 0,
            },
        )
        return payload

    def search_public_accounts(self, keyword: str, *, count: int = 10, max_idx: int = 0) -> list[dict[str, Any]]:
        """按名称搜索公众号（微信读书 scope=2），需要有效的微信读书登录态。"""
        keyword = clean_text(keyword)
        if not keyword:
            raise WeReadError("请输入要搜索的公众号名称")
        count = max(1, min(int(count), 20))
        payload = self._get_json(
            "/store/search",
            {
                "keyword": keyword,
                "scope": 2,
                "count": count,
                "maxIdx": max(0, int(max_idx)),
            },
        )
        _raise_weread_error(payload)
        accounts = parse_public_account_search(payload)
        if not accounts:
            # 某些账号画像下 scope=2 返回空，则回退到全站搜索并只保留公众号结果
            fallback = self._get_json(
                "/store/search",
                {
                    "keyword": keyword,
                    "scope": 0,
                    "count": count,
                    "maxIdx": max(0, int(max_idx)),
                },
            )
            _raise_weread_error(fallback)
            accounts = parse_public_account_search(fallback)
        return accounts

    def resolve_article_url(self, review_id: str) -> str:
        payload = self.get_review_single(review_id)
        review = payload.get("review") if isinstance(payload.get("review"), dict) else payload
        mp_info = review.get("mpInfo") if isinstance(review.get("mpInfo"), dict) else {}
        original_id = str(mp_info.get("originalId") or "").strip()
        url = ""
        for candidate in (mp_info.get("doc_url"), mp_info.get("docUrl"), mp_info.get("url"), review.get("url")):
            if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
                url = candidate
                break
        display_url, _ = _fix_article_urls(url, original_id)
        return display_url


# ---------------------------------------------------------------------------
# 从文章链接解析公众号 BID
# ---------------------------------------------------------------------------

def _pad_b64(value: str) -> str:
    value = value.strip()
    return value + "=" * ((4 - len(value) % 4) % 4)


def decode_biz(value: str) -> str:
    value = unquote(value).strip()
    try:
        decoded = base64.b64decode(_pad_b64(value), validate=False).decode("utf-8").strip()
    except Exception as exc:
        raise WeReadError("biz 不是有效 Base64") from exc
    if not decoded.isdigit():
        raise WeReadError("biz 解码结果不是数字公众号 ID")
    return decoded


def _biz_from_url(url: str) -> str:
    try:
        query = parse_qs(urlparse(url).query)
        return str((query.get("__biz") or query.get("biz") or [""])[0]).strip()
    except Exception:
        return ""


def wechat_profile_url(article_url: str = "", book_id: str = "") -> str:
    """仅用微信原文的账号标识或已绑定的微信读书 ID 生成主页链接。"""
    number = ""
    try:
        if urlparse(article_url or "").hostname == "mp.weixin.qq.com":
            number = decode_biz(_biz_from_url(article_url))
    except (WeReadError, ValueError):
        pass
    if not number:
        number = (book_id or "").removeprefix("MP_WXS_")
    if not re.fullmatch(r"[0-9]{5,16}", number):
        return ""
    biz = base64.b64encode(number.encode("ascii")).decode("ascii")
    return f"https://mp.weixin.qq.com/mp/profile_ext?action=home&__biz={biz}#wechat_redirect"


def _extract_biz_from_html(html_text: str) -> str:
    patterns = (
        r"(?:window\.)?biz\s*=\s*['\"]([^'\"]+)['\"]",
        r"var\s+biz\s*=\s*['\"]([^'\"]+)['\"]",
        r"__biz\s*=\s*['\"]([^'\"]+)['\"]",
        r"(?:window\.)?msg_link\s*=\s*['\"](.+?)['\"]\s*;",
        r"var\s+msg_link\s*=\s*['\"](.+?)['\"]\s*;",
    )
    for pattern in patterns:
        m = re.search(pattern, html_text, flags=re.I | re.S)
        if not m:
            continue
        value = html_lib.unescape(m.group(1)).replace(r"\/", "/")
        if "__biz=" in value:
            return _biz_from_url(value)
        if value and not value.startswith("http"):
            return value
    # 兜底：任意嵌入的完整文章链接
    m = re.search(r"https?://mp\.weixin\.qq\.com/s\?[^\"'<>\s]+", html_text, flags=re.I)
    if m:
        return _biz_from_url(html_lib.unescape(m.group(0)))
    return ""


def resolve_book_id_from_url(url: str, *, timeout: float = 25.0) -> dict[str, Any]:
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() != "mp.weixin.qq.com":
        raise WeReadError("请粘贴 mp.weixin.qq.com 的公众号文章链接")
    if not parsed.path.startswith("/s"):
        raise WeReadError("只支持 mp.weixin.qq.com/s... 文章链接")
    direct_biz = _biz_from_url(url)
    if direct_biz:
        bid = decode_biz(direct_biz)
        return {"book_id": f"MP_WXS_{bid}", "biz": direct_biz, "method": "url-query", "title": "", "account_name": ""}

    session = requests.Session()
    response = session.get(
        url,
        timeout=timeout,
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "zh-CN,zh;q=0.9"},
        allow_redirects=True,
    )
    if response.status_code == 429:
        raise WeReadError("微信文章页面返回 HTTP 429，请稍后再试")
    response.raise_for_status()
    text = response.text
    for marker in ("当前环境异常，完成验证后即可继续访问", "访问过于频繁", "操作频繁"):
        if marker in text:
            raise WeReadError("微信文章页面要求人工验证，未尝试绕过；请稍后重试")
    biz = _extract_biz_from_html(text)
    if not biz:
        raise WeReadError("未能从文章页面提取 __biz，请换一篇该公众号的普通文章链接")
    bid = decode_biz(biz)
    soup = BeautifulSoup(text, "html.parser")
    title = ""
    account = ""
    title_node = soup.select_one("#activity-name") or soup.select_one("h1.rich_media_title")
    if title_node:
        title = clean_text(title_node.get_text(" ", strip=True))
    account_node = soup.select_one("#js_name") or soup.select_one(".rich_media_meta_nickname")
    if account_node:
        account = clean_text(account_node.get_text(" ", strip=True))
    if not title:
        meta = soup.find("meta", attrs={"property": "og:title"})
        if meta:
            title = clean_text(str(meta.get("content") or ""))
    if not account:
        m = re.search(r"(?:var\s+)?nickname\s*=\s*['\"](.+?)['\"]\s*;", text, flags=re.I | re.S)
        if m:
            account = clean_text(html_lib.unescape(m.group(1)))
    return {"book_id": f"MP_WXS_{bid}", "biz": biz, "method": "html", "title": title, "account_name": account}


def stored_credentials_info() -> dict[str, Any] | None:
    creds = CredentialStore().load()
    if not creds or not creds.accessToken:
        return None
    return {"name": creds.name or creds.vid, "vid": creds.vid, "updatedAt": creds.updatedAt}


def refresh_credentials_if_possible() -> WeReadCredentials | None:
    store = CredentialStore()
    creds = store.load()
    if not creds:
        return None
    try:
        refreshed = WeReadAuthClient().refresh(creds)
        store.save(refreshed)
        return refreshed
    except Exception:
        return None
