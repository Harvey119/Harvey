"""
바람의나라 자동화 툴 v1.0
1단계: GUI 뼈대 + HWND 자동 매핑 + 이미지 탐색 기본 동작
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import json
import os
import sys
import time
import threading
import logging
from datetime import datetime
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
        ("adventure",    "환수의 모험", "00:00/00:30/09:10/09:40", False),
        ("achievement",  "출세가도 보상","1구간 순차",       False),
        ("shrine",       "신수의 유적", "1구간 순차",        False),
        ("hunting_road", "사냥의 길",   "자동사냥 60분 후",  False),
        ("guild",        "문파 보상",   "1구간 순차",        False),
        ("mining",       "채굴",        "v2.0 예정",         True),
        ("fantasy_trial","환상의 시련", "v2.0 예정",         True),
    ]

    def __init__(self, parent, features: dict):
        super().__init__(parent, text="기능 설정", padding=6)
        self.features = features
        self.vars: dict[str, tk.BooleanVar] = {}

        ttk.Label(self, text="기능", width=16).grid(row=0, column=0, sticky="w")
        ttk.Label(self, text="ON/OFF", width=8).grid(row=0, column=1)
        ttk.Label(self, text="비고", width=24).grid(row=0, column=2, sticky="w")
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
            ttk.Label(self, text=note, width=24, foreground="gray").grid(row=i, column=2, sticky="w")

    def _toggle(self, key, var):
        self.features[key] = var.get()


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
    def __init__(self, parent):
        super().__init__(parent, text="현황", padding=6)

        self.schedule_var = tk.StringVar(value="출세가도 ⏳  신수유적 ⏳  사냥의길 ⏳  문파보상 ⏳")
        ttk.Label(self, text="스케줄:").pack(anchor="w")
        ttk.Label(self, textvariable=self.schedule_var, foreground="gray").pack(anchor="w", padx=8)

        self.adv_var = tk.StringVar(value="환수모험: C1[○○○○] C2[○○○○] C3[○○○○] C4[○○○○]")
        ttk.Label(self, textvariable=self.adv_var).pack(anchor="w", pady=2)

        self.next_var = tk.StringVar(value="다음구간: —")
        ttk.Label(self, textvariable=self.next_var, foreground="blue").pack(anchor="w")

        self.state_var = tk.StringVar(value="⏸ 대기 중")
        ttk.Label(self, text="상태:").pack(anchor="w", pady=(4, 0))
        ttk.Label(self, textvariable=self.state_var).pack(anchor="w", padx=8)

        self.hunt_timer_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.hunt_timer_var, foreground="gray").pack(anchor="w", padx=8)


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
            similarity=self.config_data.get("image_similarity", 0.85)
        )
        self.mapper = ClientMapper(self.config_data["clients"], self.logger)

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
            "image_similarity": 0.85,
            "telegram": {"bot_token": "", "chat_id": "", "notify": {}},
        }

    def _save_config(self):
        data = self.config_data.copy()
        # hwnd는 저장하지 않음 (재시작 시 재매핑)
        for c in data["clients"]:
            c["hwnd"] = None
        # 텔레그램 토큰/채팅ID 업데이트
        data["telegram"]["bot_token"] = self.telegram_panel.get_token()
        data["telegram"]["chat_id"] = self.telegram_panel.get_chat_id()
        data["image_similarity"] = self.matcher.similarity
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
        self.feature_panel = FeaturePanel(container, self.config_data["features"])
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

    # ── 시작 / 정지 (2단계에서 엔진 연결) ─────
    def _start(self):
        # 이미지 미등록 체크
        missing = [n for n in IMAGE_FILES
                   if not (IMAGES_DIR / f"{n}.png").exists()
                   and n not in ("mining_icon", "mining_equipment")]
        if missing:
            ans = messagebox.askyesno(
                "이미지 미등록",
                f"미등록 이미지 {len(missing)}개:\n" + "\n".join(missing[:5]) +
                ("\n..." if len(missing) > 5 else "") +
                "\n\n그래도 시작하시겠습니까?"
            )
            if not ans:
                return
        self.logger.info("툴 시작 (2단계 엔진 미연결 — 설정/매핑 확인 단계)")
        self.status_panel.state_var.set("▶ 실행 중 (1단계)")

    def _stop(self):
        self.logger.info("툴 정지")
        self.status_panel.state_var.set("⏸ 정지")

    def _on_close(self):
        self._stop()
        self.destroy()


# ─────────────────────────────────────────────
# 진입점
# ─────────────────────────────────────────────
if __name__ == "__main__":
    app = App()
    app.mainloop()
