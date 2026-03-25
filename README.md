# 🎯 Smart Attendance Hub
### Production-Ready Flask + Glassmorphism SaaS Application

---

## 📁 Project Structure

```
smart_attendance_hub/
│
├── app.py                    # Flask backend — routes, models, trust score engine
├── requirements.txt          # Python dependencies
├── README.md                 # This file
│
├── templates/
│   ├── base.html             # Glassmorphism layout, Tailwind config, global JS
│   ├── login.html            # Dual-role login with animated role switcher
│   └── dashboard.html        # Staff Command Center + Student Verification Hub
│
└── static/                   # (optional) custom assets
    ├── css/
    ├── js/
    └── images/
```

---

## 🚀 Quick Start

```bash
# 1. Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the application
python app.py

# 4. Open browser
# http://localhost:5000
```

---

## 🔐 Demo Credentials

| Role    | Username | Password |
|---------|----------|----------|
| Staff   | admin    | admin    |
| Student | user     | user     |
| Student | alice    | alice    |
| Student | bob      | bob      |

---

## 🏗️ Architecture Overview

### Database Models
- **User** — id, username, password_hash, role (staff/student), full_name, email
- **Attendance** — id, user_id, timestamp, status, trust_score, method, session_id
- **OverrideLogs** — id, student_id, reason, updated_by, new_status, created_at
- **QRSession** — id, session_id, created_by, issued_at, expires_at, room_id, is_active

### Security (RBAC)
- Flask-Login handles session management
- `@staff_required` decorator blocks student access to staff API routes
- Passwords hashed with Werkzeug's `generate_password_hash`

---

## 🧠 Trust Score Algorithm

```
Total Score: 0–100 points

Component 1: QR Expiry Check      → up to 40 pts
  - QR issued within 60s          → 40 pts
  - 60–80s: gradual penalty        → 40–0 pts
  - >80s (expired)                 → 0 pts

Component 2: Geofencing            → up to 30 pts
  - Within 50m of classroom        → 30 pts
  - 50–200m: linear decay          → 30–0 pts
  - Beyond 200m                    → 0 pts

Component 3: Face Detection        → up to 30 pts
  - Single clear face detected     → 30 pts
  - Multiple faces (proxy attempt) → 5 pts + PROXY FLAG
  - No face detected               → 0 pts

Verdict:
  ≥ 75 → VERIFIED (mark present/late)
  ≥ 50 → PARTIAL (mark late)
  Multiple faces → PROXY DETECTED (block)
  < 50 → REJECTED
```

---

## 📡 API Endpoints

| Method | Route | Auth | Description |
|--------|-------|------|-------------|
| POST | `/` | Public | Login (JSON or form) |
| GET | `/logout` | Any | Logout |
| GET | `/dashboard` | Any | Role-aware dashboard |
| POST | `/api/generate-qr` | Staff | Generate expiring QR |
| POST | `/api/mark-attendance` | Student | Submit scan + face |
| POST | `/api/override` | Staff | Manual force entry |
| GET | `/api/live-feed` | Staff | Realtime attendance JSON |
| GET | `/api/students` | Staff | Student list |
| POST | `/api/sync-offline` | Student | Sync localStorage queue |

---

## 🎨 Design System

- **Background:** Deep Slate `#080d1a` with radial gradient mesh
- **Cards:** Glassmorphism — `backdrop-filter: blur(20px)`, translucent borders
- **Accent:** Indigo `#6366f1` primary, Emerald `#10b981` success, Rose `#f43f5e` error
- **Fonts:** Syne (display/headings) + DM Sans (body)
- **Animations:** CSS scan line, timer ring, trust score progress bars

---

## 🔑 Key Technical Decisions

1. **QR via qrcode library** — generates PNG, returns as base64 data URL
2. **jsQR** — browser-side library reads QR from video canvas frames
3. **OpenCV Haarcascades** — server-side face detection on submitted JPEG frame
4. **Chart.js** — weekly trends line chart with custom dark theme
5. **localStorage queue** — offline scans buffered, synced via `/api/sync-offline`
6. **AJAX polling** — live feed refreshes every 5s via `/api/live-feed`

---

## 📦 Dependencies

| Package | Purpose |
|---------|---------|
| Flask | Web framework |
| Flask-SQLAlchemy | ORM + SQLite |
| Flask-Login | Session management |
| qrcode[pil] | QR code image generation |
| opencv-python-headless | Face detection via Haarcascade |
| numpy | Image array processing |
| Pillow | PIL image handling |

**Frontend (CDN):**
- Tailwind CSS v3 — utility-first styling
- Chart.js v4 — weekly trends chart
- jsQR v1.4 — browser QR code reader
- Google Fonts — Syne + DM Sans

---

*Built with ❤️ for Smart Attendance Demo — Glassmorphism SaaS Edition*
