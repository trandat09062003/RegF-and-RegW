import ctypes
import glob
import hashlib
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import winsound

import cv2
import numpy as np
from ultralytics import YOLO

# Models
waste_model = YOLO("model/rac/best.pt")
face_cascade = cv2.CascadeClassifier(
    cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
)
sface = cv2.FaceRecognizerSF.create("model/khuon_mat/sface.onnx", "")

# (Ten hien thi ASCII cho OpenCV, Ten doc tieng Viet cho loa)
FACE_NAMES = {
    "student_01": ("Hoc sinh 1", "Học sinh 1"),
    "student_02": ("Hoc sinh 2", "Học sinh 2"),
}

WASTE_INFO = {
    "huu_co": ("RAC HUU CO", "Đây là rác hữu cơ, mời bạn bỏ vào thùng hữu cơ!"),
    "tai_che": ("RAC TAI CHE", "Đây là rác tái chế, mời bạn bỏ vào thùng tái chế!"),
    "rac_con_lai": ("RAC CON LAI", "Đây là rác còn lại, mời bạn bỏ vào thùng rác khác!"),
}

# Tinh vector dac trung khuon mat (SFace 128-D) cho tung hoc sinh trong data
FACE_CENTROIDS = {}
for cls_key in FACE_NAMES:
    feats = []
    for p in sorted(glob.glob(f"data/face_dataset/train/{cls_key}/*.jpg"))[:20]:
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

AUDIO_CACHE_DIR = "audio_cache"
os.makedirs(AUDIO_CACHE_DIR, exist_ok=True)
_audio_lock = threading.Lock()


def _play_mp3_windows(path: str) -> bool:
    """Phat file mp3 qua thiet bi loa mac dinh cua Windows."""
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


def _download_tts_mp3(text: str, out_path: str) -> bool:
    """Tai file mp3 giong doc tieng Viet tu Google TTS."""
    try:
        q = urllib.parse.quote(text)
        url = f"https://translate.google.com/translate_tts?ie=UTF-8&tl=vi&client=tw-ob&q={q}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        data = urllib.request.urlopen(req, timeout=5).read()
        if len(data) > 1000:
            with open(out_path, "wb") as f:
                f.write(data)
            return True
    except Exception:
        pass
    return False


def speak_async(text: str, fallback_ascii: str = ""):
    """Tao va phat giong noi o luong nen qua loa may tinh / loa ngoai."""
    def _worker():
        with _audio_lock:
            key = hashlib.md5(text.encode("utf-8")).hexdigest()[:12]
            mp3_path = os.path.join(AUDIO_CACHE_DIR, f"{key}.mp3")

            if os.path.exists(mp3_path) and os.path.getsize(mp3_path) < 1000:
                os.remove(mp3_path)

            if not os.path.exists(mp3_path):
                _download_tts_mp3(text, mp3_path)

            if os.path.exists(mp3_path) and os.path.getsize(mp3_path) >= 1000:
                if _play_mp3_windows(mp3_path):
                    return

            # Fallback offline: Windows SpeechSynthesizer
            try:
                msg = (fallback_ascii or text).replace("'", "")
                subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        f"Add-Type -AssemblyName System.Speech; (New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{msg}')",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=6,
                )
                return
            except Exception:
                pass

            winsound.Beep(1000, 250)

    threading.Thread(target=_worker, daemon=True).start()


def identify_face(face_crop) -> tuple[str, float]:
    """Nhan dien khuon mat bang SFace embedding (nguoi trong data ~0.75-0.97, nguoi la ~0.25)."""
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


cap = cv2.VideoCapture(0)
if not cap.isOpened():
    raise RuntimeError("Khong mo duoc webcam!")

# State machine: SCAN_FACE -> DONE_FACE -> SCAN_WASTE -> DONE_WASTE -> SCAN_FACE
state = "SCAN_FACE"
state_timer = 0.0
stable_count = 0
last_candidate = None
locked_banner = ""
current_student_ascii = ""
bg_gray = None
prompted_face = False

STABLE_REQUIRED = 8
MOTION_THRESHOLD = 32.0
SFACE_THRESHOLD = 0.50  # Nguoi trong data: 0.76 - 0.97 | Nguoi la: ~0.25

print("He thong 2 buoc da san sang:")
print("  [B] Lay lai nen trong | [N] Chuyen nhanh Face/Waste | [SPACE] Chot tay | [R] Reset | [Q] Thoat")

