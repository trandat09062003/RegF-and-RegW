# RegF-and-RegW

Nhận diện khuôn mặt học sinh và phân loại rác thải (3 nhóm: hữu cơ, tái chế, rác còn lại) sử dụng YOLO11n-cls.

## Cấu trúc thư mục

- `model/`: Trọng số đã huấn luyện (`khuon_mat/best.pt`, `rac/best.pt`).
- `data/`: Dữ liệu ảnh/video tách frame phục vụ huấn luyện và kiểm thử.
- `test_result/`: Kết quả chạy thử trên video thực tế (`summary.txt` và ảnh mẫu).
- `train_face_recognition.ipynb` / `train_waste_classification.ipynb`: Notebook huấn luyện.

## Cài đặt

```bash
pip install ultralytics opencv-python
```

## Chạy thử trên webcam

```python
import cv2
from ultralytics import YOLO

waste_model = YOLO("model/rac/best.pt")
cap = cv2.VideoCapture(0)

while True:
    ret, frame = cap.read()
    if not ret:
        break
    res = waste_model(frame, verbose=False)[0]
    label = res.names[res.probs.top1]
    conf = res.probs.top1conf.item()
    cv2.putText(frame, f"{label}: {conf:.2%}", (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
    cv2.imshow("Test", frame)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
```

## Huấn luyện lại

```bash
yolo classify train data=data/face_dataset model=yolo11n-cls.pt epochs=30 imgsz=224 batch=32
yolo classify train data=data/waste_dataset model=yolo11n-cls.pt epochs=50 imgsz=224 batch=32
```
