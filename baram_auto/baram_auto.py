"""
바람의나라 자동화 툴 v1.0
2단계: 자동사냥 루프 (클릭 + 60분/122분 타이머 + 팝업 처리)
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import json
import os
import sys
import time
import threading
import logging
from datetime import datetime, date, timedelta
from pathlib import Path

# Windows 전용 모듈 (실행 환경 체크)
try:
    import win32gui
    import win32con
    import win32process
    import ctypes
    WIN32_AVAILABLE = True
except ImportError:
    WIN32_AVAILABLE = False

try:
    import cv2
    import numpy as np
    from PIL import ImageGrab, Image
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False

try:
    import pyautogui
    pyautogui.FAILSAFE = True   # 마우스 좌상단 → 즉시 종료
    pyautogui.PAUSE = 0.05
    PYAUTOGUI_AVAILABLE = True
except ImportError:
    PYAUTOGUI_AVAILABLE = False

try:
    import requests as _requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

# ─────────────────────────────────────────────
# 경로 설정
# ─────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
IMAGES_DIR = BASE_DIR / "images"
LOG_DIR = BASE_DIR / "log"
CONFIG_PATH = BASE_DIR / "config.json"

IMAGES_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

IMAGE_FILES = [
    "hunt_icon", "hunt_popup",
    "adv_complete", "adv_confirm", "adv_restart",
    "achievement_reward",
    "shrine_menu_btn", "shrine_icon", "shrine_altar", "shrine_reward",
    "hunting_reward",
    "guild_reward",
    "mining_icon", "mining_equipment",
]

GAME_WINDOW_TITLE = "Kingdom of the Winds"

# ── 타이머 상수 ──────────────────────────────
HUNT_TIMER_MIN  = 60    # 사냥의 길 수령 기준 (분)
POPUP_TIMER_MIN = 122   # 팝업 대기 시작 기준 (분)
POPUP_WAIT_MAX  = 5     # 팝업 최대 대기 (분)
FAIL_LIMIT      = 5     # 연속 이미지 탐색 실패 → 클라이언트 비활성

# ── 딜레이 상수 (실게임 테스트 후 조정) ─────
DELAY_FOCUS     = 0.30  # SetForegroundWindow 후 대기(초)
DELAY_HOTKEY    = 0.80  # 단축키 입력 후 UI 렌더 대기(초)
DELAY_CLICK     = 0.30  # 클릭 후 반응 대기(초)
DELAY_STEP      = 0.60  # 이미지 탐색 단계 간 대기(초)
DELAY_CLIENT    = 1.50  # 클라이언트 간 전환 대기(초)
DELAY_SHRINE    = 3.00  # 신수유적 엔터 후 연출 대기(초)

# ── 이미지 인식 기본 유사도 ──────────────────
DEFAULT_SIMILARITY = 0.85


# ─────────────────────────────────────────────
# Logger
# ─────────────────────────────────────────────
class Logger:
    def __init__(self, log_callback=None):
        self.log_callback = log_callback
        today = datetime.now().strftime("%Y-%m-%d")
        log_path = LOG_DIR / f"{today}.txt"
        logging.basicConfig(
            filename=str(log_path),
            level=logging.INFO,
            format="[%(asctime)s] %(message)s",
            datefmt="%H:%M:%S",
            encoding="utf-8",
        )
        self.logger = logging.getLogger("baram")

    def info(self, msg):
        self.logger.info(msg)
        self._emit(msg)

    def warning(self, msg):
        self.logger.warning(f"⚠ {msg}")
        self._emit(f"⚠ {msg}")

    def error(self, msg):
        self.logger.error(f"❌ {msg}")
        self._emit(f"❌ {msg}")

    def _emit(self, msg):
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] {msg}"
        if self.log_callback:
            self.log_callback(line)


# ─────────────────────────────────────────────
# TelegramNotifier
# ─────────────────────────────────────────────
class TelegramNotifier:
    def __init__(self, cfg: dict, logger: "Logger"):
        self.cfg = cfg
        self.logger = logger

    def _enabled(self, key: str) -> bool:
        return self.cfg.get("notify", {}).get(key, True)

    def send(self, msg: str, key: str = "error"):
        if not REQUESTS_AVAILABLE:
            return
        token = self.cfg.get("bot_token", "").strip()
        chat_id = self.cfg.get("chat_id", "").strip()
        if not token or not chat_id:
            return
        if not self._enabled(key):
            return
        threading.Thread(target=self._post, args=(token, chat_id, msg), daemon=True).start()

    def _post(self, token: str, chat_id: str, msg: str):
        try:
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            _requests.post(url, data={"chat_id": chat_id, "text": msg}, timeout=10)
        except Exception as e:
            self.logger.error(f"텔레그램 전송 실패: {e}")


# ─────────────────────────────────────────────
# DailyCounter — 기능별 일일 카운트 (JSON 저장)
# ─────────────────────────────────────────────
class DailyCounter:
    """
    count_YYYY-MM-DD.json 구조:
    {
      "hunting_road": {"1": true, "2": false, ...},  # 클라이언트별 수령 여부
      ...
    }
    """

    def __init__(self):
        self._today = str(date.today())
        self._data: dict = {}
        self._lock = threading.Lock()
        self._load()

    def _path(self) -> Path:
        return LOG_DIR / f"count_{self._today}.json"

    def _load(self):
        p = self._path()
        if p.exists():
            with open(p, encoding="utf-8") as f:
                self._data = json.load(f)
        else:
            self._data = {}

    def _save(self):
        with open(self._path(), "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)

    def _check_date(self):
        today = str(date.today())
        if today != self._today:
            self._today = today
            self._data = {}
            self._save()

    def is_done(self, feature: str, client_id: int | str) -> bool:
        with self._lock:
            self._check_date()
            return self._data.get(feature, {}).get(str(client_id), False)

    def mark_done(self, feature: str, client_id: int | str):
        with self._lock:
            self._check_date()
            self._data.setdefault(feature, {})[str(client_id)] = True
            self._save()

    # ── 환수의 모험 슬롯별 카운트 ─────────────
    def adv_count(self, client_id: int | str, slot: int) -> int:
        """0~2 반환 (slot: 1~4)"""
        with self._lock:
            self._check_date()
            return self._data.get("adventure", {}).get(f"{client_id}_{slot}", 0)

    def adv_increment(self, client_id: int | str, slot: int):
        with self._lock:
            self._check_date()
            key = f"{client_id}_{slot}"
            cur = self._data.setdefault("adventure", {}).get(key, 0)
            self._data["adventure"][key] = min(cur + 1, 2)
            self._save()

    def adv_slots_summary(self, client_id: int | str) -> list[int]:
        """슬롯 1~4의 카운트 리스트 반환 [c1, c2, c3, c4]"""
        with self._lock:
            self._check_date()
            adv = self._data.get("adventure", {})
            return [adv.get(f"{client_id}_{s}", 0) for s in range(1, 5)]

    def reset(self):
        """자정 수동 초기화"""
        with self._lock:
            self._today = str(date.today())
            self._data = {}
            self._save()


# ─────────────────────────────────────────────
# ImageMatcher
# ─────────────────────────────────────────────
class ImageMatcher:
    def __init__(self, logger: Logger, similarity: float = 0.85):
        self.logger = logger
        self.similarity = similarity
        self._cache: dict[str, np.ndarray | None] = {}

    def load_template(self, name: str):
        """이미지 파일 로드 (캐시)"""
        if name in self._cache:
            return self._cache[name]
        path = IMAGES_DIR / f"{name}.png"
        if not path.exists():
            self._cache[name] = None
            return None
        img = cv2.imread(str(path), cv2.IMREAD_COLOR)
        self._cache[name] = img
        return img

    def reload_all(self):
        """캐시 초기화 (이미지 재등록 후 호출)"""
        self._cache.clear()

    def find_in_region(self, name: str, region: tuple) -> tuple | None:
        """
        클라이언트 영역 내 이미지 탐색
        region: (x1, y1, x2, y2)
        반환: (center_x, center_y) or None
        """
        if not CV2_AVAILABLE:
            self.logger.error("opencv/pillow 미설치 — 이미지 탐색 불가")
            return None

        template = self.load_template(name)
        if template is None:
            self.logger.warning(f"{name}.png 미등록")
            return None

        x1, y1, x2, y2 = region
        screenshot = ImageGrab.grab(bbox=(x1, y1, x2, y2))
        screen_np = cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2BGR)

        result = cv2.matchTemplate(screen_np, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)

        if max_val >= self.similarity:
            th, tw = template.shape[:2]
            cx = x1 + max_loc[0] + tw // 2
            cy = y1 + max_loc[1] + th // 2
            return (cx, cy)
        return None

    def click_if_found(self, name: str, region: tuple, action_callback=None) -> bool:
        """탐색 후 발견 시 클릭. 실패 시 로그."""
        pos = self.find_in_region(name, region)
        if pos:
            if action_callback:
                action_callback(pos)
            return True
        self.logger.warning(f"{name} 미발견 (영역: {region})")
        return False


# ─────────────────────────────────────────────
# ClientMapper
# ─────────────────────────────────────────────
class ClientMapper:
    def __init__(self, clients: list, logger: Logger):
        self.clients = clients  # [{"id":1, "enabled":True, "region":None, "hwnd":None}, ...]
        self.logger = logger
        self._callbacks: list = []

    def add_mapping_callback(self, cb):
        self._callbacks.append(cb)

    def _notify(self):
        for cb in self._callbacks:
            cb()

    def scan_windows(self) -> list[dict]:
        """'Kingdom of the Winds' 창 전체 스캔"""
        if not WIN32_AVAILABLE:
            self.logger.warning("pywin32 미설치 — HWND 매핑 불가 (시뮬레이션 모드)")
            return []

        found = []

        def enum_cb(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd)
                if GAME_WINDOW_TITLE in title:
                    rect = win32gui.GetWindowRect(hwnd)
                    found.append({"hwnd": hwnd, "rect": rect, "title": title})

        win32gui.EnumWindows(enum_cb, None)
        return found

    def auto_map(self):
        """등록된 영역 기준으로 HWND 자동 매핑"""
        windows = self.scan_windows()
        mapped = 0

        for client in self.clients:
            client["hwnd"] = None
            region = client.get("region")
            if not region or not client["enabled"]:
                continue

            rx1, ry1, rx2, ry2 = region
            matched = False
            for w in windows:
                wx1, wy1, wx2, wy2 = w["rect"]
                # 창 위치가 등록 영역과 겹치는지 확인 (중심점 기준)
                wcx = (wx1 + wx2) // 2
                wcy = (wy1 + wy2) // 2
                if rx1 <= wcx <= rx2 and ry1 <= wcy <= ry2:
                    client["hwnd"] = w["hwnd"]
                    matched = True
                    mapped += 1
                    self.logger.info(f"C{client['id']} 매핑 완료 (HWND: {w['hwnd']})")
                    break

            if not matched and region:
                self.logger.warning(f"C{client['id']} 매핑 실패 — 창을 찾을 수 없음")

        self._notify()
        return mapped

    def focus_client(self, client_id: int) -> bool:
        """SetForegroundWindow + 재시도 최대 3회"""
        if not WIN32_AVAILABLE:
            return True  # 시뮬레이션 모드

        client = next((c for c in self.clients if c["id"] == client_id), None)
        if not client or not client.get("hwnd"):
            self.logger.error(f"C{client_id} HWND 없음 — 포커스 불가")
            return False

        hwnd = client["hwnd"]
        for attempt in range(3):
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.3)
                if win32gui.GetForegroundWindow() == hwnd:
                    return True
            except Exception as e:
                self.logger.warning(f"C{client_id} 포커스 시도 {attempt+1}/3 실패: {e}")
            time.sleep(0.2)

        self.logger.error(f"C{client_id} 포커스 3회 실패")
        return False

    def is_mapped(self, client_id: int) -> bool:
        client = next((c for c in self.clients if c["id"] == client_id), None)
        return client is not None and client.get("hwnd") is not None


# ─────────────────────────────────────────────
# AutoHuntEngine — 자동사냥 메인 루프
# ─────────────────────────────────────────────
class AutoHuntEngine:
    """
    플로우:
      클라이언트 N hunt_icon 탐색 → 클릭
      → 60분: 사냥의 길 수령 (조건부)
      → 122분: hunt_popup 대기 최대 5분
      → 팝업 처리 → 다음 클라이언트
    """

    def __init__(
        self,
        clients: list,
        features: dict,
        mapper: "ClientMapper",
        matcher: "ImageMatcher",
        counter: DailyCounter,
        notifier: TelegramNotifier,
        logger: Logger,
        status_callback=None,   # (client_id, elapsed_sec, phase) → None
    ):
        self.clients = clients
        self.features = features
        self.mapper = mapper
        self.matcher = matcher
        self.counter = counter
        self.notifier = notifier
        self.logger = logger
        self.status_callback = status_callback

        self._stop_event = threading.Event()
        self.pause_flag = False          # 일일기능이 True로 설정 → 타이머 일시정지
        self._thread: threading.Thread | None = None

        # 클라이언트별 연속 실패 카운트
        self._fail_counts: dict[int, int] = {c["id"]: 0 for c in clients}

    # ── 외부 제어 ──────────────────────────────
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self.run_loop, daemon=True, name="AutoHunt")
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ── 메인 루프 ─────────────────────────────
    def run_loop(self):
        self.logger.info("자동사냥 루프 시작")
        while not self._stop_event.is_set():
            active = [c for c in self.clients if c.get("enabled") and c.get("hwnd")]
            if not active:
                self.logger.warning("활성 클라이언트 없음 — 30초 후 재시도")
                self._sleep(30)
                continue

            for client in active:
                if self._stop_event.is_set():
                    break
                self._run_client(client)

        self.logger.info("자동사냥 루프 종료")

    def _run_client(self, client: dict):
        cid = client["id"]
        region = client["region"]

        # 포커스
        if not self.mapper.focus_client(cid):
            self._record_fail(client)
            return

        # hunt_icon 클릭
        pos = self.matcher.find_in_region("hunt_icon", region)
        if not pos:
            self.logger.warning(f"C{cid} hunt_icon 미발견")
            self._record_fail(client)
            return

        self._click(pos)
        self._reset_fail(cid)
        self.logger.info(f"C{cid} 자동사냥 시작")
        self.notifier.send(f"[C{cid}] 자동사냥 시작", key="auto_hunt")

        hunt_done_60 = False
        start_time = time.monotonic()

        # 60분 / 122분 타이머 루프
        while not self._stop_event.is_set():
            self._wait_if_paused()
            elapsed = time.monotonic() - start_time  # pause_flag 중에도 monotonic 진행
            elapsed_min = elapsed / 60

            # 상태 콜백 (GUI 업데이트)
            if self.status_callback:
                phase = "hunt_60" if elapsed_min < HUNT_TIMER_MIN else "hunt_122"
                self.status_callback(cid, elapsed, phase)

            # 60분: 사냥의 길 수령
            if not hunt_done_60 and elapsed_min >= HUNT_TIMER_MIN:
                if self.features.get("hunting_road", True):
                    self._do_hunting_road(client)
                hunt_done_60 = True

            # 122분: 팝업 대기
            if elapsed_min >= POPUP_TIMER_MIN:
                self._handle_popup(client)
                break

            self._sleep(3)

    # ── 사냥의 길 수령 ─────────────────────────
    def _do_hunting_road(self, client: dict):
        cid = client["id"]
        if self.counter.is_done("hunting_road", cid):
            self.logger.info(f"C{cid} 사냥의 길 — 당일 완료, 스킵")
            return

        if not self.mapper.focus_client(cid):
            return

        self.logger.info(f"C{cid} 사냥의 길 수령 시작")
        self._hotkey("ctrl", "shift", "e")
        time.sleep(DELAY_HOTKEY)

        found = self.matcher.click_if_found(
            "hunting_reward", client["region"],
            action_callback=lambda pos: self._click(pos)
        )
        if found:
            time.sleep(DELAY_CLICK)
            self._press("escape")
            self.counter.mark_done("hunting_road", cid)
            self.logger.info(f"C{cid} 사냥의 길 수령 완료 ✅")
            self.notifier.send(f"[C{cid}] 사냥의 길 수령 완료", key="hunting_road")
        else:
            self.logger.warning(f"C{cid} 사냥의 길 hunting_reward 미발견")
            self.notifier.send(f"[C{cid}] 사냥의 길 hunting_reward 미발견 ⚠", key="error")

    # ── 팝업 처리 ─────────────────────────────
    def _handle_popup(self, client: dict):
        cid = client["id"]
        region = client["region"]
        deadline = time.monotonic() + POPUP_WAIT_MAX * 60

        self.logger.info(f"C{cid} hunt_popup 대기 (최대 {POPUP_WAIT_MAX}분)")
        if self.status_callback:
            self.status_callback(cid, 0, "popup_wait")

        while not self._stop_event.is_set():
            pos = self.matcher.find_in_region("hunt_popup", region)
            if pos:
                self._click(pos)
                time.sleep(0.5)
                self.logger.info(f"C{cid} hunt_popup 처리 완료")
                return

            if time.monotonic() > deadline:
                msg = f"[C{cid}] 자동사냥 팝업 {POPUP_WAIT_MAX}분 미감지 — 강제 다음 클라이언트 이동"
                self.logger.error(msg)
                self.notifier.send(msg, key="error")
                return

            self._sleep(5)

    # ── 연속 실패 관리 ────────────────────────
    def _record_fail(self, client: dict):
        cid = client["id"]
        self._fail_counts[cid] = self._fail_counts.get(cid, 0) + 1
        if self._fail_counts[cid] >= FAIL_LIMIT:
            client["enabled"] = False
            msg = f"[C{cid}] 연속 {FAIL_LIMIT}회 실패 — 클라이언트 비활성"
            self.logger.error(msg)
            self.notifier.send(msg, key="error")

    def _reset_fail(self, cid: int):
        self._fail_counts[cid] = 0

    # ── 유틸 ──────────────────────────────────
    def _click(self, pos: tuple):
        if PYAUTOGUI_AVAILABLE:
            pyautogui.click(pos[0], pos[1])
        else:
            self.logger.warning(f"pyautogui 미설치 — click({pos}) 스킵")

    def _hotkey(self, *keys):
        if PYAUTOGUI_AVAILABLE:
            pyautogui.hotkey(*keys)
        else:
            self.logger.warning(f"pyautogui 미설치 — hotkey{keys} 스킵")

    def _press(self, key: str):
        if PYAUTOGUI_AVAILABLE:
            pyautogui.press(key)
        else:
            self.logger.warning(f"pyautogui 미설치 — press({key}) 스킵")

    def _sleep(self, sec: float):
        """stop_event를 감시하며 슬립"""
        self._stop_event.wait(timeout=sec)

    def _wait_if_paused(self):
        """pause_flag가 True인 동안 대기 (타이머 일시정지)"""
        while self.pause_flag and not self._stop_event.is_set():
            time.sleep(0.5)


# ─────────────────────────────────────────────
# AdventureEngine — 환수의 모험 독립 스레드
# ─────────────────────────────────────────────
class AdventureEngine:
    """
    스케줄 시각(기본: 00:00 / 00:30 / 09:10 / 09:40)에 진입해
    전체 클라이언트의 슬롯 1~4를 순차 처리.
    자동사냥과 독립 스레드로 동작 (pause_flag 사용 안 함).
    """

    ADV_MAX = 2
    SLOT_DELAY   = DELAY_STEP
    CLIENT_DELAY = DELAY_CLIENT

    def __init__(
        self,
        clients: list,
        features: dict,
        adv_times: list[str],
        mapper: "ClientMapper",
        matcher: "ImageMatcher",
        counter: DailyCounter,
        notifier: TelegramNotifier,
        logger: Logger,
        adv_status_callback=None,   # (client_id, slots: list[int]) → None
    ):
        self.clients = clients
        self.features = features
        self.adv_times = adv_times          # ["00:00", "00:30", "09:10", "09:40"]
        self.mapper = mapper
        self.matcher = matcher
        self.counter = counter
        self.notifier = notifier
        self.logger = logger
        self.adv_status_callback = adv_status_callback

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._fired: set[str] = set()       # 당일 이미 실행된 시각 (HH:MM)

    # ── 외부 제어 ──────────────────────────────
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self.schedule_loop, daemon=True, name="Adventure"
        )
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ── 스케줄 감시 루프 ──────────────────────
    def schedule_loop(self):
        self.logger.info("환수의 모험 스케줄러 시작")
        last_date = str(date.today())

        while not self._stop_event.is_set():
            # 자정 초기화
            today = str(date.today())
            if today != last_date:
                self._fired.clear()
                last_date = today
                self.logger.info("환수의 모험 일일 카운트 초기화 (자정)")
                self.notifier.send("환수의 모험 카운트 자정 초기화", key="midnight_reset")

            now_hm = datetime.now().strftime("%H:%M")
            if now_hm in self.adv_times and now_hm not in self._fired:
                self._fired.add(now_hm)
                label = "메인" if self.adv_times.index(now_hm) % 2 == 0 else "백업"
                self.logger.info(f"환수의 모험 {now_hm} {label} 실행 시작")
                self.run_scan(label)

            self._stop_event.wait(timeout=20)   # 20초 간격으로 시각 확인

        self.logger.info("환수의 모험 스케줄러 종료")

    # ── 전체 클라이언트 순회 ──────────────────
    def run_scan(self, label: str = ""):
        if not self.features.get("adventure", True):
            self.logger.info("환수의 모험 기능 OFF — 스킵")
            return

        active = [c for c in self.clients if c.get("enabled") and c.get("hwnd")]
        if not active:
            self.logger.warning("환수의 모험: 활성 클라이언트 없음")
            return

        for client in active:
            if self._stop_event.is_set():
                break
            self.process_client(client, label)
            self._stop_event.wait(timeout=self.CLIENT_DELAY)

    # ── 클라이언트 1개 처리 ───────────────────
    def process_client(self, client: dict, label: str = ""):
        cid = client["id"]
        region = client["region"]

        if not self.mapper.focus_client(cid):
            return

        # 모험 창 진입
        if PYAUTOGUI_AVAILABLE:
            pyautogui.hotkey("ctrl", "shift", "r")
        else:
            self.logger.warning(f"C{cid} pyautogui 미설치 — Ctrl+Shift+R 스킵")
            return
        time.sleep(DELAY_HOTKEY)

        processed = 0
        for slot in range(1, 5):
            if self._stop_event.is_set():
                break
            done = self.process_slot(client, slot)
            if done:
                processed += 1
            self._stop_event.wait(timeout=self.SLOT_DELAY)

        # ESC로 창 닫기
        if PYAUTOGUI_AVAILABLE:
            pyautogui.press("escape")

        if processed > 0:
            self.logger.info(f"C{cid} 환수의 모험 {label} — {processed}슬롯 처리 완료")
            self.notifier.send(f"[C{cid}] 환수의 모험 {processed}슬롯 완료", key="adventure")
        else:
            self.logger.info(f"C{cid} 환수의 모험 {label} — 처리 슬롯 없음")

        # GUI 업데이트
        self._notify_status(cid)

    # ── 슬롯 1회 처리 ────────────────────────
    def process_slot(self, client: dict, slot: int) -> bool:
        """
        슬롯 처리 성공 시 True, 스킵/실패 시 False
        """
        cid = client["id"]
        region = client["region"]

        # 당일 2회 완료된 슬롯 스킵
        if self.counter.adv_count(cid, slot) >= self.ADV_MAX:
            return False

        # adv_complete 탐색
        pos = self.matcher.find_in_region("adv_complete", region)
        if not pos:
            return False     # 이 슬롯은 완료 상태 아님 → 스킵

        # adv_complete 클릭
        pyautogui.click(pos[0], pos[1])
        time.sleep(DELAY_STEP)

        # adv_confirm 클릭
        pos_confirm = self.matcher.find_in_region("adv_confirm", region)
        if not pos_confirm:
            self.logger.warning(f"C{cid} 슬롯{slot} adv_confirm 미발견")
            pyautogui.press("escape")
            return False
        pyautogui.click(pos_confirm[0], pos_confirm[1])
        time.sleep(DELAY_STEP)

        # adv_restart 클릭
        pos_restart = self.matcher.find_in_region("adv_restart", region)
        if not pos_restart:
            self.logger.warning(f"C{cid} 슬롯{slot} adv_restart 미발견")
            pyautogui.press("escape")
            return False
        pyautogui.click(pos_restart[0], pos_restart[1])
        time.sleep(DELAY_STEP)

        self.counter.adv_increment(cid, slot)
        cnt = self.counter.adv_count(cid, slot)
        self.logger.info(f"C{cid} 슬롯{slot} 재시작 ({cnt}/{self.ADV_MAX})")
        return True

    # ── GUI 콜백 ─────────────────────────────
    def _notify_status(self, cid: int):
        if self.adv_status_callback:
            slots = self.counter.adv_slots_summary(cid)
            self.adv_status_callback(cid, slots)


# ─────────────────────────────────────────────
# DailyTaskEngine — 일일기능 순차 실행
# ─────────────────────────────────────────────
class DailyTaskEngine:
    """
    1구간 순차: 출세가도(C) → 신수의 유적(D, pause) → 문파 보상(F, pause)
    채굴(G) 코드만 작성, 잠금 상태.
    """

    CLIENT_DELAY    = DELAY_CLIENT
    TASK_DELAY      = DELAY_STEP
    SHRINE_WAIT     = DELAY_SHRINE

    def __init__(
        self,
        clients: list,
        features: dict,
        mapper: "ClientMapper",
        matcher: "ImageMatcher",
        counter: DailyCounter,
        notifier: TelegramNotifier,
        logger: Logger,
        hunt_engine: "AutoHuntEngine | None" = None,
        schedule_callback=None,   # (feature: str, done: bool) → None
    ):
        self.clients = clients
        self.features = features
        self.mapper = mapper
        self.matcher = matcher
        self.counter = counter
        self.notifier = notifier
        self.logger = logger
        self.hunt_engine = hunt_engine
        self.schedule_callback = schedule_callback
        self._abort = False

    def stop(self):
        self._abort = True

    def _active(self) -> list:
        return [c for c in self.clients if c.get("enabled") and c.get("hwnd")]

    def _set_pause(self, flag: bool):
        if self.hunt_engine:
            self.hunt_engine.pause_flag = flag

    def _notify(self, feature: str, done: bool):
        if self.schedule_callback:
            self.schedule_callback(feature, done)

    # ── 구간 순차 실행 ────────────────────────
    def run_sequence(self, segment: int):
        self._abort = False
        self.logger.info(f"[{segment}구간] 일일기능 순차 시작")
        if segment == 1:
            self._run_achievement()
            if self._abort:
                return
            self._run_shrine()
            if self._abort:
                return
            self._run_guild()
        self.logger.info(f"[{segment}구간] 일일기능 순차 완료 ✅")

    # ── C: 출세가도 ───────────────────────────
    def _run_achievement(self):
        if not self.features.get("achievement", True):
            self.logger.info("출세가도 OFF — 스킵")
            return
        cnt = 0
        for c in self._active():
            if self._abort:
                break
            if self._achievement_task(c):
                cnt += 1
            time.sleep(self.CLIENT_DELAY)
        self._notify("achievement", cnt > 0)
        self.logger.info(f"출세가도 완료 ({cnt}개)")
        if cnt > 0:
            self.notifier.send(f"출세가도 {cnt}개 완료 ✅", key="achievement")

    def _achievement_task(self, client: dict) -> bool:
        cid = client["id"]
        if self.counter.is_done("achievement", cid):
            self.logger.info(f"C{cid} 출세가도 당일 완료 — 스킵")
            return False
        if not self.mapper.focus_client(cid):
            return False
        if not PYAUTOGUI_AVAILABLE:
            return False
        pyautogui.hotkey("ctrl", "shift", "q")
        time.sleep(DELAY_HOTKEY)
        found = self.matcher.click_if_found(
            "achievement_reward", client["region"],
            action_callback=lambda p: pyautogui.click(p[0], p[1])
        )
        if found:
            time.sleep(DELAY_CLICK)
            pyautogui.press("escape")
            self.counter.mark_done("achievement", cid)
            self.logger.info(f"C{cid} 출세가도 완료 ✅")
            return True
        self.notifier.send(f"[C{cid}] 출세가도 achievement_reward 미발견 ⚠", key="error")
        return False

    # ── D: 신수의 유적 ────────────────────────
    def _run_shrine(self):
        if not self.features.get("shrine", True):
            self.logger.info("신수의 유적 OFF — 스킵")
            return
        self._set_pause(True)
        cnt = 0
        for c in self._active():
            if self._abort:
                break
            if self._shrine_task(c):
                cnt += 1
            time.sleep(self.CLIENT_DELAY)
        self._set_pause(False)
        self._notify("shrine", cnt > 0)
        self.logger.info(f"신수의 유적 완료 ({cnt}개)")
        if cnt > 0:
            self.notifier.send(f"신수의 유적 {cnt}개 완료 ✅", key="shrine")

    def _shrine_task(self, client: dict) -> bool:
        cid = client["id"]
        if self.counter.is_done("shrine", cid):
            self.logger.info(f"C{cid} 신수의 유적 당일 완료 — 스킵")
            return False
        if not self.mapper.focus_client(cid) or not PYAUTOGUI_AVAILABLE:
            return False
        region = client["region"]

        steps = [
            ("shrine_menu_btn", DELAY_STEP),
            ("shrine_icon",     DELAY_STEP),
        ]
        for img, wait in steps:
            if not self.matcher.click_if_found(img, region, lambda p: pyautogui.click(p[0], p[1])):
                self.logger.warning(f"C{cid} {img} 미발견")
                self.notifier.send(f"[C{cid}] {img} 미발견 ⚠", key="error")
                pyautogui.press("escape")
                return False
            time.sleep(wait)

        pyautogui.press("o")
        time.sleep(DELAY_HOTKEY)

        for img in ("shrine_altar", "shrine_reward"):
            if not self.matcher.click_if_found(img, region, lambda p: pyautogui.click(p[0], p[1])):
                self.logger.warning(f"C{cid} {img} 미발견")
                self.notifier.send(f"[C{cid}] {img} 미발견 ⚠", key="error")
                pyautogui.press("escape")
                return False
            time.sleep(DELAY_STEP)

        for _ in range(3):
            pyautogui.press("enter")
            time.sleep(self.SHRINE_WAIT)

        self.counter.mark_done("shrine", cid)
        self.logger.info(f"C{cid} 신수의 유적 완료 ✅")
        return True

    # ── F: 문파 보상 ──────────────────────────
    def _run_guild(self):
        if not self.features.get("guild", True):
            self.logger.info("문파 보상 OFF — 스킵")
            return
        self._set_pause(True)
        cnt = 0
        for c in self._active():
            if self._abort:
                break
            if self._guild_task(c):
                cnt += 1
            time.sleep(self.CLIENT_DELAY)
        self._set_pause(False)
        self._notify("guild", cnt > 0)
        self.logger.info(f"문파 보상 완료 ({cnt}개)")
        if cnt > 0:
            self.notifier.send(f"문파 보상 {cnt}개 완료 ✅", key="guild")

    def _guild_task(self, client: dict) -> bool:
        cid = client["id"]
        if self.counter.is_done("guild", cid):
            self.logger.info(f"C{cid} 문파 보상 당일 완료 — 스킵")
            return False
        if not self.mapper.focus_client(cid) or not PYAUTOGUI_AVAILABLE:
            return False
        pyautogui.hotkey("ctrl", "shift", "w")
        time.sleep(DELAY_HOTKEY)
        found = self.matcher.click_if_found(
            "guild_reward", client["region"],
            action_callback=lambda p: pyautogui.click(p[0], p[1])
        )
        if found:
            time.sleep(DELAY_CLICK)
            pyautogui.press("escape")
            self.counter.mark_done("guild", cid)
            self.logger.info(f"C{cid} 문파 보상 완료 ✅")
            return True
        self.notifier.send(f"[C{cid}] guild_reward 미발견 ⚠", key="error")
        return False

    # ── G: 채굴 (v2.0 잠금 — 코드만) ─────────
    def _mining_task(self, client: dict) -> bool:  # noqa: unused
        cid = client["id"]
        if self.counter.is_done("mining", cid) or not PYAUTOGUI_AVAILABLE:
            return False
        region = client["region"]
        for img in ("shrine_menu_btn", "mining_icon"):
            if not self.matcher.click_if_found(img, region, lambda p: pyautogui.click(p[0], p[1])):
                return False
            time.sleep(0.6)
        pyautogui.press("o")
        time.sleep(0.8)
        if not self.matcher.click_if_found("mining_equipment", region, lambda p: pyautogui.click(p[0], p[1])):
            return False
        time.sleep(0.6)
        for _ in range(6):
            pyautogui.press("enter")
            time.sleep(0.5)
        self.counter.mark_done("mining", cid)
        return True


# ─────────────────────────────────────────────
# Scheduler — 구간 감시 + 자정 초기화
# ─────────────────────────────────────────────
class Scheduler:
    """
    30초 간격으로 현재 시각 감시.
    1구간(00:00~00:58) 진입 시 DailyTaskEngine.run_sequence(1) 실행.
    """

    SEGMENTS = [
        (1, "00:00", "00:58"),
    ]

    def __init__(
        self,
        daily_engine: DailyTaskEngine,
        logger: Logger,
        segment_callback=None,   # (next_label: str) → None (카운트다운)
        midnight_callback=None,  # () → None (자정 초기화 알림)
    ):
        self.daily_engine = daily_engine
        self.logger = logger
        self.segment_callback = segment_callback
        self.midnight_callback = midnight_callback
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._fired: set[str] = set()

    def start(self):
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="Scheduler")
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self):
        last_date = str(date.today())
        self.logger.info("스케줄러 시작")

        while not self._stop_event.is_set():
            today = str(date.today())

            # 자정 초기화
            if today != last_date:
                self._fired.clear()
                last_date = today
                self.logger.info("스케줄러 일일 초기화 (자정)")
                if self.midnight_callback:
                    self.midnight_callback()

            now = datetime.now()
            now_hm = now.strftime("%H:%M")

            # 구간 진입 감시
            for seg_num, start_t, end_t in self.SEGMENTS:
                key = f"seg{seg_num}"
                if start_t <= now_hm <= end_t and key not in self._fired:
                    self._fired.add(key)
                    self.logger.info(f"{seg_num}구간 진입 — 일일기능 순차 시작")
                    threading.Thread(
                        target=self.daily_engine.run_sequence,
                        args=(seg_num,),
                        daemon=True,
                        name=f"DailySeq{seg_num}",
                    ).start()

            # 카운트다운 갱신
            if self.segment_callback:
                label = self._next_label(now)
                self.segment_callback(label)

            self._stop_event.wait(timeout=30)

        self.logger.info("스케줄러 종료")

    def _next_label(self, now: datetime) -> str:
        targets = [(0, 0, "1구간"), (9, 10, "2구간"), (22, 10, "3구간")]
        for h, m, name in targets:
            target = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if target > now:
                diff = int((target - now).total_seconds())
                mm2, ss = divmod(diff, 60)
                hh, mm2 = divmod(mm2, 60)
                return f"다음구간: {name} ({h:02d}:{m:02d}) → {hh:02d}:{mm2:02d}:{ss:02d} 후"
        # 오늘 모두 지남 → 내일 1구간
        tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        diff = int((tomorrow - now).total_seconds())
        mm2, ss = divmod(diff, 60)
        hh, mm2 = divmod(mm2, 60)
        return f"다음구간: 1구간 (00:00) → {hh:02d}:{mm2:02d}:{ss:02d} 후"


# ─────────────────────────────────────────────
# GUI — RegionSelector (영역 선택 오버레이)
# ─────────────────────────────────────────────
class RegionSelector:
    """투명 오버레이로 드래그해서 영역 지정"""

    def __init__(self, callback):
        self.callback = callback
        self.start_x = self.start_y = 0
        self.rect_id = None

    def start(self):
        self.root = tk.Toplevel()
        self.root.attributes("-fullscreen", True)
        self.root.attributes("-alpha", 0.3)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="black")
        self.root.title("영역 선택 — 드래그 후 마우스를 놓으세요")

        self.canvas = tk.Canvas(self.root, cursor="crosshair", bg="black", highlightthickness=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.root.bind("<Escape>", lambda e: self.root.destroy())
        self.root.mainloop()

    def _on_press(self, event):
        self.start_x = event.x_root
        self.start_y = event.y_root
        if self.rect_id:
            self.canvas.delete(self.rect_id)

    def _on_drag(self, event):
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        x1 = self.start_x - self.root.winfo_rootx()
        y1 = self.start_y - self.root.winfo_rooty()
        x2 = event.x
        y2 = event.y
        self.rect_id = self.canvas.create_rectangle(
            x1, y1, x2, y2, outline="red", width=2, fill="red"
        )

    def _on_release(self, event):
        x1 = min(self.start_x, event.x_root)
        y1 = min(self.start_y, event.y_root)
        x2 = max(self.start_x, event.x_root)
        y2 = max(self.start_y, event.y_root)
        self.root.destroy()
        if x2 - x1 > 10 and y2 - y1 > 10:
            self.callback((x1, y1, x2, y2))


# ─────────────────────────────────────────────
# GUI — ClientPanel
# ─────────────────────────────────────────────
class ClientPanel(ttk.LabelFrame):
    def __init__(self, parent, clients, mapper: ClientMapper, logger: Logger):
        super().__init__(parent, text="클라이언트 설정", padding=6)
        self.clients = clients
        self.mapper = mapper
        self.logger = logger

        self.rows: list[dict] = []

        header_frame = ttk.Frame(self)
        header_frame.pack(fill=tk.X)
        ttk.Button(header_frame, text="🔄 자동 재매핑", command=self._remap).pack(side=tk.RIGHT)

        for c in clients:
            self._add_row(c)

        mapper.add_mapping_callback(self.refresh_status)

    def _add_row(self, client):
        cid = client["id"]
        frame = ttk.Frame(self)
        frame.pack(fill=tk.X, pady=1)

        enabled_var = tk.BooleanVar(value=client["enabled"])
        chk = ttk.Checkbutton(frame, variable=enabled_var,
                               command=lambda c=client, v=enabled_var: self._toggle(c, v))
        chk.pack(side=tk.LEFT)

        ttk.Label(frame, text=f"C{cid}", width=3).pack(side=tk.LEFT)

        region_var = tk.StringVar(value=self._region_str(client.get("region")))
        region_label = ttk.Label(frame, textvariable=region_var, width=28, anchor="w")
        region_label.pack(side=tk.LEFT, padx=4)

        status_var = tk.StringVar(value="❓ 미설정")
        ttk.Label(frame, textvariable=status_var, width=12).pack(side=tk.LEFT)

        ttk.Button(frame, text="📍영역선택",
                   command=lambda c=client, rv=region_var, sv=status_var: self._select_region(c, rv, sv)
                   ).pack(side=tk.LEFT, padx=2)

        self.rows.append({
            "id": cid,
            "enabled_var": enabled_var,
            "region_var": region_var,
            "status_var": status_var,
        })

    def _region_str(self, region):
        if not region:
            return "(미설정)"
        return f"({region[0]},{region[1]})~({region[2]},{region[3]})"

    def _toggle(self, client, var):
        client["enabled"] = var.get()

    def _select_region(self, client, region_var, status_var):
        def on_selected(region):
            client["region"] = region
            region_var.set(self._region_str(region))
            status_var.set("❓ 미매핑")
            self.logger.info(f"C{client['id']} 영역 등록: {region}")

        t = threading.Thread(target=lambda: RegionSelector(on_selected).start(), daemon=True)
        t.start()

    def _remap(self):
        threading.Thread(target=self.mapper.auto_map, daemon=True).start()

    def refresh_status(self):
        for row in self.rows:
            cid = row["id"]
            client = next(c for c in self.clients if c["id"] == cid)
            if not client.get("region"):
                row["status_var"].set("❓ 미설정")
            elif client.get("hwnd"):
                row["status_var"].set("✅ 매핑완료")
                row["region_var"].set(self._region_str(client["region"]))
            else:
                row["status_var"].set("❌ 매핑실패")


# ─────────────────────────────────────────────
# GUI — FeaturePanel
# ─────────────────────────────────────────────
class FeaturePanel(ttk.LabelFrame):
    FEATURES = [
        ("auto_hunt",    "자동사냥",    "상시",             False),
        ("adventure",    "환수의 모험", None,               False),   # 시각 입력 별도
        ("achievement",  "출세가도 보상","1구간 순차",       False),
        ("shrine",       "신수의 유적", "1구간 순차",        False),
        ("hunting_road", "사냥의 길",   "자동사냥 60분 후",  False),
        ("guild",        "문파 보상",   "1구간 순차",        False),
        ("mining",       "채굴",        "v2.0 예정",         True),
        ("fantasy_trial","환상의 시련", "v2.0 예정",         True),
    ]

    def __init__(self, parent, features: dict, adv_times: list):
        super().__init__(parent, text="기능 설정", padding=6)
        self.features = features
        self.adv_times = adv_times          # 참조 유지 (저장 시 사용)
        self.vars: dict[str, tk.BooleanVar] = {}
        self._adv_vars: list[tk.StringVar] = []

        ttk.Label(self, text="기능", width=16).grid(row=0, column=0, sticky="w")
        ttk.Label(self, text="ON/OFF", width=8).grid(row=0, column=1)
        ttk.Label(self, text="비고", width=30).grid(row=0, column=2, sticky="w")
        ttk.Separator(self, orient="horizontal").grid(row=1, column=0, columnspan=3, sticky="ew", pady=2)

        for i, (key, label, note, locked) in enumerate(self.FEATURES, start=2):
            ttk.Label(self, text=label, width=16).grid(row=i, column=0, sticky="w")
            if locked:
                ttk.Label(self, text="[LOCK]", width=8, foreground="gray").grid(row=i, column=1)
            else:
                var = tk.BooleanVar(value=features.get(key, True))
                self.vars[key] = var
                ttk.Checkbutton(self, variable=var,
                                command=lambda k=key, v=var: self._toggle(k, v)
                                ).grid(row=i, column=1)

            if key == "adventure":
                # 4개 시각 Entry 필드
                tf = ttk.Frame(self)
                tf.grid(row=i, column=2, sticky="w")
                defaults = adv_times if len(adv_times) == 4 else ["00:00", "00:30", "09:10", "09:40"]
                for idx, t in enumerate(defaults):
                    sv = tk.StringVar(value=t)
                    self._adv_vars.append(sv)
                    ent = ttk.Entry(tf, textvariable=sv, width=6)
                    ent.pack(side=tk.LEFT, padx=1)
                    ent.bind("<FocusOut>", lambda e, ix=idx, v=sv: self._update_adv_time(ix, v))
            elif note:
                ttk.Label(self, text=note, width=30, foreground="gray").grid(row=i, column=2, sticky="w")

    def _toggle(self, key, var):
        self.features[key] = var.get()

    def _update_adv_time(self, idx: int, var: tk.StringVar):
        val = var.get().strip()
        # HH:MM 형식 검증
        try:
            h, m = val.split(":")
            assert 0 <= int(h) <= 23 and 0 <= int(m) <= 59
            self.adv_times[idx] = f"{int(h):02d}:{int(m):02d}"
            var.set(self.adv_times[idx])
        except Exception:
            var.set(self.adv_times[idx])  # 원래 값으로 복원

    def get_adv_times(self) -> list[str]:
        return [v.get() for v in self._adv_vars] if self._adv_vars else self.adv_times


# ─────────────────────────────────────────────
# GUI — ImagePanel
# ─────────────────────────────────────────────
class ImagePanel(ttk.LabelFrame):
    def __init__(self, parent, matcher: ImageMatcher, logger: Logger):
        super().__init__(parent, text="이미지 설정", padding=6)
        self.matcher = matcher
        self.logger = logger

        header = ttk.Frame(self)
        header.pack(fill=tk.X)
        ttk.Button(header, text="🖼 전체 등록", command=self._register_all).pack(side=tk.RIGHT)

        grid = ttk.Frame(self)
        grid.pack(fill=tk.X)

        self.status_vars: dict[str, tk.StringVar] = {}
        for i, name in enumerate(IMAGE_FILES):
            row, col_base = divmod(i, 2)
            var = tk.StringVar()
            self.status_vars[name] = var
            ttk.Label(grid, text=name, width=18, anchor="w").grid(
                row=row, column=col_base * 3, sticky="w", padx=2)
            ttk.Label(grid, textvariable=var, width=4).grid(
                row=row, column=col_base * 3 + 1)
            ttk.Button(grid, text="등록", width=4,
                       command=lambda n=name: self._register_one(n)
                       ).grid(row=row, column=col_base * 3 + 2, padx=2)

        # 유사도 슬라이더
        sim_frame = ttk.Frame(self)
        sim_frame.pack(fill=tk.X, pady=4)
        ttk.Label(sim_frame, text="감지 유사도:").pack(side=tk.LEFT)
        self.sim_var = tk.DoubleVar(value=matcher.similarity)
        ttk.Scale(sim_frame, from_=0.5, to=1.0, variable=self.sim_var,
                  orient="horizontal", length=150,
                  command=self._update_similarity).pack(side=tk.LEFT, padx=4)
        self.sim_label = ttk.Label(sim_frame, text=f"{matcher.similarity:.2f}", width=5)
        self.sim_label.pack(side=tk.LEFT)

        self.refresh_status()

    def refresh_status(self):
        for name, var in self.status_vars.items():
            path = IMAGES_DIR / f"{name}.png"
            var.set("✅" if path.exists() else "❌")

    def _register_one(self, name: str):
        path = filedialog.askopenfilename(
            title=f"{name}.png 선택",
            filetypes=[("PNG 이미지", "*.png"), ("모든 파일", "*.*")]
        )
        if path:
            import shutil
            shutil.copy(path, IMAGES_DIR / f"{name}.png")
            self.matcher.reload_all()
            self.refresh_status()
            self.logger.info(f"{name}.png 등록 완료")

    def _register_all(self):
        folder = filedialog.askdirectory(title="이미지 폴더 선택")
        if not folder:
            return
        import shutil
        count = 0
        for name in IMAGE_FILES:
            src = Path(folder) / f"{name}.png"
            if src.exists():
                shutil.copy(src, IMAGES_DIR / f"{name}.png")
                count += 1
        self.matcher.reload_all()
        self.refresh_status()
        self.logger.info(f"전체 등록 완료 ({count}/{len(IMAGE_FILES)}개)")

    def _update_similarity(self, _=None):
        val = round(self.sim_var.get(), 2)
        self.matcher.similarity = val
        self.sim_label.config(text=f"{val:.2f}")


# ─────────────────────────────────────────────
# GUI — TelegramPanel
# ─────────────────────────────────────────────
class TelegramPanel(ttk.LabelFrame):
    NOTIFY_KEYS = [
        ("auto_hunt", "자동사냥"), ("adventure", "환수모험"), ("achievement", "출세가도"),
        ("shrine", "신수유적"), ("hunting_road", "사냥의길"), ("guild", "문파보상"),
        ("mining", "채굴"), ("error", "오류감지"), ("midnight_reset", "자정초기화"),
    ]

    def __init__(self, parent, telegram_cfg: dict, logger: Logger):
        super().__init__(parent, text="텔레그램 알림 설정", padding=6)
        self.cfg = telegram_cfg
        self.logger = logger

        f1 = ttk.Frame(self)
        f1.pack(fill=tk.X)
        ttk.Label(f1, text="Bot Token:", width=10).pack(side=tk.LEFT)
        self.token_var = tk.StringVar(value=telegram_cfg.get("bot_token", ""))
        ttk.Entry(f1, textvariable=self.token_var, width=40, show="*").pack(side=tk.LEFT, padx=4)

        f2 = ttk.Frame(self)
        f2.pack(fill=tk.X)
        ttk.Label(f2, text="Chat ID:", width=10).pack(side=tk.LEFT)
        self.chat_var = tk.StringVar(value=telegram_cfg.get("chat_id", ""))
        ttk.Entry(f2, textvariable=self.chat_var, width=40).pack(side=tk.LEFT, padx=4)
        ttk.Button(f2, text="🔔 테스트 전송", command=self._test_send).pack(side=tk.LEFT, padx=4)

        notify_frame = ttk.Frame(self)
        notify_frame.pack(fill=tk.X, pady=4)
        notify_cfg = telegram_cfg.get("notify", {})
        self.notify_vars: dict[str, tk.BooleanVar] = {}
        for i, (key, label) in enumerate(self.NOTIFY_KEYS):
            var = tk.BooleanVar(value=notify_cfg.get(key, True))
            self.notify_vars[key] = var
            row, col = divmod(i, 3)
            ttk.Checkbutton(notify_frame, text=label, variable=var,
                            command=lambda k=key, v=var: notify_cfg.__setitem__(k, v.get())
                            ).grid(row=row, column=col, sticky="w", padx=4)

    def get_token(self):
        return self.token_var.get().strip()

    def get_chat_id(self):
        return self.chat_var.get().strip()

    def _test_send(self):
        token = self.get_token()
        chat_id = self.get_chat_id()
        if not token or not chat_id:
            messagebox.showwarning("텔레그램", "Bot Token과 Chat ID를 입력하세요.")
            return
        threading.Thread(target=self._send_test, args=(token, chat_id), daemon=True).start()

    def _send_test(self, token, chat_id):
        try:
            import requests
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            resp = requests.post(url, data={"chat_id": chat_id, "text": "✅ 바람의나라 자동화 툴 — 텔레그램 연결 테스트"}, timeout=10)
            if resp.ok:
                self.logger.info("텔레그램 테스트 전송 성공")
            else:
                self.logger.error(f"텔레그램 테스트 실패: {resp.text}")
        except Exception as e:
            self.logger.error(f"텔레그램 오류: {e}")


# ─────────────────────────────────────────────
# GUI — StatusPanel
# ─────────────────────────────────────────────
class StatusPanel(ttk.LabelFrame):
    _SCHED_LABELS = {
        "achievement": "출세가도",
        "shrine":      "신수유적",
        "hunting_road":"사냥의길",
        "guild":       "문파보상",
    }

    def __init__(self, parent):
        super().__init__(parent, text="현황", padding=6)

        # 스케줄 현황
        ttk.Label(self, text="스케줄:").pack(anchor="w")
        self._sched_icons: dict[str, tk.StringVar] = {
            k: tk.StringVar(value="⏳") for k in self._SCHED_LABELS
        }
        sched_frame = ttk.Frame(self)
        sched_frame.pack(anchor="w", padx=8)
        for key, label in self._SCHED_LABELS.items():
            ttk.Label(sched_frame, text=f"{label} ").pack(side=tk.LEFT)
            ttk.Label(sched_frame, textvariable=self._sched_icons[key], width=3).pack(side=tk.LEFT)

        # 환수모험 슬롯 현황
        self._adv_slots: dict[int, list[int]] = {i: [0, 0, 0, 0] for i in range(1, 5)}
        self.adv_var = tk.StringVar(value="환수모험: C1[○○○○] C2[○○○○] C3[○○○○] C4[○○○○]")
        ttk.Label(self, textvariable=self.adv_var).pack(anchor="w", pady=2)

        # 다음 구간 카운트다운
        self.next_var = tk.StringVar(value="다음구간: —")
        ttk.Label(self, textvariable=self.next_var, foreground="blue").pack(anchor="w")

        # 자동사냥 상태 / 타이머
        ttk.Label(self, text="상태:").pack(anchor="w", pady=(4, 0))
        self.state_var = tk.StringVar(value="⏸ 대기 중")
        ttk.Label(self, textvariable=self.state_var).pack(anchor="w", padx=8)
        self.hunt_timer_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.hunt_timer_var, foreground="gray").pack(anchor="w", padx=8)

    def update_schedule_status(self, feature: str, done: bool):
        """출세가도/신수유적/사냥의길/문파보상 완료 여부 표시"""
        if feature in self._sched_icons:
            self._sched_icons[feature].set("✅" if done else "❌")

    def reset_schedule(self):
        """자정 초기화 시 모든 스케줄 아이콘 ⏳ 로 리셋"""
        for v in self._sched_icons.values():
            v.set("⏳")

    def update_adv_status(self, cid: int, slots: list[int]):
        self._adv_slots[cid] = slots
        parts = []
        for c in range(1, 5):
            s = self._adv_slots[c]
            icons = "".join("●" if v >= 2 else "◐" if v == 1 else "○" for v in s)
            parts.append(f"C{c}[{icons}]")
        self.adv_var.set("환수모험: " + " ".join(parts))

    def update_next_segment(self, label: str):
        self.next_var.set(label)

    def update_hunt_status(self, cid: int, elapsed_sec: float, phase: str):
        if phase == "hunt_60":
            remain = max(0, HUNT_TIMER_MIN * 60 - elapsed_sec)
            m, s = divmod(int(remain), 60)
            self.state_var.set(f"▶ C{cid} 자동사냥 진행 중")
            self.hunt_timer_var.set(f"⏳ 사냥의 길 수령까지: {m:02d}:{s:02d}")
        elif phase == "hunt_122":
            remain = max(0, POPUP_TIMER_MIN * 60 - elapsed_sec)
            m, s = divmod(int(remain), 60)
            self.state_var.set(f"▶ C{cid} 자동사냥 진행 중")
            self.hunt_timer_var.set(f"⏳ 팝업 대기까지: {m:02d}:{s:02d}")
        elif phase == "popup_wait":
            self.state_var.set(f"⏳ C{cid} 팝업 대기 중...")
            self.hunt_timer_var.set("")


# ─────────────────────────────────────────────
# GUI — LogPanel
# ─────────────────────────────────────────────
class LogPanel(ttk.LabelFrame):
    def __init__(self, parent):
        super().__init__(parent, text="로그", padding=6)

        frame = ttk.Frame(self)
        frame.pack(fill=tk.BOTH, expand=True)

        self.text = tk.Text(frame, height=8, state=tk.DISABLED,
                            font=("Consolas", 9), wrap=tk.WORD)
        scrollbar = ttk.Scrollbar(frame, command=self.text.yview)
        self.text.configure(yscrollcommand=scrollbar.set)
        self.text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        ttk.Button(self, text="📁 로그 폴더 열기",
                   command=lambda: os.startfile(str(LOG_DIR)) if sys.platform == "win32"
                   else os.system(f"xdg-open {LOG_DIR}")
                   ).pack(anchor="e")

    def append(self, line: str):
        self.text.configure(state=tk.NORMAL)
        self.text.insert(tk.END, line + "\n")
        self.text.see(tk.END)
        self.text.configure(state=tk.DISABLED)


# ─────────────────────────────────────────────
# 메인 App
# ─────────────────────────────────────────────
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("⚔ 바람의나라 자동화 툴  v1.0")
        self.resizable(False, True)
        self._check_admin()
        self._check_deps()

        # 설정 로드
        self.config_data = self._load_config()

        # 핵심 객체
        self.log_panel = None  # 먼저 선언, 아래에서 할당
        self.logger = Logger(log_callback=self._log_callback)

        self.matcher = ImageMatcher(
            self.logger,
            similarity=self.config_data.get("image_similarity", DEFAULT_SIMILARITY)
        )
        self.mapper = ClientMapper(self.config_data["clients"], self.logger)
        self.counter = DailyCounter()
        self.notifier = TelegramNotifier(self.config_data["telegram"], self.logger)
        self.hunt_engine: AutoHuntEngine | None = None
        self.adv_engine: AdventureEngine | None = None
        self.daily_engine: DailyTaskEngine | None = None
        self.scheduler: Scheduler | None = None

        # 레이아웃
        self._build_ui()

        # 시작 시 자동 매핑 시도
        threading.Thread(target=self.mapper.auto_map, daemon=True).start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── 의존성 / 권한 체크 ─────────────────────
    def _check_admin(self):
        if sys.platform != "win32":
            return
        try:
            is_admin = ctypes.windll.shell32.IsUserAnAdmin() if WIN32_AVAILABLE else False
        except Exception:
            is_admin = False
        if not is_admin:
            messagebox.showwarning(
                "권한 필요",
                "관리자 권한으로 실행하는 것을 권장합니다.\n"
                "일부 기능(포커스 제어 등)이 제한될 수 있습니다."
            )

    def _check_deps(self):
        missing = []
        if not WIN32_AVAILABLE:
            missing.append("pywin32")
        if not CV2_AVAILABLE:
            missing.append("opencv-python, pillow")
        if missing:
            messagebox.showwarning(
                "라이브러리 미설치",
                f"다음 라이브러리가 없습니다:\n{', '.join(missing)}\n\n"
                "pip install pyautogui opencv-python pillow pywin32 schedule requests"
            )

    # ── 설정 로드/저장 ─────────────────────────
    def _load_config(self) -> dict:
        if CONFIG_PATH.exists():
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        return {
            "clients": [
                {"id": i, "enabled": True, "region": None, "hwnd": None}
                for i in range(1, 5)
            ],
            "features": {},
            "adventure_times": ["00:00", "00:30", "09:10", "09:40"],
            "image_similarity": 0.85,
            "telegram": {"bot_token": "", "chat_id": "", "notify": {}},
        }

    def _save_config(self):
        data = self.config_data.copy()
        for c in data["clients"]:
            c["hwnd"] = None
        data["telegram"]["bot_token"] = self.telegram_panel.get_token()
        data["telegram"]["chat_id"] = self.telegram_panel.get_chat_id()
        data["image_similarity"] = self.matcher.similarity
        data["adventure_times"] = self.feature_panel.get_adv_times()
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self.logger.info("설정 저장 완료")
        messagebox.showinfo("저장", "설정이 저장되었습니다.")

    # ── UI 구성 ───────────────────────────────
    def _build_ui(self):
        container = ttk.Frame(self, padding=8)
        container.pack(fill=tk.BOTH, expand=True)

        # 클라이언트 패널
        self.client_panel = ClientPanel(
            container, self.config_data["clients"], self.mapper, self.logger
        )
        self.client_panel.pack(fill=tk.X, pady=2)

        # 기능 패널
        adv_times = self.config_data.setdefault(
            "adventure_times", ["00:00", "00:30", "09:10", "09:40"]
        )
        self.feature_panel = FeaturePanel(container, self.config_data["features"], adv_times)
        self.feature_panel.pack(fill=tk.X, pady=2)

        # 이미지 패널
        self.image_panel = ImagePanel(container, self.matcher, self.logger)
        self.image_panel.pack(fill=tk.X, pady=2)

        # 텔레그램 패널
        self.telegram_panel = TelegramPanel(
            container, self.config_data["telegram"], self.logger
        )
        self.telegram_panel.pack(fill=tk.X, pady=2)

        # 현황 패널
        self.status_panel = StatusPanel(container)
        self.status_panel.pack(fill=tk.X, pady=2)

        # 로그 패널
        self.log_panel = LogPanel(container)
        self.log_panel.pack(fill=tk.BOTH, expand=True, pady=2)

        # 하단 버튼
        btn_frame = ttk.Frame(container)
        btn_frame.pack(fill=tk.X, pady=4)
        ttk.Button(btn_frame, text="▶ 시작", command=self._start, width=12).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_frame, text="⏹ 정지", command=self._stop, width=12).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_frame, text="💾 설정 저장", command=self._save_config, width=12).pack(side=tk.LEFT, padx=4)

        # 버전 라벨
        ttk.Label(container, text="v1.0", foreground="gray").pack(anchor="e")

    # ── 로그 콜백 ─────────────────────────────
    def _log_callback(self, line: str):
        if self.log_panel:
            self.after(0, lambda: self.log_panel.append(line))

    # ── 시작 / 정지 ───────────────────────────
    def _start(self):
        if self.hunt_engine and self.hunt_engine.is_running():
            messagebox.showinfo("알림", "이미 실행 중입니다.")
            return

        # 이미지 미등록 체크 (자동사냥 필수 이미지)
        required = ["hunt_icon", "hunt_popup"]
        missing_required = [n for n in required if not (IMAGES_DIR / f"{n}.png").exists()]
        if missing_required:
            messagebox.showerror(
                "이미지 미등록",
                f"자동사냥 필수 이미지 미등록:\n" + "\n".join(missing_required)
            )
            return

        # 선택적 이미지 경고 (차단하지 않음)
        optional_missing = [
            n for n in IMAGE_FILES
            if not (IMAGES_DIR / f"{n}.png").exists()
            and n not in required + ["mining_icon", "mining_equipment"]
        ]
        if optional_missing:
            ans = messagebox.askyesno(
                "이미지 미등록",
                f"일부 이미지 미등록 ({len(optional_missing)}개):\n" +
                "\n".join(optional_missing[:5]) +
                ("\n..." if len(optional_missing) > 5 else "") +
                "\n\n자동사냥만 시작하시겠습니까?"
            )
            if not ans:
                return

        # 텔레그램 설정 동기화
        self.config_data["telegram"]["bot_token"] = self.telegram_panel.get_token()
        self.config_data["telegram"]["chat_id"] = self.telegram_panel.get_chat_id()
        self.notifier.cfg = self.config_data["telegram"]

        def _status_cb(cid, elapsed, phase):
            self.after(0, lambda: self.status_panel.update_hunt_status(cid, elapsed, phase))

        self.hunt_engine = AutoHuntEngine(
            clients=self.config_data["clients"],
            features=self.config_data["features"],
            mapper=self.mapper,
            matcher=self.matcher,
            counter=self.counter,
            notifier=self.notifier,
            logger=self.logger,
            status_callback=_status_cb,
        )
        self.hunt_engine.start()

        def _adv_status_cb(cid, slots):
            self.after(0, lambda: self.status_panel.update_adv_status(cid, slots))

        self.adv_engine = AdventureEngine(
            clients=self.config_data["clients"],
            features=self.config_data["features"],
            adv_times=self.config_data.get("adventure_times", ["00:00", "00:30", "09:10", "09:40"]),
            mapper=self.mapper,
            matcher=self.matcher,
            counter=self.counter,
            notifier=self.notifier,
            logger=self.logger,
            adv_status_callback=_adv_status_cb,
        )
        self.adv_engine.start()

        # DailyTaskEngine — 일일기능 순차 (hunt_engine 참조 필요)
        def _sched_cb(feature, done):
            self.after(0, lambda f=feature, d=done:
                       self.status_panel.update_schedule_status(f, d))

        self.daily_engine = DailyTaskEngine(
            clients=self.config_data["clients"],
            features=self.config_data["features"],
            mapper=self.mapper,
            matcher=self.matcher,
            counter=self.counter,
            notifier=self.notifier,
            logger=self.logger,
            hunt_engine=self.hunt_engine,
            schedule_callback=_sched_cb,
        )

        # Scheduler — 구간 진입 감시
        def _seg_cb(label):
            self.after(0, lambda l=label: self.status_panel.update_next_segment(l))

        def _midnight_cb():
            self.after(0, self.status_panel.reset_schedule)
            self.counter.reset()
            self.notifier.send("자정 일일 카운트 초기화 완료", key="midnight_reset")

        self.scheduler = Scheduler(
            daily_engine=self.daily_engine,
            logger=self.logger,
            segment_callback=_seg_cb,
            midnight_callback=_midnight_cb,
        )
        self.scheduler.start()

        # 저장된 카운트로 GUI 초기 슬롯 표시 복원
        for c in self.config_data["clients"]:
            cid = c["id"]
            slots = self.counter.adv_slots_summary(cid)
            self.status_panel.update_adv_status(cid, slots)

        # 저장된 스케줄 완료 상태 복원
        for feat in ("achievement", "shrine", "hunting_road", "guild"):
            any_done = any(
                self.counter.is_done(feat, c["id"])
                for c in self.config_data["clients"]
            )
            self.status_panel.update_schedule_status(feat, any_done)

        self.notifier.send("바람의나라 자동화 툴 시작 ▶", key="auto_hunt")
        self.logger.info("툴 시작 ▶")
        self.status_panel.state_var.set("▶ 자동사냥 시작됨")

    def _stop(self):
        if self.scheduler:
            self.scheduler.stop()
            self.scheduler = None
        if self.daily_engine:
            self.daily_engine.stop()
            self.daily_engine = None
        if self.adv_engine:
            self.adv_engine.stop()
            self.adv_engine = None
        if self.hunt_engine:
            self.hunt_engine.stop()
            self.hunt_engine = None
        self.notifier.send("바람의나라 자동화 툴 정지 ⏹", key="auto_hunt")
        self.logger.info("툴 정지 ⏹")
        self.status_panel.state_var.set("⏸ 정지")
        self.status_panel.hunt_timer_var.set("")

    def _on_close(self):
        self._stop()
        self.destroy()


# ─────────────────────────────────────────────
# 진입점
# ─────────────────────────────────────────────
if __name__ == "__main__":
    app = App()
    app.mainloop()
