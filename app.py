import csv
import ctypes
import glob
import hashlib
import json
import os
import subprocess
import threading
import time
import tkinter as tk
from datetime import datetime
from tkinter import messagebox, scrolledtext, ttk
import unicodedata
import urllib.parse
import urllib.request
import winsound

import cv2
import numpy as np
from PIL import Image, ImageTk
from ultralytics import YOLO

from chatbot_rac import ask_chatbot

# --- Cau hinh duong dan ---
STUDENTS_FILE = "students.json"
LOG_DIR = "logs"
LOG_FILE = os.path.join(LOG_DIR, "lich_su_bo_rac.csv")
AUDIO_CACHE_DIR = "audio_cache"
os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)

# --- Load danh sach hoc sinh ---
with open(STUDENTS_FILE, "r", encoding="utf-8") as f:
    STUDENTS = json.load(f)

# --- Load models ---
det_model = YOLO("model/rac/yolo11n.pt")
waste_model = YOLO("model/rac/best.pt")
face_cascade = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)
sface = cv2.FaceRecognizerSF.create("model/khuon_mat/sface.onnx", "")

# Map COCO -> nhom rac
COCO_TO_WASTE = {
    "bottle": "tai_che",
    "banana": "huu_co",
    "apple": "huu_co",
    "orange": "huu_co",
}
IGNORE_COCO = {"person", "chair", "tv", "bed", "couch", "dining table", "laptop"}

WASTE_INFO = {
    "huu_co": ("RAC HUU CO", "Rác hữu cơ", "Đây là rác hữu cơ, mời bạn bỏ vào thùng hữu cơ!"),
    "tai_che": ("RAC TAI CHE", "Rác tái chế", "Đây là rác tái chế, mời bạn bỏ vào thùng tái chế!"),
    "rac_con_lai": ("RAC CON LAI", "Rác còn lại", "Đây là rác còn lại, mời bạn bỏ vào thùng rác khác!"),
}

QUICK_QUESTIONS = [
    ("Giấy / Bìa", "Giấy thuộc loại rác gì?"),
    ("Chai / Ly nhựa", "Chai nhựa thuộc loại rác gì?"),
    ("Lon kim loại", "Lon nước ngọt thuộc loại rác gì?"),
    ("Thức ăn / Lá cây", "Thức ăn thừa và lá cây thuộc loại rác gì?"),
    ("Ni-lông / Khẩu trang", "Túi ni lông và khẩu trang thuộc loại rác gì?"),
    ("Bỏ sai thùng?", "Nếu bỏ rác sai thùng thì sao?"),
]

# --- Tinh SFace centroid da nen cho tung hoc sinh ---
FACE_CENTROIDS = {}
for cls_key in STUDENTS:
    feats = []
    all_imgs = sorted(glob.glob(f"data/face_dataset/train/{cls_key}/*.jpg"))
    sample_imgs = all_imgs[:: max(1, len(all_imgs) // 30)][:30]
    for p in sample_imgs:
        img = cv2.imread(p)
        if img is None:
            continue
        faces = face_cascade.detectMultiScale(
            cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), 1.2, 5, minSize=(80, 80)
        )
        if len(faces) == 0:
            continue
        x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
        crop = cv2.resize(img[y : y + fh, x : x + fw], (112, 112))
        feats.append(sface.feature(crop))
    if feats:
        FACE_CENTROIDS[cls_key] = np.mean(feats, axis=0)

SFACE_THRESHOLD = 0.50
STABLE_REQUIRED = 8
MOTION_THRESHOLD = 38.0

_audio_lock = threading.Lock()


def to_ascii(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if unicodedata.category(c) != "Mn").replace("đ", "d").replace("Đ", "D")


def _play_mp3_windows(path: str) -> bool:
    winmm = ctypes.windll.winmm
    alias = f"snd_{threading.get_ident()}"
    abs_path = os.path.abspath(path)
    winmm.mciSendStringW(f"close {alias}", None, 0, None)
    rc1 = winmm.mciSendStringW(f'open "{abs_path}" type mpegvideo alias {alias}', None, 0, None)
    if rc1 != 0:
        return False
    rc2 = winmm.mciSendStringW(f"play {alias} wait", None, 0, None)
    winmm.mciSendStringW(f"close {alias}", None, 0, None)
    return rc2 == 0


def speak_async(text: str):
    def _worker():
        with _audio_lock:
            key = hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
            mp3_path = os.path.join(AUDIO_CACHE_DIR, f"{key}.mp3")
            if os.path.exists(mp3_path) and os.path.getsize(mp3_path) < 1000:
                os.remove(mp3_path)
            if not os.path.exists(mp3_path):
                try:
                    q = urllib.parse.quote(text)
                    url = f"https://translate.google.com/translate_tts?ie=UTF-8&tl=vi&client=tw-ob&q={q}"
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    data = urllib.request.urlopen(req, timeout=5).read()
                    if len(data) > 1000:
                        with open(mp3_path, "wb") as f:
                            f.write(data)
                except Exception:
                    pass
            if os.path.exists(mp3_path) and os.path.getsize(mp3_path) >= 1000:
                if _play_mp3_windows(mp3_path):
                    return
            try:
                msg = to_ascii(text).replace("'", "")
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     f"Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{msg}')"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6
                )
                return
            except Exception:
                pass
            winsound.Beep(1000, 250)

    threading.Thread(target=_worker, daemon=True).start()


