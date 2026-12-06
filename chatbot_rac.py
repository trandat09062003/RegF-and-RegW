import os
import unicodedata


def _strip_accents(s: str) -> str:
    s = s.lower().strip()
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if unicodedata.category(c) != "Mn").replace("đ", "d")


KNOWLEDGE_BASE = [
    (
        ["giay", "vo", "sach", "bia", "carton", "thung giay"],
        "Giấy (giấy nháp, giấy kiểm tra, bìa carton) là RÁC TÁI CHẾ. Bạn hãy bỏ vào thùng Tái chế nhé!",
    ),
    (
        ["chai", "nhua", "ly nhua", "coc nhua", "ong hut nhua", "vo hop sua", "hop sua"],
        "Chai nhựa, ly nhựa và vỏ hộp sữa thuộc nhóm RÁC TÁI CHẾ. Bạn hãy đổ hết nước/sữa thừa rồi bỏ vào thùng Tái chế nhé!",
    ),
    (
        ["lon", "kim loai", "vo lon", "sat", "nhom", "thiếc"],
        "Lon nước ngọt và vỏ hộp kim loại thuộc nhóm RÁC TÁI CHẾ. Bạn hãy bỏ vào thùng Tái chế nhé!",
    ),
    (
        ["la cay", "thuc an", "com", "vo trai cay", "chuoi", "tao", "cam", "rau", "huu co"],
        "Thức ăn thừa, vỏ trái cây và lá cây là RÁC HỮU CƠ. Bạn hãy bỏ vào thùng Hữu cơ nhé!",
    ),
    (
        ["tui ni long", "nilon", "ni long", "khau trang", "khan giay", "bim bim", "snack", "vo banh", "vo keo"],
        "Túi ni-lông, khẩu trang y tế, khăn giấy bẩn và vỏ gói bánh kẹo là RÁC CÒN LẠI (không tái chế được). Bạn hãy bỏ vào thùng Rác khác nhé!",
    ),
    (
        ["sai thung", "nham thung", "tac hai"],
        "Nếu bỏ rác sai thùng, rác tái chế có thể bị lẫn bẩn và không tái chế được nữa. Chúng ta hãy phân loại đúng để bảo vệ môi trường trường học nhé!",
    ),
    (
        ["xin chao", "chao", "hello", "hi"],
        "Chào bạn! Mình là trợ lý AI phân loại rác. Bạn muốn hỏi loại rác nào cứ nhắn cho mình nhé!",
    ),
]


def ask_chatbot(question: str) -> str:
    """Tra loi cau hoi phan loai rac dua tren bo kien thuc cua truong."""
    q_norm = _strip_accents(question)
    if not q_norm:
        return "Bạn hãy nhập câu hỏi về loại rác cần phân loại nhé!"

    for keywords, answer in KNOWLEDGE_BASE:
        if any(kw in q_norm for kw in keywords):
            return answer

    return (
        "Mình chưa rõ vật này thuộc nhóm nào. Bạn có thể đặt trực tiếp vật đó vào "
        "khung camera bên trái để AI nhận diện giúp bạn, hoặc hỏi cụ thể hơn (ví dụ: giấy, chai nhựa, lá cây, khẩu trang)!"
    )

