# RegF-and-RegW

Nhận diện khuôn mặt học sinh và phân loại rác thải (3 nhóm: hữu cơ, tái chế, rác còn lại) sử dụng YOLO11n-cls.

## Cấu trúc thư mục

- `model/`: Trọng số đã huấn luyện (`khuon_mat/best.pt`, `khuon_mat/sface.onnx`, `rac/best.pt`, `rac/yolo11n.pt`).
- `data/`: Dữ liệu ảnh tách frame (`face_dataset/`, `waste_dataset/`) và file `.zip` để train trên JupyterLab.
- `test_result/`: Kết quả chạy thử trên video thực tế (`summary.txt` và ảnh mẫu).
- `app.py`, `chatbot_rac.py`, `students.json`: Ứng dụng chính (Camera + Chatbot + Chấm điểm Liên đội).

## Cài đặt

```bash
pip install ultralytics opencv-python
```

## Chạy ứng dụng đầy đủ (Camera + Chatbot + Chấm điểm Liên đội)

```bash
python app.py
```

- **Bước 1 (Học sinh)**: Camera nhận diện khuôn mặt → chào bằng **Tên + Lớp** (theo danh sách trong `students.json`), hoặc **"Xin chào bạn!"** nếu là người lạ.
- **Bước 2 (Phân loại rác)**: Hỏi trực tiếp **Chatbot** bằng cách **nói trực tiếp vào micro** (hệ thống tự động nghe liên tục không cần bấm nút) hoặc gõ câu hỏi (ví dụ: *"Giấy thuộc loại rác gì?"*), hoặc đưa rác vào khung camera để AI nhận diện.
- **Bước 3 (Thùng rác & Chấm điểm)**: Nhấn nút **"Cảm biến thùng rác: Đã bỏ rác (+1 điểm)"** → loa phát **"Cảm ơn bạn đã bỏ rác!"** và lưu vào `logs/lich_su_bo_rac.csv` để xem bảng **Tổng hợp điểm cuối tuần**.

## Chạy thử nhanh chỉ webcam (không giao diện)

```bash
python run_webcam.py
```

- **Bước 1**: Đưa khuôn mặt vào camera → tự động chốt tên học sinh (chữ xanh) + loa chào và mời bỏ rác.
- **Bước 2**: Tự động chuyển sang quét rác → đưa rác vào khung giữa màn hình và giữ yên → tự động chốt loại rác (chữ xanh) + loa hướng dẫn bỏ đúng thùng, sau đó tự quay lại Bước 1.
- Phím tắt: `B` lấy lại nền trống, `N` chuyển nhanh bước, `SPACE` chốt thủ công, `R` reset, `Q` thoát.

## Chạy thử bằng lệnh YOLO

Test trực tiếp qua webcam (nhấn `q` để thoát):

```bash
# Phân loại rác
yolo classify predict model=model/rac/best.pt source=0 show=True

# Nhận diện khuôn mặt
yolo classify predict model=model/khuon_mat/best.pt source=0 show=True
```

Test trên 1 ảnh có sẵn:

```bash
yolo classify predict model=model/rac/best.pt source=data/waste_dataset/val/tai_che/v08_f0150.jpg show=True
```

## Chạy thử bằng Python (webcam)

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

