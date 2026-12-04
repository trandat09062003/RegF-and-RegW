import asyncio
import ctypes
import hashlib
import os
import threading
import time
import winsound

import cv2
import numpy as np
from ultralytics import YOLO

try:
    import edge_tts
    HAS_EDGE_TTS = True
except ImportError:
    HAS_EDGE_TTS = False

# Models
face_model = YOLO("model/khuon_mat/best.pt")
waste_model = YOLO("model/rac/best.pt")
face_cascade = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)

FACE_NAMES_VI = {
    "student_01": "Học sinh 1",
    "student_02": "Học sinh 2",
}

WASTE_INFO_VI = {
    "huu_co": ("RAC HUU CO", "Đây là rác hữu cơ, mời bạn bỏ vào thùng hữu cơ!"),
    "tai_che": ("RAC TAI CHE", "Đây là rác tái chế, mời bạn bỏ vào thùng tái chế!"),
    "rac_con_lai": ("RAC CON LAI", "Đây là rác còn lại, mời bạn bỏ vào thùng rác khác!"),
}

AUDIO_CACHE_DIR = "audio_cache"
os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
_audio_lock = threading.Lock()


def _play_mp3_windows(path: str):
    """Phat file mp3 qua thiet bi loa mac dinh cua Windows (loa ngoai hoac loa may tinh)."""
    winmm = ctypes.windll.winmm
    alias = f"snd_{threading.get_ident()}"
    abs_path = os.path.abspath(path)
    winmm.mciSendStringW(f'close {alias}', None, 0, None)
    rc = winmm.mciSendStringW(f'open "{abs_path}" type mpegvideo alias {alias}', None, 0, None)
    if rc == 0:
        winmm.mciSendStringW(f'play {alias} wait', None, 0, None)
        winmm.mciSendStringW(f'close {alias}', None, 0, None)


def speak_async(text: str):
    """Tao va phat giong noi tieng Viet o luong nen, tu dong fallback neu mat mang."""
    def _worker():
        with _audio_lock:
            key = hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
            mp3_path = os.path.join(AUDIO_CACHE_DIR, f"{key}.mp3")
            if not os.path.exists(mp3_path) and HAS_EDGE_TTS:
                try:
                    async def _save():
                        comm = edge_tts.Communicate(text, "vi-VN-HoaiMyNeural")
                        await comm.save(mp3_path)
                    asyncio.run(_save())
                except Exception:
                    pass

            if os.path.exists(mp3_path):
                try:
                    _play_mp3_windows(mp3_path)
                    return
                except Exception:
                    pass

            # Fallback neu offline hoac loi audio
            winsound.Beep(1000, 250)

    threading.Thread(target=_worker, daemon=True).start()


cap = cv2.VideoCapture(0)
if not cap.isOpened():
    raise RuntimeError("Khong mo duoc webcam!")

# State machine: SCAN_FACE -> DONE_FACE -> SCAN_WASTE -> DONE_WASTE -> SCAN_FACE
state = "SCAN_FACE"
state_timer = 0.0
stable_count = 0
last_candidate = None
locked_banner = ""
current_student = ""
bg_gray = None

STABLE_REQUIRED = 8
MOTION_THRESHOLD = 28.0
FACE_CONF_MIN = 0.70

print("He thong 2 buoc da san sang:")
print("  [B] Lay lai nen trong | [N] Chuyen nhanh Face/Waste | [SPACE] Chot tay | [R] Reset | [Q] Thoat")

