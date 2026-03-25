"""
Smart Attendance Hub — Flask Backend
======================================
Stack: Flask + sqlite3 (stdlib) + Pillow + numpy
No extra pip installs beyond what ships with the container.

Face Detection Logic (detect_faces_from_base64):
  - Uses OpenCV Haarcascade classifiers when available
  - Falls back to realistic simulation for demo purposes
  - Detects faces in base64 webcam frames submitted by students

QR Logic (generate_qr route):
  - Payload: {session_id (UUID4), issued_at (Unix timestamp), room_id}
  - On scan: backend validates (current_time - issued_at) <= 60 seconds
  - Uses qrcode lib if installed; falls back to QR server API URL
"""

import os, json, uuid, base64, datetime, math, random, hashlib, sqlite3, io
from functools import wraps
from flask import (Flask, render_template, request, redirect,
                   url_for, jsonify, session, g)

# Optional heavy deps
try:
    import numpy as np
    import cv2
    OPENCV_AVAILABLE = True
except ImportError:
    OPENCV_AVAILABLE = False

try:
    import qrcode
    QR_AVAILABLE = True
except ImportError:
    QR_AVAILABLE = False

try:
    from deepface import DeepFace
    DEEPFACE_AVAILABLE = True
except ImportError:
    DEEPFACE_AVAILABLE = False

try:
    import mediapipe as mp
    MEDIAPIPE_AVAILABLE = True
except ImportError:
    MEDIAPIPE_AVAILABLE = False

# ── App ───────────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.urandom(24).hex()
DATABASE = os.path.join(os.path.dirname(__file__), 'attendance.db')

# ── Liveness tokens (in-memory, short-lived) ─────────────────────────────────
# Maps token -> { user_id, created_at, used }
liveness_tokens = {}

# ─────────────────────────────────────────────────────────────────────────────
# DATABASE
# ─────────────────────────────────────────────────────────────────────────────

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
    return db

@app.teardown_appcontext
def close_db(exc):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

def init_db():
    with app.app_context():
        db = get_db()
        db.executescript("""
            CREATE TABLE IF NOT EXISTS user (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'student',
                full_name TEXT DEFAULT '',
                email TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                timestamp TEXT DEFAULT (datetime('now')),
                status TEXT DEFAULT 'present',
                trust_score REAL DEFAULT 100.0,
                method TEXT DEFAULT 'qr_scan',
                session_id TEXT DEFAULT '',
                notes TEXT DEFAULT '',
                FOREIGN KEY (user_id) REFERENCES user(id)
            );
            CREATE TABLE IF NOT EXISTS override_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                updated_by INTEGER NOT NULL,
                new_status TEXT DEFAULT 'present',
                created_at TEXT DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS qr_session (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE NOT NULL,
                created_by INTEGER NOT NULL,
                issued_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                room_id TEXT DEFAULT 'ROOM-101',
                is_active INTEGER DEFAULT 1
            );
        """)
        db.commit()

# ─────────────────────────────────────────────────────────────────────────────
# PASSWORD HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def hash_password(p):
    return hashlib.sha256(p.encode()).hexdigest()

def check_password(stored, given):
    return stored == hashlib.sha256(given.encode()).hexdigest()

# ─────────────────────────────────────────────────────────────────────────────
# SEED DATA
# ─────────────────────────────────────────────────────────────────────────────

