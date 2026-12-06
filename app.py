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
import sounddevice as sd
from ultralytics import YOLO
import whisper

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

# --- Tinh SFace centroid cho tung hoc sinh ---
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
_stt_model = None
_is_speaking = False
_stop_listening = False
_stt_model = None
_is_speaking = False
_stop_listening = False


def get_stt_model():
    global _stt_model
    if _stt_model is None:
        _stt_model = whisper.load_model("base")
    return _stt_model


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
        global _is_speaking
        with _audio_lock:
            _is_speaking = True
            try:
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
            finally:
                time.sleep(0.35)
                _is_speaking = False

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
        self.root.geometry("1120x680")

        # State
        self.state = "SCAN_FACE"  # SCAN_FACE -> SCAN_WASTE
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None
        self.current_student_id = "nguoi_la"
        self.current_student_name = "Khách"
        self.current_student_class = "Khác"
        self.current_waste_vi = "Chưa xác định"
        self.locked_banner = ""
        self.locked_until = 0.0

        self._build_ui()
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            messagebox.showerror("Lỗi", "Không mở được webcam!")
            self.root.destroy()
            return

        self.add_chat("Bot", "Hệ thống sẵn sàng! Mời bạn đứng trước camera hoặc nói trực tiếp để hỏi.")
        speak_async("Mời bạn đưa khuôn mặt vào camera!")
        self.start_auto_mic()
        self.update_frame()

    def _build_ui(self):
        main_frame = ttk.Frame(self.root, padding=10)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # Left: Camera
        left = ttk.Frame(main_frame)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.cam_label = ttk.Label(left)
        self.cam_label.pack(fill=tk.BOTH, expand=True)

        btn_cam = ttk.Frame(left, padding=(0, 8, 0, 0))
        btn_cam.pack(fill=tk.X)
        ttk.Button(btn_cam, text="Lấy lại nền trống (B)", command=self.reset_bg).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_cam, text="Đổi bước Face/Waste (N)", command=self.toggle_step).pack(side=tk.LEFT, padx=4)
        ttk.Button(btn_cam, text="Reset lượt mới (R)", command=self.reset_turn).pack(side=tk.LEFT, padx=4)

        # Right: Info + Sensor + Chatbot
        right = ttk.Frame(main_frame, width=400, padding=(12, 0, 0, 0))
        right.pack(side=tk.RIGHT, fill=tk.Y)
        right.pack_propagate(False)

        # Card thong tin hoc sinh & rac
        info_box = ttk.LabelFrame(right, text="Thông tin lượt bỏ rác", padding=10)
        info_box.pack(fill=tk.X, pady=(0, 8))

        self.lbl_student = ttk.Label(info_box, text="Học sinh: Đang quét...", font=("Segoe UI", 10, "bold"))
        self.lbl_student.pack(anchor="w")
        self.lbl_class = ttk.Label(info_box, text="Lớp: ---")
        self.lbl_class.pack(anchor="w", pady=(2, 4))
        self.lbl_waste = ttk.Label(info_box, text="Loại rác: Chưa quét", font=("Segoe UI", 10, "bold"), foreground="green")
        self.lbl_waste.pack(anchor="w")

        # Nut cam bien thung rac + Tong hop diem
        sensor_btn = tk.Button(
            right,
            text="CẢM BIẾN THÙNG RÁC: ĐÃ BỎ RÁC (+1 ĐIỂM)",
            bg="#1b8a3b",
            fg="white",
            font=("Segoe UI", 10, "bold"),
            pady=8,
            command=self.trigger_bin_sensor,
        )
        sensor_btn.pack(fill=tk.X, pady=(0, 6))

        ttk.Button(
            right,
            text="Tổng hợp điểm cuối tuần (Liên đội)",
            command=self.show_weekly_summary,
        ).pack(fill=tk.X, pady=(0, 10))

        # Chatbot
        chat_box = ttk.LabelFrame(right, text="Chatbot hỏi đáp phân loại rác", padding=8)
        chat_box.pack(fill=tk.BOTH, expand=True)

        self.chat_log = scrolledtext.ScrolledText(chat_box, wrap=tk.WORD, state=tk.DISABLED, font=("Segoe UI", 9))
        self.chat_log.pack(fill=tk.BOTH, expand=True, pady=(0, 6))

        self.mic_status = ttk.Label(chat_box, text="Mic: Đang tự động nghe...", foreground="#1b8a3b")
        self.mic_status.pack(anchor="w", pady=(0, 4))

        input_row = ttk.Frame(chat_box)
        input_row.pack(fill=tk.X)
        self.chat_entry = ttk.Entry(input_row)
        self.chat_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.chat_entry.bind("<Return>", lambda e: self.send_chat())
        ttk.Button(input_row, text="Gửi", command=self.send_chat).pack(side=tk.RIGHT)

        # Phim tat
        self.root.bind("<Key-b>", lambda e: self.reset_bg() if self.root.focus_get() != self.chat_entry else None)
        self.root.bind("<Key-n>", lambda e: self.toggle_step() if self.root.focus_get() != self.chat_entry else None)
        self.root.bind("<Key-r>", lambda e: self.reset_turn() if self.root.focus_get() != self.chat_entry else None)

    def add_chat(self, sender: str, msg: str):
        self.chat_log.configure(state=tk.NORMAL)
        self.chat_log.insert(tk.END, f"{sender}: {msg}\n\n")
        self.chat_log.see(tk.END)
        self.chat_log.configure(state=tk.DISABLED)

    def send_chat(self):
        q = self.chat_entry.get().strip()
        if not q:
            return
        self.chat_entry.delete(0, tk.END)
        self.add_chat("Bạn", q)
        ans = ask_chatbot(q)
        self.add_chat("Bot", ans)
        speak_async(ans)

    def start_auto_mic(self):
        """Tu dong nghe qua micro may tinh lien tuc (tam dung khi loa dang doc)."""
        def _worker():
            sr = 16000
            chunk_samples = int(sr * 0.4)
            speech_buf = []
            silence_chunks = 0
            vad_threshold = 0.015
            model = get_stt_model()

            while not _stop_listening:
                try:
                    chunk = sd.rec(chunk_samples, samplerate=sr, channels=1, dtype="float32")
                    sd.wait()
                    if _is_speaking:
                        speech_buf.clear()
                        silence_chunks = 0
                        continue

                    rms = float(np.sqrt(np.mean(chunk ** 2)))
                    if rms > vad_threshold:
                        speech_buf.append(chunk.flatten())
                        silence_chunks = 0
                        if len(speech_buf) >= 12:  # Toi da ~5s moi cau
                            pass
                    elif speech_buf:
                        speech_buf.append(chunk.flatten())
                        silence_chunks += 1

                    # Ket thuc cau khi im lang ~0.8s hoac du 5s
                    if speech_buf and (silence_chunks >= 2 or len(speech_buf) >= 12):
                        audio_1d = np.concatenate(speech_buf)
                        speech_buf.clear()
                        silence_chunks = 0
                        self.root.after(0, lambda: self.mic_status.config(text="Mic: Đang nhận diện giọng nói..."))
                        res = model.transcribe(audio_1d, language="vi", fp16=False)
                        text = res.get("text", "").strip()
                        # Loc nhieu am thanh ngan / ao giac cua Whisper
                        if len(text) >= 4 and not text.lower().startswith(("cảm ơn", "hẹn gặp lại", "subtitles")):
                            ans = ask_chatbot(text)
                            self.root.after(0, lambda t=text: self.add_chat("Bạn (Mic)", t))
                            self.root.after(0, lambda a=ans: self.add_chat("Bot", a))
                            speak_async(ans)
                        self.root.after(0, lambda: self.mic_status.config(text="Mic: Đang tự động nghe..."))
                except Exception:
                    speech_buf.clear()
                    time.sleep(0.5)

        threading.Thread(target=_worker, daemon=True).start()

    def start_auto_mic(self):
        """Tu dong nghe qua micro may tinh lien tuc (tam dung khi loa dang doc)."""
        def _worker():
            sr = 16000
            chunk_samples = int(sr * 0.4)
            speech_buf = []
            silence_chunks = 0
            vad_threshold = 0.015
            model = get_stt_model()

            while not _stop_listening:
                try:
                    chunk = sd.rec(chunk_samples, samplerate=sr, channels=1, dtype="float32")
                    sd.wait()
                    if _is_speaking:
                        speech_buf.clear()
                        silence_chunks = 0
                        continue

                    rms = float(np.sqrt(np.mean(chunk ** 2)))
                    if rms > vad_threshold:
                        speech_buf.append(chunk.flatten())
                        silence_chunks = 0
                        if len(speech_buf) >= 12:  # Toi da ~5s moi cau
                            pass
                    elif speech_buf:
                        speech_buf.append(chunk.flatten())
                        silence_chunks += 1

                    # Ket thuc cau khi im lang ~0.8s hoac du 5s
                    if speech_buf and (silence_chunks >= 2 or len(speech_buf) >= 12):
                        audio_1d = np.concatenate(speech_buf)
                        speech_buf.clear()
                        silence_chunks = 0
                        self.root.after(0, lambda: self.mic_status.config(text="Mic: Đang nhận diện giọng nói..."))
                        res = model.transcribe(audio_1d, language="vi", fp16=False)
                        text = res.get("text", "").strip()
                        # Loc nhieu am thanh ngan / ao giac cua Whisper
                        if len(text) >= 4 and not text.lower().startswith(("cảm ơn", "hẹn gặp lại", "subtitles")):
                            ans = ask_chatbot(text)
                            self.root.after(0, lambda t=text: self.add_chat("Bạn (Mic)", t))
                            self.root.after(0, lambda a=ans: self.add_chat("Bot", a))
                            speak_async(ans)
                        self.root.after(0, lambda: self.mic_status.config(text="Mic: Đang tự động nghe..."))
                except Exception:
                    speech_buf.clear()
                    time.sleep(0.5)

        threading.Thread(target=_worker, daemon=True).start()

    def reset_bg(self):
        self.bg_gray = None
        self.stable_count = 0

    def toggle_step(self):
        self.state = "SCAN_WASTE" if self.state == "SCAN_FACE" else "SCAN_FACE"
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None

    def reset_turn(self):
        self.state = "SCAN_FACE"
        self.stable_count = 0
        self.last_candidate = None
        self.bg_gray = None
        self.current_student_id = "nguoi_la"
        self.current_student_name = "Khách"
        self.current_student_class = "Khác"
        self.current_waste_vi = "Chưa xác định"
        self.locked_banner = ""
        self.lbl_student.config(text="Học sinh: Đang quét...")
        self.lbl_class.config(text="Lớp: ---")
        self.lbl_waste.config(text="Loại rác: Chưa quét")
        speak_async("Mời bạn đưa khuôn mặt vào camera!")

    def trigger_bin_sensor(self):
        append_attendance_log(
            self.current_student_id,
            self.current_student_name,
            self.current_student_class,
            self.current_waste_vi,
        )
        msg = f"Cảm ơn bạn đã bỏ rác! Đã lưu +1 điểm cho {self.current_student_name} (Lớp {self.current_student_class})."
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
                        self.add_chat("Bot", greet + " Mời bạn đưa rác vào khung hoặc hỏi mình nhé!")
                        speak_async(greet)
                        self.locked_until = now + 2.5
                        self.state = "SCAN_WASTE"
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