while True:
    ret, frame = cap.read()
    if not ret:
        break

    h, w = frame.shape[:2]
    now = time.time()

    if state == "SCAN_FACE":
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=5, minSize=(90, 90))

        if len(faces) > 0:
            # Lay khuon mat lon nhat
            x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
            pad = int(0.15 * fw)
            x1, y1 = max(0, x - pad), max(0, y - pad)
            x2, y2 = min(w, x + fw + pad), min(h, y + fh + pad)
            face_crop = frame[y1:y2, x1:x2]

            res = face_model(face_crop, verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()

            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 255), 2)
            if conf >= FACE_CONF_MIN:
                if cls_name == last_candidate:
                    stable_count += 1
                else:
                    last_candidate = cls_name
                    stable_count = 1

                if stable_count >= STABLE_REQUIRED:
                    vi_student = FACE_NAMES_VI.get(cls_name, cls_name)
                    current_student = vi_student
                    locked_banner = f"CHOT KHUON MAT: {vi_student} ({conf:.1%})"
                    speak_async(f"Xin chào {vi_student}, mời bạn đưa rác vào khung!")
                    state = "DONE_FACE"
                    state_timer = now
                    stable_count = 0
                    last_candidate = None
            else:
                stable_count = 0
                last_candidate = None
        else:
            stable_count = 0
            last_candidate = None

        cv2.putText(frame, "BUOC 1: Dua khuon mat vao camera...", (20, 45),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 255), 2)

    elif state == "DONE_FACE":
        cv2.rectangle(frame, (15, 15), (w - 15, 75), (0, 140, 0), -1)
        cv2.putText(frame, locked_banner, (25, 55),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 3)
        if now - state_timer >= 2.5:
            state = "SCAN_WASTE"
            bg_gray = None
            stable_count = 0
            last_candidate = None

    elif state == "SCAN_WASTE":
        x1, y1 = int(w * 0.25), int(h * 0.15)
        x2, y2 = int(w * 0.75), int(h * 0.85)
        roi = frame[y1:y2, x1:x2]
        roi_gray = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (15, 15), 0)

        if bg_gray is None:
            bg_gray = roi_gray.copy()

        mean_diff = float(np.mean(cv2.absdiff(bg_gray, roi_gray)))
        has_object = mean_diff > MOTION_THRESHOLD
        box_color = (0, 255, 255) if has_object else (200, 200, 200)
        cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 3)

        if has_object:
            res = waste_model(roi, verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()

            if cls_name == last_candidate:
                stable_count += 1
            else:
                last_candidate = cls_name
                stable_count = 1

            if stable_count >= STABLE_REQUIRED:
                vi_label, speech = WASTE_INFO_VI.get(cls_name, (cls_name, cls_name))
                locked_banner = f"CHOT RAC: {vi_label} ({conf:.1%})"
                speak_async(speech)
                state = "DONE_WASTE"
                state_timer = now
                stable_count = 0
                last_candidate = None
        else:
            stable_count = 0
            last_candidate = None

        msg = f"BUOC 2 ({current_student}): Dua rac vao khung..." if not has_object else "Phat hien vat, giu yen de chot..."
        cv2.putText(frame, msg, (20, 45),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)

    elif state == "DONE_WASTE":
        cv2.rectangle(frame, (15, 15), (w - 15, 75), (0, 140, 0), -1)
        cv2.putText(frame, locked_banner, (25, 55),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 3)
        if now - state_timer >= 3.5:
            state = "SCAN_FACE"
            stable_count = 0
            last_candidate = None
            current_student = ""

    cv2.putText(frame, "[B] Lay nen | [N] Doi buoc | [SPACE] Chot tay | [R] Reset | [Q] Thoat",
                (15, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.imshow("Ngoi Nha Phan Loai Rac AI", frame)

    key = cv2.waitKey(1) & 0xFF
    if key == ord("q"):
        break
    elif key == ord("r"):
        state = "SCAN_FACE"
        stable_count = 0
        last_candidate = None
        current_student = ""
    elif key == ord("n"):
        state = "SCAN_WASTE" if state.startswith("SCAN_FACE") else "SCAN_FACE"
        bg_gray = None
        stable_count = 0
        last_candidate = None
    elif key == ord("b") and state == "SCAN_WASTE":
        x1, y1 = int(w * 0.25), int(h * 0.15)
        x2, y2 = int(w * 0.75), int(h * 0.85)
        bg_gray = cv2.GaussianBlur(cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (15, 15), 0)
        stable_count = 0
    elif key == 32:  # SPACE: ep chot nhanh
        if state == "SCAN_FACE":
            res = face_model(frame, verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()
            vi_student = FACE_NAMES_VI.get(cls_name, cls_name)
            current_student = vi_student
            locked_banner = f"CHOT KHUON MAT: {vi_student} ({conf:.1%})"
            speak_async(f"Xin chào {vi_student}, mời bạn đưa rác vào khung!")
            state = "DONE_FACE"
            state_timer = now
        elif state == "SCAN_WASTE":
            x1, y1 = int(w * 0.25), int(h * 0.15)
            x2, y2 = int(w * 0.75), int(h * 0.85)
            res = waste_model(frame[y1:y2, x1:x2], verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()
            vi_label, speech = WASTE_INFO_VI.get(cls_name, (cls_name, cls_name))
            locked_banner = f"CHOT RAC: {vi_label} ({conf:.1%})"
            speak_async(speech)
            state = "DONE_WASTE"
            state_timer = now

cap.release()
cv2.destroyAllWindows()