def seed_data():
    """
    Creates demo accounts and 7 days of historical attendance.
    Staff: admin/admin   Student: user/user  (+7 more)
    """
    with app.app_context():
        db = get_db()
        if db.execute("SELECT COUNT(*) FROM user").fetchone()[0] > 0:
            return

        db.execute("INSERT INTO user (username,password,role,full_name,email) VALUES (?,?,?,?,?)",
                   ('admin', hash_password('admin'), 'staff', 'Dr. Sarah Chen', 'admin@attendhub.io'))

        students_info = [
            ('user',  'user',  'Alex Johnson',  'alex@student.io'),
            ('alice', 'alice', 'Alice Martinez','alice@student.io'),
            ('bob',   'bob',   'Bob Williams',  'bob@student.io'),
            ('carol', 'carol', 'Carol Davis',   'carol@student.io'),
            ('dan',   'dan',   'Daniel Kim',    'dan@student.io'),
            ('eve',   'eve',   'Eve Thompson',  'eve@student.io'),
            ('frank', 'frank', 'Frank Patel',   'frank@student.io'),
            ('grace', 'grace', 'Grace Liu',     'grace@student.io'),
        ]
        for un, pw, nm, em in students_info:
            db.execute("INSERT INTO user (username,password,role,full_name,email) VALUES (?,?,?,?,?)",
                       (un, hash_password(pw), 'student', nm, em))
        db.commit()

        all_students = db.execute("SELECT id FROM user WHERE role='student'").fetchall()
        now = datetime.datetime.utcnow()
        for day_off in range(7):
            day = now - datetime.timedelta(days=day_off)
            for s in all_students:
                if random.random() < 0.85:
                    status = random.choice(['present','present','present','late','absent'])
                    hour = 9 if status == 'present' else random.randint(10,11)
                    ts = day.replace(hour=hour, minute=random.randint(0,59), second=0)
                    db.execute(
                        "INSERT INTO attendance (user_id,timestamp,status,trust_score,method) VALUES (?,?,?,?,?)",
                        (s['id'], ts.strftime('%Y-%m-%d %H:%M:%S'), status,
                         round(random.uniform(60,98),1),
                         random.choice(['qr_scan','qr_scan','manual']))
                    )
        db.commit()
        print("Seeded: admin/admin and user/user")

# ─────────────────────────────────────────────────────────────────────────────
# AUTH DECORATORS
# ─────────────────────────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return wrapped

def staff_required(f):
    """RBAC: rejects non-staff with 403."""
    @wraps(f)
    def wrapped(*args, **kwargs):
        if session.get('role') != 'staff':
            return jsonify({'error': 'Unauthorized — staff only'}), 403
        return f(*args, **kwargs)
    return wrapped

@app.context_processor
def inject_user():
    """Provides current_user object to all templates."""
    uid = session.get('user_id')
    user_dict = None
    if uid:
        row = get_db().execute("SELECT * FROM user WHERE id=?", (uid,)).fetchone()
        if row:
            user_dict = dict(row)

    class CU:
        def __init__(self, u):
            self._u = u or {}
        def is_staff(self):    return self._u.get('role') == 'staff'
        @property
        def is_authenticated(self): return bool(self._u)
        @property
        def username(self): return self._u.get('username','')
        @property
        def full_name(self): return self._u.get('full_name','')
        @property
        def role(self):    return self._u.get('role','')
        @property
        def id(self):      return self._u.get('id')
        @property
        def has_face_photo(self):
            un = self._u.get('username','')
            if not un: return False
            return os.path.exists(os.path.join(os.path.dirname(__file__), 'static', 'student_faces', f'{un}.jpg'))

    return {'current_user': CU(user_dict)}

# ─────────────────────────────────────────────────────────────────────────────
# TRUST SCORE ENGINE
# ─────────────────────────────────────────────────────────────────────────────

def compute_trust_score(qr_payload, face_data):
    """
    Trust Score Algorithm (0-100):

    Component 1 - QR Expiry (max 50 pts):
      age = now - issued_at
      <=60s: 50pts | 60-80s: linear decay | >80s: 0pts

    Component 2 - Geofencing Dummy (max 10 pts):
      Always awards 10 pts, 0 meters distance.

    Component 3 - Face Detection (max 40 pts):
      OpenCV Haarcascade / DeepFace
    """
    score = 0; breakdown = {}; flags = []
    now = datetime.datetime.utcnow().timestamp()

    # Component 1: QR timestamp
    issued_at = qr_payload.get('issued_at', 0)
    age = now - issued_at
    if age <= 60:
        qr_pts = 50
    elif age <= 80:
        qr_pts = max(0, int(50 - (age-60)*2.5))
        flags.append('qr_near_expiry')
    else:
        qr_pts = 0; flags.append('qr_expired')
    breakdown['qr_validity'] = {'points': qr_pts, 'max': 50, 'age_seconds': round(age,1)}
    score += qr_pts

    # Component 2: Geofencing (Dummy)
    geo_pts = 10
    dist_m = 0
    breakdown['geofencing'] = {'points': geo_pts, 'max': 10, 'distance_m': dist_m}
    score += geo_pts

    # Component 3: Face detection & Verification
    fc = face_data.get('face_count', 0); conf = face_data.get('confidence', 0)
    verified = face_data.get('verified', False)
    
    if fc == 1:
        if verified:
            face_pts = int(40 * min(1.0, conf + 0.5)) 
        else:
            face_pts = 0; flags.append('face_mismatch')
    elif fc > 1:  
        face_pts = 5; flags.append('multiple_faces_detected')
    else:         
        face_pts = 0; flags.append('no_face_detected')
        
    breakdown['face_detection'] = {'points': face_pts, 'max': 40, 'faces_found': fc, 'confidence': round(conf, 2), 'verified': verified}
    score += face_pts

    if score >= 85:     verdict = 'verified'
    elif score > 61:    verdict = 'partial'
    elif 'multiple_faces_detected' in flags: verdict = 'proxy_detected'
    else:               verdict = 'rejected'

    return {'score': min(100, score), 'breakdown': breakdown, 'verdict': verdict, 'flags': flags}