while True:
    ret, frame = cap.read()
    if not ret:
        break

    h, w = frame.shape[:2]
    now = time.time()

    if state == "SCAN_FACE":
        if not prompted_face:
            speak_async("Mời bạn đưa khuôn mặt vào camera!", "Please show your face")
            prompted_face = True

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.2, minNeighbors=5, minSize=(90, 90))

        if len(faces) > 0:
            x, y, fw, fh = max(faces, key=lambda b: b[2] * b[3])
            face_crop = frame[y : y + fh, x : x + fw]

            cls_name, score = identify_face(face_crop)
            box_col = (0, 165, 255) if cls_name == "nguoi_la" else (0, 255, 255)
            cv2.rectangle(frame, (x, y), (x + fw, y + fh), box_col, 2)
            cv2.putText(frame, f"{cls_name} ({score:.2f})", (x, max(25, y - 10)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, box_col, 2)

            if cls_name == last_candidate:
                stable_count += 1
            else:
                last_candidate = cls_name
                stable_count = 1

            if stable_count >= STABLE_REQUIRED:
                if cls_name == "nguoi_la":
                    current_student_ascii = "Nguoi la"
                    locked_banner = f"CHOT: NGUOI LA (sim={score:.2f})"
                    speak_async("Không nhận diện được, bạn là người lạ! Mời bạn đưa rác vào khung!", "Unknown person, please show waste")
                else:
                    ascii_name, vi_name = FACE_NAMES.get(cls_name, (cls_name, cls_name))
                    current_student_ascii = ascii_name
                    locked_banner = f"CHOT KHUON MAT: {ascii_name} (sim={score:.2f})"
                    speak_async(f"Xin chào {vi_name}, mời bạn đưa rác vào khung!", f"Hello {ascii_name}")
                state = "DONE_FACE"
                state_timer = now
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
                    cv2.FONT_HERSHEY_SIMPLEX, 0.85, (0, 255, 0), 3)
        if now - state_timer >= 3.0:
            state = "SCAN_WASTE"
            bg_gray = None
            stable_count = 0
            last_candidate = None

    elif state == "SCAN_WASTE":
        x1, y1 = int(w * 0.25), int(h * 0.15)
        x2, y2 = int(w * 0.75), int(h * 0.85)
        roi = frame[y1:y2, x1:x2]
        roi_gray_raw = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        roi_gray = cv2.GaussianBlur(roi_gray_raw, (15, 15), 0)

        faces_in_roi = face_cascade.detectMultiScale(roi_gray_raw, scaleFactor=1.2, minNeighbors=5, minSize=(70, 70))
        has_person_in_roi = len(faces_in_roi) > 0

        if bg_gray is None and not has_person_in_roi:
            bg_gray = roi_gray.copy()

        has_object = False
        if bg_gray is not None and not has_person_in_roi:
            mean_diff = float(np.mean(cv2.absdiff(bg_gray, roi_gray)))
            has_object = mean_diff > MOTION_THRESHOLD

        box_color = (0, 0, 255) if has_person_in_roi else ((0, 255, 255) if has_object else (200, 200, 200))
        cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 3)

        if has_object and not has_person_in_roi:
            res = waste_model(roi, verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()

            if cls_name == last_candidate:
                stable_count += 1
            else:
                last_candidate = cls_name
                stable_count = 1

            if stable_count >= STABLE_REQUIRED:
                ascii_label, speech = WASTE_INFO.get(cls_name, (cls_name, cls_name))
                locked_banner = f"CHOT RAC: {ascii_label} ({conf:.1%})"
                speak_async(speech, ascii_label)
                state = "DONE_WASTE"
                state_timer = now
                stable_count = 0
                last_candidate = None
        else:
            stable_count = 0
            last_candidate = None

        if has_person_in_roi:
            msg = "Tranh mat khoi khung rac, chi dua vat vao!"
            msg_col = (0, 0, 255)
        elif not has_object:
            msg = f"BUOC 2 ({current_student_ascii}): Dua rac vao khung..."
            msg_col = (0, 255, 255)
        else:
            msg = "Phat hien vat, giu yen de chot..."
            msg_col = (0, 255, 255)

        cv2.putText(frame, msg, (20, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.72, msg_col, 2)

    elif state == "DONE_WASTE":
        cv2.rectangle(frame, (15, 15), (w - 15, 75), (0, 140, 0), -1)
        cv2.putText(frame, locked_banner, (25, 55),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 3)
        if now - state_timer >= 3.5:
            state = "SCAN_FACE"
            stable_count = 0
            last_candidate = None
            current_student_ascii = ""
            prompted_face = False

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
        current_student_ascii = ""
        prompted_face = False
    elif key == ord("n"):
        state = "SCAN_WASTE" if state == "SCAN_FACE" else "SCAN_FACE"
        bg_gray = None
        stable_count = 0
        last_candidate = None
        prompted_face = (state != "SCAN_FACE")
    elif key == ord("b") and state == "SCAN_WASTE":
        x1, y1 = int(w * 0.25), int(h * 0.15)
        x2, y2 = int(w * 0.75), int(h * 0.85)
        bg_gray = cv2.GaussianBlur(cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (15, 15), 0)
        stable_count = 0
    elif key == 32:  # SPACE: ep chot nhanh
        if state == "SCAN_FACE":
            cls_name, score = identify_face(frame)
            if cls_name == "nguoi_la":
                current_student_ascii = "Nguoi la"
                locked_banner = f"CHOT: NGUOI LA (sim={score:.2f})"
                speak_async("Không nhận diện được, bạn là người lạ! Mời bạn đưa rác vào khung!", "Unknown person")
            else:
                ascii_name, vi_name = FACE_NAMES.get(cls_name, (cls_name, cls_name))
                current_student_ascii = ascii_name
                locked_banner = f"CHOT KHUON MAT: {ascii_name} (sim={score:.2f})"
                speak_async(f"Xin chào {vi_name}, mời bạn đưa rác vào khung!", f"Hello {ascii_name}")
            state = "DONE_FACE"
            state_timer = now
        elif state == "SCAN_WASTE":
            x1, y1 = int(w * 0.25), int(h * 0.15)
            x2, y2 = int(w * 0.75), int(h * 0.85)
            res = waste_model(frame[y1:y2, x1:x2], verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()
            ascii_label, speech = WASTE_INFO.get(cls_name, (cls_name, cls_name))
            locked_banner = f"CHOT RAC: {ascii_label} ({conf:.1%})"
            speak_async(speech, ascii_label)
            state = "DONE_WASTE"
            state_timer = now

cap.release()
cv2.destroyAllWindows()