def identify_face(face_crop) -> tuple[str, float]:
    crop_112 = cv2.resize(face_crop, (112, 112))
    feat = sface.feature(crop_112)
    best_cls, best_sim = "nguoi_la", 0.0
    for cls_key, centroid in FACE_CENTROIDS.items():
        sim = float(sface.match(feat, centroid, cv2.FaceRecognizerSF_FR_COSINE))
        if sim > best_sim:
            best_sim = sim
            best_cls = cls_key
    if best_sim < SFACE_THRESHOLD:
        return "nguoi_la", best_sim
    return best_cls, best_sim


def append_attendance_log(student_id: str, student_name: str, student_class: str, waste_label: str):
    file_exists = os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(["Thoi_gian", "Ma_hoc_sinh", "Ten_hoc_sinh", "Lop", "Loai_rac", "Diem"])
        writer.writerow([
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            student_id,
            student_name,
            student_class,
            waste_label,
            1,
        ])


class SmartWasteApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Ngôi Nhà Phân Loại Rác Thông Minh AI")
        self.root.geometry("1180x720")
        self.root.configure(bg="#0f172a")

        # State
        self.state = "SCAN_FACE"
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None
        self.current_student_id = "nguoi_la"
        self.current_student_name = "Đang quét..."
        self.current_student_class = "---"
        self.current_waste_vi = "Chưa xác định"
        self.locked_banner = ""
        self.locked_until = 0.0

        self._build_ui()
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            messagebox.showerror("Lỗi", "Không mở được webcam!")
            self.root.destroy()
            return

        self.add_chat("Bot", "Hệ thống sẵn sàng! Mời bạn đứng trước camera để nhận diện khuôn mặt.")
        speak_async("Mời bạn đưa khuôn mặt vào camera!")
        self.update_frame()

    def _build_ui(self):
        # Header
        header = tk.Frame(self.root, bg="#1e293b", height=52)
        header.pack(fill=tk.X)
        header.pack_propagate(False)
        tk.Label(
            header,
            text="NGÔI NHÀ PHÂN LOẠI RÁC THÔNG MINH AI",
            bg="#1e293b",
            fg="#f8fafc",
            font=("Segoe UI", 14, "bold"),
        ).pack(side=tk.LEFT, padx=16)
        self.lbl_step_badge = tk.Label(
            header,
            text="BƯỚC 1: QUÉT KHUÔN MẶT",
            bg="#0284c7",
            fg="white",
            font=("Segoe UI", 10, "bold"),
            padx=12,
            pady=4,
        )
        self.lbl_step_badge.pack(side=tk.RIGHT, padx=16)

        main_frame = tk.Frame(self.root, bg="#0f172a", padx=12, pady=12)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # Left: Camera + Bin Indicators
        left = tk.Frame(main_frame, bg="#0f172a")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        cam_card = tk.Frame(left, bg="#1e293b", bd=1, relief=tk.SOLID, padx=6, pady=6)
        cam_card.pack(fill=tk.BOTH, expand=True)
        self.cam_label = tk.Label(cam_card, bg="#0b1220")
        self.cam_label.pack(fill=tk.BOTH, expand=True)

        # 3 Bin Indicator Cards
        bins_frame = tk.Frame(left, bg="#0f172a", pady=8)
        bins_frame.pack(fill=tk.X)
        self.bin_cards = {}
        bin_defs = [
            ("huu_co", "THÙNG 1: RÁC HỮU CƠ", "#16a34a"),
            ("tai_che", "THÙNG 2: RÁC TÁI CHẾ", "#2563eb"),
            ("rac_con_lai", "THÙNG 3: RÁC CÒN LẠI", "#ea580c"),
        ]
        for key, title, col in bin_defs:
            lbl = tk.Label(
                bins_frame,
                text=title,
                bg="#1e293b",
                fg="#94a3b8",
                font=("Segoe UI", 10, "bold"),
                pady=10,
                bd=2,
                relief=tk.GROOVE,
            )
            lbl.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)
            self.bin_cards[key] = (lbl, col, title)

        # Camera control buttons
        btn_cam = tk.Frame(left, bg="#0f172a")
        btn_cam.pack(fill=tk.X)
        for txt, cmd in [
            ("Lấy lại nền trống (B)", self.reset_bg),
            ("Đổi bước Face / Waste (N)", self.toggle_step),
            ("Reset lượt mới (R)", self.reset_turn),
        ]:
            tk.Button(
                btn_cam,
                text=txt,
                command=cmd,
                bg="#334155",
                fg="#f8fafc",
                activebackground="#475569",
                activeforeground="white",
                relief=tk.FLAT,
                font=("Segoe UI", 9),
                padx=10,
                pady=6,
                cursor="hand2",
            ).pack(side=tk.LEFT, padx=4)

        # Right: Info + Sensor + Quick Chatbot
        right = tk.Frame(main_frame, width=420, bg="#0f172a")
        right.pack(side=tk.RIGHT, fill=tk.Y, padx=(12, 0))
        right.pack_propagate(False)

        # Info card
        info_box = tk.Frame(right, bg="#1e293b", padx=12, pady=10, bd=1, relief=tk.SOLID)
        info_box.pack(fill=tk.X, pady=(0, 8))
        tk.Label(info_box, text="THÔNG TIN LƯỢT BỎ RÁC", bg="#1e293b", fg="#94a3b8", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self.lbl_student = tk.Label(info_box, text="Học sinh: Đang quét...", bg="#1e293b", fg="#f8fafc", font=("Segoe UI", 11, "bold"))
        self.lbl_student.pack(anchor="w", pady=(4, 0))
        self.lbl_class = tk.Label(info_box, text="Lớp: ---", bg="#1e293b", fg="#cbd5e1", font=("Segoe UI", 10))
        self.lbl_class.pack(anchor="w", pady=(2, 4))
        self.lbl_waste = tk.Label(info_box, text="Loại rác: Chưa quét", bg="#1e293b", fg="#4ade80", font=("Segoe UI", 11, "bold"))
        self.lbl_waste.pack(anchor="w")

        # Sensor + Summary buttons
        tk.Button(
            right,
            text="CẢM BIẾN THÙNG RÁC: ĐÃ BỎ RÁC (+1 ĐIỂM)",
            bg="#16a34a",
            fg="white",
            activebackground="#15803d",
            activeforeground="white",
            relief=tk.FLAT,
            font=("Segoe UI", 10, "bold"),
            pady=10,
            cursor="hand2",
            command=self.trigger_bin_sensor,
        ).pack(fill=tk.X, pady=(0, 6))

        tk.Button(
            right,
            text="Tổng hợp điểm cuối tuần (Liên đội)",
            bg="#334155",
            fg="#f8fafc",
            activebackground="#475569",
            activeforeground="white",
            relief=tk.FLAT,
            font=("Segoe UI", 9, "bold"),
            pady=7,
            cursor="hand2",
            command=self.show_weekly_summary,
        ).pack(fill=tk.X, pady=(0, 10))

        # Chatbot card
        chat_card = tk.Frame(right, bg="#1e293b", padx=10, pady=10, bd=1, relief=tk.SOLID)
        chat_card.pack(fill=tk.BOTH, expand=True)
        tk.Label(chat_card, text="TRỢ LÝ HỎI ĐÁP PHÂN LOẠI RÁC", bg="#1e293b", fg="#38bdf8", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(0, 6))

        self.chat_log = scrolledtext.ScrolledText(
            chat_card,
            wrap=tk.WORD,
            state=tk.DISABLED,
            bg="#0b1220",
            fg="#e2e8f0",
            font=("Segoe UI", 9),
            relief=tk.FLAT,
            height=10,
        )
        self.chat_log.tag_configure("bot", foreground="#4ade80", font=("Segoe UI", 9, "bold"))
        self.chat_log.tag_configure("user", foreground="#38bdf8", font=("Segoe UI", 9, "bold"))
        self.chat_log.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        # Quick-Ask Touch Buttons
        tk.Label(chat_card, text="Chạm để hỏi nhanh:", bg="#1e293b", fg="#94a3b8", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(0, 4))
        quick_frame = tk.Frame(chat_card, bg="#1e293b")
        quick_frame.pack(fill=tk.X)
        for idx, (label, q_text) in enumerate(QUICK_QUESTIONS):
            r, c = divmod(idx, 2)
            tk.Button(
                quick_frame,
                text=label,
                command=lambda q=q_text: self.ask_quick(q),
                bg="#0f172a",
                fg="#e2e8f0",
                activebackground="#2563eb",
                activeforeground="white",
                relief=tk.GROOVE,
                font=("Segoe UI", 9),
                pady=5,
                cursor="hand2",
            ).grid(row=r, column=c, sticky="ew", padx=3, pady=3)
        quick_frame.columnconfigure(0, weight=1)
        quick_frame.columnconfigure(1, weight=1)

        # Keyboard shortcuts
        self.root.bind("<Key-b>", lambda e: self.reset_bg())
        self.root.bind("<Key-n>", lambda e: self.toggle_step())
        self.root.bind("<Key-r>", lambda e: self.reset_turn())

    def highlight_bin(self, active_key: str | None):
        for key, (lbl, col, title) in self.bin_cards.items():
            if key == active_key:
                lbl.config(bg=col, fg="white")
            else:
                lbl.config(bg="#1e293b", fg="#94a3b8")

    def add_chat(self, sender: str, msg: str):
        self.chat_log.configure(state=tk.NORMAL)
        tag = "bot" if sender == "Bot" else "user"
        self.chat_log.insert(tk.END, f"{sender}: ", tag)
        self.chat_log.insert(tk.END, f"{msg}\n\n")
        self.chat_log.see(tk.END)
        self.chat_log.configure(state=tk.DISABLED)

    def ask_quick(self, question: str):
        self.add_chat("Học sinh", question)
        ans = ask_chatbot(question)
        self.add_chat("Bot", ans)
        speak_async(ans)

    def reset_bg(self):
        self.bg_gray = None
        self.stable_count = 0

    def toggle_step(self):
        self.state = "SCAN_WASTE" if self.state == "SCAN_FACE" else "SCAN_FACE"
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None
        if self.state == "SCAN_FACE":
            self.lbl_step_badge.config(text="BƯỚC 1: QUÉT KHUÔN MẶT", bg="#0284c7")
        else:
            self.lbl_step_badge.config(text="BƯỚC 2: QUÉT RÁC THẢI", bg="#16a34a")

    def reset_turn(self):
        self.state = "SCAN_FACE"
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None
        self.current_student_id = "nguoi_la"
        self.current_student_name = "Đang quét..."
        self.current_student_class = "---"
        self.current_waste_vi = "Chưa xác định"
        self.locked_banner = ""
        self.lbl_step_badge.config(text="BƯỚC 1: QUÉT KHUÔN MẶT", bg="#0284c7")
        self.lbl_student.config(text="Học sinh: Đang quét...")
        self.lbl_class.config(text="Lớp: ---")
        self.lbl_waste.config(text="Loại rác: Chưa quét")
        self.highlight_bin(None)
        speak_async("Mời bạn đưa khuôn mặt vào camera!")

    def trigger_bin_sensor(self):
        name = self.current_student_name if self.current_student_name != "Đang quét..." else "Khách"
        cls = self.current_student_class if self.current_student_class != "---" else "Khác"
        append_attendance_log(self.current_student_id, name, cls, self.current_waste_vi)
        msg = f"Cảm ơn bạn đã bỏ rác! Đã lưu +1 điểm cho {name} (Lớp {cls})."
        self.add_chat("Bot", msg)
        speak_async("Cảm ơn bạn đã bỏ rác!")
        self.reset_turn()

    def show_weekly_summary(self):
        if not os.path.exists(LOG_FILE):
            messagebox.showinfo("Tổng hợp điểm", "Chưa có dữ liệu bỏ rác nào được ghi nhận.")
            return

        summary = {}
        with open(LOG_FILE, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                key = (row["Ten_hoc_sinh"], row["Lop"])
                summary[key] = summary.get(key, 0) + int(row.get("Diem", 1))

        win = tk.Toplevel(self.root)
        win.title("Tổng hợp điểm thi đua cuối tuần (Liên đội)")
        win.geometry("480x340")

        cols = ("ten", "lop", "diem")
        tree = ttk.Treeview(win, columns=cols, show="headings")
        tree.heading("ten", text="Tên học sinh")
        tree.heading("lop", text="Lớp")
        tree.heading("diem", text="Tổng điểm")
        tree.column("ten", width=240)
        tree.column("lop", width=100, anchor="center")
        tree.column("diem", width=100, anchor="center")

        for (ten, lop), diem in sorted(summary.items(), key=lambda x: -x[1]):
            tree.insert("", tk.END, values=(ten, lop, diem))
        tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

    def update_frame(self):
        ret, frame = self.cap.read()
        if ret:
            h, w = frame.shape[:2]
            now = time.time()

            if now < self.locked_until and self.locked_banner:
                cv2.rectangle(frame, (15, 15), (w - 15, 72), (0, 140, 0), -1)
                cv2.putText(frame, self.locked_banner, (25, 52),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2)

            elif self.state == "SCAN_FACE":
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                faces = face_cascade.detectMultiScale(gray, 1.2, 5, minSize=(90, 90))
                if len(faces) > 0:
                    x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
                    cls_name, sim = identify_face(frame[y : y + fh, x : x + fw])
                    col = (0, 165, 255) if cls_name == "nguoi_la" else (0, 255, 255)
                    cv2.rectangle(frame, (x, y), (x + fw, y + fh), col, 2)
                    cv2.putText(frame, f"{cls_name} ({sim:.2f})", (x, max(25, y - 8)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.65, col, 2)

                    if cls_name == self.last_candidate:
                        self.stable_count += 1
                    else:
                        self.last_candidate = cls_name
                        self.stable_count = 1

                    if self.stable_count >= STABLE_REQUIRED:
                        if cls_name in STUDENTS:
                            info = STUDENTS[cls_name]
                            self.current_student_id = cls_name
                            self.current_student_name = info["name"]
                            self.current_student_class = info["class"]
                            greet = f"Xin chào bạn {info['name']}, lớp {info['class']}!"
                            self.locked_banner = f"CHOT: {to_ascii(info['name'])} - Lop {info['class']}"
                        else:
                            self.current_student_id = "nguoi_la"
                            self.current_student_name = "Người lạ"
                            self.current_student_class = "Khách"
                            greet = "Xin chào bạn!"
                            self.locked_banner = "CHOT: NGUOI LA (Xin chao ban)"

                        self.lbl_student.config(text=f"Học sinh: {self.current_student_name}")
                        self.lbl_class.config(text=f"Lớp: {self.current_student_class}")
                        self.add_chat("Bot", greet + " Mời bạn đưa rác vào khung hoặc chọn câu hỏi nhanh bên dưới!")
                        speak_async(greet)
                        self.locked_until = now + 2.5
                        self.state = "SCAN_WASTE"
                        self.lbl_step_badge.config(text="BƯỚC 2: QUÉT RÁC THẢI", bg="#16a34a")
                        self.bg_gray = None
                        self.stable_count = 0
                        self.last_candidate = None
                else:
                    self.stable_count = 0
                    self.last_candidate = None

                cv2.putText(frame, "BUOC 1: Dua khuon mat vao camera...", (20, 42),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)

            elif self.state == "SCAN_WASTE":
                x1, y1 = int(w * 0.25), int(h * 0.15)
                x2, y2 = int(w * 0.75), int(h * 0.85)
                roi = frame[y1:y2, x1:x2]
                roi_gray_raw = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
                roi_gray = cv2.GaussianBlur(roi_gray_raw, (15, 15), 0)

                faces_in_roi = face_cascade.detectMultiScale(roi_gray_raw, 1.2, 5, minSize=(70, 70))
                has_person = len(faces_in_roi) > 0

                if self.bg_gray is None and not has_person:
                    self.bg_gray = roi_gray.copy()

                detected_cls = None
                if not has_person:
                    det_res = det_model(roi, conf=0.72, verbose=False)[0]
                    best_area = 0
                    for box in det_res.boxes:
                        cname = det_res.names[int(box.cls[0])]
                        if cname in IGNORE_COCO:
                            continue
                        bx1, by1, bx2, by2 = map(int, box.xyxy[0].tolist())
                        area = (bx2 - bx1) * (by2 - by1)
                        if cname in COCO_TO_WASTE and area > best_area:
                            best_area = area
                            detected_cls = COCO_TO_WASTE[cname]

                    if detected_cls is None and self.bg_gray is not None:
                        diff_img = cv2.absdiff(self.bg_gray, roi_gray)
                        if float(np.mean(diff_img)) > MOTION_THRESHOLD:
                            _, mask = cv2.threshold(diff_img, 25, 255, cv2.THRESH_BINARY)
                            cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                            obj_crop = roi
                            if cnts:
                                c = max(cnts, key=cv2.contourArea)
                                if cv2.contourArea(c) > 2500:
                                    ox, oy, ow, oh = cv2.boundingRect(c)
                                    pad = 15
                                    obj_crop = roi[max(0, oy - pad):min(roi.shape[0], oy + oh + pad),
                                                   max(0, ox - pad):min(roi.shape[1], ox + ow + pad)]
                            res = waste_model(obj_crop, verbose=False)[0]
                            if res.probs.top1conf.item() >= 0.80:
                                detected_cls = res.names[res.probs.top1]

                col = (0, 0, 255) if has_person else ((0, 255, 255) if detected_cls else (200, 200, 200))
                cv2.rectangle(frame, (x1, y1), (x2, y2), col, 3)

                if detected_cls:
                    if detected_cls == self.last_candidate:
                        self.stable_count += 1
                    else:
                        self.last_candidate = detected_cls
                        self.stable_count = 1

                    if self.stable_count >= STABLE_REQUIRED:
                        ascii_lbl, vi_lbl, speech = WASTE_INFO[detected_cls]
                        self.current_waste_vi = vi_lbl
                        self.lbl_waste.config(text=f"Loại rác: {vi_lbl}")
                        self.highlight_bin(detected_cls)
                        self.locked_banner = f"CHOT RAC: {ascii_lbl}"
                        self.add_chat("Bot", speech + " Bấm nút 'ĐÃ BỎ RÁC' khi bỏ vào thùng nhé!")
                        speak_async(speech)
                        self.locked_until = now + 3.0
                        self.stable_count = 0
                        self.last_candidate = None
                else:
                    self.stable_count = 0
                    self.last_candidate = None

                msg = "Tranh mat khoi khung rac!" if has_person else "BUOC 2: Dua rac vao khung..."
                cv2.putText(frame, msg, (20, 42), cv2.FONT_HERSHEY_SIMPLEX, 0.75,
                            (0, 0, 255) if has_person else (0, 255, 255), 2)

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            img_tk = ImageTk.PhotoImage(Image.fromarray(rgb))
            self.cam_label.imgtk = img_tk
            self.cam_label.configure(image=img_tk)

        self.root.after(20, self.update_frame)


if __name__ == "__main__":
    root = tk.Tk()
    app = SmartWasteApp(root)
    root.mainloop()
