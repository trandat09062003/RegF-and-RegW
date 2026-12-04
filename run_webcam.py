import cv2
import numpy as np
from ultralytics import YOLO

# Load model phan loai rac
waste_model = YOLO("model/rac/best.pt")

LABELS_VI = {
    "huu_co": "RAC HUU CO",
    "tai_che": "RAC TAI CHE",
    "rac_con_lai": "RAC CON LAI",
}

cap = cv2.VideoCapture(0)
if not cap.isOpened():
    raise RuntimeError("Khong mo duoc webcam!")

bg_gray = None
locked_text = None
stable_frames = 0
MOTION_THRESHOLD = 28.0  # Do khac biet trung binh trong khung ROI de kich hoat
STABLE_REQUIRED = 8      # So frame dung yen lien tiep truoc khi chot ket qua

print("Huong dan:")
print("  - Nhan 'B': Lay lai nen trong (khi khong co rac truoc cam)")
print("  - Nhan 'SPACE': Chot ket qua thu cong ngay lap tuc")
print("  - Nhan 'R': Reset ket qua")
print("  - Nhan 'Q': Thoat")

while True:
    ret, frame = cap.read()
    if not ret:
        break

    h, w = frame.shape[:2]
    # Khung ROI o giua man hinh
    x1, y1 = int(w * 0.25), int(h * 0.15)
    x2, y2 = int(w * 0.75), int(h * 0.85)
    roi = frame[y1:y2, x1:x2]
    roi_gray = cv2.GaussianBlur(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), (15, 15), 0)

    if bg_gray is None:
        bg_gray = roi_gray.copy()

    diff = cv2.absdiff(bg_gray, roi_gray)
    mean_diff = float(np.mean(diff))
    has_object = mean_diff > MOTION_THRESHOLD

    box_color = (0, 255, 0) if locked_text else ((0, 255, 255) if has_object else (200, 200, 200))
    cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 3)

    if has_object:
        stable_frames += 1
        if stable_frames == STABLE_REQUIRED and locked_text is None:
            res = waste_model(roi, verbose=False)[0]
            cls_name = res.names[res.probs.top1]
            conf = res.probs.top1conf.item()
            vi_name = LABELS_VI.get(cls_name, cls_name)
            locked_text = f"CHOT: {vi_name} ({conf:.1%})"
    else:
        stable_frames = 0
        locked_text = None

    # Hien thi ket qua mau xanh khi da chot
    if locked_text:
        cv2.rectangle(frame, (15, 15), (w - 15, 75), (0, 140, 0), -1)
        cv2.putText(frame, locked_text, (25, 57),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 3)
    else:
        status = "Dang cho vat dua vao khung..." if not has_object else "Phat hien vat, giu yen de chot..."
        cv2.putText(frame, status, (20, 45),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)

    cv2.putText(frame, "[B] Lay nen | [SPACE] Chot tay | [R] Reset | [Q] Thoat",
                (15, h - 15), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)

    cv2.imshow("Phan Loai Rac - Webcam", frame)
    key = cv2.waitKey(1) & 0xFF

    if key == ord("q"):
        break
    elif key == ord("b"):
        bg_gray = roi_gray.copy()
        locked_text = None
        stable_frames = 0
    elif key == ord("r"):
        locked_text = None
        stable_frames = 0
    elif key == 32:  # SPACE
        res = waste_model(roi, verbose=False)[0]
        cls_name = res.names[res.probs.top1]
        conf = res.probs.top1conf.item()
        vi_name = LABELS_VI.get(cls_name, cls_name)
        locked_text = f"CHOT: {vi_name} ({conf:.1%})"

cap.release()
cv2.destroyAllWindows()