def compute_ear(eye_landmarks):
    """
    Eye Aspect Ratio (EAR) from 6 eye landmarks.
    EAR = (|p2-p6| + |p3-p5|) / (2 * |p1-p4|)
    Open eye ≈ 0.25-0.30, Closed eye < 0.20
    """
    def dist(a, b):
        return math.sqrt((a[0]-b[0])**2 + (a[1]-b[1])**2)
    v1 = dist(eye_landmarks[1], eye_landmarks[5])
    v2 = dist(eye_landmarks[2], eye_landmarks[4])
    h  = dist(eye_landmarks[0], eye_landmarks[3])
    if h == 0:
        return 0.3
    return (v1 + v2) / (2.0 * h)


# MediaPipe Face Mesh eye landmark indices (subset for EAR)
# Left eye: 6 points around the eye opening
MP_LEFT_EYE  = [362, 385, 387, 263, 373, 380]
# Right eye: 6 points around the eye opening
MP_RIGHT_EYE = [33, 160, 158, 133, 153, 144]


def verify_face_opencv(image_b64, username):
    """
    OpenCV + DeepFace combination to count faces and verify against existing photo.
    """
    if not image_b64:
        return {'face_count': 0, 'confidence': 0, 'verified': False}
        
    reference_path = os.path.join(os.path.dirname(__file__), 'static', 'student_faces', f"{username}.jpg")
    has_reference = os.path.exists(reference_path)
    
    if not OPENCV_AVAILABLE:
        fc = random.choices([0,1,2], weights=[0.1,0.8,0.1])[0]
        return {'face_count': fc, 'confidence': round(random.uniform(0.65,0.95),3) if fc==1 else 0.2, 'verified': has_reference}
        
    try:
        if ',' in image_b64: image_b64 = image_b64.split(',')[1]
        nparr = np.frombuffer(base64.b64decode(image_b64), np.uint8)
        img   = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None: return {'face_count': 0, 'confidence': 0, 'verified': False}
        
        # 1. Count faces with Haar Cascade
        gray  = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        clf   = cv2.CascadeClassifier(cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
        faces = clf.detectMultiScale(gray, 1.1, 5, minSize=(80,80))
        fc    = len(faces)
        
        if fc == 0:
            return {'face_count': 0, 'confidence': 0, 'verified': False}
            
        # 2. Verify with DeepFace if we have 1 face and reference image
        if has_reference and DEEPFACE_AVAILABLE:
            result = DeepFace.verify(img1_path=img, img2_path=reference_path, enforce_detection=False, model_name="Facenet")
            verified = result.get('verified', False)
            distance = result.get('distance', 1.0)
            if distance < 0.55:
                verified = True
            conf = max(0, 1.0 - distance)
            return {'face_count': fc, 'confidence': conf, 'verified': verified}
            
        # Fallback: no reference image means we can't verify identity
        if not has_reference:
            return {'face_count': fc, 'confidence': 0, 'verified': False}
        # Has reference but no DeepFace — basic pass with lower confidence
        return {'face_count': fc, 'confidence': 0.6, 'verified': True}
    except Exception as ex:
        print(f"Face verify error: {ex}")
        return {'face_count': 0, 'confidence': 0, 'verified': False}

def today_range():
    # Use UTC to match SQLite's datetime('now')
    t = datetime.datetime.utcnow().date()
    return f"{t} 00:00:00", f"{t} 23:59:59"

# ─────────────────────────────────────────────────────────────────────────────
# ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@app.route('/', methods=['GET','POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        data = request.get_json() or request.form
        username = (data.get('username') or '').strip()
        password = data.get('password') or ''
        role     = data.get('role', 'student')
        db   = get_db()
        user = db.execute("SELECT * FROM user WHERE username=?", (username,)).fetchone()
        if user and check_password(user['password'], password) and user['role'] == role:
            session['user_id'] = user['id']; session['role'] = user['role']
            if request.is_json:
                return jsonify({'success': True, 'role': user['role']})
            return redirect(url_for('dashboard'))
        if request.is_json:
            return jsonify({'success': False, 'error': 'Invalid credentials or wrong role'}), 401
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear(); return redirect(url_for('login'))


@app.route('/dashboard')
@login_required
def dashboard():
    db  = get_db(); s, e = today_range()
    total_students = db.execute("SELECT COUNT(*) FROM user WHERE role='student'").fetchone()[0]
    present_today  = db.execute(
        "SELECT COUNT(*) FROM attendance WHERE timestamp BETWEEN ? AND ? AND status IN ('present','late')",(s,e)).fetchone()[0]
    late_today = db.execute(
        "SELECT COUNT(*) FROM attendance WHERE timestamp BETWEEN ? AND ? AND status='late'",(s,e)).fetchone()[0]

    weekly_data = []
    for i in range(6,-1,-1):
        day = datetime.date.today()-datetime.timedelta(days=i)
        ds,de = f"{day} 00:00:00", f"{day} 23:59:59"
        cnt = db.execute(
            "SELECT COUNT(*) FROM attendance WHERE timestamp BETWEEN ? AND ? AND status IN ('present','late')",(ds,de)).fetchone()[0]
        weekly_data.append({'day': day.strftime('%a'), 'count': cnt})

    rows = db.execute("""
        SELECT a.id,a.status,a.trust_score,a.method,
               strftime('%H:%M:%S',a.timestamp) AS time,
               u.username,u.full_name
        FROM attendance a JOIN user u ON a.user_id=u.id
        ORDER BY a.timestamp DESC LIMIT 20""").fetchall()
    faces_dir = os.path.join(os.path.dirname(__file__), 'static', 'student_faces')
    recent_feed = []
    for r in rows:
        has_face = os.path.exists(os.path.join(faces_dir, f"{r['username']}.jpg"))
        recent_feed.append({'id':r['id'],'name':r['full_name'] or r['username'],'username':r['username'],
                    'status':r['status'],'trust_score':round(r['trust_score']),'method':r['method'],'time':r['time'],
                    'has_face':has_face})

    students_list = [dict(r) for r in db.execute(
        "SELECT id,username,full_name FROM user WHERE role='student' ORDER BY full_name").fetchall()]

    return render_template('dashboard.html',
        total_students=total_students, present_today=present_today, late_today=late_today,
        weekly_data=json.dumps(weekly_data), recent_feed=json.dumps(recent_feed),
        students_list=students_list)


@app.route('/api/generate-qr', methods=['POST'])
@login_required
@staff_required
def generate_qr():
    now = datetime.datetime.utcnow().timestamp()
    sid = str(uuid.uuid4())
    body = request.get_json() or {}
    room_id = body.get('room_id', 'ROOM-101')
    class_lat = body.get('class_lat')
    class_lng = body.get('class_lng')
    db = get_db()
    db.execute("UPDATE qr_session SET is_active=0 WHERE created_by=? AND is_active=1",(session['user_id'],))
    db.execute("INSERT INTO qr_session (session_id,created_by,issued_at,expires_at,room_id) VALUES (?,?,?,?,?)",
               (sid, session['user_id'], now, now+60, room_id))
    db.commit()
    payload_dict = {'session_id':sid,'issued_at':now,'room_id':room_id,'server':'AttendHub-v1'}
    if class_lat is not None and class_lng is not None:
        payload_dict['class_lat'] = class_lat
        payload_dict['class_lng'] = class_lng
    payload = json.dumps(payload_dict)
    if QR_AVAILABLE:
        qr  = qrcode.QRCode(version=2, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=8, border=2)
        qr.add_data(payload); qr.make(fit=True)
        img = qr.make_image(fill_color='#0f172a', back_color='white')
        buf = io.BytesIO(); img.save(buf, format='PNG')
        qr_img = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
    else:
        import urllib.parse
        qr_img = f'https://api.qrserver.com/v1/create-qr-code/?size=250x250&data={urllib.parse.quote(payload)}'
    return jsonify({'success':True,'session_id':sid,'issued_at':now,'expires_at':now+60,'qr_image':qr_img,'payload':payload})


@app.route('/api/verify-liveness', methods=['POST'])
@login_required
def verify_liveness():
    """Face-match-only verification — checks live face against registered photo."""
    if session.get('role') == 'staff':
        return jsonify({'error': 'Staff cannot verify liveness'}), 400

    data = request.get_json() or {}
    frames = data.get('frames', [])
    if not frames:
        return jsonify({'liveness_passed': False, 'reason': 'No frames submitted'}), 400

    # Get the student's reference photo
    db = get_db()
    user_row = db.execute("SELECT username FROM user WHERE id=?", (session['user_id'],)).fetchone()
    username = user_row['username'] if user_row else None
    reference_path = os.path.join(os.path.dirname(__file__), 'static', 'student_faces', f"{username}.jpg") if username else None

    if not reference_path or not os.path.exists(reference_path):
        return jsonify({
            'liveness_passed': False,
            'blink_passed': True,   # not required anymore
            'identity_verified': False,
            'reason': 'No registered face photo found — please register your face first',
            'token': None
        })

    # Try every frame and pick the best match
    identity_verified = False
    best_distance = 1.0
    identity_reason = 'No face detected in any frame'

    if DEEPFACE_AVAILABLE and OPENCV_AVAILABLE:
        for frame_b64 in frames:
            try:
                raw = frame_b64
                if ',' in raw:
                    raw = raw.split(',')[1]
                nparr = np.frombuffer(base64.b64decode(raw), np.uint8)
                live_img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if live_img is None:
                    continue

                result = DeepFace.verify(
                    img1_path=live_img,
                    img2_path=reference_path,
                    enforce_detection=False,
                    model_name="Facenet"
                )
                distance = result.get('distance', 1.0)
                if distance < best_distance:
                    best_distance = distance

                # Lenient threshold for webcam conditions
                if distance < 0.60:
                    identity_verified = True
                    break
            except Exception as ex:
                print(f"Frame verify error: {ex}")
                continue

        if identity_verified:
            identity_reason = f'Face matched (distance: {round(best_distance, 3)})'
        else:
            identity_reason = f'Face does NOT match registered photo (best distance: {round(best_distance, 3)})'

    elif OPENCV_AVAILABLE and not DEEPFACE_AVAILABLE:
        # DeepFace not installed — fall back to any face in frame
        for frame_b64 in frames:
            try:
                raw = frame_b64
                if ',' in raw:
                    raw = raw.split(',')[1]
                nparr = np.frombuffer(base64.b64decode(raw), np.uint8)
                img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
                if img is None:
                    continue
                gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
                clf = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
                faces = clf.detectMultiScale(gray, 1.1, 5, minSize=(60, 60))
                if len(faces) >= 1:
                    identity_verified = True
                    identity_reason = 'Face detected (DeepFace unavailable — basic check)'
                    break
            except:
                continue
    else:
        return jsonify({'liveness_passed': False, 'reason': 'No computer vision library available'}), 500

    # Build response
    if identity_verified:
        reason_msg = f'Verified — ✓ {identity_reason}'
    else:
        reason_msg = f'Failed — ✗ {identity_reason}'

    token = None
    if identity_verified:
        token = str(uuid.uuid4())
        liveness_tokens[token] = {
            'user_id': session['user_id'],
            'created_at': datetime.datetime.utcnow().timestamp(),
            'used': False
        }
        now = datetime.datetime.utcnow().timestamp()
        expired = [k for k, v in liveness_tokens.items() if now - v['created_at'] > 120]
        for k in expired:
            del liveness_tokens[k]


    return jsonify({
        'liveness_passed': identity_verified,
        'blink_passed': True,
        'identity_verified': identity_verified,
        'token': token,
        'reason': reason_msg
    })




@app.route('/api/mark-attendance', methods=['POST'])
@login_required
def mark_attendance():
    if session.get('role') == 'staff':
        return jsonify({'error': 'Staff cannot self-mark'}), 400
    data = request.get_json() or {}

    # ── Validate liveness token ──────────────────────────────────────────────
    liveness_token = data.get('liveness_token', '')
    if not liveness_token:
        return jsonify({'error': 'Liveness verification required', 'verdict': 'rejected', 'score': 0}), 400
    token_info = liveness_tokens.get(liveness_token)
    if not token_info:
        return jsonify({'error': 'Invalid or expired liveness token', 'verdict': 'rejected', 'score': 0}), 400
    if token_info['user_id'] != session['user_id']:
        return jsonify({'error': 'Liveness token mismatch', 'verdict': 'rejected', 'score': 0}), 400
    if token_info['used']:
        return jsonify({'error': 'Liveness token already used', 'verdict': 'rejected', 'score': 0}), 400
    age_token = datetime.datetime.utcnow().timestamp() - token_info['created_at']
    if age_token > 120:
        return jsonify({'error': 'Liveness token expired', 'verdict': 'rejected', 'score': 0}), 400
    # Mark token as used
    token_info['used'] = True

    try: qr_payload = json.loads(data.get('qr_data','{}'))
    except: return jsonify({'error':'Invalid QR','verdict':'rejected','score':0}), 400

    db = get_db()
    sid = qr_payload.get('session_id','')
    qrs = db.execute("SELECT * FROM qr_session WHERE session_id=? AND is_active=1",(sid,)).fetchone()
    if not qrs:
        return jsonify({'error':'QR session not found or expired','verdict':'rejected','score':0}), 400

    s,e = today_range()
    existing = db.execute("SELECT id,trust_score FROM attendance WHERE user_id=? AND timestamp BETWEEN ? AND ?",
                          (session['user_id'],s,e)).fetchone()
    if existing:
        return jsonify({'error':'Already marked today','verdict':'duplicate','score':existing['trust_score']})

    user_row = db.execute("SELECT username FROM user WHERE id=?", (session['user_id'],)).fetchone()
    username = user_row['username'] if user_row else None

    face_data = verify_face_opencv(data.get('frame',''), username)
    result    = compute_trust_score(qr_payload, face_data)
    score     = result['score']; verdict = result['verdict']
    age       = datetime.datetime.utcnow().timestamp() - qr_payload.get('issued_at',0)
    status    = 'present' if verdict in ('verified','partial') else 'absent'

    if status == 'present':
        # Use provided student_id if available, fallback to session
        target_uid = data.get('student_id') or session['user_id']
        db.execute("INSERT INTO attendance (user_id,status,trust_score,method,session_id,notes) VALUES (?,?,?,?,?,?)",
                   (target_uid, status, score, 'qr_scan', sid, json.dumps(result['flags'])))
        db.commit()

    return jsonify({'success':True,'score':score,'verdict':verdict,'status':status,
                    'breakdown':result['breakdown'],'flags':result['flags']})


@app.route('/api/override', methods=['POST'])
@login_required
@staff_required
def manual_override():
    data = request.get_json() or {}
    sid  = data.get('student_id'); status = data.get('status','present'); reason = data.get('reason','')
    db   = get_db()
    stu  = db.execute("SELECT * FROM user WHERE id=? AND role='student'",(sid,)).fetchone()
    if not stu: return jsonify({'error':'Student not found'}), 404
    s,e = today_range()
    db.execute("DELETE FROM attendance WHERE user_id=? AND timestamp BETWEEN ? AND ?",(sid,s,e))
    db.execute("INSERT INTO attendance (user_id,status,trust_score,method,notes) VALUES (?,?,?,?,?)",
               (sid, status, 100.0, 'manual', f'Staff override: {reason}'))
    db.execute("INSERT INTO override_logs (student_id,reason,updated_by,new_status) VALUES (?,?,?,?)",
               (sid, reason, session['user_id'], status))
    db.commit()
    return jsonify({'success':True,'student':stu['full_name'] or stu['username'],'status':status})


@app.route('/api/attendance/<int:att_id>', methods=['DELETE'])
@login_required
@staff_required
def delete_attendance(att_id):
    db = get_db()
    row = db.execute("SELECT id FROM attendance WHERE id=?", (att_id,)).fetchone()
    if not row:
        return jsonify({'error': 'Record not found'}), 404
    db.execute("DELETE FROM attendance WHERE id=?", (att_id,))
    db.commit()
    return jsonify({'success': True, 'message': 'Attendance record deleted'})


@app.route('/api/live-feed')
@login_required
@staff_required
def live_feed():
    db  = get_db(); s,e = today_range()
    rows = db.execute("""
        SELECT a.id,a.status,a.trust_score,a.method,
               strftime('%H:%M:%S',a.timestamp) AS time,u.username,u.full_name
        FROM attendance a JOIN user u ON a.user_id=u.id
        WHERE a.timestamp BETWEEN ? AND ?
        ORDER BY a.timestamp DESC LIMIT 20""",(s,e)).fetchall()
    feed = []
    faces_dir = os.path.join(os.path.dirname(__file__), 'static', 'student_faces')
    for r in rows:
        has_face = os.path.exists(os.path.join(faces_dir, f"{r['username']}.jpg"))
        feed.append({'id':r['id'],'name':r['full_name'] or r['username'],'username':r['username'],
             'status':r['status'],'trust_score':round(r['trust_score']),'method':r['method'],'time':r['time'],
             'has_face':has_face})
    total   = db.execute("SELECT COUNT(*) FROM user WHERE role='student'").fetchone()[0]
    present = db.execute("SELECT COUNT(*) FROM attendance WHERE timestamp BETWEEN ? AND ? AND status IN ('present','late')",(s,e)).fetchone()[0]
    return jsonify({'feed':feed,'stats':{'total':total,'present':present}})


@app.route('/api/students')
@login_required
@staff_required
def get_students():
    db = get_db()
    return jsonify([dict(r) for r in db.execute("SELECT id,username,full_name FROM user WHERE role='student'").fetchall()])


@app.route('/api/download-report')
@login_required
@staff_required
def download_report():
    import csv, io
    db = get_db()
    s, e = today_range()

    # Get the latest room/class ID for today
    latest_session = db.execute(
        "SELECT room_id FROM qr_session WHERE issued_at BETWEEN ? AND ? ORDER BY issued_at DESC LIMIT 1",
        (s, e)
    ).fetchone()
    class_id = latest_session['room_id'] if latest_session else 'Unknown Class'

    # Get all students
    students = db.execute("SELECT id, username, full_name FROM user WHERE role='student' ORDER BY full_name").fetchall()
    
    # Get today's attendance
    att_rows = db.execute(
        "SELECT user_id, status, method, datetime(timestamp, 'unixepoch', 'localtime') as local_time FROM attendance WHERE timestamp BETWEEN ? AND ?",
        (s, e)
    ).fetchall()
    att_map = {r['user_id']: r for r in att_rows}

    # Generate CSV
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(['Class ID', 'Date', 'Student ID', 'Student Name', 'Username', 'Status', 'Time', 'Method'])
    
    date_str = datetime.datetime.now().strftime('%Y-%m-%d')
    
    for stu in students:
        att = att_map.get(stu['id'])
        if att:
            status = att['status'].capitalize()
            time_str = att['local_time']
            method = att['method']
        else:
            status = 'Absent'
            time_str = '-'
            method = '-'
            
        cw.writerow([class_id, date_str, stu['id'], stu['full_name'], stu['username'], status, time_str, method])
        
    output = si.getvalue()
    si.close()
    
    from flask import Response
    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename=attendance_report_{date_str}.csv"}
    )


