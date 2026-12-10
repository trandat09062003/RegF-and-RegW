import csv
import json
import os
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable


BIN_LABELS = {
    "huu_co": "Thùng Hữu cơ",
    "tai_che": "Thùng Tái chế",
    "rac_con_lai": "Thùng Còn lại",
}

BIN_ALIASES = {
    "huu_co": "huu_co",
    "tai_che": "tai_che",
    "vo_co": "tai_che",
    "rac_con_lai": "rac_con_lai",
}


def get_local_ip() -> str:
    """Lay dia chi IP LAN cua may tinh de ESP32 ket noi."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def read_score_summary(log_file: str) -> dict:
    """Doc file CSV lich su bo rac va tong hop bang xep hang."""
    leaderboard_map = {}
    recent_logs = []
    total_drops = 0
    total_correct = 0
    total_points = 0

    if not os.path.exists(log_file):
        return {
            "total_drops": 0,
            "total_correct": 0,
            "total_points": 0,
            "leaderboard": [],
            "recent_logs": [],
        }

    with open(log_file, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    for row in rows:
        name = (row.get("Ten_hoc_sinh") or "Khách").strip()
        cls = (row.get("Lop") or "---").strip()
        waste = (row.get("Loai_rac") or "Chưa xác định").strip()
        bin_dropped = (row.get("Thung_da_bo") or waste).strip()
        result_str = (row.get("Ket_qua") or "Hợp lệ").strip()
        source = (row.get("Nguon") or "App").strip()
        ts = (row.get("Thoi_gian") or "").strip()
        try:
            pts = int(row.get("Diem", 1))
        except (ValueError, TypeError):
            pts = 1

        total_drops += 1
        total_points += pts
        if pts > 0:
            total_correct += 1

        key = (name, cls)
        if key not in leaderboard_map:
            leaderboard_map[key] = {
                "name": name,
                "class": cls,
                "drops": 0,
                "correct": 0,
                "points": 0,
            }
        leaderboard_map[key]["drops"] += 1
        if pts > 0:
            leaderboard_map[key]["correct"] += 1
        leaderboard_map[key]["points"] += pts

        recent_logs.append({
            "time": ts,
            "name": name,
            "class": cls,
            "waste": waste,
            "bin": bin_dropped,
            "result": result_str,
            "points": pts,
            "source": source,
        })

    leaderboard = sorted(
        leaderboard_map.values(),
        key=lambda x: (-x["points"], -x["correct"], x["name"]),
    )
    recent_logs.reverse()

    return {
        "total_drops": total_drops,
        "total_correct": total_correct,
        "total_points": total_points,
        "leaderboard": leaderboard,
        "recent_logs": recent_logs[:25],
    }


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Bảng Điểm & Giám Sát 3 Cảm Biến HC-SR04</title>
  <style>
    :root {
      --bg: #0f172a;
      --card: #1e293b;
      --border: #334155;
      --text: #f1f5f9;
      --muted: #94a3b8;
      --green: #22c55e;
      --blue: #38bdf8;
      --orange: #fb923c;
      --red: #ef4444;
    }
    * { box-sizing: border-box; font-family: "Segoe UI", system-ui, sans-serif; }
    body { margin: 0; padding: 20px; background: var(--bg); color: var(--text); }
    .container { max-width: 1240px; margin: 0 auto; }
    .header {
      display: flex; justify-content: space-between; align-items: center;
      flex-wrap: wrap; gap: 12px; margin-bottom: 18px;
    }
    h1 { margin: 0; font-size: 22px; }
    .sub { color: var(--muted); font-size: 13px; margin-top: 4px; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .btn {
      border: 1px solid var(--border); background: var(--card); color: var(--text);
      padding: 8px 13px; border-radius: 8px; cursor: pointer; font-size: 13px;
      font-weight: 600; text-decoration: none; transition: 0.15s;
    }
    .btn:hover { background: #2563eb; border-color: #3b82f6; }
    .btn.green { background: #15803d; border-color: #16a34a; }
    .btn.blue { background: #1d4ed8; border-color: #2563eb; }
    .btn.orange { background: #c2410c; border-color: #ea580c; }
    .stats {
      display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px;
    }
    .sensors {
      display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-bottom: 16px;
    }
    @media (max-width: 900px) {
      .stats { grid-template-columns: repeat(2, 1fr); }
      .sensors { grid-template-columns: 1fr; }
    }
    .stat-card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px;
    }
    .sensor-card {
      background: #132038; border: 1px solid #2563eb; border-radius: 12px; padding: 14px;
    }
    .sensor-card.active-drop {
      border-color: #22c55e; box-shadow: 0 0 14px rgba(34,197,94,0.35);
    }
    .stat-label { color: var(--muted); font-size: 12px; font-weight: 600; }
    .stat-val { font-size: 22px; font-weight: 700; margin-top: 6px; }
    .stat-sub { color: var(--blue); font-size: 12.5px; margin-top: 4px; }
    .grid {
      display: grid; grid-template-columns: 1fr 1.35fr; gap: 16px; margin-bottom: 16px;
    }
    @media (max-width: 980px) { .grid { grid-template-columns: 1fr; } }
    .card {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px;
    }
    h2 { margin: 0 0 12px; font-size: 16px; display: flex; justify-content: space-between; align-items: center; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { padding: 8px; border-bottom: 1px solid var(--border); text-align: left; }
    th { color: var(--muted); font-weight: 600; }
    tr:hover { background: rgba(255,255,255,0.03); }
    .badge {
      display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
    }
    .ok { background: rgba(34,197,94,0.18); color: #86efac; }
    .err { background: rgba(239,68,68,0.18); color: #fca5a5; }
    .src { background: rgba(56,189,248,0.16); color: #7dd3fc; }
    .warn { background: rgba(250,204,21,0.18); color: #fde047; }
    .toast {
      position: fixed; right: 20px; bottom: 20px; background: #16a34a; color: #fff;
      padding: 12px 16px; border-radius: 10px; font-weight: 600; font-size: 13px;
      display: none; box-shadow: 0 10px 25px rgba(0,0,0,0.4);
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <div>
        <h1>Bảng Điểm & Giám Sát 3 Cảm Biến HC-SR04</h1>
        <div class="sub">Tự động nhận log 3 cảm biến siêu âm + cộng điểm học sinh qua Wi-Fi / USB Serial</div>
      </div>
      <div class="actions">
        <button class="btn green" onclick="testDrop('huu_co')">Test Thùng Hữu cơ</button>
        <button class="btn blue" onclick="testDrop('tai_che')">Test Thùng Tái chế</button>
        <button class="btn orange" onclick="testDrop('rac_con_lai')">Test Thùng Còn lại</button>
        <a class="btn" href="/api/export_csv">Tải CSV Điểm</a>
        <a class="btn" href="/api/export_sensor_csv">Tải CSV Cảm Biến</a>
      </div>
    </div>

    <div class="stats">
      <div class="stat-card">
        <div class="stat-label">HỌC SINH HIỆN TẠI</div>
        <div class="stat-val" id="curStudent" style="font-size:18px;">Đang quét...</div>
        <div class="stat-sub" id="curClass">Lớp: ---</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">RÁC AI VỪA NHẬN DIỆN</div>
        <div class="stat-val" id="curWaste" style="font-size:18px;color:#4ade80;">Chưa quét</div>
        <div class="stat-sub" id="curStep">Bước: Quét khuôn mặt</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">TỔNG ĐIỂM ĐÃ CỘNG</div>
        <div class="stat-val" id="totalPoints" style="color:#facc15;">0</div>
        <div class="stat-sub" id="totalRatio">0 / 0 lượt đúng</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">LƯỢT BỎ RÁC ESP32 GẦN NHẤT</div>
        <div class="stat-val" id="lastEsp" style="font-size:15px;">Chưa có</div>
        <div class="stat-sub" id="lastEspTime">Đang chờ ESP32...</div>
      </div>
    </div>

    <!-- 3 Live HC-SR04 Sensor Cards -->
    <div class="sensors">
      <div class="sensor-card" id="sc1">
        <div class="stat-label">CẢM BIẾN SR04 #1 — THÙNG HỮU CƠ (D13/D12)</div>
        <div class="stat-val" id="s1Dist">-- cm</div>
        <div class="stat-sub" id="s1Meta">Nền: -- | Ngưỡng: --</div>
      </div>
      <div class="sensor-card" id="sc2">
        <div class="stat-label">CẢM BIẾN SR04 #2 — THÙNG TÁI CHẾ (D14/D27)</div>
        <div class="stat-val" id="s2Dist">-- cm</div>
        <div class="stat-sub" id="s2Meta">Nền: -- | Ngưỡng: --</div>
      </div>
      <div class="sensor-card" id="sc3">
        <div class="stat-label">CẢM BIẾN SR04 #3 — THÙNG CÒN LẠI (D26/D25)</div>
        <div class="stat-val" id="s3Dist">-- cm</div>
        <div class="stat-sub" id="s3Meta">Nền: -- | Ngưỡng: --</div>
      </div>
    </div>

    <div class="grid">
      <div class="card">
        <h2>Bảng Xếp Hạng Thi Đua</h2>
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Học sinh</th>
              <th>Lớp</th>
              <th>Đúng / Lượt</th>
              <th>Điểm</th>
            </tr>
          </thead>
          <tbody id="lbBody">
            <tr><td colspan="5" style="color:#94a3b8;">Chưa có dữ liệu</td></tr>
          </tbody>
        </table>
      </div>

      <div class="card">
        <h2>Lịch Sử Bỏ Rác Gần Đây</h2>
        <table>
          <thead>
            <tr>
              <th>Thời gian</th>
              <th>Học sinh</th>
              <th>AI / Thùng bỏ</th>
              <th>Kết quả</th>
              <th>Điểm</th>
            </tr>
          </thead>
          <tbody id="logBody">
            <tr><td colspan="5" style="color:#94a3b8;">Chưa có dữ liệu</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <h2>
        <span>Log 3 Cảm Biến Siêu Âm HC-SR04 (Real-time)</span>
        <span class="badge src" id="sensorSource">Chưa nhận tín hiệu</span>
      </h2>
      <table>
        <thead>
          <tr>
            <th>Thời gian</th>
            <th>Nguồn</th>
            <th>SR04 #1 (Hữu cơ)</th>
            <th>SR04 #2 (Tái chế)</th>
            <th>SR04 #3 (Còn lại)</th>
            <th>Sự kiện</th>
          </tr>
        </thead>
        <tbody id="sensorLogBody">
          <tr><td colspan="6" style="color:#94a3b8;">Chưa có dữ liệu cảm biến từ ESP32</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <div class="toast" id="toast"></div>

  <script>
    function showToast(msg, isErr) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.background = isErr ? '#dc2626' : '#16a34a';
      t.style.display = 'block';
      clearTimeout(window._toastTimer);
      window._toastTimer = setTimeout(() => t.style.display = 'none', 3000);
    }

    async function testDrop(binKey) {
      try {
        const res = await fetch('/api/bin_drop', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({bin: binKey, source: 'Web', distance_cm: 10.0})
        });
        const data = await res.json();
        showToast(data.message || 'Đã ghi nhận!', !data.correct);
        refreshData();
      } catch (e) {
        showToast('Lỗi kết nối server!', true);
      }
    }

    function fmtDist(v) {
      if (v === null || v === undefined || v < 0) return 'Lỗi (-1)';
      return Number(v).toFixed(1) + ' cm';
    }

    async function refreshData() {
      try {
        const res = await fetch('/api/status');
        const d = await res.json();

        document.getElementById('curStudent').textContent = d.live.student_name;
        document.getElementById('curClass').textContent = 'Lớp: ' + d.live.student_class;
        document.getElementById('curWaste').textContent = d.live.waste_vi;
        document.getElementById('curStep').textContent =
          d.live.state === 'SCAN_FACE' ? 'Bước 1: Quét khuôn mặt' : 'Bước 2: Quét rác thải';

        document.getElementById('totalPoints').textContent = d.summary.total_points;
        document.getElementById('totalRatio').textContent =
          `${d.summary.total_correct} / ${d.summary.total_drops} lượt đúng`;

        if (d.live.last_esp_bin) {
          document.getElementById('lastEsp').textContent = d.live.last_esp_bin;
          document.getElementById('lastEspTime').textContent = d.live.last_esp_time;
        }

        const sensors = d.live.sensors || [];
        for (let i = 0; i < 3; i++) {
          const s = sensors[i];
          const card = document.getElementById('sc' + (i + 1));
          const distEl = document.getElementById('s' + (i + 1) + 'Dist');
          const metaEl = document.getElementById('s' + (i + 1) + 'Meta');
          if (!s) continue;
          distEl.textContent = fmtDist(s.dist);
          distEl.style.color = s.dist < 0 ? '#f87171' : (s.occupied ? '#4ade80' : '#f8fafc');
          metaEl.textContent = `Nền: ${fmtDist(s.base)} | Kích <= ${fmtDist(s.limit)} ${s.occupied ? '• ĐANG CÓ VẬT' : ''}`;
          card.classList.toggle('active-drop', !!s.occupied);
        }

        if (d.live.sensor_source) {
          document.getElementById('sensorSource').textContent =
            `${d.live.sensor_source} • ${d.live.sensor_updated_at || ''}`;
        }

        const lb = document.getElementById('lbBody');
        if (d.summary.leaderboard.length === 0) {
          lb.innerHTML = '<tr><td colspan="5" style="color:#94a3b8;">Chưa có dữ liệu</td></tr>';
        } else {
          lb.innerHTML = d.summary.leaderboard.map((r, i) => `
            <tr>
              <td><b>${i + 1}</b></td>
              <td>${r.name}</td>
              <td>${r.class}</td>
              <td>${r.correct} / ${r.drops}</td>
              <td><span class="badge ok">+${r.points}</span></td>
            </tr>
          `).join('');
        }

        const lg = document.getElementById('logBody');
        if (d.summary.recent_logs.length === 0) {
          lg.innerHTML = '<tr><td colspan="5" style="color:#94a3b8;">Chưa có dữ liệu</td></tr>';
        } else {
          lg.innerHTML = d.summary.recent_logs.map(r => `
            <tr>
              <td>${r.time.slice(11, 19) || r.time} <span class="badge src">${r.source}</span></td>
              <td>${r.name} (${r.class})</td>
              <td>${r.waste} → <b>${r.bin}</b></td>
              <td><span class="badge ${r.points > 0 ? 'ok' : 'err'}">${r.result}</span></td>
              <td><b>${r.points > 0 ? '+' + r.points : '0'}</b></td>
            </tr>
          `).join('');
        }

        const sl = document.getElementById('sensorLogBody');
        const logs = d.sensor_logs || [];
        if (logs.length === 0) {
          sl.innerHTML = '<tr><td colspan="6" style="color:#94a3b8;">Chưa có dữ liệu cảm biến từ ESP32</td></tr>';
        } else {
          sl.innerHTML = logs.map(r => `
            <tr>
              <td>${r.time}</td>
              <td><span class="badge src">${r.source}</span></td>
              <td>${fmtDist(r.d1)}</td>
              <td>${fmtDist(r.d2)}</td>
              <td>${fmtDist(r.d3)}</td>
              <td><span class="badge ${r.event.includes('Bỏ rác') ? 'ok' : 'warn'}">${r.event}</span></td>
            </tr>
          `).join('');
        }
      } catch (e) {}
    }

    refreshData();
    setInterval(refreshData, 1000);
  </script>
</body>
</html>
"""


