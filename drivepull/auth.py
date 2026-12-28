"""구글 계정 로그인 (OAuth 2.0 데스크톱 앱 방식)."""
from __future__ import annotations

import json
import os
import threading
from typing import Optional

import requests

from .config import CLIENT_SECRET_PATH, LEGACY_TOKEN_PATH, TOKEN_PATH
from .log import log
from .secret import protect, unprotect


class LoginExpired(Exception):
    """저장된 로그인이 만료되거나 취소됨 (다시 로그인해야 함)."""


def _kind(e: BaseException) -> str:
    return type(e).__name__ if (type(e).__module__ or "").startswith("google.auth") else ""


def _expired(e: BaseException) -> bool:
    """로그인이 정말 만료·취소된 것인지. 구글 서버가 잠깐 오류를 낸 것(retryable)은 만료가 아니다."""
    return _kind(e) == "RefreshError" and not getattr(e, "retryable", False)

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",  # 공유받은 파일 목록·다운로드
    "https://www.googleapis.com/auth/drive.file",      # 할당량 초과 시 내 드라이브에 임시 사본 생성·삭제
]


def load_client_config() -> Optional[dict]:
    """빌드 시 넣은 클라이언트 정보 → 사용자가 불러온 client_secret.json 순으로 찾는다."""
    if CLIENT_SECRET_PATH.exists():
        try:
            return json.loads(CLIENT_SECRET_PATH.read_text(encoding="utf-8"))
        except ValueError:
            pass
    try:
        from . import _client_config  # type: ignore  # CI에서 생성
        if getattr(_client_config, "CLIENT_ID", ""):
            return {
                "installed": {
                    "client_id": _client_config.CLIENT_ID,
                    "client_secret": _client_config.CLIENT_SECRET,
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://localhost"],
                }
            }
    except ImportError:
        pass
    return None


def import_client_secret(path: str) -> None:
    data = json.loads(open(path, "r", encoding="utf-8").read())
    if "installed" not in data:
        raise ValueError("데스크톱 앱 유형의 OAuth 클라이언트 JSON이 아닙니다 (\"installed\" 항목 없음)")
    CLIENT_SECRET_PATH.write_text(json.dumps(data), encoding="utf-8")


def login_message(e: BaseException) -> str:
    """로그인하다 난 오류를 사람이 알아볼 말로."""
    text = str(e)
    if type(e).__name__ == "WSGITimeoutError":
        return "브라우저에서 로그인을 마치지 않아서 시간이 초과됐어요"
    if "access_denied" in text:
        return "구글 화면에서 취소했거나, 이 계정이 테스트 사용자로 등록돼 있지 않아요"
    if "scope has changed" in text.lower():
        return "드라이브 권한이 빠졌어요. 다시 로그인하면서 권한 항목을 모두 체크해 주세요"
    if isinstance(e, requests.RequestException):
        return "인터넷 연결을 확인해 주세요"
    return text or e.__class__.__name__


def _request():
    """로그인 확인용 요청. 기본은 120초까지 기다려서, 인터넷이 불안하면 앱을 켠 뒤 한참 동안 아무것도 받지 못한다."""
    from functools import partial

    from google.auth.transport.requests import Request
    return partial(Request(), timeout=20)