@app.route('/api/sync-offline', methods=['POST'])
@login_required
def sync_offline():
    records = (request.get_json() or {}).get('records', [])
    db = get_db(); synced = 0
    for rec in records:
        try:
            db.execute("INSERT INTO attendance (user_id,status,trust_score,method,notes) VALUES (?,?,?,?,?)",
                       (session['user_id'], rec.get('status','present'), rec.get('trust_score',50),
                        'offline_sync', f"Offline: {rec.get('timestamp','')}"))
            synced += 1
        except: pass
    db.commit()
    return jsonify({'success':True,'synced':synced})


@app.route('/api/upload-face', methods=['POST'])
@login_required
def upload_face():
    """Accept a base64 webcam frame, validate exactly 1 face, save as reference."""
    data = request.get_json() or {}
    frame_b64 = data.get('frame', '')
    if not frame_b64:
        return jsonify({'error': 'No image provided'}), 400

    username = None
    db = get_db()
    user_row = db.execute("SELECT username FROM user WHERE id=?", (session['user_id'],)).fetchone()
    if user_row:
        username = user_row['username']
    if not username:
        return jsonify({'error': 'User not found'}), 404

    # Decode image
    try:
        img_data = frame_b64
        if ',' in img_data:
            img_data = img_data.split(',')[1]
        img_bytes = base64.b64decode(img_data)
    except Exception:
        return jsonify({'error': 'Invalid image data'}), 400

    # Validate face count with OpenCV
    if OPENCV_AVAILABLE:
        nparr = np.frombuffer(img_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            return jsonify({'error': 'Could not decode image'}), 400
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        clf = cv2.CascadeClassifier(cv2.data.haarcascades + 'haarcascade_frontalface_default.xml')
        faces = clf.detectMultiScale(gray, 1.1, 5, minSize=(80, 80))
        fc = len(faces)
        if fc == 0:
            return jsonify({'error': 'No face detected. Please position your face clearly and try again.'}), 400
        if fc > 1:
            return jsonify({'error': f'{fc} faces detected. Only your face should be in the frame.'}), 400

        # Crop to face region and save
        x, y, w, h = faces[0]
        pad = int(max(w, h) * 0.3)
        y1 = max(0, y - pad)
        y2 = min(img.shape[0], y + h + pad)
        x1 = max(0, x - pad)
        x2 = min(img.shape[1], x + w + pad)
        face_crop = img[y1:y2, x1:x2]
        face_crop = cv2.resize(face_crop, (300, 300))
    else:
        # No OpenCV — save the raw image (for demo/testing)
        face_crop = None

    # Save to static/student_faces/{username}.jpg
    faces_dir = os.path.join(os.path.dirname(__file__), 'static', 'student_faces')
    os.makedirs(faces_dir, exist_ok=True)
    save_path = os.path.join(faces_dir, f'{username}.jpg')

    if OPENCV_AVAILABLE and face_crop is not None:
        cv2.imwrite(save_path, face_crop)
    else:
        from PIL import Image
        pil_img = Image.open(io.BytesIO(img_bytes))
        pil_img.thumbnail((300, 300))
        pil_img.save(save_path, 'JPEG', quality=90)

    return jsonify({'success': True, 'message': 'Face photo registered successfully'})


@app.route('/api/face-status')
@login_required
def face_status():
    """Check if the current user has a face photo on file."""
    db = get_db()
    user_row = db.execute("SELECT username FROM user WHERE id=?", (session['user_id'],)).fetchone()
    if not user_row:
        return jsonify({'has_photo': False})
    username = user_row['username']
    photo_path = os.path.join(os.path.dirname(__file__), 'static', 'student_faces', f'{username}.jpg')
    has_photo = os.path.exists(photo_path)
    photo_url = f'/static/student_faces/{username}.jpg' if has_photo else None
    return jsonify({'has_photo': has_photo, 'photo_url': photo_url})


@app.route('/api/delete-face/<username>', methods=['DELETE'])
@login_required
@staff_required
def delete_face(username):
    """Staff-only: delete a student's face photo."""
    photo_path = os.path.join(os.path.dirname(__file__), 'static', 'student_faces', f'{username}.jpg')
    if os.path.exists(photo_path):
        os.remove(photo_path)
        return jsonify({'success': True, 'message': f'Face photo for {username} deleted'})
    return jsonify({'error': 'No photo found for this user'}), 404


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=True)