def start_web_server(
    port: int,
    log_file: str,
    sensor_log_file: str,
    get_live_state: Callable[[], dict],
    on_bin_drop: Callable[[str, str, float | None, int | None], dict],
    on_sensor_log: Callable[[list[dict], str], dict],
) -> tuple[ThreadingHTTPServer, str]:
    """Khoi chay HTTP server nen de ESP32 gui tin hieu, log cam bien va xem bang diem tren Web."""

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, obj: dict):
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path == "/":
                raw = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/status":
                live = get_live_state()
                payload = {
                    "live": live,
                    "summary": read_score_summary(log_file),
                    "sensor_logs": live.get("sensor_logs", []),
                }
                self._send_json(200, payload)
                return

            if parsed.path == "/api/bin_drop":
                qs = urllib.parse.parse_qs(parsed.query)
                bin_raw = (qs.get("bin", [""])[0]).strip().lower()
                bin_key = BIN_ALIASES.get(bin_raw)
                if not bin_key:
                    self._send_json(400, {"ok": False, "message": "Thieu hoac sai tham so bin"})
                    return
                source = qs.get("source", ["ESP32"])[0]
                dist = None
                seq = None
                if "distance_cm" in qs:
                    try:
                        dist = float(qs["distance_cm"][0])
                    except ValueError:
                        dist = None
                if "seq" in qs:
                    try:
                        seq = int(qs["seq"][0])
                    except ValueError:
                        seq = None
                res = on_bin_drop(bin_key, source, dist, seq)
                self._send_json(200, res)
                return

            if parsed.path == "/api/export_csv":
                if not os.path.exists(log_file):
                    raw = "Thoi_gian,Ma_hoc_sinh,Ten_hoc_sinh,Lop,Loai_rac,Thung_da_bo,Ket_qua,Diem,Nguon\n".encode("utf-8-sig")
                else:
                    with open(log_file, "rb") as f:
                        raw = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="lich_su_bo_rac.csv"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if parsed.path == "/api/export_sensor_csv":
                if not os.path.exists(sensor_log_file):
                    raw = "Thoi_gian,Nguon,SR04_1_HuuCo_cm,SR04_2_TaiChe_cm,SR04_3_ConLai_cm,Su_kien\n".encode("utf-8-sig")
                else:
                    with open(sensor_log_file, "rb") as f:
                        raw = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="lich_su_cam_bien_sr04.csv"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            self._send_json(404, {"ok": False, "message": "Not found"})

        def do_POST(self):
            parsed = urllib.parse.urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8", errors="ignore")
            try:
                data = json.loads(body) if body.strip() else {}
            except json.JSONDecodeError:
                self._send_json(400, {"ok": False, "message": "JSON khong hop le"})
                return

            if parsed.path == "/api/bin_drop":
                bin_raw = str(data.get("bin", "")).strip().lower()
                bin_key = BIN_ALIASES.get(bin_raw)
                if not bin_key:
                    self._send_json(400, {"ok": False, "message": "bin phai la huu_co, tai_che hoac rac_con_lai"})
                    return

                source = str(data.get("source", "ESP32"))
                dist = None
                seq = None
                if data.get("distance_cm") is not None:
                    try:
                        dist = float(data["distance_cm"])
                    except (ValueError, TypeError):
                        dist = None
                if data.get("seq") is not None:
                    try:
                        seq = int(data["seq"])
                    except (ValueError, TypeError):
                        seq = None

                res = on_bin_drop(bin_key, source, dist, seq)
                self._send_json(200, res)
                return

            if parsed.path == "/api/sensor_log":
                sensors = data.get("sensors", [])
                if not isinstance(sensors, list) or len(sensors) < 3:
                    self._send_json(400, {"ok": False, "message": "Can danh sach 3 cam bien"})
                    return
                res = on_sensor_log(sensors, str(data.get("source", "ESP32-WiFi")))
                self._send_json(200, res)
                return

            self._send_json(404, {"ok": False, "message": "Not found"})

        def log_message(self, format, *args):
            return

    def _udp_discovery_worker():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", 5001))
        except OSError:
            return
        reply = f"PHANLOAIRAC_OK:{port}".encode("utf-8")
        while True:
            try:
                data, addr = sock.recvfrom(256)
                if data.decode("utf-8", errors="ignore").strip() == "PHANLOAIRAC_DISCOVER":
                    sock.sendto(reply, addr)
            except Exception:
                pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=_udp_discovery_worker, daemon=True).start()
    ip = get_local_ip()
    return server, f"http://{ip}:{port}"