class GoogleAuth:
    def __init__(self) -> None:
        self.creds = None
        self.email: str = ""
        self.name: str = ""
        self.expired = False        # 로그인이 만료돼서 다시 로그인이 필요함
        self._lock = threading.Lock()       # 토큰을 새로 받는 동안 (구글 응답을 기다리므로 길 수 있음)
        self._state = threading.Lock()      # 로그인 정보를 바꾸거나 저장하는 짧은 순간. 화면에서는 이것만 기다린다

    @property
    def logged_in(self) -> bool:
        return self.creds is not None

    def has_client(self) -> bool:
        return load_client_config() is not None

    def _read(self) -> Optional[dict]:
        """저장된 로그인 정보. 암호화된 파일이 없으면 예전 버전의 평문 파일을 읽어 암호화해 둔다."""
        try:
            if TOKEN_PATH.exists():
                return json.loads(unprotect(TOKEN_PATH.read_bytes()))
            if LEGACY_TOKEN_PATH.exists():
                return {"creds": json.loads(LEGACY_TOKEN_PATH.read_text(encoding="utf-8")), "legacy": True}
        except (OSError, ValueError) as e:
            log.warning("저장된 로그인을 읽지 못함: %s", e)
        return None

    def load(self) -> bool:
        data = self._read()
        if not data:
            return False
        try:
            from google.oauth2.credentials import Credentials
            self.creds = Credentials.from_authorized_user_info(data["creds"], SCOPES)
        except Exception as e:  # noqa: BLE001  파일이 깨짐
            log.warning("저장된 로그인 형식 오류: %s", e)
            self.creds = None
            return False
        self.email, self.name = data.get("email", ""), data.get("name", "")
        if data.get("legacy"):
            self._save(self.creds)
        try:
            self._ensure_valid(self.creds)
        except Exception as e:  # noqa: BLE001
            if _expired(e) or isinstance(e, LoginExpired):
                log.warning("로그인 만료: %s", e)
                self.creds = None
                self.expired = True
                self._forget()        # 한 번 알리면 됨: 다음에 켤 때는 그냥 로그아웃 상태
                return False
            log.info("로그인 확인을 나중으로 미룸 (인터넷 연결 없음): %s", e)
            return True          # 인터넷이 없을 뿐: 로그인은 유지하고 연결되면 다시 확인
        self._fetch_profile()
        return True

    def login(self) -> None:
        cfg = load_client_config()
        if cfg is None:
            raise RuntimeError("OAuth 클라이언트가 설정되지 않았습니다. 설정에서 client_secret.json을 불러와 주세요.")
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_config(cfg, SCOPES)
        creds = flow.run_local_server(
            port=0,
            open_browser=True,
            prompt="consent",
            authorization_prompt_message="",
            success_message="DRIVEPULL 로그인이 완료되었습니다. 이 창은 닫아도 됩니다.",
            timeout_seconds=300,
        )
        if creds is None:
            raise RuntimeError("로그인 시간이 초과되었습니다")
        with self._state:
            self.creds = creds
            self.expired = False
        self._save(creds)
        self._fetch_profile()
        log.info("구글 로그인")

    def logout(self) -> None:
        # 토큰을 새로 받는 중이어도 기다리지 않는다 (_lock 을 쓰면 인터넷이 불안할 때 화면이 그동안 멈춤)
        with self._state:
            token = getattr(self.creds, "token", None) if self.creds is not None else None
            if token:       # 구글 쪽 권한 취소는 뒤에서 (인터넷이 느리거나 없을 때 화면이 멈추지 않게)
                def revoke():
                    try:
                        requests.post("https://oauth2.googleapis.com/revoke", params={"token": token}, timeout=10)
                    except requests.RequestException:
                        pass
                threading.Thread(target=revoke, daemon=True).start()
            self.creds = None
            self.email = ""
            self.name = ""
            self.expired = False
            self._forget()
        log.info("구글 로그아웃")

    @staticmethod
    def _forget() -> None:
        for p in (TOKEN_PATH, LEGACY_TOKEN_PATH):
            try:
                os.remove(p)
            except OSError:
                pass

    def _save(self, creds) -> None:
        """암호화해서 저장하고, 예전 버전이 남긴 평문 파일은 지운다. 그 사이에 로그아웃했거나 다른 계정으로 바꿨으면 저장하지 않는다."""
        with self._state:
            if creds is not None and creds is self.creds:
                self._write(creds)

    def _write(self, creds) -> None:
        data = {"creds": json.loads(creds.to_json()), "email": self.email, "name": self.name}
        tmp = TOKEN_PATH.with_suffix(".tmp")
        try:
            blob = protect(json.dumps(data).encode("utf-8"))
            tmp.unlink(missing_ok=True)
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
                f.write(blob)               # 다른 계정은 읽을 수 없는 파일로 (Windows 는 내용도 암호화)
            os.replace(tmp, TOKEN_PATH)
        except OSError as e:
            log.warning("로그인 저장 실패: %s", e)
            return
        try:
            os.remove(LEGACY_TOKEN_PATH)
        except OSError:
            pass

    def _ensure_valid(self, creds) -> None:
        if creds is not None and not creds.valid:
            creds.refresh(_request())
            self._save(creds)

    def headers(self) -> dict:
        with self._lock:
            creds = self.creds
            if creds is None:
                return {}
            if self.expired:
                raise LoginExpired()
            try:
                self._ensure_valid(creds)
            except Exception as e:  # noqa: BLE001
                self._check(e, creds)
                raise
            return {"Authorization": f"Bearer {creds.token}"} if creds is self.creds else {}

    def _check(self, e: BaseException, creds) -> None:
        """로그인이 만료된 오류면 표시하고 LoginExpired. (그 사이 로그아웃했거나 다시 로그인했으면 표시하지 않음)"""
        if _expired(e):
            log.warning("로그인 만료: %s", e)
            with self._state:
                if creds is self.creds:
                    self.expired = True
            raise LoginExpired() from e

    def force_refresh(self) -> None:
        with self._lock:
            creds = self.creds
            if creds is None:
                return
            try:
                creds.refresh(_request())
            except Exception as e:  # noqa: BLE001
                self._check(e, creds)
                raise
            self._save(creds)

    def _fetch_profile(self) -> None:
        creds = self.creds
        try:
            r = requests.get("https://www.googleapis.com/drive/v3/about",
                             params={"fields": "user(emailAddress,displayName)"},
                             headers=self.headers(), timeout=15)
            if r.ok:
                u = r.json().get("user", {})
                with self._state:
                    if creds is not self.creds:
                        return            # 응답을 기다리는 동안 로그아웃하거나 다른 계정으로 바꿈
                    self.email = u.get("emailAddress", "")
                    self.name = u.get("displayName", "")
                self._save(creds)         # 인터넷 없이 켜도 계정 이름이 보이게
        except (requests.RequestException, LoginExpired):
            pass
        except Exception as e:  # noqa: BLE001
            if not _kind(e):
                raise
